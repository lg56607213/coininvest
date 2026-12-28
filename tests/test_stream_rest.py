"""보고 있지 않은 화면은 시세 표를 쉬고, 신호는 계속 받고, 다시 보면 지금 값을 받는다. 화면이 열려 있어도 서버가 바로 꺼진다."""
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.common import actor
from app.common.config import load_config
from test_live_agent import SYM, T0, _agent, ticker


def drain(q) -> list[tuple]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def test_hidden_screen_rests_and_catches_up(cfg):
    a = _agent(cfg)
    a.state.apply(ticker(ts=T0), T0)
    seen, hid = a.subscribe(), a.subscribe()
    sid = a.name_stream(hid)
    client = TestClient(create_app(a, start_agent=False))
    assert client.post("/api/stream/view", json={"id": sid, "hidden": True}).status_code == 200
    a.tick(T0 + 1000)
    a._broadcast("signals", [{"rule": "x"}])
    assert {"rows", "status", "signals"} <= {e for e, _ in drain(seen)}
    assert [e for e, _ in drain(hid)] == ["signals"]                 # 신호는 가려져 있어도 온다
    assert SYM in a.rows                                             # 감시는 쉬지 않는다

    assert client.post("/api/stream/view", json={"id": sid, "hidden": False}).status_code == 200
    got = dict(drain(hid))
    assert got["rows"] == list(a.rows.values()) and {"watch", "status"} <= set(got)
    a._broadcast("rows", [])
    assert [e for e, _ in drain(hid)] == ["rows"]


def test_only_own_live_stream_can_rest(cfg):
    a = _agent(cfg)
    q = a.subscribe()
    sid = a.name_stream(q)
    with actor.scope(7):
        assert a.rest_stream(sid, True) is False
    assert a.rest_stream("nope-nope", True) is False and not a._resting
    assert a.rest_stream(sid, True) is True
    a.unsubscribe(q)
    assert not a._resting and not a._sub_id and a.rest_stream(sid, False) is False


def test_shutdown_does_not_wait_for_open_screens():
    assert 0 < load_config().live.server.shutdown_wait_sec <= 10
