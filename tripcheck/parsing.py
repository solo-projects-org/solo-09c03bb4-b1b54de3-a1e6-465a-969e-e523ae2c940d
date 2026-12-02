"""上传表格(CSV 文本)解析。

出场表: 标段, 车次, 许可去向   (许可去向多个用 | 、 ; / 分隔)
收车表: 消纳场, 收车数
首行是中文表头时自动识别并按列名取列, 否则按上述顺序取列。
"""

import csv
import io
import re


class ParseError(ValueError):
    """表格内容不合法。"""


def _read_rows(text):
    text = (text or "").lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    if "," not in text and "\t" in text:  # 兼容制表符分隔
        text = text.replace("\t", ",")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows:
        raise ParseError("表格为空")
    return rows


def _is_int(s):
    return bool(re.fullmatch(r"\d+", s.strip()))


def _to_int(s, lineno):
    if not _is_int(s):
        raise ParseError(f"第{lineno}行: 车次/收车数须为非负整数, 实际为「{s.strip()}」")
    return int(s.strip())


def _find_col(header, aliases, default):
    for i, h in enumerate(header):
        if h.strip() in aliases:
            return i
    return default


def _split_sites(cell):
    return [s.strip() for s in re.split(r"[|、;；/]+", cell) if s.strip()]


def _parse(text, ncols, col_aliases, build):
    rows = _read_rows(text)
    header = None
    if not _is_int(rows[0][1] if len(rows[0]) > 1 else ""):
        header = rows.pop(0)
    cols = tuple(
        _find_col(header, aliases, default) if header else default
        for aliases, default in zip(col_aliases, range(ncols))
    )
    out, errors = [], []
    for lineno, r in enumerate(rows, start=2 if header else 1):
        try:
            if len(r) <= max(cols):
                raise ParseError(f"第{lineno}行: 列数不足(需要{ncols}列)")
            out.append(build(r, cols, lineno))
        except ParseError as e:
            errors.append(str(e))
    if errors:
        msg = "; ".join(errors[:5])
        if len(errors) > 5:
            msg += f" 等{len(errors)}处错误"
        raise ParseError(msg)
    if not out:
        raise ParseError("表格没有数据行")
    return out


def parse_departures(text):
    """解析出场表 -> [{"section", "trips", "sites"}]"""

    def build(r, cols, lineno):
        section = r[cols[0]].strip()
        if not section:
            raise ParseError(f"第{lineno}行: 标段为空")
        trips = _to_int(r[cols[1]], lineno)
        sites = _split_sites(r[cols[2]])
        if not sites:
            raise ParseError(f"第{lineno}行: 许可去向为空")
        return {"section": section, "trips": trips, "sites": sites}

    return _parse(
        text,
        3,
        [
            {"标段", "标段名称", "section"},
            {"车次", "出场车次", "车次数", "trips"},
            {"许可去向", "许可消纳场", "去向", "消纳场"},
        ],
        build,
    )


def parse_receipts(text):
    """解析收车表 -> [{"site", "count"}]"""

    def build(r, cols, lineno):
        site = r[cols[0]].strip()
        if not site:
            raise ParseError(f"第{lineno}行: 消纳场为空")
        return {"site": site, "count": _to_int(r[cols[1]], lineno)}

    return _parse(
        text,
        2,
        [
            {"消纳场", "场地", "场", "site"},
            {"收车数", "收车", "收车车次", "数量", "车次", "count"},
        ],
        build,
    )
