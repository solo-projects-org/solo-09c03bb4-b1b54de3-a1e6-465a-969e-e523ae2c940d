"""Flask 页面流程测试:上传 -> 核对 -> 发布, 及更正重核、失败保留旧日报、
晚到旧核对不盖住现行核对。"""

import json
import sqlite3
import threading

import pytest

from tripcheck import app as app_module
from tripcheck.app import create_app

DATE = "2026-12-01"
DEP_OK = "标段,车次,许可去向\n一标段,10,东郊\n"
REC_OK = "消纳场,收车数\n东郊,10\n"
REC_BAD = "消纳场,收车数\n东郊,8\n"


@pytest.fixture()
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    return app


@pytest.fixture()
def client(app):
    with app.test_client() as c:
        yield c


def upload(client, kind, text, date=DATE):
    return client.post(
        "/upload",
        data={"kind": kind, "biz_date": date, "text": text},
        follow_redirects=True,
    )


def reconcile(client, date=DATE):
    return client.post("/reconcile", data={"biz_date": date}, follow_redirects=True)


def publish(client, date=DATE):
    return client.post("/publish", data={"biz_date": date}, follow_redirects=True)


def body(resp):
    return resp.get_data(as_text=True)


def test_full_flow_balanced_publish(client):
    assert "已更新" in body(upload(client, "departures", DEP_OK))
    assert "已更新" in body(upload(client, "receipts", REC_OK))
    assert "配平" in body(reconcile(client))
    assert "发布成功" in body(publish(client))
    page = body(client.get(f"/?date={DATE}"))
    assert "已发布日报" in page and "一标段" in page and "东郊" in page


def test_total_mismatch_shows_diff_and_blocks_publish(client):
    upload(client, "departures", DEP_OK)
    upload(client, "receipts", REC_BAD)
    page = body(reconcile(client))
    assert "差额 2 车次" in page
    assert "发布失败" in body(publish(client))


def test_unbalanced_shows_group_and_blocks_publish(client):
    upload(client, "departures",
           "标段,车次,许可去向\n一,20,东\n二,20,东|西\n三,30,南\n")
    upload(client, "receipts", "消纳场,收车数\n东,35\n西,25\n南,10\n")
    page = body(reconcile(client))
    assert "配不平" in page
    assert "缺口 20 车次" in page
    assert "收车 60 − 可供 40" in page
    assert "发布失败" in body(publish(client))


def test_correction_after_reconcile_requires_recheck(client):
    """核对后更正任一表 -> 发布被挡; 重核且配平后可发布。"""
    upload(client, "departures", DEP_OK)
    upload(client, "receipts", REC_OK)
    reconcile(client)
    upload(client, "receipts", REC_OK)  # 更正收车表(同内容也算新版本)
    page = body(client.get(f"/?date={DATE}"))
    assert "需重新核对" in page
    assert "发布失败: 表格在核对后更正过" in body(publish(client))
    reconcile(client)
    assert "发布成功" in body(publish(client))


def test_failed_publish_keeps_last_report(client):
    """发布失败后, 上次发布的日报仍可查。"""
    upload(client, "departures", DEP_OK)
    upload(client, "receipts", REC_OK)
    reconcile(client)
    publish(client)
    # 更正为配不平的表并重核 -> 发布失败, 但旧日报仍在
    upload(client, "receipts", REC_BAD)
    reconcile(client)
    assert "发布失败" in body(publish(client))
    page = body(client.get(f"/?date={DATE}"))
    assert "已发布日报" in page
    assert "总车次 10" in page  # 旧日报内容未变


def test_publish_replaces_same_day_report(client):
    """同日再次发布成功 -> 替换旧日报。"""
    upload(client, "departures", DEP_OK)
    upload(client, "receipts", REC_OK)
    reconcile(client)
    publish(client)
    upload(client, "departures", "标段,车次,许可去向\n一标段,20,东郊\n")
    upload(client, "receipts", "消纳场,收车数\n东郊,20\n")
    reconcile(client)
    publish(client)
    page = body(client.get(f"/?date={DATE}"))
    assert "总车次 20" in page
    assert page.count("已发布日报 ·") == 1  # 同日只有一份日报


def test_reconcile_requires_both_tables(client):
    upload(client, "departures", DEP_OK)
    assert "缺少收车表" in body(reconcile(client))


def test_bad_table_rejected(client):
    page = body(upload(client, "departures", "标段,车次,许可去向\n一,abc,东\n"))
    assert "解析失败" in page
    page = body(upload(client, "receipts", "消纳场,收车数\n东,\n"))
    assert "解析失败" in page


def test_samples(client):
    for sid, expect in (("balanced", "配平"), ("unbalanced", "配不平"), ("mismatch", "差额")):
        page = body(client.post(
            "/load_sample",
            data={"biz_date": DATE, "sample_id": sid},
            follow_redirects=True,
        ))
        assert expect in page, sid


def test_cross_day_isolation(client):
    """不同日期的表互不影响。"""
    upload(client, "departures", DEP_OK, date="2026-12-01")
    page = body(reconcile(client, date="2026-12-02"))
    assert "缺少" in page


def insert_reconciliation(db_path, dep_id, rec_id, status, detail=None):
    """模拟晚落库的核对结果(或旧库遗留记录): 直接写入, 记录号自然更大。"""
    detail = detail or {"status": status, "total_out": 10, "total_in": 10,
                        "unknown_sites": []}
    conn = sqlite3.connect(db_path)
    cur = conn.execute(
        "INSERT INTO reconciliations"
        " (biz_date, departures_upload_id, receipts_upload_id, created_at, status, detail)"
        " VALUES (?,?,?,?,?,?)",
        (DATE, dep_id, rec_id, "2026-12-01T08:00:00", status,
         json.dumps(detail, ensure_ascii=False)),
    )
    conn.commit()
    row_id = cur.lastrowid
    conn.close()
    return row_id


def test_late_old_reconciliation_does_not_shadow_current(client, app):
    """旧核对晚完成(记录号更大但基于旧表版本): 现行核对结果与发布资格不受影响。

    同样覆盖旧库升级场景: 被晚到结果盖住的现行核对, 升级后按版本匹配直接可用。
    """
    upload(client, "departures", DEP_OK)   # 出场表 #1
    upload(client, "receipts", REC_OK)     # 收车表 #2
    # 旧核对(基于 #1/#2)计算期间, 新表换入并重核配平
    upload(client, "departures", "标段,车次,许可去向\n一标段,20,东郊\n")  # #3
    upload(client, "receipts", "消纳场,收车数\n东郊,20\n")                # #4
    reconcile(client)                      # 核对 #1: 依据 #3/#4, 配平
    # 旧核对此刻才落库: 记录号更大, 仍依据旧表 #1/#2
    late_id = insert_reconciliation(
        app.config["DB_PATH"], 1, 2, "total_mismatch",
        {"status": "total_mismatch", "total_out": 10, "total_in": 8,
         "diff": 2, "unknown_sites": []},
    )
    page = body(client.get(f"/?date={DATE}"))
    assert "配平" in page
    assert "需重新核对" not in page
    assert "发布成功" in body(publish(client))
    page = body(client.get(f"/?date={DATE}"))
    assert "总车次 20" in page
    # 旧核对仍可按原记录号回查, 标记为历史记录
    page = body(client.get(f"/?date={DATE}&rec={late_id}"))
    assert "历史记录" in page
    assert "差额 2 车次" in page


def test_late_old_balanced_recon_does_not_unlock_publish(client, app):
    """换表未重核: 晚到的旧核对即使配平, 也不能让新表获得发布资格。"""
    upload(client, "departures", DEP_OK)   # 出场表 #1
    upload(client, "receipts", REC_OK)     # 收车表 #2
    # 旧核对(基于 #1/#2, 配平)计算期间, 收车表已更正
    upload(client, "receipts", REC_BAD)    # 收车表 #3
    insert_reconciliation(app.config["DB_PATH"], 1, 2, "balanced")
    page = body(client.get(f"/?date={DATE}"))
    assert "需重新核对" in page
    assert "发布失败: 表格在核对后更正过" in body(publish(client))


def test_concurrent_reconcile_late_commit_via_http(app, monkeypatch):
    """两个并发核对请求: 旧表核对晚落库, 页面与发布只认现行两表的核对结果。"""
    c1 = app.test_client()
    c2 = app.test_client()
    upload(c1, "departures", DEP_OK)
    upload(c1, "receipts", REC_OK)

    started = threading.Event()
    release = threading.Event()
    orig_reconcile = app_module.reconcile
    calls = {"n": 0}
    lock = threading.Lock()

    def slow_first_call(dep_rows, rec_rows):
        with lock:
            calls["n"] += 1
            first = calls["n"] == 1
        if first:
            started.set()
            assert release.wait(10), "测试未能放行旧核对"
        return orig_reconcile(dep_rows, rec_rows)

    monkeypatch.setattr(app_module, "reconcile", slow_first_call)

    errors = []

    def reconcile_old_tables():
        try:
            c1.post("/reconcile", data={"biz_date": DATE})
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    # 请求A: 对旧表的核对开始计算(被拖慢)
    t = threading.Thread(target=reconcile_old_tables)
    t.start()
    try:
        assert started.wait(10), "旧核对未开始"
        # 计算期间: 同日更表、重核(先落库, 配平)
        upload(c2, "departures", "标段,车次,许可去向\n一标段,20,东郊\n")
        upload(c2, "receipts", "消纳场,收车数\n东郊,20\n")
        reconcile(c2)
    finally:
        release.set()  # 旧核对此刻才落库, 记录号更大
    t.join(10)
    assert not errors

    page = body(c2.get(f"/?date={DATE}"))
    assert "配平" in page
    assert "需重新核对" not in page
    assert "发布成功" in body(publish(c2))
