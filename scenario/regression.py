"""回归：除 daily_journal / field_report 外的 16 个模块，逐模块走登记+全部动作。

校验：登记回执、动作回执 message 口径、状态映射、列表分页结构均与改动前一致。
"""
from __future__ import annotations

import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="workbench-regress-")
os.environ["WORKBENCH_DB"] = os.path.join(_tmp, "regress.sqlite3")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.services import SERVICES  # noqa: E402

fails: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    print(f"[{'通过' if condition else '失败'}] {label} {detail}")
    if not condition:
        fails.append(label)


for key, service in SERVICES.items():
    values = {field: f"{key}-回归值" for field in service.REQUIRED_FIELDS}
    entry, missing = service.create_entry(values)
    check(f"{key} 登记成功且无缺失字段", entry is not None and not missing)
    if entry is None:
        continue
    check(f"{key} 新行初始状态为状态链首项",
          entry["status"] == service.STATUS_ORDER[0]
          and entry["pending"] is True and entry["abnormal"] is False)

    for index, (action, target) in enumerate(service.ACTION_RULES.items(), start=1):
        result, message = service.run_action(entry["id"], action)
        check(
            f"{key} 动作「{action}」回执口径与状态映射",
            result is not None
            and message == f"{service.ENTITY}已{action}"
            and result["status"] == target,
            f"-> {target}",
        )

    items, total = service.list_entries(page=1, size=5)
    check(f"{key} 列表分页结构不变",
          isinstance(items, list) and total >= 1 and len(items) <= 5)
    fetched = service.get_entry(entry["id"])
    check(f"{key} 单条读取口径不变", fetched is not None and fetched["id"] == entry["id"])

# 基类新增的 remark 透传对普通模块是可选参数，旧调用方式仍可用
sample = SERVICES["artifact_register"]
entry, _ = sample.create_entry({field: "x" for field in sample.REQUIRED_FIELDS})
result, message = sample.run_action(entry["id"], next(iter(sample.ACTION_RULES)))
check("无 remark 的旧式动作调用完全兼容", result is not None and "已" in message)

# daily_journal 不带发现编号的传统登记仍工作（_findings 为空列表而非报错）
journal_svc = SERVICES["daily_journal"]
plain, missing = journal_svc.create_entry({
    "发掘日期": "2026-11-22", "所属探方": "T1", "工作内容": "无发现编号的普通日志"})
check("无发现编号的日志登记兼容旧数据形态",
      plain is not None and plain["_findings"] == [] and not missing)
journal_svc.run_action(plain["id"], "提交日志")
journal_svc.run_action(plain["id"], "审阅通过")
journal_svc.run_action(plain["id"], "退回补充")  # 无 remark 的整页退回
check("无发现编号时整页退回不报错、状态为需补充",
      journal_svc.get_entry(plain["id"])["status"] == "需补充")

print(f"\n回归失败 {len(fails)} 项：{fails}")
raise SystemExit(1 if fails else 0)
