"""보유 종목 추적: 매수가·진입 후 최고가·저점과, 종목마다 고른 '중점 항목'의 점검.

- 항목은 다섯 묶음이다: 손실 관리 / 매수세 감소 / 과열 후 꺾임 / 반등·회복 / 거래량·이슈.
- 모든 항목을 계속 계산해 화면에 보여 주고, 사용자가 고른 중점 항목(focus)이 새로 켜질 때만 알림을 낸다.
- 찾은 조건(cond, 예: 사용자조건2)을 적어 두면 그 조건에 지금도 맞는지 항목별로 대조한다.
조건은 사용자가 정한 점검 기준이며 매매 지시가 아니다(P-9). 확률을 표시하지 않는다(P-8).
지표(RSI·볼린저·이평)는 확정 1시간봉만 쓴다. 진행 중 봉은 쓰지 않는다. 추적 해제는 삭제가 아니라 숨김이다.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.common.config import WatchCfg

WATCH_LABELS = {
    "watch_trail": "추적: 최고가 대비 되밀림",
    "watch_stop": "추적: 매수가 대비 손실",
    "watch_cond_off": "추적: 찾은 조건의 근거 변동",
    "watch_oi_exit": "추적: 가격·OI 동반 감소",
    "watch_ma_break": "추적: 1시간 이평 이탈",
    "watch_liq_down": "추적: 청산 동반 하락",
    "watch_rsi_cool": "추적: RSI 과열 후 꺾임",
    "watch_bb_back": "추적: 볼린저 상단 위→안",
    "watch_funding_hot": "추적: 펀딩비 과열",
    "watch_rebound": "추적: 저점 대비 반등",
    "watch_ma_reclaim": "추적: 1시간 이평 회복",
    "watch_vol_spike": "추적: 거래대금 급증",
    "watch_signal": "추적: 레이더 신호 발생",
    "watch_news": "추적: 거래소 새 공지",
}
# (묶음 키, 이름, 한 줄 설명, 항목들) — 화면의 중점 항목 선택과 같은 순서
WATCH_GROUPS = [
    ("loss", "손실 관리", "몇 % 빠지면 알릴지", ["watch_trail", "watch_stop"]),
    ("weak", "매수세 감소", "사던 힘이 빠지는 조짐", ["watch_cond_off", "watch_oi_exit", "watch_ma_break", "watch_liq_down"]),
    ("hot", "과열 후 꺾임", "너무 오른 뒤 식는 조짐", ["watch_rsi_cool", "watch_bb_back", "watch_funding_hot"]),
    ("up", "반등·회복", "빠진 뒤 다시 오르는 조짐", ["watch_rebound", "watch_ma_reclaim"]),
    ("act", "거래량·이슈", "거래가 몰리거나 새 소식", ["watch_vol_spike", "watch_signal", "watch_news"]),
]
GROUP_OF = {k: g[0] for g in WATCH_GROUPS for k in g[3]}
TONE = {"loss": "down", "weak": "down", "hot": "down", "up": "up", "act": "info"}
OVERRIDES = ("trail_pct", "stop_pct", "rebound_pct")

COLS = ("symbol", "entry_price", "entry_ms", "peak", "peak_ms", "note", "cond", "focus",
        "trail_pct", "stop_pct", "rebound_pct", "trough", "trough_ms", "basis", "closed_ms")
SCHEMA = """
CREATE TABLE IF NOT EXISTS {t} (
  symbol TEXT PRIMARY KEY,
  entry_price REAL NOT NULL,
  entry_ms INTEGER NOT NULL,
  peak REAL NOT NULL,
  peak_ms INTEGER NOT NULL,
  note TEXT
);
"""
# 이전 표(열 6개)에 더하는 열. 기존 행은 그대로 두고 빈 값(=기본 설정)으로 읽는다.
ADDED = {"cond": "TEXT", "focus": "TEXT", "trail_pct": "REAL", "stop_pct": "REAL", "rebound_pct": "REAL",
         "trough": "REAL", "trough_ms": "INTEGER", "basis": "TEXT", "closed_ms": "INTEGER"}


@dataclass
class Watch:
    symbol: str
    entry_price: float
    entry_ms: int
    peak: float
    peak_ms: int
    note: str = ""
    cond: str = ""                       # 이 종목을 찾은 사용자조건 id (없으면 "")
    focus: list[str] | None = None       # 알림을 받을 항목. None 이면 전부
    trail_pct: float | None = None       # None 이면 설정 파일 기본값
    stop_pct: float | None = None
    rebound_pct: float | None = None
    trough: float | None = None          # 최고가 이후 최저가(반등 판단용)
    trough_ms: int | None = None
    basis: dict | None = None            # 찾은 조건의 근거 항목별 마지막 상태 {항목 이름: 충족 여부} (변동 알림용)

    def wants(self, key: str) -> bool:
        return self.focus is None or key in self.focus


def migrate(con: sqlite3.Connection, table: str = "watch") -> None:
    if not re.fullmatch(r"watch(_u\d+)?", table):
        raise ValueError(table)
    con.executescript(SCHEMA.replace("{t}", table))
    have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    for col, typ in ADDED.items():
        if col not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    # 해제한 추적을 다시 등록할 때 이전 기록을 옮겨 두는 곳(지우지 않는다)
    con.execute(f"CREATE TABLE IF NOT EXISTS {table}_closed AS SELECT * FROM {table} WHERE 0")
    con.commit()


class WatchBook:
    def __init__(self, path: Path, table: str = "watch"):
        """table: 회원마다 표 하나. 대표 관리자(와 회원제 이전 기록)는 "watch", 다른 회원은 "watch_u<번호>"."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(path, check_same_thread=False)
        self.t = table
        migrate(self._con, table)
        self._lock = threading.Lock()
        self.items: dict[str, Watch] = {}
        q = f"SELECT {', '.join(COLS[:-1])} FROM {table} WHERE closed_ms IS NULL"
        for r in self._con.execute(q):
            d = dict(zip(COLS[:-1], r))
            d["note"], d["cond"] = d["note"] or "", d["cond"] or ""
            d["focus"] = json.loads(d["focus"]) if d["focus"] else None
            d["basis"] = json.loads(d["basis"]) if d["basis"] else None
            self.items[d["symbol"]] = Watch(**d)

    def _save(self, w: Watch) -> None:
        d = asdict(w)
        d["focus"] = None if w.focus is None else json.dumps(w.focus)
        d["basis"] = None if w.basis is None else json.dumps(w.basis, ensure_ascii=False)
        with self._lock:
            self._con.execute(f"INSERT OR REPLACE INTO {self.t} ({', '.join(COLS)}) VALUES ({', '.join('?' * len(COLS))})",
                              tuple(d[c] for c in COLS[:-1]) + (None,))
            self._con.commit()

    def add(self, symbol: str, entry_price: float, entry_ms: int, note: str = "", cond: str = "",
            focus: list[str] | None = None, **overrides: float | None) -> Watch:
        if not entry_price or entry_price <= 0:
            raise ValueError("entry_price must be > 0")
        w = Watch(symbol, float(entry_price), int(entry_ms), float(entry_price), int(entry_ms), note, cond,
                  clean_focus(focus), **{k: overrides.get(k) for k in OVERRIDES})
        with self._lock:      # 숨겨 둔 이전 기록은 보관 표로 옮긴 뒤 새로 쓴다
            self._con.execute(f"INSERT INTO {self.t}_closed SELECT * FROM {self.t} WHERE symbol = ? AND closed_ms IS NOT NULL",
                              (symbol,))
            self._con.commit()
        self.items[symbol] = w
        self._save(w)
        return w

    def update(self, symbol: str, **changes) -> Watch:
        """중점 항목·기준값·찾은 조건·메모·매수가를 바꾼다. 넘기지 않은 값은 그대로."""
        w = self.items[symbol]
        for k, v in changes.items():
            if k == "focus":
                w.focus = clean_focus(v)
            elif k == "entry_price":
                if not v or v <= 0:
                    raise ValueError("entry_price must be > 0")
                w.entry_price = float(v)
            elif k == "cond":
                if v != w.cond:
                    w.cond, w.basis = v, None          # 조건이 바뀌면 근거 상태를 처음부터 다시 잡는다
            elif k in OVERRIDES or k == "note":
                setattr(w, k, v)
            else:
                raise KeyError(k)
        self._save(w)
        return w

    def set_basis(self, symbol: str, basis: dict) -> None:
        w = self.items.get(symbol)
        if w is not None and w.basis != basis:
            w.basis = basis
            self._save(w)

    def remove(self, symbol: str, now: int = 0) -> bool:
        """추적 해제 = 숨김. 기록은 남는다."""
        if symbol not in self.items:
            return False
        with self._lock:
            self._con.execute(f"UPDATE {self.t} SET closed_ms = ? WHERE symbol = ?", (now or 1, symbol))
            self._con.commit()
        del self.items[symbol]
        return True

    def update_peak(self, symbol: str, price: float | None, ts: int) -> bool:
        """최고가와, 최고가 이후 최저가를 갱신한다. 최고가가 바뀌면 True."""
        w = self.items.get(symbol)
        if w is None or price is None:
            return False
        if price > w.peak:
            w.peak, w.peak_ms, w.trough, w.trough_ms = price, ts, None, None
            self._save(w)
            return True
        if price < w.peak and (w.trough is None or price < w.trough):
            w.trough, w.trough_ms = price, ts
            self._save(w)
        return False

    def close(self) -> None:
        self._con.close()


def clean_focus(focus: list[str] | None) -> list[str] | None:
    if focus is None:
        return None
    bad = [k for k in focus if k not in WATCH_LABELS]
    if bad:
        raise ValueError(f"모르는 추적 항목: {', '.join(bad)}")
    return [k for k in WATCH_LABELS if k in focus]


# ---- 1시간봉 지표 (확정봉만) ------------------------------------------------
def rsi_series(closes: list[float], n: int) -> list[float | None]:
    """Wilder RSI. 앞 n개는 None."""
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(closes)):
        if i > n:
            ag = (ag * (n - 1) + gains[i - 1]) / n
            al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def _mean_sd(xs: list[float]) -> tuple[float, float]:
    m = sum(xs) / len(xs)
    return m, (sum((x - m) ** 2 for x in xs) / len(xs)) ** 0.5


def indicators(closes: list[float], c: WatchCfg) -> dict:
    """확정 1시간봉 종가 목록(오래된 → 최신)에서 최신 지표."""
    out: dict = {"bars": len(closes), "rsi": None, "rsi_recent_max": None, "bb_upper": None,
                 "bb_upper_prev": None, "ma": None, "ma_prev": None, "close": closes[-1] if closes else None,
                 "close_prev": closes[-2] if len(closes) > 1 else None}
    r = rsi_series(closes, c.rsi_len)
    if r and r[-1] is not None:
        out["rsi"] = round(r[-1], 1)
        recent = [x for x in r[-(c.rsi_lookback_bars + 1):-1] if x is not None]
        out["rsi_recent_max"] = round(max(recent), 1) if recent else None
    if len(closes) >= c.bb_len + 1:
        m, sd = _mean_sd(closes[-c.bb_len:])
        out["bb_upper"] = m + c.bb_k * sd
        m0, sd0 = _mean_sd(closes[-c.bb_len - 1:-1])
        out["bb_upper_prev"] = m0 + c.bb_k * sd0
    if len(closes) >= c.ma_len:
        out["ma"] = sum(closes[-c.ma_len:]) / c.ma_len
    if len(closes) >= c.ma_len + 1:
        out["ma_prev"] = sum(closes[-c.ma_len - 1:-1]) / c.ma_len
    return out


def evaluate_watch(w: Watch, row: dict | None, ind: dict, c: WatchCfg, extra: dict | None = None,
                   labels: dict | None = None) -> dict:
    """항목별 점검 결과. 데이터가 없으면 그 항목은 '판단 불가'(on=None).

    extra: {"cond": 찾은 조건 대조 결과(app.live.conditions.check), "news": 매수 뒤 올라온 거래소 공지 목록}
    """
    row, extra = row or {}, extra or {}
    price = row.get("price")
    stale = bool(row.get("stale"))
    conds: list[dict] = []
    trail = c.trail_pct if w.trail_pct is None else w.trail_pct
    stop = c.stop_pct if w.stop_pct is None else w.stop_pct
    reb = c.rebound_pct if w.rebound_pct is None else w.rebound_pct

    def add(key: str, on: bool | None, detail: str, **more) -> None:
        g = GROUP_OF[key]
        conds.append({"key": key, "label": WATCH_LABELS[key], "group": g, "tone": TONE[g], "focus": w.wants(key),
                      "on": None if stale else on, "detail": detail, **more})

    pnl = (price / w.entry_price - 1) * 100 if price else None
    dd = (price / w.peak - 1) * 100 if price else None
    add("watch_trail", None if dd is None else dd <= -trail,
        "-" if dd is None else f"최고가 {w.peak:g} 대비 {dd:+.2f}% (기준 -{trail:g}%)")
    add("watch_stop", None if pnl is None else pnl <= -stop,
        "-" if pnl is None else f"매수가 {w.entry_price:g} 대비 {pnl:+.2f}% (기준 -{stop:g}%)")

    ck = extra.get("cond")
    if not w.cond:
        add("watch_cond_off", None, "찾은 조건을 적어 두지 않았습니다 (설정에서 고를 수 있음)")
    elif not ck or ck.get("ok") is None:
        add("watch_cond_off", None, (ck or {}).get("note") or "조건 대조 준비 중", items=(ck or {}).get("items", []))
    else:
        failed = [i["label"] for i in ck["items"] if i["ok"] is False]
        add("watch_cond_off", not ck["ok"],
            f"{ck['name']}: " + ("지금도 해당" if ck["ok"] else f"벗어난 항목 {len(failed)}개 — " + ", ".join(failed)),
            items=ck["items"])
    oi, ch1 = row.get("oi_chg_1h"), row.get("chg_1h")
    add("watch_oi_exit", None if oi is None or ch1 is None else (oi <= -c.oi_drop_pct and ch1 < 0),
        "-" if oi is None or ch1 is None else f"OI 1시간 {oi:+.2f}%, 가격 1시간 {ch1:+.2f}% (기준 OI -{c.oi_drop_pct:g}%)")
    cl, clp, ma, map_ = ind.get("close"), ind.get("close_prev"), ind.get("ma"), ind.get("ma_prev")
    add("watch_ma_break", None if ma is None or cl is None else cl < ma,
        "-" if ma is None else f"최신 1시간 마감 {cl:g} / {c.ma_len}이평 {ma:.6g}")
    trig, ch5 = row.get("triggered") or [], row.get("chg_5m")
    add("watch_liq_down", None if ch5 is None else ("liq_5m" in trig and ch5 < 0),
        "-" if ch5 is None else f"5분 청산 {row.get('liq_5m') or 0:,.0f} USDT, 가격 5분 {ch5:+.2f}%")

    rsi, rmax = ind.get("rsi"), ind.get("rsi_recent_max")
    add("watch_rsi_cool", None if rsi is None or rmax is None else (rmax >= c.rsi_high and rsi < c.rsi_high),
        "-" if rsi is None else f"RSI {rsi} (직전 {c.rsi_lookback_bars}봉 최고 {rmax}, 기준 {c.rsi_high:g})")
    bu, bup = ind.get("bb_upper"), ind.get("bb_upper_prev")
    add("watch_bb_back", None if None in (cl, clp, bu, bup) else (clp > bup and cl <= bu),
        "-" if bu is None else f"최신 1시간 마감 {cl:g} / 상단 {bu:.6g}")
    f, fh = row.get("funding"), row.get("funding_high")
    if f is None:
        fdet = "-"
    elif fh is None:
        fdet = f"펀딩 {f * 100:.4f}%"
    else:
        fdet = f"펀딩 {f * 100:.4f}% (90일 상위 1% {fh * 100:.4f}%)"
    add("watch_funding_hot", None if f is None or fh is None else f >= fh, fdet)

    if price is None:
        add("watch_rebound", None, "-")
    elif w.trough is None:
        add("watch_rebound", False, f"최고가 {w.peak:g} 이후 눌림 없음 (기준: {c.rebound_min_drop_pct:g}% 이상 빠진 뒤 +{reb:g}%)")
    else:
        drop, up = (w.trough / w.peak - 1) * 100, (price / w.trough - 1) * 100
        add("watch_rebound", drop <= -c.rebound_min_drop_pct and up >= reb,
            f"최고가 대비 {drop:+.2f}%까지 빠진 저점 {w.trough:g}에서 {up:+.2f}% (기준 +{reb:g}%)")
    add("watch_ma_reclaim", None if None in (cl, clp, ma, map_) else (clp < map_ and cl >= ma),
        "-" if ma is None or clp is None else f"직전 마감 {clp:g} → 최신 {cl:g} / {c.ma_len}이평 {ma:.6g}")

    rv = row.get("rvol_1h_recent")
    add("watch_vol_spike", None if rv is None else rv >= c.vol_spike_mult,
        "-" if rv is None else f"1시간 거래대금이 최근 24시간의 {rv:.1f}배 (기준 {c.vol_spike_mult:g}배)"
        + ("" if ch1 is None else f", 가격 1시간 {ch1:+.2f}%"))
    names = [(labels or {}).get(k, k) for k in trig]
    add("watch_signal", None if "triggered" not in row else bool(trig),
        "레이더 기준을 넘은 항목 없음" if not trig else "레이더 기준 넘음: " + ", ".join(names))
    news = extra.get("news")
    add("watch_news", None if news is None else bool(news),
        "거래소 공지 확인 전" if news is None else "매수 뒤 새 공지 없음" if not news else f"새 공지 {len(news)}건 — {news[0]['title']}",
        news=news or [])

    on = [x["key"] for x in conds if x["on"]]
    return {**{k: v for k, v in asdict(w).items() if k != "basis"}, "price": price, "pnl_pct": None if pnl is None else round(pnl, 2),
            "from_peak_pct": None if dd is None else round(dd, 2), "stale": stale,
            "limits": {"trail_pct": trail, "stop_pct": stop, "rebound_pct": reb},
            "flow": {k: row.get(k) for k in ("chg_5m", "chg_1h", "chg_24h", "oi_chg_1h", "rvol_1h_recent",
                                             "funding", "turnover_24h")},
            "indicators": {k: ind.get(k) for k in ("bars", "rsi", "rsi_recent_max", "bb_upper", "ma", "close")},
            "conditions": conds, "on": on, "alerts": [x["key"] for x in conds if x["on"] and x["focus"]]}
