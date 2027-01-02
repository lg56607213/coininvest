"""공개 소개 화면(로그인하지 않은 방문자가 / 에 오면 보는 페이지, /intro 는 누구나).

2026-12-18 지시: "코인 투자는 정보를 잘 모르고 하는 경우가 많은데, 기술적 분석이라도 도움을 받으면서 하라는 것"이 핵심.
2026-12-26 지시: 거장들의 말과 "모든 것은 차트에서 보인다"를 앞세운다. 하는 일의 핵심은 기술적 분석을 회원 기준에 맞춰 짜고 찾아 주는 것이고 AI투자조언은 보조다.
2026-12-26 지시: 섹션을 위에서 아래로 쌓은 화면은 AI가 만든 티가 난다. 실제 차트에 직접 그려 보는 한 장이 주인공이고 나머지는 짧게 둔다(모양은 site/ 의 css·js).
인용은 원문을 확인한 저작권 만료 책에서만 쓴다(번역은 우리가 했다). 이름은 출처로만 쓰고 추천·제휴처럼 보이게 하지 않는다.
화면의 숫자와 예시는 모두 운영 기록에서 그대로 읽는다(지어내지 않는다).
  - 레이더: 모두가 같이 보는 레이더 신호(events, RULE_LABELS 규칙만). 실시간은 회원 기능이라 `delay_min` 분 전 것까지만 보인다.
  - AI투자조언 예시·실측: 대표 관리자(uid 0)가 실제로 받은 조언과, 가격이 익절가·손절가 중 어디에 먼저 닿았는지의 대조 결과.
    회원(uid ≠ 0)의 기록은 쓰지 않는다. 메모(note)는 보여 주지 않는다.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from html import escape as e
from pathlib import Path

from app.common.config import BillingCfg, CompanyCfg, SiteCfg
from app.live.signals import RULE_LABELS
from app.live.stories import STORIES

DAY_MS = 86_400_000
MIN_BARS = 250            # 첫 화면 차트와 지난 1년 대조를 그리는 데 필요한 일봉 수
log = logging.getLogger(__name__)
SIDE = {"long": "롱", "short": "숏"}
BRAND = "코인인베스트"
SITE = SiteCfg()          # 대표 주소와 검색 소유확인 값(app.api.server 가 설정에서 채운다)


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


class ChartFeed:
    """소개 화면 차트에 쓰는 실제 일봉. `ttl_sec` 동안 기억하고, 받지 못하면 None(지어낸 시세를 그리지 않는다)."""

    def __init__(self, get, symbol: str, limit: int = 460, ttl_sec: int = 600, clock=time.monotonic):
        self._get, self.symbol, self.limit, self.ttl, self._clock = get, symbol, limit, ttl_sec, clock
        self._lock = threading.Lock()
        self._cache: tuple[float, dict | None] | None = None

    def snapshot(self) -> dict | None:
        with self._lock:                                 # 동시에 들어온 방문자가 거래소에 겹쳐 묻지 않게 한 번에 하나만 받는다
            now = self._clock()
            if self._cache and now - self._cache[0] < self.ttl:
                return self._cache[1]
            try:
                k = self._get(self.symbol, "D", self.limit)
                data = {"symbol": self.symbol, "bars": k["bars"]} if len(k["bars"]) >= MIN_BARS and not k.get("gaps") else None
            except Exception as ex:                      # 차트를 못 받아도 소개 화면은 열려야 한다
                log.warning("소개 화면 일봉을 받지 못했습니다: %r", ex)
                data = None
            self._cache = (now, data)
            return data


# ---- 화면 -------------------------------------------------------------------------------
_SITE = Path(__file__).parent / "site"
_CSS = (_SITE / "site.css").read_text(encoding="utf-8")
_JS = (_SITE / "site.js").read_text(encoding="utf-8")
_FONTS = """<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource/nanum-pen-script@6.0.0/index.css">"""
_ON_CHART = ("livermore", "turtle", "dow", "elliott", "bollinger")      # 첫 화면 차트에 그려 보는 방법(site.js 의 DRAW 와 같은 이름)
_QUOTES = {                                                              # 원문을 확인한 말만 쓴다
    "livermore": ("다음에 사는 값은 앞에 산 값보다 높아야 한다.", "『주식 매매하는 법』(1940) 6장"),
    "dow": ("시장은 모두가 알고, 바라고, 믿고, 예상하는 모든 것을 나타낸다.", "윌리엄 피터 해밀턴, 『주식시장 바로미터』(1922) 1장에서 발췌"),
}


def _tape(d: dict) -> str:
    rows = "".join(
        f'<tr><td class="num">{_kst(ts, "%H:%M")}</td><td>{e(sym.replace("USDT", ""))}</td>'
        f'<td>{e(RULE_LABELS.get(rule, rule))}</td><td>{e(msg or "")}</td></tr>'
        for ts, sym, rule, msg in d.get("recent", []))
    return f'<table class="tape">{rows}</table>' if rows else '<p>지금은 기록을 불러오지 못했습니다.</p>'


def _today(d: dict) -> str:
    """최근 24시간 신호를 문장으로. 숫자가 없으면 적지 않는다."""
    counts = d.get("counts") or []
    if not counts:
        return ""
    most = ", ".join(f"{e(RULE_LABELS.get(r, r))} {c:,}건" for r, c in counts[:3])
    return (f'<p>지난 24시간 동안 <b class="num">{d["symbols"]:,}개</b> 종목에서 <b class="num">{d["signals"]:,}건</b>이 찍혔습니다. '
            f'많은 순서로 {most}입니다.</p>')


def _sample(d: dict) -> str:
    s = d.get("sample")
    if not s:
        return ""
    p = s["plan"]
    entry, out = s["entry"], s["outcome_price"]
    # 보유 중이면 실제 진입가, 진입 전이면 분석을 받은 순간의 가격에서 잰다. 색은 어느 선에 닿았는지가 아니라 손익으로 정한다
    pct = _move(s["side"], entry if s["held"] else s["price"], out)
    move = "" if pct is None else f', {"진입가" if s["held"] else "분석 때 가격"} 대비 {pct:+.1f}%'
    tone = "" if pct is None else " gain" if pct > 0 else " loss"
    hit = "1차 익절가에 먼저 닿음" if s["outcome"] == "tp1" else "손절가에 먼저 닿음"
    sl = (p.get("stop_loss") or {}).get("price") if isinstance(p.get("stop_loss"), dict) else None
    tp = p.get("take_profit_1") or p.get("take_profit")
    tp = tp.get("price") if isinstance(tp, dict) else None
    prob = p.get("win_prob_pct")
    return f"""<div class="slip">
  <div class="hd"><b>{e(s["symbol"].replace("USDT", ""))} {SIDE.get(s["side"], "")}</b><span class="num">진입 {_px(entry)}</span><span class="num">{_kst(s["ts"], "%Y.%m.%d %H:%M")} 분석</span><em>AI 추정, 실측 아님</em></div>
  <p>{e(str(p.get("headline") or ""))}</p>
  <div class="lv num"><span>점수<b>{float(p.get("score") or 0):.1f} / 10</b></span><span>손절가<b>{_px(sl)}</b></span><span>1차 익절가<b>{_px(tp)}</b></span><span>AI가 본 확률<b>{e(str(prob)) + "%" if prob is not None else "-"}</b></span></div>
  <div class="res{tone}">결과 <b>{hit}</b><span class="num">{_kst(s["outcome_ms"], "%m.%d %H:%M")}, {_px(out)}{move}</span></div>
</div>
<p class="fine" style="margin-top:10px">운영자가 받은 조언 가운데 가장 최근에 결과가 난 것입니다. 잘 맞은 것을 고르지 않습니다.</p>"""


def _record(d: dict) -> str:
    r = d.get("record")
    if not r:
        return '<p>아직 결과가 난 조언이 없습니다. 결과가 나면 여기에 그대로 쌓입니다.</p>'
    pct = r["tp1"] / r["decided"] * 100
    avg = "-" if r["avg_pct"] is None else f'{r["avg_pct"]:+.2f}%'
    sides = "" if r["avg_tp1_pct"] is None or r["avg_sl_pct"] is None else (
        f'익절가에 닿은 건은 평균 {r["avg_tp1_pct"]:+.2f}%, 손절가에 닿은 건은 평균 {r["avg_sl_pct"]:+.2f}%였습니다. ')
    under = (f'익절가에 먼저 닿은 건 가운데 {r["tp1_under_entry"]:,}건은 이미 손실 중이던 포지션이라, 원래 진입가와 견주면 손해였습니다. '
             if r["tp1_under_entry"] else "")
    return f"""<p class="sum num">지금까지 결과가 난 조언은 {r["decided"]:,}건입니다. {r["tp1"]:,}건({pct:.1f}%)은 1차 익절가에, {r["sl"]:,}건은 손절가에 먼저 닿았고 <b>1건 평균 손익은 {avg}</b>입니다.</p>
<p class="num">익절가에 닿은 비율은 이긴 비율이 아닙니다. 평균 손익은 조언을 받은 가격에 들어가 먼저 닿은 가격에서 나왔다고 보고 잰 값이며, 배율과 수수료는 넣지 않았습니다({r["measured"]:,}건 기준). {sides}{under}</p>
<p class="fine">{_kst(r["since"], "%Y년 %m월 %d일")}부터 운영자가 실제로 받은 조언을 빼지 않고 셌습니다. 지난 결과가 다음 결과를 보장하지는 않습니다.</p>"""


def _model_name(model: str) -> str:
    """설정의 모델 id 를 읽는 이름으로 바꾼다. 모르는 모델이면 빈 문자열(틀린 이름을 적지 않는다)."""
    for key, name in (("claude-fable", "클로드 페이블(Claude Fable)"), ("claude-opus", "클로드 오퍼스(Claude Opus)"), ("claude-sonnet", "클로드 소네트(Claude Sonnet)")):
        if model.startswith(key):
            return f"Anthropic의 {name}"
    return ""


def _margin(has_chart: bool) -> str:
    """차트 옆 여백에 적는 방법별 설명. 차트를 받지 못한 날에는 설명용 그림을 대신 둔다."""
    out = ""
    for i, sid in enumerate(_ON_CHART):
        s = next(x for x in STORIES if x["id"] == sid)
        said = f'<q>“{e(_QUOTES[sid][0])}”<cite>{e(_QUOTES[sid][1])}</cite></q>' if sid in _QUOTES else ""
        now = '<p class="now" aria-live="polite"></p>' if has_chart else ""
        out += (f'<article data-id="{sid}"{" hidden" if has_chart and i else ""}>{"" if has_chart else s["svg"]}<h2>{e(s["name"])}</h2><p class="who">{e(s["who"])}</p>'
                f'{said}<p>{e(_BRIEF[sid])}</p>{now}<a href="/learn#{sid}">이 방법 이야기 읽기</a></article>')
    return out


_BRIEF = {
    "livermore": "오래 막혀 있던 가격을 넘을 때 작게 들어가고, 이익이 난 뒤에만 더 싣습니다. 물타기의 정반대입니다.",
    "turtle": "1983년, 매매를 모르던 사람들에게 규칙만 가르쳐 맡긴 실험에서 나왔습니다. 20일 최고가를 넘으면 들어가고 10일 최저가가 깨지면 나옵니다.",
    "dow": "고점과 저점이 함께 높아지면 오름, 함께 낮아지면 내림입니다. 한쪽만 바뀌면 아직 모르는 것으로 둡니다.",
    "elliott": "시장은 다섯 걸음 가고 세 걸음 물러난다고 봤습니다. 먼저 걸음마다 얼마나 갔는지부터 잽니다.",
    "bollinger": "평균에서 얼마나 벗어났는지를 띠로 그립니다. 띠가 바짝 좁아진 조용한 때를 눈여겨봅니다.",
}


def _ld(c: CompanyCfg) -> str:
    """검색엔진이 읽는 운영 회사 정보(JSON-LD). 화면에 적힌 사업자 정보와 같은 값만 넣는다."""
    home = SITE.home_url
    org = {"@type": "Organization", "@id": f"{home}/#org", "name": BRAND, "alternateName": ["Coininvest", "coininvest.co.kr"], "legalName": c.name,
           "url": f"{home}/", "logo": f"{home}/static/icons/icon-512.png", "email": c.email, "telephone": "+82-" + c.tel.removeprefix("0"),
           "taxID": c.biz_no, "founder": {"@type": "Person", "name": c.ceo}, "address": {"@type": "PostalAddress", "streetAddress": c.addr, "addressCountry": "KR"}}
    web = {"@type": "WebSite", "@id": f"{home}/#site", "name": BRAND, "alternateName": "Coininvest", "url": f"{home}/", "inLanguage": "ko", "publisher": {"@id": f"{home}/#org"}}
    data = json.dumps({"@context": "https://schema.org", "@graph": [org, web]}, ensure_ascii=False).replace("<", "\\u003c")
    return f'<script type="application/ld+json">{data}</script>'


def robots_txt() -> str:
    """검색로봇 안내. 공개 화면은 모두 열고 로그인 뒤 화면과 API 만 막는다. 이용 화면 주소에서도 같은 내용을 준다(대표 주소는 canonical 이 가리킨다)."""
    return f"User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /admin\nDisallow: /auth/\n\nSitemap: {SITE.home_url}/sitemap.xml\n"


def sitemap_xml(records: bool = False) -> str:
    paths = ["/", "/guide", "/learn", "/quiz", *(f"/learn/{s['id']}" for s in STORIES), *(["/records"] if records else []), "/about", "/terms", "/privacy", "/refund"]
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "".join(f"<url><loc>{e(SITE.home_url + p)}</loc></url>\n" for p in paths) + "</urlset>\n")


def _head(title: str, desc: str, og: str, path: str, kind: str, extra: str = "") -> str:
    own = (f'<meta name="naver-site-verification" content="{e(SITE.naver_verify)}">' if SITE.naver_verify else "") + (
        f'<meta name="google-site-verification" content="{e(SITE.google_verify)}">' if SITE.google_verify else "")
    url = e(SITE.home_url + path)
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title><meta name="description" content="{e(desc)}">{own}
<meta property="og:title" content="{e(og)}"><meta property="og:type" content="{kind}"><meta property="og:url" content="{url}">
<meta property="og:site_name" content="{BRAND}"><meta property="og:description" content="{e(desc)}"><meta property="og:image" content="{e(SITE.home_url)}/static/icons/og.png"><meta property="og:locale" content="ko_KR">
<link rel="canonical" href="{url}"><meta name="theme-color" content="#ffffff"><link rel="icon" type="image/png" href="/static/icons/icon-192.png"><link rel="manifest" href="/manifest.webmanifest">
{_FONTS}
{extra}<style>{_CSS}</style></head><body>"""


def _foot(c: CompanyCfg, note: str) -> str:
    reg = f" | 통신판매업 신고 {e(c.mail_order_no)}" if c.mail_order_no else ""
    return f"""<footer class="sheet-w"><div class="links"><a href="/about">운영 회사</a><a href="/learn">기법 이야기</a><a href="/quiz">차트 퀴즈</a><a href="/guide">더 잘 이용하기</a><a href="/terms">이용약관</a><a href="/privacy"><b>개인정보처리방침</b></a><a href="/refund">환불정책</a></div>
  <p>{BRAND}(coininvest.co.kr)는 {e(c.name)}가 만들고 운영합니다.</p><p>{e(c.name)} | 대표 {e(c.ceo)} | 사업자등록번호 {e(c.biz_no)}{reg}</p><p>{e(c.addr)} | {e(c.tel)} | {e(c.email)}</p>
  <p>{note}</p></footer>"""


_NAV_RECORDS = '<a href="/records">회원 기록</a>'


def comment_list(rows: list[dict]) -> str:
    """댓글 목록. 별명과 글은 회원이 적은 것이므로 반드시 e() 를 거친다."""
    if not rows:
        return '<p class="none">아직 댓글이 없습니다. 이 방법을 써 본 이야기를 처음으로 남겨 보세요.</p>'
    out = ""
    for r in rows:
        act = (f'<button type="button" data-del="{r["id"]}">지우기</button>' if r["mine"] else f'<button type="button" data-report="{r["id"]}">신고</button>')
        out += (f'<li><p class="by"><b>{e(r["nick"])}</b>{"<em>운영자</em>" if r["staff"] else ""}<span>{_kst(r["created_ms"], "%Y.%m.%d %H:%M")}</span>{act}</p>'
                f'<p>{e(r["text"]).replace(chr(10), "<br>")}</p></li>')
    return f"<ul>{out}</ul>"


def _talk_box(s: dict, talk: dict, logged_in: bool, app: str) -> str:
    rows = talk["by"].get(s["id"], [])
    if logged_in:
        nick = ("" if talk["nick"] else f'<label>별명 <input name="nick" maxlength="{talk["nick_max"]}" required autocomplete="off" placeholder="모두에게 보입니다"></label>')
        form = f"""<form data-story="{s["id"]}">{nick}<textarea name="text" rows="3" maxlength="{talk["chars"]}" required aria-label="댓글"
      placeholder="써 보니 어땠는지, 언제 틀렸는지 적어 주세요"></textarea>
      <div><button class="go" type="submit">댓글 남기기</button><span role="status"></span></div></form>"""
    else:
        form = f'<p class="join"><a href="{app}/login">로그인</a>하면 댓글을 남길 수 있습니다.</p>'
    return f"""<section class="talk"><h2>읽은 사람들의 이야기</h2><div class="list">{comment_list(rows)}</div>{form}</section>"""


def records_page(rows: list[dict], c: CompanyCfg, b: BillingCfg, max_days: int, logged_in: bool = False, app: str = "") -> str:
    """회원 기록(/records). 끝난 기록만, 이익과 손실을 가리지 않고 새것부터. 실제 주문 여부는 증명하지 못한다고 늘 적는다."""
    app = e(app)
    go = (f'<a class="go" href="{app}/#/club">내 기록 남기기</a>' if logged_in else f'<a class="go" href="{app}/signup">{b.trial_days:g}일 무료로 시작하기</a>')
    body = ""
    for r in rows:
        t, gain = r["tally"], r["pct"] > 0
        why = "".join(f"<p>{e(x).replace(chr(10), '<br>')}</p>" for x in (r["why"], r["after"]) if x)
        rep = "" if r["mine"] or not logged_in else f'<button type="button" data-report="{r["id"]}" data-kind="record">신고</button>'
        body += f"""<li class="{"gain" if gain else "loss"}"><p class="pc num">{r["pct"]:+.2f}%</p><div>
    <p class="hd"><b>{e(r["symbol"].removesuffix("USDT"))}</b> {"롱" if r["side"] == "long" else "숏"}<span>{e(r["nick"])}, 지금까지 {t["done"]}건 가운데 이익 {t["win"]}건{f", 진행 중 {t['open']}건" if t["open"] else ""}</span>{rep}</p>
    <p class="num when">{_kst(r["entry_ms"])}에 {_px(r["entry"])}, {_kst(r["exit_ms"])}에 {_px(r["exit"])}{f". {max_days}일이 지나 그때 시세로 닫힘" if r["by_time"] else ""}</p>{why}</div></li>"""
    listing = f'<ol class="proof">{body}</ol>' if rows else '<p class="none">아직 끝난 기록이 없습니다.</p>'
    return _head("회원 기록: 손실도 지울 수 없는 매매 기록 | 코인인베스트",
                 "캡처 사진이 아니라 서버가 그 순간의 시세와 시각을 적은 기록입니다. 이익도 손실도 그대로 남습니다.",
                 "회원 기록: 손실도 지울 수 없습니다", "/records", "website") + f"""
<header class="head sheet-w"><a class="name" href="/intro">코인인베스트</a><nav><a href="/learn">기법 이야기</a><a href="/quiz">차트 퀴즈</a><a href="/guide">더 잘 이용하기</a><a href="/records">회원 기록</a></nav></header>
<main class="sheet-w board"><div class="top2"><h1>손실도 지울 수 없는 기록</h1><div><p>회원이 들어갈 때와 나올 때 단추를 누르면, 서버가 그 순간의 바이비트 선물 시세와 시각을 적습니다. 고치거나 지우는 단추는 없습니다. {max_days}일 안에 끝내지 않으면 그때 시세로 닫힙니다.</p>
  <p class="fine">실제로 주문했는지까지 증명하지는 않습니다. 가격이 움직인 폭이며 배율, 수수료, 펀딩비는 넣지 않았습니다. 지난 기록이 앞으로의 결과를 뜻하지 않습니다.</p>{go}</div></div>
{listing}</main>
{_foot(c, "회원이 남긴 기록이며 투자 자문이나 매매 권유가 아닙니다. 가상자산 거래는 원금 손실이 날 수 있습니다.")}
<script>{_JS}</script></body></html>"""


def learn_page(c: CompanyCfg, b: BillingCfg, logged_in: bool = False, app: str = "", talk: dict | None = None, nav: bool = False, only: str = "") -> str:
    """기법 이야기(/learn). only 를 주면 그 한 편만 담은 화면(/learn/<이름>)이다. 검색에서 기법 이름으로 바로 찾아오게 한 편마다 주소를 둔다. 로그인 없이 누구나 읽는다. 내용은 투자기법 메뉴와 같은 app.live.stories 에서 온다. 책처럼 한 편씩 펼친다."""
    app = e(app)
    go = (f'<a class="go" href="{app}/#/ta">코인 차트에 대 보기</a>' if logged_in else
          f'<a class="go" href="{app}/signup">{b.trial_days:g}일 무료로 대 보기</a>')
    cur = ' aria-current="page"'
    toc = "".join(f'<a href="/learn/{s["id"]}"{cur if s["id"] == only else ""}>{e(s["name"])}</a>' for s in STORIES)
    body = ""
    for i, s in enumerate(STORIES):
        if only and s["id"] != only:
            continue
        nxt = STORIES[(i + 1) % len(STORIES)]
        body += f"""<article class="leaf" id="{s["id"]}">
  <h1>{e(s["name"])}</h1><p class="who">{e(s["who"])}</p><div class="pic">{s["svg"]}</div>
  <div class="cols"><div><p class="tagline">{e(s["tagline"])}</p><p>{e(s["story"])}</p>
    <p class="fine">참고: {e(s["src"])}. 그림은 설명하려고 그린 것이며 실제 시세가 아닙니다.</p></div>
  <div><h2>차트에서는 이렇게 봅니다</h2><ul>{"".join(f"<li>{e(x)}</li>" for x in s["how"])}</ul><h2>이럴 때 틀립니다</h2><p>{e(s["miss"])}</p></div></div>
  <div class="turn"><a href="/learn/{nxt["id"]}">다음 이야기, {e(nxt["name"])}</a>{go}</div>{_talk_box(s, talk, logged_in, app) if talk else ""}</article>"""
    one = next((s for s in STORIES if s["id"] == only), None)
    head = _head(f"{one['name']}: {one['tagline']} | {BRAND}", f"{one['name']}, {one['who']}. {one['story']}"[:150].rsplit(" ", 1)[0],
                 f"{one['name']}: {one['tagline']}", f"/learn/{only}", "article") if one else _head("기법 이야기: 제시 리버모어부터 엘리어트 파동이론까지 | 코인인베스트",
                 f"제시 리버모어 방식, 터틀 트레이딩, 다우 이론, 엘리어트 파동이론, 일목균형표, 볼린저밴드, RSI. 누가 왜 만들었고 차트에서 어떻게 보며 언제 틀리는지 쉽게 읽는 {len(STORIES)}가지 이야기.",
                 "기법 이야기: 차트 보는 법을 이야기로", "/learn", "article")
    return head + f"""
<header class="head sheet-w"><a class="name" href="/intro">코인인베스트</a><nav><a href="/intro">첫 화면</a><a href="/learn">기법 이야기</a><a href="/quiz">차트 퀴즈</a><a href="/guide">더 잘 이용하기</a>{_NAV_RECORDS if nav else ""}</nav></header>
<main class="book sheet-w"><nav class="index" aria-label="기법 차례"><b>기법 이야기</b>{toc}</nav><div>
{body}</div></main>
{_foot(c, "공부를 위한 설명이며 투자 자문이나 매매 권유가 아닙니다. 소개한 인물과 단체는 이 서비스와 관계가 없습니다. 가상자산 거래는 원금 손실이 날 수 있습니다.")}
<script>{_JS}</script></body></html>"""


# 차트 퀴즈(/quiz). 2027-01-02 지시. 문제와 비율은 app.jobs.quiz_build 가 실제 봉에서 만든 quiz.json 을 그대로 읽는다.
_QUIZ_FILE = Path(__file__).parent / "site" / "quiz.json"
_COINS = {"BTC": "비트코인", "ETH": "이더리움", "SOL": "솔라나", "XRP": "리플", "DOGE": "도지코인", "ADA": "에이다", "BNB": "비앤비", "LINK": "체인링크",
          "AVAX": "아발란체", "LTC": "라이트코인", "DOT": "폴카닷", "TRX": "트론", "SUI": "수이", "BCH": "비트코인캐시", "ETC": "이더리움클래식", "NEAR": "니어"}
_QUIZ_RULES = {       # 신호가 난 날의 규칙과, 그 방법이 기대하는 쪽
    "livermore": "앞서 막혔던 고점을 종가로 처음 넘은 날입니다. 리버모어는 이런 자리에서 오르는 쪽에 작게 들어갔습니다.",
    "turtle": "지난 20일의 최고가를 종가로 넘은 날입니다. 터틀은 이 선을 넘으면 오르는 쪽으로 들어갔습니다.",
    "dow": "고점도 낮아지고 저점도 낮아진 것이 확인된 날입니다. 다우 이론은 내림 추세가 이어진다고 봅니다.",
    "bollinger": "볼린저밴드 아래 띠 밖에서 끝난 날입니다. 흔히 띠 안으로 되돌아온다고 기대하지만, 볼린저 본인은 띠를 벗어난 것만으로는 신호가 아니라고 했습니다.",
    "rsi": "RSI가 30 아래로 내려간 날입니다. 많이 내려 숨이 찬 상태라 흔히 반등을 기대하는 자리입니다.",
}


def quiz_data() -> dict:
    return json.loads(_QUIZ_FILE.read_text(encoding="utf-8"))


def quiz_page(c: CompanyCfg, b: BillingCfg, logged_in: bool = False, app: str = "", nav: bool = False) -> str:
    """차트 퀴즈(/quiz). 이름을 가린 실제 일봉 열 장을 보고 일주일 뒤를 맞혀 본다. 끝나면 기법마다 과거에 몇 번 맞았는지 센 표를 보인다."""
    app, d, names = e(app), quiz_data(), {s["id"]: s["name"] for s in STORIES}
    go = (f'<a class="go" href="{app}/#/conditions">내 조건 세어 보기</a>' if logged_in else f'<a class="go" href="{app}/signup">{b.trial_days:g}일 무료로 내 조건 세어 보기</a>')
    rows, low = "", 0
    for k, s in d["stats"].items():
        ok = s["up"] if d["lean"][k] == "up" else s["n"] - s["up"]
        low += ok * 2 < s["n"]
        rows += f'<tr><th scope="row"><a href="/learn/{k}">{e(names[k])}</a></th><td>{"오른다" if d["lean"][k] == "up" else "내린다"}</td><td class="num">{s["n"]}번</td><td class="num"><b>{ok / s["n"] * 100:.0f}%</b></td></tr>'
    told = "다섯 가지 모두 절반을 넘지 못했습니다." if low == len(d["stats"]) else f"다섯 가지 가운데 {low}가지가 절반을 넘지 못했습니다."
    span = f'{_kst(d["span"][0], "%Y년 %-m월")}부터 {_kst(d["span"][1], "%Y년 %-m월")}까지'
    data = json.dumps({"horizon": d["horizon"], "warm": d["warm"], "coins": d["coins"], "stats": d["stats"], "names": {k: names[k] for k in d["stats"]}, "rules": _QUIZ_RULES,
                       "url": f"{SITE.home_url}/quiz?utm_source=quiz&utm_campaign=share", "items": [{**q, "name": _COINS[q["coin"]]} for q in d["items"]]},
                      ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return _head("코인투자 차트 퀴즈: 일주일 뒤 올랐을까, 내렸을까 | 코인인베스트",
                 "이름을 가린 실제 코인 차트 열 장을 보고 일주일 뒤를 맞혀 보세요. 답과 함께 리버모어, 터틀, 볼린저밴드가 그 자리를 어떻게 봤는지 알려 드립니다.",
                 "코인 차트 퀴즈: 일주일 뒤 올랐을까, 내렸을까", "/quiz", "website") + f"""
<header class="head sheet-w"><a class="name" href="/intro">코인인베스트</a><nav><a href="/intro">첫 화면</a><a href="/learn">기법 이야기</a><a href="/quiz" aria-current="page">차트 퀴즈</a><a href="/guide">더 잘 이용하기</a>{_NAV_RECORDS if nav else ""}</nav></header>
<main class="sheet-w quiz">
<noscript><p>퀴즈는 자바스크립트가 켜진 브라우저에서 풀 수 있습니다. <a href="/learn">기법 이야기</a>는 그대로 읽으실 수 있습니다.</p></noscript>
<section id="qplay" hidden>
  <div class="qtop"><h1>일주일 뒤, 올랐을까요?</h1><ol id="qmarks" aria-label="지금까지의 답"></ol></div>
  <div id="qsheet" role="img"></div>
  <div class="qfoot"><div id="qask"><p>이름을 가린 실제 코인의 일봉입니다. 마지막 봉에서 일주일 뒤 가격을 맞혀 보세요. 흰 봉은 오른 날, 검은 봉은 내린 날입니다.</p>
    <div class="two"><button type="button" id="qup">올랐다</button><button type="button" id="qdn">내렸다</button></div></div>
  <div id="qans" hidden><div aria-live="polite"><p id="qv"></p><p id="qwhat"></p></div>
    <div class="qwhy"><h2 id="qname"></h2><p id="qrule"></p><p id="qstat"></p></div><button type="button" class="go" id="qnext">다음 문제</button></div></div>
</section>
<section id="qend" hidden>
  <div class="qres"><div><h1><span id="qscore">0</span>문제 맞혔습니다</h1><p id="qrank" hidden></p><p id="qmiss"></p>
    <div class="act"><button type="button" class="go" id="qshare">점수 보내기</button><button type="button" class="plainb" id="qagain">다시 풀기</button><span id="qmsg" role="status"></span></div></div>
  <div><h2>방법만 믿고 따라갔다면</h2>
    <table class="qt"><thead><tr><th scope="col">방법</th><th scope="col">기대한 쪽</th><th scope="col">나온 횟수</th><th scope="col">맞은 비율</th></tr></thead><tbody>{rows}</tbody></table>
    <p>{span} 코인 {d["coins"]}개의 일봉을 세었습니다. {told} 그래서 신호 하나로 들어가기보다, 내가 쓰려는 조건이 과거에 몇 번 맞았는지 먼저 세어 보는 편이 낫습니다. 코인인베스트는 조건을 만들면 그 횟수부터 보여 드립니다.</p>
    {go}</div></div>
</section>
<p class="fine">바이낸스가 공개한 USDT 무기한 선물 일봉이며, 퀴즈에서는 코인을 알아보지 못하게 가격 숫자를 가렸습니다. 문제는 신호가 난 날 가운데 일주일 뒤 오른 날과 내린 날을 같은 수로 섞어 뽑았습니다. 지난 결과가 앞으로의 결과를 뜻하지 않습니다.</p>
</main>
{_foot(c, "공부용 퀴즈이며 투자 자문이나 매매 권유가 아닙니다. 가상자산 거래는 원금 손실이 날 수 있습니다.")}
<script type="application/json" id="quiz">{data}</script><script>{_JS}</script></body></html>"""


# 더 잘 이용하기(/guide)의 전과 후. 2027-01-01 지시: "어떻게 쓰냐에 따라서 체감이 엄청 달라져 … before, After 로 해서 예시로".
# 모두 운영자(uid 0)가 AI투자조언에서 실제로 묻고 받은 기록이다. 물음은 띄어쓰기·맞춤법만 고쳤고, 답은 원문에서 줄여 옮겼다(숫자는 그대로).
# 물음 속 {1}…{/} 는 답의 번호와 짝이 되는 대목이다. 회원의 기록은 쓰지 않는다.
ASKS = [
    {"id": "hold", "tab": "이미 갖고 있을 때", "coin": "INIT 롱, 보유 중",
     "gap": "같은 포지션을 5분 사이에 두 번 물은 기록입니다.",
     "before": {"when": "2026.12.22 01:48", "score": 3.2, "q": "손절해야 되는지 봐줘. 갑자기 너무 떨어지네.",
                "a": "지금 가격에서 전량 손절은 늦었고, 반등 0.2068에서 절반을 줄인 뒤 0.1795가 깨지면 남김없이 정리하는 쪽이 낫습니다.",
                "left": "무엇을 할지는 나왔습니다. 그런데 내가 왜 버티고 있었는지, 그 생각이 맞는지는 모르는 채로 남았습니다. 적지 않았으니까요."},
     "after": {"when": "2026.12.22 01:53", "score": 3.8,
               "q": "최저점 이후 {1}5분봉의 저점이 계속 올라가고 있어.{/} 펀딩비는 {2}숏 과열이라 숏 정리 물량도 있어야 해.{/} {3}0.25~0.28까지는 다시 오를 것 같은데,{/} 너도 {4}매수세를 분석해 봐.{/}",
               "a": [("절반만 맞음", "저점이 높아진 것은 맞지만 2봉, 10분뿐입니다. 같은 동안 고점은 0.20814, 0.20684, 0.20244로 낮아졌습니다."),
                     ("아직 아님", "숏이 과열된 것은 맞고 롱에 유리한 근거입니다. 다만 미결제약정이 30분 동안 0.23% 줄었을 뿐이라 숏 정리는 시작되지 않았습니다."),
                     ("기대가 과함", "지금보다 26~41% 위입니다. 12시간 거래의 70%가 몰린 0.2306~0.3415가 길을 막고 있어 가능성이 낮습니다."),
                     ("약함", "반등할 때의 거래대금이 직전의 0.68배로 줄었습니다. 사는 쪽이 아직 따라붙지 않았습니다.")]}},
    {"id": "enter", "tab": "들어갈지 고민할 때", "coin": "FIGHT 롱, 진입 전",
     "gap": "같은 코인을 12시간 사이에 두 번 물은 기록입니다. 그사이 시세도 달라졌습니다.",
     "before": {"when": "2026.12.19 22:26", "score": 4.8, "q": "지금 다시 반등 구간인 것 같아.",
                "a": "5분봉으로는 반등 구간이 맞지만 1시간봉 하락 추세 안의 반등이라, 지금 가격 추격보다 0.03470 지정가 대기가 낫습니다.",
                "left": "반등인지 아닌지만 적었으니 답도 거기서 시작합니다. 얼마나 오를지, 새 돈이 들어오는지는 묻지 않은 셈입니다."},
     "after": {"when": "2026.12.20 10:23", "score": 4.0,
               "q": "가격 변동이 괜찮은데 {1}진입해도 될까?{/} {2}크게 상승할 것 같은데{/} {3}매수세,{/} {4}미결제약정{/} 등을 검토해.",
               "a": [("지금은 보류", "지금 가격에서는 1차 저항까지 0.73%, 손절까지 1.75%라 손익비가 맞지 않습니다. 들어간다면 0.03573입니다."),
                     ("근거 약함", "크게 오르려면 0.03697~0.03704를 넘어야 합니다. 이전 고점과 매도가 몰린 가격대가 겹친 자리입니다."),
                     ("파는 쪽이 셈", "최근 120분은 내린 봉의 거래가 오른 봉의 1.41배입니다. 약 11만 USDT가 들어왔는데도 0.036192에서 막혔습니다."),
                     ("새 돈 없음", "미결제약정은 1시간 동안 0.05% 줄어 그대로이고, 1시간 거래대금은 평소의 0.6배입니다.")]}},
]
# 질문 만들기의 항목. 모두 AI투자조언이 실제로 받는 자료(app.live.edge · leading · advisor.build_context)에 있는 것만 둔다.
_CHECKS = [("매물대", "위아래 매물대가 어느 가격에 있는지"), ("매수세와 매도세", "매수세와 매도세 중 어느 쪽이 센지"),
           ("미결제약정과 펀딩비", "미결제약정과 펀딩비로 보아 롱과 숏 중 어디로 쏠렸는지"), ("되밀림", "오를 때마다 되밀리는 가격이 있는지"),
           ("비트코인", "비트코인과 견줘 강한지 약한지")]


def _marked(q: str) -> str:
    """물음에서 답과 짝이 되는 대목에 빨간 줄과 번호를 단다."""
    out = e(q).replace("{/}", "</mark>")
    for n in range(1, 10):
        out = out.replace(f"{{{n}}}", f'<sup>{n}</sup><mark>')
    return out


def guide_page(c: CompanyCfg, b: BillingCfg, logged_in: bool = False, app: str = "", ai_model: str = "", note_chars: int = 500, nav: bool = False) -> str:
    """더 잘 이용하기(/guide). 같은 기능을 막연하게 물었을 때와 자세히 물었을 때를 실제 기록으로 견주고, 내 질문을 만들어 가져가게 한다."""
    app = e(app)
    go = (f'<a class="go" href="{app}/#/advice">AI투자조언 열기</a>' if logged_in else f'<a class="go" href="{app}/signup">{b.trial_days:g}일 무료로 시작하기</a>')
    who = f"{_model_name(ai_model)} 모델" if _model_name(ai_model) else "AI"
    tabs = "".join(f'<button type="button" data-ask="{x["id"]}" aria-pressed="{"false" if i else "true"}">{e(x["tab"])}</button>' for i, x in enumerate(ASKS))
    pairs = ""
    for x in ASKS:
        bf, af = x["before"], x["after"]
        ans = "".join(f"<li><b>{e(h)}</b><span>{e(t)}</span></li>" for h, t in af["a"])
        pairs += f"""<section class="pair" id="ask-{x["id"]}"><p class="gap"><b>{e(x["coin"])}</b> {e(x["gap"])}</p>
  <div class="bf"><h2>전 <small>Before</small></h2><p class="q">{e(bf["q"])}</p><h3>AI의 답</h3><p class="a">{e(bf["a"])}</p>
    <p class="left">{e(bf["left"])}</p><p class="fine num">{bf["when"]}, 점수 {bf["score"]:.1f} / 10</p></div>
  <div class="af"><h2>후 <small>After</small></h2><p class="q">{_marked(af["q"])}</p><h3>AI의 답을 적은 생각별로 모으면</h3><ol>{ans}</ol>
    <p class="fine num">{af["when"]}, 점수 {af["score"]:.1f} / 10</p></div></section>"""
    checks = "".join(f'<label><input type="checkbox" name="see" value="{e(v)}"{" checked" if i < 3 else ""}>{e(k)}</label>' for i, (k, v) in enumerate(_CHECKS))
    return _head("코인인베스트 더 잘 이용하기: AI에게 묻는 법, 전과 후 | 코인인베스트",
                 "그냥 분석해 달라고 할 때와 매물대, 매수세와 매도세, 미결제약정을 짚어 물을 때 답이 어떻게 달라지는지 실제 기록으로 보여 드립니다. 내 질문도 바로 만들어 보세요.",
                 "코인인베스트 더 잘 이용하기", "/guide", "article") + f"""
<header class="head sheet-w"><a class="name" href="/intro">코인인베스트</a><nav><a href="/intro">첫 화면</a><a href="/learn">기법 이야기</a><a href="/quiz">차트 퀴즈</a><a href="/guide" aria-current="page">더 잘 이용하기</a>{_NAV_RECORDS if nav else ""}</nav></header>
<main class="sheet-w guide">
<div class="top2"><div><p class="kick">코인인베스트 더 잘 이용하기</p><h1>내 생각을 적으면,<br>그 생각을 따져 줍니다</h1></div>
  <p>“이 코인 분석해 줘”라고만 하면 AI는 무엇이 궁금한지 모릅니다. 내가 본 것과 기다리는 가격을 적으면, 그 말이 맞는지부터 숫자로 답합니다.</p></div>
<div class="pick" role="group" aria-label="예시 고르기">{tabs}<span>운영자가 AI투자조언에서 실제로 묻고 받은 기록</span></div>
{pairs}
<p class="fine src">물음은 띄어쓰기와 맞춤법만 고쳤고, 답은 원문에서 줄여 옮겼습니다. 답은 AI의 추정이며 실측이 아닙니다. 자세히 물어도 AI가 받는 시세 자료는 같고, 점수나 맞을 가능성이 올라가지도 않습니다. 달라지는 것은 내 생각의 어디가 맞고 틀린지 알게 된다는 점입니다. 지난 기록이 앞으로의 결과를 뜻하지 않습니다.</p>

<section class="make" id="make"><div><h2>내 질문 만들기</h2>
  <form id="ask" data-max="{note_chars}"><p>나는 <select name="held" aria-label="상황"><option value="0">들어갈지 고민 중</option><option value="1">이미 보유 중</option></select>이고,
    방향은 <select name="side" aria-label="방향"><option>롱</option><option>숏</option></select>입니다.</p>
    <fieldset><legend>따져 볼 것</legend>{checks}</fieldset>
    <label class="my">내가 본 것, 기다리는 가격 <input name="why" maxlength="200" autocomplete="off" placeholder="예: 저점이 세 번 높아졌고 0.25까지는 갈 것 같아"></label></form></div>
  <div class="sheetq"><p class="q" id="ask-out" aria-live="polite">지금 롱으로 들어갈지 고민 중이야. 위아래 매물대가 어느 가격에 있는지, 매수세와 매도세 중 어느 쪽이 센지, 미결제약정과 펀딩비로 보아 롱과 숏 중 어디로 쏠렸는지 따져 보고, 지금 롱으로 들어가는 것이 유리한지 답해 줘. 어느 가격이 깨지면 이 생각이 틀린 것인지도 알려 줘.</p>
    <div class="act"><button type="button" class="go" id="ask-copy" hidden>질문 복사하기</button>{go.replace('class="go"', 'class="plainlink"')}</div><p class="fine" role="status" id="ask-msg"></p>
    <p class="fine">AI투자조언에서 코인, 방향, 진입가를 고른 뒤 [내 생각] 칸에 붙여 넣으세요.</p></div></section>

<section class="where"><h2>어디에 물을까요</h2><dl>
  <div><dt>AI투자조언</dt><dd>지금 들어가도 되는지, 계속 들고 갈지 물을 때. {who}이 점수와 손절가, 익절가까지 숫자로 답합니다. 실제 시장가 체결까지 받아 보므로 매수세와 매도세는 여기서 물으세요. 1회 {b.ai_price_won.get("advice", 0):,}원</dd></div>
  <div><dt>논의 창</dt><dd>지금 상황을 정리하거나 내가 놓친 점을 찾을 때. 매물대, 펀딩비, 미결제약정을 함께 봅니다. 롱이냐 숏이냐는 정해 주지 않습니다. 1회 {b.ai_price_won.get("ask", 0):,}원</dd></div>
  <div><dt>AI가 모르는 것</dt><dd>뉴스, 상장과 상장폐지, 하드포크, 물량 해제 일정은 AI가 모릅니다. 아는 소식이 있으면 “오늘 4시에 하드포크가 있어”처럼 직접 적어 주세요.</dd></div></dl></section>
</main>
{_foot(c, "이용 방법을 알리는 글이며 투자 자문이나 매매 권유가 아닙니다. 가상자산 거래는 원금 손실이 날 수 있습니다.")}
<script>{_JS}</script></body></html>"""


def about_page(c: CompanyCfg, nav: bool = False) -> str:
    """운영 회사 안내(/about). 사업자 정보는 설정에서 읽고, 방문자가 직접 확인할 수 있는 공공기관 주소를 함께 둔다."""
    row = lambda k, v: f"<tr><td>{k}</td><td>{v}</td></tr>"      # noqa: E731
    ftc = f"https://www.ftc.go.kr/bizCommPop.do?wrkr_no={e(c.biz_no.replace('-', ''))}"
    info = "".join((row("서비스", f"{BRAND}(Coininvest)"), row("운영 회사", e(c.name)), row("대표", e(c.ceo)), row("사업자등록번호", e(c.biz_no)),
                    row("통신판매업 신고", e(c.mail_order_no)) if c.mail_order_no else "", row("주소", e(c.addr)), row("전화", e(c.tel)), row("이메일", e(c.email))))
    return _head(f"운영 회사: {c.name} | {BRAND}", f"{BRAND}(coininvest.co.kr)를 운영하는 {c.name}의 사업자 정보와 확인 방법, 그리고 {BRAND}가 하지 않는 일을 적었습니다.",
                 f"{BRAND}는 누가 운영하나요", "/about", "website", _ld(c)) + f"""
<header class="head sheet-w"><a class="name" href="/intro">{BRAND}</a><nav><a href="/intro">첫 화면</a><a href="/learn">기법 이야기</a><a href="/quiz">차트 퀴즈</a><a href="/guide">더 잘 이용하기</a>{_NAV_RECORDS if nav else ""}</nav></header>
<main class="sheet-w who-runs"><h1>누가 운영하는지<br>먼저 확인하세요</h1>
<div class="two"><section><h2>운영 회사</h2><table class="bill num">{info}</table>
  <p class="fine">위 내용은 <a href="{ftc}" target="_blank" rel="noopener">공정거래위원회 통신판매사업자 조회</a>에서 직접 대조하실 수 있습니다.</p></section>
<section><h2>{BRAND}가 하지 않는 일</h2><ul>
  <li><b>돈이나 코인을 맡지 않습니다.</b> 회원의 거래소 계정에 접근하지 않고, 주문과 출금을 대신하지 않습니다.</li>
  <li><b>오를 종목을 찍어 주지 않습니다.</b> 공개된 시세를 회원이 정한 기준대로 정리해 보여 드립니다.</li>
  <li><b>수익을 약속하지 않습니다.</b> AI의 점수와 확률은 추정이며 틀릴 수 있습니다.</li>
  <li><b>틀린 결과를 숨기지 않습니다.</b> 운영자가 받은 AI투자조언의 결과는 손절까지 세어 <a href="/intro#advice">첫 화면</a>에 적습니다.</li></ul>
  <p class="fine">{BRAND}나 {e(c.name)}의 이름으로 다른 안내를 받으셨다면 {e(c.tel)} 또는 {e(c.email)}로 먼저 확인해 주세요.</p></section></div></main>
{_foot(c, "투자 자문이나 매매 권유가 아닙니다. 가상자산 거래는 원금 손실이 날 수 있습니다.")}
</body></html>"""


def landing_page(d: dict, c: CompanyCfg, b: BillingCfg, logged_in: bool = False, app: str = "", ai_model: str = "", chart: dict | None = None, nav: bool = False) -> str:
    """app: 이용 화면 주소(홈페이지 주소에서 열렸을 때만 채워진다). 시작하기·로그인·내 화면 버튼이 그 주소로 간다.
    chart: ChartFeed 의 실제 일봉. 없으면 차트 자리에 설명용 그림을 둔다."""
    app = e(app)
    made_by = f"조언은 {_model_name(ai_model)} 모델이 씁니다. " if _model_name(ai_model) else ""
    go = (f'<a class="go" href="{app}/">내 화면으로</a>' if logged_in else f'<a class="go" href="{app}/signup">{b.trial_days:g}일 무료로 써 보기</a>')
    login = "" if logged_in else f'<a class="in" href="{app}/login">로그인</a>'
    # 홈 화면에 설치한 앱이나 알림을 눌러 홈페이지 주소로 들어온 경우(주소 뒤에 #/… 가 붙는다)는 이용 화면으로 바로 보낸다
    hop = (f'<script>(function(){{var a="{app}";if(location.hash.indexOf("#/")===0||matchMedia("(display-mode: standalone)").matches)'
           f'location.replace(a+"/"+location.hash);}})();</script>') if app else ""
    p_adv, p_ask = b.ai_price_won.get("advice", 0), b.ai_price_won.get("ask", 0)
    names = {s["id"]: s["name"] for s in STORIES}
    if chart:
        bars = json.dumps([[int(x[0]), *(float(f"{v:.8g}") for v in x[1:6])] for x in chart["bars"]], separators=(",", ":"))
        pick = "".join(f'<button type="button" data-id="{i}" aria-pressed="{"false" if n else "true"}">{e(names[i])}</button>' for n, i in enumerate(_ON_CHART))
        first = f"""<div class="pick" role="group" aria-label="차트에 그려 볼 방법">{pick}<span>비트코인 선물 일봉, 바이비트. 흰 봉은 오른 날, 검은 봉은 내린 날</span></div>
  <div class="open"><div id="sheet" role="img" aria-label="비트코인 일봉 위에 고른 방법을 그린 차트"></div><div class="margin">{_margin(True)}</div></div>"""
        rule = """<form id="rule">
      <label>RSI가 <input type="range" name="rsi" min="20" max="50" step="1" value="35" aria-label="RSI 기준"><output id="o-rsi">35</output> 이하이고</label>
      <label>거래대금이 평소의 <input type="range" name="vol" min="0.5" max="3" step="0.1" value="1" aria-label="거래대금 배수"><output id="o-vol">1.0</output>배 이상인 날.</label>
      <label><input type="checkbox" name="band">볼린저밴드 아래 띠 밖에서 끝난 날만</label></form>"""
        year = '<div id="year" role="img" aria-label="지난 1년 비트코인 종가에 기준과 맞는 날을 표시한 차트"></div>'
        side = '<div class="res0" aria-live="polite"><p id="found"></p><p id="after"></p></div>'
        data = f'<script type="application/json" id="bars">{bars}</script>'
        lead = "막대를 움직여 보세요. 지난 1년 비트코인 차트에서 그 말에 맞는 날에 동그라미가 쳐집니다."
    else:
        first = f'<div class="plain">{_margin(False)}</div>'
        rule = year = side = data = ""
        lead = "RSI 35 이하, 거래대금은 평소의 두 배 이상, 볼린저밴드 아래 띠 밖. 이렇게 값을 정해 묶으면 그것이 내 조건이 됩니다."
    return _head("코인인베스트(Coininvest) | 내 기준에 맞춘 코인 기술적 분석",
                 "코인인베스트는 RSI, 볼린저밴드, 거래대금으로 내 기준을 정해 두면 코인 차트에서 그 자리를 찾아 알려 주는 기술적 분석 서비스입니다.",
                 "코인인베스트: 모든 것은 차트에서 보입니다", "/", "website", _ld(c)) + f"""
<header class="head sheet-w"><a class="name" href="/intro">코인인베스트</a>
  <nav><a href="/learn">기법 이야기</a><a href="/quiz">차트 퀴즈</a><a href="/guide">더 잘 이용하기</a>{_NAV_RECORDS if nav else ""}<a href="#radar">레이더</a><a href="#advice">AI투자조언</a><a href="#price">요금</a></nav>{login}</header>
<main class="sheet-w">
<section class="front" id="masters">
  <div class="say"><h1>모든 것은 차트에서 보입니다</h1>
    <div><p>내가 믿는 모양을 정해 두면, 코인인베스트가 바이비트 선물 전 종목의 차트에서 그 자리를 찾아 알려 줍니다.</p>
      <div class="act">{go}<span>카드 등록 없이 시작하고,<br>끝나도 저절로 결제되지 않습니다.</span></div></div></div>
  {first}
</section>

<section class="mine" id="mine">
  <div class="top2"><div><h2>내 기준을 말로 적으면, 차트에서 찾아 드립니다</h2>{rule}</div>{side}</div>
  {year}
  <div class="tail"><p>{lead} 가입하면 같은 일을 바이비트 선물 전 종목에 대고 합니다. 이동평균, MACD, 미결제약정, 펀딩비까지 섞을 수 있고, 1시간봉과 5분봉 가운데 고릅니다.</p>
    <p>맞는 종목이 나오면 휴대폰으로 알려 드립니다. 왜 뽑혔는지, 그 조건이 과거에 나왔을 때 실제로 어땠는지도 횟수와 함께 보여 드립니다. 값은 예시일 뿐 추천이 아니며, 걸렸다고 오른다는 뜻도 아닙니다.</p></div>
</section>

<blockquote class="quote">“시장에서는 싸움이 벌어지고,<br>시세 테이프는 그것을 보는 <em>망원경</em>이다.”
  <cite>에드윈 르페브르, 『어느 주식투자자의 회상』(1923) 1장. 제시 리버모어를 모델로 쓴 소설입니다.</cite></blockquote>

<section class="log" id="radar">
  <div class="txt"><h2>방금까지 레이더에 찍힌 것</h2>
    <p>종목마다 지난 14일의 평소 모습을 재 두고, 거기서 벗어나면 적습니다. 거래대금이 갑자기 붙었는지, 한 방향으로 이어지는지, 포지션이 한쪽으로 쏠렸는지를 봅니다.</p>{_today(d)}</div>
  <div>{_tape(d)}<p class="fine">실제 기록입니다. 이 페이지에는 {d.get("delay", 30)}분 전 것까지만 나오고, 회원 화면에는 바로 나옵니다.</p></div>
</section>

<div class="spread">
<section class="ask" id="advice"><h2>그래도 망설여지면, AI투자조언</h2>
  <p>기준을 세우고 자리를 찾는 일이 먼저이고, AI투자조언은 필요할 때만 쓰는 보조 기능입니다. 코인과 방향, 진입가를 넣으면 레이더가 모은 숫자를 읽고 손절가와 익절가, 먼저 정리할 신호를 적어 줍니다. 1회 <b>{p_adv:,}원</b>입니다. {made_by}점수와 확률은 AI의 추정이라 틀릴 수 있습니다. 그래서 맞았는지 틀렸는지를 세어 그대로 적어 둡니다.</p>
  <div id="record">{_record(d)}</div>
  {_sample(d)}
</section>
<section class="cost" id="price"><h2>요금</h2>
  <table class="bill"><tr><td>처음 {b.trial_days:g}일<small>모든 분석과 알림</small></td><td>무료</td></tr>
    <tr><td>{b.pass_days}일 이용권<small>부가세 포함, 필요한 주에만</small></td><td class="num">{b.pass_won:,}원</td></tr>
    <tr><td>AI투자조언 1회<small>충전금에서 쓴 만큼, 답을 못 받으면 돌려 드림</small></td><td class="num">{p_adv:,}원</td></tr>
    <tr><td>AI 논의·의견 1회</td><td class="num">{p_ask:,}원</td></tr></table>
  <dl id="faq"><dt>리딩방 같은 건가요?</dt><dd>아닙니다. 종목을 찍어 주지 않습니다. 공개된 시세를 내 기준대로 정리해 보여 주는 도구이고, 사고파는 결정과 결과는 본인 몫입니다.</dd>
    <dt>거래소 계정을 연결해야 하나요?</dt><dd>필요 없습니다. 회원의 거래소 계정에 접근하지 않고 주문도 하지 않습니다.</dd>
    <dt>환불은요?</dt><dd>쓰지 않은 AI 충전금은 거래수수료 1,000원을 빼고 1영업일 안에 돌려 드립니다. 이용권은 결제하면 바로 시작되어 환불되지 않습니다. <a href="/refund">환불정책</a></dd></dl>
  <div class="last">{go}</div>
</section></div>
</main>
{_foot(c, "인용문 번역은 코인인베스트가 했으며, 소개한 인물과 책은 이 서비스와 관계가 없습니다. 코인인베스트는 관측 정보와 AI 참고 의견을 제공하며 투자 자문이나 매매 권유가 아닙니다. 가상자산 거래는 원금 손실이 날 수 있고, 투자 판단과 결과의 책임은 이용자에게 있습니다.")}
{hop}{data}<script>{_JS}</script>
</body></html>"""
