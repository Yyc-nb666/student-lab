"""可复跑的验证脚本：在数据库副本上检查借还规则，不动交付数据。

用法：python selftest.py
"""
import os
import tempfile
from pathlib import Path

import ai
import store

CHECKS = []
EXPECTED_OUT = {"RB-03", "US-04", "DK-01", "MT-01", "UG-02", "TH-04", "DK-06"}


def check(name, expected, actual):
    ok = expected == actual
    CHECKS.append(ok)
    print(f"[{'通过' if ok else '失败'}] {name}：预期 {expected}，实际 {actual}")


def expect_blocked(name, action):
    try:
        action()
    except store.BusinessError as exc:
        check(name, "拦截", "拦截")
        print(f"        拦截理由：{exc}")
    else:
        check(name, "拦截", "被放行")


def run(conn):
    counts = store.rebuild_from_csv(conn)
    check("导入设备台数", 36, counts["devices"])
    check("导入登记笔数", 72, counts["loans"])
    check("接班时点在外的设备",
          EXPECTED_OUT, {r["asset_no"] for r in store.out_list(conn)})
    check("截至 2026-12-18 逾期未还",
          ["MT-01"], [r["asset_no"] for r in store.overdue_list(conn, "2026-12-18")])

    expect_blocked("未点收的设备不能再借",
                   lambda: store.lend(conn, "MT-01", "测试甲", "周未", "串口调试", "2026-12-20"))
    expect_blocked("台账里没有的编号不能借出",
                   lambda: store.lend(conn, "XX-99", "测试甲", "周未"))
    expect_blocked("借用人空着不能借出",
                   lambda: store.lend(conn, "DK-02", "  ", "周未"))
    expect_blocked("归期格式不对不能借出",
                   lambda: store.lend(conn, "DK-02", "测试甲", "周未", "串口调试", "2026/12/20"))

    returned_id = store.receive(conn, "TH-04", "陈佑楷", "2026-12-18 17:05")
    check("TH-04 点收后在外台数", 6, len(store.out_list(conn)))
    history = store.device_history(conn, "TH-04")
    check("TH-04 历史仍保留两笔", 2, len(history))
    record = [r for r in history if r["id"] == returned_id][0]
    check("TH-04 点收时间已写入", "2026-12-18 17:05", record["return_at"])
    check("TH-04 借出时间未被改写", "2026-12-17 11:22", record["loan_at"])

    expect_blocked("同一笔不能重复点收",
                   lambda: store.receive(conn, "TH-04", "陈佑楷"))
    expect_blocked("点收必须有老师签认",
                   lambda: store.receive(conn, "RB-03", " "))

    store.lend(conn, "TH-04", "测试乙", "周未", "环境采样", None, "2026-12-18 17:10")
    again = store.find_out(conn, "TH-04")
    check("归还后能再借", "测试乙", again["borrower"] if again else None)
    check("没约定归期时为未知", None, again["due_date"] if again else "无记录")

    kept = {k: os.environ.get(k) for k in
            ("COURSE_BASE_URL", "COURSE_API_KEY", "COURSE_MODEL")}
    for name in kept:
        os.environ[name] = ""
    try:
        ai.extract("借一下 DK-04")
    except ai.ExtractionError as exc:
        check("未配置模型时整理不算成功", "抛错", "抛错")
        print(f"        失败提示：{exc}")
    else:
        check("未配置模型时整理不算成功", "抛错", "返回了结果")
    finally:
        for name, value in kept.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    try:
        ai.extract("   ")
    except ai.ExtractionError:
        check("空输入被拒绝", "抛错", "抛错")
    else:
        check("空输入被拒绝", "抛错", "返回了结果")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect(Path(tmp) / "copy.db")
        try:
            run(conn)
        finally:
            conn.close()


if __name__ == "__main__":
    main()
    failed = CHECKS.count(False)
    print(f"\n共 {len(CHECKS)} 项，通过 {CHECKS.count(True)}，失败 {failed}")
    raise SystemExit(1 if failed else 0)
