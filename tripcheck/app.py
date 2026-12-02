"""Flask 路由:上传/更正两张表、核对、发布日报、样例试跑。"""

import json
import os
from datetime import datetime

from flask import Flask, flash, redirect, render_template, request, url_for

from .db import close_db, get_db, init_db
from .parsing import ParseError, parse_departures, parse_receipts
from .reconcile import reconcile
from .samples import SAMPLES

KIND_LABEL = {"departures": "出场表", "receipts": "收车表"}


def create_app(db_path=None):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "tripcheck-dev")
    app.config["DB_PATH"] = db_path or os.environ.get("TRIPCHECK_DB", "tripcheck.db")
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

    init_db(app.config["DB_PATH"])
    app.teardown_appcontext(close_db)

    def now_str():
        return datetime.now().isoformat(timespec="seconds")

    def valid_date(s):
        try:
            datetime.strptime(s, "%Y-%m-%d")
            return True
        except (TypeError, ValueError):
            return False

    def latest_upload(db, biz_date, kind):
        return db.execute(
            "SELECT * FROM uploads WHERE biz_date=? AND kind=? ORDER BY id DESC LIMIT 1",
            (biz_date, kind),
        ).fetchone()

    def latest_reconciliation(db, biz_date):
        return db.execute(
            "SELECT * FROM reconciliations WHERE biz_date=? ORDER BY id DESC LIMIT 1",
            (biz_date,),
        ).fetchone()

    def run_reconciliation(biz_date):
        """取同一时点的最新两表核对并落库, 返回 (核对ID, 错误信息)。"""
        db = get_db()
        dep = latest_upload(db, biz_date, "departures")
        rec = latest_upload(db, biz_date, "receipts")
        missing = [KIND_LABEL[k] for k, r in (("departures", dep), ("receipts", rec)) if r is None]
        if missing:
            return None, "缺少" + "、".join(missing) + ", 请先上传"
        result = reconcile(json.loads(dep["payload"]), json.loads(rec["payload"]))
        cur = db.execute(
            "INSERT INTO reconciliations"
            " (biz_date, departures_upload_id, receipts_upload_id, created_at, status, detail)"
            " VALUES (?,?,?,?,?,?)",
            (biz_date, dep["id"], rec["id"], now_str(), result["status"],
             json.dumps(result, ensure_ascii=False)),
        )
        db.commit()
        return cur.lastrowid, None

    @app.get("/")
    def index():
        biz_date = request.args.get("date") or datetime.now().date().isoformat()
        if not valid_date(biz_date):
            flash("日期格式不正确", "error")
            biz_date = datetime.now().date().isoformat()
        db = get_db()
        dep = latest_upload(db, biz_date, "departures")
        rec = latest_upload(db, biz_date, "receipts")
        latest_recon = latest_reconciliation(db, biz_date)

        # 可通过 ?rec= 查看当日某次历史核对, 默认展示最新一次
        shown = None
        rec_id = request.args.get("rec", type=int)
        if rec_id is not None:
            shown = db.execute(
                "SELECT * FROM reconciliations WHERE id=? AND biz_date=?",
                (rec_id, biz_date),
            ).fetchone()
            if shown is None:
                flash("核对记录不存在", "error")
        if shown is None:
            shown = latest_recon

        # 核对后任一表被更正 -> 核对结果失效, 需重核
        stale = bool(
            latest_recon and dep and rec
            and (latest_recon["departures_upload_id"] != dep["id"]
                 or latest_recon["receipts_upload_id"] != rec["id"])
        )
        can_publish = bool(
            latest_recon and not stale and latest_recon["status"] == "balanced"
        )
        report = db.execute(
            "SELECT * FROM reports WHERE biz_date=?", (biz_date,)
        ).fetchone()
        recent_recons = db.execute(
            "SELECT id, created_at, status FROM reconciliations"
            " WHERE biz_date=? ORDER BY id DESC LIMIT 5",
            (biz_date,),
        ).fetchall()
        report_dates = db.execute(
            "SELECT biz_date, published_at FROM reports ORDER BY biz_date DESC"
        ).fetchall()

        return render_template(
            "index.html",
            date=biz_date,
            dep=dep,
            rec=rec,
            dep_rows=json.loads(dep["payload"]) if dep else None,
            rec_rows=json.loads(rec["payload"]) if rec else None,
            recon=shown,
            recon_detail=json.loads(shown["detail"]) if shown else None,
            recon_is_latest=bool(
                shown and latest_recon and shown["id"] == latest_recon["id"]
            ),
            stale=stale,
            can_publish=can_publish,
            report=report,
            report_detail=json.loads(report["detail"]) if report else None,
            recent_recons=recent_recons,
            report_dates=report_dates,
            samples=SAMPLES,
        )

    @app.post("/upload")
    def upload():
        kind = request.form.get("kind", "")
        biz_date = request.form.get("biz_date", "")
        if kind not in KIND_LABEL:
            flash("表种不正确", "error")
            return redirect(url_for("index", date=biz_date))
        if not valid_date(biz_date):
            flash("日期格式不正确", "error")
            return redirect(url_for("index"))

        f = request.files.get("file")
        if f and f.filename:
            raw = f.read()
            text = None
            for enc in ("utf-8-sig", "gb18030"):  # 兼容 Excel 导出的 GBK CSV
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                flash("文件编码无法识别(请用 UTF-8 或 GBK)", "error")
                return redirect(url_for("index", date=biz_date))
            source = f.filename
        else:
            text = request.form.get("text", "")
            source = "粘贴"

        try:
            rows = parse_departures(text) if kind == "departures" else parse_receipts(text)
        except ParseError as e:
            flash(f"{KIND_LABEL[kind]}解析失败: {e}", "error")
            return redirect(url_for("index", date=biz_date))

        db = get_db()
        db.execute(
            "INSERT INTO uploads (biz_date, kind, uploaded_at, source, payload)"
            " VALUES (?,?,?,?,?)",
            (biz_date, kind, now_str(), source, json.dumps(rows, ensure_ascii=False)),
        )
        db.commit()
        total = sum(r["trips"] if kind == "departures" else r["count"] for r in rows)
        flash(
            f"{KIND_LABEL[kind]}已更新: {len(rows)}行, 合计{total}车次。"
            "如此前已核对, 需重新核对。",
            "ok",
        )
        return redirect(url_for("index", date=biz_date))

    @app.post("/reconcile")
    def do_reconcile():
        biz_date = request.form.get("biz_date", "")
        if not valid_date(biz_date):
            flash("日期格式不正确", "error")
            return redirect(url_for("index"))
        recon_id, err = run_reconciliation(biz_date)
        if err:
            flash(err, "error")
            return redirect(url_for("index", date=biz_date))
        flash("核对完成", "ok")
        return redirect(url_for("index", date=biz_date, rec=recon_id))

    @app.post("/load_sample")
    def load_sample():
        biz_date = request.form.get("biz_date", "")
        sample = SAMPLES.get(request.form.get("sample_id", ""))
        if not valid_date(biz_date) or sample is None:
            flash("样例参数不正确", "error")
            return redirect(url_for("index"))
        db = get_db()
        for kind, parser in (("departures", parse_departures), ("receipts", parse_receipts)):
            rows = parser(sample[kind])
            db.execute(
                "INSERT INTO uploads (biz_date, kind, uploaded_at, source, payload)"
                " VALUES (?,?,?,?,?)",
                (biz_date, kind, now_str(), "样例", json.dumps(rows, ensure_ascii=False)),
            )
        db.commit()
        recon_id, err = run_reconciliation(biz_date)
        if err:
            flash(err, "error")
            return redirect(url_for("index", date=biz_date))
        flash(f"已载入「{sample['label']}」并完成核对", "ok")
        return redirect(url_for("index", date=biz_date, rec=recon_id))

    @app.post("/publish")
    def publish():
        biz_date = request.form.get("biz_date", "")
        if not valid_date(biz_date):
            flash("日期格式不正确", "error")
            return redirect(url_for("index"))
        db = get_db()
        dep = latest_upload(db, biz_date, "departures")
        rec = latest_upload(db, biz_date, "receipts")
        recon = latest_reconciliation(db, biz_date)
        if not dep or not rec:
            flash("发布失败: 请先上传两张表", "error")
            return redirect(url_for("index", date=biz_date))
        if recon is None:
            flash("发布失败: 尚未核对", "error")
            return redirect(url_for("index", date=biz_date))
        if (recon["departures_upload_id"] != dep["id"]
                or recon["receipts_upload_id"] != rec["id"]):
            flash("发布失败: 表格在核对后更正过, 需重新核对", "error")
            return redirect(url_for("index", date=biz_date))
        if recon["status"] != "balanced":
            flash("发布失败: 未配平, 不能确认发布", "error")
            return redirect(url_for("index", date=biz_date))

        detail = json.loads(recon["detail"])
        report = {
            "biz_date": biz_date,
            "total_out": detail["total_out"],
            "total_in": detail["total_in"],
            "sections": json.loads(dep["payload"]),
            "sites": json.loads(rec["payload"]),
            "reconciliation_id": recon["id"],
            "published_at": now_str(),
        }
        db.execute(
            "INSERT INTO reports (biz_date, reconciliation_id, published_at, detail)"
            " VALUES (?,?,?,?)"
            " ON CONFLICT(biz_date) DO UPDATE SET"
            " reconciliation_id=excluded.reconciliation_id,"
            " published_at=excluded.published_at, detail=excluded.detail",
            (biz_date, recon["id"], report["published_at"],
             json.dumps(report, ensure_ascii=False)),
        )
        db.commit()
        flash("发布成功, 已替换当日旧日报(如有)", "ok")
        return redirect(url_for("index", date=biz_date))

    return app


def main():
    app = create_app()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
