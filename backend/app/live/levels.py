"""가격 도달 알림: 미리 정해 둔 가격에 닿으면 휴대폰으로 한 번 알린다(DEV_PLAN §9.45).

- 서버가 이미 받고 있는 실시간 시세와 비교만 한다. AI 호출·주문·모의 장부와 이어지지 않는다.
- 방식 3가지: zone(가격이 lo~hi 안) · close_above(확정 1시간봉 종가가 lo 이상) · close_below(확정 1시간봉 종가가 hi 이하).
- 깨지는 가격(stop)을 먼저 지나면 알리지 않고 끝낸다. 시한(expires_ms)이 지나도 끝낸다(낡은 판단으로 울리지 않게).
- 한 번 울린 항목은 다시 울리지 않고, 같은 종목·방향은 realert_hours 안에 다시 등록되지 않는다.
- 회원마다 자기 것만 보고, 자기 기기로만 받는다.
"""
from __future__ import annotations

import math
import sqlite3
import threading
from pathlib import Path

from app.common.actor import uid
from app.common.config import PriceAlertsCfg
from app.common.timeutil import now_ms
from app.live.advisor import GUARD
from app.live.state import H1

SIDES = {"long": "롱", "short": "숏"}
MODES = ("zone", "close_above", "close_below")
COLS = ("id", "uid", "symbol", "side", "mode", "lo", "hi", "stop", "note", "created_ms", "expires_ms", "state", "done_ms", "done_price")


class LevelError(ValueError):
    pass


def _num(v: float) -> str:
    return f"{v:.10g}"


def where_text(a: dict) -> str:
    if a["mode"] == "close_above":
        return f"1시간봉 {_num(a['lo'])} 이상 마감"
    if a["mode"] == "close_below":
        return f"1시간봉 {_num(a['hi'])} 이하 마감"
    return _num(a["lo"]) if a["lo"] == a["hi"] else f"{_num(a['lo'])}~{_num(a['hi'])}"


def judge(a: dict, price: float | None, last_bar: tuple[int, float] | None) -> str | None:
    """'broken'(깨지는 가격을 먼저 지남) | 'fired'(닿음) | None(아직). last_bar = (마감 시각, 종가)."""
    if price is None:
        return None
    if a["stop"] is not None and (price <= a["stop"] if a["side"] == "long" else price >= a["stop"]):
        return "broken"
    if a["mode"] == "zone":
        return "fired" if a["lo"] <= price <= a["hi"] else None
    if last_bar is None or last_bar[0] <= a["created_ms"]:      # 등록한 뒤에 마감한 봉만 본다
        return None
    ok = last_bar[1] >= a["lo"] if a["mode"] == "close_above" else last_bar[1] <= a["hi"]
    return "fired" if ok else None


def payload(a: dict, hm: str) -> dict:
    base = a["symbol"].removesuffix("USDT")
    lines = [f"지금 {_num(a['done_price'])} · 정한 가격 {where_text(a)}"]
    if a["stop"] is not None:
        lines.append(f"깨지는 가격 {_num(a['stop'])}")
    if a["note"]:
        lines.append(a["note"])
    lines.append(f"({hm} 확인 · 매매 권유 아님)")
    return {"title": f"{base} {SIDES[a['side']]} · 정한 가격 도달", "body": "\n".join(lines), "url": f"/#/s/{a['symbol']}", "tag": f"level:{a['id']}"}


class PriceAlertBook:
    def __init__(self, cfg: PriceAlertsCfg, path: Path):
        self.c = cfg
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self.db.execute("""CREATE TABLE IF NOT EXISTS price_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL, mode TEXT NOT NULL,
            lo REAL, hi REAL, stop REAL, note TEXT NOT NULL DEFAULT '', created_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'active', done_ms INTEGER, done_price REAL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS price_alerts_state ON price_alerts(state, uid)")
        self.db.commit()

    def _rows(self, where: str, args: tuple) -> list[dict]:
        return [dict(zip(COLS, r)) for r in self.db.execute(f"SELECT {', '.join(COLS)} FROM price_alerts WHERE {where}", args).fetchall()]

    def _clean(self, x: dict, now: int) -> dict:
        side, mode = x.get("side"), x.get("mode") or "zone"
        if side not in SIDES or mode not in MODES:
            raise LevelError("방향은 long | short, 방식은 zone | close_above | close_below 중 하나로 넣어 주세요")
        need = {"zone": ("lo", "hi"), "close_above": ("lo",), "close_below": ("hi",)}[mode]
        v = {k: x.get(k) if k in need or k == "stop" else None for k in ("lo", "hi", "stop")}
        for k, n in v.items():
            if (n is None and k in need) or (n is not None and not (math.isfinite(n) and n > 0)):
                raise LevelError("가격은 0보다 큰 숫자로 넣어 주세요")
        if mode == "zone" and v["lo"] > v["hi"]:
            raise LevelError("구간의 아래 가격이 위 가격보다 큽니다")
        near = v["lo"] if v["lo"] is not None else v["hi"]
        far = v["hi"] if v["hi"] is not None else v["lo"]
        if v["stop"] is not None and not (v["stop"] < near if side == "long" else v["stop"] > far):
            raise LevelError("깨지는 가격은 롱이면 정한 가격보다 아래, 숏이면 위여야 합니다")
        note = str(x.get("note") or "").strip()
        if len(note) > self.c.note_chars:
            raise LevelError(f"메모는 {self.c.note_chars}자까지 넣을 수 있습니다")
        if GUARD.search(note):
            raise LevelError("메모에 확률·목표가나 매매 지시 문구는 넣을 수 없습니다")
        hours = self.c.default_hours if x.get("hours") is None else x["hours"]
        if not 0 < hours <= self.c.max_hours:
            raise LevelError(f"시한은 {self.c.max_hours:g}시간까지 넣을 수 있습니다")
        return {"symbol": x["symbol"], "side": side, "mode": mode, **v, "note": note, "created_ms": now, "expires_ms": now + int(hours * H1)}

    def replace(self, items: list[dict], now: int | None = None) -> dict:
        """지금 회원의 감시 목록을 통째로 바꾼다. 하나라도 틀리면 아무것도 바꾸지 않는다. 최근에 울린 종목·방향은 skipped 로 돌려준다."""
        now, u = now or now_ms(), uid()
        if len(items) > self.c.max_active:
            raise LevelError(f"한 번에 {self.c.max_active}개까지 감시할 수 있습니다")
        rows = [self._clean(x, now) for x in items]
        with self._lock:
            recent = {(r["symbol"], r["side"]) for r in self._rows("uid = ? AND state = 'fired' AND done_ms > ?", (u, now - int(self.c.realert_hours * H1)))}
            self.db.execute("UPDATE price_alerts SET state = 'replaced', done_ms = ? WHERE uid = ? AND state = 'active'", (now, u))
            for r in rows:
                if (r["symbol"], r["side"]) not in recent:
                    self.db.execute(f"INSERT INTO price_alerts(uid, {', '.join(r)}) VALUES ({', '.join('?' * (len(r) + 1))})", (u, *r.values()))
            self.db.commit()
        return {"items": self.active(), "skipped": [f"{s} {d}" for s, d in sorted({(r["symbol"], r["side"]) for r in rows} & recent)]}

    def active(self) -> list[dict]:
        with self._lock:
            return [r | {"where": where_text(r)} for r in self._rows("uid = ? AND state = 'active' ORDER BY id", (uid(),))]

    def recent(self) -> list[dict]:
        """끝난 것(닿음·깨짐·시한 지남) 최근 순. 목록을 바꾸며 밀려난 것은 뺀다."""
        with self._lock:
            rows = self._rows("uid = ? AND state IN ('fired', 'broken', 'expired') ORDER BY done_ms DESC, id DESC LIMIT ?", (uid(), self.c.recent_show))
        return [r | {"where": where_text(r)} for r in rows]

    def cancel(self, aid: int) -> bool:
        with self._lock:
            cur = self.db.execute("UPDATE price_alerts SET state = 'cancelled', done_ms = ? WHERE id = ? AND uid = ? AND state = 'active'", (now_ms(), aid, uid()))
            self.db.commit()
        return cur.rowcount > 0

    def check(self, rows: dict[str, dict], bars: dict[str, tuple[int, float]], now: int | None = None) -> list[dict]:
        """모든 회원의 감시를 한 번 본다. 새로 닿은 것만 돌려준다. 시세가 끊긴 종목은 판단하지 않는다(시한은 센다)."""
        now, out = now or now_ms(), []
        with self._lock:
            for a in self._rows("state = 'active'", ()):
                row = rows.get(a["symbol"]) or {}
                price = None if row.get("stale") else row.get("price")
                state = "expired" if now >= a["expires_ms"] else judge(a, price, bars.get(a["symbol"]))
                if state is None:
                    continue
                self.db.execute("UPDATE price_alerts SET state = ?, done_ms = ?, done_price = ? WHERE id = ?", (state, now, price, a["id"]))
                if state == "fired":
                    out.append(a | {"state": state, "done_ms": now, "done_price": price})
            self.db.commit()
        return out

    def close(self) -> None:
        self.db.close()
