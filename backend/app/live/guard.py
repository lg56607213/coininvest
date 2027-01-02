"""손실 지킴이: 하루 손실 한도, 손절 없는 포지션·예약 주문을 지켜보고 휴대폰으로 알린다(DEV_PLAN §9.54).

- **알리기만 한다.** 거래소에는 GET(조회)만 보내고 주문 모듈(app.live.trade)을 부르지 않는다. 손절을 걸거나 정리하는 것은 사람이 [주문] 화면에서 누른다.
- 하루 = 한국 시간 0시부터. 하루 손실 = 그날 처음 확인한 자산(미실현 손익 포함) 대비 지금 자산의 감소율이다.
  입출금도 자산을 바꾸므로, 그런 날은 화면에서 기준을 다시 잡는다. 0시에 서버가 꺼져 있었으면 켜진 뒤 첫 확인이 기준이다(화면에 시각을 보인다).
- 이미 들고 있는 포지션과 걸려 있는 예약 주문도 켠 순간부터 본다. 같은 문제는 풀렸다가 다시 생길 때만 또 알린다.
- 자산을 읽지 못하면 0 으로 보지 않고 판단을 미룬다. 계속 못 읽으면 그 사실을 한 번 알린다.
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from app.live.journal import KST, BybitReader, Journal, JournalError, _f

SIDES = {"Buy": "long", "Sell": "short"}
NAMES = {"long": "롱", "short": "숏"}
WARN, HIT = 1, 2


class GuardReader(BybitReader):
    """계좌 조회(GET)만 한다."""

    def snapshot(self, category: str, settle: str) -> dict:
        w = (self._get("/v5/account/wallet-balance", {"accountType": "UNIFIED"}).get("list") or [{}])[0]
        q = {"category": category, "settleCoin": settle}
        return {"equity": _f(w.get("totalEquity")),
                "positions": self._get("/v5/position/list", q | {"limit": 200}).get("list") or [],
                "orders": self._get("/v5/order/realtime", q | {"limit": 50}).get("list") or []}


def _num(v: float) -> str:
    return f"{v:.6g}"


def stop_at(side: str, entry: float, pct: float) -> float:
    return entry * (1 - pct / 100 if side == "long" else 1 + pct / 100)


def covered_qty(side: str, mark: float | None, symbol: str, orders: list[dict]) -> float:
    """포지션을 줄이는 방향으로, 손해 쪽 가격에 걸어 둔 발동 주문의 남은 수량 합(부분 손절·조건부 손절)."""
    out = 0.0
    for o in orders:
        trig = _f(o.get("triggerPrice"))
        if o.get("symbol") != symbol or not trig or not (o.get("reduceOnly") or o.get("closeOnTrigger")) or SIDES.get(o.get("side")) in (None, side):
            continue
        if mark is None or (trig < mark if side == "long" else trig > mark):
            out += (_f(o.get("qty")) or 0) - (_f(o.get("cumExecQty")) or 0)
    return out


def issues(snap: dict, stop_pct: float) -> list[dict]:
    """손절이 없거나 모자란 포지션, 손절 없이 걸린 예약 주문. loss_pct = 정한 손절 폭만큼 빠질 때 자산 대비 손실(%)."""
    out, eq = [], snap["equity"]

    def item(kind: str, x: dict, side: str, qty: float, price: float, **more) -> dict:
        loss = qty * price * stop_pct / 100
        return {"kind": kind, "symbol": x.get("symbol"), "side": side, "qty": qty, "price": price, "notional": round(qty * price, 2),
                "stop": stop_at(side, price, stop_pct), "loss_pct": round(loss / eq * 100, 2) if eq and eq > 0 else None, **more}
    for p in snap["positions"]:
        size, entry, side = _f(p.get("size")), _f(p.get("avgPrice")), SIDES.get(p.get("side"))
        if not size or not entry or side is None or _f(p.get("stopLoss")):
            continue
        mark = _f(p.get("markPrice"))
        have = covered_qty(side, mark, p.get("symbol"), snap["orders"])
        if have >= size * 0.999:
            continue
        x = item("position", p, side, size - have, entry, mark=mark, partial=have > 0)
        x["passed"] = mark is not None and (mark <= x["stop"] if side == "long" else mark >= x["stop"])
        out.append(x | {"key": f"p|{x['symbol']}|{side}"})
    for o in snap["orders"]:
        side, price = SIDES.get(o.get("side")), _f(o.get("price")) or _f(o.get("triggerPrice"))
        left = (_f(o.get("qty")) or 0) - (_f(o.get("cumExecQty")) or 0)
        if side is None or not price or left <= 0 or o.get("reduceOnly") or o.get("closeOnTrigger") or _f(o.get("stopLoss")):
            continue
        out.append(item("order", o, side, left, price) | {"key": f"o|{o.get('orderId')}"})
    return out


def issue_payload(items: list[dict], stop_pct: float, hm: str, show: int) -> dict:
    lines = []
    for x in items[:show]:
        what = f"{str(x['symbol']).removesuffix('USDT')} {NAMES[x['side']]}"
        if x["kind"] == "order":
            what += f" 예약 {_num(x['price'])}"
        elif x["partial"]:
            what += " (일부만 손절 있음)"
        tail = " 이미 지남" if x.get("passed") else ""
        cost = f", 자산의 {x['loss_pct']:g}%" if x["loss_pct"] is not None else ""
        lines.append(f"{what}: {stop_pct:g}% 자리 {_num(x['stop'])}{tail}{cost}")
    if len(items) > show:
        lines.append(f"그 밖에 {len(items) - show}건")
    return {"title": f"손실 지킴이 · 손절 없는 것 {len(items)}건", "body": "\n".join([*lines, f"({hm} 확인 · 주문은 나가지 않았습니다)"]),
            "url": "/#/order", "tag": "guard:stop"}


def loss_payload(stage: int, loss: float, limit: float, hm: str) -> dict:
    head = "하루 손실 한도를 넘었습니다" if stage == HIT else "하루 손실 한도에 가까워졌습니다"
    return {"title": f"손실 지킴이 · {head}", "body": f"오늘 자산 -{loss:.2f}% · 정한 한도 {limit:g}%\n({hm} 확인 · 주문은 나가지 않았습니다)",
            "url": "/#/order", "tag": "guard:loss"}


def fail_payload(why: str, hm: str) -> dict:
    return {"title": "손실 지킴이 · 계좌를 읽지 못하고 있습니다", "body": f"{why}\n({hm} 확인 · 다시 읽힐 때까지 지켜보지 못합니다)",
            "url": "/#/order", "tag": "guard:fail"}


class Guard:
    def __init__(self, db_path: Path, cfg, journal: Journal, reader_factory: Callable[[str, str], object] | None = None,
                 now_ms: Callable[[], int] | None = None):
        self.c, self.j = cfg, journal
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self._factory = reader_factory or (lambda k, s: GuardReader(k, s, journal.c))
        self._lock = threading.RLock()
        self._last: dict[int, dict] = {}       # 회원 → 마지막 확인 결과(화면용)
        self._fails: dict[int, int] = {}
        self._con = sqlite3.connect(db_path, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.execute("""CREATE TABLE IF NOT EXISTS guard_state (
            uid INTEGER PRIMARY KEY, is_on INTEGER NOT NULL DEFAULT 0, day_loss_pct REAL NOT NULL, stop_pct REAL NOT NULL,
            day TEXT, base_equity REAL, base_ms INTEGER, stage INTEGER NOT NULL DEFAULT 0, seen TEXT NOT NULL DEFAULT '[]')""")
        self._con.commit()

    def _row(self, uid: int) -> dict:
        r = self._con.execute("SELECT * FROM guard_state WHERE uid = ?", (uid,)).fetchone()
        return dict(r) if r else {"uid": uid, "is_on": 0, "day_loss_pct": self.c.day_loss_pct, "stop_pct": self.c.stop_pct, "day": None,
                                  "base_equity": None, "base_ms": None, "stage": 0, "seen": "[]"}

    def _save(self, r: dict) -> None:
        self._con.execute(f"INSERT OR REPLACE INTO guard_state ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})", tuple(r.values()))
        self._con.commit()

    def uids(self) -> list[int]:
        with self._lock:
            return [r[0] for r in self._con.execute("SELECT uid FROM guard_state WHERE is_on = 1")]

    def view(self, uid: int) -> dict:
        with self._lock:
            r = self._row(uid)
            return {"on": bool(r["is_on"]), "day_loss_pct": r["day_loss_pct"], "stop_pct": r["stop_pct"], "base_equity": r["base_equity"],
                    "base_ms": r["base_ms"], "max_pct": self.c.max_pct, "check_sec": self.c.check_sec,
                    "connected": self.j.status(uid).get("connected", False), "last": self._last.get(uid) if r["is_on"] else None}

    def set(self, uid: int, on: bool, day_loss_pct: float, stop_pct: float) -> dict:
        for v in (day_loss_pct, stop_pct):
            if not (math.isfinite(v) and 0 < v <= self.c.max_pct):
                raise JournalError(f"0보다 크고 {self.c.max_pct:g} 이하인 %로 넣어 주세요")
        if on and not self.j.status(uid).get("connected"):
            raise JournalError("바이비트 키가 등록되어 있지 않습니다")
        with self._lock:
            r = self._row(uid)
            if on and not r["is_on"]:
                r |= {"day": None, "base_equity": None, "base_ms": None, "seen": "[]"}      # 꺼 둔 동안의 옛 기준으로 재지 않는다
                self._last.pop(uid, None)
                self._fails.pop(uid, None)
            self._save(r | {"is_on": int(on), "day_loss_pct": day_loss_pct, "stop_pct": stop_pct, "stage": 0})
        return self.view(uid)

    def rebase(self, uid: int) -> dict:
        """오늘 기준 자산을 다시 잡는다(입출금한 날). 다음 확인 때의 자산이 새 기준이 된다."""
        with self._lock:
            self._save(self._row(uid) | {"day": None, "base_equity": None, "base_ms": None, "stage": 0})
            self._last.pop(uid, None)
        return self.view(uid)

    def check(self, uid: int) -> list[dict]:
        """계좌를 한 번 읽어 판단하고, 보낼 알림(payload)을 돌려준다. 거래소에 쓰는 요청은 없다."""
        now = self._now()
        kst = datetime.fromtimestamp(now / 1000, KST)
        day, hm = kst.strftime("%Y-%m-%d"), kst.strftime("%H:%M")
        try:
            snap = self._factory(*self.j.secrets(uid)).snapshot(self.c.category, self.c.settle_coin)
        except JournalError as e:
            with self._lock:
                n = self._fails[uid] = self._fails.get(uid, 0) + 1
                self._last[uid] = (self._last.get(uid) or {}) | {"error": str(e)}
            return [fail_payload(str(e), hm)] if n == self.c.fail_alert else []
        with self._lock:
            r, out = self._row(uid), []
            if not r["is_on"]:                       # 읽는 사이에 껐다
                return []
            self._fails[uid] = 0
            eq, loss = snap["equity"], None
            if eq is not None and r["day"] != day:
                r |= {"day": day, "base_equity": eq, "base_ms": now, "stage": 0}
            if eq is not None and r["base_equity"] and r["base_equity"] > 0:
                loss = (r["base_equity"] - eq) / r["base_equity"] * 100
                stage = HIT if loss >= r["day_loss_pct"] else WARN if loss >= r["day_loss_pct"] * self.c.warn_frac else 0
                if stage > r["stage"]:
                    r["stage"] = stage
                    out.append(loss_payload(stage, loss, r["day_loss_pct"], hm))
            found = issues(snap, r["stop_pct"])
            seen = set(json.loads(r["seen"]))
            if fresh := [x for x in found if x["key"] not in seen]:
                out.append(issue_payload(fresh, r["stop_pct"], hm, self.c.show_max))
            r["seen"] = json.dumps(sorted(x["key"] for x in found))
            self._save(r)
            self._last[uid] = {"ts": now, "equity": eq, "loss_pct": round(loss, 2) if loss is not None else None, "stage": r["stage"],
                               "issues": found, "error": None}
            return out

    def close(self) -> None:
        self._con.close()
