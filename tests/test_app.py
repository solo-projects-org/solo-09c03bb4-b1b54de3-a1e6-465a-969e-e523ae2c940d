"""Flask 页面流程测试:上传 -> 核对 -> 发布, 及更正重核、失败保留旧日报。"""

import pytest

from tripcheck.app import create_app

DATE = "2026-12-01"
DEP_OK = "标段,车次,许可去向\n一标段,10,东郊\n"
REC_OK = "消纳场,收车数\n东郊,10\n"
REC_BAD = "消纳场,收车数\n东郊,8\n"


@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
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
