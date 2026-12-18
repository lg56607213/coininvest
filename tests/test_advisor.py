"""투자 건 논의(advisor)와 투자기법 메뉴의 추가 기법·주기별 대조. 모델 호출은 모의 클라이언트로 대신한다 — 외부로 아무것도 보내지 않는다."""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.live.advisor import GUARD, SYSTEM, AdvisorService, build_context
from app.live.analysis import fib_section, ichimoku_section, stoch_section

from conftest import T0
from test_analysis import by_key, run, series
from test_auth import _auth
from test_live_agent import SYM, _agent

KEY = "sk-ant-" + "a1B2" * 10


class FakeStream:
    def __init__(self, chunks, stop="end_turn", fail=None):
        self.chunks, self.stop, self.fail = chunks, stop, fail

    def __enter__(self):
        if self.fail:
            raise self.fail
        return self

    def __exit__(self, *a):
        return False

    @property
    def text_stream(self):
        yield from self.chunks

    def get_final_message(self):
        return SimpleNamespace(stop_reason=self.stop, model="claude-opus-5-5",
                               usage=SimpleNamespace(input_tokens=900, output_tokens=120, cache_read_input_tokens=0))


class FakeClient:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kw):
        self.calls.append(kw)
        return self.replies.pop(0)


def _svc(cfg, tmp_path, client=None, env=None):
    return AdvisorService(cfg.live.advisor, tmp_path / "e.sqlite", tmp_path / "advisor_key",
                          client_factory=lambda key: client, env={} if env is None else env)


def test_key_is_kept_out_of_status_and_validated(cfg, tmp_path):
    s = _svc(cfg, tmp_path)
    assert s.status()["ready"] is False and s.status()["key_hint"] is None
    with pytest.raises(ValueError):
        s.set_key("not-a-key")
    s.set_key(f"  {KEY}\n")
    st = s.status()
    assert st["ready"] and st["key_source"] == "file" and st["key_hint"] == "…" + KEY[-4:]
    assert KEY not in json.dumps(st, ensure_ascii=False)                 # 키 원문은 어디에도 돌려주지 않는다
    if os.name != "nt":
        assert (tmp_path / "advisor_key").stat().st_mode & 0o777 == 0o600
    assert _svc(cfg, tmp_path, env={"ANTHROPIC_API_KEY": KEY}).status()["key_source"] == "env"


def test_ask_streams_saves_and_replays_history(cfg, tmp_path):
    fc = FakeClient([FakeStream(["RSI가 과매수라 ", "식는지 보세요."]), FakeStream(["네."])])
    s = _svc(cfg, tmp_path, fc)
    assert [e for e, _ in s.ask(SYM, "어때?", "[관측 자료] x")] == ["error"]            # 키 없으면 호출하지 않는다
    assert fc.calls == [] and s.history(SYM) == []
    s.set_key(KEY)
    out = list(s.ask(SYM, " 어때? ", "[관측 자료] 현재가 100"))
    assert [e for e, _ in out] == ["delta", "delta", "done"] and out[-1][1]["usage"]["output"] == 120
    kw = fc.calls[0]
    assert kw["model"] == cfg.live.advisor.model and kw["output_config"] == {"effort": cfg.live.advisor.effort}
    assert kw["fallbacks"] == "default" and kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in kw and "temperature" not in kw
    assert kw["system"][0]["text"] == SYSTEM and kw["messages"] == [{"role": "user", "content": "[관측 자료] 현재가 100\n\n[질문]\n어때?"}]
    assert [(m["role"], m["text"]) for m in s.history(SYM)] == [("user", "어때?"), ("assistant", "RSI가 과매수라 식는지 보세요.")]
    list(s.ask(SYM, "더 볼 것은?", "[관측 자료] 현재가 101"))
    m = fc.calls[1]["messages"]                                          # 지난 대화는 글만, 관측 자료는 이번 질문에만 붙는다
    assert [x["role"] for x in m] == ["user", "assistant", "user"] and m[0]["content"] == "어때?" and "현재가 101" in m[2]["content"]
    assert s.reset(SYM) == 4 and s.history(SYM) == []                    # 새 대화 = 숨김(지우지 않음)
    assert s._con.execute("SELECT count(*) FROM advisor_msgs").fetchone()[0] == 4


def test_guard_flags_predictions_and_refusal(cfg, tmp_path):
    fc = FakeClient([FakeStream(["상승 확률은 70%입니다."]), FakeStream([], stop="refusal"), FakeStream(["확인해 보세요. 조사하세요."])])
    s = _svc(cfg, tmp_path, fc)
    s.set_key(KEY)
    assert "확률" in list(s.ask(SYM, "오를까?", "c"))[-1][1]["note"]
    assert "답하지 않았습니다" in list(s.ask(SYM, "q", "c"))[-1][1]["note"]
    assert list(s.ask(SYM, "q", "c"))[-1][1]["note"] == ""               # 평범한 답에는 경고가 붙지 않는다
    assert GUARD.search("목표가는 12달러입니다")
    assert not GUARD.search("목표가 무엇인지 먼저 정하세요") and GUARD.search("지금 매수하세요")
    assert list(s.ask(SYM, "  ", "c"))[0][0] == "error" and list(s.ask(SYM, "가" * 5000, "c"))[0][0] == "error"
    for banned in ("매매 지시는 하지 않습니다", "확률, 목표가"):
        assert banned in SYSTEM


def test_api_errors_become_messages(cfg, tmp_path):
    import anthropic
    import httpx2
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=req), body=None)
    s = _svc(cfg, tmp_path, FakeClient([FakeStream([], fail=err), FakeStream([], fail=anthropic.APIConnectionError(request=req))]))
    s.set_key(KEY)
    assert "키가 맞지 않습니다" in list(s.ask(SYM, "q", "c"))[-1][1]["message"]
    assert "연결하지 못했습니다" in list(s.ask(SYM, "q", "c"))[-1][1]["message"]


def test_context_states_missing_values_plainly():
    txt = build_context(SYM, T0, None, None, {"sections": [], "error": "데이터 지연 — 분석 불가"}, [], [], {}, {"found": False, "error": None}, 100)
    assert "실시간: 값 없음" in txt and "추적 중이 아닙니다" in txt and "분석 불가" in txt and "최근 신호] 없음" in txt
    watch = {"entry_price": 11.2, "entry_ms": T0, "pnl_pct": -3.2, "peak": 12.0, "peak_ms": T0, "note": "눌림 매수",
             "limits": {"stop_pct": 5.0}, "conditions": [{"label": "추적: 찾은 조건의 근거 변동", "on": True, "focus": True, "detail": "2/3",
                                                          "items": [{"label": "RSI ≥ 50", "ok": False, "detail": "44.1"}]}]}
    txt = build_context(SYM, T0, {"price": 10.84, "chg_1h": -1.2, "funding": 0.0001}, watch, None, None,
                        [{"ts": T0, "rule": "r", "message": "거래대금 급증"}], {"r": "급증"}, None, 100)
    assert "매수가 11.2" in txt and "메모: 눌림 매수" in txt and "RSI ≥ 50: 벗어남 (44.1)" in txt and "급증: 거래대금 급증" in txt and "매수가 대비 손실 5%" in txt and "- 찾은 조건의 근거 변동: 켜짐" in txt
    assert "5분 없음" in txt and "펀딩비 0.0100%" in txt


def test_advisor_api_flow_and_lock(cfg, tmp_path):
    a = _agent(cfg)
    a.store.upsert("kline", SYM, series(450, lambda i: 100 * 1.002 ** i))
    fc = FakeClient([FakeStream(["정리하면 ", "정배열입니다."])])
    c = TestClient(create_app(a, start_agent=False, advisor=_svc(cfg, tmp_path, fc)))
    st = c.get("/api/advisor").json()
    assert st["ready"] is False and len(st["quick"]) >= 4 and "사용료" in st["notice"]
    r = c.post(f"/api/advisor/{SYM}/ask", json={"question": "어때?"})
    assert "event: error" in r.text and fc.calls == []
    assert c.post("/api/advisor/key", json={"key": "wrong-format-key"}).status_code == 422
    assert c.post("/api/advisor/key", json={"key": KEY}).json()["ready"] is True
    r = c.post(f"/api/advisor/{SYM}/ask", json={"question": "어때?"})
    assert r.headers["content-type"].startswith("text/event-stream")
    evs = [(b.split("\n")[0][7:], json.loads(b.split("\n")[1][6:])) for b in r.text.strip().split("\n\n")]
    assert [e for e, _ in evs] == ["delta", "delta", "done"] and evs[0][1]["text"] == "정리하면 "
    sent = fc.calls[0]["messages"][-1]["content"]
    assert "[기법 분석 — 확정 1시간봉" in sent and "이동평균선" in sent and "일목균형표" in sent and "[주기별 대조" in sent
    assert [m["role"] for m in c.get(f"/api/advisor/{SYM}").json()["messages"]] == ["user", "assistant"]
    assert c.post(f"/api/advisor/{SYM}/reset").json()["hidden"] == 2
    assert c.get("/api/advisor/NOPEUSDT").status_code == 404 and c.post("/api/advisor/NOPEUSDT/ask", json={"question": "q"}).status_code == 404

    locked = TestClient(create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), advisor=_svc(cfg, tmp_path / "x", fc)))
    assert locked.get("/api/advisor").status_code == 401 and locked.get(f"/api/advisor/{SYM}").status_code == 401
    assert locked.post("/api/advisor/key", json={"key": KEY}).status_code == 401
    assert locked.post(f"/api/advisor/{SYM}/ask", json={"question": "q"}).status_code == 401
    assert locked.get(f"/api/symbol/{SYM}/frames").status_code == 401


# ---- 추가 기법 · 주기별 대조 -----------------------------------------------------------
def _o(close, spread=0.002):
    c = np.array(close, float)
    return {"open": np.r_[c[0], c[:-1]], "high": c * (1 + spread), "low": c * (1 - spread), "close": c, "turnover": np.full(len(c), 1000.0)}


def test_stochastic_ichimoku_fib_sections(cfg):
    c = cfg.live.analysis
    up = _o([100 * 1.004 ** i for i in range(200)])
    assert stoch_section(up, c)["tone"] == "hot" and "과매수" in stoch_section(up, c)["state"]
    assert ichimoku_section(up, c)["state"].startswith("종가가 구름 위") and ichimoku_section(up, c)["tone"] == "up"
    dn = _o([100 * 0.996 ** i for i in range(200)])
    assert stoch_section(dn, c)["tone"] == "cold" and ichimoku_section(dn, c)["tone"] == "down"
    assert stoch_section(_o([100.0] * 10), c)["state"] == "판단 불가" and ichimoku_section(_o([100.0] * 50), c)["state"] == "판단 불가"
    flat = {k: np.full(60, 100.0) for k in ("open", "high", "low", "close", "turnover")}
    assert stoch_section(flat, c)["state"] == "판단 불가"                  # 고가=저가면 값을 지어내지 않는다
    # 100→120 상승 뒤 110까지 내려옴 = 50% 되돌림, 그 뒤 저점 확정을 위해 살짝 반등
    px = list(np.linspace(100, 120, 21)) + list(np.linspace(119, 110, 10))
    f = fib_section(_o(px, 0), c)
    assert f["state"].startswith("중간 되돌림") or f["state"] == "판단 불가"
    px = [130, 120, 110, 100] + list(np.linspace(101, 120, 20)) + [118, 116, 114, 113.9]     # 고→저 100→고 120(확정)→지금 113.9
    f = fib_section(_o(px, 0), c)
    assert f["key"] == "fib" and "직전 상승 구간 100" in f["facts"][0] and "30% 되돌림" in f["facts"][0] and f["state"].startswith("얕은 되돌림")
    assert "38.2%" in f["facts"][1] and fib_section(_o([100.0, 100.5, 101]), c)["state"] == "판단 불가"


def test_uptrend_sections_and_frames_api(cfg):
    s = by_key(run(cfg, lambda i: 100 * 1.004 ** i))
    assert s["stoch"]["tone"] == "hot" and s["ichimoku"]["tone"] == "up" and s["fib"]["key"] == "fib"
    a = _agent(cfg)
    a.store.upsert("kline", SYM, series(450, lambda i: 100 * 1.002 ** i))
    c = TestClient(create_app(a, start_agent=False))
    d = c.get(f"/api/symbol/{SYM}/frames").json()
    assert [f["interval"] for f in d["frames"]] == cfg.live.analysis.frames
    h1 = next(f for f in d["frames"] if f["interval"] == "60")
    assert h1["error"] is None and set(h1["cells"]) == {"ma", "bb", "rsi", "macd", "stoch", "ichimoku"} and h1["cells"]["ma"]["tone"] in ("up", "down", "neutral", "na")
    for f in d["frames"]:                                               # 다른 주기는 모의 거래소 응답에 따라 값 또는 사유가 온다(빈칸 없음)
        assert f["error"] or f["cells"]
    assert c.get("/api/symbol/NOPEUSDT/frames").status_code == 404


# ---- 자동 의견(알림·추적 등록·[의견 받기]) -------------------------------------------------
def _auto(cfg, tmp_path, replies, watched=(SYM,)):
    from app.live.advisor import AutoAdvisor
    fc = FakeClient(replies)
    s = _svc(cfg, tmp_path, fc)
    done: list[dict] = []
    return s, fc, done, AutoAdvisor(s, lambda sym: f"[관측 자료] {sym}", done.append, lambda: set(watched), {"vol_spike": "거래대금 급증"})


def _ev(sym=SYM, notify=True, rule="vol_spike", msg="평소의 5.2배"):
    return {"symbol": sym, "rule": rule, "message": msg, "notify": notify}


def test_auto_opinion_on_alert_respects_scope_cooldown_and_cap(cfg, tmp_path):
    s, fc, done, auto = _auto(cfg, tmp_path, [FakeStream(["거래대금이 늘었지만 ", "OI는 그대로입니다."]), FakeStream(["둘째"])])
    auto.on_events([_ev()], now=T0)
    auto.drain()
    assert fc.calls == [] and done == []                                  # 키가 없으면 부르지 않는다
    s.set_key(KEY)
    auto.on_events([_ev(notify=False)], now=T0)                           # 알림 대상이 아닌 신호
    auto.on_events([_ev(sym="OTHERUSDT")], now=T0)                        # 기본 범위(watch): 추적 중이 아닌 종목
    auto.drain()
    assert fc.calls == []
    auto.on_events([_ev(), _ev(rule="watch_stop", msg="매수가 대비 -5%")], now=T0)   # 같은 종목 알림 둘 → 한 번만 묻는다
    auto.drain()
    assert len(fc.calls) == 1 and len(done) == 1
    q = fc.calls[0]["messages"][-1]["content"]
    assert "거래대금 급증: 평소의 5.2배" in q and "매수가 대비 -5%" in q and "[관측 자료]" in q
    assert done[0] | {"ts": 0, "id": 0} == {"symbol": SYM, "kind": "alert", "id": 0, "text": "거래대금이 늘었지만 OI는 그대로입니다.",
                                            "note": "", "error": None, "ts": 0}
    assert [m["kind"] for m in s.history(SYM)] == ["alert", "alert"] and s.latest([SYM, "X"])[SYM]["kind"] == "alert"
    cool = int(cfg.live.advisor.auto.cooldown_min * 60_000)
    assert "간격" in auto.request(SYM, "alert", now=T0 + cool - 1)["reason"]          # 같은 종목 최소 간격
    assert auto.request(SYM, "review", now=T0 + 1)["queued"] is True                   # 직접 누른 것은 간격·상한 밖
    auto.drain()
    assert done[-1]["kind"] == "review" and s.auto_status(T0 + 2)["used_24h"] == 1     # review 는 사용량에 세지 않는다
    for i in range(cfg.live.advisor.auto.daily_max):                                  # 24시간 상한
        s._save(f"S{i}USDT", "user", "q", T0 + 10, kind="alert")
    assert "상한" in auto.request(SYM, "alert", now=T0 + cool + 10)["reason"]
    assert s.set_auto(enabled=False)["enabled"] is False
    auto.on_events([_ev()], now=T0 + 10 * cool)
    auto.drain()
    assert len(fc.calls) == 2                                                          # 꺼 두면 알림이 와도 부르지 않는다
    with pytest.raises(ValueError):
        s.set_auto(scope="everything")
    assert s.set_auto(enabled=True, scope="all")["scope"] == "all" and _svc(cfg, tmp_path, fc).auto_settings()["scope"] == "all"
    auto.close()


def test_auto_opinion_reports_errors_and_scope_all(cfg, tmp_path):
    import anthropic, httpx2
    resp = httpx2.Response(401, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    bad = anthropic.AuthenticationError("bad", response=resp, body=None)
    s, fc, done, auto = _auto(cfg, tmp_path, [FakeStream([], fail=bad), FakeStream(["레이더 의견"])], watched=())
    s.set_key(KEY)
    s.set_auto(scope="all")
    auto.on_events([_ev()], now=T0)                                       # 범위 all: 추적 중이 아니어도 묻는다
    auto.drain()
    assert done[0]["error"] and "키" in done[0]["error"] and done[0]["text"] == ""      # 실패는 숨기지 않고 알린다
    auto.on_events([_ev(sym="BBBUSDT")], now=T0)
    auto.drain()
    assert done[1]["text"] == "레이더 의견" and done[1]["error"] is None
    auto.close()


def test_advisor_auto_api_push_and_lock(cfg, tmp_path):
    a = _agent(cfg)
    a.store.upsert("kline", SYM, series(450, lambda i: 100 * 1.002 ** i))
    fc = FakeClient([FakeStream(["등록 의견"]), FakeStream(["점검 의견"])])
    svc = _svc(cfg, tmp_path, fc)
    sent: list[dict] = []
    push = SimpleNamespace(ready=True, log_count=lambda: 1, send=lambda payload, radar_only=False, kind=None: sent.append(payload | {"radar_only": radar_only}),
                           send_events=lambda evs, labels: None, status=lambda e=None: {})
    app = create_app(a, start_agent=False, advisor=svc, push=push)
    c, auto = TestClient(app), app.state.advisor_auto
    got: list = []
    a._broadcast = lambda ev, data: got.append((ev, data))
    d = c.get("/api/advisor/latest").json()
    assert d == {"latest": {}, "pending": [], "ready": False, "auto": d["auto"]} and d["auto"]["scope"] == "watch"
    assert c.post(f"/api/advisor/{SYM}/review").status_code == 404                      # 추적 중이 아님
    svc.set_key(KEY)
    assert c.post("/api/watch", json={"symbol": SYM, "entry_price": 100}).status_code == 200
    auto.drain()                                                                       # 등록 → 첫 의견
    adv = [d for e, d in got if e == "advisor"]
    assert len(adv) == 1 and adv[0]["kind"] in ("add", "alert") and adv[0]["text"] == "등록 의견"
    assert "[사용자의 추적] 매수가 100" in fc.calls[0]["messages"][-1]["content"]
    assert len(sent) == 1 and sent[0]["title"].endswith("에이전트 의견") and "매매 권유 아님" in sent[0]["body"] and sent[0]["radar_only"] is False
    assert c.post(f"/api/advisor/{SYM}/review").json() == {"queued": True, "reason": ""}
    auto.drain()
    assert len(sent) == 1                                                              # 직접 누른 의견은 휴대폰으로 보내지 않는다
    d = c.get("/api/advisor/latest").json()
    assert d["latest"][SYM]["text"] == "점검 의견" and d["latest"][SYM]["kind"] == "review" and d["ready"] and d["auto"]["used_24h"] == 1
    assert c.post("/api/advisor/auto", json={"scope": "nope"}).status_code == 422
    assert c.post("/api/advisor/auto", json={"enabled": False}).json()["enabled"] is False
    st = c.get("/api/advisor/latest").json()["auto"]                 # 켜면 드는 사용료 안내(1회 추정 × 하루 상한)
    assert st["est_won"] == cfg.live.advisor.auto.est_won_per_call and st["est_day_won"] == st["est_won"] * st["daily_max"] and st["member"] is False
    assert c.get("/api/advisor").json()["auto"]["enabled"] is False
    auto.close()

    locked = TestClient(create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), advisor=_svc(cfg, tmp_path / "y", fc)))
    assert locked.get("/api/advisor/latest").status_code == 401 and locked.post("/api/advisor/auto", json={}).status_code == 401
    assert locked.post(f"/api/advisor/{SYM}/review").status_code == 401


def test_ta_opinion_api_reuses_fresh_and_forces(cfg, tmp_path):
    a = _agent(cfg)
    a.store.upsert("kline", SYM, series(450, lambda i: 100 * 1.002 ** i))
    fc = FakeClient([FakeStream(["정배열이지만 ", "RSI는 과매수입니다."]), FakeStream(["다시 본 의견"])])
    svc = _svc(cfg, tmp_path, fc)
    app = create_app(a, start_agent=False, advisor=svc)
    c, auto = TestClient(app), app.state.advisor_auto
    d = c.get(f"/api/advisor/{SYM}/opinion").json()
    assert d["latest"] is None and d["ready"] is False and d["fresh"] is False
    assert c.post(f"/api/advisor/{SYM}/opinion", json={}).json()["queued"] is False and fc.calls == []     # 키 없음 → 부르지 않는다
    svc.set_key(KEY)
    svc.set_auto(enabled=False)                                          # 자동 의견을 꺼도 직접 고른 분석 의견은 받는다
    r = c.post(f"/api/advisor/{SYM}/opinion", json={}).json()
    assert r["queued"] is True and r["pending"] is True
    auto.drain()
    sent = fc.calls[0]["messages"][-1]["content"]
    assert "[기법 분석 — 확정 1시간봉" in sent and "[주기별 대조" in sent and "분석 의견" in sent
    d = c.get(f"/api/advisor/{SYM}/opinion").json()
    assert d["latest"]["text"] == "정배열이지만 RSI는 과매수입니다." and d["latest"]["kind"] == "ta" and d["fresh"] and not d["pending"]
    r = c.post(f"/api/advisor/{SYM}/opinion", json={}).json()            # 방금 받은 것이 있으면 다시 부르지 않는다
    assert r["queued"] is False and r["fresh"] and len(fc.calls) == 1
    assert c.post(f"/api/advisor/{SYM}/opinion", json={"force": True}).json()["queued"] is True
    auto.drain()
    assert c.get(f"/api/advisor/{SYM}/opinion").json()["latest"]["text"] == "다시 본 의견"
    assert svc.auto_status()["used_24h"] == 0                            # 직접 부른 것은 자동 의견 상한에 세지 않는다
    assert c.get("/api/advisor/NOPEUSDT/opinion").status_code == 404
    auto.close()
    locked = TestClient(create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), advisor=_svc(cfg, tmp_path / "z", fc)))
    assert locked.get(f"/api/advisor/{SYM}/opinion").status_code == 401 and locked.post(f"/api/advisor/{SYM}/opinion", json={}).status_code == 401
