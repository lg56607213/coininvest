"""작업 이력/체크포인트 (SQLite). 재시작 시 완료된 (job, symbol, dataset)은 건너뛴다."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from app.common.timeutil import now_ms

DDL = """
CREATE TABLE IF NOT EXISTS jobs (
  job_id TEXT PRIMARY KEY, kind TEXT, args_json TEXT, config_hash TEXT,
  status TEXT, started_at INTEGER, finished_at INTEGER, error TEXT, summary_json TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
  job_id TEXT, symbol TEXT, dataset TEXT, status TEXT, rows INTEGER,
  fetched INTEGER, error TEXT, updated_at INTEGER,
  PRIMARY KEY (job_id, symbol, dataset)
);
"""


class JobState:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(db_path, check_same_thread=False)
        self._con.executescript(DDL)
        self._lock = threading.Lock()

    def start_job(self, job_id: str, kind: str, args: dict, config_hash: str) -> None:
        with self._lock, self._con:
            self._con.execute(
                "INSERT INTO jobs(job_id, kind, args_json, config_hash, status, started_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(job_id) DO UPDATE SET status='running', error=NULL",
                (job_id, kind, json.dumps(args), config_hash, "running", now_ms()))

    def finish_job(self, job_id: str, status: str, summary: dict | None = None, error: str | None = None) -> None:
        with self._lock, self._con:
            self._con.execute("UPDATE jobs SET status=?, finished_at=?, error=?, summary_json=? WHERE job_id=?",
                              (status, now_ms(), error, json.dumps(summary or {}), job_id))

    def task_done(self, job_id: str, symbol: str, dataset: str) -> bool:
        with self._lock:
            row = self._con.execute("SELECT status FROM tasks WHERE job_id=? AND symbol=? AND dataset=?",
                                    (job_id, symbol, dataset)).fetchone()
        return bool(row and row[0] == "done")

    def set_task(self, job_id: str, symbol: str, dataset: str, status: str, rows: int = 0,
                 fetched: int = 0, error: str | None = None) -> None:
        with self._lock, self._con:
            self._con.execute(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(job_id, symbol, dataset) DO UPDATE SET "
                "status=excluded.status, rows=excluded.rows, fetched=excluded.fetched, error=excluded.error, "
                "updated_at=excluded.updated_at",
                (job_id, symbol, dataset, status, rows, fetched, error, now_ms()))

    def task_counts(self, job_id: str) -> dict[str, int]:
        with self._lock:
            rows = self._con.execute("SELECT status, COUNT(*) FROM tasks WHERE job_id=? GROUP BY status",
                                     (job_id,)).fetchall()
        return {s: c for s, c in rows}

    def failed_tasks(self, job_id: str) -> list[tuple[str, str, str]]:
        with self._lock:
            return self._con.execute("SELECT symbol, dataset, error FROM tasks WHERE job_id=? AND status='failed'",
                                     (job_id,)).fetchall()

    def close(self) -> None:
        self._con.close()
