"""SQLite 存储:上传版本、核对记录、已发布日报。"""

import sqlite3

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    biz_date TEXT NOT NULL,              -- 业务日期 YYYY-MM-DD
    kind TEXT NOT NULL CHECK (kind IN ('departures', 'receipts')),
    uploaded_at TEXT NOT NULL,
    source TEXT,                         -- 文件名 / 粘贴 / 样例
    payload TEXT NOT NULL                -- JSON 行数据
);
CREATE INDEX IF NOT EXISTS idx_uploads_date_kind ON uploads (biz_date, kind, id);

CREATE TABLE IF NOT EXISTS reconciliations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    biz_date TEXT NOT NULL,
    departures_upload_id INTEGER NOT NULL,  -- 核对时点的出场表版本
    receipts_upload_id INTEGER NOT NULL,    -- 核对时点的收车表版本
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,                   -- balanced / unbalanced / total_mismatch
    detail TEXT NOT NULL                    -- JSON 核对结果
);
CREATE INDEX IF NOT EXISTS idx_recon_date ON reconciliations (biz_date, id);

CREATE TABLE IF NOT EXISTS reports (
    biz_date TEXT PRIMARY KEY,              -- 同日唯一, 发布成功即替换
    reconciliation_id INTEGER NOT NULL,
    published_at TEXT NOT NULL,
    detail TEXT NOT NULL                    -- JSON 日报快照
);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DB_PATH"])
        g.db.row_factory = sqlite3.Row
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    # WAL: 读写不互斥, 核对计算/页面读取期间不阻塞同日更表与发布
    conn.execute("PRAGMA journal_mode=WAL")
    conn.commit()
    conn.close()
