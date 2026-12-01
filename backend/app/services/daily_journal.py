"""发掘日志领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

引用资格相关的日志核验不在本类内自行判断，统一委托
``citation_review_service`` 与 ``app.domain.citation_policy``。
本类只负责：

- 日志页登记的发现编号（N12、N13……）落为内部字段，不改变 LIST_FIELDS
  与导出列的既有口径；
- 「退回补充」可经动作已有的 remark 指定发现编号，实现只撤回该发现的资格，
  动作名、动作参数、目标状态（需补充）与回执格式保持不变；
- 每次动作落账后追加一条 journal_events，带时点与当时快照，供引用资格按时点重放。
"""
from __future__ import annotations

from typing import Any

from app.domain.citation_policy import (
    QUALIFIED,
    RETURN_ACTION,
    REVIEW_PASS_ACTION,
    REVOKED,
    parse_finding_codes,
)
from app.services.base import BaseModuleService
from app.services.citation_review import citation_review_service


class DailyJournalService(BaseModuleService):
    MODULE = "daily_journal"
    ENTITY = "日志档案"
    OPERATION_TERM = "提交日志"
    ACTION_HOLD = None
    LIST_FIELDS = ["发掘日期", "所属探方", "工作内容", "重要发现", "环境条件", "记录人", "到场人员", "备注说明"]
    REQUIRED_FIELDS = ["发掘日期", "所属探方", "工作内容"]
    STATUS_ORDER = ["待填写", "已填写", "已审阅", "需补充"]
    ACTION_RULES = {"提交日志": "已填写", "审阅通过": "已审阅", "退回补充": "需补充"}
    NEGATIVE_ACTIONS = []

    def _after_create(
        self, entry: dict[str, Any], values: dict[str, Any], remark: str | None
    ) -> None:
        findings = parse_finding_codes(values)
        entry["_findings"] = findings
        entry["_finding_states"] = {code: None for code in findings}

    def _after_action(
        self, entry: dict[str, Any], action: str, remark: str | None
    ) -> None:
        findings = entry.setdefault("_findings", [])
        states = entry.setdefault("_finding_states", {})
        for code in findings:
            states.setdefault(code, None)

        target_code = self._target_finding(remark, findings)
        if action == REVIEW_PASS_ACTION:
            for code in findings:
                states[code] = QUALIFIED
        elif action == RETURN_ACTION:
            if target_code is not None:
                # 补充材料只指向这一份发现：仅撤回它，同页 N13 等独立发现保持资格。
                states[target_code] = REVOKED
            else:
                for code in findings:
                    states[code] = REVOKED

        # 动作先落账、事件后追加；事件快照即当前日志行，历史章读取的是章内快照。
        citation_review_service.record_journal_event(
            journal_id=entry["id"],
            action=action,
            snapshot=entry,
            finding_code=target_code,
            remark=remark,
        )

    @staticmethod
    def _target_finding(
        remark: str | None, findings: list[str]
    ) -> str | None:
        """从已有 remark 中解析被退回的发现编号；未登记的编号不产生定向撤回。"""
        if not remark:
            return None
        text = remark.strip()
        if text in findings:
            return text
        for code in findings:
            if code in text:
                return code
        return None
