"""복기노트: 투자원칙 · 매매 느낌 · 복기 · 모아 보기. 종목 가격과 글은 모두 시험용 값이다."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.diary import Diary, DiaryError
from app.api.server import create_app

from test_accounts import NEW, _login
from test_auth import _auth
from test_live_agent import _agent


class Clock:
    t = 1_800_000_000_000

    def __call__(self):
        return self.t


@pytest.fixture
def diary(cfg, tmp_path):
    d = Diary(tmp_path / "ev.sqlite", cfg.live.server.diary, Clock())
    yield d
    d.close()


def test_rules_limit_and_ended_rule_keeps_past_marks(diary):
    a, b = diary.add_rule(1, "손절가를 먼저 정한다"), diary.add_rule(1, "하루 세 번까지만")
    for bad in ("", "가" * 121, "하루 세 번까지만"):
        with pytest.raises(DiaryError):
            diary.add_rule(1, bad)
    with pytest.raises(DiaryError):
        diary.drop_rule(2, a)                                    # 남의 원칙은 내리지 못한다
    e = diary.start(1, "btcusdt", "long", 100.0)
    diary.finish(1, e, 110.0)
    diary.review(1, e, "", "", "", {a: True})
    diary.drop_rule(1, a)
    diary.drop_rule(1, b)
    v = diary.view(1)
    assert [r["id"] for r in v["rules"]] == [a] and v["rules"][0]["ended_ms"] and v["rules"][0]["kept"]["n"] == 1
    for i in range(10):
        diary.add_rule(1, f"원칙 {i}")
    with pytest.raises(DiaryError, match="10개"):
        diary.add_rule(1, "열한 번째")


def test_feelings_review_and_reopen(diary):
    r = diary.add_rule(1, "손절가를 먼저 정한다")
    e = diary.start(1, "BTCUSDT", "short", 100.0, None, "저항에서", "rush", "놓칠까 봐")
    diary.feel(1, e, "fear", "")
    with pytest.raises(DiaryError):
        diary.feel(1, e, "", " ")
    with pytest.raises(DiaryError, match="끝낸 뒤"):
        diary.review(1, e, "x", "", "", {})
    assert diary.view(1, lambda s: {"BTCUSDT": 90.0})["open"][0]["pct"] == pytest.approx(10)
    assert diary.view(1)["open"][0]["pct"] is None                # 시세가 없으면 지어내지 않는다
    with pytest.raises(DiaryError, match="빠릅니다"):
        diary.finish(1, e, 105.0, diary._clock() - 1000)
    diary.finish(1, e, 105.0, None, "regret", "")
    assert diary.view(1)["waiting"] == 1
    with pytest.raises(DiaryError):
        diary.review(1, e, "", "", "", {})
    with pytest.raises(DiaryError, match="없는 원칙"):
        diary.review(1, e, "", "", "", {diary.add_rule(2, "남의 원칙"): True})
    diary.review(1, e, "", "서둘렀다", "한 봉 기다린다", {r: False})
    v = diary.view(1)
    d = v["done"][0]
    assert d["pct"] == pytest.approx(-5) and [f["stage"] for f in d["feels"]] == ["in", "hold", "out"] and d["checks"] == {r: False}
    assert v["waiting"] == 0 and v["rules"][0]["broken"] == {"n": 1, "priced": 1, "win": 0, "avg_pct": pytest.approx(-5)}
    assert [m["mood"] for m in v["moods"]] == ["rush"]            # 들어갈 때의 기분으로 센다
    diary.reopen(1, e)
    o = diary.view(1)["open"][0]
    assert o["exit"] is None and [f["stage"] for f in o["feels"]] == ["in", "hold"] and o["bad"] == "서둘렀다"


def test_missing_price_is_not_zero_and_inputs_checked(diary):
    a, b = diary.start(1, "BTCUSDT", "long"), diary.start(1, "ETHUSDT", "long", 100.0)
    diary.finish(1, a, 120.0)
    diary.finish(1, b, 110.0)
    assert diary.view(1)["total"] == {"n": 2, "priced": 1, "win": 1, "avg_pct": pytest.approx(10)}
    for kw in ({"symbol": ""}, {"symbol": "<b>"}, {"side": "x"}, {"entry": -1.0}, {"entry": float("nan")}, {"mood": "x"}, {"entry_ms": diary._clock() + 3_600_000}, {"why": "가" * 1001}):
        with pytest.raises(DiaryError):
            diary.start(1, **({"symbol": "BTCUSDT", "side": "long"} | kw))


def test_private_to_owner_over_http(cfg, tmp_path):
    agent = _agent(cfg)
    app = create_app(agent, start_agent=False, auth=_auth(cfg))
    guest, user, admin = TestClient(app), TestClient(app), TestClient(app)
    assert user.post("/signup", data=NEW, follow_redirects=False).status_code == 303 and _login(admin).status_code == 303
    assert guest.get("/api/diary").status_code == 401 and user.get("/api/me").json()["diary"] is True
    agent.rows = {"BTCUSDT": {"symbol": "BTCUSDT", "price": 110.0}}
    rid = user.post("/api/diary/rules", json={"text": "비밀 원칙"}).json()["rules"][0]["id"]
    o = user.post("/api/diary/entries", json={"symbol": "btc", "side": "long", "entry": 100, "mood": "calm"}).json()["open"][0]
    assert o["symbol"] == "BTCUSDT" and o["pct"] == pytest.approx(10)
    url = f"/api/diary/entries/{o['id']}"
    mine = admin.get("/api/diary").json()                                                   # 관리자에게도 남의 노트는 안 보인다
    assert not mine["rules"] and not mine["open"]
    assert admin.delete(url).status_code == 422 and admin.post(url + "/finish", json={"exit": 1}).status_code == 422
    assert admin.delete(f"/api/diary/rules/{rid}").status_code == 422
    assert user.post(url + "/feels", json={"text": "흔들린다"}).status_code == 200
    assert user.post(url + "/finish", json={"exit": 120}).status_code == 200
    r = user.put(url + "/review", json={"good": "기다렸다", "checks": {str(rid): True}}).json()
    assert r["done"][0]["checks"] == {str(rid): True} and r["rules"][0]["kept"]["avg_pct"] == pytest.approx(20)
    assert user.delete(url).json()["done"] == [] and not app.state.diary._rows("SELECT 1 FROM diary_feels")
    assert "비밀 원칙" not in admin.get("/admin").text + admin.get("/api/admin/club").text
