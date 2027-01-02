"""모의 투자 장부 (2026-12-20 지시: "모의거래화면을 하나 만든 다음에 실제로 모의금액으로 투자", "1차 손절·1차 익절이 오면 그대로 진행하고
2차 익절·2차 손절이 오면 그대로 진행"). AI투자조언의 점수·진입가·손절가·익절가가 실제로 얼마나 맞는지 실측으로 쌓기 위한 것이다.

- 거래소에 주문을 보내지 않는다. 거래소 계정·키를 쓰지 않는다. 가짜 자산으로 이 장부(events.sqlite 의 paper_trades)에만 적는다.
- 진입할 때 진입가·손절가·1차 익절가·2차 익절가를 정해 두면, 그 뒤는 가격만 보고 규칙대로 처리한다(모델을 부르지 않는다).
  · 진입 대기: 가격이 진입가에 닿으면 진입가로 체결. 기한(pending_ttl_min) 안에 닿지 않으면 취소.
  · 1차 손절: 손절가에 닿으면 전부 정리.
  · 1차 익절: 1차 익절가에 닿으면 tp1_frac 만큼 정리하고, 남은 수량의 손절가를 진입가로 옮긴다(= 2차 손절).
  · 2차 익절: 2차 익절가에 닿으면 남은 수량 정리. 2차 손절: 옮긴 손절가(진입가)에 닿으면 남은 수량 정리.
  · 보유 기한(max_hold_hours)이 지나면 그때 가격으로 정리.
- 체결 가정(실제보다 유리하게 잡지 않는다): 손절은 확인한 순간의 가격이 손절가보다 나쁘면 그 가격으로, 익절·진입(지정가)은 정한 가격으로 체결.
  같은 확인에서 손절과 익절이 함께 해당하면 손절을 먼저 본다. 수수료는 체결 금액의 fee_pct 를 진입·청산 때마다 뺀다.
  가격은 check_sec 마다 한 번 본다. 그 사이의 짧은 꼬리는 놓칠 수 있다.
- 수량: 위험액(자산 × risk_pct) ÷ |진입가 − 손절가|. 포지션 금액은 자산 × max_notional_x 를 넘기지 않는다.
  건마다 위험 비율(risk_pct)이나 증거금 비율(margin_pct)과 배율(leverage)을 따로 줄 수 있다(2026-12-20 지시: "롱과 숏, 포지션을 잡고 배율을 조정하면서").
  증거금 = 포지션 금액 ÷ 배율. 열린 건의 증거금 합은 자산을 넘지 못하고, 손절가가 청산 가격(진입가에서 1/배율만큼 반대쪽)보다 멀면 받지 않는다.
- 조건(rule): 그 회차에 사용자가 준 기준("마음대로", "매수세·미결제약정·펀딩비를 고려해서" 등)을 건마다 적어 두고, 조건별로 성적을 따로 낸다.
- 회원마다 장부가 따로 있다(uid). 회원은 자기 투자 기준(rule)을 적어 두고, 그 기준대로 한 모의 투자의 수익률을 보면서 기준을 고쳐 간다
  (2026-12-20 지시: "본인의 투자 판단을 할 때 중점적인 부분을 쓰고 그대로 투자하면 이익을 보는지 손해를 보는지 확인", "일주일간 확인 후 … 투자 스타일을 조금씩 변경").
- 초기화: 열린 건을 닫고 새 회차(epoch)를 시작한다. 시작 금액은 항상 start_equity_usdt. 지난 회차의 결과는 paper_rounds 에 남는다.
- 시작 요청(paper_requests): 회원이 [모의투자 시작]을 누르면 그때의 기준으로 요청이 접수된다. 운영자 도구가 대기 중인 요청을 읽어
  그 기준으로 채점해 진입을 올리고 끝났다고 적는다(2026-12-20 지시: "모의투자 시작 버튼도 만들어줘"). 처리 전인 요청은 회원마다 하나다.
- 보기 전용 공유(paper_shares): 장부 주인이 다른 회원에게 자기 장부를 보여 줄 수 있다. 받은 회원은 보기만 하고 기준·시작·초기화·닫기는 못 한다
  (2026-12-20 지시: "jos4488 아이디만 … 모의투자를 볼 수 있게만 공유").
- 기록은 지우지 않는다.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from app.common.config import PaperCfg
from app.common.timeutil import now_ms

SIDES = ("long", "short")
LIVE = ("pending", "open")
REASONS = {"reset": "초기화로 닫힘", "stop": "1차 손절", "stop2": "2차 손절(진입가)", "tp1": "1차 익절", "tp2": "2차 익절", "time": "보유 기한", "manual": "직접 정리",
           "trail": "따라 올린 손절선", "idle": "움직이지 않아 정리",      # app.live.livermore
           "expired": "진입가에 닿지 않아 취소", "canceled": "직접 취소"}
COLS = ("id", "batch", "symbol", "side", "status", "score", "prob", "action", "note", "created_ms", "expire_ms", "deadline_ms", "price_at",
        "entry", "stop0", "stop", "tp1", "tp2", "qty", "qty_open", "risk_usdt", "equity_at", "filled_ms", "fill_price", "tp1_ms",
        "closed_ms", "exit_reason", "realized_usdt", "fee_usdt", "legs", "rule", "leverage", "margin_usdt", "uid", "epoch",
        "fund_next_ms", "funding_usdt", "slip_pct")


class PaperError(Exception):
    """화면·도구에 그대로 보여 줄 한국어 메시지."""


class PaperBook:
    def __init__(self, db_path: Path, cfg: PaperCfg, clock=now_ms):
        self.c, self._clock = cfg, clock
        self._lock = threading.Lock()
        self._fund_rate: dict[int, float] = {}        # 건별로 마지막에 본 펀딩비율(정산 순간에 쓴다)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS paper_trades (
              id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT NOT NULL DEFAULT '', symbol TEXT NOT NULL, side TEXT NOT NULL,
              status TEXT NOT NULL, score REAL, prob REAL, action TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
              created_ms INTEGER NOT NULL, expire_ms INTEGER NOT NULL, deadline_ms INTEGER, price_at REAL NOT NULL,
              entry REAL NOT NULL, stop0 REAL NOT NULL, stop REAL NOT NULL, tp1 REAL NOT NULL, tp2 REAL,
              qty REAL NOT NULL, qty_open REAL NOT NULL, risk_usdt REAL NOT NULL, equity_at REAL NOT NULL,
              filled_ms INTEGER, fill_price REAL, tp1_ms INTEGER, closed_ms INTEGER, exit_reason TEXT,
              realized_usdt REAL NOT NULL DEFAULT 0, fee_usdt REAL NOT NULL DEFAULT 0, legs TEXT NOT NULL DEFAULT '[]');
            CREATE INDEX IF NOT EXISTS paper_trades_status ON paper_trades(status, id);
            CREATE TABLE IF NOT EXISTS paper_accounts (
              uid INTEGER PRIMARY KEY, rule TEXT NOT NULL DEFAULT '', epoch INTEGER NOT NULL DEFAULT 0, start_ms INTEGER NOT NULL, rule_ms INTEGER);
            CREATE TABLE IF NOT EXISTS paper_rounds (
              uid INTEGER NOT NULL, epoch INTEGER NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, rule TEXT NOT NULL DEFAULT '',
              equity_usdt REAL NOT NULL, n INTEGER NOT NULL, wins INTEGER NOT NULL, PRIMARY KEY (uid, epoch));
            CREATE TABLE IF NOT EXISTS paper_shares (
              owner INTEGER NOT NULL, viewer INTEGER NOT NULL, created_ms INTEGER NOT NULL, PRIMARY KEY (owner, viewer));
            CREATE TABLE IF NOT EXISTS paper_auto (
              uid INTEGER NOT NULL, cond TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, side TEXT NOT NULL, leverage REAL NOT NULL,
              margin_pct REAL NOT NULL, stop_pct REAL NOT NULL, tp1_pct REAL NOT NULL, tp2_pct REAL, updated_ms INTEGER NOT NULL, PRIMARY KEY (uid, cond));
            CREATE TABLE IF NOT EXISTS paper_signals (
              id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, cond TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', symbol TEXT NOT NULL,
              price REAL, brief TEXT NOT NULL DEFAULT '', created_ms INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'waiting', done_ms INTEGER, note TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS paper_requests (
              id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, epoch INTEGER NOT NULL, rule TEXT NOT NULL DEFAULT '',
              created_ms INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'waiting', done_ms INTEGER, placed INTEGER, note TEXT NOT NULL DEFAULT '');
        """)
        have = {r[1] for r in self.db.execute("PRAGMA table_info(paper_trades)")}
        for col, typ in (("rule", "TEXT NOT NULL DEFAULT ''"), ("leverage", "REAL"), ("margin_usdt", "REAL"),
                         ("uid", "INTEGER NOT NULL DEFAULT 0"), ("epoch", "INTEGER NOT NULL DEFAULT 0"),
                         ("fund_next_ms", "INTEGER"), ("funding_usdt", "REAL NOT NULL DEFAULT 0"), ("slip_pct", "REAL")):
            if col not in have:
                self.db.execute(f"ALTER TABLE paper_trades ADD COLUMN {col} {typ}")
        if "mode" not in {r[1] for r in self.db.execute("PRAGMA table_info(paper_auto)")}:
            self.db.execute("ALTER TABLE paper_auto ADD COLUMN mode TEXT NOT NULL DEFAULT 'ai'")
        self.db.commit()

    # ---- 읽기 ------------------------------------------------------------------------
    def _rows(self, where: str = "", args: tuple = ()) -> list[dict]:
        cur = self.db.execute(f"SELECT {', '.join(COLS)} FROM paper_trades {where} ORDER BY id", args)
        return [(t := dict(zip(COLS, r))) | {"legs": json.loads(t["legs"])} for r in cur.fetchall()]

    def live(self) -> list[dict]:
        with self._lock:
            return self._rows("WHERE status IN ('pending','open')")

    # ---- 회원별 장부 -----------------------------------------------------------------
    def _account(self, uid: int) -> dict:
        r = self.db.execute("SELECT rule, epoch, start_ms, rule_ms FROM paper_accounts WHERE uid = ?", (uid,)).fetchone()
        if r is None:
            first = self.db.execute("SELECT MIN(created_ms) FROM paper_trades WHERE uid = ?", (uid,)).fetchone()[0]
            r = ("", 0, first or self._clock(), None)
            self.db.execute("INSERT INTO paper_accounts (uid, rule, epoch, start_ms) VALUES (?,?,?,?)", (uid, r[0], r[1], r[2]))
        return {"uid": uid, "rule": r[0], "epoch": r[1], "start_ms": r[2], "rule_ms": r[3]}

    def set_rule(self, uid: int, text: str) -> dict:
        """내 투자 기준을 적는다. 다음 모의 진입부터 이 기준으로 한다(이미 들어간 건은 그때의 기준 그대로 남는다)."""
        text = (text or "").strip()
        if len(text) > self.c.rule_chars:
            raise PaperError(f"투자 기준은 {self.c.rule_chars}자까지입니다")
        with self._lock:
            self._account(uid)
            self.db.execute("UPDATE paper_accounts SET rule = ?, rule_ms = ? WHERE uid = ?", (text, self._clock(), uid))
            self.db.commit()
            return self._account(uid)

    def reset(self, uid: int) -> dict:
        """초기화: 열린 건을 닫고(손익에 넣지 않는다) 이번 회차의 결과를 남긴 뒤, 처음 금액으로 새 회차를 시작한다."""
        now = self._clock()
        with self._lock:
            a = self._account(uid)
            done = self._rows("WHERE uid = ? AND epoch = ? AND status = 'closed'", (uid, a["epoch"]))
            self.db.execute("UPDATE paper_trades SET status = 'canceled', closed_ms = ?, exit_reason = 'reset' WHERE uid = ? AND status IN ('pending','open')",
                            (now, uid))
            self.db.execute("INSERT OR REPLACE INTO paper_rounds (uid, epoch, start_ms, end_ms, rule, equity_usdt, n, wins) VALUES (?,?,?,?,?,?,?,?)",
                            (uid, a["epoch"], a["start_ms"], now, a["rule"], self._equity(uid, a["epoch"]), len(done),
                             sum(1 for t in done if t["realized_usdt"] > 0)))
            self.db.execute("UPDATE paper_requests SET status = 'canceled', done_ms = ?, note = '초기화로 취소' WHERE uid = ? AND status = 'waiting'", (now, uid))
            self.db.execute("UPDATE paper_accounts SET epoch = epoch + 1, start_ms = ? WHERE uid = ?", (now, uid))
            self.db.commit()
            return self._account(uid)

    # ---- 보기 전용 공유 ---------------------------------------------------------------
    def share(self, owner: int, viewer: int, on: bool = True) -> list[dict]:
        if owner == viewer:
            raise PaperError("자기 장부는 공유할 필요가 없습니다")
        with self._lock:
            if on:
                self.db.execute("INSERT OR IGNORE INTO paper_shares (owner, viewer, created_ms) VALUES (?,?,?)", (owner, viewer, self._clock()))
            else:
                self.db.execute("DELETE FROM paper_shares WHERE owner = ? AND viewer = ?", (owner, viewer))
            self.db.commit()
        return self.shares()

    def shares(self) -> list[dict]:
        with self._lock:
            return [{"owner": r[0], "viewer": r[1], "created_ms": r[2]} for r in self.db.execute("SELECT owner, viewer, created_ms FROM paper_shares ORDER BY created_ms")]

    def shared_owner(self, viewer: int) -> int | None:
        """이 회원에게 장부를 보여 주는 주인(여럿이면 가장 먼저 공유한 사람). 없으면 None."""
        with self._lock:
            r = self.db.execute("SELECT owner FROM paper_shares WHERE viewer = ? ORDER BY created_ms LIMIT 1", (viewer,)).fetchone()
        return None if r is None else r[0]

    # ---- 조건 자동 진입: 조건(숫자 규칙)에 새로 걸린 종목을 그 순간 가격으로 올린다. AI 호출 없음 ----------
    _AUTO = ("enabled", "side", "leverage", "margin_pct", "stop_pct", "tp1_pct", "tp2_pct", "updated_ms", "mode")
    MODES = ("ai", "fixed")      # ai = 포착한 종목을 AI 가 분석해 방향·크기·손절·익절을 정한다 / fixed = 아래에 정해 둔 방향·폭으로 바로 진입

    def auto_get(self, uid: int, cond: str) -> dict:
        a = self.c.auto
        d = {"enabled": False, "side": "long", "leverage": a.leverage, "margin_pct": a.margin_pct, "stop_pct": a.stop_pct,
             "tp1_pct": a.tp1_pct, "tp2_pct": a.tp2_pct, "updated_ms": None, "mode": "ai"}
        with self._lock:
            r = self.db.execute(f"SELECT {', '.join(self._AUTO)} FROM paper_auto WHERE uid = ? AND cond = ?", (uid, cond)).fetchone()
        if r:
            d = dict(zip(self._AUTO, r)) | {"enabled": bool(r[0])}
        return d

    def auto_set(self, uid: int, cond: str, spec: dict) -> dict:
        """조건 하나의 자동 진입 설정: 켬, 방향, 배율, 증거금 비율, 손절·익절 폭(%)."""
        try:
            side, lev, mp = spec["side"], float(spec["leverage"]), float(spec["margin_pct"])
            sp, t1 = float(spec["stop_pct"]), float(spec["tp1_pct"])
            t2 = float(spec["tp2_pct"]) if spec.get("tp2_pct") else None
        except (KeyError, TypeError, ValueError):
            raise PaperError("방향·배율·증거금·손절·익절 폭을 숫자로 넣어 주세요") from None
        mode = spec.get("mode") or "ai"
        if side not in SIDES or mode not in self.MODES:
            raise PaperError("방향은 롱 또는 숏, 진입 방식은 AI 판단 또는 정해 둔 폭입니다")
        if not 1 <= lev <= self.c.max_leverage:
            raise PaperError(f"배율은 1~{self.c.max_leverage:g}배입니다")
        if not 0 < mp <= self.c.max_margin_pct:
            raise PaperError(f"증거금 비율은 {self.c.max_margin_pct:g}%까지입니다")
        if sp <= 0 or t1 <= 0 or (side == "short" and max(t1, t2 or 0) >= 100):
            raise PaperError("손절·익절 폭은 0보다 커야 하고, 숏의 익절 폭은 100%보다 작아야 합니다")
        if sp >= 100 / lev:
            raise PaperError(f"{lev:g}배에서는 손절 폭 {sp:g}%에 닿기 전에 청산됩니다(손절 폭을 {100 / lev:g}%보다 작게)")
        if t2 is not None and t2 <= t1:
            raise PaperError("2차 익절 폭은 1차보다 커야 합니다(쓰지 않으려면 비워 두세요)")
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO paper_auto (uid, cond, enabled, side, leverage, margin_pct, stop_pct, tp1_pct, tp2_pct, updated_ms, mode)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (uid, cond, int(bool(spec.get("enabled"))), side, lev, mp, sp, t1, t2, self._clock(), mode))
            self.db.commit()
        return self.auto_get(uid, cond)

    def auto_place(self, uid: int, cond: str, name: str, symbol: str, price: float | None, note: str = "") -> dict:
        """조건에 걸린 종목을 지금 가격에 올린다(바로 체결). 손절가·익절가는 설정한 폭(%)으로 정한다."""
        s = self.auto_get(uid, cond)
        if not s["enabled"]:
            raise PaperError(f"{name}: 자동 진입이 꺼져 있습니다")
        if not price or price <= 0:
            raise PaperError(f"{symbol}: 지금 가격을 알 수 없습니다(실시간 값이 없거나 오래됨)")
        d = 1 if s["side"] == "long" else -1
        o = {"symbol": symbol, "side": s["side"], "entry": price, "stop": price * (1 - d * s["stop_pct"] / 100),
             "tp1": price * (1 + d * s["tp1_pct"] / 100), "tp2": price * (1 + d * s["tp2_pct"] / 100) if s["tp2_pct"] else None,
             "leverage": s["leverage"], "margin_pct": s["margin_pct"], "action": "조건 자동 진입", "note": note}
        return self.place(o, price, batch=f"auto:{cond}", rule=f"조건 자동 진입: {name}", uid=uid)

    # ---- 포착 대기 목록: 진입 방식이 'AI 판단'인 조건에 걸린 종목. 운영자 도구가 가져가 그 종목만 분석해 place 로 올린다 ----
    _SIG = ("id", "uid", "cond", "name", "symbol", "price", "brief", "created_ms", "status", "done_ms", "note")

    def _signals(self, where: str, args: tuple = ()) -> list[dict]:
        return [dict(zip(self._SIG, r)) for r in self.db.execute(f"SELECT {', '.join(self._SIG)} FROM paper_signals {where}", args).fetchall()]

    def signal_add(self, uid: int, cond: str, name: str, symbol: str, price: float | None, brief: str = "") -> dict | None:
        """포착 하나를 대기 목록에 올린다. 같은 장부에 같은 종목이 이미 기다리고 있으면 올리지 않는다."""
        with self._lock:
            if self.db.execute("SELECT 1 FROM paper_signals WHERE uid = ? AND symbol = ? AND status = 'waiting'", (uid, symbol)).fetchone():
                return None
            cur = self.db.execute("INSERT INTO paper_signals (uid, cond, name, symbol, price, brief, created_ms) VALUES (?,?,?,?,?,?,?)",
                                  (uid, cond, name, symbol, price, brief[:200], self._clock()))
            self.db.commit()
            return self._signals("WHERE id = ?", (cur.lastrowid,))[0]

    def signals_waiting(self) -> list[dict]:
        """기다리는 포착(오래된 순). signal_ttl_min 을 넘긴 것은 '늦음'으로 닫고 주지 않는다."""
        now = self._clock()
        with self._lock:
            self.db.execute("UPDATE paper_signals SET status = 'expired', done_ms = ?, note = '분석이 늦어 버림' WHERE status = 'waiting' AND created_ms < ?",
                            (now, now - int(self.c.auto.signal_ttl_min * 60_000)))
            self.db.commit()
            return self._signals("WHERE status = 'waiting' ORDER BY id")

    def signals_done(self, ids: list[int], note: str = "") -> int:
        with self._lock:
            n = 0
            for i in ids:
                n += self.db.execute("UPDATE paper_signals SET status = 'done', done_ms = ?, note = ? WHERE id = ? AND status = 'waiting'",
                                     (self._clock(), note[:200], i)).rowcount
            self.db.commit()
        return n

    def signals_recent(self, uid: int, limit: int = 8) -> list[dict]:
        with self._lock:
            return self._signals("WHERE uid = ? ORDER BY id DESC LIMIT ?", (uid, limit))

    # ---- 시작 요청 -------------------------------------------------------------------
    _REQ = ("id", "uid", "epoch", "rule", "created_ms", "status", "done_ms", "placed", "note")

    def _requests(self, where: str, args: tuple = ()) -> list[dict]:
        return [dict(zip(self._REQ, r)) for r in self.db.execute(f"SELECT {', '.join(self._REQ)} FROM paper_requests {where}", args).fetchall()]

    def request(self, uid: int) -> dict:
        """[모의투자 시작]: 지금 적혀 있는 기준으로 요청을 접수한다. 처리 전인 요청이 있으면 새로 만들지 않는다."""
        with self._lock:
            a = self._account(uid)
            if self._requests("WHERE uid = ? AND status = 'waiting'", (uid,)):
                raise PaperError("이미 접수된 요청이 있습니다. 채점이 끝나면 포지션이 들어옵니다")
            cur = self.db.execute("INSERT INTO paper_requests (uid, epoch, rule, created_ms) VALUES (?,?,?,?)", (uid, a["epoch"], a["rule"], self._clock()))
            self.db.commit()
            return self._requests("WHERE id = ?", (cur.lastrowid,))[0]

    def waiting(self) -> list[dict]:
        with self._lock:
            return self._requests("WHERE status = 'waiting' ORDER BY id")

    def finish(self, rid: int, placed: int, note: str = "") -> dict:
        with self._lock:
            cur = self.db.execute("UPDATE paper_requests SET status = 'done', done_ms = ?, placed = ?, note = ? WHERE id = ? AND status = 'waiting'",
                                  (self._clock(), placed, str(note or "")[:self.c.note_chars], rid))
            self.db.commit()
            if not cur.rowcount:
                raise PaperError("대기 중인 요청이 아닙니다")
            return self._requests("WHERE id = ?", (rid,))[0]

    def accounts(self) -> list[dict]:
        """장부가 있는 회원 모두: 투자 기준, 지금 자산, 열린 건·끝난 건 수(운영자 도구·관리자 화면)."""
        with self._lock:
            out = []
            for (u,) in self.db.execute("SELECT uid FROM paper_accounts ORDER BY uid").fetchall():
                a = self._account(u)
                n = self.db.execute("SELECT COALESCE(SUM(status IN ('pending','open')), 0), COALESCE(SUM(status = 'closed'), 0) FROM paper_trades"
                                    " WHERE uid = ? AND epoch = ?", (u, a["epoch"])).fetchone()
                eq = self._equity(u, a["epoch"])
                out.append(a | {"equity_usdt": round(eq, 2), "return_pct": round((eq / self.c.start_equity_usdt - 1) * 100, 2), "live": n[0], "closed": n[1]})
            return out

    def batch(self, batch: str, uid: int = 0, live: bool = False) -> list[dict]:
        """이번 회차에서 한 프로그램(batch)이 올린 건. live=True 면 아직 끝나지 않은 건만."""
        with self._lock:
            epoch = self._account(uid)["epoch"]
            self.db.commit()                                 # 장부가 처음 만들어졌을 수 있다. 열어 둔 채 두면 다른 연결이 쓰지 못한다
            return self._rows("WHERE uid = ? AND batch = ? AND epoch = ?" + (" AND status IN ('pending','open')" if live else ""), (uid, batch, epoch))

    def symbols(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self.db.execute("SELECT DISTINCT symbol FROM paper_trades WHERE status IN ('pending','open')")}

    def _equity(self, uid: int, epoch: int) -> float:
        return self.c.start_equity_usdt + (self.db.execute("SELECT COALESCE(SUM(realized_usdt), 0) FROM paper_trades WHERE uid = ? AND epoch = ?",
                                                           (uid, epoch)).fetchone()[0] or 0)

    def _save(self, t: dict) -> None:
        keys = [k for k in COLS if k != "id"]
        self.db.execute(f"UPDATE paper_trades SET {', '.join(k + ' = ?' for k in keys)} WHERE id = ?",
                        [json.dumps(t[k], ensure_ascii=False) if k == "legs" else t[k] for k in keys] + [t["id"]])

    # ---- 진입 ------------------------------------------------------------------------
    def place(self, o: dict, price: float | None, batch: str = "", rule: str = "", uid: int = 0) -> dict:
        """모의 진입 하나를 장부에 올린다. 지금 가격이 진입가보다 유리하면 지금 가격으로 바로 체결, 아니면 진입가에 닿을 때까지 기다린다."""
        sym, side = str(o.get("symbol") or "").upper(), o.get("side")
        if side not in SIDES or not sym:
            raise PaperError("종목과 방향(long | short)이 필요합니다")
        if not price or price <= 0:
            raise PaperError(f"{sym}: 지금 가격을 알 수 없습니다(실시간 값이 없거나 오래됨)")
        try:
            entry, stop, tp1 = float(o["entry"]), float(o["stop"]), float(o["tp1"])
            tp2 = float(o["tp2"]) if o.get("tp2") else None
            lev = float(o.get("leverage") or self.c.default_leverage)
            risk_pct = float(o.get("risk_pct") or self.c.risk_pct)
            margin_pct = float(o["margin_pct"]) if o.get("margin_pct") else None
        except (KeyError, TypeError, ValueError):
            raise PaperError(f"{sym}: 진입가·손절가·1차 익절가는 숫자로 넣어야 합니다") from None
        d = 1 if side == "long" else -1
        if min(entry, stop, tp1) <= 0 or (entry - stop) * d <= 0 or (tp1 - entry) * d <= 0:
            raise PaperError(f"{sym}: 롱은 손절가 < 진입가 < 1차 익절가, 숏은 그 반대여야 합니다")
        if tp2 is not None and (tp2 - tp1) * d <= 0:
            tp2 = None                                       # 2차 익절가가 1차보다 멀지 않으면 1차에서 전부 정리한다
        if (price - stop) * d <= 0:
            raise PaperError(f"{sym}: 지금 가격이 이미 손절가를 지났습니다")
        if not 1 <= lev <= self.c.max_leverage:
            raise PaperError(f"{sym}: 배율은 1~{self.c.max_leverage:g}배입니다")
        if not 0 < risk_pct <= self.c.max_risk_pct or (margin_pct is not None and not 0 < margin_pct <= self.c.max_margin_pct):
            raise PaperError(f"{sym}: 위험 비율은 {self.c.max_risk_pct:g}%까지, 증거금 비율은 {self.c.max_margin_pct:g}%까지입니다")
        if abs(entry - stop) / entry >= 1 / lev:
            raise PaperError(f"{sym}: {lev:g}배에서는 손절가에 닿기 전에 청산됩니다(손절 폭 {abs(entry - stop) / entry * 100:.2f}%)")
        now = self._clock()
        with self._lock:
            acct = self._account(uid)
            n = self.db.execute("SELECT COUNT(*), SUM(symbol = ? AND side = ?) FROM paper_trades WHERE uid = ? AND status IN ('pending','open')",
                                (sym, side, uid)).fetchone()
            if n[1]:
                raise PaperError(f"{sym}: 같은 방향의 모의 포지션이 이미 있습니다")
            if n[0] >= self.c.max_open:
                raise PaperError(f"동시에 둘 수 있는 모의 포지션은 {self.c.max_open}개까지입니다")
            eq = self._equity(uid, acct["epoch"])
            if eq <= 0:
                raise PaperError("모의 자산이 남아 있지 않습니다")
            if margin_pct is not None:                       # 증거금 × 배율로 크기를 정한다
                qty = eq * margin_pct / 100 * lev / entry
            else:                                            # 손절에 닿으면 자산의 risk_pct 를 잃는 크기
                qty = min(eq * risk_pct / 100 / abs(entry - stop), eq * self.c.max_notional_x / entry)
            margin = qty * entry / lev
            used = self.db.execute("SELECT COALESCE(SUM(margin_usdt), 0) FROM paper_trades WHERE uid = ? AND status IN ('pending','open')", (uid,)).fetchone()[0] or 0
            if used + margin > eq:
                raise PaperError(f"{sym}: 증거금이 모자랍니다(쓰는 중 {used:,.0f} + 이번 {margin:,.0f} > 자산 {eq:,.0f} USDT)")
            cur = self.db.execute(
                "INSERT INTO paper_trades (batch, symbol, side, status, score, prob, action, note, created_ms, expire_ms, price_at, entry, stop0, stop,"
                " tp1, tp2, qty, qty_open, risk_usdt, equity_at, rule, leverage, margin_usdt, uid, epoch) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (batch, sym, side, "pending", o.get("score"), o.get("prob"), str(o.get("action") or ""), str(o.get("note") or "")[:self.c.note_chars],
                 now, now + int(self.c.pending_ttl_min * 60_000), price, entry, stop, stop, tp1, tp2, qty, qty, qty * abs(entry - stop), eq,
                 str(rule or acct["rule"] or "")[:self.c.rule_chars], lev, margin, uid, acct["epoch"]))
            t = self._rows("WHERE id = ?", (cur.lastrowid,))[0]
            t["slip_pct"] = float(o["slip_pct"]) if o.get("slip_pct") else None      # 시장가로 정리할 때 더 불리하게 잡는 비율(진입가에는 부르는 쪽이 이미 넣었다)
            if (price - entry) * d <= 0:                     # 지금 가격이 진입가와 같거나 더 유리하다 → 지금 가격으로 체결
                self._fill(t, price, now)
                if o.get("hold_hours"):
                    t["deadline_ms"] = now + int(o["hold_hours"] * 3_600_000)
                self._save(t)
            self.db.commit()
        return t

    def _open_row(self, tid: int) -> dict:
        rows = self._rows("WHERE id = ? AND status = 'open'", (tid,))
        if not rows:
            raise PaperError("열려 있는 모의 포지션이 아닙니다")
        return rows[0]

    def add(self, tid: int, qty: float, price: float) -> dict:
        """들고 있는 건에 수량을 더한다(평균 단가가 바뀐다). 이익일 때만 받는다: 물타기는 하지 않는다."""
        now = self._clock()
        with self._lock:
            t = self._open_row(tid)
            d = 1 if t["side"] == "long" else -1
            if qty <= 0 or not price or (price - t["fill_price"]) * d <= 0:
                raise PaperError("이익이 난 건에만 더할 수 있습니다")
            margin = qty * price / t["leverage"]
            used = self.db.execute("SELECT COALESCE(SUM(margin_usdt), 0) FROM paper_trades WHERE uid = ? AND status IN ('pending','open')", (t["uid"],)).fetchone()[0] or 0
            if used + margin > self._equity(t["uid"], t["epoch"]):
                raise PaperError("증거금이 모자랍니다")
            t["fill_price"] = (t["fill_price"] * t["qty_open"] + price * qty) / (t["qty_open"] + qty)
            t["qty"] += qty
            t["qty_open"] += qty
            t["margin_usdt"] += margin
            t["legs"].append({"ms": now, "price": price, "qty": qty, "reason": "add", "pnl_usdt": 0.0})
            self._save(t)
            self.db.commit()
        return t

    def set_stop(self, tid: int, stop: float) -> dict:
        """손절선을 유리한 쪽으로만 옮긴다."""
        with self._lock:
            t = self._open_row(tid)
            if (stop - t["stop"]) * (1 if t["side"] == "long" else -1) > 0:
                t["stop"] = stop
                self._save(t)
                self.db.commit()
        return t

    def _fill(self, t: dict, price: float, now: int) -> None:
        t |= {"status": "open", "filled_ms": now, "fill_price": price, "deadline_ms": now + int(self.c.max_hold_hours * 3_600_000)}

    def _exit(self, t: dict, qty: float, price: float, reason: str, now: int) -> None:
        d = 1 if t["side"] == "long" else -1
        if t["slip_pct"] and reason not in ("tp1", "tp2"):
            price *= 1 - d * t["slip_pct"] / 100
        fee = qty * (t["fill_price"] + price) * self.c.fee_pct / 100          # 이 수량의 진입·청산 수수료
        pnl = qty * (price - t["fill_price"]) * d - fee
        t["legs"].append({"ms": now, "price": price, "qty": qty, "reason": reason, "pnl_usdt": round(pnl, 4)})
        t["qty_open"] -= qty
        t["realized_usdt"] += pnl
        t["fee_usdt"] += fee
        if t["qty_open"] <= t["qty"] * 1e-9:
            t |= {"qty_open": 0.0, "status": "closed", "closed_ms": now, "exit_reason": reason}

    # ---- 가격 확인 -------------------------------------------------------------------
    def _funding(self, t: dict, p: float, f: tuple | None, now: int) -> bool | None:
        """보유 중인 건의 펀딩비(2026-12-20 지시: "펀비로 인한 손해·이득과 거래비용까지 고려"). f = (펀딩비율, 다음 정산 시각).
        정산 시각을 지나는 순간 들고 있던 수량 × 그때 가격 × 정산 직전 비율만큼 주고받는다(비율이 양수면 롱이 내고 숏이 받는다).
        돌려주는 값: True = 정산함, False = 다음 정산 시각만 적어 둠, None = 바뀐 것 없음."""
        if not f or f[0] is None or not f[1]:
            return None
        rate, nxt = f
        if t["fund_next_ms"] and now >= t["fund_next_ms"]:
            r = self._fund_rate.pop(t["id"], rate)
            amt = -(1 if t["side"] == "long" else -1) * t["qty_open"] * p * r
            t["legs"].append({"ms": now, "price": p, "qty": t["qty_open"], "reason": "funding", "pnl_usdt": round(amt, 4), "rate_pct": round(r * 100, 4)})
            t["realized_usdt"] += amt
            t["funding_usdt"] = (t["funding_usdt"] or 0) + amt
            t["fund_next_ms"] = nxt if nxt > now else None
            return True
        self._fund_rate[t["id"]] = rate                       # 정산 직전에 본 비율을 쓴다(정산 뒤에는 다음 회차 예상치로 바뀐다)
        if not t["fund_next_ms"] and nxt > now:
            t["fund_next_ms"] = nxt
            return False
        return None

    def step(self, prices: dict[str, float], now: int | None = None, funding: dict | None = None) -> list[dict]:
        """열려 있는 건마다 가격을 한 번 본다. 바뀐 건을 {"trade", "what"} 목록으로 돌려준다. 가격이 없는 종목은 건드리지 않는다(기한 취소만 한다)."""
        now = now or self._clock()
        out: list[dict] = []
        dirty = False
        with self._lock:
            for t in self._rows("WHERE status IN ('pending','open')"):
                p, d, what = prices.get(t["symbol"]), 1 if t["side"] == "long" else -1, []
                if t["status"] == "open" and p:
                    fd = self._funding(t, p, (funding or {}).get(t["symbol"]), now)
                    if fd:
                        what.append("funding")
                    elif fd is False:
                        self._save(t)
                        dirty = True
                if t["status"] == "pending":
                    if p and (p - t["entry"]) * d <= 0:
                        self._fill(t, t["entry"], now)
                        what.append("fill")
                    elif now >= t["expire_ms"]:
                        t |= {"status": "expired", "closed_ms": now, "exit_reason": "expired"}
                        what.append("expired")
                elif p:
                    if (p - t["stop"]) * d <= 0:
                        r = "stop2" if t["tp1_ms"] else "stop" if t["stop"] == t["stop0"] else "trail"
                        self._exit(t, t["qty_open"], p, r, now)
                        what.append(r)
                    else:
                        if not t["tp1_ms"] and (p - t["tp1"]) * d >= 0:
                            t["tp1_ms"] = now
                            self._exit(t, t["qty_open"] if t["tp2"] is None else t["qty"] * self.c.tp1_frac, t["tp1"], "tp1", now)
                            if self.c.stop_to_entry:
                                t["stop"] = t["fill_price"]
                            what.append("tp1")
                        if t["status"] == "open" and t["tp1_ms"] and t["tp2"] is not None and (p - t["tp2"]) * d >= 0:
                            self._exit(t, t["qty_open"], t["tp2"], "tp2", now)
                            what.append("tp2")
                        if t["status"] == "open" and now >= t["deadline_ms"]:
                            self._exit(t, t["qty_open"], p, "time", now)
                            what.append("time")
                if what:
                    self._save(t)
                    out += [{"trade": t, "what": w} for w in what]
            if out or dirty:
                self.db.commit()
        return out

    def close(self, tid: int, price: float | None, uid: int | None = None, reason: str = "manual") -> dict:
        """직접 닫는다: 진입 대기는 취소, 보유 중은 지금 가격으로 정리. uid 를 주면 그 회원의 건만 닫는다."""
        now = self._clock()
        with self._lock:
            rows = self._rows("WHERE id = ? AND status IN ('pending','open')", (tid,))
            if not rows or (uid is not None and rows[0]["uid"] != uid):
                raise PaperError("열려 있는 모의 포지션이 아닙니다")
            t = rows[0]
            if t["status"] == "pending":
                t |= {"status": "canceled", "closed_ms": now, "exit_reason": "canceled"}
            elif not price or price <= 0:
                raise PaperError("지금 가격을 알 수 없어 정리하지 못했습니다")
            else:
                self._exit(t, t["qty_open"], price, reason, now)
            self._save(t)
            self.db.commit()
        return t

    # ---- 성적 ------------------------------------------------------------------------
    @staticmethod
    def stats(ts: list[dict]) -> dict:
        """끝난 거래 묶음의 실측. r = 손익 ÷ 처음 건 위험액. tp1_first = 손절보다 1차 익절가에 먼저 닿은 건(조언의 AI 추정 확률과 견줄 값)."""
        n, wins = len(ts), [t for t in ts if t["realized_usdt"] > 0]
        loss = [t for t in ts if t["realized_usdt"] <= 0]
        probs = [t["prob"] for t in ts if t["prob"] is not None]
        avg = lambda xs: round(sum(xs) / len(xs), 2) if xs else None
        return {"n": n, "wins": len(wins), "win_rate": round(len(wins) / n * 100, 1) if n else None,
                "tp1_first": sum(1 for t in ts if t["tp1_ms"]), "tp1_rate": round(sum(1 for t in ts if t["tp1_ms"]) / n * 100, 1) if n else None,
                "ai_prob_avg": avg(probs), "pnl_usdt": round(sum(t["realized_usdt"] for t in ts), 2),
                "avg_win": avg([t["realized_usdt"] for t in wins]), "avg_loss": avg([t["realized_usdt"] for t in loss]),
                "avg_r": avg([t["realized_usdt"] / t["risk_usdt"] for t in ts if t["risk_usdt"] > 0])}

    def view(self, prices: dict[str, float] | None = None, uid: int = 0, limit: int = 200) -> dict:
        prices = prices or {}
        with self._lock:
            a = self._account(uid)
            self.db.commit()
            rows, eq = self._rows("WHERE uid = ? AND epoch = ?", (uid, a["epoch"])), self._equity(uid, a["epoch"])
            rounds = [dict(zip(("epoch", "start_ms", "end_ms", "rule", "equity_usdt", "n", "wins"), r)) for r in self.db.execute(
                "SELECT epoch, start_ms, end_ms, rule, equity_usdt, n, wins FROM paper_rounds WHERE uid = ? ORDER BY epoch DESC", (uid,)).fetchall()]
            req = self._requests("WHERE uid = ? AND epoch = ? ORDER BY id DESC LIMIT 1", (uid, a["epoch"]))
        for r in rounds:
            r["return_pct"] = round((r["equity_usdt"] / self.c.start_equity_usdt - 1) * 100, 2)
            r["equity_usdt"] = round(r["equity_usdt"], 2)
        done = [t for t in rows if t["status"] == "closed"]
        unreal = 0.0
        for t in rows:
            t["reason_text"] = REASONS.get(t["exit_reason"] or "", "")
            if t["status"] in LIVE:
                p = prices.get(t["symbol"])
                t["price"] = p
                if t["status"] == "open" and p:
                    t["unrealized_usdt"] = round(t["qty_open"] * (p - t["fill_price"]) * (1 if t["side"] == "long" else -1), 2)
                    unreal += t["unrealized_usdt"]
        bucket = lambda t: "점수 없음" if t["score"] is None else f"{int(t['score'])}점대"
        by_score = {k: self.stats([t for t in done if bucket(t) == k]) for k in sorted({bucket(t) for t in done}, reverse=True)}
        by_side = {s: self.stats([t for t in done if t["side"] == s]) for s in SIDES}
        rules = list(dict.fromkeys(t["rule"] or "조건 없음" for t in rows[::-1]))               # 최근에 쓴 조건부터
        by_rule = {k: self.stats([t for t in done if (t["rule"] or "조건 없음") == k]) | {"live": sum(1 for t in rows if t["status"] in LIVE and (t["rule"] or "조건 없음") == k)}
                   for k in rules}
        margin = sum(t["margin_usdt"] or 0 for t in rows if t["status"] in LIVE)
        start = self.c.start_equity_usdt
        return {"now": self._clock(), "start_equity_usdt": start, "equity_usdt": round(eq, 2), "unrealized_usdt": round(unreal, 2),
                "uid": uid, "rule": a["rule"], "rule_ms": a["rule_ms"], "round": a["epoch"] + 1, "start_ms": a["start_ms"], "rule_chars": self.c.rule_chars, "request": req[0] if req else None,
                "return_pct": round((eq / start - 1) * 100, 2), "return_with_open_pct": round(((eq + unreal) / start - 1) * 100, 2), "rounds": rounds,
                "rules": {"risk_pct": self.c.risk_pct, "max_notional_x": self.c.max_notional_x, "fee_pct": self.c.fee_pct, "tp1_frac": self.c.tp1_frac,
                          "stop_to_entry": self.c.stop_to_entry, "pending_ttl_min": self.c.pending_ttl_min, "max_hold_hours": self.c.max_hold_hours,
                          "max_open": self.c.max_open, "check_sec": self.c.check_sec,
                          "default_leverage": self.c.default_leverage, "max_leverage": self.c.max_leverage},
                "margin_used_usdt": round(margin, 2), "total": self.stats(done), "by_score": by_score, "by_side": by_side, "by_rule": by_rule,
                "unfilled": sum(1 for t in rows if t["status"] in ("expired", "canceled")),
                "fee_usdt": round(sum(t["fee_usdt"] or 0 for t in rows), 2), "funding_usdt": round(sum(t["funding_usdt"] or 0 for t in rows), 2),
                "live": [t for t in rows if t["status"] in LIVE], "closed": [t for t in rows if t["status"] not in LIVE][::-1][:limit]}
