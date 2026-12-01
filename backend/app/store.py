"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS

# 引用审核领域的追加式台账：不改动 modules 表的既有读取口径。
LEDGER_TABLES = ("journal_events", "citation_requests", "citation_stamps")
LEDGER_SLOT = "default"


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
            for table in LEDGER_TABLES:
                db.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} "
                    "(slot TEXT PRIMARY KEY, records TEXT NOT NULL)"
                )
                db.execute(
                    f"INSERT OR IGNORE INTO {table} VALUES (?, '[]')", (LEDGER_SLOT,)
                )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    # ---- 引用审核台账：只增不改的历史表，与业务模块表分库存放、口径独立 ----

    def _active_db(self):
        active = self.active.get()
        return active[0] if active else None

    def _read_table(self, db, table):
        row = db.execute(
            f"SELECT records FROM {table} WHERE slot=?", (LEDGER_SLOT,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def ledger_rows(self, table):
        if table not in LEDGER_TABLES:
            raise KeyError(f"未知台账：{table}")
        db = self._active_db()
        if db is not None:
            return self._read_table(db, table)
        with closing(self.connect()) as conn:
            return self._read_table(conn, table)

    def append_ledger(self, table, record):
        """追加一条台账记录；处于模块事务内时随该事务一起提交。"""
        if table not in LEDGER_TABLES:
            raise KeyError(f"未知台账：{table}")
        db = self._active_db()
        if db is not None:
            rows = self._read_table(db, table)
            rows.append(record)
            db.execute(
                f"UPDATE {table} SET records=? WHERE slot=?",
                (json.dumps(rows, ensure_ascii=False), LEDGER_SLOT),
            )
            return record
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = self._read_table(conn, table)
            rows.append(record)
            conn.execute(
                f"UPDATE {table} SET records=? WHERE slot=?",
                (json.dumps(rows, ensure_ascii=False), LEDGER_SLOT),
            )
        return record

    @contextmanager
    def ledger_edit(self):
        """台账自身的写事务：不与模块事务嵌套时使用。"""
        active = self.active.get()
        if active is not None:
            # 已在模块事务中，直接复用，避免 BEGIN 嵌套。
            yield
            return
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            token = self.active.set((db, "ledger", None))
            try:
                yield
            finally:
                self.active.reset(token)

    def rewrite_ledger(self, table: str, rows: list) -> None:
        """整表重写台账（仅用于同一请求自身的状态迁移，历史记录逐条保留）。"""
        if table not in LEDGER_TABLES:
            raise KeyError(f"未知台账：{table}")
        payload = json.dumps(rows, ensure_ascii=False)
        db = self._active_db()
        if db is not None:
            db.execute(
                f"UPDATE {table} SET records=? WHERE slot=?",
                (payload, LEDGER_SLOT),
            )
            return
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                f"UPDATE {table} SET records=? WHERE slot=?",
                (payload, LEDGER_SLOT),
            )

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
