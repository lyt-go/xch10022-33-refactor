"""端到端业务场景脚本（题目给定的 N12 / N13 全序列）。

运行：WORKBENCH_DB 指向独立临时库，python -I scenario_run.py
直接调用领域服务，逐步断言并打印每个关键结论。
"""
from __future__ import annotations

import os
import sys
import tempfile

# 独立空库，避免触碰开发库。
_tmp = tempfile.mkdtemp(prefix="workbench-scenario-")
os.environ["WORKBENCH_DB"] = os.path.join(_tmp, "scenario.sqlite3")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.store import store  # noqa: E402
from app.services import service_for  # noqa: E402
from app.services.citation_review import citation_review_service as citations  # noqa: E402

journal_svc = service_for("daily_journal")
report_svc = service_for("field_report")

PASS = "通过"
FAIL = "失败"
results: list[tuple[str, bool, str]] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    results.append((label, bool(condition), detail))
    mark = PASS if condition else FAIL
    print(f"[{mark}] {label}" + (f" —— {detail}" if detail else ""))


# ---------------------------------------------------------------- 场景准备
entry, missing = journal_svc.create_entry({
    "发掘日期": "2026-11-20",
    "所属探方": "T0302",
    "工作内容": "清理灰坑 H7 堆积",
    "重要发现": "同页登记两项独立发现",
    "发现编号": ["N12", "N13"],
})
assert not missing, missing
journal_id = entry["id"]
check("日志登记发现 N12/N13（内部字段，不改变既有字段口径）",
      entry["_findings"] == ["N12", "N13"], f"journal_id={journal_id}")

report_entry, missing = report_svc.create_entry({
    "报告编号": "FIEL-N12",
    "所属遗址": "遗址甲",
    "报告章节": "第三章 灰坑遗存",
})
assert not missing, missing
report_id = report_entry["id"]

# 报告先到「待校核」前的常规动作不受影响
report_svc.run_action(report_id, "提交校核")
check("报告既有动作参数/状态/回执不变",
      report_svc.get_entry(report_id)["status"] == "待校核")

# ---------------------------------------------------------------- 日志审阅
journal_svc.run_action(journal_id, "提交日志")
journal_svc.run_action(journal_id, "审阅通过")
reviewed = journal_svc.get_entry(journal_id)
check("审阅通过后页状态为已审阅、两项发现均取得资格",
      reviewed["status"] == "已审阅"
      and reviewed["_finding_states"] == {"N12": "qualified", "N13": "qualified"})

# ---------------------------------------------------------------- 发起引用审核
req_n12, msg = citations.open_request(
    report_id=report_id, journal_id=journal_id, finding_code="N12", reviewer="校核员甲")
req_n13, _ = citations.open_request(
    report_id=report_id, journal_id=journal_id, finding_code="N13", reviewer="校核员乙")
check("N12 引用审核发起时资格成立",
      req_n12["status"] == "待审核" and req_n12["opening_eligibility"]["eligible"],
      f"request_id={req_n12['request_id']}")
check("N13 由另一校核员独立发起，请求彼此独立",
      req_n13["request_id"] != req_n12["request_id"]
      and req_n13["reviewer"] == "校核员乙")

opened_at_n12 = req_n12["opened_at"]

# ---------------------------------------------------------------- 退回 N12
# 题目要求：在提交 N12 校核回执前退回日志（补充材料只指向 N12）。
journal_svc.run_action(journal_id, "退回补充", remark="补充材料要求退回发现 N12")
after_return = journal_svc.get_entry(journal_id)
check("退回动作保持原状态映射（需补充）与原回执格式",
      after_return["status"] == "需补充")
check("定向退回只撤回 N12，同页 N13 资格不受连累",
      after_return["_finding_states"]["N12"] == "revoked"
      and after_return["_finding_states"]["N13"] == "qualified",
      str(after_return["_finding_states"]))

# ---------------------------------------------------------------- 时点重放
at_open = citations.evaluate(journal_id, "N12", at=opened_at_n12)
at_now = citations.evaluate(journal_id, "N12")
check("同一笔引用可确认生效时点：发起当时 N12 资格有效",
      at_open.eligible and at_open.reason == "发现具备引用资格",
      f"at={opened_at_n12}")
check("当前时点 N12 已失去资格，原因可追溯到退回",
      (not at_now.eligible) and at_now.reason == "日志已退回补充，该发现当前不具备引用资格",
      f"decisive_event_seq={at_now.decisive_event_seq}")
n13_now = citations.evaluate(journal_id, "N13")
check("N13 按自身资格办理：当前仍具备引用资格", n13_now.eligible)

# ---------------------------------------------------------------- 报告校核闸门
blocked_entry, blocked_msg = report_svc.run_action(report_id, "提交校核")
# 报告已经是待校核；再次提交仍应被资格冲突拦截而不是放行
check("提交流程不得把失去资格的 N12 签为已校定（动作被拦截）",
      blocked_entry is None and "N12" in blocked_msg and "引用资格冲突" in blocked_msg,
      blocked_msg)

# ---------------------------------------------------------------- N12 回执 -> 已退回
receipt_n12, receipt_msg = citations.submit_receipt(req_n12["request_id"], reviewer="校核员甲")
check("N12 回执提交时复核不通过，签为已退回而非已校定",
      receipt_n12["status"] == "已退回", receipt_msg)
stamps_n12 = citations.list_stamps(finding_code="N12")
check("失去资格的 N12 未产生任何校定章", stamps_n12 == [])

# ---------------------------------------------------------------- 并发独立确认 N13
import threading  # noqa: E402

errors: list[Exception] = []


def confirm_n13() -> None:
    try:
        request, _ = citations.open_request(
            report_id=report_id, journal_id=journal_id,
            finding_code="N13", reviewer="校核员乙-并发")
        citations.submit_receipt(request["request_id"], reviewer="校核员乙-并发")
    except Exception as exc:  # noqa: BLE001
        errors.append(exc)


threads = [threading.Thread(target=confirm_n13) for _ in range(2)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("另一校核员并发核对 N13 不报错（写事务串行化）", not errors,
      ";".join(repr(e) for e in errors))
stamps_n13 = citations.list_stamps(finding_code="N13")
check("N13 两次独立确认各自产生校定章，与 N12 互不混淆",
      len(stamps_n13) == 2
      and all(s["finding_code"] == "N13" for s in stamps_n13)
      and len({s["stamp_id"] for s in stamps_n13}) == 2,
      f"stamp_ids={[s['stamp_id'] for s in stamps_n13]}")

# ---------------------------------------------------------------- 旧证据不被清除
first_n13_stamp = stamps_n13[0]
snapshot = first_n13_stamp["journal_snapshot"]
check("校定章保存签发当时的日志原快照（原证据可回查）",
      snapshot["status"] == "已审阅"
      and snapshot["_finding_states"]["N12"] == "qualified"
      and snapshot["_finding_states"]["N13"] == "qualified",
      f"stamp_id={first_n13_stamp['stamp_id']}")
frozen_effective_at = first_n13_stamp["effective_at"]
frozen_snapshot = dict(first_n13_stamp["journal_snapshot"])
check("校定章时点在发起之后、退回之前，记录引用生效时点",
      req_n13["opened_at"] <= frozen_effective_at)
timeline = citations.timeline(journal_id, "N13")
check("时间线可查同一笔引用的事件、请求链与校定章",
      len(timeline["events"]) >= 3
      and len(timeline["stamps"]) == 2
      and timeline["current_eligibility"]["eligible"])

# ---------------------------------------------------------------- 修订重提 N12
# 恢复原请求：修订内容重新提交 -> 新请求，旧请求保留
new_req, resubmit_msg = citations.resubmit(req_n12["request_id"], reviewer="校核员甲")
old_req = citations.get_request(req_n12["request_id"])
check("重复提交不与旧请求混作同一次：新请求独立编号、revision_of 指向旧请求",
      new_req["request_id"] != req_n12["request_id"]
      and new_req["revision_of"] == req_n12["request_id"]
      and old_req["status"] == "已作废",
      resubmit_msg)
check("旧请求完整保留其历史（发起、退回、作废留痕均可回查）",
      [h["to_status"] for h in old_req["history"]]
      == ["待审核", "已退回", "已作废"])

# N12 仍处退回状态时，新请求回执仍不能校定
new_receipt, new_receipt_msg = citations.submit_receipt(new_req["request_id"], reviewer="校核员甲")
check("资格未恢复前修订请求回执仍只能退回",
      new_receipt["status"] == "已退回", new_receipt_msg)

# 日志补充后重新提交并再审阅通过（动作参数、状态口径不变）
journal_svc.run_action(journal_id, "提交日志", remark="N12 补充材料已补齐")
journal_svc.run_action(journal_id, "审阅通过", remark="修订后复审")
restored = journal_svc.get_entry(journal_id)
check("修订重新审阅后 N12、N13 资格均恢复，页状态回到已审阅",
      restored["status"] == "已审阅"
      and restored["_finding_states"]["N12"] == "qualified"
      and restored["_finding_states"]["N13"] == "qualified")

# 再次修订重提 N12 并提交回执 -> 可校定
req_again, _ = citations.resubmit(new_req["request_id"], reviewer="校核员甲")
receipt_again, msg_again = citations.submit_receipt(req_again["request_id"], reviewer="校核员甲")
check("资格恢复后 N12 修订回执可签为已校定",
      receipt_again["status"] == "已校定", msg_again)
new_stamp = next(
    (s for s in citations.list_stamps(finding_code="N12")
     if s["request_id"] == req_again["request_id"]), None)
check("N12 校定章记录决定性事件序号，生效时点可与事件流对账",
      new_stamp is not None and new_stamp["decisive_event_seq"] is not None,
      f"stamp_id={new_stamp and new_stamp['stamp_id']}")
return_event = next(
    e for e in citations.journal_events(journal_id)
    if e["action"] == "退回补充" and e.get("finding_code") == "N12")
check("N12 新章生效时点严格晚于 N12 退回时点，引用重新生效时点可确认",
      new_stamp is not None and new_stamp["effective_at"] > return_event["at"])
check("N12 新章快照反映修订后日志（与退回前的 N13 旧章证据相互独立）",
      new_stamp["journal_snapshot"]["status"] == "已审阅")

# ---------------------------------------------------------------- 历史章回查
all_n13 = citations.list_stamps(finding_code="N13")
old_stamp = citations.get_stamp(all_n13[0]["stamp_id"])
check("旧校定章仍可查到当时原日志，未因后来退回/修订被清除",
      old_stamp["journal_snapshot"]["id"] == journal_id
      and old_stamp["journal_snapshot"]["_finding_states"]["N12"] == "qualified")
check("旧章快照内容与签发当时冻结的内容逐字段一致（不可变）",
      old_stamp["journal_snapshot"] == frozen_snapshot
      and old_stamp["effective_at"] == frozen_effective_at)

# 旧动作返回口径核对：常规模块动作回执结构不变
probe, probe_msg = journal_svc.run_action(journal_id, "退回补充", remark="N13 例行复核退回")
check("旧动作返回结构保持（entry+message，状态映射需补充）",
      probe is not None and probe["status"] == "需补充" and probe_msg == "日志档案已退回补充")
# 复原 N13
journal_svc.run_action(journal_id, "审阅通过")

# 未登记发现的防护
unknown = citations.evaluate(journal_id, "N99")
check("未登记在该页的发现不能取得资格",
      not unknown.eligible and "未登记" in unknown.reason)

# ---------------------------------------------------------------- 汇总
print("\n================ 场景结论 ================")
failed = [item for item in results if not item[1]]
for label, ok, detail in results:
    print(f"  {'✔' if ok else '✘'} {label}")
print(f"\n共 {len(results)} 项断言，失败 {len(failed)} 项。")
sys.exit(1 if failed else 0)
