"""차트 퀴즈 점수 세기(/api/quiz). 점수별 횟수만 적고 사람을 알아보는 값은 남기지 않는다.

한 주소에서 하루에 세는 횟수를 막는 표는 메모리에만 두고 날이 바뀌면 지운다.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path

from app.common.config import QuizCfg

DAY_MS, KST_MS = 86_400_000, 9 * 3_600_000


class QuizScores:
    def __init__(self, cfg: QuizCfg, db_path: Path, clock=lambda: int(time.time() * 1000)):
        self.c, self._clock, self._lock = cfg, clock, threading.Lock()
        self._day, self._ips = 0, Counter()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS quiz_scores (score INTEGER PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0)")
        self.db.commit()

    def add(self, score: int, ip: str, count: bool = True) -> dict:
        """점수를 세고(count), 쌓인 횟수가 충분하면 이보다 낮은 점수의 비율을 돌려준다. 모자라면 None."""
        with self._lock:
            day = (self._clock() + KST_MS) // DAY_MS
            if day != self._day:
                self._day, self._ips = day, Counter()
            if count and self._ips[ip] < self.c.per_ip_day:
                self._ips[ip] += 1
                self.db.execute("INSERT INTO quiz_scores (score, n) VALUES (?, 1) ON CONFLICT(score) DO UPDATE SET n = n + 1", (score,))
                self.db.commit()
            rows = dict(self.db.execute("SELECT score, n FROM quiz_scores").fetchall())
        n = sum(rows.values())
        return {"n": n, "below_pct": round(sum(v for s, v in rows.items() if s < score) / n * 100) if n >= self.c.compare_min else None}
