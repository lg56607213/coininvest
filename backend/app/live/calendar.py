"""코인 일정 캘린더 (2026-12-26 지시, docs/DEV_PLAN_v1.md §9.44): 물량 해제 · 상장폐지 · 상장 · 경제지표 · 거래소 공지 · 뉴스 제목과 직접 넣은 일정.

들어오는 길 네 가지
- 확인해 둔 일정: configs/calendar.yaml (물량 해제, 미국 금리·물가·고용 발표). 줄마다 출처 주소가 있고, 출처끼리 날짜가 다르면 sure: false.
- 거래소 종목 정보: 상장일(launchTime)과 상장폐지 예정 시각(deliveryTime). 바이비트가 종목마다 주는 값 그대로다.
- 뉴스: 바이비트 공지와 RSS. 제목·시각·원문 주소만 모으고 본문은 받지 않는다. members 가 꺼진 곳은 관리자에게만 보인다.
- 직접 넣기: 회원은 자기 것만, 관리자는 모두에게 보이는 일정도 넣는다. 여러 줄 붙여 넣기를 받는다.

날짜를 모르면 만들지 않는다. 시각이 없는 일정은 all_day 로 두고 시각을 지어내지 않는다. 받지 못한 곳은 errors 에 적어 화면에 보인다.
저장은 events.sqlite, 시각은 밀리초(epoch). 날짜와 시각의 입력·표시는 한국 시간.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx
import yaml

from app.common.config import CalendarCfg
from app.common.timeutil import now_ms
from app.live.coininfo import base_of

log = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
DAY_MS = 86_400_000
KINDS = {"unlock": "물량 해제", "delist": "상장폐지", "list": "상장", "snapshot": "스냅샷·에어드롭", "upgrade": "업그레이드",
         "macro": "경제지표", "news": "뉴스", "etc": "기타"}
# 붙여 넣은 글의 종류 칸에서 함께 알아듣는 말
_KIND_WORDS = {**{v: k for k, v in KINDS.items()}, **{k: k for k in KINDS}, "해금": "unlock", "언락": "unlock", "락업해제": "unlock", "락업 해제": "unlock",
               "상폐": "delist", "거래지원 종료": "delist", "신규 상장": "list", "스냅샷": "snapshot", "에어드롭": "snapshot", "에어드랍": "snapshot",
               "메인넷": "upgrade", "경제": "macro", "지표": "macro", "금리": "macro"}
_COIN = re.compile(r"^[0-9A-Z가-힣]{1,20}$")
_WHEN = re.compile(r"^(?:(\d{4})[-./])?(\d{1,2})[-./](\d{1,2})\.?(?:[ T]+(\d{1,2}):(\d{2}))?$")


class CalendarError(Exception):
    """화면에 그대로 보여 줄 한국어 메시지."""


def day_ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=KST).timestamp() * 1000)


def parse_when(text: str, now: int) -> tuple[int, bool]:
    """'2027-01-18', '2027.1.18 22:30', '1/18' → (한국 시간 기준 ms, 시각 없음). 연도가 없으면 오늘에서 반년 안쪽인 해로 본다."""
    m = _WHEN.match(text.strip())
    if not m:
        raise CalendarError("날짜는 2027-01-18 또는 2027-01-18 22:30 처럼 적어 주세요")
    y, mo, d, hh, mm = m.groups()
    today = datetime.fromtimestamp(now / 1000, KST)
    for year in ([int(y)] if y else [today.year, today.year + 1, today.year - 1]):
        try:
            t = datetime(year, int(mo), int(d), int(hh or 0), int(mm or 0), tzinfo=KST)
        except ValueError:
            continue
        if y or abs((t - today).days) <= 183:
            return int(t.timestamp() * 1000), hh is None
    raise CalendarError("없는 날짜나 시각입니다")


def parse_kind(text: str) -> str:
    if (k := _KIND_WORDS.get(text.strip())) is None:
        raise CalendarError(f"종류는 {', '.join(KINDS.values())} 가운데 하나로 적어 주세요")
    return k


def web_url(u: str | None) -> str:
    """http(s) 주소만 받는다. 비어 있으면 빈 글자."""
    u = (u or "").strip()
    if not u:
        return ""
    try:
        p = urlsplit(u)
        ok = p.scheme in ("http", "https") and bool(p.hostname) and not re.search(r"\s", u)
    except ValueError:
        ok = False
    if not ok:
        raise CalendarError("출처 주소는 https:// 로 시작하는 주소로 적어 주세요")
    return u


def load_file(path: Path) -> list[dict]:
    """확인해 둔 일정 파일. 한 줄이라도 틀리면 그대로 알린다(조용히 빼지 않는다)."""
    out = []
    for i, r in enumerate(yaml.safe_load(path.read_text(encoding="utf-8")) or [], 1):
        try:
            ms, all_day = parse_when(str(r["when"]), 0)
            out.append({"id": None, "kind": parse_kind(r["kind"]), "coin": str(r.get("coin") or "").upper(), "title": r["title"], "start_ms": ms,
                        "all_day": all_day, "note": r.get("note") or "", "url": web_url(r["url"]), "sure": bool(r.get("sure", True)), "source": "확인해 둔 일정"})
        except (KeyError, CalendarError) as e:
            raise ValueError(f"{path.name} {i}번째 일정: {e}") from None
    return out


def parse_rss(body: bytes) -> list[dict]:
    """RSS 2.0 → [{title, url, ms}]. 시각이나 주소가 없는 줄은 뺀다."""
    out = []
    for it in ElementTree.fromstring(body).iter("item"):
        title, link, pub = ((it.findtext(t) or "").strip() for t in ("title", "link", "pubDate"))
        try:
            if title and web_url(link):
                out.append({"title": title, "url": link, "ms": int(parsedate_to_datetime(pub).timestamp() * 1000)})
        except (ValueError, CalendarError):
            continue
    return out


class CoinCalendar:
    def __init__(self, cfg: CalendarCfg, db_path: Path, file: Path, universe: Callable[[], Iterable] = lambda: (),
                 announcements: Callable[[], tuple[list[dict], str | None]] | None = None, client: httpx.Client | None = None, clock=now_ms):
        self.c, self._clock, self._universe, self._ann, self._client = cfg, clock, universe, announcements, client
        self._lock = threading.RLock()
        self.fixed = load_file(file)
        self.errors: dict[str, str] = {}                   # 뉴스 출처 → 받지 못한 까닭
        self.checked_ms: int | None = None
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS cal_events (
              id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, shared INTEGER NOT NULL DEFAULT 0, kind TEXT NOT NULL,
              coin TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, start_ms INTEGER NOT NULL, all_day INTEGER NOT NULL,
              note TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', created_ms INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS cal_events_start ON cal_events(start_ms);
            CREATE TABLE IF NOT EXISTS cal_news (url TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL, ms INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS cal_news_ms ON cal_news(ms);
        """)
        self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()
        if self._client is not None:
            self._client.close()

    # ---- 뉴스 모으기 --------------------------------------------------------------------
    def _bybit(self) -> list[dict]:
        items, err = self._ann()
        if err:
            raise RuntimeError(err)
        return [{"title": x["title"], "url": x["url"], "ms": x.get("publishTime") or x.get("dateTimestamp")} for x in items
                if (x.get("type") or {}).get("key") in self.c.announce_types and x.get("title") and x.get("url") and (x.get("publishTime") or x.get("dateTimestamp"))]

    def _rss(self, url: str) -> list[dict]:
        if self._client is None:
            self._client = httpx.Client(timeout=self.c.timeout_sec, headers={"User-Agent": self.c.user_agent}, follow_redirects=True)
        r = self._client.get(url)
        r.raise_for_status()
        return parse_rss(r.content)

    def refresh(self) -> int:
        """뉴스 출처를 모두 한 번씩 읽어 새 제목을 쌓는다. 한 곳이 막혀도 나머지는 받는다. 새로 쌓은 건수를 돌려준다."""
        jobs = [(f.name, lambda u=f.url: self._rss(u)) for f in self.c.feeds]
        if self._ann is not None:
            jobs.insert(0, (self.c.announce_name, self._bybit))
        added, errors = 0, {}
        for name, get in jobs:
            try:
                rows = get()
            except Exception as e:
                log.warning("캘린더 뉴스 %s 실패: %r", name, e)
                errors[name] = f"{name} 새 소식을 받지 못했습니다({type(e).__name__})"
                continue
            with self._lock:
                before = self.db.total_changes
                self.db.executemany("INSERT OR IGNORE INTO cal_news (url, source, title, ms) VALUES (?,?,?,?)",
                                    [(x["url"], name, x["title"][: self.c.news_title_chars], x["ms"]) for x in rows])
                added += self.db.total_changes - before
                self.db.commit()
        with self._lock:                                   # 제목 보관 기간이 지난 것은 비운다
            self.db.execute("DELETE FROM cal_news WHERE ms < ?", (self._clock() - self.c.news_keep_days * DAY_MS,))
            self.db.commit()
            self.errors, self.checked_ms = errors, self._clock()
        return added

    # ---- 직접 넣기 ----------------------------------------------------------------------
    def _clean(self, when: str, kind: str, coin: str, title: str, url: str, note: str) -> tuple:
        ms, all_day = parse_when(when, self._clock())
        kind, coin, title, note = parse_kind(kind), base_of((coin or "").strip()), (title or "").strip(), (note or "").strip()
        if coin in ("-", "없음", "전체"):
            coin = ""
        if coin and not _COIN.match(coin):
            raise CalendarError("코인은 ONDO 처럼 짧은 이름으로 적어 주세요")
        if not title:
            raise CalendarError("제목을 적어 주세요")
        if len(title) > self.c.title_chars or len(note) > self.c.note_chars:
            raise CalendarError(f"제목은 {self.c.title_chars}자, 메모는 {self.c.note_chars}자까지입니다")
        return kind, coin, title, ms, int(all_day), note, web_url(url)

    def _insert(self, uid: int, shared: bool, rows: list[tuple]) -> dict:
        with self._lock:
            have = {tuple(r) for r in self.db.execute("SELECT kind, coin, title, start_ms, all_day FROM cal_events WHERE uid = ? AND shared = ?", (uid, int(shared)))}
            total = self.db.execute("SELECT COUNT(*) FROM cal_events WHERE uid = ?", (uid,)).fetchone()[0]
            new = []
            for r in rows:
                if r[:5] not in have:
                    have.add(r[:5])
                    new.append(r)
            if total + len(new) > self.c.max_events:
                raise CalendarError(f"일정은 {self.c.max_events}개까지 넣을 수 있습니다. 지난 일정을 지우고 다시 넣어 주세요")
            self.db.executemany("INSERT INTO cal_events (uid, shared, kind, coin, title, start_ms, all_day, note, url, created_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                [(uid, int(shared), *r, self._clock()) for r in new])
            self.db.commit()
        return {"added": len(new), "same": len(rows) - len(new)}

    def add(self, uid: int, when: str, kind: str, coin: str, title: str, url: str = "", note: str = "", shared: bool = False) -> dict:
        got = self._insert(uid, shared, [self._clean(when, kind, coin, title, url, note)])
        if not got["added"]:
            raise CalendarError("이미 있는 일정입니다")
        return got

    def paste(self, uid: int, text: str, shared: bool = False) -> dict:
        """한 줄에 하나: 날짜 | 종류 | 코인 | 제목 | 출처 주소 | 메모. 엑셀에서 복사한 탭도 받는다. 틀린 줄이 있으면 아무것도 넣지 않고 그 줄을 알린다."""
        rows, bad = [], []
        lines = [(i, x) for i, x in enumerate((text or "").splitlines(), 1) if x.strip()]
        if not lines:
            raise CalendarError("붙여 넣을 내용이 없습니다")
        if len(lines) > self.c.paste_lines:
            raise CalendarError(f"한 번에 {self.c.paste_lines}줄까지 넣을 수 있습니다")
        for i, line in lines:
            cells = [c.strip() for c in line.split("\t" if "\t" in line else "|")]
            try:
                if len(cells) < 4:
                    raise CalendarError("날짜 | 종류 | 코인 | 제목 순서로 네 칸이 필요합니다")
                when, kind, coin, title, url, note = (cells + ["", ""])[:6]
                rows.append(self._clean(when, kind, coin, title, url, note))
            except CalendarError as e:
                bad.append(f"{i}번째 줄: {e}")
        if bad:
            raise CalendarError("넣지 않았습니다. " + " / ".join(bad[:5]) + (f" 외 {len(bad) - 5}줄" if len(bad) > 5 else ""))
        return self._insert(uid, shared, rows)

    def delete(self, uid: int, eid: int) -> None:
        with self._lock:
            cur = self.db.execute("DELETE FROM cal_events WHERE id = ? AND uid = ?", (eid, uid))
            self.db.commit()
        if cur.rowcount != 1:
            raise CalendarError("지울 수 있는 일정이 아닙니다")

    # ---- 보기 ---------------------------------------------------------------------------
    def _exchange(self) -> list[dict]:
        out = []
        for i in self._universe():
            name = i.symbol.removesuffix("USDT")
            row = {"id": None, "coin": base_of(i.symbol), "all_day": False, "note": "", "url": self.c.symbol_url.format(symbol=i.symbol), "sure": True, "source": self.c.symbol_name}
            if i.launch_time:
                out.append(row | {"kind": "list", "title": f"{name} 바이비트 선물 상장", "start_ms": i.launch_time})
            if i.delivery_time:                            # 무기한 선물에서는 상장폐지 시각이다(거래소 문서)
                out.append(row | {"kind": "delist", "title": f"{name} 바이비트 선물 상장폐지", "start_ms": i.delivery_time})
        return out

    def _events(self, uid: int, start: int, end: int) -> list[dict]:
        with self._lock:
            rows = [dict(r) for r in self.db.execute("SELECT id, uid, shared, kind, coin, title, start_ms, all_day, note, url FROM cal_events "
                                                     "WHERE start_ms >= ? AND start_ms < ? AND (uid = ? OR shared = 1)", (start, end, uid))]
        for r in rows:
            r |= {"mine": r.pop("uid") == uid, "shared": bool(r["shared"]), "all_day": bool(r["all_day"]), "sure": True, "source": "운영자가 넣음" if r["shared"] else "내가 넣음"}
        rows += [e | {"mine": False, "shared": True} for e in self.fixed + self._exchange() if start <= e["start_ms"] < end]
        return sorted(rows, key=lambda e: (datetime.fromtimestamp(e["start_ms"] / 1000, KST).date(), not e["all_day"], e["start_ms"], e["title"]))

    def month(self, uid: int, month: str, admin: bool = False) -> dict:
        """'2027-01' 한 달(한국 시간)의 일정과 뉴스 제목."""
        if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", month or ""):
            raise CalendarError("달은 2027-01 처럼 적어 주세요")
        first = date(int(month[:4]), int(month[5:]), 1)
        start, end = day_ms(first), day_ms((first + timedelta(days=32)).replace(day=1))
        open_ = {self.c.announce_name, *(f.name for f in self.c.feeds if admin or f.members)}
        with self._lock:
            news = [dict(r) for r in self.db.execute("SELECT url, source, title, ms FROM cal_news WHERE ms >= ? AND ms < ? ORDER BY ms DESC", (start, end)) if r["source"] in open_]
        return {"month": month, "events": self._events(uid, start, end), "news": news, "errors": [v for k, v in self.errors.items() if k in open_],
                "checked_ms": self.checked_ms, "sources": sorted(open_)}

    def upcoming(self, uid: int, symbol: str) -> list[dict]:
        """코인 상세 화면: 오늘부터 며칠 안에 있는 그 코인의 일정."""
        now, coin = self._clock(), base_of(symbol)
        today = day_ms(datetime.fromtimestamp(now / 1000, KST).date())
        return [e for e in self._events(uid, today, now + self.c.ahead_days * DAY_MS) if e["coin"] == coin and (e["all_day"] or e["start_ms"] >= now)]
