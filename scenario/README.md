# 场景验证脚本

四个脚本均使用独立的临时 SQLite 库（`WORKBENCH_DB` 指向 `/tmp` 或临时目录），
不会触碰开发库 `backend/runtime/workbench.sqlite3`。均以 `python -I` 隔离模式运行。

| 脚本 | 覆盖内容 |
| --- | --- |
| `scenario_run.py` | 题目 N12/N13 全序列（30 项断言）：登记→审阅→引用审核→回执前退回 N12→时点重放→报告校核拦截→N12 回执退回/N13 独立校定→旧章证据冻结→修订重提→恢复后校定 |
| `http_smoke.py` | 真实 FastAPI 路由冒烟（需先在 8011 端口启动服务），校验动作参数、`{ok,message,entry}` 回执、分页结构与 404 行为 |
| `regression.py` | 全部 18 个服务的登记、动作状态映射、回执口径、列表/单条读取回归 |
| `concurrency.py` | 同一请求 8 线程并发回执只落一枚章；已作废请求不能再分叉；不存在的修订来源被拒 |

## 运行

```bash
cd backend

# 服务层三套（无需启动服务）
WORKBENCH_DB=/tmp/wb1.sqlite3 .venv/bin/python -I ../scenario/scenario_run.py
WORKBENCH_DB=/tmp/wb2.sqlite3 .venv/bin/python -I ../scenario/regression.py
WORKBENCH_DB=/tmp/wb3.sqlite3 .venv/bin/python -I ../scenario/concurrency.py

# HTTP 冒烟（先起服务）
WORKBENCH_DB=/tmp/wb-http.sqlite3 \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8011 &
.venv/bin/python -I ../scenario/http_smoke.py
```

## 新增接口一览（前缀 `/api/citation-review`）

| 方法与路径 | 作用 |
| --- | --- |
| `POST /requests` | 发起引用审核（可带 `revision_of` 关联旧请求） |
| `POST /requests/{id}/receipt` | 提交校核回执；资格失效时签「已退回」，不签「已校定」 |
| `POST /requests/{id}/resubmit` | 修订重提；旧请求作废留痕，返回独立新请求 |
| `GET /requests`、`GET /requests/{id}` | 请求列表/单查 |
| `POST /eligibility` | 可复用资格判定，可带 `at` 重放历史时点 |
| `GET /journals/{journal_id}/timeline?finding_code=` | 同一笔引用的事件、请求链、校定章时间线 |
| `GET /stamps`、`GET /stamps/{id}` | 历史校定章查询（含签发当时日志原快照） |
