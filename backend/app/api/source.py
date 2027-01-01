"""가입 경로: 회원이 어디에서 보고 왔는지 (2027-01-01 지시: 릴스와 함께 할 광고 고르기).

- 처음 들어온 곳만 쿠키 하나에 적어 두고(경로 이름과 홍보 이름뿐, 사람을 알아보는 값 없음) 가입할 때 회원 기록에 옮긴다.
- 링크의 utm_source · utm_campaign 이 먼저이고, 없으면 바로 앞 사이트의 주소(호스트만)로 짐작한다. 둘 다 없으면 '직접'이다.
- '직접'으로 온 사람이 나중에 다른 경로로 오면 그 경로로 바꾼다. 그 밖에는 처음 경로를 지킨다.
- 방문 수는 날짜 · 경로별 숫자만 센다(IP · 기기 정보는 적지 않는다). 쿠키를 처음 심을 때 한 번만 센다.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from app.common.config import SourceCfg

DIRECT = "direct"
SITE = "site"                                   # 목록에 없는 사이트. 홍보 이름 자리에 그 호스트를 적는다
OTHER = "other"                                 # 하루에 새로 생기는 경로가 상한을 넘으면 여기에 모은다
DAY_MS, KST_MS = 86_400_000, 9 * 3_600_000
_BAD = re.compile(r"[^a-z0-9가-힣._-]+")


def _now() -> int:
    return int(time.time() * 1000)


def clean(v: str | None, n: int) -> str:
    return _BAD.sub("-", (v or "").strip().lower()).strip("-")[:n]


class Sources:
    def __init__(self, cfg: SourceCfg, db_path: Path, own_hosts: set[str], clock=_now):
        self.c, self.own, self._clock = cfg, {h.lower() for h in own_hosts if h}, clock
        self._alias = {a: k for k, s in cfg.known.items() for a in [k, *s.alias]}
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS source_visits (day INTEGER NOT NULL, source TEXT NOT NULL, campaign TEXT NOT NULL, "
                        "n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, source, campaign))")
        self.db.commit()

    def detect(self, query, referer: str, host: str) -> tuple[str, str]:
        """(경로, 홍보 이름)."""
        src = clean(query.get("utm_source"), self.c.max_chars)
        if src:
            return self._alias.get(src, src), clean(query.get("utm_campaign"), self.c.max_chars)
        try:
            ref = (urlsplit(referer or "").hostname or "").lower()
        except ValueError:
            ref = ""
        if not ref or ref == host or ref in self.own:
            return DIRECT, ""
        for k, s in self.c.known.items():
            if any(ref == h or ref.endswith("." + h) for h in s.hosts):
                return k, ""
        return SITE, clean(ref, self.c.max_chars)

    @staticmethod
    def pack(src: str, camp: str) -> str:
        return f"{src}|{camp}".encode().hex()            # 한글 홍보 이름도 쿠키에 넣을 수 있게

    def unpack(self, v: str | None) -> tuple[str, str] | None:
        try:
            src, _, camp = bytes.fromhex(v or "").decode().partition("|")
        except ValueError:
            return None
        src = clean(src, self.c.max_chars)
        return (src, clean(camp, self.c.max_chars)) if src else None

    def first(self, cookie: str | None, query, referer: str, host: str, agent: str) -> tuple[str, str] | None:
        """쿠키에 새로 적을 경로. 이미 적혀 있거나 검색 로봇이면 None."""
        ua = (agent or "").lower()
        if not ua or any(b in ua for b in self.c.bots):
            return None
        had, now = self.unpack(cookie), self.detect(query, referer, host)
        if had and (had[0] != DIRECT or now[0] == DIRECT):
            return None
        return now

    def count(self, src: str, camp: str) -> None:
        day = (self._clock() + KST_MS) // DAY_MS
        with self._lock:
            known = self.db.execute("SELECT 1 FROM source_visits WHERE day = ? AND source = ? AND campaign = ?", (day, src, camp)).fetchone()
            if not known and self.db.execute("SELECT COUNT(*) FROM source_visits WHERE day = ?", (day,)).fetchone()[0] >= self.c.max_rows_per_day:
                src, camp = OTHER, ""
            self.db.execute("INSERT INTO source_visits (day, source, campaign, n) VALUES (?,?,?,1) "
                            "ON CONFLICT(day, source, campaign) DO UPDATE SET n = n + 1", (day, src, camp))
            self.db.commit()

    def visits(self) -> list[dict]:
        """최근 report_days 일(오늘 포함, 한국 날짜)의 경로별 방문 수."""
        since = (self._clock() + KST_MS) // DAY_MS - self.c.report_days + 1
        with self._lock:
            rows = self.db.execute("SELECT source, campaign, SUM(n) FROM source_visits WHERE day >= ? GROUP BY source, campaign", (since,)).fetchall()
        return [{"source": s, "campaign": c, "n": n} for s, c, n in rows]

    def names(self) -> dict[str, str]:
        return {k: s.name for k, s in self.c.known.items()} | {DIRECT: "직접 (주소 입력·알 수 없음)", SITE: "다른 사이트", OTHER: "그 밖"}
