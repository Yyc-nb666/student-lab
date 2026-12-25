"""借还业务：本地 SQLite 持久化和规则校验。

约定：
- 借出、归还都以老师实际交付 / 点收的时刻为签认时间，由本模块写入，不可事后改写借出时间。
- 点收两栏都空 = 还没收回；约定归还日空 = 归期未知。
- 型号和归位位置不参与判断设备是否在柜，只看登记簿的点收栏。
"""
from __future__ import annotations

import csv
import os
import sqlite3
from datetime import date, datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_DB = Path(os.environ.get("BORROW_DB") or DATA_DIR / "borrow.db")
DEVICES_CSV = BASE_DIR / "值班资料" / "设备台账.csv"
LEDGER_CSV = BASE_DIR / "值班资料" / "借用登记簿.csv"

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    asset_no      TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    model         TEXT NOT NULL,
    home_location TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS loans (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    page_row       TEXT UNIQUE,          -- 登记簿页码行号，导入时用；新借出为空
    asset_no       TEXT NOT NULL REFERENCES devices(asset_no),
    borrower       TEXT NOT NULL,
    purpose        TEXT,
    loan_at        TEXT NOT NULL,        -- 借出签认时间
    loan_teacher   TEXT NOT NULL,        -- 借出经手老师
    due_date       TEXT,                 -- 约定归还日，空表示没有约定
    return_at      TEXT,                 -- 点收签认时间，空表示尚未收回
    return_teacher TEXT
);
CREATE INDEX IF NOT EXISTS idx_loans_asset ON loans(asset_no);
"""


class BusinessError(Exception):
    """业务规则不允许这次操作。"""


def connect(db_path=None):
    path = Path(db_path or DEFAULT_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _stamp(moment=None):
    moment = moment or datetime.now()
    if isinstance(moment, datetime):
        return moment.strftime("%Y-%m-%d %H:%M")
    return str(moment)


def _read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as handle:
        return [{k.strip(): (v or "").strip() for k, v in row.items()}
                for row in csv.DictReader(handle)]


def rebuild_from_csv(conn, devices_csv=DEVICES_CSV, ledger_csv=LEDGER_CSV):
    """按两份 CSV 重建本地库，得到一个干净的接班状态。"""
    devices = _read_csv(devices_csv)
    rows = _read_csv(ledger_csv)
    conn.execute("DELETE FROM loans")
    conn.execute("DELETE FROM devices")
    conn.executemany(
        "INSERT INTO devices(asset_no,name,model,home_location) VALUES(?,?,?,?)",
        [(d["资产编号"], d["设备名称"], d["型号或套件标识"], d["归位位置"]) for d in devices],
    )
    conn.executemany(
        "INSERT INTO loans(page_row,asset_no,borrower,purpose,loan_at,loan_teacher,"
        "due_date,return_at,return_teacher) VALUES(?,?,?,?,?,?,?,?,?)",
        [(r["登记页码行号"], r["资产编号"], r["借用人（化名）"], r["用途"] or None,
          r["借出签认时间"], r["经手老师"], r["约定归还日"] or None,
          r["点收签认时间"] or None, r["点收老师"] or None) for r in rows],
    )
    conn.commit()
    return {"devices": len(devices), "loans": len(rows)}


def all_devices(conn):
    return conn.execute("SELECT * FROM devices ORDER BY asset_no").fetchall()


def find_out(conn, asset_no):
    """该设备当前那笔尚未点收的记录；不在外返回 None。"""
    return conn.execute(
        "SELECT * FROM loans WHERE asset_no=? AND return_at IS NULL "
        "ORDER BY id DESC LIMIT 1", (asset_no,)
    ).fetchone()


def lend(conn, asset_no, borrower, teacher, purpose=None, due_date=None, moment=None):
    asset_no = (asset_no or "").strip()
    borrower = (borrower or "").strip()
    teacher = (teacher or "").strip()
    if not conn.execute("SELECT 1 FROM devices WHERE asset_no=?", (asset_no,)).fetchone():
        raise BusinessError(f"资产编号“{asset_no}”不在设备台账里，请按实物贴纸核对。")
    if not borrower:
        raise BusinessError("借用人不能为空。")
    if not teacher:
        raise BusinessError("借出必须有经手老师签认。")
    due_date = (due_date or "").strip() or None
    if due_date:
        try:
            due_date = date.fromisoformat(due_date).isoformat()
        except ValueError as exc:
            raise BusinessError(f"约定归还日“{due_date}”不是 YYYY-MM-DD 格式。") from exc
    current = find_out(conn, asset_no)
    if current is not None:
        raise BusinessError(
            f"{asset_no} 尚未点收收回（{current['borrower']} 于 {current['loan_at']} 借出），不能再次借出。")
    cursor = conn.execute(
        "INSERT INTO loans(asset_no,borrower,purpose,loan_at,loan_teacher,due_date) "
        "VALUES(?,?,?,?,?,?)",
        (asset_no, borrower, (purpose or "").strip() or None, _stamp(moment), teacher, due_date),
    )
    conn.commit()
    return cursor.lastrowid


def receive(conn, asset_no, teacher, moment=None):
    """点收归还：只有当前在外的设备可以点收，点收不改借出时间。"""
    asset_no = (asset_no or "").strip()
    teacher = (teacher or "").strip()
    if not teacher:
        raise BusinessError("点收必须有老师签认。")
    loan = find_out(conn, asset_no)
    if loan is None:
        raise BusinessError(f"{asset_no} 当前不在外，没有可点收的记录。")
    stamp = _stamp(moment)
    if stamp < loan["loan_at"]:
        raise BusinessError("点收时间不能早于借出签认时间。")
    conn.execute("UPDATE loans SET return_at=?, return_teacher=? WHERE id=?",
                 (stamp, teacher, loan["id"]))
    conn.commit()
    return loan["id"]


def out_list(conn):
    return conn.execute(
        "SELECT l.id,l.asset_no,d.name,d.model,d.home_location,l.borrower,l.purpose,"
        "l.loan_at,l.loan_teacher,l.due_date FROM loans l JOIN devices d USING(asset_no) "
        "WHERE l.return_at IS NULL "
        "ORDER BY (l.due_date IS NULL), l.due_date, l.asset_no"
    ).fetchall()


def overdue_list(conn, today=None):
    day = today.isoformat() if hasattr(today, "isoformat") else str(today or date.today().isoformat())
    return [row for row in out_list(conn) if row["due_date"] and row["due_date"] < day]


def device_history(conn, asset_no):
    return conn.execute(
        "SELECT * FROM loans WHERE asset_no=? ORDER BY loan_at, id", (asset_no,)
    ).fetchall()


def device_state(conn, asset_no):
    return "在外" if find_out(conn, asset_no) else "在柜"


if __name__ == "__main__":
    connection = connect()
    try:
        counts = rebuild_from_csv(connection)
        outside = out_list(connection)
    finally:
        connection.close()
    print(f"已按两份 CSV 重建 {DEFAULT_DB}："
          f"设备 {counts['devices']} 台，登记 {counts['loans']} 笔，在外 {len(outside)} 台")
