"""引用审核领域服务。

把涉及引用资格的日志核验收拢在此：报告提交校核与日志审阅动作都通过本服务发起
引用审核，而不是各自实现资格判断。底层资格判定复用
``app.domain.citation_policy``，本服务负责：

- 逐次引用审核请求（citation_requests）：重复提交生成新请求，旧请求原样保留，
  通过 ``revision_of`` 串起修订链，绝不把两次审核混作同一次；
- 校定章（citation_stamps）：只在回执提交、资格仍然成立时签发，保存签发时点
  与日志原快照；退回日志不会清除或改写已签发的章；
- 日志事件（journal_events）：日志模块每次动作追加一条带时点的事件，支撑
  「同一笔引用在什么时点生效」的重放确认。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.domain.citation_policy import (
    Eligibility,
    evaluate_eligibility,
    json_safe_clone,
    journal_snapshot,
)
from app.store import store

# 状态名与状态类别：失败类别供路由区分「资源不存在」与「状态冲突」。
STAMP_STATUS_ISSUED = "已校定"
RETURNED_STATUS = "已退回"

NOT_FOUND = "not_found"
CONFLICT = "conflict"


class ReviewError(Exception):
    """引用审核领域错误：code 供路由选择 HTTP 状态，message 进入回执详情。"""

    def __init__(self, message: str, code: str = CONFLICT) -> None:
        super().__init__(message)
        self.code = code


class MonotonicClock:
    """可注入时钟：同一微秒内连续取时也严格递增，保证事件顺序可重放。"""

    def __init__(self) -> None:
        self._last = ""

    def now(self) -> str:
        text = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        if text <= self._last:
            date_part, _, frac_zone = self._last.partition(".")
            frac, _, zone = frac_zone.partition("+")
            text = f"{date_part}.{int(frac) + 1:06d}+{zone}"
        self._last = text
        return text


class CitationReviewService:
    MODULE = "citation_review"
    ENTITY = "引用审核请求"

    def __init__(self) -> None:
        self.clock = MonotonicClock()

    # ---- 台账读取（供两个模块与路由共用的读取口径） ----

    def journal_events(self, journal_id: int | None = None) -> list[dict[str, Any]]:
        events = store.ledger_rows("journal_events")
        if journal_id is None:
            return events
        return [event for event in events if event.get("journal_id") == journal_id]

    def list_requests(
        self, *, report_id: int | None = None, status_filter: str | None = None
    ) -> list[dict[str, Any]]:
        requests = store.ledger_rows("citation_requests")
        if report_id is not None:
            requests = [req for req in requests if req.get("report_id") == report_id]
        if status_filter:
            requests = [req for req in requests if req.get("status") == status_filter]
        return requests

    def get_request(self, request_id: int) -> dict[str, Any] | None:
        return next(
            (req for req in store.ledger_rows("citation_requests")
             if req.get("request_id") == request_id),
            None,
        )

    def list_stamps(self, *, finding_code: str | None = None) -> list[dict[str, Any]]:
        stamps = store.ledger_rows("citation_stamps")
        if finding_code is None:
            return stamps
        return [stamp for stamp in stamps if stamp.get("finding_code") == finding_code]

    def get_stamp(self, stamp_id: int) -> dict[str, Any] | None:
        return next(
            (stamp for stamp in store.ledger_rows("citation_stamps")
             if stamp.get("stamp_id") == stamp_id),
            None,
        )

    def timeline(self, journal_id: int, finding_code: str) -> dict[str, Any]:
        """同一笔引用的生效时点确认：事件流、请求链与校定章各自带时点。"""
        journal = store.find("daily_journal", journal_id)
        events = self.journal_events(journal_id)
        requests = [
            req for req in self.list_requests()
            if req.get("journal_id") == journal_id
            and req.get("finding_code") == finding_code
        ]
        stamps = [
            stamp for stamp in self.list_stamps(finding_code=finding_code)
            if stamp.get("journal_id") == journal_id
        ]
        current = (
            evaluate_eligibility(journal, events, journal_id, finding_code)
            if journal is not None else None
        )
        return {
            "journal_id": journal_id,
            "finding_code": finding_code,
            "events": events,
            "requests": requests,
            "stamps": stamps,
            "current_eligibility": current.as_dict() if current else None,
        }

    # ---- 日志事件登记：由日志模块动作调用，动作参数不变 ----

    def record_journal_event(
        self,
        *,
        journal_id: int,
        action: str,
        snapshot: dict[str, Any],
        finding_code: str | None = None,
        remark: str | None = None,
    ) -> dict[str, Any]:
        with store.ledger_edit():
            events = store.ledger_rows("journal_events")
            event = {
                "seq": max((int(item.get("seq", 0)) for item in events), default=0) + 1,
                "at": self.clock.now(),
                "journal_id": journal_id,
                "action": action,
                "finding_code": finding_code,
                "journal_status": snapshot.get("status"),
                "remark": remark,
                # 深拷贝：事件是追加式历史，冻结动作发生当时的日志内容。
                "snapshot": journal_snapshot(snapshot),
            }
            return store.append_ledger("journal_events", event)

    def evaluate(
        self, journal_id: int, finding_code: str, at: str | None = None
    ) -> Eligibility:
        journal = store.find("daily_journal", journal_id)
        return evaluate_eligibility(
            journal, self.journal_events(), journal_id, finding_code, at
        )

    # ---- 引用审核请求生命周期 ----

    def open_request(
        self,
        *,
        report_id: int,
        journal_id: int,
        finding_code: str,
        reviewer: str | None = None,
        revision_of: int | None = None,
    ) -> tuple[dict[str, Any], str]:
        """发起一次引用审核。重复提交不幂等：每次都是带独立编号与时点的新请求。"""
        with store.ledger_edit():
            if revision_of is not None and self.get_request(revision_of) is None:
                raise ReviewError(
                    f"原引用审核请求 {revision_of} 不存在，不能作为修订来源",
                    NOT_FOUND,
                )
            result = self.evaluate(journal_id, finding_code)
            requests = store.ledger_rows("citation_requests")
            request = {
                "request_id": max(
                    (int(item.get("request_id", 0)) for item in requests), default=0
                ) + 1,
                "report_id": report_id,
                "journal_id": journal_id,
                "finding_code": finding_code,
                "reviewer": reviewer,
                "status": "待审核",
                "opened_at": self.clock.now(),
                "revision_of": revision_of,
                "history": [],
                "opening_eligibility": result.as_dict(),
            }
            request["history"].append({
                "at": request["opened_at"],
                "from_status": None,
                "to_status": "待审核",
                "note": "发起引用审核",
                "eligibility": result.as_dict(),
            })
            store.append_ledger("citation_requests", request)
        return request, (
            "引用审核请求已发起，发现具备引用资格"
            if result.eligible else f"引用审核请求已发起，{result.reason}"
        )

    def submit_receipt(
        self, request_id: int, *, reviewer: str | None = None, note: str | None = None
    ) -> tuple[dict[str, Any], str]:
        """提交校核回执：以提交当时的资格再判定一次，不合格只能签「已退回」。"""
        at = self.clock.now()
        with store.ledger_edit():
            # 事务内重读：写事务由 BEGIN IMMEDIATE 串行化，状态守卫以此处为准，
            # 并发回执不会双双通过「待审核」检查而重复签章。
            request = self.get_request(request_id)
            if request is None:
                raise ReviewError(
                    f"引用审核请求 {request_id} 不存在或已归档", NOT_FOUND)
            if request["status"] != "待审核":
                raise ReviewError(
                    f"引用审核请求 {request_id} 当前为「{request['status']}」，"
                    "不能重复提交回执"
                )

            result = self.evaluate(
                request["journal_id"], request["finding_code"]
            )
            if reviewer:
                request["reviewer"] = reviewer

            if not result.eligible:
                self._transition(
                    request, RETURNED_STATUS,
                    f"回执提交时复核未通过：{result.reason}", at, result,
                )
                return request, (
                    f"发现{request['finding_code']}已失去引用资格（{result.reason}），"
                    "回执按退回办理，不得签为已校定"
                )

            stamp = self._issue_stamp(request, result, at, note)
            self._transition(
                request, STAMP_STATUS_ISSUED,
                f"回执提交复核通过，签发校定章 {stamp['stamp_id']}", at, result,
            )
        return request, (
            f"发现{request['finding_code']}引用资格成立，已签发校定章"
            f" {stamp['stamp_id']}"
        )

    def resubmit(
        self,
        request_id: int,
        *,
        reviewer: str | None = None,
        journal_id: int | None = None,
        finding_code: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        """修订重提：旧请求保留并作废为历史，新请求独立编号、独立资格审核。"""
        with store.ledger_edit():
            # 事务内重读，保证「读取旧请求-作废-开新请求」是同一次串行化写事务。
            original = self.get_request(request_id)
            if original is None:
                raise ReviewError(
                    f"引用审核请求 {request_id} 不存在或已归档", NOT_FOUND)
            if original["status"] == "已作废":
                raise ReviewError(
                    f"引用审核请求 {request_id} 已作废留痕，不能再次修订；"
                    "请沿最新请求继续办理"
                )
            target_journal = journal_id or original["journal_id"]
            target_finding = finding_code or original["finding_code"]
            new_request, message = self.open_request(
                report_id=original["report_id"],
                journal_id=target_journal,
                finding_code=target_finding,
                reviewer=reviewer or original.get("reviewer"),
                revision_of=request_id,
            )
            if new_request is None:
                return None, message
            at = self.clock.now()
            self._transition(
                original, "已作废",
                f"修订内容重新提交，新请求 {new_request['request_id']} 接续办理", at,
            )
        return new_request, (
            f"原请求 {request_id} 已作废留痕，新请求 {new_request['request_id']} "
            f"独立审核；{message}"
        )

    # ---- 内部工具 ----

    def _transition(
        self,
        request: dict[str, Any],
        to_status: str,
        note: str,
        at: str,
        eligibility: Eligibility | None = None,
    ) -> None:
        history = request.setdefault("history", [])
        history.append({
            "at": at,
            "from_status": request.get("status"),
            "to_status": to_status,
            "note": note,
            "eligibility": eligibility.as_dict() if eligibility else None,
        })
        request["status"] = to_status

        # 台账整体重写：旧记录字段全部保留，只更新当前请求自身，满足追加留痕口径。
        rows = store.ledger_rows("citation_requests")
        for index, item in enumerate(rows):
            if item.get("request_id") == request["request_id"]:
                rows[index] = request
                break
        self._rewrite_table("citation_requests", rows)

    def _issue_stamp(
        self,
        request: dict[str, Any],
        result: Eligibility,
        at: str,
        note: str | None,
    ) -> dict[str, Any]:
        journal = store.find("daily_journal", request["journal_id"])
        stamps = store.ledger_rows("citation_stamps")
        # 深拷贝快照：日志行此后仍会被退回/修订改写，校定章必须冻结签发当时的原证据。
        evidence = result.evidence_snapshot or (journal if journal is not None else {})
        stamp = {
            "stamp_id": max(
                (int(item.get("stamp_id", 0)) for item in stamps), default=0
            ) + 1,
            "request_id": request["request_id"],
            "report_id": request["report_id"],
            "journal_id": request["journal_id"],
            "finding_code": request["finding_code"],
            "issued_at": at,
            "effective_at": at,
            "decisive_event_seq": result.decisive_event_seq,
            "reviewer": request.get("reviewer"),
            "note": note,
            # 原日志证据：后来退回只新增事件，不修改此快照。
            "journal_snapshot": json_safe_clone(evidence),
        }
        store.append_ledger("citation_stamps", stamp)
        return stamp

    @staticmethod
    def _rewrite_table(table: str, rows: list[dict[str, Any]]) -> None:
        store.rewrite_ledger(table, rows)


citation_review_service = CitationReviewService()
