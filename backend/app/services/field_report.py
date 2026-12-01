"""田野报告领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

报告提交校核本身仍是本模块的动作（动作名、参数、状态、回执格式不变），但
「引用的发现是否仍有资格」统一调用引用审核领域的可复用判定，不在报告模块内
复制日志状态规则：

- 提交校核时，凡绑定到本报告、仍在审核中的引用请求，其发现已失去资格的，
  整笔校核被挡住并指明冲突发现，流程不得把它签为已校定；
- 引用审核请求的发起、回执、校定章由 citation_review 服务与独立路由办理，
  报告模块只做资格闸门与状态流转。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.citation_review import citation_review_service


class FieldReportService(BaseModuleService):
    MODULE = "field_report"
    ENTITY = "报告档案"
    OPERATION_TERM = "提交校核"
    ACTION_HOLD = None
    LIST_FIELDS = ["报告编号", "所属遗址", "报告章节", "编写人", "校核人", "审定人", "报告状态", "备注说明"]
    REQUIRED_FIELDS = ["报告编号", "所属遗址", "报告章节"]
    STATUS_ORDER = ["编写中", "待校核", "待审定", "已发布"]
    ACTION_RULES = {"提交校核": "待校核", "审定通过": "待审定", "批准发布": "已发布"}
    NEGATIVE_ACTIONS = []

    def _run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action == "提交校核":
            conflict = self._citation_conflict(entry_id)
            if conflict is not None:
                return None, conflict
        return super()._run_action(entry_id, action, remark)

    @staticmethod
    def _citation_conflict(report_id: int) -> str | None:
        pending = citation_review_service.list_requests(
            report_id=report_id, status_filter="待审核"
        )
        blocked: list[str] = []
        for request in pending:
            result = citation_review_service.evaluate(
                request["journal_id"], request["finding_code"]
            )
            if not result.eligible:
                blocked.append(
                    f"发现{request['finding_code']}（请求{request['request_id']}，"
                    f"{result.reason}）"
                )
        if blocked:
            return (
                "提交校核被引用资格冲突拦截："
                + "、".join(blocked)
                + "；退回补充与报告引用资格冲突，须先办结退回或重新提交修订"
            )
        return None
