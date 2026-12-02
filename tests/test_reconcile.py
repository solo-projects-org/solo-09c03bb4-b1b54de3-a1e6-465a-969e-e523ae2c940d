"""核对核心逻辑测试。"""

from tripcheck.reconcile import reconcile


def dep(section, trips, sites):
    return {"section": section, "trips": trips, "sites": sites}


def rec(site, count):
    return {"site": site, "count": count}


def test_balanced():
    r = reconcile(
        [dep("一", 40, ["东", "西"]), dep("二", 30, ["东"]), dep("三", 50, ["西", "南"])],
        [rec("东", 50), rec("西", 40), rec("南", 30)],
    )
    assert r["status"] == "balanced"
    assert r["total_out"] == r["total_in"] == 120


def test_total_mismatch_both_directions():
    r = reconcile([dep("一", 20, ["东"])], [rec("东", 15)])
    assert r["status"] == "total_mismatch" and r["diff"] == 5
    r = reconcile([dep("一", 15, ["东"])], [rec("东", 20)])
    assert r["status"] == "total_mismatch" and r["diff"] == -5


def test_unbalanced_group_of_two_sites():
    """东+西 成组缺口 20:可供标段一、二各 20 车, 两场共收 60; 南自给自足有余。"""
    r = reconcile(
        [dep("一", 20, ["东"]), dep("二", 20, ["东", "西"]), dep("三", 30, ["南"])],
        [rec("东", 35), rec("西", 25), rec("南", 10)],
    )
    assert r["status"] == "unbalanced"
    assert {g["site"] for g in r["group_sites"]} == {"东", "西"}
    assert {s["section"] for s in r["supply_sections"]} == {"一", "二"}
    assert r["available"] == 40
    assert r["required"] == 60
    assert r["deficit"] == 20
    # 缺口应等于 总车次 - 最大流
    assert r["deficit"] == r["total_out"] - r["max_flow"]


def test_tie_prefers_fewest_sites():
    """{东} 与 {东,西} 缺口同为 5, 应选场数最少的 {东}; 西恰好自足不进组。"""
    r = reconcile(
        [dep("甲", 10, ["东"]), dep("乙", 10, ["南"]), dep("丙", 5, ["西"])],
        [rec("东", 15), rec("南", 5), rec("西", 5)],
    )
    assert r["status"] == "unbalanced"
    assert [g["site"] for g in r["group_sites"]] == ["东"]
    assert [s["section"] for s in r["supply_sections"]] == ["甲"]
    assert r["deficit"] == 5


def test_duplicate_rows_merged():
    """重复标段:车次累加、去向并集; 重复消纳场:收车数累加。"""
    r = reconcile(
        [dep("一", 10, ["东"]), dep("一", 5, ["西"])],
        [rec("东", 8), rec("东", 2), rec("西", 5)],
    )
    assert r["status"] == "balanced"
    assert r["total_out"] == r["total_in"] == 15


def test_unknown_destination_warns_and_unbalanced():
    """许可去向不在收车表中:给出提示, 且该车次无处可去导致配不平。"""
    r = reconcile(
        [dep("甲", 10, ["东", "鬼场"]), dep("乙", 5, ["南"])],
        [rec("东", 5), rec("南", 10)],
    )
    assert r["status"] == "unbalanced"
    assert r["unknown_sites"] == ["鬼场"]
    assert [g["site"] for g in r["group_sites"]] == ["南"]
    assert r["deficit"] == 5


def test_site_without_supplier():
    """有场收车但无任何标段获准送往。"""
    r = reconcile(
        [dep("甲", 10, ["东"])],
        [rec("东", 5), rec("西", 5)],
    )
    assert r["status"] == "unbalanced"
    assert [g["site"] for g in r["group_sites"]] == ["西"]
    assert r["supply_sections"] == []
    assert r["available"] == 0 and r["deficit"] == 5
