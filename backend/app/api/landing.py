"""공개 소개 화면(로그인하지 않은 방문자가 / 에 오면 보는 페이지, /intro 는 누구나).

2026-12-18 지시: "코인 투자는 정보를 잘 모르고 하는 경우가 많은데, 기술적 분석이라도 도움을 받으면서 하라는 것"이 핵심.
2026-12-26 지시: 거장들의 말과 "모든 것은 차트에서 보인다"를 앞세운다. 하는 일의 핵심은 기술적 분석을 회원 기준에 맞춰 짜고 찾아 주는 것이고 AI투자조언은 보조다.
인용은 원문을 확인한 저작권 만료 책에서만 쓴다(번역은 우리가 했다). 이름은 출처로만 쓰고 추천·제휴처럼 보이게 하지 않는다.
화면의 숫자와 예시는 모두 운영 기록에서 그대로 읽는다(지어내지 않는다).
  - 레이더: 모두가 같이 보는 레이더 신호(events, RULE_LABELS 규칙만). 실시간은 회원 기능이라 `delay_min` 분 전 것까지만 보인다.
  - AI투자조언 예시·실측: 대표 관리자(uid 0)가 실제로 받은 조언과, 가격이 익절가·손절가 중 어디에 먼저 닿았는지의 대조 결과.
    회원(uid ≠ 0)의 기록은 쓰지 않는다. 메모(note)는 보여 주지 않는다.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from html import escape as e
from pathlib import Path

from app.common.config import BillingCfg, CompanyCfg
from app.live.signals import RULE_LABELS
from app.live.stories import STORIES

DAY_MS = 86_400_000
SIDE = {"long": "롱", "short": "숏"}


def _kst(ms: int, fmt: str = "%m.%d %H:%M") -> str:
    return time.strftime(fmt, time.gmtime(ms / 1000 + 9 * 3600))


def _px(v) -> str:
    if v is None:
        return "-"
    v = float(v)
    a = abs(v)
    d = 2 if a >= 100 else 4 if a >= 1 else 5 if a >= 0.01 else 7
    return f"{v:,.{d}f}".rstrip("0").rstrip(".")


def _move(side: str, base, out) -> float | None:
    """base 가격에서 out 가격까지의 손익(%). 배율·수수료는 넣지 않는다. 값이 없으면 None(0 으로 채우지 않는다)."""
    if not base or not out:
        return None
    return (out - base) / base * 100 * (-1 if side == "short" else 1)


def _tally(rows: list[tuple], total: int) -> dict | None:
    """결과가 난 조언의 집계. 손익은 조언을 받은 순간의 가격에서 먼저 닿은 선까지로 잰다."""
    if not rows:
        return None
    mean = lambda v: sum(v) / len(v) if v else None      # noqa: E731
    pl: dict[str, list[float]] = {"tp1": [], "sl": []}
    under = 0                                            # 익절가에 먼저 닿았지만 원래 진입가보다는 손해였던 보유 건
    for _, outcome, side, entry, held, price, out in rows:
        m = _move(side, price, out)
        if m is not None:
            pl[outcome].append(m)
        own = _move(side, entry, out)
        under += bool(outcome == "tp1" and held and own is not None and own < 0)
    return {"decided": len(rows), "tp1": sum(r[1] == "tp1" for r in rows), "sl": sum(r[1] == "sl" for r in rows),
            "since": min(r[0] for r in rows), "total": total, "tp1_under_entry": under, "measured": len(pl["tp1"]) + len(pl["sl"]),
            "avg_pct": mean(pl["tp1"] + pl["sl"]), "avg_tp1_pct": mean(pl["tp1"]), "avg_sl_pct": mean(pl["sl"])}


class Showcase:
    """운영 기록에서 소개 화면에 쓸 숫자를 읽는다. 요청마다 DB 를 읽지 않게 `ttl_sec` 동안 기억한다."""

    def __init__(self, db_path: Path, ttl_sec: int = 300, delay_min: int = 30, clock=lambda: int(time.time() * 1000)):
        self.db_path, self.ttl, self.delay, self._clock = db_path, ttl_sec, delay_min, clock
        self._lock = threading.Lock()
        self._cache: tuple[int, dict] | None = None

    def snapshot(self) -> dict:
        now = self._clock()
        with self._lock:
            if self._cache and now - self._cache[0] < self.ttl * 1000:
                return self._cache[1]
        try:
            data = self._read(now)
        except (sqlite3.Error, ValueError):
            data = {"ok": False}
        with self._lock:
            self._cache = (now, data)
        return data

    def _read(self, now: int) -> dict:
        if not self.db_path.exists():
            return {"ok": False}
        con = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True)
        try:
            rules = list(RULE_LABELS)
            q = ",".join("?" * len(rules))
            since, upto = now - DAY_MS, now - self.delay * 60_000
            counts = con.execute(f"SELECT rule, COUNT(*) FROM events WHERE ts > ? AND rule IN ({q}) GROUP BY rule ORDER BY 2 DESC",
                                 (since, *rules)).fetchall()
            n_sym = con.execute(f"SELECT COUNT(DISTINCT symbol) FROM events WHERE ts > ? AND rule IN ({q})", (since, *rules)).fetchone()[0]
            recent = con.execute(f"SELECT ts, symbol, rule, message FROM events WHERE ts > ? AND ts <= ? AND rule IN ({q}) ORDER BY ts DESC LIMIT 7",
                                 (since, upto, *rules)).fetchall()
            tabs = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            record, sample = None, None
            if {"advice_runs", "advice_pos"} <= tabs:
                own = "FROM advice_runs r JOIN advice_pos p ON p.id = r.pos_id WHERE COALESCE(p.uid, 0) = 0"
                total = con.execute(f"SELECT COUNT(*) {own} AND r.plan IS NOT NULL").fetchone()[0]
                record = _tally(con.execute(f"SELECT r.ts, r.outcome, p.side, p.entry_price, p.held, r.price, r.outcome_price {own} "
                                            "AND r.outcome IN ('tp1', 'sl')").fetchall(), total)
                # 예시는 고르지 않는다: 결과가 난 것 중 가장 최근 것을 이익이든 손실이든 그대로 보인다(2026-12-26 지시)
                row = con.execute("SELECT r.ts, p.symbol, p.side, p.entry_price, r.price, r.plan, r.outcome, r.outcome_ms, r.outcome_price, p.held "
                                  f"{own} AND r.outcome IN ('tp1', 'sl') AND r.plan IS NOT NULL ORDER BY r.outcome_ms DESC, r.id DESC LIMIT 1").fetchone()
                if row:
                    plan = json.loads(row[5])
                    if isinstance(plan, dict) and plan.get("headline"):
                        sample = {"ts": row[0], "symbol": row[1], "side": row[2], "entry": row[3], "price": row[4], "plan": plan,
                                  "outcome": row[6], "outcome_ms": row[7], "outcome_price": row[8], "held": bool(row[9])}
        finally:
            con.close()
        return {"ok": True, "now": now, "counts": counts, "signals": sum(c for _, c in counts), "symbols": n_sym,
                "recent": recent, "record": record, "sample": sample, "delay": self.delay}


# ---- 화면 -------------------------------------------------------------------------------
_CSS = """
:root{--bg:#0d0f13;--bg2:#13161c;--panel:#161a21;--line:#252a33;--line2:#323844;--text:#e8eaee;--dim:#9aa3b2;--faint:#6b7382;
--accent:#5aa9ff;--up:#2fc28a;--down:#ff6b6b;--warn:#f0b54a;--max:1120px;--gut:clamp(16px,4vw,40px)}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.65 "Pretendard Variable",Pretendard,system-ui,-apple-system,"Malgun Gothic",sans-serif;
-webkit-font-smoothing:antialiased;word-break:keep-all}
a{color:inherit}
.wrap{max-width:var(--max);margin:0 auto;padding:0 var(--gut)}
.num,.mono{font-variant-numeric:tabular-nums;font-feature-settings:"tnum"}
.mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
.top{position:sticky;top:0;z-index:5;background:rgba(13,15,19,.86);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.top .wrap{display:flex;align-items:center;gap:28px;height:60px}
.brand{display:flex;align-items:center;gap:9px;font-weight:700;letter-spacing:-.01em;text-decoration:none;font-size:17px}
.brand i{width:18px;height:18px;border-radius:50%;border:2px solid var(--accent);position:relative;display:block}
.brand i:after{content:"";position:absolute;inset:3px;border-radius:50%;background:var(--accent)}
.nav{display:flex;gap:22px;font-size:14px;color:var(--dim)}.nav a{text-decoration:none}.nav a:hover{color:var(--text)}
.sp{flex:1}
.btn{display:inline-flex;align-items:center;gap:8px;height:42px;padding:0 18px;border-radius:8px;font-weight:600;font-size:15px;text-decoration:none;
border:1px solid var(--line2);transition:transform .15s ease,background .15s ease,border-color .15s ease;white-space:nowrap}
.btn:hover{transform:translateY(-1px);border-color:var(--faint)}.btn:active{transform:translateY(0) scale(.98)}
.btn.pri{background:var(--accent);border-color:var(--accent);color:#06121f}.btn.pri:hover{background:#78b9ff}
.btn.sm{height:36px;padding:0 14px;font-size:14px}
.top .btn+.btn{margin-left:-18px}
.hero{padding:clamp(48px,8vh,96px) 0 clamp(56px,9vh,104px);border-bottom:1px solid var(--line)}
.hero .wrap{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.05fr);gap:56px;align-items:center}
.kicker{font-size:13px;color:var(--accent);font-weight:600;letter-spacing:.02em;margin:0 0 18px}
h1{font-size:clamp(32px,4.4vw,52px);line-height:1.22;letter-spacing:-.025em;margin:0 0 22px;font-weight:700}
.lead{font-size:17px;color:#c6ccd6;margin:0 0 28px;max-width:34em}
.facts{display:flex;gap:28px;margin:0 0 32px;padding:16px 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
.facts div{font-size:13px;color:var(--dim)}.facts b{display:block;font-size:24px;color:var(--text);letter-spacing:-.01em}
.cta{display:flex;gap:10px;flex-wrap:wrap}
.cta small{flex-basis:100%;color:var(--faint);font-size:13px;margin-top:6px}
.frame{background:var(--panel);border:1px solid var(--line2);border-radius:12px;overflow:hidden;box-shadow:0 30px 80px -30px rgba(0,0,0,.7)}
.frame .bar{display:flex;align-items:center;gap:10px;padding:11px 16px;border-bottom:1px solid var(--line);font-size:13px;color:var(--dim)}
.frame .bar b{color:var(--text);font-weight:600}
.live{display:inline-flex;align-items:center;gap:6px;margin-left:auto;font-size:12px}
.live:before{content:"";width:7px;height:7px;border-radius:50%;background:var(--up);animation:ping 2.4s infinite}
@keyframes ping{0%{box-shadow:0 0 0 0 rgba(47,194,138,.5)}70%,100%{box-shadow:0 0 0 8px rgba(47,194,138,0)}}
.sig{display:grid;grid-template-columns:44px 1fr;gap:4px 14px;padding:12px 16px;border-bottom:1px solid var(--line);font-size:13px;transition:background .15s}
.sig:last-of-type{border-bottom:0}.sig:hover{background:#1a1f27}
.sig time{color:var(--faint)}.sig .s{font-weight:600}.sig .s em{font-style:normal;font-weight:500;color:var(--accent);margin-left:8px;font-size:12px}
.sig p{grid-column:2;margin:0;color:var(--dim);line-height:1.5}
.frame .foot{padding:10px 16px;font-size:12px;color:var(--faint);border-top:1px solid var(--line);background:var(--bg2)}
section.blk{padding:clamp(72px,12vh,128px) 0;border-bottom:1px solid var(--line)}
h2{font-size:clamp(26px,3.1vw,38px);line-height:1.3;letter-spacing:-.02em;margin:0 0 18px;font-weight:700}
.sub{color:#c6ccd6;max-width:38em;margin:0 0 40px}
.two{display:grid;grid-template-columns:minmax(0,.9fr) minmax(0,1.1fr);gap:56px;align-items:start}
.said{margin:0 0 28px;padding:2px 0 2px 18px;border-left:2px solid var(--accent);max-width:34em}
.said p{margin:0;font-size:17px;color:var(--text)}.said cite{display:block;font-style:normal;font-size:13px;color:var(--faint);margin-top:6px}
.masters{border-top:1px solid var(--line)}
.masters figure{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);gap:20px 56px;margin:0;padding:36px 0;border-bottom:1px solid var(--line)}
.masters blockquote{margin:0;font-size:clamp(21px,2.3vw,28px);line-height:1.45;letter-spacing:-.015em;font-weight:600}
.masters blockquote small{display:block;font-size:14px;line-height:1.55;font-weight:400;letter-spacing:0;color:var(--faint);margin-top:12px}
.masters figcaption{font-size:15px;color:var(--dim)}.masters figcaption b{display:block;color:var(--text);margin-bottom:4px}
.masters figcaption cite{display:block;font-style:normal;font-size:13px;color:var(--faint);margin-top:12px}
.stsvg{display:block;width:100%;height:auto}.stsvg .l{fill:none;stroke:var(--accent);stroke-width:2.2;stroke-linejoin:round;stroke-linecap:round}
.stsvg .g{fill:none;stroke:var(--faint);stroke-width:1;stroke-dasharray:4 4}.stsvg .g.s{stroke:var(--warn);stroke-width:1.6;stroke-dasharray:none}
.stsvg .g.v{stroke:#3d4859;stroke-width:9;stroke-dasharray:none}.stsvg .g.p{stroke:#33404f;stroke-width:10;stroke-dasharray:none}
.stsvg .b{fill:rgba(90,169,255,.12)}.stsvg .d{fill:var(--bg);stroke:var(--text);stroke-width:1.5}.stsvg .t{fill:var(--faint);font-size:10px}.stsvg .m{fill:var(--text);font-size:11px;font-weight:600}
.shelf{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:20px;margin-bottom:28px}
.shelf a{display:block;text-decoration:none;background:var(--panel);border:1px solid var(--line2);border-radius:12px;padding:18px;transition:border-color .15s}
.shelf a:hover{border-color:var(--accent)}.shelf b{display:block;font-size:18px;margin-top:14px}.shelf span{display:block;color:var(--dim);font-size:15px}
.toc{display:flex;flex-wrap:wrap;gap:8px;margin-top:28px}.toc a{font-size:14px;text-decoration:none;color:#c6ccd6;border:1px solid var(--line2);border-radius:8px;padding:7px 12px}.toc a:hover{border-color:var(--accent)}
.story{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,.8fr);gap:24px 56px;align-items:start;padding:64px 0;border-bottom:1px solid var(--line);scroll-margin-top:60px}
.story h2{margin-bottom:4px}.story .who{color:var(--faint);font-size:14px;margin:0 0 18px}.story .tagline{font-size:19px;font-weight:600;margin:0 0 12px}
.story p{color:#c6ccd6;margin:0 0 20px}.story h3{font-size:15px;margin:0 0 8px}.story ol{margin:0 0 22px;padding-left:20px;color:#c6ccd6}.story li{margin-bottom:6px}
.story .pic{background:var(--panel);border:1px solid var(--line2);border-radius:12px;padding:18px;position:sticky;top:84px}.story .pic small,.story .src{color:var(--faint);font-size:12px}
.cond{list-style:none;margin:0 0 16px;padding:0;border-top:1px solid var(--line)}
.cond li{display:flex;justify-content:space-between;gap:16px;padding:12px 0;border-bottom:1px solid var(--line);font-size:15px;color:#c6ccd6}
.cond li b{white-space:nowrap;font-weight:600;color:var(--text)}
h3.mid{font-size:22px;letter-spacing:-.015em;margin:72px 0 14px}
.rules{border-top:1px solid var(--line)}
.rule{display:grid;grid-template-columns:minmax(0,1fr) 96px;gap:6px 16px;align-items:center;padding:14px 0;border-bottom:1px solid var(--line);font-size:15px}
.rule .bar2{grid-column:1/-1;height:3px;background:var(--line);border-radius:2px;overflow:hidden}
.rule .bar2 i{display:block;height:100%;background:var(--accent);transform-origin:left;transform:scaleX(0);transition:transform 1.1s cubic-bezier(.2,.7,.2,1)}
.in .rule .bar2 i,.rules.in .bar2 i{transform:scaleX(var(--w))}
.rule b{text-align:right;font-weight:600}
.rules small{display:block;color:var(--faint);font-size:12px;padding-top:12px}
.watch{list-style:none;padding:0;margin:0;display:grid;gap:18px}
.watch li{padding-left:18px;position:relative;color:var(--dim);font-size:15px}.watch li b{color:var(--text);display:block;font-size:16px;margin-bottom:2px}
.watch li:before{content:"";position:absolute;left:0;top:10px;width:6px;height:6px;border-radius:50%;background:var(--accent)}
.card{background:var(--panel);border:1px solid var(--line2);border-radius:12px;padding:22px}
.card .hd{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:14px}
.card .hd b{font-size:18px;margin-right:4px}.tag{font-size:12px;padding:2px 8px;border-radius:999px;border:1px solid var(--line2);color:var(--dim)}
.tag.short{color:var(--down);border-color:rgba(255,107,107,.4)}.tag.long{color:var(--up);border-color:rgba(47,194,138,.4)}
.score{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;padding:14px 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line);margin-bottom:14px}
.score strong{font-size:34px;line-height:1}.score span{color:var(--dim);font-size:14px}.score em{margin-left:auto;font-style:normal;font-size:12px;color:var(--warn)}
.card .head{font-size:16px;line-height:1.6;margin:0 0 16px}
.lv{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-bottom:16px}
.lv div{background:var(--bg2);border:1px solid var(--line);border-radius:8px;padding:10px 12px;font-size:12px;color:var(--dim)}
.lv div b{display:block;font-size:15px;color:var(--text);margin-top:2px}
.ex{list-style:none;margin:0 0 16px;padding:0;font-size:13px}
.ex li{display:grid;grid-template-columns:70px 1fr;gap:10px;padding:8px 0;border-top:1px solid var(--line);color:#c6ccd6}
.ex li span{font-size:12px;color:var(--faint)}.ex li span.on{color:var(--warn)}
.res{display:flex;gap:8px 12px;flex-wrap:wrap;align-items:center;padding:12px 14px;border-radius:8px;background:var(--bg2);border:1px solid var(--line2);font-size:14px}
.res span{color:var(--dim)}.res.gain{background:rgba(47,194,138,.08);border-color:rgba(47,194,138,.3)}.res.gain b{color:var(--up)}
.res.loss{background:rgba(255,107,107,.08);border-color:rgba(255,107,107,.3)}.res.loss b{color:var(--down)}
.steps{list-style:none;margin:0 0 28px;padding:0;counter-reset:s}
.steps li{counter-increment:s;display:grid;grid-template-columns:34px 1fr;gap:12px;padding:16px 0;border-bottom:1px solid var(--line);color:var(--dim);font-size:15px}
.steps li:first-child{border-top:1px solid var(--line)}
.steps li:before{content:counter(s,decimal-leading-zero);font-size:13px;color:var(--accent);font-weight:600;padding-top:2px}
.steps li b{color:var(--text);display:block}
.note{font-size:13px;color:var(--faint);margin:14px 0 0}
.big{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));border-top:1px solid var(--line2);border-bottom:1px solid var(--line2);margin:8px 0 28px}
.big div{padding:26px 20px 24px 0;border-right:1px solid var(--line)}.big div:last-child{border-right:0}
.big div+div{padding-left:22px}
.big b{display:block;font-size:clamp(34px,4.4vw,56px);line-height:1.05;letter-spacing:-.03em;font-weight:700;margin-bottom:6px}
.big span{font-size:14px;color:var(--dim)}
.big .g b{color:var(--up)}.big .r b{color:var(--down)}
.price{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));border:1px solid var(--line2);border-radius:12px;overflow:hidden}
.price div{padding:28px 26px;border-right:1px solid var(--line);transition:background .15s}.price div:last-child{border-right:0}.price div:hover{background:var(--bg2)}
.price h3{margin:0 0 6px;font-size:15px;color:var(--dim);font-weight:600}
.price b{display:block;font-size:30px;letter-spacing:-.02em;margin-bottom:12px}
.price p{margin:0;color:var(--dim);font-size:14px}
details{border-bottom:1px solid var(--line)}details:first-of-type{border-top:1px solid var(--line)}
summary{list-style:none;cursor:pointer;padding:20px 0;font-weight:600;display:flex;justify-content:space-between;gap:16px}
summary::-webkit-details-marker{display:none}summary:after{content:"+";color:var(--faint);font-weight:400;transition:transform .2s}
details[open] summary:after{transform:rotate(45deg)}
details p{margin:-6px 0 22px;color:var(--dim);max-width:46em}
.end{padding:clamp(72px,12vh,120px) 0;border-bottom:1px solid var(--line)}
.end h2{max-width:20em;margin-bottom:28px}
footer{padding:40px 0 56px;font-size:13px;color:var(--faint)}
footer .links{display:flex;gap:18px;margin-bottom:14px}footer .links a{color:var(--dim);text-decoration:none}footer .links a:hover{color:var(--text)}
footer p{margin:0 0 4px}
[data-enter]{opacity:0;transform:translateY(14px);animation:enter .8s cubic-bezier(.2,.7,.2,1) forwards}
[data-enter="2"]{animation-delay:.12s}[data-enter="3"]{animation-delay:.24s}
@keyframes enter{to{opacity:1;transform:none}}
.rv{opacity:0;transform:translateY(18px);transition:opacity .7s ease,transform .7s cubic-bezier(.2,.7,.2,1)}.rv.in{opacity:1;transform:none}
.no-js .rv{opacity:1;transform:none}
@media (prefers-reduced-motion:reduce){[data-enter],.rv{opacity:1;transform:none;animation:none;transition:none}.live:before{animation:none}.rule .bar2 i{transition:none}}
@media (max-width:900px){
.nav{display:none}.hero .wrap,.two{grid-template-columns:1fr;gap:40px}
.masters figure,.story,.shelf{grid-template-columns:1fr;gap:6px}.shelf{gap:14px}.story{padding:44px 0;gap:20px}.story .pic{position:static;order:-1}
.masters figure{gap:18px;padding:28px 0}.big{grid-template-columns:repeat(2,minmax(0,1fr))}.big div:nth-child(2){border-right:0}
.big div:nth-child(3){padding-left:0}.big div:nth-child(n+3){border-top:1px solid var(--line)}
.price{grid-template-columns:1fr}.price div{border-right:0;border-bottom:1px solid var(--line)}.price div:last-child{border-bottom:0}
.lv{grid-template-columns:1fr 1fr}.facts{gap:18px;flex-wrap:wrap}}
@media (max-width:480px){.top .login{display:none}.top .btn+.btn{margin-left:0}.big b{font-size:32px}.facts b{font-size:20px}}
"""

_JS = """
(function(){
  var els=document.querySelectorAll('.rv');
  if(!('IntersectionObserver' in window)){els.forEach(function(x){x.classList.add('in')});return;}
  var io=new IntersectionObserver(function(es){es.forEach(function(en){if(en.isIntersecting){en.target.classList.add('in');io.unobserve(en.target);}})},{threshold:.12});
  els.forEach(function(x){io.observe(x)});
})();
"""


def _recent(d: dict) -> str:
    rows = "".join(
        f'<div class="sig"><time class="num">{_kst(ts, "%H:%M")}</time><div class="s">{e(sym.replace("USDT", ""))}'
        f'<em>{e(RULE_LABELS.get(rule, rule))}</em></div><p>{e(msg or "")}</p></div>'
        for ts, sym, rule, msg in d.get("recent", []))
    return rows or '<div class="sig"><time>-</time><div class="s">기록을 불러오지 못했습니다</div></div>'


def _rules(d: dict) -> str:
    counts = d.get("counts") or []
    top = max((c for _, c in counts), default=1)
    rows = "".join(f'<div class="rule"><span>{e(RULE_LABELS.get(r, r))}</span><b class="num">{c:,}건</b>'
                   f'<div class="bar2"><i style="--w:{c / top:.3f}"></i></div></div>' for r, c in counts[:8])
    return rows + '<small>최근 24시간, 레이더가 실제로 울린 횟수</small>' if rows else ""


def _sample(d: dict) -> str:
    s = d.get("sample")
    if not s:
        return ""
    p = s["plan"]
    entry, out = s["entry"], s["outcome_price"]
    # 보유 중이면 실제 진입가, 진입 전이면 분석을 받은 순간의 가격에서 잰다. 색은 어느 선에 닿았는지가 아니라 손익으로 정한다
    pct = _move(s["side"], entry if s["held"] else s["price"], out)
    move = "" if pct is None else f' · {"진입가" if s["held"] else "분석 때 가격"} 대비 {pct:+.1f}%'
    tone = "" if pct is None else " gain" if pct > 0 else " loss"
    hit = "1차 익절가에 먼저 닿음" if s["outcome"] == "tp1" else "손절가에 먼저 닿음"
    sl = (p.get("stop_loss") or {}).get("price") if isinstance(p.get("stop_loss"), dict) else None
    tp = p.get("take_profit_1") or p.get("take_profit")
    tp = tp.get("price") if isinstance(tp, dict) else None
    ex = "".join(f'<li><span class="{"on" if x.get("now") == "해당" else ""}">{e(x.get("now") or "")}</span>{e(x.get("signal") or "")}</li>'
                 for x in (p.get("early_exit") or [])[:3] if isinstance(x, dict))
    prob = p.get("win_prob_pct")
    return f"""<div class="card rv">
  <div class="hd"><b>{e(s["symbol"].replace("USDT", ""))}</b><span class="tag {e(s["side"])}">{SIDE.get(s["side"], "")}</span>
    <span class="tag mono">진입 {_px(entry)}</span><span class="tag">{_kst(s["ts"], "%Y.%m.%d %H:%M")} 분석</span></div>
  <div class="score"><strong class="num">{float(p.get("score") or 0):.1f}</strong><span>/ 10 · {e(str(p.get("stance") or ""))} · {e(str(p.get("action") or ""))}</span><em>AI 추정 · 실측 아님</em></div>
  <p class="head">{e(str(p.get("headline") or ""))}</p>
  <div class="lv"><div>손절가<b class="mono">{_px(sl)}</b></div><div>1차 익절가<b class="mono">{_px(tp)}</b></div><div>AI가 본 확률<b class="num">{e(str(prob)) + "%" if prob is not None else "-"}</b></div></div>
  <ul class="ex">{ex}</ul>
  <div class="res{tone}">결과 <b>{hit}</b><span class="num">{_kst(s["outcome_ms"], "%m.%d %H:%M")} · {_px(out)}{move}</span></div>
</div>"""


def _record(d: dict) -> str:
    r = d.get("record")
    if not r:
        return '<p class="sub">아직 결과가 난 조언이 없습니다. 결과가 나면 여기에 그대로 쌓입니다.</p>'
    pct = r["tp1"] / r["decided"] * 100
    avg = "-" if r["avg_pct"] is None else f'{r["avg_pct"]:+.2f}%'
    sides = "" if r["avg_tp1_pct"] is None or r["avg_sl_pct"] is None else (
        f'익절가에 닿은 건은 평균 {r["avg_tp1_pct"]:+.2f}%, 손절가에 닿은 건은 평균 {r["avg_sl_pct"]:+.2f}%였습니다. ')
    under = (f'익절가에 먼저 닿은 건 가운데 {r["tp1_under_entry"]:,}건은 이미 손실 중이던 포지션이라, 원래 진입가와 견주면 손해였습니다. '
             if r["tp1_under_entry"] else "")
    return f"""<div class="big rv">
  <div><b class="num">{r["decided"]:,}</b><span>결과가 난 조언</span></div>
  <div class="g"><b class="num">{r["tp1"]:,}</b><span>1차 익절가에 먼저 닿음</span></div>
  <div class="r"><b class="num">{r["sl"]:,}</b><span>손절가에 먼저 닿음</span></div>
  <div><b class="num">{avg}</b><span>1건 평균 손익</span></div>
</div>
<p class="sub rv">결과가 난 {r["decided"]:,}건 가운데 {r["tp1"]:,}건({pct:.1f}%)은 1차 익절가에, {r["sl"]:,}건은 손절가에 먼저 닿았습니다.
이 비율은 이긴 비율이 아닙니다. 조언을 받은 가격에 들어가 먼저 닿은 가격에서 나왔다고 보면 1건 평균 손익은 {avg}입니다(배율과 수수료를 넣지 않은 값, {r["measured"]:,}건 기준). {sides}{under}</p>
<p class="sub rv">{_kst(r["since"], "%Y년 %m월 %d일")}부터 운영자가 실제로 받은 조언을 빼지 않고 센 숫자이고, 이 페이지를 열 때마다 새로 셉니다.
지난 결과가 다음 결과를 보장하지는 않습니다.</p>"""


def _model_name(model: str) -> str:
    """설정의 모델 id 를 읽는 이름으로 바꾼다. 모르는 모델이면 빈 문자열(틀린 이름을 적지 않는다)."""
    for key, name in (("claude-fable", "클로드 페이블(Claude Fable)"), ("claude-opus", "클로드 오퍼스(Claude Opus)"), ("claude-sonnet", "클로드 소네트(Claude Sonnet)")):
        if model.startswith(key):
            return f"Anthropic의 {name}"
    return ""


def _shelf(ids: tuple[str, ...] = ("livermore", "turtle", "elliott")) -> str:
    return "".join(f'<a href="/learn#{s["id"]}">{s["svg"]}<b>{e(s["name"])}</b><span>{e(s["tagline"])}</span></a>' for s in STORIES if s["id"] in ids)


def learn_page(c: CompanyCfg, b: BillingCfg, logged_in: bool = False, app: str = "") -> str:
    """기법 이야기(/learn). 로그인 없이 누구나 읽는다. 내용은 투자기법 메뉴와 같은 app.live.stories 에서 온다."""
    app = e(app)
    go = (f'<a class="btn pri" href="{app}/#/ta">코인 차트에 대 보기</a>' if logged_in else
          f'<a class="btn pri" href="{app}/signup">{b.trial_days:g}일 무료로 대 보기</a>')
    toc = "".join(f'<a href="#{s["id"]}">{e(s["name"])}</a>' for s in STORIES)
    body = "".join(f"""<article class="story" id="{s["id"]}"><div>
  <h2>{e(s["name"])}</h2><p class="who">{e(s["who"])}</p>
  <p class="tagline">{e(s["tagline"])}</p><p>{e(s["story"])}</p>
  <h3>차트에서는 이렇게 봅니다</h3><ol>{"".join(f"<li>{e(x)}</li>" for x in s["how"])}</ol>
  <h3>이럴 때 틀립니다</h3><p>{e(s["miss"])}</p><p class="src">참고: {e(s["src"])}</p></div>
  <div class="pic">{s["svg"]}<small>설명하려고 그린 그림이며 실제 시세가 아닙니다.</small></div></article>""" for s in STORIES)
    reg = f" | 통신판매업 신고 {e(c.mail_order_no)}" if c.mail_order_no else ""
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>기법 이야기 — 제시 리버모어부터 엘리어트 파동이론까지 | 코인레이더</title>
<meta name="description" content="제시 리버모어 방식, 터틀 트레이딩, 다우 이론, 엘리어트 파동이론, 일목균형표, 볼린저밴드, RSI. 누가 왜 만들었고 차트에서 어떻게 보며 언제 틀리는지 쉽게 읽는 {len(STORIES)}가지 이야기.">
<meta property="og:title" content="기법 이야기 — 차트 보는 법을 이야기로"><meta property="og:type" content="article"><meta property="og:url" content="https://www.coininvest.co.kr/learn">
<link rel="canonical" href="https://www.coininvest.co.kr/learn"><meta name="theme-color" content="#0d0f13"><link rel="icon" href="/favicon.ico">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">
<style>{_CSS}</style></head><body>
<header class="top"><div class="wrap"><a class="brand" href="/intro"><i></i>코인레이더</a>
  <nav class="nav"><a href="/intro">서비스 소개</a><a href="/learn">기법 이야기</a></nav><span class="sp"></span>{go.replace("btn pri", "btn sm pri")}</div></header>
<main class="wrap"><div style="padding:64px 0 48px;border-bottom:1px solid var(--line)"><h1>기법 이야기</h1>
  <p class="lead">차트 보는 방법에는 만든 사람과 이유가 있습니다. 누가 왜 만들었는지, 차트에서 어떻게 보는지, 언제 틀리는지를 차례로 읽어 보세요. 어느 방법도 늘 맞지는 않습니다.</p>
  <div class="toc">{toc}</div></div>
{body}
<div style="padding:72px 0"><h2>읽은 방법을 지금 코인 차트에 대 보세요</h2><div class="cta">{go}</div></div></main>
<footer><div class="wrap"><div class="links"><a href="/terms">이용약관</a><a href="/privacy"><b>개인정보처리방침</b></a><a href="/refund">환불정책</a></div>
  <p>{e(c.name)} | 대표 {e(c.ceo)} | 사업자등록번호 {e(c.biz_no)}{reg}</p><p>{e(c.addr)} | {e(c.tel)} | {e(c.email)}</p>
  <p>공부를 위한 설명이며 투자 자문이나 매매 권유가 아닙니다. 소개한 인물과 단체는 이 서비스와 관계가 없습니다. 가상자산 거래는 원금 손실이 날 수 있습니다.</p></div></footer>
</body></html>"""


def landing_page(d: dict, c: CompanyCfg, b: BillingCfg, logged_in: bool = False, app: str = "", ai_model: str = "") -> str:
    """app: 이용 화면 주소(홈페이지 주소에서 열렸을 때만 채워진다). 시작하기·로그인·내 화면 버튼이 그 주소로 간다."""
    app = e(app)
    made_by = f"조언은 {_model_name(ai_model)} 모델이 씁니다. " if _model_name(ai_model) else ""
    ok = d.get("ok")
    facts = ""
    if ok:
        facts = (f'<div><b class="num">{d.get("symbols") or 0:,}개</b>최근 24시간 신호가 난 종목</div>'
                 f'<div><b class="num">{d.get("signals") or 0:,}건</b>최근 24시간 레이더 신호</div>')
        facts += '<div><b class="num">11가지</b>한 종목에 함께 대 보는 기법</div>'
    facts = f'<div class="facts" data-enter="3">{facts}</div>' if facts else ""
    go = (f'<a class="btn pri" href="{app}/">내 화면으로</a>' if logged_in else
          f'<a class="btn pri" href="{app}/signup">{b.trial_days:g}일 무료로 시작하기</a><a class="btn" href="{app}/login">로그인</a>')
    top = (f'<a class="btn sm pri" href="{app}/">내 화면으로</a>' if logged_in else
           f'<a class="btn sm login" href="{app}/login">로그인</a><a class="btn sm pri" href="{app}/signup">무료로 시작</a>')
    # 홈 화면에 설치한 앱이나 알림을 눌러 홈페이지 주소로 들어온 경우(주소 뒤에 #/… 가 붙는다)는 이용 화면으로 바로 보낸다
    hop = (f'<script>(function(){{var a="{app}";if(location.hash.length>1||matchMedia("(display-mode: standalone)").matches)'
           f'location.replace(a+"/"+location.hash);}})();</script>') if app else ""
    reg = f" | 통신판매업 신고 {e(c.mail_order_no)}" if c.mail_order_no else ""
    p_adv, p_ask = b.ai_price_won.get("advice", 0), b.ai_price_won.get("ask", 0)
    sample = _sample(d)
    return f"""<!doctype html><html lang="ko" data-type="software"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>코인레이더 — 내 기준에 맞춘 코인 기술적 분석</title>
<meta name="description" content="모든 것은 차트에서 보입니다. RSI·볼린저밴드·이동평균·거래대금으로 내 기준을 짜 두면 바이비트 선물 전 종목에서 그 자리를 찾아 알려 주는 기술적 분석 서비스.">
<meta name="page-type" content="software"><meta name="site-kind" content="software">
<meta property="og:title" content="코인레이더 — 모든 것은 차트에서 보입니다"><meta property="og:type" content="website">
<meta property="og:url" content="https://www.coininvest.co.kr/"><meta name="theme-color" content="#0d0f13">
<link rel="icon" href="/favicon.ico"><link rel="manifest" href="/manifest.webmanifest">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">
<style>{_CSS}</style></head><body>
<header class="top"><div class="wrap">
  <a class="brand" href="/intro"><i></i>코인레이더</a>
  <nav class="nav"><a href="#mine">맞춤 분석</a><a href="/learn">기법 이야기</a><a href="#radar">레이더</a><a href="#advice">AI투자조언</a><a href="#price">이용 요금</a><a href="#faq">자주 묻는 것</a></nav>
  <span class="sp"></span>{top}
</div></header>

<main>
<section class="hero"><div class="wrap">
  <div>
    <p class="kicker" data-enter>내 기준에 맞춘 코인 기술적 분석</p>
    <h1 data-enter="2">모든 것은<br>차트에서 보입니다</h1>
    <blockquote class="said" data-enter="2"><p>“시장은 모두가 알고, 바라고, 믿고, 예상하는 모든 것을 나타낸다…”</p>
      <cite>윌리엄 피터 해밀턴(월스트리트저널 편집인), 『주식시장 바로미터』(1922) 1장에서 발췌</cite></blockquote>
    <p class="lead" data-enter="2">어떤 모양을 볼지는 사람마다 다릅니다. 코인레이더는 내가 보는 기준대로 분석을 짜 두면,
      바이비트 선물 수백 종목의 차트에서 그 자리를 찾아 알려 줍니다.</p>
    {facts}
    <div class="cta" data-enter="3">{go}<small>가입하면 {b.trial_days:g}일 동안 무료입니다. 기간이 끝나도 저절로 결제되지 않습니다.</small></div>
  </div>
  <div class="frame" data-enter="3" role="figure" aria-label="실시간 레이더 화면">
    <div class="bar"><b>실시간 레이더</b>바이비트 선물<span class="live">돌아가는 중</span></div>
    {_recent(d)}
    <div class="foot">실제 레이더 기록입니다. 이 페이지에는 {d.get("delay", 30)}분 전 것까지만 보이고, 회원 화면에서는 바로 보입니다.</div>
  </div>
</div></section>

<section class="blk" id="masters"><div class="wrap">
  <h2 class="rv">100년 전 거장들도 차트부터 봤습니다</h2>
  <p class="sub rv">종목과 시장은 바뀌어도 사고파는 사람의 움직임은 가격과 거래에 남습니다. 코인레이더는 이 생각을 도구로 만든 것입니다.</p>
  <div class="masters">
    <figure class="rv"><blockquote>“모두가 아는 것은, 드물게 공황이 올 때를 빼면 더 이상 시장을 움직이는 재료가 아니다.”<small lang="en">What everybody knows has ceased to be a market factor, except in the rare instance of a panic…</small></blockquote>
      <figcaption><b>그래서 소문보다 거래를 먼저 봅니다</b>평소보다 거래대금이 몇 배 붙었는지, 오를 때 붙었는지 내릴 때 붙었는지를 잽니다.
      <cite>윌리엄 피터 해밀턴, 『주식시장 바로미터』(1922) 7장에서 발췌</cite></figcaption></figure>
    <figure class="rv"><blockquote>“시장에서는 싸움이 벌어지고, 시세 테이프는 그것을 보는 망원경이다.”<small lang="en">A battle goes on in the stock market and the tape is your telescope.</small></blockquote>
      <figcaption><b>그래서 전 종목을 쉬지 않고 봅니다</b>사람은 차트 몇 개밖에 못 봅니다. 레이더가 나머지를 보다가 평소와 다른 종목을 올립니다.
      <cite>에드윈 르페브르, 『어느 주식투자자의 회상』(1923) 1장. 제시 리버모어를 모델로 쓴 책</cite></figcaption></figure>
    <figure class="rv"><blockquote>“월스트리트에 새로운 것은 없다. 투기는 언덕만큼 오래된 일이기 때문이다.”<small lang="en">There is nothing new in Wall Street. There can’t be because speculation is as old as the hills.</small></blockquote>
      <figcaption><b>그래서 지난 기록과 대조합니다</b>내가 짠 조건이 과거에 나왔을 때 그 뒤 실제로 올랐는지 내렸는지, 몇 번 중 몇 번인지 세어 보여 줍니다.
      <cite>같은 책 1장</cite></figcaption></figure>
  </div>
  <p class="note rv">번역은 코인레이더가 했습니다. 인용한 분들과 책은 이 서비스와 관계가 없습니다.</p>
</div></section>

<section class="blk" id="mine"><div class="wrap two">
  <div>
    <h2 class="rv">내 눈에 맞춘 기술적 분석을 직접 짭니다</h2>
    <p class="sub rv">누군가 정해 준 종목을 받는 것이 아니라, 내가 믿는 모양을 정하고 그 모양이 나온 종목을 찾습니다.</p>
    <ol class="steps rv">
      <li><span><b>기준을 고릅니다</b>RSI, 볼린저밴드, 이동평균, MACD, 거래대금, 미결제약정, 펀딩비를 원하는 값으로 묶습니다</span></li>
      <li><span><b>전 종목에서 찾습니다</b>지금 맞는 종목과 함께, 항목마다 왜 뽑혔는지와 그 조건의 과거 실측을 보여 줍니다</span></li>
      <li><span><b>한 종목을 깊게 봅니다</b>이동평균·일목균형표·피보나치 되돌림·매물대까지 11가지 기법을 한 번에 대 봅니다</span></li>
      <li><span><b>맡겨 두고 기록합니다</b>조건에 맞는 종목이 나오거나 추적하던 종목이 기준에서 벗어나면 휴대폰으로 알려 줍니다</span></li>
    </ol>
  </div>
  <div class="card rv">
    <div class="hd"><b>내 조건 만들기</b><span class="tag">만드는 방법 예시</span></div>
    <ul class="cond">
      <li>RSI (1시간)<b class="num">35 이하</b></li>
      <li>볼린저 위치 (0이 하단)<b class="num">0.1 이하</b></li>
      <li>1시간 거래대금 ÷ 평소(14일)<b class="num">2배 이상</b></li>
      <li>24시간 거래대금<b class="num">1,000만 USDT 이상</b></li>
    </ul>
    <p class="note">많이 내려온 자리에서 거래가 붙는 종목을 찾는 모양입니다. 항목과 값을 바꿔 자기 기준으로 만듭니다. 추천 조건이 아니며, 맞는 종목이 오른다는 뜻도 아닙니다.</p>
  </div>
</div></section>

<section class="blk" id="stories"><div class="wrap">
  <h2 class="rv">차트 보는 법도 이야기로 배웁니다</h2>
  <p class="sub rv">누가, 왜 만든 방법인지 읽고 나면 지금 코인 차트에 그대로 대 볼 수 있습니다. {len(STORIES)}가지 이야기는 가입하지 않아도 모두 볼 수 있습니다.</p>
  <div class="shelf rv">{_shelf()}</div>
  <a class="btn rv" href="/learn">기법 이야기 모두 보기</a>
</div></section>

<section class="blk" id="radar"><div class="wrap two">
  <div>
    <h2 class="rv">평소와 다른 차트는 레이더가 먼저 찾습니다</h2>
    <p class="sub rv">레이더는 종목마다 평소 모습(같은 시간대의 지난 14일)을 기억해 두고, 지금이 평소와 얼마나 다른지를 계속 잽니다.</p>
    <ul class="watch rv">
      <li><b>거래대금 급증</b>5분·1시간 거래대금이 평소의 몇 배인지</li>
      <li><b>연속 상승·하락과 거래 증가</b>3분봉이 한 방향으로 이어지면서 거래가 같이 붙는지</li>
      <li><b>미결제약정·펀딩비</b>새 포지션이 들어오는지, 한쪽으로 쏠렸는지</li>
      <li><b>내가 정한 조건</b>위에서 짠 조건도 레이더와 함께 돌아갑니다</li>
    </ul>
  </div>
  <div class="rules rv">{_rules(d)}</div>
</div></section>

<section class="blk" id="advice"><div class="wrap two">
  <div>
    <h2 class="rv">한 번 더 묻고 싶을 때, AI투자조언</h2>
    <p class="sub rv">분석의 중심은 내 기준이고, AI투자조언은 필요할 때만 1회 {p_adv:,}원에 쓰는 보조 기능입니다. {made_by}</p>
    <ol class="steps rv">
      <li><span><b>코인과 방향, 진입가를 넣습니다</b>롱인지 숏인지, 이미 들어갔는지 들어갈지 검토 중인지</span></li>
      <li><span><b>레이더가 모은 숫자를 AI가 함께 읽습니다</b>여러 주기의 캔들, 이동평균·RSI·볼린저밴드, 거래가 몰린 가격대, 미결제약정·펀딩비</span></li>
      <li><span><b>손절가·익절가와 먼저 정리할 신호가 나옵니다</b>들어간 뒤에도 서버가 계속 보다가, 그 가격에 닿거나 꺾이는 조짐이 보이면 알려 줍니다</span></li>
    </ol>
    <p class="note rv">{"함께 보이는 카드는 운영자가 받은 분석 중 가장 최근에 결과가 난 것입니다. 잘 맞은 것을 고르지 않습니다. " if sample else ""}답을 받지 못하면 충전금을 돌려 드립니다. 점수와 확률은 AI의 추정이며, 코인레이더는 주문을 대신하지 않습니다.</p>
  </div>
  {sample}
</div>
<div class="wrap" id="record">
  <h3 class="mid rv">AI투자조언이 맞았는지 틀렸는지, 숨기지 않고 셉니다</h3>
  {_record(d)}
</div></section>

<section class="blk" id="price"><div class="wrap">
  <h2 class="rv">써 보고 결정하세요</h2>
  <p class="sub rv">카드를 미리 등록하지 않고, 기간이 끝나도 저절로 결제되지 않습니다.</p>
  <div class="price rv">
    <div><h3>가입하면</h3><b>{b.trial_days:g}일 무료</b><p>맞춤 조건·기법 분석·레이더·추적·알림을 모두 씁니다.</p></div>
    <div><h3>그 뒤에는</h3><b class="num">{b.pass_days}일 {b.pass_won:,}원</b><p>부가세 포함. 필요한 주에만 결제하면 되고, 남은 기간이 있으면 뒤에 이어 붙습니다.</p></div>
    <div><h3>AI 기능은 선택</h3><b class="num">1회 {p_adv:,}원</b><p>AI투자조언 분석 기준이고, 논의·의견은 1회 {p_ask:,}원입니다. 충전금에서 쓴 만큼만 빠지고, 쓰지 않은 충전금은 환불됩니다.</p></div>
  </div>
</div></section>

<section class="blk" id="faq"><div class="wrap">
  <h2 class="rv">시작하기 전에 꼭 알아 두실 것</h2>
  <details><summary>투자 자문이나 리딩 서비스인가요?</summary><p>아닙니다. 공개된 시세 자료를 정리해 보여 주는 정보 서비스이고, AI 의견도 관측 숫자를 읽은 참고 의견입니다. 무엇을 언제 사고팔지는 직접 정하시고, 그 결과도 본인에게 있습니다.</p></details>
  <details><summary>거래소 계정이나 API 키를 연결해야 하나요?</summary><p>필요 없습니다. 코인레이더는 주문·출금을 하지 않고 거래소 계정에 접근하지도 않습니다. 공개 시세만 씁니다.</p></details>
  <details><summary>AI 점수와 확률은 믿어도 되나요?</summary><p>AI가 추정한 값이라 틀릴 수 있습니다. 그래서 화면에 항상 ‘AI 추정’이라고 적고, 조언마다 가격이 실제로 어느 쪽에 먼저 닿았는지를 따로 세어 함께 보여 드립니다.</p></details>
  <details><summary>어떤 종목을 보나요?</summary><p>바이비트 USDT 무기한 선물 종목입니다. 거래가 거의 없는 종목은 숫자가 크게 흔들려 신호에서 뺍니다.</p></details>
  <details><summary>환불은 어떻게 하나요?</summary><p>충전한 AI 충전금 중 쓰지 않은 금액은 [이용권·충전] 화면에서 환불을 요청할 수 있고, 거래수수료 1,000원을 뺀 금액이 요청 후 1영업일 안에 환불됩니다. 이용권은 결제 즉시 이용이 시작되어 환불되지 않습니다. 자세한 내용은 <a href="/refund">환불정책</a>에 있습니다.</p></details>
</div></section>

<section class="end"><div class="wrap">
  <h2 class="rv">내가 보는 차트의 기준, 한 번 짜 두고 찾아보세요</h2>
  <div class="cta rv">{go}</div>
</div></section>
</main>

<footer><div class="wrap">
  <div class="links"><a href="/learn">기법 이야기</a><a href="/terms">이용약관</a><a href="/privacy"><b>개인정보처리방침</b></a><a href="/refund">환불정책</a></div>
  <p>{e(c.name)} | 대표 {e(c.ceo)} | 사업자등록번호 {e(c.biz_no)}{reg}</p>
  <p>{e(c.addr)} | {e(c.tel)} | {e(c.email)}</p>
  <p>코인레이더는 관측 정보와 AI 참고 의견을 제공하며 투자 자문·매매 권유가 아닙니다. 가상자산 거래는 원금 손실이 날 수 있고, 투자 판단과 결과의 책임은 이용자에게 있습니다.</p>
</div></footer>
{hop}<script>{_JS}</script>
</body></html>"""
