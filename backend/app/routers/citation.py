"""引用审核路由：报告引用资格的发起、回执、修订与历史校定章查询。

与通用资源路由分离，对应「引用资格核验」这项可复用业务判定的独立动作面；
动作回执仍统一使用 ActionResult 的 {ok, message, entry} 格式。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.schemas import (
    ActionResult,
    CitationEligibilityQuery,
    CitationOpenPayload,
    CitationReceiptPayload,
    CitationResubmitPayload,
)
from app.services.citation_review import (
    CONFLICT,
    NOT_FOUND,
    ReviewError,
    citation_review_service,
)

router = APIRouter(prefix="/api/citation-review", tags=["引用资格审核"])


def _result(entry, message: str) -> ActionResult:
    return ActionResult(ok=entry is not None, message=message, entry=entry)


def _status_for(error: ReviewError) -> int:
    return 404 if error.code == NOT_FOUND else 409


@router.post("/requests", response_model=ActionResult)
def open_request(payload: CitationOpenPayload) -> ActionResult:
    """发起一次引用审核；重复提交每次生成独立请求，不与旧请求合并。"""
    try:
        entry, message = citation_review_service.open_request(
            report_id=payload.report_id,
            journal_id=payload.journal_id,
            finding_code=payload.finding_code.strip(),
            reviewer=payload.reviewer,
            revision_of=payload.revision_of,
        )
    except ReviewError as exc:
        raise HTTPException(status_code=_status_for(exc), detail=str(exc)) from exc
    return _result(entry, message)


@router.post("/requests/{request_id}/receipt", response_model=ActionResult)
def submit_receipt(request_id: int, payload: CitationReceiptPayload) -> ActionResult:
    """提交校核回执：按提交当时资格再判定，不合格签退回，不签已校定。"""
    try:
        entry, message = citation_review_service.submit_receipt(
            request_id, reviewer=payload.reviewer, note=payload.note
        )
    except ReviewError as exc:
        raise HTTPException(status_code=_status_for(exc), detail=str(exc)) from exc
    return _result(entry, message)


@router.post("/requests/{request_id}/resubmit", response_model=ActionResult)
def resubmit(request_id: int, payload: CitationResubmitPayload) -> ActionResult:
    """修订重提：旧请求作废留痕，返回独立编号的新请求。"""
    try:
        entry, message = citation_review_service.resubmit(
            request_id,
            reviewer=payload.reviewer,
            journal_id=payload.journal_id,
            finding_code=(payload.finding_code.strip() if payload.finding_code else None),
        )
    except ReviewError as exc:
        raise HTTPException(status_code=_status_for(exc), detail=str(exc)) from exc
    return _result(entry, message)


@router.get("/requests")
def list_requests(report_id: int | None = None, status: str | None = None) -> dict:
    items = citation_review_service.list_requests(
        report_id=report_id, status_filter=status
    )
    return {"items": items, "total": len(items)}


@router.get("/requests/{request_id}")
def get_request(request_id: int) -> dict:
    entry = citation_review_service.get_request(request_id)
    if entry is None:
        raise HTTPException(
            status_code=404, detail=f"引用审核请求 {request_id} 不存在或已归档"
        )
    return entry


@router.post("/eligibility")
def check_eligibility(payload: CitationEligibilityQuery) -> dict:
    """可复用资格判定查询，可带 at 重放历史时点。"""
    result = citation_review_service.evaluate(
        payload.journal_id, payload.finding_code.strip(), payload.at
    )
    return result.as_dict()


@router.get("/journals/{journal_id}/timeline")
def journal_timeline(journal_id: int, finding_code: str) -> dict:
    """确认同一笔引用在各时点的生效情况：事件、请求链、校定章。"""
    return citation_review_service.timeline(journal_id, finding_code.strip())


@router.get("/stamps")
def list_stamps(finding_code: str | None = None) -> dict:
    items = citation_review_service.list_stamps(finding_code=finding_code)
    return {"items": items, "total": len(items)}


@router.get("/stamps/{stamp_id}")
def get_stamp(stamp_id: int) -> dict:
    stamp = citation_review_service.get_stamp(stamp_id)
    if stamp is None:
        raise HTTPException(status_code=404, detail=f"校定章 {stamp_id} 不存在")
    return stamp
