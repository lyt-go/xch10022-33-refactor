"""HTTP 层冒烟：通过真实 FastAPI 路由走通 N12/N13 全序列，校验回执格式与状态码。"""
from __future__ import annotations

import json
import os
import urllib.request

BASE = os.environ.get("SMOKE_BASE", "http://127.0.0.1:8011")


def call(method: str, path: str, payload: dict | None = None, expect_status: int = 200):
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            body = json.loads(resp.read().decode())
            assert resp.status == expect_status, (path, resp.status)
            return body
    except urllib.error.HTTPError as exc:
        detail = json.loads(exc.read().decode())
        assert exc.code == expect_status, (path, exc.code, detail)
        return detail


fails: list[str] = []


def check(label: str, condition: bool, detail="") -> None:
    print(f"[{'通过' if condition else '失败'}] {label} {detail}")
    if not condition:
        fails.append(label)


# 1. 登记日志（含发现编号）与报告
journal = call("POST", "/api/daily_journal", {"values": {
    "发掘日期": "2026-11-21", "所属探方": "T0302", "工作内容": "H7 清理",
    "发现编号": ["N12", "N13"]}})
jid = journal["entry"]["id"]
check("登记回执格式不变 {ok,message,entry}", journal["ok"] and journal["entry"]["_findings"] == ["N12", "N13"])

report = call("POST", "/api/field_report", {"values": {
    "报告编号": "FIEL-X1", "所属遗址": "遗址甲", "报告章节": "第三章"}})
rid = report["entry"]["id"]

# 2. 日志提交并审阅通过
for action in ("提交日志", "审阅通过"):
    r = call("POST", f"/api/daily_journal/{jid}/actions", {"action": action})
    check(f"动作 {action} 旧回执口径", r["ok"] and r["message"] == f"日志档案已{action}")

# 3. 发起两笔引用审核
q12 = call("POST", "/api/citation-review/requests", {
    "report_id": rid, "journal_id": jid, "finding_code": "N12", "reviewer": "甲"})
q13 = call("POST", "/api/citation-review/requests", {
    "report_id": rid, "journal_id": jid, "finding_code": "N13", "reviewer": "乙"})
check("两笔请求独立编号", q12["entry"]["request_id"] != q13["entry"]["request_id"])

# 4. 回执前定向退回 N12
r = call("POST", f"/api/daily_journal/{jid}/actions",
         {"action": "退回补充", "remark": "补充材料退回 N12"})
check("退回动作状态映射仍为需补充", r["entry"]["status"] == "需补充")

# 5. 资格时点查询
elig_then = call("POST", "/api/citation-review/eligibility", {
    "journal_id": jid, "finding_code": "N12", "at": q12["entry"]["opened_at"]})
elig_now = call("POST", "/api/citation-review/eligibility", {
    "journal_id": jid, "finding_code": "N12"})
check("历史时点 N12 有效、当前时点已失效",
      elig_then["eligible"] and not elig_now["eligible"]
      and "退回" in elig_now["reason"], elig_now["reason"])

# 6. 报告提交校核被拦截
blocked = call("POST", f"/api/field_report/{rid}/actions", {"action": "提交校核"})
check("报告校核被资格冲突拦截（ok=false，动作参数不变）",
      not blocked["ok"] and "引用资格冲突" in blocked["message"])

# 7. N12 回执 -> 已退回；N13 独立回执 -> 已校定
rc12 = call("POST", f"/api/citation-review/requests/{q12['entry']['request_id']}/receipt",
            {"reviewer": "甲"})
rc13 = call("POST", f"/api/citation-review/requests/{q13['entry']['request_id']}/receipt",
            {"reviewer": "乙"})
check("N12 签已退回、N13 签已校定",
      rc12["entry"]["status"] == "已退回" and rc13["entry"]["status"] == "已校定")

# 8. 校定章与时间线查询
stamps = call("GET", "/api/citation-review/stamps?finding_code=N13")
check("N13 校定章可查且含原日志快照",
      stamps["total"] == 1 and stamps["items"][0]["journal_snapshot"]["_finding_states"]["N12"] == "qualified")
timeline = call("GET", f"/api/citation-review/journals/{jid}/timeline?finding_code=N13")
check("时间线返回事件/请求/校定章三段",
      len(timeline["events"]) == 3 and len(timeline["requests"]) == 1 and len(timeline["stamps"]) == 1)

# 9. 重复提交：resubmit 产生独立新请求，旧请求留痕
rs = call("POST", f"/api/citation-review/requests/{q12['entry']['request_id']}/resubmit",
          {"reviewer": "甲"})
check("resubmit 新请求独立、revision_of 关联旧请求",
      rs["entry"]["revision_of"] == q12["entry"]["request_id"])
old = call("GET", f"/api/citation-review/requests/{q12['entry']['request_id']}")
check("旧请求状态变为已作废且历史保留",
      old["status"] == "已作废" and len(old["history"]) == 3)

# 10. 错误语义：不存在请求 404；状态冲突（重复回执）409
err = call("POST", "/api/citation-review/requests/999/receipt", {}, expect_status=404)
check("不存在请求返回 404", "detail" in err)
conflict = call(
    "POST", f"/api/citation-review/requests/{q13['entry']['request_id']}/receipt",
    {"reviewer": "乙"}, expect_status=409)
check("已校定请求重复回执返回 409 状态冲突", "不能重复提交" in conflict["detail"])

# 11. 旧列表接口口径不变（分页结构）
page = call("GET", "/api/daily_journal?page=1&size=5")
check("列表接口仍返回 {items,total,page,size}",
      set(["items", "total", "page", "size"]).issubset(page.keys()))

print(f"\nHTTP 冒烟失败 {len(fails)} 项：{fails}")
raise SystemExit(1 if fails else 0)
