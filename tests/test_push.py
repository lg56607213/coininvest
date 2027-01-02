"""휴대폰 푸시(Web Push)와 홈 화면 아이콘 설치 파일. 전송은 모의(sender)로 대신한다 — 외부로 아무것도 보내지 않는다."""
from __future__ import annotations

import json
import struct
import time

from fastapi.testclient import TestClient

from app.api.server import STATIC, create_app
from app.live.push import PushService, host_allowed

from conftest import T0
from test_auth import PW, _auth
from test_live_agent import SYM, _agent, ticker

EP = "https://fcm.googleapis.com/fcm/send/abc123-device-one"
EP2 = "https://web.push.apple.com/QGk-device-two-xyz"
KEYS = {"p256dh": "B" + "A" * 86, "auth": "c2VjcmV0LWF1dGgtMTIz"}


class Sent:
    def __init__(self, codes: dict | None = None):
        self.codes, self.log = codes or {}, []

    def __call__(self, sub: dict, body: str) -> int:
        self.log.append((sub["endpoint"], json.loads(body)))
        return self.codes.get(sub["endpoint"], 201)


def _svc(cfg, tmp_path, sender=None):
    return PushService(cfg.live.push, tmp_path / "e.sqlite", tmp_path / "vapid.pem", sender)


def test_only_known_push_servers_are_accepted(cfg, tmp_path):
    allowed = cfg.live.push.allowed_hosts
    assert host_allowed(EP, allowed) and host_allowed(EP2, allowed)
    for bad in ("http://fcm.googleapis.com/x", "https://evil.example.com/fcm.googleapis.com", "https://127.0.0.1/x",
                "https://fcm.googleapis.com.evil.io/x", "https://notfcm.googleapis.com.io/x", "file:///etc/passwd"):
        assert not host_allowed(bad, allowed), bad
    p = _svc(cfg, tmp_path, Sent())
    try:
        p.subscribe("https://169.254.169.254/latest/meta-data", KEYS["p256dh"], KEYS["auth"])
        raise AssertionError("서버가 임의 주소를 구독으로 받았다")
    except ValueError:
        pass
    assert p.subs() == []


def test_server_key_is_created_once_and_reused(cfg, tmp_path):
    p = _svc(cfg, tmp_path)
    assert p.ready and p.public_key and (tmp_path / "vapid.pem").read_bytes().startswith(b"-----BEGIN PRIVATE KEY-----")
    import base64
    raw = base64.urlsafe_b64decode(p.public_key + "=" * (-len(p.public_key) % 4))
    assert len(raw) == 65 and raw[0] == 4                     # 브라우저가 받는 형식(압축 안 한 P-256 공개키)
    assert _svc(cfg, tmp_path).public_key == p.public_key     # 다시 켜도 같은 키(기기 구독이 유지된다)


def test_send_marks_gone_devices_and_counts(cfg, tmp_path):
    s = Sent({EP2: 410})
    p = _svc(cfg, tmp_path, s)
    p.subscribe(EP, **KEYS)
    p.subscribe(EP2, **KEYS, radar=True)
    assert p.send({"title": "t", "body": "b"}) == {"sent": 1, "failed": 0, "removed": 1}
    assert [x["endpoint"] for x in p.subs()] == [EP]          # 없어진 기기는 숨김 처리
    s.codes[EP] = 500
    assert p.send({"title": "t"}) == {"sent": 0, "failed": 1, "removed": 0} and len(p.subs()) == 1   # 일시 오류는 남겨 둔다
    p.subscribe(EP2, **KEYS)                                   # 다시 켜면 살아난다
    assert len(p.subs()) == 2 and p.unsubscribe(EP2) and not p.unsubscribe(EP2)


def test_watch_alerts_go_to_all_radar_only_to_opted_in(cfg, tmp_path):
    s = Sent()
    p = _svc(cfg, tmp_path, s)
    p.subscribe(EP, **KEYS)
    p.subscribe(EP2, **KEYS, radar=True)
    labels = {"watch_stop": "추적: 매수가 대비 손실", "rvol_1h": "거래대금 급증(1시간)"}
    p.send_events([{"symbol": "COMPUSDT", "rule": "watch_stop", "message": "매수가 11.2 대비 -8.1%", "notify": True},
                   {"symbol": "BTCUSDT", "rule": "rvol_1h", "message": "평소의 9배", "notify": True},
                   {"symbol": "ETHUSDT", "rule": "rvol_1h", "message": "약한 신호", "notify": False}], labels)
    assert [(e, d["title"]) for e, d in s.log] == [(EP, "COMP · 매수가 대비 손실"), (EP2, "COMP · 매수가 대비 손실"),
                                                   (EP2, "BTC · 거래대금 급증(1시간)")]
    d = s.log[0][1]
    assert d["url"] == "/#/s/COMPUSDT" and "매매 권유 아님" in d["body"]
    for bad in ("매도", "매수하", "확률"):
        assert bad not in d["title"] + d["body"]


def test_push_api_and_agent_hook(cfg, tmp_path):
    s = Sent()
    a = _agent(cfg)
    c = TestClient(create_app(a, start_agent=False, push=_svc(cfg, tmp_path, s)))
    st = c.get("/api/push").json()
    assert st["enabled"] and st["public_key"] and not st["subscribed"] and st["devices"] == 0
    assert c.post("/api/push/subscribe", json={"endpoint": "https://evil.example.com/push/abcdefgh", "keys": KEYS}).status_code == 422
    assert c.post("/api/push/subscribe", json={"endpoint": EP, "keys": {"p256dh": "x", "auth": "y"}}).status_code == 422
    r = c.post("/api/push/subscribe", json={"endpoint": EP, "keys": KEYS, "label": "Android"})
    assert r.status_code == 200 and r.json()["subscribed"] and r.json()["devices"] == 1
    assert c.get("/api/push", params={"endpoint": EP}).json()["subscribed"]
    assert c.post("/api/push/test").json() == {"sent": 1, "failed": 0, "removed": 0} and s.log[-1][1]["tag"] == "test"
    # 추적 알림이 생기면 푸시가 나간다(전송은 스레드라 잠깐 기다린다)
    now = T0 + 30 * 60_000
    a.state.apply(ticker(ts=now), now)
    a.tick(now)
    n = len(s.log)
    assert c.post("/api/watch", json={"symbol": SYM, "entry_price": 110}).status_code == 200      # -9% → 손실 항목 켜짐
    for _ in range(100):
        if len(s.log) > n:
            break
        time.sleep(0.02)
    assert any("매수가 대비 손실" in d["title"] and d["url"] == f"/#/s/{SYM}" for _, d in s.log[n:])
    assert c.post("/api/push/unsubscribe", json={"endpoint": EP}).json()["subscribed"] is False


def test_push_disabled_by_config(cfg, tmp_path):
    cfg.live.push.enabled = False
    p = _svc(cfg, tmp_path)
    assert not p.ready and not (tmp_path / "vapid.pem").exists()
    c = TestClient(create_app(_agent(cfg), start_agent=False, push=p))
    assert c.get("/api/push").json()["enabled"] is False and c.post("/api/push/test").status_code == 503


def test_push_api_locked_but_install_files_open(cfg, tmp_path):
    c = TestClient(create_app(_agent(cfg), start_agent=False, auth=_auth(cfg), push=_svc(cfg, tmp_path, Sent())))
    for path in ("/api/push", ):
        assert c.get(path).status_code == 401
    assert c.post("/api/push/subscribe", json={"endpoint": EP, "keys": KEYS}).status_code == 401
    assert c.post("/api/push/test").status_code == 401
    # 홈 화면 아이콘 설치에 필요한 파일은 로그인 전에도 열린다(비밀 정보 없음)
    m = c.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.json()["display"] == "standalone" and m.json()["start_url"] == "/"
    for icon in m.json()["icons"]:
        r = c.get(icon["src"])
        assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
        w, h = struct.unpack(">II", r.content[16:24])
        assert f"{w}x{h}" == icon["sizes"]
    assert c.get("/static/icons/apple-touch-icon.png").status_code == 200
    sw = c.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"] and "showNotification" in sw.text
    assert 'rel="manifest"' in c.get("/login").text and "apple-touch-icon" in c.get("/login").text
    # 그 밖의 화면 파일은 여전히 잠겨 있다
    assert c.get("/static/app.js", follow_redirects=False).status_code == 303
    assert c.get("/static/icons/../app.js", follow_redirects=False).status_code in (303, 404)
    c.post("/login", data={"username": "admin", "password": PW})
    assert c.get("/api/push").status_code == 200


def test_screen_wires_push_install_and_focus_settings():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for needle in ('rel="manifest"', "apple-touch-icon", 'id="pushCard"', 'id="homeInstall"', 'id="condEditor"', 'id="condNew"', 'id="wCond"'):
        assert needle in html, needle
    push = (STATIC / "push.js").read_text(encoding="utf-8")
    for needle in ('register("/sw.js")', "pushManager.subscribe", "/api/push/subscribe", "beforeinstallprompt", "홈 화면에 추가", "homeInstall", "KAKAOTALK", "install-close"):
        assert needle in push, needle
    trades = (STATIC / "menu-trades.js").read_text(encoding="utf-8")
    for needle in ("watchGroups", "data-key", "trail_pct", "/analysis", 'method: "PATCH"', "찾은 조건"):
        assert needle in trades, needle
    conds = (STATIC / "menu-conditions.js").read_text(encoding="utf-8")
    for needle in ("/api/conditions/preview", "/api/conditions/fields", "data-track", "data-block", 'method: "PUT"'):
        assert needle in conds, needle


def test_real_send_path_encrypts_and_signs(cfg, tmp_path):
    """모의 전송기 없이 실제 전송 코드를 로컬 수신 서버로 돌려 본다(외부 통신 없음): 본문 암호화 + 서버 키 서명."""
    import base64
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    got: dict = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got["h"] = {k.lower(): v for k, v in self.headers.items()}
            got["body"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(201)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()   # noqa: E731
        dev = ec.generate_private_key(ec.SECP256R1())                        # 기기 쪽 키(시험용)
        p256 = b64(dev.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
        p = _svc(cfg, tmp_path)
        code = p._post({"endpoint": f"http://127.0.0.1:{srv.server_port}/push/x", "p256dh": p256,
                        "auth": b64(b"0123456789abcdef")}, json.dumps({"title": "COMP 시험"}, ensure_ascii=False))
    finally:
        srv.shutdown()
    h = got["h"]
    assert code == 201 and h["content-encoding"] == "aes128gcm" and h["ttl"] == str(cfg.live.push.ttl_sec)
    assert h["authorization"].startswith("vapid t=") and f"k={p.public_key}" in h["authorization"]   # 애플·구글이 받는 방식
    assert "COMP".encode() not in got["body"]                                                          # 본문은 암호화되어 나간다


def test_alert_log_records_sent_pushes_and_seeds_from_past_events(cfg, tmp_path):
    """알림 메뉴: 보낸 알림을 기록해 최근 것부터 돌려준다. 기록이 비어 있으면 저장된 알림 대상 신호로 한 번 채운다(모의)."""
    s = Sent()
    a = _agent(cfg)
    now = int(time.time() * 1000)
    a.events.record(now - 3_600_000, SYM, "watch_loss", 1.0, "매수가 대비 -9%", 100.0, ["watch_loss"], now)
    a.events.record(now - 1_800_000, SYM, "vol_spike", 5.0, "평소의 5배", 100.0, ["vol_spike"], now)             # 규칙 1개 = 알림 대상 아님
    a.events.record(now - 900_000, SYM, "vol_spike", 5.0, "평소의 6배", 100.0, ["vol_spike", "price_5m"], now)   # 레이더 알림
    a.events.record(now - 100 * 3_600_000, SYM, "watch_loss", 1.0, "오래된 알림", 100.0, ["watch_loss"], now)     # 기간 밖
    svc = _svc(cfg, tmp_path, s)
    c = TestClient(create_app(a, start_agent=False, push=svc))
    assert c.get("/api/alerts").json()["items"] == []                                 # 그때 켜져 있던 기기가 없으면 온 알림도 없다
    svc.subscribe(EP2, KEYS["p256dh"], KEYS["auth"], radar=True)
    svc.db.execute("UPDATE push_subs SET created_ms = ?", (now - 2 * 3_600_000,))
    items = c.get("/api/alerts").json()["items"]
    assert [(i["body"].split("\n")[0], i["radar"], i["sent"]) for i in items] == [("평소의 6배", True, None), ("매수가 대비 -9%", False, None)]
    assert items[1]["url"] == f"/#/s/{SYM}"
    svc.subscribe(EP, KEYS["p256dh"], KEYS["auth"])
    svc.send({"title": "X · 조건에 맞는 종목", "body": "사용자조건2에 새로 맞음", "url": "/#/s/XUSDT", "tag": "t"})
    svc.unsubscribe(EP2)
    svc.send({"title": "레이더", "body": "b", "url": "/", "tag": "r"}, radar_only=True)                           # 받은 기기 없음 = 목록에 없음
    top = c.get("/api/alerts").json()["items"][:2]
    assert [(i["title"], i["sent"], i["radar"]) for i in top][0] == ("X · 조건에 맞는 종목", 2, False)
    assert all(i["title"] != "레이더" for i in c.get("/api/alerts").json()["items"])
    assert len(c.get("/api/alerts", params={"limit": 1}).json()["items"]) == 1
    assert TestClient(create_app(a, start_agent=False, push=svc), follow_redirects=False).get("/api/alerts").status_code == 200
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'data-tab="alerts"' in html and 'id="view-alerts"' in html and (STATIC / "menu-alerts.js").exists()


def test_alert_kinds_and_condition_auto_settings_api(cfg, tmp_path):
    """알림 탭: 종류별 켜기·끄기, 조건별 자동 조회 간격, 조건 결과 알림 문구(찾음/조회 없음/확인 실패). 전송은 모의."""
    s = Sent()
    a = _agent(cfg)
    svc = _svc(cfg, tmp_path, s)
    app = create_app(a, start_agent=False, push=svc)
    c = TestClient(app)
    svc.subscribe(EP, KEYS["p256dh"], KEYS["auth"])
    d = c.get("/api/alerts").json()
    assert {k["key"]: k["on"] for k in d["kinds"]} == {"watch": True, "advice": True, "cond": True, "level": True}
    u = {x["id"]: x for x in d["conds"]}
    assert not u["u2"]["enabled"] and u["u2"]["interval_min"] == 15 and not u["u1"]["enabled"]      # 처음부터 켜진 조건은 없다(2026-12-26)
    r = c.post("/api/alerts/cond/u1", json={"enabled": True, "interval_min": 5, "notify_empty": False})
    assert r.status_code == 200 and (r.json()["enabled"], r.json()["interval_min"], r.json()["notify_empty"]) == (True, 5, False)
    assert c.post("/api/alerts/cond/u1", json={"interval_min": 0}).status_code == 422
    assert c.post("/api/alerts/cond/zz", json={"enabled": True}).status_code == 404
    assert c.post("/api/alerts/kind", json={"kind": "nope", "on": False}).status_code == 422
    # 추적 알림을 끄면 추적 알림은 안 가고 사용자조건 알림은 간다
    assert c.post("/api/alerts/kind", json={"kind": "watch", "on": False}).json()["kinds"]["watch"] is False
    labels = {"watch_loss": "추적: 매수가 대비 손실"}
    svc.send_events([{"symbol": SYM, "rule": "watch_loss", "message": "m", "notify": True}], labels)
    assert s.log == []
    u1 = a.conds.get("u1")
    pick = {"symbol": SYM, "price": 1.0, "metrics": {"chg_5m": 0.5, "chg_1h": 2.0}}
    mk = lambda **kw: {"cond": u1, "picks": [], "new": [], "error": None, "notify_empty": True, "ts": T0} | kw
    ps = app.state.cond_payloads([mk(picks=[pick], new=[SYM]), mk(), mk(notify_empty=False), mk(error="TimeoutError: x")])
    assert [p["title"] for p in ps] == ["사용자조건1 · 1종목 조회", "사용자조건1 · 조회 없음", "사용자조건1 · 확인 실패"]
    assert "(새로)" in ps[0]["body"] and ps[0]["url"] == f"/#/s/{SYM}" and all(p["tag"] == "cond:u1" for p in ps)
    assert not any(w in p["body"] for p in ps for w in ("매수하", "매도하", "확률"))
    svc.send(ps[1], kind="cond")
    assert s.log[-1][1]["title"] == "사용자조건1 · 조회 없음"
    c.post("/api/alerts/kind", json={"kind": "cond", "on": False})
    svc.send(ps[1], kind="cond")
    assert len(s.log) == 1                                                            # 끈 종류는 보내지 않는다
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert html.index('id="view-alerts"') < html.index('id="pushCard"') < html.index('id="view-advice"')   # 켜기·끄기는 알림 탭에
