"""引用资格业务判定。

发掘日志办理审阅与田野报告提交校核是两个模块各自的动作，但「某条发现能否被报告引用」
是同一项业务判定。两处模块服务都调用本模块的纯函数，判定口径不允许各自复制。

判定语义
========
1. 引用单位是日志页上的「发现」（如 N12、N13），不是整页日志。
2. 发现的资格只由追加式日志事件（journal_events）决定，可按任意时点 ``at`` 重放：
   - 「审阅通过」使该页当时登记的全部发现具备资格；
   - 带发现编号的「退回补充」只撤回该发现的资格，同页其他发现（如 N13）不受连累；
   - 不带发现编号的整页退回撤回全部发现的资格；
   - 后续修订重新审阅通过，发现重新具备资格，但历史校定章不被改写。
3. 后来退回不得清除原证据：校定章保存签发时点的日志快照，资格重放只回答
   「在那个时点是否有效」，不追溯修改已签发的章。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

# 发现资格状态（记录在日志行内部的 _finding_states，仅作现行视图，权威来源是事件流）。
QUALIFIED = "qualified"
REVOKED = "revoked"

# 动作名与两个模块的 ACTION_RULES 保持一致，不在此另造动作。
REVIEW_PASS_ACTION = "审阅通过"
RETURN_ACTION = "退回补充"

# 判定回执原因码（中文原因短语直接面向动作回执 message）。
REASON_JOURNAL_MISSING = "引用的日志不存在或已归档"
REASON_FINDING_UNDECLARED = "发现未登记在该日志页"
REASON_NOT_REVIEWED = "日志尚未审阅通过，发现不具备引用资格"
REASON_RETURNED = "日志已退回补充，该发现当前不具备引用资格"
REASON_AT_TIME_INEFFECTIVE = "引用时点该发现尚未取得引用资格"
REASON_ELIGIBLE = "发现具备引用资格"


@dataclass(frozen=True)
class Eligibility:
    """一次引用资格判定的完整结论，可直接进入引用审核请求与动作回执。"""

    eligible: bool
    reason: str
    journal_id: int
    finding_code: str
    at: str | None
    journal_status: str | None = None
    finding_state: str | None = None
    decisive_event_seq: int | None = None
    evidence_snapshot: dict[str, Any] | None = field(default=None, compare=False)

    def as_dict(self) -> dict[str, Any]:
        return {
            "eligible": self.eligible,
            "reason": self.reason,
            "journal_id": self.journal_id,
            "finding_code": self.finding_code,
            "at": self.at,
            "journal_status": self.journal_status,
            "finding_state": self.finding_state,
            "decisive_event_seq": self.decisive_event_seq,
        }


def parse_finding_codes(values: dict[str, Any]) -> list[str]:
    """从登记/更新参数中解析发现编号；兼容列表与逗号分隔字符串，不新增动作参数。"""
    raw = values.get("发现编号") or values.get("_findings")
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = raw
    else:
        items = str(raw).replace("，", ",").split(",")
    seen: list[str] = []
    for item in items:
        code = str(item).strip()
        if code and code not in seen:
            seen.append(code)
    return seen


def journal_snapshot(entry: dict[str, Any]) -> dict[str, Any]:
    """校定章证据快照：完整复制签发当时的日志行，后续退回不影响已存快照。"""
    return json_safe_clone(entry)


def json_safe_clone(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: json_safe_clone(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe_clone(item) for item in value]
    return value


def _events_for_journal(events: Iterable[dict[str, Any]], journal_id: int) -> list[dict[str, Any]]:
    scoped = [event for event in events if event.get("journal_id") == journal_id]
    return sorted(scoped, key=lambda event: (event.get("at", ""), event.get("seq", 0)))


def replay_finding_state(
    events: Iterable[dict[str, Any]],
    journal_id: int,
    finding_code: str,
    at: str | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    """重放事件流，返回 ``(资格状态, 决定性事件)``。

    ``at`` 给定时只采用不晚于该时点的事件，从而回答「同一笔引用在该时点是否生效」。
    """
    state: str | None = None
    decisive: dict[str, Any] | None = None
    for event in _events_for_journal(events, journal_id):
        if at is not None and event.get("at") and event["at"] > at:
            break
        action = event.get("action")
        target = event.get("finding_code")
        if action == REVIEW_PASS_ACTION:
            # 审阅通过按页生效：快照中登记的发现全部取得资格。
            declared = (event.get("snapshot") or {}).get("_findings") or []
            if not declared or finding_code in declared:
                state = QUALIFIED
                decisive = event
        elif action == RETURN_ACTION:
            if target is None or target == finding_code:
                state = REVOKED
                decisive = event
            # 退回的是别的发现：本发现状态保持不变（N13 不被 N12 的退回连累）。
    return state, decisive


def evaluate_eligibility(
    journal: dict[str, Any] | None,
    events: Iterable[dict[str, Any]],
    journal_id: int,
    finding_code: str,
    at: str | None = None,
) -> Eligibility:
    """可复用的引用资格判定入口，日志审阅与报告校核共用。"""
    if journal is None:
        return Eligibility(False, REASON_JOURNAL_MISSING, journal_id, finding_code, at)

    declared = journal.get("_findings") or []
    if finding_code not in declared:
        return Eligibility(
            False, REASON_FINDING_UNDECLARED, journal_id, finding_code, at,
            journal_status=journal.get("status"),
        )

    state, decisive = replay_finding_state(events, journal_id, finding_code, at)

    # 没有可重放事件（历史数据或尚未走过动作）时，回退到日志现行视图。
    if state is None and at is None:
        state = (journal.get("_finding_states") or {}).get(finding_code)
    if state is None and at is None and journal.get("status") == "已审阅":
        state = QUALIFIED

    if state == QUALIFIED:
        # 证据快照取自资格生效事件（审阅通过）冻结的当时日志；
        # 没有事件可依时才回退现行行，保证后来的退回不会污染旧证据。
        if decisive is not None and decisive.get("snapshot"):
            evidence = json_safe_clone(decisive["snapshot"])
        else:
            evidence = journal_snapshot(journal)
        return Eligibility(
            True, REASON_ELIGIBLE, journal_id, finding_code, at,
            journal_status=journal.get("status"),
            finding_state=state,
            decisive_event_seq=decisive.get("seq") if decisive else None,
            evidence_snapshot=evidence,
        )
    if state == REVOKED:
        reason = REASON_AT_TIME_INEFFECTIVE if at is not None else REASON_RETURNED
    else:
        reason = REASON_AT_TIME_INEFFECTIVE if at is not None else REASON_NOT_REVIEWED
    return Eligibility(
        False, reason, journal_id, finding_code, at,
        journal_status=journal.get("status"),
        finding_state=state,
        decisive_event_seq=decisive.get("seq") if decisive else None,
    )
