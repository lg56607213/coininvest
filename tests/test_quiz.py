"""차트 퀴즈 테스트. 봉은 테스트용으로 만든 값이고, quiz.json 은 실제 공개 일봉에서 만든 파일이다."""
from __future__ import annotations

import json
import random

from fastapi.testclient import TestClient

from app.api.landing import quiz_data
from app.api.quiz import QuizScores
from app.jobs.quiz_build import LEAN, signals

from test_accounts import NEW, _app

UA = {"user-agent": "Mozilla/5.0 test"}


def _bars(n=400, seed=3):
    rng, px, out = random.Random(seed), 100.0, []
    for i in range(n):
        o, px = px, px * (1 + rng.gauss(0, .04))
        out.append([i * 86_400_000, o, max(o, px) * 1.01, min(o, px) * .99, px, 1000 + rng.random() * 500])
    return out


def test_signals_do_not_look_ahead(cfg):
    c, bars = cfg.live.server.quiz, _bars()
    full = signals(bars, c)
    assert all(full[k] for k in LEAN)
    for cut in range(60, 400, 17):                       # 뒤를 잘라도 그날까지의 신호는 같다
        part = signals(bars[:cut], c)
        assert part == {k: [i for i in v if i < cut] for k, v in full.items()}


def test_quiz_file_is_balanced_and_consistent(cfg):
    d, c = quiz_data(), cfg.live.server.quiz
    assert d["horizon"] == c.horizon_days and len(d["items"]) == 10
    assert sorted((q["id"], q["move"] > 0) for q in d["items"]) == sorted((k, up) for k in LEAN for up in (True, False))
    assert len({q["coin"] for q in d["items"]}) == 10
    for q in d["items"]:
        assert len(q["bars"]) == c.show_bars + c.warm_bars + c.horizon_days
        last = q["bars"][-1 - c.horizon_days]
        assert last[0] == q["day"] and last[4] == 1000 and abs((q["bars"][-1][4] / 1000 - 1) * 100 - q["move"]) < .11
        assert abs(q["move"]) >= c.min_move_pct


def test_quiz_page_is_public_and_leads_to_signup(cfg, tmp_path):
    app, _ = _app(cfg, tmp_path)
    c = TestClient(app, follow_redirects=False, headers=UA)
    for host in ("https://www.coininvest.co.kr", "https://r.coininvest.co.kr", "http://testserver"):
        r = c.get(f"{host}/quiz")
        assert r.status_code == 200 and "7일 무료로" in r.text
    t = c.get("https://www.coininvest.co.kr/quiz").text
    assert 'href="https://r.coininvest.co.kr/signup"' in t and t.count("<td class=\"num\"><b>") == 5
    data = json.loads(t.split('id="quiz">')[1].split("</script>")[0])
    assert set(data["rules"]) == set(data["names"]) == set(LEAN)
    assert "/quiz" in c.get("https://www.coininvest.co.kr/").text
    c.post("/signup", data=NEW)
    assert "내 조건 세어 보기" in c.get("/quiz").text and "무료로 내 조건" not in c.get("/quiz").text
    assert c.post("/api/quiz", json={"score": 7}).json() == {"n": 1, "below_pct": None}
    assert c.post("/api/quiz", json={"score": 11}).status_code == 422
    assert TestClient(app).get("/api/watch").status_code == 401


def test_scores_compare_only_with_enough_answers(cfg, tmp_path):
    q = cfg.live.server.quiz.model_copy(update={"compare_min": 4, "per_ip_day": 2})
    s = QuizScores(q, tmp_path / "q.sqlite", clock=lambda: 0)
    assert s.add(5, "a") == {"n": 1, "below_pct": None}
    s.add(5, "a"), s.add(5, "a")                         # 한 주소는 하루에 두 번까지만 센다
    assert s.add(9, "b", count=False)["n"] == 2
    s.add(3, "b")
    assert s.add(8, "c") == {"n": 4, "below_pct": 75}
