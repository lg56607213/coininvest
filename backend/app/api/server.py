"""로컬 라이브 화면 서버. 127.0.0.1 에만 바인딩한다(agent.main 에서 강제).

GET /                     화면 (static/index.html). 나머지 화면 파일은 GET /static/…
GET /api/klines           캔들 차트: 확정봉 + 진행 중 봉 + 지표·OI·펀딩 (app.live.klines)
GET /api/symbol/{symbol}/analysis  기법별 분석(이평·볼린저·RSI·MACD·매물대·채널·파동·매수세)과 통념상 해석
GET /api/symbol/{symbol}/frames    같은 지표 기법을 봉 주기만 바꿔 적용한 표(투자기법 메뉴)
GET/POST /api/advisor…             투자 건 논의(키 상태·등록, 종목별 대화, 질문 스트리밍) — app.live.advisor
GET /api/advisor/latest · POST /api/advisor/auto · POST /api/advisor/{symbol}/review   자동 의견(알림·추적 등록 때)과 추적 카드 의견
GET|POST /api/advice · POST /api/advice/{id}/refresh · PATCH|DELETE /api/advice/{id} · GET /api/advice/{id}/runs
                                   AI투자조언(포지션별 점수·손절가·익절가·AI 추정 확률, 꺾임 감시) — app.live.advice
GET /api/calendar?month=2027-01 · POST /api/calendar/events · /api/calendar/paste · DELETE /api/calendar/events/{id}   코인 일정 캘린더 (app.live.calendar)
GET /api/coin/{symbol}/info  코인 소개·유통량·거래소 공지 (app.live.coininfo)
GET /api/conditions       사용자조건 목록 / POST /api/conditions/{id}/run 지금 실행
GET /api/conditions/fields  조건에 쓸 수 있는 항목·값 범위 / POST /api/conditions/preview 저장 전 찾아보기
GET /api/conditions/{id}/history  조건의 과거 실측(성립 뒤 24시간 오름·내림 비율, 표본 수) — app.research.cond_history
POST /api/conditions      조건 추가(사용자조건N) / PUT /api/conditions/{id} 수정 / DELETE 숨김
GET|POST /api/watch       추적 목록·등록 / PATCH /api/watch/{symbol} 중점 항목·기준값 수정 / DELETE 해제(숨김)
GET /api/push             푸시 알림 상태 / POST /api/push/subscribe · unsubscribe · test
GET /manifest.webmanifest, /sw.js, /static/icons/…  홈 화면 아이콘 설치용(로그인 없이 열림)
GET /api/snapshot         전 종목 현재 행 + 상태 + 최근 신호
GET /api/stream           SSE: snapshot 1회 → rows(변경분) / signals(새 신호) / status (1초마다) / advisor(자동 의견 도착)
GET /api/symbol/{symbol}  종목 상세(최근 48h 1h봉·OI·펀딩, 5분봉, 기준선, 신호)
GET /api/alerts           보낸 알림 기록·알림 설정 / POST /api/alerts/kind · /api/alerts/cond/{id}
GET|PUT /api/guard · POST /api/guard/rebase   손실 지킴이: 알리기만 한다 (app.live.guard)
GET|PUT /api/price-alerts · DELETE /api/price-alerts/{id}   가격 도달 알림 (app.live.levels)
GET|PUT /api/paper/livermore  리버모어식 모의투자의 상태 · 켬/끔 (app.live.livermore)
GET /api/events           최근 신호
GET /api/health           상태 요약
GET|POST /login           로그인(운영 서버에서만 켜짐, app.api.auth) · GET|POST /signup 가입(바로 로그인) · POST /signup/code 휴대폰 인증번호 문자 · GET|POST /signup/phone 간편 로그인 첫 가입의 휴대폰 인증(app.api.sms, 문자 키가 있을 때만) · GET /auth/{google|kakao}[/callback] 간편 로그인 · /find 아이디·비밀번호 찾기 · /logout
GET /api/me · POST /api/me/password   내 계정 · 비밀번호 바꾸기
GET /admin · GET /api/admin/users · POST /api/admin/users/{id}/{action} · /api/admin/resets/{id}/{action}   관리자(정지·비밀번호 재설정 승인)
"""
from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import logging
import threading
import time
from collections.abc import AsyncIterable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent

import hmac
import os
import secrets
import sqlite3

from app.api.accounts import AccountError, Accounts
from app.api.adminops import AdminOps, OpsError
from app.api.community import Club, ClubError
from app.api.diary import Diary, DiaryError
from app.api.oauth import PROVIDERS, OAuth, OAuthError
from app.api.sms import PhoneVerify, SmsError
from app.api.quiz import QuizScores
from app.api.source import DIRECT, Sources
from app.api import auth as auth_mod
from app.api import landing, pages
from app.api.landing import ChartFeed, Showcase
from app.api.billing import Billing, BillingError, Meter, StoryPay
from app.api.auth import ENV_ADMIN, ENV_TOOL, Auth, AuthMiddleware, client_ip, find_page, host_of, login_page, parse_form, phone_page, safe_next, signup_page
from app.common import actor
from app.live import conditions as user_conditions
from app.live.advice import ADVICE_LABELS, AdviceBook, AdviceService, position_context, swing_facts
from app.live.edge import baseline as edge_baseline, extra_facts
from app.live.leading import lead_facts
from app.live.livermore import H1 as HOUR, Livermore
from app.live.paper import PaperBook, PaperError
from app.live.journal import Journal, JournalError
from app.live.trade import OrderBook, Trader
from app.live.feed import TradeFeed
from app.live.advisor import AdvisorService, AutoAdvisor, build_context
from app.live.analysis import analyze, frame
from app.live.guard import Guard
from app.live.levels import LevelError, PriceAlertBook, payload as level_payload
from app.live.state import H1
from app.live.calendar import KINDS as CAL_KINDS, CalendarError, CoinCalendar
from app.live.coininfo import CoinInfoService
from app.live.klines import COLS as KLINE_COLS
from app.live.klines import KlineService
from app.research import cond_history
from datetime import datetime, timedelta, timezone

from app.live import push as push_mod
from app.live.push import PushService
from app.live.signals import RULE_LABELS
from app.live.stories import STORIES
from app.live.watch import WATCH_GROUPS, WATCH_LABELS

STATIC = Path(__file__).parent / "static"
log = logging.getLogger(__name__)


Pct = Field(default=None, gt=0, le=100)


class WatchIn(BaseModel):
    symbol: str = Field(min_length=3, max_length=30)
    entry_price: float = Field(gt=0)
    entry_ms: int | None = None
    note: str = Field(default="", max_length=200)
    cond: str = Field(default="", max_length=20)          # 이 종목을 찾은 사용자조건 id
    focus: list[str] | None = None                        # 알림 받을 항목(없으면 전부)
    trail_pct: float | None = Pct
    stop_pct: float | None = Pct
    rebound_pct: float | None = Pct


class WatchPatch(BaseModel):
    entry_price: float | None = Field(default=None, gt=0)
    note: str | None = Field(default=None, max_length=200)
    cond: str | None = Field(default=None, max_length=20)
    focus: list[str] | None = None
    trail_pct: float | None = Pct
    stop_pct: float | None = Pct
    rebound_pct: float | None = Pct


class StreamView(BaseModel):
    id: str = Field(min_length=8, max_length=40)
    hidden: bool


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=20, max_length=200)
    auth: str = Field(min_length=8, max_length=100)


class PushSub(BaseModel):
    endpoint: str = Field(min_length=20, max_length=1000)
    keys: PushKeys
    radar: bool = False
    label: str = Field(default="", max_length=60)


KST = timezone(timedelta(hours=9))      # 알림 문구의 시각 표시용


class AlertKind(BaseModel):
    kind: str
    on: bool


class AlertCond(BaseModel):
    enabled: bool | None = None
    interval_min: float | None = None
    notify_empty: bool | None = None


class PriceAlertIn(BaseModel):
    symbol: str = Field(min_length=2, max_length=30)
    side: str
    mode: str = "zone"
    lo: float | None = None
    hi: float | None = None
    stop: float | None = None
    note: str = ""
    hours: float | None = None


class PriceAlertSet(BaseModel):
    items: list[PriceAlertIn]


class PasswordChange(BaseModel):
    old: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=1, max_length=200)


class AdvisorKey(BaseModel):
    key: str = Field(min_length=10, max_length=400)


class AdvisorAutoIn(BaseModel):
    enabled: bool | None = None
    scope: str | None = Field(default=None, max_length=10)


class AdvisorOpinionIn(BaseModel):
    force: bool = False


class AdvisorAsk(BaseModel):
    question: str = Field(min_length=1, max_length=8000)


class AdviceIn(BaseModel):
    symbol: str = Field(min_length=3, max_length=30)
    side: str = Field(pattern="^(long|short)$")
    entry_price: float = Field(gt=0)
    held: bool = True                                     # False = 아직 진입 전(검토 중)
    note: str = Field(default="", max_length=2000)


class AdvicePatch(BaseModel):
    entry_price: float | None = Field(default=None, gt=0)
    held: bool | None = None
    note: str | None = Field(default=None, max_length=2000)


class PushEndpoint(BaseModel):
    endpoint: str = Field(min_length=20, max_length=1000)


class BillingOrder(BaseModel):
    product: str = Field(min_length=1, max_length=20)
    method: str = Field(min_length=1, max_length=20)
    mobile: bool = False


class BillingCheck(BaseModel):
    orderNo: str = Field(min_length=6, max_length=48, pattern=r"^[A-Za-z0-9-]+$")


class BillingAdjust(BaseModel):
    days: float = 0
    won: int = 0


class BulkGrant(BaseModel):
    target: str
    days: float = 0
    won: int = 0
    reason: str = ""


class OrderRefund(BaseModel):
    won: int


class NoticeIn(BaseModel):
    title: str
    body: str = ""
    days: float = 0
    push: bool = False


class NickIn(BaseModel):
    nick: str


class CommentIn(BaseModel):
    story: str
    text: str
    nick: str = ""


class QuizIn(BaseModel):
    score: int = Field(ge=0, le=10)
    count: bool = True


class ReportIn(BaseModel):
    kind: str
    id: int
    reason: str = ""


class RecordIn(BaseModel):
    symbol: str
    side: str
    why: str = ""


class RecordEnd(BaseModel):
    after: str = ""


class DiaryRule(BaseModel):
    text: str


class DiaryStart(BaseModel):
    symbol: str
    side: str
    entry: float | None = None
    entry_ms: int | None = None
    why: str = ""
    mood: str = ""
    feel: str = ""


class DiaryFeel(BaseModel):
    mood: str = ""
    text: str = ""


class DiaryFinish(BaseModel):
    exit: float | None = None
    exit_ms: int | None = None
    mood: str = ""
    feel: str = ""


class DiaryReview(BaseModel):
    good: str = ""
    bad: str = ""
    next: str = ""
    checks: dict[int, bool] = {}


class CalEvent(BaseModel):
    when: str
    kind: str
    coin: str = ""
    title: str
    url: str = ""
    note: str = ""
    shared: bool = False


class CalPaste(BaseModel):
    text: str
    shared: bool = False


class NoteIn(BaseModel):
    text: str


class PaperPlace(BaseModel):
    batch: str = ""
    rule: str = ""
    uid: int = 0
    orders: list[dict]


class PaperRule(BaseModel):
    text: str


class JournalKey(BaseModel):
    api_key: str = Field(max_length=200)
    api_secret: str = Field(max_length=200)


class JournalNote(BaseModel):
    order_id: str = Field(max_length=80)
    note: str = ""
    tags: list[str] = []


class TradeOrder(BaseModel):
    symbol: str = Field(max_length=30)
    side: str
    type: str = "market"
    price: float | None = Field(default=None, gt=0)
    amount_usdt: float | None = Field(default=None, gt=0)
    qty: float | None = Field(default=None, gt=0)
    leverage: float | None = Field(default=None, ge=1)
    take_profit: float | None = Field(default=None, gt=0)
    stop_loss: float | None = Field(default=None, gt=0)


class GuardSet(BaseModel):
    on: bool
    day_loss_pct: float
    stop_pct: float


class TradeToken(BaseModel):
    token: str = Field(max_length=80)


class TradeClose(BaseModel):
    symbol: str = Field(max_length=30)
    side: str
    frac: float = Field(default=1.0, gt=0, le=1)


class TradeCancel(BaseModel):
    symbol: str = Field(max_length=30)
    order_id: str = Field(max_length=80)


class TradeStops(BaseModel):
    symbol: str = Field(max_length=30)
    side: str
    take_profit: float | None = Field(default=None, ge=0)
    stop_loss: float | None = Field(default=None, ge=0)


class PaperSwitch(BaseModel):
    enabled: bool


class PaperAuto(BaseModel):
    cond: str
    enabled: bool = False
    side: str = "long"
    mode: str = "ai"
    leverage: float
    margin_pct: float
    stop_pct: float
    tp1_pct: float
    tp2_pct: float | None = None
    interval_min: float | None = None


class PaperSignalsDone(BaseModel):
    ids: list[int]
    note: str = ""


class PaperShare(BaseModel):
    viewer: str
    owner: int = 0
    on: bool = True


class PaperDone(BaseModel):
    id: int
    placed: int = 0
    note: str = ""


def create_app(agent, start_agent: bool = True, auth: Auth | None = None,
               coin_info: CoinInfoService | None = None, push: PushService | None = None,
               advisor: AdvisorService | None = None, oauth: OAuth | None = None, billing: Billing | None = None,
               verify: PhoneVerify | None = None, calendar: CoinCalendar | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.loop = asyncio.get_running_loop()
        if start_agent:
            await agent.start()
        watcher = asyncio.create_task(advice_loop(), name="advice") if start_agent else None
        expiry = asyncio.create_task(expiry_loop(), name="expiry") if start_agent else None
        papers = asyncio.create_task(paper_loop(), name="paper") if start_agent and paper is not None else None
        livers = asyncio.create_task(livermore_loop(), name="livermore") if start_agent and liver is not None else None
        cal = asyncio.create_task(calendar_loop(), name="calendar") if start_agent else None
        lvl = asyncio.create_task(level_loop(), name="price_alerts") if start_agent and levels is not None else None
        journals = asyncio.create_task(journal_loop(), name="journal") if start_agent and journal is not None else None
        guards = asyncio.create_task(guard_loop(), name="guard") if start_agent and guard is not None else None
        try:
            yield
        finally:
            if guards:
                guards.cancel()
            if watcher:
                watcher.cancel()
            if expiry:
                expiry.cancel()
            if papers:
                papers.cancel()
            if livers:
                livers.cancel()
            if journals:
                journals.cancel()
            if cal:
                cal.cancel()
            if lvl:
                lvl.cancel()
            if start_agent:
                await agent.stop()

    app = FastAPI(title="Coin Radar Lab — 실시간 감시", lifespan=lifespan, docs_url=None, redoc_url=None)
    auth = auth or Auth.from_env(agent.live.server.auth)
    klines = KlineService(agent)
    chart_cfg = agent.live.chart
    coin_info = coin_info or CoinInfoService(agent.live.coin_info, agent.cfg.resolve(agent.live.events_db))
    events_db = agent.cfg.resolve(agent.live.events_db)
    cal_cfg = agent.live.calendar
    calendar = calendar or CoinCalendar(cal_cfg, events_db, agent.cfg.resolve(cal_cfg.file), lambda: agent.universe, coin_info.announcements)
    app.state.calendar = calendar
    lv_cfg = agent.live.price_alerts
    levels = PriceAlertBook(lv_cfg, events_db) if lv_cfg.enabled else None      # 정해 둔 가격에 닿으면 알림(AI 호출 없음)
    app.state.levels = levels
    if auth.enabled and auth.accounts is None:       # 회원 계정. 처음이면 기존 사이트 비밀번호로 관리자 계정을 만든다
        auth.accounts = Accounts(auth.cfg, events_db, auth.secret)
        auth.accounts.bootstrap_admin(os.environ.get(ENV_ADMIN) or auth.cfg.admin_id, auth.pw_hash)
    accounts = auth.accounts
    app.state.accounts = accounts
    oauth = oauth or OAuth(auth.cfg.oauth_timeout_sec)
    if verify is None and accounts is not None:      # 가입 때 휴대폰 문자 인증. 문자 발송 키가 서버에 없으면 꺼져 있다
        verify = PhoneVerify(auth.cfg.phone_verify, events_db, accounts._mac, accounts._phone)
    pv = auth.cfg.phone_verify

    def _verify_on() -> bool:
        return verify is not None and verify.enabled
    if accounts is not None:
        agent.uids_fn = accounts.uids                # 추적·조건 자동 조회를 회원마다 돌린다
    push = push or PushService(agent.live.push, events_db, events_db.parent / agent.live.push.key_file)
    advisor = advisor or AdvisorService(agent.live.advisor, events_db, events_db.parent / agent.live.advisor.key_file)
    bill_cfg, company = agent.live.server.billing, agent.live.server.company
    if billing is None and accounts is not None and bill_cfg.enabled:      # 이용권·AI 충전금(회원 계정이 있을 때만)
        billing = Billing(bill_cfg, events_db, StoryPay(bill_cfg, events_db.parent / bill_cfg.key_file))
    if accounts is None:
        billing = None
    if billing is not None:
        def _auto_ok(u: int) -> bool:
            """이용 기간이 끝난 회원의 조건 자동 확인은 멈춘다. 관리자와 아직 기한이 없는 회원은 그대로 둔다."""
            acct = billing.peek(u) if u else None
            return acct is None or acct["active"] or (accounts.get(u) or {}).get("role") == "admin"
        agent.auto_ok_fn = _auto_ok
    auth.billing = billing
    auth.site = agent.live.server.site               # 홈페이지 주소와 이용 화면 주소 나누기
    adm_cfg = agent.live.server.admin
    ops = None if accounts is None else AdminOps(events_db, adm_cfg.notice_title_chars, adm_cfg.notice_body_chars, adm_cfg.note_chars,
                                                 **({"clock": billing._clock} if billing is not None else {}))
    app.state.ops = ops
    src_cfg, site_cfg = agent.live.server.source, agent.live.server.site
    sources = None if accounts is None or not src_cfg.enabled else Sources(      # 가입 경로(회원 계정이 있을 때만)
        src_cfg, events_db, {*site_cfg.home_hosts, host_of({"host": site_cfg.app_url.split("://")[-1]})})
    app.state.sources = sources
    src_cookie = auth.cfg.cookie_name + "_src"
    quiz_cfg = agent.live.server.quiz
    quiz_scores = QuizScores(quiz_cfg, events_db) if quiz_cfg.enabled else None
    club_cfg = agent.live.server.club
    club = None if accounts is None or not club_cfg.enabled else Club(events_db, club_cfg)      # 회원 계정이 있을 때만
    app.state.club = club
    diary_cfg = agent.live.server.diary
    diary = None if accounts is None or not diary_cfg.enabled else Diary(events_db, diary_cfg)  # 회원 계정이 있을 때만
    app.state.diary = diary
    advisor.meter = Meter(billing) if billing is not None else None
    auth_mod.FOOTER = pages.footer(company)
    landing.SITE = agent.live.server.site             # 대표 주소와 검색 소유확인 값
    labels = {**RULE_LABELS, **WATCH_LABELS, **ADVICE_LABELS, **user_conditions.COND_LABELS}
    agent.news_fn = coin_info.news

    def push_events(evs: list[dict]) -> None:      # 전송은 외부 요청이라 실시간 루프 밖(스레드)에서 한다
        if push.ready and any(e.get("notify") for e in evs):
            threading.Thread(target=push.send_events, args=(evs, labels), daemon=True).start()
    agent.event_hooks.append(push_events)
    if push.ready and push.log_count() == 0:       # 알림 기록을 넣기 전에 울린 알림: 저장된 신호 중 알림 대상이던 것으로 한 번 채운다
        since = user_conditions.now_ms() - int(agent.live.push.log_seed_hours * 3_600_000)
        for ev in reversed(agent.events.recent(2000)):
            if ev["ts"] >= since and (push_mod.for_all(ev["rule"]) or len(ev["rules_now"]) >= agent.live.alerts.browser_min_rules):
                push.log_add(ev["ts"], push_mod.event_payload(ev, labels), not push_mod.for_all(ev["rule"]))
    def cond_payloads(done: list[dict]) -> list[dict]:
        """조건 자동 확인 결과 → 조건마다 알림 한 건(찾음 / 조회 없음 / 확인 실패). 관측값만 적는다."""
        out, n_max = [], agent.cfg.user_conditions.auto.push_max_symbols
        for d in done:
            c, picks = d["cond"], d["picks"]
            hm = datetime.fromtimestamp(d["ts"] / 1000, KST).strftime("%H:%M")
            if d["error"]:
                p = {"title": f"{c.name} · 확인 실패", "body": f"{hm} 확인하지 못했습니다: {d['error']}", "url": "/#/alerts"}
            elif picks:
                lines = []
                for x in picks[:n_max]:
                    brief = user_conditions.pick_brief(c, x)
                    lines.append(f"{x['symbol'].removesuffix('USDT')}{' (새로)' if x['symbol'] in d['new'] else ''}{' — ' + brief if brief else ''}")
                if len(picks) > n_max:
                    lines.append(f"외 {len(picks) - n_max}종목")
                p = {"title": f"{c.name} · {len(picks)}종목 조회", "body": "\n".join(lines) + f"\n({hm} 확인 · 관측값, 매매 권유 아님)",
                     "url": f"/#/s/{picks[0]['symbol']}" if len(picks) == 1 else "/#/conditions"}
            elif d["notify_empty"]:
                p = {"title": f"{c.name} · 조회 없음", "body": f"{hm} 확인 — 조건에 맞는 종목이 없습니다.", "url": "/#/alerts"}
            else:
                continue
            out.append(p | {"tag": f"cond:{c.id}"})
        return out

    def push_cond(done: list[dict]) -> None:       # 조건 자동 확인: 푸시만 보낸다(자동 의견 훅에는 넣지 않는다 = 사용료 없음)
        if push.ready:
            for d in done:                             # 조건을 돌린 그 회원의 기기로만
                if user_conditions.is_hold(d["cond"]) and d["picks"] and not d["new"]:
                    continue                           # 같은 급등이 이어지는 동안 확인할 때마다 다시 울리지 않게 한다
                pb = getattr(app.state, "paper", None)     # 모의 자동 진입을 켠 조건은 1분마다 돌 수 있다 → 새로 걸린 종목이 있을 때만 알린다
                if pb is not None and not d["new"] and not d["error"] and pb.auto_get(d.get("uid", 0), d["cond"].id)["enabled"]:
                    continue
                for p in cond_payloads([d]):
                    threading.Thread(target=push.send, args=(p,), kwargs={"kind": "cond", "owner": d.get("uid", 0)}, daemon=True).start()
    agent.cond_hooks.append(push_cond)
    app.state.cond_payloads = cond_payloads
    app.state.push = push
    app.add_middleware(AuthMiddleware, auth=auth)

    async def _mark_source(resp: Response, request: Request, signed: bool = False) -> Response:
        """처음 온 방문자이면 어디에서 왔는지 쿠키에 적고 방문을 한 번 센다. 기록에 실패해도 화면은 그대로 보낸다."""
        if sources is None or signed or auth.cfg.cookie_name in request.cookies:
            return resp
        h, host = request.headers, host_of(request.headers)
        got = sources.first(request.cookies.get(src_cookie), request.query_params, h.get("referer", ""), host, h.get("user-agent", ""))
        if got is not None:
            try:
                await asyncio.to_thread(sources.count, *got)
            except sqlite3.Error:
                log.exception("source visit not recorded")
            resp.set_cookie(src_cookie, sources.pack(*got), max_age=src_cfg.cookie_days * 86400, httponly=True, samesite="lax",
                            secure=h.get("x-forwarded-proto", request.url.scheme) == "https", domain=auth.cookie_domain(host))
        return resp

    def _source(request: Request) -> tuple[str, str] | None:
        """가입하는 사람의 경로. 쿠키가 없으면 '직접'."""
        return None if sources is None else sources.unpack(request.cookies.get(src_cookie)) or (DIRECT, "")

    @app.get("/login", include_in_schema=False)
    async def login_form(request: Request) -> Response:
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        return await _mark_source(HTMLResponse(login_page(accounts=True, social=oauth.providers(), next=request.query_params.get("next", ""))), request)

    LOCKED = "잠시 후 다시 시도하세요 (여러 번 틀려 잠김)"

    def _ip(request: Request) -> str:
        return client_ip(request.headers, request.client.host if request.client else "")

    def _set_cookie(resp: Response, request: Request, user: dict) -> Response:
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        resp.set_cookie(auth.cfg.cookie_name, auth.issue(user["id"], user["sver"]), max_age=auth.cfg.session_days * 86400,
                        httponly=True, secure=secure, samesite="lax", domain=auth.cookie_domain(host_of(request.headers)))
        return resp

    def _go(request: Request, path: str = "/") -> RedirectResponse:
        """로그인을 마친 뒤 갈 곳. 홈페이지 주소에서 로그인했으면 이용 화면 주소로 보낸다."""
        return RedirectResponse(auth.app_prefix(host_of(request.headers)) + safe_next(path), status_code=303)

    def _drop_cookie(resp: Response, request: Request, name: str) -> Response:
        resp.delete_cookie(name)                             # 예전에 주소 하나에만 심은 쿠키
        if (d := auth.cookie_domain(host_of(request.headers))):
            resp.delete_cookie(name, domain=d)
        return resp

    @app.post("/login", include_in_schema=False)
    async def login_submit(request: Request) -> Response:
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        ip, form = _ip(request), parse_form(await request.body())
        if auth.locked(ip):
            return HTMLResponse(login_page(LOCKED, True, social=oauth.providers()), status_code=429)
        user, msg = await asyncio.to_thread(auth.attempt_user, ip, form.get("username", ""), form.get("password", ""))
        if user is None:
            await asyncio.sleep(1)
            return HTMLResponse(login_page(msg, True, form=form, social=oauth.providers(), next=form.get("next", "")), status_code=401)
        return _set_cookie(_go(request, form.get("next", "")), request, user)

    @app.api_route("/logout", methods=["GET", "POST"], include_in_schema=False)
    async def logout(request: Request) -> Response:
        resp = RedirectResponse("/login" if auth.enabled else "/", status_code=303)
        return _drop_cookie(resp, request, auth.cfg.cookie_name)

    @app.get("/signup", include_in_schema=False)
    async def signup_form(request: Request) -> Response:
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        return await _mark_source(HTMLResponse(signup_page(social=oauth.providers(), verify=_verify_on())), request)

    @app.post("/signup/code", include_in_schema=False)
    async def signup_code(request: Request) -> dict:
        """[인증번호 받기]: 적은 번호로 인증번호 문자를 보낸다."""
        if not auth.enabled or not _verify_on():
            raise HTTPException(404, "문자 인증을 쓰지 않습니다")
        ip = _ip(request)
        if auth.locked(ip):
            raise HTTPException(429, LOCKED)
        try:
            phone = str((await request.json()).get("phone") or "")
        except (ValueError, AttributeError):
            raise HTTPException(422, "휴대폰 번호를 적어 주세요") from None
        try:
            if pv.one_account_per_phone and await asyncio.to_thread(accounts.phone_taken, phone):
                raise HTTPException(409, accounts.TAKEN)
            return await verify.request(phone, ip)
        except (AccountError, SmsError) as e:
            raise HTTPException(422, str(e)) from None

    @app.post("/signup", include_in_schema=False)
    async def signup_submit(request: Request) -> Response:
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        ip, form = _ip(request), parse_form(await request.body())
        if auth.locked(ip):
            return HTMLResponse(signup_page(LOCKED, form, oauth.providers(), _verify_on()), status_code=429)
        try:
            if form.get("password", "") != form.get("password2", ""):
                raise AccountError("비밀번호 확인이 서로 다릅니다")
            if not form.get("agree"):
                raise AccountError("이용약관과 개인정보처리방침에 동의해 주세요")
            on = _verify_on()
            if on:                                           # 문자로 받은 인증번호가 맞아야 계정을 만든다
                await asyncio.to_thread(verify.check, form.get("phone", ""), form.get("code", ""))
            user = await asyncio.to_thread(accounts.signup, form.get("username", ""), form.get("password", ""),
                                           form.get("name", ""), form.get("phone", ""), on and pv.one_account_per_phone, _source(request))
            if on:
                await asyncio.to_thread(verify.consume, form.get("phone", ""))
        except (AccountError, SmsError) as e:
            return HTMLResponse(signup_page(str(e), form, oauth.providers(), _verify_on()), status_code=422)
        log.info("signup: user %s", user["id"])
        return _set_cookie(_go(request), request, user)     # 승인 없이 바로 로그인된다

    # ---- 간편 로그인(구글·카카오). 앱 키가 서버에 등록된 제공자만 열린다
    state_cookie = auth.cfg.cookie_name + "_oauth"
    pending_cookie = auth.cfg.cookie_name + "_social"       # 간편 로그인 첫 가입: 구글·카카오 확인은 끝났고 휴대폰 인증을 기다리는 동안만 쓴다

    def _pending_issue(provider: str, sub: str, name: str) -> str:
        body = base64.urlsafe_b64encode(json.dumps({"p": provider, "s": sub, "n": name, "exp": int(auth.clock()) + int(pv.pending_min * 60)},
                                                   ensure_ascii=False).encode()).decode()
        return f"{body}.{auth._sign('social:' + body)}"

    def _pending_parse(token: str | None) -> dict | None:
        body, _, sig = (token or "").partition(".")
        if not body or not hmac.compare_digest(sig, auth._sign("social:" + body)):
            return None
        try:
            d = json.loads(base64.urlsafe_b64decode(body.encode()))
        except ValueError:
            return None
        return d if d.get("exp", 0) > auth.clock() and d.get("p") in PROVIDERS and d.get("s") else None

    def _redirect_uri(request: Request, provider: str) -> str:
        base = oauth.public_url or f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{request.headers.get('host', '')}"
        return f"{base}/auth/{provider}/callback"

    def _social_fail(msg: str, status: int = 401) -> Response:
        resp = HTMLResponse(login_page(msg, True, social=oauth.providers()), status_code=status)
        resp.delete_cookie(state_cookie)
        if auth.site.cookie_domain:
            resp.delete_cookie(state_cookie, domain=auth.site.cookie_domain)
        return resp

    @app.get("/auth/{provider}", include_in_schema=False)
    async def social_start(provider: str, request: Request) -> Response:
        if not auth.enabled or not oauth.enabled(provider):
            raise HTTPException(404, "쓸 수 없는 로그인 방식입니다")
        state = secrets.token_urlsafe(24)                    # 돌아올 때 같은 브라우저인지 확인하는 값
        resp = RedirectResponse(oauth.authorize_url(provider, _redirect_uri(request, provider), state), status_code=303)
        resp.set_cookie(state_cookie, f"{provider}.{state}", max_age=auth.cfg.oauth_state_min * 60, httponly=True,
                        secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https", samesite="lax",
                        domain=auth.cookie_domain(host_of(request.headers)))     # 시작(이용 화면 주소)과 돌아오는 주소(www)가 달라도 읽힌다
        return resp

    @app.get("/auth/{provider}/callback", include_in_schema=False)
    async def social_callback(provider: str, request: Request, code: str = "", state: str = "") -> Response:
        if not auth.enabled or not oauth.enabled(provider):
            raise HTTPException(404, "쓸 수 없는 로그인 방식입니다")
        ip = _ip(request)
        if auth.locked(ip):
            return _social_fail(LOCKED, 429)
        want = request.cookies.get(state_cookie, "")
        if not code or not state or not hmac.compare_digest(want.encode(), f"{provider}.{state}".encode()):
            return _social_fail("간편 로그인을 끝내지 못했습니다(취소했거나 시간이 지났습니다). 다시 시도해 주세요")
        try:
            sub_id, name = await oauth.identity(provider, code, _redirect_uri(request, provider))
        except OAuthError as e:
            log.warning("social login failed: %s", provider)
            return _social_fail(str(e), 502)
        if _verify_on() and not await asyncio.to_thread(accounts.social_known, provider, sub_id):
            # 처음 온 사람: 계정을 만들기 전에 휴대폰 문자 인증을 거친다
            resp = _drop_cookie(_go(request, "/signup/phone"), request, state_cookie)
            resp.set_cookie(pending_cookie, _pending_issue(provider, sub_id, name), max_age=int(pv.pending_min * 60), httponly=True,
                            secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https", samesite="lax",
                            domain=auth.cookie_domain(host_of(request.headers)))
            return resp
        user, msg = await asyncio.to_thread(accounts.social_login, provider, sub_id, name, source=_source(request))
        if user is None:
            return _social_fail(msg, 403)
        log.info("social login: %s user %s", provider, user["id"])
        return _drop_cookie(_set_cookie(_go(request), request, user), request, state_cookie)

    @app.get("/signup/phone", include_in_schema=False)
    async def social_phone_form(request: Request) -> Response:
        d = _pending_parse(request.cookies.get(pending_cookie)) if auth.enabled and _verify_on() else None
        if d is None:
            return RedirectResponse("/login", status_code=303)
        return HTMLResponse(phone_page(PROVIDERS[d["p"]]["label"]))

    @app.post("/signup/phone", include_in_schema=False)
    async def social_phone_submit(request: Request) -> Response:
        d = _pending_parse(request.cookies.get(pending_cookie)) if auth.enabled and _verify_on() else None
        if d is None:
            return _social_fail("간편 로그인을 끝내지 못했습니다(시간이 지났습니다). 다시 시도해 주세요")
        ip, form = _ip(request), parse_form(await request.body())
        label = PROVIDERS[d["p"]]["label"]
        if auth.locked(ip):
            return HTMLResponse(phone_page(label, LOCKED, form), status_code=429)
        try:
            await asyncio.to_thread(verify.check, form.get("phone", ""), form.get("code", ""))
        except (AccountError, SmsError) as e:
            return HTMLResponse(phone_page(label, str(e), form), status_code=422)
        user, msg = await asyncio.to_thread(accounts.social_login, d["p"], d["s"], d.get("n", ""), form.get("phone", ""), pv.one_account_per_phone,
                                            _source(request))
        if user is None:
            return HTMLResponse(phone_page(label, msg, form), status_code=422)
        await asyncio.to_thread(verify.consume, form.get("phone", ""))
        log.info("social signup: %s user %s", d["p"], user["id"])
        return _drop_cookie(_set_cookie(_go(request), request, user), request, pending_cookie)

    @app.get("/find", include_in_schema=False)
    async def find_form() -> Response:
        return HTMLResponse(find_page()) if auth.enabled else RedirectResponse("/", status_code=303)

    @app.post("/find", include_in_schema=False)
    async def find_submit(request: Request) -> Response:
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        ip, form = _ip(request), parse_form(await request.body())
        if auth.locked(ip):
            return HTMLResponse(find_page(LOCKED), status_code=429)
        if form.get("what") == "id":
            ids = await asyncio.to_thread(accounts.find_ids, form.get("name", ""), form.get("phone", ""))
            auth.note(ip, bool(ids))
            if not ids:
                await asyncio.sleep(1)
                return HTMLResponse(find_page("맞는 가입 정보가 없습니다", form=form), status_code=404)
            return HTMLResponse(find_page("아이디: " + ", ".join(ids) + " (뒷부분은 가렸습니다)", ok=True))
        try:
            if form.get("password", "") != form.get("password2", ""):
                raise AccountError("새 비밀번호 확인이 서로 다릅니다")
            hit = await asyncio.to_thread(accounts.request_reset, form.get("username", ""), form.get("name", ""),
                                          form.get("phone", ""), form.get("password", ""))
        except AccountError as e:
            return HTMLResponse(find_page(str(e), form=form), status_code=422)
        auth.note(ip, hit)
        await asyncio.sleep(1)                               # 맞았는지 틀렸는지 걸린 시간으로 드러나지 않게
        return HTMLResponse(find_page("요청을 받았습니다. 가입 정보가 맞으면 관리자에게 전달되고, 승인된 뒤부터 새 비밀번호로 로그인됩니다.", ok=True))

    def me(request: Request) -> dict | None:
        return getattr(request.state, "user", None)

    def _pub(u: dict) -> dict:
        return {k: u[k] for k in ("id", "username", "name", "role")}

    @app.get("/api/me")
    async def api_me(request: Request) -> dict:
        u = me(request)
        bill = await asyncio.to_thread(billing.view, u) if billing is not None and u else None
        return {"accounts": accounts is not None, "user": _pub(u) if u else None, "billing": bill, "paper": _paper_open(request), "club": club is not None,
                "diary": diary is not None,
                "journal": _journal_open(request), "trade": _trade_open(request)}

    DOC_CACHE = {"Cache-Control": "public, max-age=300"}

    @app.get("/terms", include_in_schema=False)
    async def terms() -> Response:
        return HTMLResponse(pages.terms_page(company, bill_cfg, landing.SITE.home_url), headers=DOC_CACHE)

    @app.get("/privacy", include_in_schema=False)
    async def privacy() -> Response:
        return HTMLResponse(pages.privacy_page(company, landing.SITE.home_url), headers=DOC_CACHE)

    @app.get("/refund", include_in_schema=False)
    async def refund_policy() -> Response:
        return HTMLResponse(pages.refund_page(company, bill_cfg, landing.SITE.home_url), headers=DOC_CACHE)

    def need_billing(request: Request) -> tuple[Billing, dict]:
        u = me(request)
        if billing is None or not u:
            raise HTTPException(404, "이용권 기능이 꺼져 있습니다")
        return billing, u

    @app.get("/subscribe", include_in_schema=False)
    async def subscribe(request: Request) -> Response:
        if billing is None or not me(request):
            return RedirectResponse("/", status_code=303)
        return HTMLResponse(pages.subscribe_page(), headers={"Cache-Control": "private, no-cache"})

    @app.get("/api/billing")
    async def billing_view(request: Request) -> dict:
        b, u = need_billing(request)
        return {"billing": await asyncio.to_thread(b.view, u), "ledger": await asyncio.to_thread(b.ledger, u["id"])}

    @app.post("/api/billing/order")
    async def billing_order(body: BillingOrder, request: Request) -> dict:
        b, u = need_billing(request)
        try:
            return await asyncio.to_thread(b.order, u, body.product, body.method, body.mobile)
        except BillingError as e:
            raise HTTPException(422, str(e)) from None

    @app.post("/api/billing/check")
    async def billing_check(body: BillingCheck, request: Request) -> dict:
        b, u = need_billing(request)
        return {"state": await asyncio.to_thread(b.confirm, body.orderNo, u["id"])}

    @app.post("/api/billing/refund")
    async def billing_refund(request: Request) -> dict:
        """쓰지 않은 유료 충전금 환불 요청 → 담당자 메일(결제 서버 경유)과 대표 관리자 휴대폰 알림."""
        b, u = need_billing(request)
        try:
            r = await asyncio.to_thread(b.request_refund, u, u.get("name", ""))
        except BillingError as e:
            raise HTTPException(422, str(e)) from None
        log.info("billing: refund requested %s %s", r["req_no"], r["amount"])
        if push.ready:                                     # 대표 관리자 휴대폰으로 바로 알린다(회원 이름·아이디·요청 번호는 싣지 않는다)
            days = b.c.refund_business_days
            threading.Thread(target=push.send, args=({"title": "충전금 환불 요청이 들어왔습니다",
                                                       "body": f"돌려줄 금액 {r['net']:,}원. {days}영업일 안에 처리해 주세요", "url": "/admin#req", "tag": "refund-request"},),
                             kwargs={"owner": 0}, daemon=True).start()
        return {**r, "billing": await asyncio.to_thread(b.view, u), "ledger": await asyncio.to_thread(b.ledger, u["id"])}

    @app.post("/api/billing/notify", include_in_schema=False)
    async def billing_notify(body: BillingCheck) -> dict:
        """결제 서버가 "이 주문이 끝났다"고 알린다. 이 말을 믿지 않고 결제 서버에 직접 물어 본 뒤에만 지급한다(누가 불러도 같다)."""
        if billing is None:
            raise HTTPException(404, "이용권 기능이 꺼져 있습니다")
        state = await asyncio.to_thread(billing.confirm, body.orderNo)
        if state == "paid":
            log.info("billing: paid %s", body.orderNo)
        return {"ok": state == "paid"}

    @app.post("/api/me/password")
    async def api_me_password(body: PasswordChange, request: Request) -> Response:
        u = me(request)
        if not u:
            raise HTTPException(404, "계정 기능이 꺼져 있습니다")
        try:
            u = await asyncio.to_thread(accounts.change_password, u["id"], body.old, body.new)
        except AccountError as e:
            raise HTTPException(422, str(e)) from None
        return _set_cookie(Response('{"ok":true}', media_type="application/json"), request, u)     # 이 기기만 로그인 유지

    def need_accounts() -> Accounts:
        if accounts is None:
            raise HTTPException(404, "계정 기능이 꺼져 있습니다(로그인 잠금이 켜진 서버에서만 씁니다)")
        return accounts

    @app.get("/admin", include_in_schema=False)
    async def admin_page() -> Response:
        need_accounts()
        return FileResponse(STATIC / "admin.html", headers={"Cache-Control": "private, no-cache"})

    def admin_view() -> dict:
        users = need_accounts().list()
        primary = accounts.primary_admin_id()
        for u in users:
            u["has_key"] = advisor.has_key(None if u["id"] == primary else f"u{u['id']}")
            if billing is not None and u["role"] != "admin":
                u["billing"] = billing.peek(u["id"])
        names = {u["id"]: (u["name"], u["username"]) for u in users}
        who = lambda r: r | {"name": names.get(r["user_id"], ("?", "?"))[0], "username": names.get(r["user_id"], ("?", "?"))[1]}
        refunds = [who(r) | {"fee": billing.c.refund_fee_won} for r in billing.refunds()] if billing is not None else []
        memos = ops.latest_notes()
        for u in users:
            u["memo"] = memos.get(u["id"])
        out = {"users": users, "resets": accounts.resets(), "billing": billing is not None, "refunds": refunds,
               "logins": accounts.logins(), "app_url": auth.site.app_url.rstrip("/"), "now": int(time.time() * 1000),
               "sources": None if sources is None else {"days": src_cfg.report_days, "visits": sources.visits(), "names": sources.names(),
                                                        "link": f"https://{site_cfg.home_hosts[0]}/?utm_source=" if site_cfg.home_hosts else ""},
               "notices": ops.notices(live_only=False), "push_ready": bool(push.ready), "notice_max_days": adm_cfg.notice_max_days}
        if billing is not None:                              # 대시보드: 결제·이용 기간·충전금·AI 이용 집계
            ov = billing.overview()
            for u in users:
                if u["role"] != "admin":
                    u["stats"] = ov["per_user"].get(u["id"], {"paid_won": 0, "paid_n": 0, "passes": 0, "ai_n": 0, "ai_won": 0, "refund_won": 0})
                    if u.get("billing"):
                        u["billing"]["days_left"] = ov["accounts"][u["id"]]["days_left"]
                        u["billing"]["notified"] = ov["accounts"][u["id"]]["notified"]
                        u["plan"] = ("pass" if u["stats"]["passes"] else "trial") if u["billing"]["active"] else "expired"
                    else:
                        u["plan"] = "new"                    # 가입만 하고 아직 들어오지 않음(무료 기간 시작 전)
            out |= {"now": ov["now"], "sums": ov["sums"], "pay_series": ov["series"], "ai": ov["ai"], "credit_total": ov["credit_total"],
                    "refund_pending": ov["refund_pending"], "paid": [who(p) for p in ov["paid"]], "stuck": [who(p) for p in ov["stuck"]],
                    "expiring_days": ov["expiring_days"], "stuck_min": ov["stuck_min"], "paid_total": ov["paid_total"],
                    "expiry_push": bill_cfg.expiry_push, "expiry_push_days": bill_cfg.expiry_push_days}
        return out

    def expiry_notify(force: bool = False) -> dict:
        """이용 기간이 곧 끝나는 회원의 기기로 알림을 보낸다(기한마다 한 번, force 면 다시). 휴대폰 알림을 켜지 않은 회원에게는 가지 않는다."""
        out = {"targets": 0, "sent": 0}
        if billing is None:
            return out
        live = {u["id"] for u in accounts.list() if u["role"] != "admin" and u["status"] == "active"}
        for a in billing.expiring(force):
            if a["user_id"] not in live:
                continue
            h = max(1, a["left_ms"] // 3_600_000)
            left = f"{h // 24}일 {h % 24}시간" if h >= 24 else f"{h}시간"
            r = push.send({"title": "코인인베스트 · 이용 기간이 곧 끝납니다", "url": "/subscribe", "tag": "billing:expiry",
                           "body": f"이용 기간이 약 {left} 남았습니다. 이어서 쓰려면 [이용권·충전]에서 이용권을 결제해 주세요."}, owner=a["user_id"])
            billing.mark_notified(a["user_id"], a["until_ms"])
            out["targets"] += 1
            out["sent"] += r["sent"]
        return out

    def level_check(now: int | None = None) -> int:
        """가격 도달 알림을 한 번 확인하고, 닿은 것을 그 회원의 기기로 보낸다. 닿은 건수를 돌려준다."""
        bars, spans = {}, {}
        for sym, st in list(agent.state.symbols.items()):
            if (span := st.take_span()) is not None:
                spans[sym] = span
            done = dict(st.confirmed_60)
            if done:
                last = max(done)
                bars[sym] = (last + H1 + agent.clock_offset_ms, done[last].close)
        fired = levels.check(agent.rows, bars, now, spans)
        for a in fired:
            hm = datetime.fromtimestamp(a["done_ms"] / 1000, KST).strftime("%H:%M")
            r = push.send(level_payload(a, hm), kind="level", owner=a["uid"])
            log.info("price alert: uid %s %s %s @ %s %s", a["uid"], a["symbol"], a["side"], a["done_price"], r)
        return len(fired)
    app.state.level_check = level_check

    async def level_loop() -> None:
        while True:
            await asyncio.sleep(lv_cfg.check_sec)
            try:
                await asyncio.to_thread(level_check)
            except Exception:
                log.exception("price alert check failed")

    async def calendar_loop() -> None:                     # 캘린더에 실을 뉴스 제목을 주기적으로 모은다
        while True:
            try:
                await asyncio.to_thread(calendar.refresh)
            except Exception:
                log.exception("calendar refresh failed")
            await asyncio.sleep(cal_cfg.refresh_min * 60)

    async def expiry_loop() -> None:
        while True:
            await asyncio.sleep(bill_cfg.expiry_check_min * 60)
            if billing is None or not bill_cfg.expiry_push:
                continue
            try:
                r = await asyncio.to_thread(expiry_notify)
                if r["targets"]:
                    log.info("billing: expiry notice targets %s sent %s", r["targets"], r["sent"])
            except Exception:
                log.exception("expiry loop failed")

    def _csv(name: str, rows: list[list]) -> Response:
        """엑셀에서 바로 열리는 CSV(UTF-8 BOM). 수식으로 읽힐 수 있는 글자로 시작하는 칸은 앞에 ' 를 붙인다."""
        buf = io.StringIO()
        w = csv.writer(buf)
        for r in rows:
            w.writerow([("'" + c) if isinstance(c, str) and c[:1] in ("=", "+", "-", "@", "\t", "\r") else c for c in r])
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    @app.get("/api/admin/export/{what}.csv")
    async def admin_export(what: str) -> Response:
        """회원 목록·결제 내역 내려받기(2026-12-20 지시). 관리자만."""
        kst = lambda ms: "" if not ms else datetime.fromtimestamp(ms / 1000, timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")
        d = await asyncio.to_thread(admin_view)
        day = kst(d["now"])[:10]
        if what == "users":
            plan = {"pass": "이용권", "trial": "무료 체험", "expired": "만료", "new": "가입만 함"}
            rows = [["회원번호", "아이디", "이름", "구분", "상태", "가입 일시", "가입 방법", "이용 상태", "이용 기한", "남은 일수", "충전금(원)",
                     "누적 결제(원)", "결제 건수", "취소·환불(원)", "AI 이용(회)", "AI 차감(원)", "마지막 접속", "마지막 로그인", "최근 메모"]]
            for u in d["users"]:
                b, s = u.get("billing") or {}, u.get("stats") or {}
                rows.append([u["id"], u["username"], u["name"], "관리자" if u["role"] == "admin" else "회원", u["status_name"], kst(u["created_ms"]),
                             {"google": "구글", "kakao": "카카오"}.get(u.get("via"), "아이디"), plan.get(u.get("plan"), ""), kst(b.get("until_ms")),
                             b.get("days_left", "") if b.get("active") else "", b.get("credit_won", ""), s.get("paid_won", ""), s.get("paid_n", ""),
                             s.get("refund_won", ""), s.get("ai_n", ""), s.get("ai_won", ""), kst(u.get("last_seen_ms")), kst(u.get("last_login_ms")),
                             (u.get("memo") or {}).get("text", "")])
            return _csv(f"coininvest-members-{day}.csv", rows)
        if what == "payments" and billing is not None:
            names = {u["id"]: (u["username"], u["name"]) for u in d["users"]}
            ov = await asyncio.to_thread(billing.overview, 14, None)
            rows = [["결제 일시", "주문번호", "아이디", "이름", "상품", "구분", "결제 금액(원)", "취소·환불(원)", "순금액(원)"]]
            for p in ov["paid"]:
                un, nm = names.get(p["user_id"], ("?", "?"))
                rows.append([kst(p["paid_ms"]), p["order_no"], un, nm, p["product"], "이용권" if p["kind"] == "pass" else "AI 충전", p["amount"],
                             p["refunded_won"], p["amount"] - p["refunded_won"]])
            return _csv(f"coininvest-payments-{day}.csv", rows)
        raise HTTPException(404, f"없는 자료: {what}")

    @app.get("/api/notices")
    async def notices_live() -> dict:
        """이용 화면 위에 띄우는 공지(로그인한 회원 누구나, 이용 기간이 끝난 회원도)."""
        return {"notices": await asyncio.to_thread(ops.notices) if ops is not None else []}

    @app.post("/api/admin/notices")
    async def admin_notice_add(body: NoticeIn, request: Request) -> dict:
        need_accounts()
        if body.days > adm_cfg.notice_max_days:
            raise HTTPException(422, f"공지 기간은 {adm_cfg.notice_max_days:g}일까지입니다(0 = 내릴 때까지)")
        try:
            n = await asyncio.to_thread(ops.add_notice, body.title, body.body, body.days, (me(request) or {}).get("id"))
        except OpsError as e:
            raise HTTPException(422, str(e)) from None
        pushed = None
        if body.push and push.ready:                       # 휴대폰 알림을 켠 모든 회원 기기로도 보낸다
            pushed = await asyncio.to_thread(push.send, {"title": f"코인인베스트 공지 · {n['title']}", "body": n["body"] or n["title"], "url": "/",
                                                         "tag": f"notice:{n['id']}"}, False, None, None, True)
        log.info("admin: notice %s pushed %s", n["id"], pushed)
        return {"pushed": pushed} | await asyncio.to_thread(admin_view)

    @app.post("/api/admin/notices/{nid}/end")
    async def admin_notice_end(nid: int) -> dict:
        need_accounts()
        try:
            await asyncio.to_thread(ops.end_notice, nid)
        except OpsError as e:
            raise HTTPException(422, str(e)) from None
        return await asyncio.to_thread(admin_view)

    @app.post("/api/admin/users/{uid}/notes")
    async def admin_user_note(uid: int, body: NoteIn, request: Request) -> dict:
        if need_accounts().get(uid) is None:
            raise HTTPException(404, f"없는 회원: {uid}")
        try:
            await asyncio.to_thread(ops.add_note, uid, body.text, (me(request) or {}).get("id"))
        except OpsError as e:
            raise HTTPException(422, str(e)) from None
        return await asyncio.to_thread(_history, uid)

    def _history(uid: int) -> dict:
        h = billing.history(uid) if billing is not None else {"ledger": [], "orders": []}
        return h | {"notes": ops.notes(uid)}

    @app.post("/api/admin/orders/{order_no}/refund")
    async def admin_order_refund(order_no: str, body: OrderRefund, request: Request) -> dict:
        """결제 서버에서 취소(환불)한 금액을 적는다 → 매출 집계에서 빠진다. 기간·충전금은 바꾸지 않는다."""
        if billing is None:
            raise HTTPException(404, "이용권 기능이 꺼져 있습니다")
        try:
            await asyncio.to_thread(billing.set_order_refund, order_no, body.won)
        except BillingError as e:
            raise HTTPException(422, str(e)) from None
        log.info("admin: order refund mark %s %s by %s", order_no, body.won, (me(request) or {}).get("id"))
        return await asyncio.to_thread(admin_view)

    BULK_TARGETS = {"all": "이용 중이거나 만료된 회원 모두", "pass": "이용권 회원", "trial": "무료 체험 회원", "expired": "만료된 회원", "soon": "만료 임박 회원"}

    @app.post("/api/admin/billing/bulk")
    async def admin_bulk(body: BulkGrant, request: Request) -> dict:
        """여러 회원에게 한꺼번에 기간·충전금 지급(보상·이벤트). 정지 회원과 아직 한 번도 들어오지 않은 회원은 뺀다."""
        if billing is None:
            raise HTTPException(404, "이용권 기능이 꺼져 있습니다")
        if body.target not in BULK_TARGETS:
            raise HTTPException(422, f"대상은 {' | '.join(BULK_TARGETS)} 중 하나")
        d = await asyncio.to_thread(admin_view)
        soon = lambda u: u["billing"]["active"] and u["billing"]["days_left"] <= d["expiring_days"]
        ids = [u["id"] for u in d["users"] if u["role"] != "admin" and u["status"] == "active" and u.get("billing")
               and (body.target == "all" or (soon(u) if body.target == "soon" else u.get("plan") == body.target))]
        try:
            r = await asyncio.to_thread(billing.bulk_adjust, ids, body.days, body.won, body.reason)
        except BillingError as e:
            raise HTTPException(422, str(e)) from None
        log.info("admin: bulk grant %s n=%s days %s won %s by %s", body.target, r["done"], body.days, body.won, (me(request) or {}).get("id"))
        return {"bulk": r} | await asyncio.to_thread(admin_view)

    @app.post("/api/admin/billing/expiry-notify")
    async def admin_expiry_notify(request: Request) -> dict:
        """만료 임박 회원(expiring_days 안)에게 지금 알림을 보낸다."""
        if billing is None:
            raise HTTPException(404, "이용권 기능이 꺼져 있습니다")
        r = await asyncio.to_thread(expiry_notify, True)
        log.info("admin: expiry notify targets %s sent %s by %s", r["targets"], r["sent"], (me(request) or {}).get("id"))
        return {"notified": r} | await asyncio.to_thread(admin_view)

    @app.get("/api/admin/users/{uid}/history")
    async def admin_user_history(uid: int) -> dict:
        if need_accounts().get(uid) is None:
            raise HTTPException(404, f"없는 회원: {uid}")
        return await asyncio.to_thread(_history, uid)

    @app.post("/api/admin/orders/{order_no}/check")
    async def admin_order_check(order_no: str, request: Request) -> dict:
        """끝나지 않은 주문을 결제 서버에 다시 물어본다. 승인돼 있으면 그때 지급한다(한 번만)."""
        if billing is None:
            raise HTTPException(404, "이용권 기능이 꺼져 있습니다")
        state = await asyncio.to_thread(billing.confirm, order_no)
        log.info("admin: order check %s -> %s by %s", order_no, state, (me(request) or {}).get("id"))
        return {"state": state} | await asyncio.to_thread(admin_view)

    @app.post("/api/admin/refunds/{req_no}/{action}")
    async def admin_refund(req_no: str, action: str, request: Request) -> dict:
        if billing is None:
            raise HTTPException(404, "이용권 기능이 꺼져 있습니다")
        if action not in ("done", "reject"):
            raise HTTPException(422, f"할 수 없는 처리: {action}")
        try:
            await asyncio.to_thread(billing.decide_refund, req_no, action == "done")
        except BillingError as e:
            raise HTTPException(422, str(e)) from None
        log.info("admin: refund %s %s by %s", req_no, action, (me(request) or {}).get("id"))
        return await asyncio.to_thread(admin_view)

    @app.post("/api/admin/users/{uid}/billing")
    async def admin_user_billing(uid: int, body: BillingAdjust, request: Request) -> dict:
        if billing is None:
            raise HTTPException(404, "이용권 기능이 꺼져 있습니다")
        if need_accounts().get(uid) is None:
            raise HTTPException(404, f"없는 회원: {uid}")
        try:
            await asyncio.to_thread(billing.adjust, uid, body.days, body.won)
        except BillingError as e:
            raise HTTPException(422, str(e)) from None
        log.info("admin: billing user %s days %s won %s by %s", uid, body.days, body.won, (me(request) or {}).get("id"))
        return await asyncio.to_thread(admin_view)

    @app.get("/api/admin/users")
    async def admin_users() -> dict:
        return await asyncio.to_thread(admin_view)

    @app.post("/api/admin/users/{uid}/{action}")
    async def admin_user_action(uid: int, action: str, request: Request) -> dict:
        try:
            await asyncio.to_thread(need_accounts().decide, uid, action, (me(request) or {}).get("id"))
        except KeyError:
            raise HTTPException(404, f"없는 회원: {uid}") from None
        except AccountError as e:
            raise HTTPException(422, str(e)) from None
        log.info("admin: user %s %s", uid, action)
        return await asyncio.to_thread(admin_view)

    @app.post("/api/admin/resets/{rid}/{action}")
    async def admin_reset_action(rid: int, action: str) -> dict:
        if action not in ("approve", "reject"):
            raise HTTPException(422, f"할 수 없는 처리: {action}")
        try:
            await asyncio.to_thread(need_accounts().decide_reset, rid, action == "approve")
        except KeyError:
            raise HTTPException(404, f"없는 요청: {rid}") from None
        except AccountError as e:
            raise HTTPException(422, str(e)) from None
        log.info("admin: password reset %s %s", rid, action)
        return await asyncio.to_thread(admin_view)

    def snapshot() -> dict:
        return {"rows": list(agent.rows.values()), "status": agent.status(), "events": agent.events.recent(200),
                "labels": labels, "rules": agent.live.rules.model_dump(),
                "watch_groups": [{"key": k, "name": n, "desc": d, "items": i} for k, n, d, i in WATCH_GROUPS],
                "conditions": [{"id": c.id, "name": c.name, "desc": c.desc} for c in agent.conds.items()],
                "alerts": agent.live.alerts.model_dump(), "watch": list(agent.watch_view.values()),
                "watch_cfg": agent.live.watch.model_dump(),
                "chart": {"intervals": sorted(chart_cfg.intervals, key=chart_cfg.intervals.get), "default_interval": chart_cfg.default_interval,
                          "default_limit": chart_cfg.default_limit, "refresh_sec": chart_cfg.refresh_sec,
                          "analysis_refresh_sec": agent.live.analysis.refresh_sec}}

    showcase = Showcase(events_db)                   # 소개 화면 숫자(운영 기록에서 읽고 5분 기억)
    front_chart = ChartFeed(klines.get, agent.live.advice.btc_symbol)      # 소개 화면 차트(실제 일봉, 10분 기억)

    @app.get("/", response_model=None)
    async def index(request: Request):
        if request.scope.get("state", {}).get("guest"):      # 로그인 전이거나 홈페이지 주소이면 서비스 소개
            return await _landing(request, await asyncio.to_thread(front_chart.snapshot))
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "private, no-cache"})

    async def _landing(request: Request, chart: dict | None) -> Response:
        token = request.cookies.get(auth.cfg.cookie_name)
        user = auth.user(token) if auth.enabled and auth.accounts is not None else None
        signed = user is not None or bool(auth.enabled and auth.accounts is None and auth.valid(token))
        resp = HTMLResponse(landing.landing_page(showcase.snapshot(), company, bill_cfg, logged_in=signed,
                                                 app=auth.app_prefix(host_of(request.headers)), ai_model=agent.live.advice.model, chart=chart, nav=_club_nav()),
                            headers={"Cache-Control": "no-cache"})
        if user is not None and auth.cookie_domain(host_of(request.headers)):
            _set_cookie(resp, request, user)                 # 주소를 나누기 전에 로그인한 사람도 이용 화면 주소에서 다시 로그인하지 않게
        return await _mark_source(resp, request, signed)

    @app.get("/intro", include_in_schema=False)
    async def intro(request: Request) -> Response:
        return await _landing(request, await asyncio.to_thread(front_chart.snapshot))

    @app.get("/learn", include_in_schema=False)
    async def learn(request: Request) -> Response:
        user = auth.user(request.cookies.get(auth.cfg.cookie_name)) if auth.enabled and auth.accounts is not None else None
        talk = await asyncio.to_thread(_talk, user) if club is not None else None
        return await _mark_source(HTMLResponse(landing.learn_page(company, bill_cfg, logged_in=user is not None, app=auth.app_prefix(host_of(request.headers)),
                                                                  talk=talk, nav=_club_nav()), headers={"Cache-Control": "no-cache"}), request, user is not None)

    @app.get("/guide", include_in_schema=False)
    async def guide(request: Request) -> Response:
        user = auth.user(request.cookies.get(auth.cfg.cookie_name)) if auth.enabled and auth.accounts is not None else None
        return await _mark_source(HTMLResponse(landing.guide_page(company, bill_cfg, logged_in=user is not None, app=auth.app_prefix(host_of(request.headers)),
                                                                  ai_model=agent.live.advice.model, note_chars=acfg.note_chars, nav=_club_nav()),
                                               headers={"Cache-Control": "no-cache"}), request, user is not None)

    @app.get("/quiz", include_in_schema=False)
    async def quiz(request: Request) -> Response:
        if quiz_scores is None:
            return RedirectResponse("/learn", status_code=303)
        user = auth.user(request.cookies.get(auth.cfg.cookie_name)) if auth.enabled and auth.accounts is not None else None
        return await _mark_source(HTMLResponse(landing.quiz_page(company, bill_cfg, logged_in=user is not None, app=auth.app_prefix(host_of(request.headers)), nav=_club_nav()),
                                               headers={"Cache-Control": "no-cache"}), request, user is not None)

    @app.post("/api/quiz", include_in_schema=False)
    async def quiz_score(body: QuizIn, request: Request) -> dict:
        if quiz_scores is None:
            raise HTTPException(404, "퀴즈가 꺼져 있습니다")
        return await asyncio.to_thread(quiz_scores.add, body.score, _ip(request), body.count)

    @app.get("/learn/{sid}", include_in_schema=False)
    async def learn_one(sid: str, request: Request) -> Response:
        if sid not in story_ids:
            return RedirectResponse("/learn", status_code=303)
        user = auth.user(request.cookies.get(auth.cfg.cookie_name)) if auth.enabled and auth.accounts is not None else None
        talk = await asyncio.to_thread(_talk, user) if club is not None else None
        return await _mark_source(HTMLResponse(landing.learn_page(company, bill_cfg, logged_in=user is not None, app=auth.app_prefix(host_of(request.headers)),
                                                                  talk=talk, nav=_club_nav(), only=sid), headers={"Cache-Control": "no-cache"}), request, user is not None)

    @app.get("/about", include_in_schema=False)
    async def about(request: Request) -> Response:
        return await _mark_source(HTMLResponse(landing.about_page(company, nav=_club_nav()), headers={"Cache-Control": "no-cache"}), request)

    @app.get("/robots.txt", include_in_schema=False)
    async def robots() -> Response:
        return Response(landing.robots_txt(), media_type="text/plain; charset=utf-8", headers=DOC_CACHE)

    @app.get("/sitemap.xml", include_in_schema=False)
    async def sitemap() -> Response:
        return Response(landing.sitemap_xml(records=_club_nav()), media_type="application/xml; charset=utf-8", headers=DOC_CACHE)

    # ---- 커뮤니티 1단계: 별명 · 기법 이야기 댓글 · 기록 인증 · 신고 (§9.40) -------------------
    story_ids = {s["id"] for s in STORIES}

    def need_club() -> Club:
        if club is None:
            raise HTTPException(404, "커뮤니티가 꺼져 있습니다")
        return club

    async def _club(fn, *args):
        try:
            return await asyncio.to_thread(fn, *args)
        except ClubError as e:
            raise HTTPException(422, str(e)) from None

    def _club_nav() -> bool:
        """끝난 기록이 어느 정도 모인 뒤에만 홈페이지 위쪽에 '회원 기록'을 건다(빈 화면으로 보내지 않게)."""
        return club is not None and club.finished() >= club_cfg.records_nav_min

    def _talk(user: dict | None) -> dict:
        uid = user["uid"] if user else None
        return {"nick": club.nick(uid) if user else None, "chars": club_cfg.comment_chars, "nick_max": club_cfg.nick_max,
                "by": {i: club.comments(i, uid) for i in story_ids}}

    def _set_nick(request: Request, nick: str) -> str:
        u = me(request) or {}
        return club.set_nick(actor.uid(), nick, (u.get("username") or "", u.get("name") or ""))

    def _record_symbol(raw: str) -> str:
        sym = (raw or "").strip().upper()
        sym = sym if sym in agent.rows else f"{sym}USDT"
        if sym not in agent.rows:
            raise ClubError("종목을 찾을 수 없습니다. 목록에서 골라 주세요")
        return sym

    @app.get("/records", include_in_schema=False)
    async def records_page(request: Request) -> HTMLResponse:
        c = need_club()
        user = auth.user(request.cookies.get(auth.cfg.cookie_name)) if auth.enabled else None
        await asyncio.to_thread(c.sweep, _paper_prices)
        rows = await asyncio.to_thread(c.records, user["uid"] if user else None)
        return await _mark_source(HTMLResponse(landing.records_page(rows, company, bill_cfg, club_cfg.record_max_days, logged_in=user is not None,
                                                                    app=auth.app_prefix(host_of(request.headers))), headers={"Cache-Control": "no-cache"}), request, user is not None)

    @app.get("/api/club/board")
    async def club_board() -> dict:
        c, uid = need_club(), actor.uid()
        await asyncio.to_thread(c.sweep, _paper_prices)
        names = {s["id"]: s["name"] for s in STORIES}
        talk = [x | {"story_name": names.get(x["story"], "")} for x in await asyncio.to_thread(c.comments, None, uid)]
        return {"me": await asyncio.to_thread(c.mine, uid, _paper_prices), "records": await asyncio.to_thread(c.records, uid), "comments": talk,
                "limits": {k: getattr(club_cfg, k) for k in ("max_open", "record_max_days", "note_chars", "nick_max")}}

    @app.post("/api/club/nick")
    async def club_nick(body: NickIn, request: Request) -> dict:
        need_club()
        return {"nick": await _club(_set_nick, request, body.nick)}

    def _comment_html(story: str) -> dict:
        return {"html": landing.comment_list(club.comments(story, actor.uid()))}

    @app.post("/api/club/comments")
    async def club_comment(body: CommentIn, request: Request) -> dict:
        c = need_club()
        if body.story not in story_ids:
            raise HTTPException(404, "없는 이야기입니다")
        if body.nick and await asyncio.to_thread(c.nick, actor.uid()) is None:       # 첫 댓글이면 별명을 같이 받는다
            await _club(_set_nick, request, body.nick)
        await _club(c.add_comment, actor.uid(), body.story, body.text)
        return await asyncio.to_thread(_comment_html, body.story)

    @app.post("/api/club/comments/{cid}/delete")
    async def club_comment_delete(cid: int) -> dict:
        story = await _club(need_club().delete_comment, actor.uid(), cid)
        return await asyncio.to_thread(_comment_html, story)

    @app.post("/api/club/report")
    async def club_report(body: ReportIn) -> dict:
        hidden = await _club(need_club().report, actor.uid(), body.kind, body.id, body.reason)
        if push.ready:                                     # 관리자 휴대폰으로 알린다(글 내용은 싣지 않는다)
            threading.Thread(target=push.send, args=({"title": "커뮤니티 신고가 들어왔습니다", "body": "신고가 쌓여 가려졌습니다" if hidden else "관리자 화면에서 확인해 주세요",
                                                       "url": "/admin#club", "tag": "club-report"},), kwargs={"owner": 0}, daemon=True).start()
        return {"hidden": hidden}

    @app.post("/api/club/records")
    async def club_record_start(body: RecordIn) -> dict:
        c, sym = need_club(), await _club(_record_symbol, body.symbol)
        await _club(c.start, actor.uid(), sym, body.side, body.why, _paper_prices([sym]).get(sym))
        return await club_board()

    @app.post("/api/club/records/{rid}/finish")
    async def club_record_finish(rid: int, body: RecordEnd) -> dict:
        c = need_club()
        sym = await _club(c.open_symbol, actor.uid(), rid)
        await _club(c.finish, actor.uid(), rid, body.after, _paper_prices([sym]).get(sym))
        return await club_board()

    # ---- 복기노트: 투자원칙 · 매매 느낌 · 복기. 본인 것만 읽고 쓴다 (§9.41) -------------------
    async def _diary(fn: str | None = None, *args) -> dict:
        """한 가지를 하고 바뀐 노트 전체를 돌려준다."""
        if diary is None:
            raise HTTPException(404, "복기노트가 꺼져 있습니다")
        uid = actor.uid()
        try:
            if fn:
                await asyncio.to_thread(getattr(diary, fn), uid, *args)
            return await asyncio.to_thread(diary.view, uid, _paper_prices)
        except DiaryError as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/api/diary")
    async def diary_view() -> dict:
        return await _diary()

    @app.post("/api/diary/rules")
    async def diary_rule(body: DiaryRule) -> dict:
        return await _diary("add_rule", body.text)

    @app.delete("/api/diary/rules/{rid}")
    async def diary_rule_drop(rid: int) -> dict:
        return await _diary("drop_rule", rid)

    @app.post("/api/diary/entries")
    async def diary_start(body: DiaryStart) -> dict:
        sym = body.symbol.strip().upper()
        sym = f"{sym}USDT" if f"{sym}USDT" in agent.rows else sym          # 레이더에 없는 종목도 적을 수 있다(시세만 안 붙는다)
        return await _diary("start", sym, body.side, body.entry, body.entry_ms, body.why, body.mood, body.feel)

    @app.post("/api/diary/entries/{eid}/feels")
    async def diary_feel(eid: int, body: DiaryFeel) -> dict:
        return await _diary("feel", eid, body.mood, body.text)

    @app.post("/api/diary/entries/{eid}/finish")
    async def diary_finish(eid: int, body: DiaryFinish) -> dict:
        return await _diary("finish", eid, body.exit, body.exit_ms, body.mood, body.feel)

    @app.post("/api/diary/entries/{eid}/reopen")
    async def diary_reopen(eid: int) -> dict:
        return await _diary("reopen", eid)

    @app.put("/api/diary/entries/{eid}/review")
    async def diary_review(eid: int, body: DiaryReview) -> dict:
        return await _diary("review", eid, body.good, body.bad, body.next, body.checks)

    @app.delete("/api/diary/entries/{eid}")
    async def diary_delete(eid: int) -> dict:
        return await _diary("delete", eid)

    def _club_admin() -> dict:
        who = {u["uid"]: u for u in ({"uid": 0 if x["id"] == accounts.primary_admin_id() else x["id"], "username": x["username"], "name": x["name"]} for x in accounts.list())}
        names = {s["id"]: s["name"] for s in STORIES}
        return {"items": [r | {"username": who.get(r["uid"], {}).get("username", "?"), "name": who.get(r["uid"], {}).get("name", "?"),
                               "story_name": names.get(r.get("story"), "")} for r in need_club().admin_list()], "hide_at": club_cfg.report_hide}

    @app.get("/api/admin/club")
    async def admin_club() -> dict:
        return await asyncio.to_thread(_club_admin)

    @app.post("/api/admin/club/{kind}/{target}/{what}")
    async def admin_club_state(kind: str, target: int, what: str) -> dict:
        if what not in ("hide", "show"):
            raise HTTPException(404, f"없는 처리: {what}")
        await _club(need_club().set_state, kind, target, what == "show")
        return await asyncio.to_thread(_club_admin)

    @app.get("/api/ta/stories")
    async def ta_stories() -> dict:
        return {"stories": STORIES}

    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def manifest() -> FileResponse:
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker() -> FileResponse:      # 사이트 전체를 맡으려면 최상위 경로에서 내려야 한다
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/static/{path:path}", include_in_schema=False)
    async def static_file(path: str) -> FileResponse:
        f = (STATIC / path).resolve()
        if not f.is_relative_to(STATIC.resolve()) or not f.is_file():
            raise HTTPException(404, "없는 파일")
        # private: 터널 앞단(Cloudflare)이 로그인 뒤의 파일을 공용 캐시에 두지 않게 한다
        cache = "private, max-age=86400" if "vendor" in f.parts else "private, no-cache"
        return FileResponse(f, headers={"Cache-Control": cache})

    @app.get("/api/klines")
    async def api_klines(symbol: str, interval: str = chart_cfg.default_interval, limit: int | None = None) -> dict:
        symbol = symbol.upper()
        if symbol not in agent.symbols:
            raise HTTPException(404, f"감시 대상이 아닌 종목: {symbol}")
        if interval not in chart_cfg.intervals:
            raise HTTPException(422, f"지원하지 않는 주기: {interval} (가능: {', '.join(chart_cfg.intervals)})")
        if limit is not None and limit < 1:
            raise HTTPException(422, "limit 은 1 이상")
        return await asyncio.to_thread(klines.get, symbol, interval, limit)

    def _analysis(symbol: str) -> dict:
        k = klines.get(symbol, "60", agent.live.analysis.bars)
        since = k["bars"][0][0] if k["bars"] else 0
        return analyze(k, klines.oi_map(symbol, since), agent.rows.get(symbol), agent.cfg.research.ta, agent.live.analysis)

    @app.get("/api/symbol/{symbol}/analysis")
    async def symbol_analysis(symbol: str) -> dict:
        symbol = symbol.upper()
        if symbol not in agent.symbols:
            raise HTTPException(404, f"감시 대상이 아닌 종목: {symbol}")
        return await asyncio.to_thread(_analysis, symbol)

    def _frames(symbol: str) -> list[dict]:
        out = []
        for iv in agent.live.analysis.frames:
            try:
                out.append(frame(klines.get(symbol, iv, agent.live.analysis.frame_bars), agent.cfg.research.ta, agent.live.analysis))
            except Exception as e:                     # 한 주기가 실패해도 나머지는 보여 주고, 실패는 숨기지 않는다
                out.append({"interval": iv, "bars": 0, "cells": {}, "error": f"불러오지 못했습니다({type(e).__name__})"})
        return out

    def known(symbol: str) -> str:
        symbol = symbol.upper()
        if symbol not in agent.symbols:
            raise HTTPException(404, f"감시 대상이 아닌 종목: {symbol}")
        return symbol

    @app.get("/api/symbol/{symbol}/frames")
    async def symbol_frames(symbol: str) -> dict:
        """같은 지표 기법을 봉 주기만 바꿔 적용한 표(투자기법 메뉴)."""
        return {"symbol": known(symbol), "frames": await asyncio.to_thread(_frames, known(symbol))}

    def _advisor_context(symbol: str) -> str:
        def safe(fn, what):
            try:
                return fn()
            except Exception as e:
                return {"error": f"{what}을(를) 불러오지 못했습니다({type(e).__name__})"}
        return build_context(symbol, user_conditions.now_ms(), agent.rows.get(symbol), agent.watch_view.get(symbol),
                             safe(lambda: _analysis(symbol), "기법 분석"), _frames(symbol),
                             agent.events.recent(agent.live.advisor.events_recent, symbol), labels,
                             safe(lambda: coin_info.get(symbol), "코인 소개"), agent.live.advisor.desc_chars)

    def advisor_done(msg: dict) -> None:
        """자동 의견이 끝났을 때(대기열 스레드): 화면에 알리고, 설정이 켜져 있으면 휴대폰으로도 보낸다."""
        loop = getattr(app.state, "loop", None)
        if loop and loop.is_running():
            loop.call_soon_threadsafe(agent._broadcast, "advisor", msg, actor.uid())      # asyncio.Queue 는 스레드에서 직접 못 넣는다
        else:
            agent._broadcast("advisor", msg)
        sym, a = msg["symbol"], agent.live.advisor.auto
        if msg["error"] or not msg["text"] or msg["kind"] not in ("alert", "add") or not (a.push and push.ready):
            return
        text = msg["text"] if len(msg["text"]) <= a.push_chars else msg["text"][:a.push_chars].rstrip() + "…"
        push.send({"title": f"{sym.removesuffix('USDT')} · 에이전트 의견",
                   "body": f"{msg['note'] + chr(10) if msg['note'] else ''}{text}\n(관측값에 대한 의견, 매매 권유 아님)",
                   "url": f"/#/s/{sym}", "tag": f"{sym}:advisor"}, radar_only=sym not in agent.watch.items,
                  kind="watch" if sym in agent.watch.items else None)

    auto = AutoAdvisor(advisor, _advisor_context, advisor_done, lambda: agent.watch.items, labels)

    def auto_on_events(evs: list[dict]) -> None:   # 회원마다: 모두의 신호 + 자기 신호만, 자기 설정·자기 키로
        for u in agent.uids():
            with actor.scope(u):
                auto.on_events([e for e in evs if e.get("uid") in (None, u)])
    agent.event_hooks.append(auto_on_events)
    app.state.advisor_auto = auto

    @app.get("/api/advisor")
    async def advisor_status() -> dict:
        return advisor.status()

    @app.get("/api/advisor/latest")
    async def advisor_latest() -> dict:
        """추적 중인 종목별 가장 최근 의견과, 지금 의견을 받는 중인 종목."""
        return {"latest": advisor.latest(list(agent.watch.items)), "pending": auto.pending(), "auto": advisor.auto_status(),
                "ready": advisor.status()["ready"]}

    @app.post("/api/advisor/auto")
    async def advisor_auto(body: AdvisorAutoIn) -> dict:
        try:
            return advisor.set_auto(body.enabled, body.scope)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    def _ta_opinion(sym: str) -> dict:
        m = advisor.latest([sym], "ta").get(sym)
        ttl = agent.live.advisor.auto.ta_ttl_min
        return {"symbol": sym, "latest": m, "pending": sym in auto.pending(), "ready": advisor.status()["ready"],
                "fresh": bool(m and user_conditions.now_ms() - m["ts"] < ttl * 60_000), "ttl_min": ttl}

    @app.get("/api/advisor/{symbol}/opinion")
    async def advisor_opinion(symbol: str) -> dict:
        """투자기법 메뉴의 분석 의견: 이 종목의 가장 최근 것."""
        return _ta_opinion(known(symbol))

    @app.post("/api/advisor/{symbol}/opinion")
    async def advisor_opinion_request(symbol: str, body: AdvisorOpinionIn) -> dict:
        """분석 의견 요청. 최근(ta_ttl_min 안)에 받은 것이 있으면 force 가 아닌 한 새로 부르지 않는다. 답은 SSE advisor 로 온다."""
        sym = known(symbol)
        cur = _ta_opinion(sym)
        res = {"queued": False, "reason": ""} if cur["fresh"] and not body.force else auto.request(sym, "ta")
        return cur | res | {"pending": cur["pending"] or res["queued"]}

    @app.post("/api/advisor/{symbol}/review")
    async def advisor_review(symbol: str) -> dict:
        """추적 카드의 [의견 받기]: 대기열에 넣고 바로 돌아온다. 답은 SSE advisor 이벤트로 온다."""
        sym = known(symbol)
        if sym not in agent.watch.items:
            raise HTTPException(404, f"추적 중이 아닌 종목: {sym}")
        return auto.request(sym, "review")

    @app.post("/api/advisor/key")
    async def advisor_key(body: AdvisorKey) -> dict:
        try:
            advisor.set_key(body.key)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        return advisor.status()

    @app.get("/api/advisor/{symbol}")
    async def advisor_history(symbol: str) -> dict:
        return {"symbol": known(symbol), "messages": advisor.history(known(symbol))}

    @app.post("/api/advisor/{symbol}/reset")
    async def advisor_reset(symbol: str) -> dict:
        return {"symbol": known(symbol), "hidden": advisor.reset(known(symbol))}

    @app.post("/api/advisor/{symbol}/ask")
    async def advisor_ask(symbol: str, body: AdvisorAsk) -> StreamingResponse:
        sym = known(symbol)

        def gen():                                     # 동기 생성기: 문맥 조립·모델 호출이 실시간 루프를 막지 않게 스레드에서 돈다
            sse = lambda ev, d: f"event: {ev}\ndata: {json.dumps(d, ensure_ascii=False)}\n\n"
            if not advisor.status()["ready"]:
                yield sse("error", {"message": "AI 충전금이 모자랍니다. [이용권·충전]에서 충전한 뒤 이용해 주세요"
                                    if advisor.member_pays() else "Anthropic API 키가 없습니다. 논의 창의 [API 키 등록]에서 먼저 등록하세요"})
                return
            for ev, d in advisor.ask(sym, body.question, _advisor_context(sym)):
                yield sse(ev, d)
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ---- AI투자조언 ------------------------------------------------------------------
    acfg = agent.live.advice
    advice_book = AdviceBook(events_db)

    def _lead_bars(sym: str) -> tuple[list | None, str]:
        """선행 관측용 짧은 확정봉(기본 3분봉). 받지 못하면 (None, 이유) — 지어내지 않고 판단 불가로 넘긴다."""
        iv = acfg.lead_interval_ms
        last = (user_conditions.now_ms() - agent.clock_offset_ms) // iv * iv - iv      # 마지막 확정봉의 시작 시각
        if agent.provider is None:
            return None, "거래소 조회 불가"
        try:
            df = agent.provider.kline_interval(sym, last - (acfg.lead_bars - 1) * iv, last, acfg.lead_interval, iv)
            return [list(r) for r in df.sort("open_time").select(KLINE_COLS).rows() if r[0] <= last], ""
        except Exception as e:
            log.warning("lead bars %s: %r", sym, e)
            return None, type(e).__name__

    _hist_cache: dict[str, tuple[int, list]] = {}

    def _hist_bars(sym: str) -> list:
        """실측용 과거 5분봉(조언 때 한 번 받아 5분 동안 다시 쓴다). 받지 못하면 빈 목록."""
        now = user_conditions.now_ms()
        hit = _hist_cache.get(sym)
        if hit and now - hit[0] < 300_000:
            return hit[1]
        if agent.provider is None:
            return []
        last = (now - agent.clock_offset_ms) // 300_000 * 300_000 - 300_000
        df = agent.provider.kline_interval(sym, last - (acfg.emp_bars - 1) * 300_000, last, "5", 300_000)
        bars = [list(r) for r in df.sort("open_time").select(KLINE_COLS).rows() if r[0] <= last]
        _hist_cache[sym] = (now, bars)
        for k in sorted(_hist_cache, key=lambda k: _hist_cache[k][0])[:-30]:
            del _hist_cache[k]
        return bars

    def _extra(sym: str, b5: list, price: float | None, full: bool) -> list[str]:
        """추가 관측(app.live.edge) 글줄. full=False 는 서버가 이미 가진 것만(종목 훑기용). 한 부분이 안 돼도 나머지는 준다."""
        try:
            tf = agent.state.trades.bars(sym, [b[0] for b in b5])
            btc = oi = hist = None
            if sym != acfg.btc_symbol:
                try:
                    btc = klines.get(acfg.btc_symbol, "5", acfg.zone_bars_5m)["bars"]
                except Exception as e:
                    log.warning("extra btc: %r", e)
            if full and agent.provider is not None:
                try:
                    oi = agent.provider.open_interest_recent(sym, "5min", acfg.oi_win_bars + 2)
                except Exception as e:
                    log.warning("extra oi %s: %r", sym, e)
                try:
                    hist = _hist_bars(sym)
                except Exception as e:
                    log.warning("extra hist %s: %r", sym, e)
            return extra_facts(sym, b5, price, tf, btc, (agent.rows.get(acfg.btc_symbol) or {}).get("price"), oi, hist, acfg, full)["lines"]
        except Exception as e:                              # 숨기지 않고 이유를 적는다
            log.exception("extra facts %s", sym)
            return [f"추가 관측을 계산하지 못했습니다({type(e).__name__})"]

    def _advice_context(pos: dict) -> tuple[str, float | None, dict]:
        sym = pos["symbol"]
        b5 = klines.get(sym, "5", max(acfg.bars_5m, acfg.swing_bars_5m, acfg.zone_bars_5m))["bars"]
        b60 = klines.get(sym, "60", acfg.bars_1h)["bars"]
        price = (agent.rows.get(sym) or {}).get("price")
        facts = swing_facts(b5[-acfg.swing_bars_5m:], pos["side"], acfg)
        advice.facts[pos["id"]] = facts
        b3, why = _lead_bars(sym)
        lead = lead_facts(b3, b5, price, pos["side"], acfg, why)
        lead["extra"] = _extra(sym, b5, price, True)
        text = position_context(pos, price, facts, b5, b60, acfg, lead, advice_book.record()["lead"], lead["extra"])
        return _advisor_context(sym) + "\n" + text, price, lead

    def _threadsafe(fn, *args) -> None:
        loop = getattr(app.state, "loop", None)
        if loop and loop.is_running():
            loop.call_soon_threadsafe(fn, *args)             # asyncio.Queue 는 스레드에서 직접 못 넣는다
        else:
            fn(*args)

    def advice_done(msg: dict) -> None:
        """조언이 끝났을 때(대기열 스레드): 화면에 알리고, 감시가 부른 재분석이면 휴대폰으로도 보낸다."""
        plan = msg.pop("plan", None)
        _threadsafe(agent._broadcast, "advice", msg, actor.uid())
        if msg["error"] or not plan or msg["kind"] != "auto" or not push.ready:
            return
        text = f"{plan['action']} — {plan['action_reason']}"
        text = text if len(text) <= acfg.push_chars else text[:acfg.push_chars].rstrip() + "…"
        push.send({"title": f"{msg['symbol'].removesuffix('USDT')} · AI조언 다시 분석 ({plan['score']:g}/10)",
                   "body": f"{text}\n(AI 추정 참고 의견 · 주문은 하지 않습니다)", "url": "/#/advice", "tag": f"advice:{msg['id']}"}, kind="advice")

    advice = AdviceService(acfg, advisor, advice_book, _advice_context, advice_done)
    advice.baseline_fn = lambda pos, plan, price: edge_baseline(_hist_bars(pos["symbol"]), pos["side"], price, plan, acfg)
    app.state.advice = advice
    app.state.agent = agent

    def _scan_pack(top: int, symbols: list[str] | None = None) -> dict:
        """종목 훑기 자료. 모델을 부르지 않는다: 실시간 값으로 먼저 거르고(거래가 몰리고 움직임이 큰 순), 고른 종목마다
        AI투자조언에 넘기는 것과 같은 자료를 롱·숏(지금 가격에 진입 검토)으로 묶어 돌려준다."""
        sc, now = acfg.scan, user_conditions.now_ms()
        rank = lambda r: (min(r.get("rvol_1h") or 0, sc.rvol_cap) + abs(r.get("chg_1h") or 0) / sc.chg_unit_pct
                          + abs(r.get("oi_chg_1h") or 0) / sc.oi_unit_pct)
        rows = [(s, r) for s, r in list(agent.rows.items())
                if r.get("price") and not r.get("stale") and (r.get("turnover_24h") or 0) >= sc.min_turnover_24h]
        if symbols is not None:                             # 조건에 포착된 종목만(거래대금 기준으로 거르지 않는다: 조건이 이미 골랐다)
            picked = [(s, r) for s in symbols if (r := agent.rows.get(s)) and r.get("price") and not r.get("stale")][:sc.max_top]
        else:
            picked = sorted(rows, key=lambda x: rank(x[1]), reverse=True)[:max(1, min(top, sc.max_top))]
        packs = []
        with actor.scope(0):
            rec = advice_book.record()["lead"]
            for sym, r in picked:
                item = {"symbol": sym, "price": r["price"], "rank": round(rank(r), 2)}
                try:
                    b5 = klines.get(sym, "5", max(acfg.bars_5m, acfg.swing_bars_5m, acfg.zone_bars_5m))["bars"]
                    b60 = klines.get(sym, "60", acfg.bars_1h)["bars"]
                    b3, why = _lead_bars(sym)
                    base = _advisor_context(sym)
                    extra = _extra(sym, b5, r["price"], False)
                    for side in ("long", "short"):
                        pos = {"id": 0, "symbol": sym, "side": side, "entry_price": r["price"], "held": False, "created_ms": now}
                        text = position_context(pos, r["price"], swing_facts(b5[-acfg.swing_bars_5m:], side, acfg), b5, b60, acfg,
                                                lead_facts(b3, b5, r["price"], side, acfg, why), rec, extra)
                        head, _, bars = text.partition("\n\n[최근 확정 5분봉")       # 봉 표는 두 방향이 같다 → 한 번만 싣는다
                        item[side] = head.strip()
                    item["common"] = f"{base}\n\n[최근 확정 5분봉{bars}"
                except Exception as e:                      # 한 종목이 안 돼도 나머지는 준다. 숨기지 않고 이유를 적는다
                    log.warning("scan pack %s: %r", sym, e)
                    item["error"] = f"{type(e).__name__}: {e}"
                packs.append(item)
        return {"now_ms": now, "universe": len(agent.rows), "eligible": len(rows), "top": len(picked),
                "rule": f"24시간 거래대금 {sc.min_turnover_24h:,.0f} USDT 이상 중 min(1시간 거래대금 배수, {sc.rvol_cap:g}) + |1시간 등락률| ÷ {sc.chg_unit_pct:g} "
                        f"+ |1시간 미결제약정 변화| ÷ {sc.oi_unit_pct:g} 큰 순", "packs": packs}

    def _tool_only(request: Request) -> None:
        """운영자 도구 주소: 서버 환경의 비밀값을 아는 요청에만 연다(없거나 틀리면 없는 주소처럼 답한다)."""
        want, got = os.environ.get(ENV_TOOL, ""), request.headers.get("x-tool-token", "")
        if len(want) < 32 or not hmac.compare_digest(want.encode(), got.encode()):
            raise HTTPException(404)

    @app.get("/api/tool/scan-pack", include_in_schema=False)
    async def tool_scan_pack(request: Request, top: int = 0) -> dict:
        """운영자 도구: 서버 환경의 비밀값을 아는 요청에만 연다(없거나 틀리면 없는 주소처럼 답한다)."""
        _tool_only(request)
        return await asyncio.to_thread(_scan_pack, top or acfg.scan.top)

    # ---- 모의 투자 장부(app.live.paper). 거래소에 주문을 보내지 않는다 ---------------------
    pcfg = agent.live.paper
    paper = PaperBook(events_db, pcfg) if pcfg.enabled else None
    app.state.paper = paper
    liver = Livermore(events_db, pcfg.livermore, paper) if paper is not None and pcfg.livermore.enabled else None      # 대표 장부에만. 거래소 주문 없음
    app.state.livermore = liver

    def _paper_prices(syms) -> dict:
        """실시간 값이 살아 있는 종목의 지금 가격. 오래된 값으로는 체결·정리하지 않는다."""
        return {s: r["price"] for s in syms if (r := agent.rows.get(s)) and r.get("price") and not r.get("stale")}

    def _paper_open(request: Request) -> bool:
        """이 사람에게 [모의투자] 메뉴를 여는가. members 가 꺼져 있으면 관리자에게만 연다(회원 계정이 없는 PC 는 그대로 연다)."""
        return paper is not None and (_paper_own(request) or paper.shared_owner(actor.uid()) is not None)

    def _paper_own(request: Request) -> bool:
        """자기 장부를 쓸 수 있는가(기준·시작·초기화)."""
        u = me(request)
        return agent.live.paper.enabled and (accounts is None or agent.live.paper.members or bool(u and u["role"] == "admin"))

    def _paper_mine(request: Request) -> int:
        if paper is None or not _paper_own(request):
            raise HTTPException(404, "모의투자는 아직 열려 있지 않습니다")
        return actor.uid()

    def _paper_shown(request: Request) -> dict:
        """이 사람에게 보여 줄 장부: 자기 장부를 쓸 수 있으면 자기 것, 아니면 공유받은 장부(보기 전용)."""
        if paper is None:
            raise HTTPException(404, "모의투자는 아직 열려 있지 않습니다")
        if _paper_own(request):
            return _paper_view(actor.uid()) | {"readonly": False, "owner_name": None, "auto": _paper_auto_list(actor.uid()),
                                               "signals": paper.signals_recent(actor.uid())}
        owner = paper.shared_owner(actor.uid())
        if owner is None:
            raise HTTPException(404, "모의투자는 아직 열려 있지 않습니다")
        x = accounts.get(accounts.primary_admin_id() if owner == 0 else owner) if accounts is not None else None
        return _paper_view(owner) | {"readonly": True, "owner_name": x["name"] if x else "?"}

    def _paper_gap(c) -> float:
        """자동 진입을 처음 켤 때의 확인 간격(분): 봉 자료를 읽는 조건은 길게(거래소 호출 제한), 실시간 항목만 쓰는 조건은 짧게."""
        return pcfg.auto.interval_ta_min if c.kind == "gradual" or user_conditions.needs_ta(c) else pcfg.auto.interval_min

    def _paper_auto_list(u: int) -> list[dict]:
        """내 조건마다: 자동 진입 설정 + 그 조건의 자동 확인 상태(켬·간격·마지막 확인)."""
        out = []
        for c in agent.conds.items():
            au = agent.cond_auto.get(c.id) if uc_cfg.auto.enabled else {"enabled": False, "interval_min": None, "last_ms": None, "last_found": None, "last_error": None}
            out.append({"cond": c.id, "name": c.name, "desc": c.desc, "check_on": au["enabled"], "interval_min": au["interval_min"] if au["enabled"] else _paper_gap(c),
                        "last_ms": au["last_ms"], "last_found": au["last_found"], "last_error": au["last_error"],
                        "ta": user_conditions.needs_ta(c)} | paper.auto_get(u, c.id))
        return out

    def paper_cond(done: list[dict]) -> None:
        """조건 자동 확인에서 새로 걸린 종목 → 자동 진입을 켠 조건이면 그 순간 가격으로 모의 장부에 올린다. AI 호출 없음."""
        if paper is None:
            return
        for d in done:
            u, c = d.get("uid", 0), d["cond"]
            if not d["new"] or (u and not pcfg.members) or not paper.auto_get(u, c.id)["enabled"]:
                continue
            for x in d["picks"]:
                sym = x["symbol"]
                if sym not in d["new"]:
                    continue
                try:
                    if paper.auto_get(u, c.id)["mode"] == "ai":      # 포착만 하고, 방향·크기·손절·익절은 AI 분석이 정한다
                        s = paper.signal_add(u, c.id, c.name, sym, _paper_prices([sym]).get(sym) or x.get("price"), user_conditions.pick_brief(c, x))
                        log.info("paper signal: uid %s %s %s %s", u, c.id, sym, "queued" if s else "already waiting")
                        continue
                    t = paper.auto_place(u, c.id, c.name, sym, _paper_prices([sym]).get(sym), user_conditions.pick_brief(c, x))
                    log.info("paper auto: uid %s %s %s %s @ %s", u, c.id, sym, t["side"], t["fill_price"])
                except PaperError as e:
                    log.info("paper auto skipped: uid %s %s %s", u, c.id, e)
                except Exception:
                    log.exception("paper auto failed: %s %s", c.id, sym)
    agent.cond_hooks.append(paper_cond)
    app.state.paper_cond = paper_cond

    def _paper_view(u: int = 0) -> dict:
        if paper is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")
        return paper.view(_paper_prices(paper.symbols()), u)

    def _paper_close(tid: int, u: int | None) -> dict:
        sym = next((x["symbol"] for x in paper.live() if x["id"] == tid), "")
        return paper.close(tid, _paper_prices([sym]).get(sym), u)

    def _paper_accounts() -> list[dict]:
        names = {x["id"]: x for x in accounts.list()} if accounts is not None else {}
        primary = accounts.primary_admin_id() if accounts is not None else None
        out = []
        for a in paper.accounts():
            x = names.get(primary if a["uid"] == 0 else a["uid"])
            out.append(a | {"name": x["name"] if x else "?", "username": x["username"] if x else "?"})
        return out

    def _paper_step() -> list[dict]:
        syms = paper.symbols()
        fund = {s: (r.get("funding"), r.get("next_funding_ms")) for s in syms if (r := agent.rows.get(s)) and not r.get("stale")}
        return paper.step(_paper_prices(syms), funding=fund)

    async def paper_loop() -> None:
        while True:
            await asyncio.sleep(pcfg.check_sec)
            try:
                for ev in await asyncio.to_thread(_paper_step):
                    t = ev["trade"]
                    log.info("paper: #%s %s %s %s realized %.2f", t["id"], t["symbol"], t["side"], ev["what"], t["realized_usdt"])
            except Exception:
                log.exception("paper loop failed")

    def _hour_bars(sym: str, hour: int, n: int) -> list[tuple]:
        """hour 직전까지 이어진 확정 1시간봉 n 개(시작, 고가, 저가, 종가, 거래대금). 저장본이 먼저이고 아직 저장 전인 봉은 실시간 확정봉. 빠진 봉이 있으면 빈 목록."""
        import polars as pl
        want = [hour - HOUR * i for i in range(n, 0, -1)]
        df = agent.store.read("kline", sym)
        have = {} if df is None else {r[0]: r for r in df.filter(pl.col("open_time") >= want[0]).select("open_time", "high", "low", "close", "turnover").rows()}
        st = agent.state.symbols.get(sym)
        for b in list(st.confirmed_60.values()) if st else []:
            have.setdefault(b.start, (b.start, b.high, b.low, b.close, b.turnover))
        return [have[t] for t in want] if all(t in have for t in want) else []

    def livermore_plan(hour: int) -> list[dict]:
        c = pcfg.livermore
        live = sorted((r for r in list(agent.rows.values()) if r.get("turnover_24h") and not r.get("stale")), key=lambda r: -r["turnover_24h"])
        syms = list(dict.fromkeys([c.market_symbol] + [r["symbol"] for r in live[:c.scan_top]]))
        n = max(c.pivot_hours, c.market_hours) + 1
        return liver.plan(hour, {s: _hour_bars(s, hour, n) for s in syms}, _paper_prices(syms))

    def livermore_tick(now: int) -> None:
        for ev in liver.step(_paper_prices(paper.symbols())):
            log.info("livermore: #%s %s %s @ %s", ev["trade"]["id"], ev["trade"]["symbol"], ev["what"], ev["price"])
        hour = liver.due(now - agent.clock_offset_ms) if liver.enabled else None
        if hour is not None:
            for t in livermore_plan(hour):
                log.info("livermore: #%s %s %s @ %s", t["id"], t["symbol"], t["side"], t["fill_price"])
    app.state.livermore_tick = livermore_tick

    async def livermore_loop() -> None:
        while True:
            await asyncio.sleep(pcfg.livermore.check_sec)
            try:
                await asyncio.to_thread(livermore_tick, user_conditions.now_ms())
            except Exception:
                log.exception("livermore loop failed")

    def _liver_view(request: Request) -> dict:
        if liver is None or _paper_mine(request) != 0:
            raise HTTPException(404, "대표 관리자 장부에서만 씁니다")
        return liver.view()

    @app.get("/api/paper/livermore")
    async def paper_livermore(request: Request) -> dict:
        return await asyncio.to_thread(_liver_view, request)

    @app.put("/api/paper/livermore")
    async def paper_livermore_set(body: PaperSwitch, request: Request) -> dict:
        """켬 · 끔. 끄면 새 진입만 멈추고 열린 건은 규칙대로 끝까지 본다."""
        _liver_view(request)
        await asyncio.to_thread(liver.enable, body.enabled)
        log.info("livermore: %s", "on" if body.enabled else "off")
        return await asyncio.to_thread(liver.view)

    @app.get("/api/tool/paper", include_in_schema=False)
    async def tool_paper(request: Request, uid: int = 0) -> dict:
        _tool_only(request)
        return await asyncio.to_thread(_paper_view, uid)

    @app.get("/api/tool/paper/accounts", include_in_schema=False)
    async def tool_paper_accounts(request: Request) -> dict:
        """장부가 있는 회원과 각자의 투자 기준(모의 진입을 올리기 전에 읽는다)."""
        _tool_only(request)
        if paper is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")
        return {"accounts": await asyncio.to_thread(_paper_accounts)}

    @app.post("/api/tool/paper/share", include_in_schema=False)
    async def tool_paper_share(body: PaperShare, request: Request) -> dict:
        """장부 주인(owner, 0 = 대표 관리자)의 모의투자를 한 회원(아이디)에게 보기 전용으로 보여 주거나 거둔다."""
        _tool_only(request)
        if paper is None or accounts is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")
        v = next((x for x in accounts.list() if x["username"] == body.viewer), None)
        if v is None:
            raise HTTPException(422, f"없는 아이디: {body.viewer}")
        try:
            return {"shares": await asyncio.to_thread(paper.share, body.owner, v["id"], body.on)}
        except PaperError as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/api/tool/paper/signals", include_in_schema=False)
    async def tool_paper_signals(request: Request) -> dict:
        """조건에 포착돼 AI 분석을 기다리는 종목과 그 종목의 자료(scan-pack 과 같은 형식). 모델을 부르지 않는다."""
        _tool_only(request)
        if paper is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")

        def run() -> dict:
            w = paper.signals_waiting()
            syms = list(dict.fromkeys(x["symbol"] for x in w))
            return {"waiting": w, "rules": {str(u): paper.view({}, u)["rule"] for u in {x["uid"] for x in w}},
                    "packs": _scan_pack(0, syms)["packs"] if syms else []}
        return await asyncio.to_thread(run)

    @app.post("/api/tool/paper/signals", include_in_schema=False)
    async def tool_paper_signals_done(body: PaperSignalsDone, request: Request) -> dict:
        _tool_only(request)
        if paper is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")
        return {"done": await asyncio.to_thread(paper.signals_done, body.ids, body.note)}

    @app.get("/api/tool/paper/requests", include_in_schema=False)
    async def tool_paper_requests(request: Request) -> dict:
        """[모의투자 시작]으로 접수돼 처리를 기다리는 요청(회원·그때의 기준)."""
        _tool_only(request)
        if paper is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")
        return {"waiting": await asyncio.to_thread(paper.waiting)}

    @app.post("/api/tool/paper/requests", include_in_schema=False)
    async def tool_paper_request_done(body: PaperDone, request: Request) -> dict:
        """요청 처리를 끝냈다고 적는다(올린 건수와 한 줄 메모)."""
        _tool_only(request)
        if paper is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")
        try:
            return {"request": await asyncio.to_thread(paper.finish, body.id, body.placed, body.note)}
        except PaperError as e:
            raise HTTPException(422, str(e)) from None

    @app.post("/api/tool/paper/place", include_in_schema=False)
    async def tool_paper_place(body: PaperPlace, request: Request) -> dict:
        """모의 진입을 여러 건 올린다. 한 건이 안 돼도 나머지는 올리고, 안 된 이유를 건마다 돌려준다."""
        _tool_only(request)
        if paper is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")
        if len(body.orders) > pcfg.max_orders:
            raise HTTPException(422, f"한 번에 {pcfg.max_orders}건까지입니다")

        def run() -> list[dict]:
            out = []
            for o in body.orders:
                sym = str(o.get("symbol") or "").upper()
                try:
                    t = paper.place(o, _paper_prices([sym]).get(sym), body.batch, body.rule, body.uid)
                    out.append({"symbol": sym, "side": t["side"], "ok": True, "id": t["id"], "status": t["status"], "fill_price": t["fill_price"],
                                "leverage": t["leverage"], "margin_usdt": round(t["margin_usdt"], 2), "notional_usdt": round(t["qty"] * t["entry"], 2)})
                except PaperError as e:
                    out.append({"symbol": sym, "side": o.get("side"), "ok": False, "error": str(e)})
            return out
        placed = await asyncio.to_thread(run)
        log.info("paper: placed %s/%s batch %s", sum(1 for x in placed if x["ok"]), len(placed), body.batch)
        return {"placed": placed}

    # 회원 자기 장부(이용 화면 [모의투자] 메뉴)
    @app.get("/api/paper")
    async def paper_mine(request: Request) -> dict:
        u = actor.uid()

        def run() -> dict:
            with actor.scope(u):
                return _paper_shown(request)
        return await asyncio.to_thread(run)

    @app.put("/api/paper/rule")
    async def paper_rule(body: PaperRule, request: Request) -> dict:
        """내 투자 기준. 다음 모의 진입부터 이 기준으로 한다."""
        u = _paper_mine(request)
        try:
            await asyncio.to_thread(paper.set_rule, u, body.text)
        except PaperError as e:
            raise HTTPException(422, str(e)) from None
        return await asyncio.to_thread(_paper_view, u)

    @app.put("/api/paper/auto")
    async def paper_auto(body: PaperAuto, request: Request) -> dict:
        """조건 하나의 자동 진입 설정. 켜면 그 조건의 자동 확인도 켠다(간격은 여기서 준 값)."""
        u = _paper_mine(request)
        try:
            c = agent.conds.get(body.cond, include_hidden=False)
        except KeyError:
            raise HTTPException(404, f"없는 조건: {body.cond}") from None
        try:
            paper.auto_set(u, c.id, body.model_dump())
            if body.enabled and uc_cfg.auto.enabled:
                was = agent.cond_auto.get(c.id)
                gap = body.interval_min or (was["interval_min"] if was["enabled"] else _paper_gap(c))
                agent.cond_auto.set(c.id, True, gap, None if was["enabled"] else False)      # 새로 켜는 조건은 '조회 없음' 알림을 끈다(1분마다 울리지 않게)
        except (PaperError, ValueError) as e:
            raise HTTPException(422, str(e)) from None
        return _paper_shown(request)

    @app.post("/api/paper/start")
    async def paper_start(request: Request) -> dict:
        """[모의투자 시작]: 지금 기준으로 요청을 접수한다. 채점이 끝나면 포지션이 장부에 들어온다."""
        u = _paper_mine(request)
        try:
            r = await asyncio.to_thread(paper.request, u)
        except PaperError as e:
            raise HTTPException(422, str(e)) from None
        log.info("paper: start request #%s uid %s", r["id"], u)
        return await asyncio.to_thread(_paper_view, u)

    @app.post("/api/paper/reset")
    async def paper_reset(request: Request) -> dict:
        """초기화: 열린 건을 닫고 처음 금액으로 새 회차를 시작한다. 지난 회차의 결과는 남는다."""
        u = _paper_mine(request)
        a = await asyncio.to_thread(paper.reset, u)
        log.info("paper: reset uid %s -> round %s", u, a["epoch"] + 1)
        return await asyncio.to_thread(_paper_view, u)

    @app.post("/api/paper/{tid}/close")
    async def paper_close(tid: int, request: Request) -> dict:
        u = _paper_mine(request)
        try:
            await asyncio.to_thread(_paper_close, tid, u)
        except PaperError as e:
            raise HTTPException(422, str(e)) from None
        return await asyncio.to_thread(_paper_view, u)

    # ---- 투자일지(app.live.journal)와 주문(app.live.trade) --------------------------------
    # 주문 주소(/api/trade/*)는 로그인한 관리자의 화면 요청에만 연다. 운영자 도구 비밀값·AI·모의 투자는 이 주소를 부르지 않는다.
    jcfg = agent.live.journal
    journal = Journal(events_db, jcfg, auth.secret or None) if jcfg.enabled else None
    trader = Trader(events_db, jcfg.trading, journal) if journal is not None and jcfg.trading.enabled else None
    order_book = OrderBook(jcfg.trading, jcfg.base_url, jcfg.timeout_sec) if trader is not None else None
    guard = Guard(events_db, jcfg.guard, journal) if journal is not None and jcfg.guard.enabled else None      # 조회와 알림만. 주문 모듈과 이어지지 않는다
    app.state.journal, app.state.trader, app.state.guard = journal, trader, guard

    def _is_admin(request: Request) -> bool:
        u = me(request)
        return accounts is None or bool(u and u["role"] == "admin")

    def _journal_open(request: Request) -> bool:
        return journal is not None and (jcfg.members or _is_admin(request))

    def _trade_open(request: Request) -> bool:
        return trader is not None and _is_admin(request)      # 주문은 members 설정과 상관없이 관리자에게만

    def _journal_mine(request: Request) -> int:
        if not _journal_open(request):
            raise HTTPException(404, "투자일지는 아직 열려 있지 않습니다")
        return actor.uid()

    def _trade_mine(request: Request) -> int:
        if not _trade_open(request):
            raise HTTPException(404, "주문 기능은 열려 있지 않습니다")
        if request.method != "GET" and request.headers.get("x-requested-with") != "coin-radar":
            raise HTTPException(403, "이 화면에서 보낸 요청이 아닙니다")      # 다른 사이트가 로그인 쿠키로 몰래 보내는 요청을 막는다
        return actor.uid()

    async def _jrun(fn, *a):
        try:
            return await asyncio.to_thread(fn, *a)
        except JournalError as e:
            raise HTTPException(422, str(e)) from None

    def _journal_view(u: int, days: int | None, request: Request) -> dict:
        return journal.view(u, days) | {"trade_open": _trade_open(request)}

    async def journal_loop() -> None:
        while True:
            await asyncio.sleep(jcfg.sync_min * 60)
            for u in await asyncio.to_thread(journal.uids):
                try:
                    r = await asyncio.to_thread(journal.sync, u)
                    if r["new"]:
                        log.info("journal: uid %s synced %s new", u, r["new"])
                except JournalError as e:
                    log.warning("journal: uid %s sync failed: %s", u, e)
                except Exception:
                    log.exception("journal loop failed")

    @app.get("/api/journal")
    async def journal_get(request: Request, days: int | None = None) -> dict:
        u = _journal_mine(request)
        return await asyncio.to_thread(_journal_view, u, days if days and days > 0 else None, request)

    @app.put("/api/journal/key")
    async def journal_key(body: JournalKey, request: Request) -> dict:
        """바이비트 키 등록. 거래소에 권한을 확인한 뒤 암호화해 저장하고, 바로 거래 내역을 가져온다."""
        u = _journal_mine(request)
        await _jrun(journal.set_key, u, body.api_key, body.api_secret)
        try:
            await asyncio.to_thread(journal.sync, u)
        except JournalError as e:
            log.warning("journal: first sync failed uid %s: %s", u, e)      # 키는 등록됐다. 사유는 화면의 last_error 로 보인다
        return await asyncio.to_thread(_journal_view, u, None, request)

    @app.delete("/api/journal/key")
    async def journal_key_drop(request: Request) -> dict:
        u = _journal_mine(request)
        await asyncio.to_thread(journal.drop_key, u)
        return await asyncio.to_thread(_journal_view, u, None, request)

    @app.post("/api/journal/sync")
    async def journal_sync(request: Request) -> dict:
        u = _journal_mine(request)
        r = await _jrun(journal.sync, u)
        return await asyncio.to_thread(_journal_view, u, None, request) | {"synced": r}

    @app.put("/api/journal/note")
    async def journal_note(body: JournalNote, request: Request) -> dict:
        u = _journal_mine(request)
        await _jrun(journal.set_note, u, body.order_id, body.note, body.tags)
        return {"ok": True}

    def guard_check() -> int:
        """지킴이를 켠 회원의 계좌를 한 번씩 보고 알림을 보낸다. 보낸 알림 건수를 돌려준다."""
        n = 0
        for u in guard.uids():
            try:
                for p in guard.check(u):
                    r = push.send(p, owner=u)
                    log.info("guard: uid %s %s %s", u, p["tag"], r)
                    n += 1
            except Exception:
                log.exception("guard: uid %s check failed", u)      # 한 사람의 실패가 다른 사람의 확인을 막지 않게
        return n
    app.state.guard_check = guard_check

    async def guard_loop() -> None:
        while True:
            await asyncio.sleep(jcfg.guard.check_sec)
            await asyncio.to_thread(guard_check)

    def _guard_mine(request: Request) -> int:
        u = _trade_mine(request)                                  # 관리자 화면에서 온 요청만
        if guard is None:
            raise HTTPException(404, "손실 지킴이가 꺼져 있습니다")
        return u

    @app.get("/api/guard")
    async def guard_get(request: Request) -> dict:
        u = _guard_mine(request)
        return await _jrun(guard.view, u)

    @app.put("/api/guard")
    async def guard_set(body: GuardSet, request: Request) -> dict:
        u = _guard_mine(request)
        return await _jrun(guard.set, u, body.on, body.day_loss_pct, body.stop_pct)

    @app.post("/api/guard/rebase")
    async def guard_rebase(request: Request) -> dict:
        u = _guard_mine(request)
        return await _jrun(guard.rebase, u)

    @app.get("/api/trade/account")
    async def trade_account(request: Request) -> dict:
        """잔고·열린 포지션·걸린 주문(조회). 읽기 전용 키로도 된다."""
        u = _trade_mine(request)
        return await _jrun(trader.account, u)

    @app.get("/api/trade/book")
    async def trade_book(symbol: str, request: Request) -> dict:
        _trade_mine(request)
        return await _jrun(order_book.get, symbol)

    trade_feed = TradeFeed(jcfg.trading, agent.live.ws_url) if trader is not None else None

    @app.get("/api/trade/stream", response_class=EventSourceResponse)
    async def trade_stream(request: Request, symbol: str = "BTCUSDT") -> AsyncIterable[ServerSentEvent]:
        """주문 화면의 실시간 통로: 호가·계좌 변동을 바뀌는 즉시 보낸다. 화면을 닫으면 거래소 연결도 끊는다."""
        if not _trade_open(request):
            yield ServerSentEvent(data={"message": "주문 기능은 열려 있지 않습니다"}, event="denied")
            return
        u = int((me(request) or {}).get("uid") or 0)
        try:
            keys = await asyncio.to_thread(journal.secrets, u)
        except JournalError:
            keys = None                                           # 키가 없으면 호가만 보낸다
        async for event, data in trade_feed.run(symbol[:30], keys, lambda: trader.account(u)):
            yield ServerSentEvent(data=data, event=event)

    @app.get("/api/trade/history")
    async def trade_history(request: Request) -> dict:
        u = _trade_mine(request)
        return {"items": await asyncio.to_thread(trader.history, u)}

    @app.post("/api/trade/preview")
    async def trade_preview(body: TradeOrder, request: Request) -> dict:
        """주문 확인표. 아직 거래소에 아무것도 보내지 않는다."""
        u = _trade_mine(request)
        sym = body.symbol.upper()
        return await _jrun(trader.preview, u, body.model_dump(), _paper_prices([sym]).get(sym))

    @app.post("/api/trade/place")
    async def trade_place(body: TradeToken, request: Request) -> dict:
        """확인표에 적힌 주문을 거래소로 보낸다(실제 주문)."""
        u = _trade_mine(request)
        return await _jrun(trader.place, u, body.token)

    @app.post("/api/trade/close")
    async def trade_close(body: TradeClose, request: Request) -> dict:
        u = _trade_mine(request)
        return await _jrun(trader.close, u, body.symbol, body.side, body.frac)

    @app.post("/api/trade/cancel")
    async def trade_cancel(body: TradeCancel, request: Request) -> dict:
        u = _trade_mine(request)
        return await _jrun(trader.cancel, u, body.symbol, body.order_id)

    @app.post("/api/trade/stops")
    async def trade_stops(body: TradeStops, request: Request) -> dict:
        u = _trade_mine(request)
        return await _jrun(trader.set_stops, u, body.symbol, body.side, body.take_profit, body.stop_loss)

    @app.get("/api/admin/paper")
    async def admin_paper(uid: int | None = None) -> dict:
        """관리자: 회원별 장부 한눈에 + 고른 회원(기본은 나)의 장부."""
        u = actor.uid() if uid is None else uid
        return await asyncio.to_thread(lambda: _paper_view(u) | {"accounts": _paper_accounts()})

    @app.post("/api/admin/paper/{tid}/close")
    async def admin_paper_close(tid: int, request: Request) -> dict:
        """모의 포지션을 직접 닫는다(진입 대기는 취소, 보유 중은 지금 가격으로 정리)."""
        if paper is None:
            raise HTTPException(404, "모의 투자가 꺼져 있습니다")
        try:
            t = await asyncio.to_thread(_paper_close, tid, None)
        except PaperError as e:
            raise HTTPException(422, str(e)) from None
        log.info("admin: paper close #%s by %s", t["id"], (me(request) or {}).get("id"))
        return await asyncio.to_thread(lambda: _paper_view(t["uid"]) | {"accounts": _paper_accounts()})

    def advice_alerts(alerts: list[dict], now: int) -> list[dict]:
        """감시가 찾은 것(손절가·익절가 도달, 꺾임 조짐)을 신호로 남기고 알린 뒤, 조언을 다시 받는다."""
        evs = []
        for a in alerts:
            pos = a["pos"]
            row = agent.rows.get(pos["symbol"]) or {}
            with actor.scope(pos.get("uid") or 0):         # 포지션 주인의 신호·주인의 키로
                ev = agent.events.record(now, pos["symbol"], a["rule"], 1.0, a["message"], a["price"] or row.get("price"),
                                         [a["rule"]], row.get("data_ts") or now)
                ev["notify"] = True
                evs.append(ev)
                advice.request(pos["id"], "auto", reason=f"{labels[a['rule']]} — {a['message']}", now=now)
        if evs:
            agent._broadcast("signals", evs)
            push_events(evs)                               # 논의 쪽 자동 의견(event_hooks)은 부르지 않는다 — 조언 재분석과 겹친다
        return evs
    app.state.advice_alerts = advice_alerts

    def _bars5(symbol: str) -> list:
        return klines.get(symbol, "5", acfg.swing_bars_5m)["bars"]

    async def advice_loop() -> None:
        last_slow = 0
        while True:
            await asyncio.sleep(acfg.monitor_sec)
            try:
                now = user_conditions.now_ms()
                alerts = advice.tick(agent.rows, now)
                if now - last_slow >= acfg.facts_sec * 1000:
                    last_slow = now
                    alerts += await asyncio.to_thread(advice.slow_tick, _bars5, now)
                if alerts:
                    advice_alerts(alerts, now)
            except Exception:
                log.exception("advice loop failed")

    def advice_view(pos: dict) -> dict:
        return advice.view(pos, agent.rows.get(pos["symbol"]))

    def advice_pos(pid: int) -> dict:
        try:
            pos = advice_book.get(pid)
        except KeyError:
            raise HTTPException(404, f"없는 포지션: {pid}") from None
        if pos["uid"] != actor.uid():                       # 다른 회원의 포지션은 없는 것으로 답한다
            raise HTTPException(404, f"없는 포지션: {pid}")
        if pos["hidden_ms"]:
            raise HTTPException(404, f"닫은 포지션: {pid}")
        return pos

    @app.get("/api/advice")
    async def advice_list() -> dict:
        return {"status": advice.status(), "record": advice_book.record(),
                "positions": [advice_view(p) for p in advice_book.open()]}

    @app.post("/api/advice")
    async def advice_add(body: AdviceIn) -> dict:
        """포지션을 등록하고 첫 조언을 요청한다. 답은 SSE advice 이벤트로 온다."""
        sym = known(body.symbol)
        if len(body.note) > acfg.note_chars:
            raise HTTPException(422, f"메모가 너무 깁니다 (최대 {acfg.note_chars}자)")
        try:
            pos = advice_book.add(sym, body.side, body.entry_price, body.held, body.note, user_conditions.now_ms())
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        res = advice.request(pos["id"], "new")
        return {"position": advice_view(pos), **res}

    @app.post("/api/advice/{pid}/refresh")
    async def advice_refresh(pid: int) -> dict:
        pos = advice_pos(pid)
        return {"position": advice_view(pos), **advice.request(pid, "manual")}

    @app.patch("/api/advice/{pid}")
    async def advice_update(pid: int, body: AdvicePatch) -> dict:
        advice_pos(pid)
        if body.note is not None and len(body.note) > acfg.note_chars:
            raise HTTPException(422, f"메모가 너무 깁니다 (최대 {acfg.note_chars}자)")
        try:
            return advice_view(advice_book.update(pid, **body.model_dump(exclude_unset=True)))
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.delete("/api/advice/{pid}")
    async def advice_close(pid: int) -> dict:
        """포지션 닫기: 지우지 않고 숨긴다(조언 기록과 사후 대조는 남는다)."""
        advice_pos(pid)
        advice_book.hide(pid, user_conditions.now_ms())
        return {"closed": pid}

    @app.get("/api/advice/{pid}/runs")
    async def advice_runs(pid: int) -> dict:
        advice_pos(pid)
        return {"id": pid, "runs": advice_book.runs(pid)}

    @app.get("/api/coin/{symbol}/info")
    async def api_coin_info(symbol: str) -> dict:
        symbol = symbol.upper()
        if symbol not in agent.symbols:
            raise HTTPException(404, f"감시 대상이 아닌 종목: {symbol}")
        info = await asyncio.to_thread(coin_info.get, symbol)
        return info | {"calendar": await asyncio.to_thread(calendar.upcoming, actor.uid(), symbol)}

    # ---- 코인 일정 캘린더 (§9.44) -------------------------------------------------------
    async def _cal(fn, *args) -> dict:
        try:
            return await asyncio.to_thread(fn, *args)
        except CalendarError as e:
            raise HTTPException(422, str(e)) from None

    def _cal_shared(request: Request, shared: bool) -> bool:
        if shared and not _is_admin(request):
            raise HTTPException(403, "모두에게 보이는 일정은 관리자만 넣을 수 있습니다")
        return shared

    @app.get("/api/calendar")
    async def calendar_month(request: Request, month: str) -> dict:
        admin = _is_admin(request)
        return await _cal(calendar.month, actor.uid(), month, admin) | {"kinds": CAL_KINDS, "admin": admin}

    @app.post("/api/calendar/events")
    async def calendar_add(body: CalEvent, request: Request) -> dict:
        return await _cal(calendar.add, actor.uid(), body.when, body.kind, body.coin, body.title, body.url, body.note, _cal_shared(request, body.shared))

    @app.post("/api/calendar/paste")
    async def calendar_paste(body: CalPaste, request: Request) -> dict:
        return await _cal(calendar.paste, actor.uid(), body.text, _cal_shared(request, body.shared))

    @app.delete("/api/calendar/events/{eid}")
    async def calendar_delete(eid: int) -> dict:
        await _cal(calendar.delete, actor.uid(), eid)
        return {"ok": True}

    ta, uc_cfg = agent.cfg.research.ta, agent.cfg.user_conditions

    history = cond_history.HistoryService(agent.cfg)

    def cond_out(c) -> dict:
        au = agent.cond_auto.get(c.id) if uc_cfg.auto.enabled else {"enabled": False}
        return c.model_dump() | {"summary": user_conditions.describe(c), "explain": user_conditions.explain(c),
                                 "auto": au if au["enabled"] else None,
                                 "mine": agent.conds.mine(c.id), "shared": c.id in agent.conds.shared}

    def with_why(c, picks: list[dict]) -> list[dict]:
        """찾은 종목마다 항목별 근거(지금 값·기준)를 붙인다. 점진형은 1시간봉·미결제약정을 다시 받는다(실패하면 그 항목은 판단 불가)."""
        fetch = user_conditions.cached_fetch(user_conditions.make_fetch(agent.provider, c)) if c.kind == "gradual" and agent.provider else None
        return user_conditions.why(c, picks, list(agent.rows.values()), fetch, agent.ta_values)

    @app.get("/api/conditions/{cid}/history")
    async def conditions_history(cid: str, symbols: str = "") -> dict:
        """과거 실측. 없거나 낡았으면 계산을 시작하고 status=computing 을 돌려준다. symbols(쉼표)에는 종목별 비율을 붙인다."""
        try:
            c = agent.conds.get(cid, include_hidden=False)
        except KeyError:
            raise HTTPException(404, f"없는 조건: {cid}") from None
        r = await asyncio.to_thread(history.get, c)
        d = r.get("data")
        probs = {x: cond_history.symbol_prob(d, x) for x in dict.fromkeys(symbols.upper().split(",")) if x in agent.symbols} if d else {}
        return r | {"data": {k: v for k, v in d.items() if k != "by_symbol"} if d else None, "probs": probs}

    def cond_err(e: Exception) -> HTTPException:
        if isinstance(e, ValidationError):
            return HTTPException(422, "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()))
        return HTTPException(422, str(e))

    @app.get("/api/conditions")
    async def conditions_list() -> list[dict]:
        return [cond_out(c) for c in agent.conds.items()]

    @app.get("/api/conditions/fields")
    async def conditions_fields() -> dict:
        base = next((c for c in agent.conds.items(True) if c.kind == "gradual"), None)
        return {"fields": [{"key": k, "name": n, "unit": u, "min": lo, "max": hi}
                           for k, (n, u, lo, hi) in user_conditions.FIELDS.items()],
                "gradual": [{"key": k, "name": n, "min": lo, "max": hi, "default": getattr(base, k, None)}
                            for k, (n, lo, hi) in user_conditions.GRADUAL_PARAMS.items()],
                "ta_keys": list(user_conditions.TA_FIELDS),
                "fields_5m": [{"key": k, "name": n, "unit": u, "min": lo, "max": hi}
                              for k, (n, u, lo, hi) in user_conditions.M5_FIELDS.items()],
                "note_5m": (f"5분봉 기준 조건은 5분봉이 마감될 때마다의 값으로 찾습니다(펀딩비만 실시간). 단기·중기·장기 이평 = 5분봉 "
                            f"{ta.ma_fast}·{ta.ma_slow}·{ta.ma_long}개, RSI {ta.rsi_len}, 볼린저 {ta.bb_len}·{ta.bb_k:g}, "
                            f"최고가·최저가 = 직전 24시간. 24시간 거래대금 상위 {uc_cfg.ta_scan_max}종목 안에서 찾고, "
                            f"과거 실측은 조건이 성립한 뒤 {uc_cfg.m5_horizon_min}분을 봅니다."),
                "blocks": [b.model_dump() for b in uc_cfg.blocks],
                "ta_note": (f"지표 항목은 확정 1시간봉 기준입니다. 단기·중기·장기 이평 = {ta.ma_fast}·{ta.ma_slow}·{ta.ma_long}시간, "
                            f"RSI {ta.rsi_len}, 볼린저 {ta.bb_len}·{ta.bb_k:g}, MACD {ta.macd_fast}·{ta.macd_slow}·{ta.macd_signal}, "
                            f"최근 최고가 = 직전 {ta.donchian_h}시간, 최근 흐름 구간 = {uc_cfg.ta_flow_bars}시간. "
                            f"지표 항목이 든 조건은 24시간 거래대금 상위 {uc_cfg.ta_scan_max}종목 안에서 찾습니다."),
                "metric_labels": user_conditions.METRIC_LABELS, "next": dict(zip(("id", "name"), agent.conds.next_id()))}

    def warm_note() -> str | None:
        left = agent.hour_warmup_left_ms()
        return (f"정각 뒤 몇 분은 1시간 거래대금 환산값이 아직 없어, 이 값을 쓰는 조건은 판정하지 못합니다. "
                f"약 {left // 60_000 + 1}분 뒤에 다시 실행해 주세요.") if left else None

    @app.post("/api/conditions/preview")
    async def conditions_preview(spec: dict) -> dict:
        """저장하지 않고, 기록에도 남기지 않고 지금 맞는 종목만 본다."""
        try:
            c = user_conditions.validate(user_conditions.UserCondition.model_validate(
                spec | {"id": "preview", "name": spec.get("name") or "미리보기"}))
        except (ValidationError, ValueError) as e:
            raise cond_err(e) from None
        if c.kind == "gradual" and agent.provider is None:
            raise HTTPException(503, "거래소 연결 준비 전")
        picks = await asyncio.to_thread(user_conditions.scan, agent.cfg, c, list(agent.rows.values()), agent.provider,
                                        agent.ta_values)
        picks = await asyncio.to_thread(with_why, c, picks)
        return {"summary": user_conditions.describe(c), "ts": user_conditions.now_ms(), "picks": picks,
                "explain": user_conditions.explain(c)}

    @app.post("/api/conditions")
    async def conditions_add(spec: dict) -> dict:
        try:
            return cond_out(agent.conds.add(spec))
        except (ValidationError, ValueError) as e:
            raise cond_err(e) from None

    @app.put("/api/conditions/{cid}")
    async def conditions_update(cid: str, spec: dict) -> dict:
        try:
            return cond_out(agent.conds.update(cid, spec))
        except KeyError:
            raise HTTPException(404, f"없는 조건: {cid}") from None
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        except (ValidationError, ValueError) as e:
            raise cond_err(e) from None

    @app.delete("/api/conditions/{cid}")
    async def conditions_hide(cid: str) -> dict:
        try:
            agent.conds.hide(cid)
        except KeyError:
            raise HTTPException(404, f"없는 조건: {cid}") from None
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        return {"hidden": cid}

    @app.post("/api/conditions/{cid}/run")
    async def conditions_run(cid: str) -> dict:
        try:
            c = agent.conds.get(cid, include_hidden=False)
        except KeyError:
            raise HTTPException(404, f"없는 조건: {cid}") from None
        if agent.provider is None:
            raise HTTPException(503, "거래소 연결 준비 전")
        c, picks = await asyncio.to_thread(user_conditions.run, agent.cfg, c, True,
                                           list(agent.rows.values()), agent.provider, agent.ta_values)
        picks = await asyncio.to_thread(with_why, c, picks)
        return {"id": c.id, "name": c.name, "desc": c.desc, "ts": user_conditions.now_ms(), "picks": picks,
                "explain": user_conditions.explain(c), "note": warm_note()}

    @app.get("/api/push")
    async def push_status(endpoint: str | None = None) -> dict:
        return push.status(endpoint)

    @app.post("/api/push/subscribe")
    async def push_subscribe(body: PushSub) -> dict:
        if not push.ready:
            raise HTTPException(503, push.error or "푸시 알림이 꺼져 있습니다")
        try:
            push.subscribe(body.endpoint, body.keys.p256dh, body.keys.auth, body.radar, body.label)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        return push.status(body.endpoint)

    @app.post("/api/push/unsubscribe")
    async def push_unsubscribe(body: PushEndpoint) -> dict:
        push.unsubscribe(body.endpoint)
        return push.status(body.endpoint)

    @app.get("/api/alerts")
    async def alerts_list(limit: int | None = None) -> dict:
        """휴대폰으로 보낸 알림 기록(최근 것부터)."""
        au = uc_cfg.auto
        return {"items": push.log_recent(limit), "push": push.status(),
                "kinds": [{"key": k, "name": n, "on": push.kinds()[k]} for k, n in push_mod.KINDS.items()],
                "conds": [{"id": c.id, "name": c.name, "desc": c.desc} | agent.cond_auto.get(c.id) for c in agent.conds.items()],
                "auto": {"enabled": au.enabled, "min_interval_min": au.min_interval_min, "max_interval_min": au.max_interval_min}}

    @app.post("/api/alerts/kind")
    async def alerts_kind(body: AlertKind) -> dict:
        try:
            return {"kinds": push.set_kind(body.kind, body.on)}
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.post("/api/alerts/cond/{cid}")
    async def alerts_cond(cid: str, body: AlertCond) -> dict:
        """조건별 자동 확인: 켬·간격(분)·없을 때도 알림. 간격을 바꾸면 다음 확인부터 적용한다."""
        try:
            agent.conds.get(cid, include_hidden=False)
        except KeyError:
            raise HTTPException(404, f"없는 조건: {cid}") from None
        try:
            return agent.cond_auto.set(cid, body.enabled, body.interval_min, body.notify_empty)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    def _levels() -> PriceAlertBook:
        if levels is None:
            raise HTTPException(404, "가격 도달 알림이 꺼져 있습니다")
        return levels

    @app.get("/api/price-alerts")
    async def price_alerts_list() -> dict:
        b = _levels()
        return {"items": b.active(), "recent": b.recent()}

    @app.put("/api/price-alerts")
    async def price_alerts_set(body: PriceAlertSet) -> dict:
        """내 감시 목록을 통째로 바꾼다."""
        b, items = _levels(), [x.model_dump() | {"symbol": x.symbol.upper()} for x in body.items]
        bad = sorted({x["symbol"] for x in items} - set(agent.symbols))
        if bad:
            raise HTTPException(422, f"감시할 수 없는 종목: {', '.join(bad)}")
        try:
            return b.replace(items)
        except LevelError as e:
            raise HTTPException(422, str(e)) from None

    @app.delete("/api/price-alerts/{aid}")
    async def price_alerts_cancel(aid: int) -> dict:
        if not _levels().cancel(aid):
            raise HTTPException(404, "감시 중인 항목이 아닙니다")
        return {"cancelled": aid}

    @app.post("/api/push/test")
    async def push_test() -> dict:
        if not push.ready:
            raise HTTPException(503, push.error or "푸시 알림이 꺼져 있습니다")
        return await asyncio.to_thread(push.send, {
            "title": "코인인베스트 알림 시험", "body": "이 알림이 보이면 휴대폰 푸시가 켜진 것입니다.", "url": "/#/trades", "tag": "test"})

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:            # 네이버 · 구글 검색 결과에서 주소 옆에 붙는 그림
        return FileResponse(STATIC / "icons" / "icon-192.png", media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/api/snapshot")
    async def api_snapshot() -> dict:
        return snapshot()

    @app.get("/api/health")
    async def health() -> dict:
        s = agent.status()
        return {"ok": s["connected"] == len(s["connections"]) and s["connected"] > 0, **{
            k: s[k] for k in ("symbols", "connected", "msgs_per_sec", "stale", "triggered", "lag_ms", "sync")}}

    @app.get("/api/events")
    async def events(limit: int = 200, symbol: str | None = None) -> list[dict]:
        return agent.events.recent(min(limit, 2000), symbol)

    @app.get("/api/symbol/{symbol}")
    async def symbol_detail(symbol: str) -> dict:
        symbol = symbol.upper()
        if symbol not in agent.symbols:
            raise HTTPException(404, f"감시 대상이 아닌 종목: {symbol}")
        return await asyncio.to_thread(agent.detail, symbol)

    @app.get("/api/watch")
    async def watch_list() -> list[dict]:
        return list(agent.watch_view.values())

    @app.post("/api/watch")
    async def watch_add(body: WatchIn) -> dict:
        d = body.model_dump()
        sym = d.pop("symbol").upper()
        try:
            view = await asyncio.to_thread(lambda: agent.add_watch(sym, **d))
            # 등록 순간 이미 켜진 알림이 있었으면 그 의견이 먼저 대기열에 들어가 있다(같은 종목은 한 번만)
            app.state.advisor_auto.request(sym, "add")
            return view
        except KeyError as e:
            what = "없는 조건" if e.args and e.args[0] == body.cond and body.cond else "감시 대상이 아닌 종목"
            raise HTTPException(404, f"{what}: {e.args[0] if e.args else sym}") from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.patch("/api/watch/{symbol}")
    async def watch_update(symbol: str, body: WatchPatch) -> dict:
        changes = body.model_dump(exclude_unset=True)      # 보내지 않은 값은 그대로 둔다. null 은 "기본값으로"
        if changes.get("entry_price", 1) is None:
            raise HTTPException(422, "매수가는 비울 수 없습니다")
        for k in ("note", "cond"):
            if k in changes and changes[k] is None:
                changes[k] = ""
        try:
            return await asyncio.to_thread(lambda: agent.update_watch(symbol.upper(), **changes))
        except KeyError as e:
            if e.args and e.args[0] == symbol.upper():
                raise HTTPException(404, f"추적 중이 아닌 종목: {symbol}") from None
            raise HTTPException(404, f"없는 조건: {e.args[0] if e.args else ''}") from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.delete("/api/watch/{symbol}")
    async def watch_remove(symbol: str) -> dict:
        if not agent.remove_watch(symbol.upper()):
            raise HTTPException(404, f"추적 중이 아닌 종목: {symbol}")
        return {"removed": symbol.upper()}

    def _to_json(data) -> str:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=jsonable_encoder)

    sent: dict[str, tuple[object, str]] = {}               # 소식 종류 → (마지막으로 바꾼 자료, 그 글자)

    def _shared_json(event: str, data) -> str:
        """같은 자료를 여러 화면에 보낼 때 글자로 바꾸는 일은 한 번만 한다(rows · status 는 모든 화면이 같은 것을 받는다)."""
        hit = sent.get(event)
        if hit is None or hit[0] is not data:
            hit = sent[event] = (data, _to_json(data))
        return hit[1]

    @app.post("/api/stream/view")
    async def stream_view(body: StreamView) -> dict:
        """화면이 가려졌는지 알려 온다. 가려진 동안 시세 표를 보내지 않는다."""
        if not agent.rest_stream(body.id, body.hidden):
            raise HTTPException(404, "없는 연결입니다")
        return {"hidden": body.hidden}

    @app.get("/api/stream", response_class=EventSourceResponse)
    async def stream() -> AsyncIterable[ServerSentEvent]:
        q = agent.subscribe()
        try:
            yield ServerSentEvent(raw_data=_to_json(snapshot() | {"stream": agent.name_stream(q)}), event="snapshot", retry=3000)
            while True:
                try:
                    event, data = await asyncio.wait_for(q.get(), timeout=15)
                except TimeoutError:
                    yield ServerSentEvent(comment="keepalive")
                    continue
                yield ServerSentEvent(raw_data=_shared_json(event, data), event=event)
        finally:
            agent.unsubscribe(q)

    return app
