"""차트 퀴즈(/quiz) 문제 만들기 (2027-01-02 지시, DEV_PLAN_v1 §9.56).

쓰는 법(backend 폴더에서): python -m app.jobs.quiz_build --cache <봉을 받아 둘 폴더>
- 봉: 바이낸스가 공개한 USDT 무기한 선물 일봉(data.binance.vision 월별 파일). 요금도 키도 없다.
- 신호: 기법 다섯 가지의 규칙으로 과거를 훑어 '그날 마감까지의 봉만' 보고 신호가 난 날을 찾는다(앞날 자료를 쓰지 않는다).
- 문제: 기법마다 일주일 뒤 오른 날 하나, 내린 날 하나를 난수로 뽑는다. 잘 맞은 예만 고르지 않으려는 것이다.
- 해설의 비율: 뽑은 문제가 아니라 그 신호 전체를 센 과거 실측이고 표본 수를 함께 적는다(§3.4 방식).
"""
from __future__ import annotations

import argparse
import io
import json
import random
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.common.config import QuizCfg, load_config

OUT = Path(__file__).resolve().parents[1] / "api" / "site" / "quiz.json"
URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um/monthly/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip"
DAY_MS = 86_400_000
O, H, L, C, V = 1, 2, 3, 4, 5
LEAN = {"livermore": "up", "turtle": "up", "dow": "down", "bollinger": "up", "rsi": "up"}     # 그 기법이 그날 기대한 쪽


def fetch(symbol: str, years: list[int], cache: Path) -> list[list[float]]:
    def month(ym: tuple[int, int]) -> list[list[float]]:
        f = cache / f"{symbol}-{ym[0]}-{ym[1]:02d}.zip"
        if not f.exists():
            with urllib.request.urlopen(URL.format(s=symbol, y=ym[0], m=ym[1]), timeout=60) as r:
                f.write_bytes(r.read())
        with zipfile.ZipFile(io.BytesIO(f.read_bytes())) as z:
            rows = z.read(z.namelist()[0]).decode().split()
        return [[int(c[0]), *(float(x) for x in c[1:6])] for c in (r.split(",") for r in rows) if c[0].isdigit()]
    with ThreadPoolExecutor(12) as pool:
        bars = sorted(b for part in pool.map(month, [(y, m) for y in years for m in range(1, 13)]) for b in part)
    for a, b in zip(bars, bars[1:]):
        if b[0] - a[0] != DAY_MS:
            raise ValueError(f"{symbol}: 빠지거나 겹친 날이 있습니다 ({a[0]} → {b[0]})")     # 채워 넣지 않는다
    return bars


def rsi(close: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(close)
    g = l = 0.0
    for i in range(1, len(close)):
        d = close[i] - close[i - 1]
        up, dn = max(d, 0), max(-d, 0)
        g, l = (g + up / n, l + dn / n) if i <= n else ((g * (n - 1) + up) / n, (l * (n - 1) + dn) / n)
        if i >= n:
            out[i] = 100.0 if l == 0 else 100 - 100 / (1 + g / l)
    return out


def swings(bars: list, pct: float) -> list[tuple[int, int, bool, float]]:
    """(확정된 날, 전환점 날, 고점인가, 가격). pct% 되돌린 날에야 확정된다."""
    out, d, hi, lo, k = [], 0, 0, 0, pct / 100
    for i in range(1, len(bars)):
        if d >= 0 and bars[i][H] > bars[hi][H]:
            hi = i
        if d <= 0 and bars[i][L] < bars[lo][L]:
            lo = i
        if d >= 0 and hi < i and bars[i][L] <= bars[hi][H] * (1 - k):
            out.append((i, hi, True, bars[hi][H])); d, lo = -1, i
        elif d <= 0 and lo < i and bars[i][H] >= bars[lo][L] * (1 + k):
            out.append((i, lo, False, bars[lo][L])); d, hi = 1, i
    return out


def signals(bars: list, c: QuizCfg) -> dict[str, list[int]]:
    """기법별 신호가 난 날. i 번째 날의 판단에는 i 번째 봉까지만 쓴다."""
    close = [b[C] for b in bars]
    r, piv = rsi(close), swings(bars, c.swing_pct)
    hit: dict[str, list[int]] = {k: [] for k in LEAN}

    def add(k: str, i: int) -> None:
        if not hit[k] or i - hit[k][-1] >= c.quiet_days:
            hit[k].append(i)

    for i in range(c.warm_bars, len(bars)):
        known = [p for p in piv if p[0] <= i]
        highs, lows = [p for p in known if p[2]], [p for p in known if not p[2]]
        if highs and highs[-1][0] < i and close[i] > highs[-1][3] and all(close[j] <= highs[-1][3] for j in range(highs[-1][0], i)):
            add("livermore", i)
        if close[i] > max(b[H] for b in bars[i - 20:i]):
            add("turtle", i)
        if known and known[-1][0] == i and len(highs) > 1 and len(lows) > 1 and highs[-1][3] < highs[-2][3] and lows[-1][3] < lows[-2][3]:
            add("dow", i)
        w = close[i - 19:i + 1]
        m = sum(w) / 20
        if close[i] < m - 2 * (sum((x - m) ** 2 for x in w) / 20) ** .5:
            add("bollinger", i)
        if r[i] is not None and r[i] <= 30:
            add("rsi", i)
    return hit


def build(data: dict[str, list], c: QuizCfg) -> dict:
    h, rng = c.horizon_days, random.Random(c.seed)
    found: dict[str, list[tuple[str, int, float]]] = {k: [] for k in LEAN}
    base = [0, 0]
    for s, bars in data.items():
        for i in range(c.warm_bars, len(bars) - h):
            base[0] += 1
            base[1] += bars[i + h][C] > bars[i][C]
        for k, days in signals(bars, c).items():
            found[k] += [(s, i, (bars[i + h][C] / bars[i][C] - 1) * 100) for i in days if i + h < len(bars)]
    stats = {k: {"n": len(v), "up": sum(m > 0 for *_, m in v)} for k, v in found.items()}
    items, used = [], set()
    want = [(k, up) for k in LEAN for up in (True, False)]
    rng.shuffle(want)
    for k, up in want:
        pool = [x for x in found[k] if x[1] >= c.show_bars + c.warm_bars - 1 and abs(x[2]) >= c.min_move_pct and (x[2] > 0) == up and x[0] not in used]
        s, i, move = rng.choice(pool)
        used.add(s)                                      # 한 종목은 한 번만
        bars = data[s]
        part = bars[i - c.show_bars - c.warm_bars + 1:i + h + 1]
        k0 = 1000 / bars[i][C]                           # 문제 날 종가를 1000으로 맞춘다(가격으로 종목을 알아보지 못하게)
        top = max(b[V] for b in part)
        items.append({"id": k, "coin": s, "day": int(bars[i][0]), "move": round(move, 1),
                      "bars": [[int(b[0]), *(round(x * k0, 1) for x in b[1:5]), round(b[V] / top * 1000)] for b in part]})
    first, last = min(b[0][0] for b in data.values()), max(b[-1][0] for b in data.values())
    return {"horizon": h, "warm": c.warm_bars, "coins": len(data), "span": [int(first), int(last)],
            "base": {"n": base[0], "up": base[1]}, "stats": stats, "lean": LEAN, "items": items}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--years", type=int, nargs="+", default=[2024, 2025, 2026])
    a = ap.parse_args()
    c = load_config().live.server.quiz
    a.cache.mkdir(parents=True, exist_ok=True)
    out = build({s: fetch(s + "USDT", a.years, a.cache) for s in c.coins}, c)
    OUT.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    print(OUT, OUT.stat().st_size, out["stats"], out["base"])
    for q in out["items"]:
        print(q["id"], q["coin"], q["move"])


if __name__ == "__main__":
    main()
