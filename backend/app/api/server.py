"""로컬 라이브 화면 서버. 127.0.0.1 에만 바인딩한다(agent.main 에서 강제).

GET /                     화면 (static/index.html). 나머지 화면 파일은 GET /static/…
GET /api/klines           캔들 차트: 확정봉 + 진행 중 봉 + 지표·OI·펀딩 (app.live.klines)
GET /api/symbol/{symbol}/analysis  기법별 분석(이평·볼린저·RSI·MACD·매물대·채널·파동·매수세)과 통념상 해석
GET /api/coin/{symbol}/info  코인 소개·유통량·거래소 공지 (app.live.coininfo)
GET /api/conditions       사용자조건 목록 / POST /api/conditions/{id}/run 지금 실행
GET /api/snapshot         전 종목 현재 행 + 상태 + 최근 신호
GET /api/stream           SSE: snapshot 1회 → rows(변경분) / signals(새 신호) / status (1초마다)
GET /api/symbol/{symbol}  종목 상세(최근 48h 1h봉·OI·펀딩, 5분봉, 기준선, 신호)
GET /api/events           최근 신호
GET /api/health           상태 요약
GET|POST /login           자체 비밀번호 로그인(운영 서버에서만 켜짐, app.api.auth)
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.api.auth import Auth, AuthMiddleware, client_ip, login_page, parse_form
from app.live import conditions as user_conditions
from app.live.analysis import analyze
from app.live.coininfo import CoinInfoService
from app.live.klines import KlineService
from app.live.signals import RULE_LABELS
from app.live.watch import WATCH_LABELS

STATIC = Path(__file__).parent / "static"


class WatchIn(BaseModel):
    symbol: str = Field(min_length=3, max_length=30)
    entry_price: float = Field(gt=0)
    entry_ms: int | None = None
    note: str = Field(default="", max_length=200)


def create_app(agent, start_agent: bool = True, auth: Auth | None = None,
               coin_info: CoinInfoService | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_agent:
            await agent.start()
        try:
            yield
        finally:
            if start_agent:
                await agent.stop()

    app = FastAPI(title="Coin Radar Lab — 실시간 감시", lifespan=lifespan, docs_url=None, redoc_url=None)
    auth = auth or Auth.from_env(agent.live.server.auth)
    klines = KlineService(agent)
    chart_cfg = agent.live.chart
    coin_info = coin_info or CoinInfoService(agent.live.coin_info, agent.cfg.resolve(agent.live.events_db))
    app.add_middleware(AuthMiddleware, auth=auth)

    @app.get("/login", include_in_schema=False)
    async def login_form() -> Response:
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        return HTMLResponse(login_page())

    @app.post("/login", include_in_schema=False)
    async def login_submit(request: Request) -> Response:
        if not auth.enabled:
            return RedirectResponse("/", status_code=303)
        ip = client_ip(request.headers, request.client.host if request.client else "")
        if auth.locked(ip):
            return HTMLResponse(login_page("잠시 후 다시 시도하세요 (여러 번 틀려 잠김)"), status_code=429)
        pw = parse_form(await request.body()).get("password", "")
        if not auth.attempt(ip, pw):
            await asyncio.sleep(1)
            return HTMLResponse(login_page("비밀번호가 맞지 않습니다"), status_code=401)
        resp = RedirectResponse("/", status_code=303)
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        resp.set_cookie(auth.cfg.cookie_name, auth.issue(), max_age=auth.cfg.session_days * 86400,
                        httponly=True, secure=secure, samesite="lax")
        return resp

    def snapshot() -> dict:
        return {"rows": list(agent.rows.values()), "status": agent.status(), "events": agent.events.recent(200),
                "labels": {**RULE_LABELS, **WATCH_LABELS}, "rules": agent.live.rules.model_dump(),
                "alerts": agent.live.alerts.model_dump(), "watch": list(agent.watch_view.values()),
                "watch_cfg": agent.live.watch.model_dump(),
                "chart": {"intervals": sorted(chart_cfg.intervals, key=chart_cfg.intervals.get), "default_interval": chart_cfg.default_interval,
                          "default_limit": chart_cfg.default_limit, "refresh_sec": chart_cfg.refresh_sec,
                          "analysis_refresh_sec": agent.live.analysis.refresh_sec}}

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "private, no-cache"})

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

    @app.get("/api/coin/{symbol}/info")
    async def api_coin_info(symbol: str) -> dict:
        symbol = symbol.upper()
        if symbol not in agent.symbols:
            raise HTTPException(404, f"감시 대상이 아닌 종목: {symbol}")
        return await asyncio.to_thread(coin_info.get, symbol)

    @app.get("/api/conditions")
    async def conditions_list() -> list[dict]:
        return [{"id": c.id, "name": c.name, "desc": c.desc, "kind": c.kind, "top": c.top}
                for c in agent.cfg.user_conditions.items]

    @app.post("/api/conditions/{cid}/run")
    async def conditions_run(cid: str) -> dict:
        try:
            agent.cfg.user_conditions.get(cid)
        except KeyError:
            raise HTTPException(404, f"없는 조건: {cid}") from None
        if agent.provider is None:
            raise HTTPException(503, "거래소 연결 준비 전")
        c, picks = await asyncio.to_thread(user_conditions.run, agent.cfg, cid, True,
                                           list(agent.rows.values()), agent.provider)
        return {"id": c.id, "name": c.name, "desc": c.desc, "ts": user_conditions.now_ms(), "picks": picks}

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return Response(status_code=204)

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
        try:
            return agent.add_watch(body.symbol.upper(), body.entry_price, body.entry_ms, body.note)
        except KeyError:
            raise HTTPException(404, f"감시 대상이 아닌 종목: {body.symbol}") from None

    @app.delete("/api/watch/{symbol}")
    async def watch_remove(symbol: str) -> dict:
        if not agent.remove_watch(symbol.upper()):
            raise HTTPException(404, f"추적 중이 아닌 종목: {symbol}")
        return {"removed": symbol.upper()}

    @app.get("/api/stream", response_class=EventSourceResponse)
    async def stream() -> AsyncIterable[ServerSentEvent]:
        q = agent.subscribe()
        try:
            yield ServerSentEvent(data=snapshot(), event="snapshot", retry=3000)
            while True:
                try:
                    event, data = await asyncio.wait_for(q.get(), timeout=15)
                except TimeoutError:
                    yield ServerSentEvent(comment="keepalive")
                    continue
                yield ServerSentEvent(data=data, event=event)
        finally:
            agent.unsubscribe(q)

    return app
