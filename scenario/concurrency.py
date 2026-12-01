"""并发与防护测试：同一请求并发回执只能落章一次；已作废请求不能再分叉。"""
from __future__ import annotations

import os
import sys
import tempfile
import threading

_tmp = tempfile.mkdtemp(prefix="workbench-conc-")
os.environ["WORKBENCH_DB"] = os.path.join(_tmp, "conc.sqlite3")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.services import service_for  # noqa: E402
from app.services.citation_review import (  # noqa: E402
    ReviewError,
    citation_review_service as citations,
)

journal_svc = service_for("daily_journal")
report_svc = service_for("field_report")
fails: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    print(f"[{'通过' if condition else '失败'}] {label} {detail}")
    if not condition:
        fails.append(label)


entry, _ = journal_svc.create_entry({
    "发掘日期": "2026-11-23", "所属探方": "T9", "工作内容": "并发测试",
    "发现编号": ["N21", "N22"]})
jid = entry["id"]
report, _ = report_svc.create_entry({
    "报告编号": "FIEL-C", "所属遗址": "遗址乙", "报告章节": "附录"})
rid = report["id"]
journal_svc.run_action(jid, "提交日志")
journal_svc.run_action(jid, "审阅通过")

req, _ = citations.open_request(
    report_id=rid, journal_id=jid, finding_code="N21", reviewer="甲")

# 同一请求 8 个线程并发提交回执，期望恰有 1 个成功、其余被「不能重复提交」拦截
outcomes: list[tuple[bool, str]] = []
lock = threading.Lock()


def worker() -> None:
    try:
        obj, msg = citations.submit_receipt(req["request_id"], reviewer="甲")
        with lock:
            outcomes.append((True, msg))
    except ReviewError as exc:
        with lock:
            outcomes.append((False, str(exc)))


threads = [threading.Thread(target=worker) for _ in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()

success = [item for item in outcomes if item[0]]
rejected = [item for item in outcomes if not item[0]]
check("并发回执恰好成功 1 次", len(success) == 1, f"成功 {len(success)} 次")
check("其余并发回执全部被重复提交拦截",
      len(rejected) == 7 and all("不能重复提交" in m for _, m in rejected))
check("校定章恰好签发 1 枚，无重复签章",
      len(citations.list_stamps(finding_code="N21")) == 1)
final = citations.get_request(req["request_id"])
check("请求最终状态为已校定", final["status"] == "已校定")

# 已校定请求再交回执仍被拦截
try:
    citations.submit_receipt(req["request_id"])
    again_msg = "未拦截"
    raised = False
except ReviewError as exc:
    again_msg = str(exc)
    raised = True
check("已校定请求不能再交回执", raised and "不能重复提交" in again_msg)

# 修订链防护：resubmit 一次后旧请求作废，再次 resubmit 旧请求被拒
new_req, _ = citations.resubmit(req["request_id"], reviewer="甲")
check("修订产生独立新请求并指向旧请求",
      new_req["request_id"] != req["request_id"]
      and new_req["revision_of"] == req["request_id"])
try:
    citations.resubmit(req["request_id"], reviewer="甲")
    dead_msg, raised = "未拦截", False
except ReviewError as exc:
    dead_msg, raised = str(exc), True
check("已作废请求不能再次修订分叉", raised and "已作废" in dead_msg, dead_msg)

# 不存在的修订来源
try:
    citations.open_request(
        report_id=rid, journal_id=jid, finding_code="N22", revision_of=999)
    bad_msg, raised = "未拦截", False
except ReviewError as exc:
    bad_msg, raised = str(exc), True
check("引用不存在的原请求被拒绝", raised and "不存在" in bad_msg)

print(f"\n并发/防护测试失败 {len(fails)} 项：{fails}")
raise SystemExit(1 if fails else 0)
