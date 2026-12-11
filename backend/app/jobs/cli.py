"""운영 스크립트(scripts/*.ps1)용 보조 명령.

  python -m app.jobs.cli status            # 최근 작업 5개와 task 집계
  python -m app.jobs.cli last-incomplete   # 재개할 작업 "job_id mode" (없으면 빈 줄)
"""
from __future__ import annotations

import sqlite3
import sys

from app.common.config import load_config
from app.common.timeutil import fmt_kst


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    cmd = argv[0] if argv else "status"
    cfg = load_config()
    db = cfg.resolve(cfg.storage.state_db)
    if not db.exists():
        print("" if cmd == "last-incomplete" else "작업 이력 없음")
        return 0
    con = sqlite3.connect(db)
    if cmd == "last-incomplete":
        # live-sync(실시간 에이전트의 매시 동기화)는 에이전트가 스스로 다시 돌리므로 재개 대상에서 뺀다
        r = con.execute("SELECT job_id, kind FROM jobs WHERE status IN ('running','banned','failed') "
                        "AND kind LIKE 'backfill-%' ORDER BY started_at DESC LIMIT 1").fetchone()
        print(f"{r[0]} {r[1].split('-')[-1]}" if r else "")
    elif cmd == "status":
        for job_id, status, st, fin in con.execute(
                "SELECT job_id, status, started_at, finished_at FROM jobs ORDER BY started_at DESC LIMIT 5"):
            counts = dict(con.execute("SELECT status, COUNT(*) FROM tasks WHERE job_id=? GROUP BY status", (job_id,)))
            print(f"{job_id:28s} {status:18s} 시작 {fmt_kst(st)}  종료 {fmt_kst(fin) if fin else '-':20s} tasks={counts}")
    else:
        print(f"unknown command {cmd}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
