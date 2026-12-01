"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


class CitationOpenPayload(BaseModel):
    report_id: int
    journal_id: int
    finding_code: str
    reviewer: str | None = None
    revision_of: int | None = None


class CitationReceiptPayload(BaseModel):
    reviewer: str | None = None
    note: str | None = None


class CitationResubmitPayload(BaseModel):
    reviewer: str | None = None
    journal_id: int | None = None
    finding_code: str | None = None


class CitationEligibilityQuery(BaseModel):
    journal_id: int
    finding_code: str
    at: str | None = None
