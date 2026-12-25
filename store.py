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

SCORE_BASE = 100        # 信誉分满分
OVERDUE_PENALTY = 10    # 每笔逾期扣分
MIN_SCORE = 60          # 低于此分不再借出
DAMAGE_PENALTY = 30     # 损坏扣分
LOSS_PENALTY = 50       # 丢失扣分
BONUS_EVERY = 3         # 连续按时点收多少笔给一次奖励
BONUS_STEP = 5          # 每次奖励加分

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
CREATE TABLE IF NOT EXISTS incidents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_no    TEXT NOT NULL REFERENCES devices(asset_no),
    borrower    TEXT NOT NULL,
    kind        TEXT NOT NULL,           -- 损坏 / 丢失
    note        TEXT,
    occurred_at TEXT NOT NULL,
    teacher     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS adjustments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    borrower   TEXT NOT NULL,
    delta      INTEGER NOT NULL,         -- 正数加分、负数扣分
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    teacher    TEXT NOT NULL
);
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


def on_time_streak(conn, borrower):
    """从最近一笔往前数，连续按时点收的笔数；未点收或逾期即中断。"""
    rows = conn.execute(
        "SELECT due_date,return_at FROM loans WHERE borrower=? AND due_date IS NOT NULL "
        "ORDER BY loan_at DESC, id DESC", ((borrower or "").strip(),)).fetchall()
    streak = 0
    for row in rows:
        if row["return_at"] and row["return_at"][:10] <= row["due_date"]:
            streak += 1
        else:
            break
    return streak


def report_incident(conn, asset_no, borrower, kind, teacher, note=None, moment=None):
    """登记损坏或丢失：只追加异常事件，不改动历史借还记录。"""
    asset_no = (asset_no or "").strip()
    borrower = (borrower or "").strip()
    teacher = (teacher or "").strip()
    if not conn.execute("SELECT 1 FROM devices WHERE asset_no=?", (asset_no,)).fetchone():
        raise BusinessError(f"资产编号“{asset_no}”不在设备台账里，请按实物贴纸核对。")
    if kind not in ("损坏", "丢失"):
        raise BusinessError("异常类型只能是损坏或丢失。")
    if not borrower:
        raise BusinessError("登记异常必须写明借用人。")
    if not teacher:
        raise BusinessError("登记异常必须有老师签认。")
    cursor = conn.execute(
        "INSERT INTO incidents(asset_no,borrower,kind,note,occurred_at,teacher) VALUES(?,?,?,?,?,?)",
        (asset_no, borrower, kind, (note or "").strip() or None, _stamp(moment), teacher))
    conn.commit()
    return cursor.lastrowid


def adjust_credit(conn, borrower, delta, reason, teacher, moment=None):
    """老师手动加减信誉分：必须写明理由与经手人。"""
    borrower = (borrower or "").strip()
    reason = (reason or "").strip()
    teacher = (teacher or "").strip()
    if not borrower:
        raise BusinessError("必须指定借用人。")
    if not isinstance(delta, int) or delta == 0:
        raise BusinessError("调整分值必须是非零整数。")
    if not reason:
        raise BusinessError("手动调整必须写明理由。")
    if not teacher:
        raise BusinessError("手动调整必须有老师签认。")
    cursor = conn.execute(
        "INSERT INTO adjustments(borrower,delta,reason,created_at,teacher) VALUES(?,?,?,?,?)",
        (borrower, delta, reason, _stamp(moment), teacher))
    conn.commit()
    return cursor.lastrowid


def credit(conn, borrower, today=None):
    """按登记簿与异常事件实时推算信誉分，不写回历史记录。

    信誉分 = 100 − 逾期×10 − 损坏×30 − 丢失×50 + 连续守约奖励 + 手动调整，封顶 100、不低于 0。
    逾期口径：约定归还日已过仍未点收，或点收时间晚于约定归还日；已报丢失的设备不再按逾期重复扣分。
    """
    borrower = (borrower or "").strip()
    day = today.isoformat() if hasattr(today, "isoformat") else str(today or date.today().isoformat())
    lost = {row[0] for row in conn.execute(
        "SELECT asset_no FROM incidents WHERE borrower=? AND kind='丢失'", (borrower,))}
    late = 0
    for row in conn.execute(
            "SELECT asset_no,due_date,return_at FROM loans WHERE borrower=? AND due_date IS NOT NULL",
            (borrower,)):
        if row["return_at"] is None:
            if row["asset_no"] not in lost:
                late += row["due_date"] < day
        else:
            late += row["return_at"][:10] > row["due_date"]
    damaged = conn.execute(
        "SELECT COUNT(*) FROM incidents WHERE borrower=? AND kind='损坏'", (borrower,)).fetchone()[0]
    streak = on_time_streak(conn, borrower)
    bonus = BONUS_STEP * (streak // BONUS_EVERY)
    manual = conn.execute(
        "SELECT COALESCE(SUM(delta),0) FROM adjustments WHERE borrower=?", (borrower,)).fetchone()[0]
    score = (SCORE_BASE - OVERDUE_PENALTY * late - DAMAGE_PENALTY * damaged
             - LOSS_PENALTY * len(lost) + bonus + manual)
    score = max(0, min(SCORE_BASE, score))
    return {"borrower": borrower, "score": score, "overdue": late, "damaged": damaged,
            "lost": len(lost), "streak": streak, "bonus": bonus, "manual": manual,
            "blocked": score < MIN_SCORE}


def all_credits(conn, today=None):
    names = [row[0] for row in conn.execute("SELECT DISTINCT borrower FROM loans ORDER BY borrower")]
    return [credit(conn, name, today) for name in names]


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
    standing = credit(conn, borrower)
    if standing["blocked"]:
        raise BusinessError(
            f"{borrower} 信誉分 {standing['score']}（逾期 {standing['overdue']} 笔、"
            f"损坏 {standing['damaged']} 台、丢失 {standing['lost']} 台），"
            f"低于 {MIN_SCORE} 分，暂不借出。")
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
