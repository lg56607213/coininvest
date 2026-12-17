"""이용권·AI 충전(2026-12-17 지시). 가입하면 며칠 무료 → 그 뒤에는 7일 이용권이 있어야 화면을 쓴다. AI 는 충전금에서 뺀다.

- 이용 기한(`billing_accounts.until_ms`): 처음 보는 회원에게 무료 기간을 준다(승인제 때부터 있던 회원은 이 기능이 켜진 날부터 센다).
  이용권을 사면 남은 기한 뒤에 날짜를 더한다. 관리자는 기한 없이 쓴다.
- 충전금(`credit_won`): AI 를 한 번 부를 때마다 정해진 금액을 뺀다. 실패하면 돌려준다. 자기 API 키를 등록한 회원은 그 키로 부르고 빼지 않는다.
- 결제: 키움페이 상점이 StoryAI 서버(api.todayhero.co.kr) 하나에 묶여 있어 그 서버가 결제창 값과 승인 확인을 맡는다.
  이 서버는 주문을 만들고(주문번호 CW…/CC…) 요청에 서명한다(Ed25519, 개인키는 이 서버에만). 지급은 "StoryAI 에 직접 물어 PAID·금액이 맞을 때"만 한다
  — 누가 `/api/billing/notify` 를 불러도 확인 없이는 아무것도 주지 않는다.
- 금액은 모두 부가세 포함 결제 금액(원)이고 StoryAI 의 `CoinProduct` 와 같아야 한다.
"""
from __future__ import annotations

import base64
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import httpx

from app.common import actor
from app.common.config import BillingCfg

DAY_MS = 86_400_000


class BillingError(ValueError):
    """화면에 그대로 보여 줄 수 있는 한국어 안내."""


def _now() -> int:
    return int(time.time() * 1000)


def products(cfg: BillingCfg) -> dict[str, dict]:
    out = {"pass7": {"won": cfg.pass_won, "prefix": "CW", "days": cfg.pass_days, "credit": 0, "label": f"{cfg.pass_days}일 이용권"}}
    for n in cfg.credit_packs:
        out[f"credit{n}"] = {"won": n, "prefix": "CC", "days": 0, "credit": n, "label": f"AI 충전 {n:,}원"}
    return out


class StoryPay:
    """StoryAI 결제 서버 호출. 결제창 값 받기(서명한 요청)와 승인 여부 확인."""

    def __init__(self, cfg: BillingCfg, key_path: Path):
        self.c, self.key_path = cfg, key_path
        self._key = None

    def _private(self):
        from cryptography.hazmat.primitives import serialization as s
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        if self._key is None:
            if not self.key_path.exists():                # 처음 켤 때 스스로 만든다(저장소에 올리지 않음). 공개키를 StoryAI 설정에 넣어야 결제가 열린다
                self.key_path.parent.mkdir(parents=True, exist_ok=True)
                pem = Ed25519PrivateKey.generate().private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption())
                fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(pem)
            self._key = s.load_pem_private_key(self.key_path.read_bytes(), None)
        return self._key

    def public_key(self) -> str:
        from cryptography.hazmat.primitives import serialization as s
        return base64.b64encode(self._private().public_key().public_bytes(s.Encoding.DER, s.PublicFormat.SubjectPublicKeyInfo)).decode()

    def sign(self, order_no: str, login: str, product: str, amount: int, ts: int) -> str:
        return base64.b64encode(self._private().sign(f"{order_no}|{login}|{product}|{amount}|{ts}".encode())).decode()

    def prepare(self, order_no: str, login: str, product: str, amount: int, mobile: bool, method: str) -> dict:
        ts = int(time.time())
        body = {"orderNo": order_no, "login": login, "product": product, "amount": amount, "type": "M" if mobile else "P",
                "method": method, "ts": ts, "signature": self.sign(order_no, login, product, amount, ts)}
        try:
            r = httpx.post(f"{self.c.pay_base_url}/api/coin/pay/prepare", json=body, timeout=self.c.pay_timeout_sec)
            data = r.json()
        except (httpx.HTTPError, ValueError):
            raise BillingError("결제 서버에 연결하지 못했습니다. 잠시 뒤 다시 시도해 주세요") from None
        if r.status_code != 200:
            raise BillingError(data.get("message") or "지금은 결제를 열 수 없습니다. 잠시 뒤 다시 시도해 주세요")
        return data

    def status(self, order_no: str) -> dict:
        try:
            r = httpx.get(f"{self.c.pay_base_url}/api/coin/pay/status", params={"orderNo": order_no}, timeout=self.c.pay_timeout_sec)
            return r.json() if r.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            return {}


class Billing:
    def __init__(self, cfg: BillingCfg, db_path: Path, pay=None, clock=_now):
        self.c, self.pay, self._clock = cfg, pay, clock
        self.products = products(cfg)
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS billing_accounts (
              user_id INTEGER PRIMARY KEY, until_ms INTEGER NOT NULL, credit_won INTEGER NOT NULL DEFAULT 0, created_ms INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS billing_orders (
              order_no TEXT PRIMARY KEY, user_id INTEGER NOT NULL, product TEXT NOT NULL, amount INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'READY', created_ms INTEGER NOT NULL, paid_ms INTEGER);
            CREATE TABLE IF NOT EXISTS billing_ledger (
              id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, ts INTEGER NOT NULL, kind TEXT NOT NULL,
              won INTEGER NOT NULL DEFAULT 0, days REAL NOT NULL DEFAULT 0, ref TEXT NOT NULL DEFAULT '');
            CREATE INDEX IF NOT EXISTS billing_ledger_user ON billing_ledger(user_id, id);
        """)
        self.db.commit()
        self._until: dict[int, int] = {}                   # 요청마다 보는 값이라 기억해 둔다(바뀌면 지운다)

    # ---- 읽기 ------------------------------------------------------------------------
    def account(self, user_id: int) -> dict:
        """이용 기한·충전금. 처음 보는 회원이면 무료 기간을 주고 만든다."""
        with self._lock:
            r = self.db.execute("SELECT until_ms, credit_won FROM billing_accounts WHERE user_id = ?", (user_id,)).fetchone()
            if r is None:
                now = self._clock()
                until = now + int(self.c.trial_days * DAY_MS)
                self.db.execute("INSERT INTO billing_accounts (user_id, until_ms, created_ms) VALUES (?,?,?)", (user_id, until, now))
                self.db.execute("INSERT INTO billing_ledger (user_id, ts, kind, days, ref) VALUES (?,?,?,?,?)",
                                (user_id, now, "trial", self.c.trial_days, "가입 무료 기간"))
                self.db.commit()
                r = (until, 0)
        self._until[user_id] = r[0]
        return {"until_ms": r[0], "credit_won": r[1]}

    def entitled(self, user: dict) -> bool:
        if user.get("role") == "admin":
            return True
        until = self._until.get(user["id"])
        if until is None:
            until = self.account(user["id"])["until_ms"]
        return until > self._clock()

    def view(self, user: dict) -> dict:
        admin = user.get("role") == "admin"
        a = {"until_ms": None, "credit_won": 0} if admin else self.account(user["id"])
        return {"admin": admin, "active": admin or a["until_ms"] > self._clock(), "until_ms": a["until_ms"], "credit_won": a["credit_won"],
                "trial_days": self.c.trial_days, "prices": dict(self.c.ai_price_won), "methods": list(self.c.pay_methods),
                "products": [{"code": k, "label": p["label"], "won": p["won"], "kind": "pass" if p["days"] else "credit"}
                             for k, p in self.products.items()]}

    def peek(self, user_id: int) -> dict | None:
        """관리자 표용: 아직 한 번도 들어오지 않은 회원은 None(여기서 무료 기간을 시작시키지 않는다)."""
        with self._lock:
            r = self.db.execute("SELECT until_ms, credit_won FROM billing_accounts WHERE user_id = ?", (user_id,)).fetchone()
        return {"until_ms": r[0], "credit_won": r[1], "active": r[0] > self._clock()} if r else None

    def ledger(self, user_id: int, limit: int = 30) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT ts, kind, won, days, ref FROM billing_ledger WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                                   (user_id, limit)).fetchall()
        return [dict(zip(("ts", "kind", "won", "days", "ref"), r)) for r in rows]

    def balance(self, user_id: int) -> int:
        return self.account(user_id)["credit_won"]

    # ---- 쓰기 ------------------------------------------------------------------------
    def _add(self, user_id: int, kind: str, won: int = 0, days: float = 0, ref: str = "") -> None:
        """기한·충전금을 더하고 장부에 적는다(잠금 안에서 부른다). 이용권은 남은 기한 뒤에 붙인다."""
        now = self._clock()
        if days:
            self.db.execute("UPDATE billing_accounts SET until_ms = MAX(until_ms, ?) + ? WHERE user_id = ?",
                            (now if days > 0 else 0, int(days * DAY_MS), user_id))
        if won:
            self.db.execute("UPDATE billing_accounts SET credit_won = credit_won + ? WHERE user_id = ?", (won, user_id))
        self.db.execute("INSERT INTO billing_ledger (user_id, ts, kind, won, days, ref) VALUES (?,?,?,?,?,?)", (user_id, now, kind, won, days, ref))
        self._until.pop(user_id, None)

    def order(self, user: dict, product: str, method: str, mobile: bool) -> dict:
        """주문을 만들고 결제창에 보낼 값을 받아 온다."""
        p = self.products.get(product)
        if p is None:
            raise BillingError("살 수 없는 상품입니다")
        if user.get("role") == "admin":
            raise BillingError("관리자 계정은 결제가 필요 없습니다")
        if method not in self.c.pay_methods:
            raise BillingError("쓸 수 없는 결제수단입니다")
        if self.pay is None:
            raise BillingError("결제가 설정되지 않았습니다")
        self.account(user["id"])
        order_no = f"{p['prefix']}{user['id']}-{secrets.token_hex(8)}"
        with self._lock:
            self.db.execute("INSERT INTO billing_orders (order_no, user_id, product, amount, created_ms) VALUES (?,?,?,?,?)",
                            (order_no, user["id"], product, p["won"], self._clock()))
            self.db.commit()
        try:
            return self.pay.prepare(order_no, user["username"], product, p["won"], mobile, method)
        except BillingError:
            with self._lock:
                self.db.execute("UPDATE billing_orders SET status = 'FAILED' WHERE order_no = ?", (order_no,))
                self.db.commit()
            raise

    def confirm(self, order_no: str, user_id: int | None = None) -> str:
        """결제 서버에 직접 물어 승인됐으면 한 번만 지급한다. → 'paid' | 'wait' | 'none'."""
        with self._lock:
            o = self.db.execute("SELECT user_id, product, amount, status FROM billing_orders WHERE order_no = ?", (order_no or "",)).fetchone()
        if o is None or (user_id is not None and o[0] != user_id):
            return "none"
        if o[3] == "PAID":
            return "paid"
        if o[3] != "READY" or self.pay is None:
            return "none"
        st = self.pay.status(order_no)
        if st.get("status") != "PAID" or st.get("amount") != o[2] or st.get("product") != o[1]:
            return "wait"
        p = self.products.get(o[1])
        if p is None:                                      # 상품표에서 빠진 옛 상품: 결제는 됐으니 관리자가 직접 넣어 준다
            return "wait"
        with self._lock:
            cur = self.db.execute("UPDATE billing_orders SET status = 'PAID', paid_ms = ? WHERE order_no = ? AND status = 'READY'",
                                  (self._clock(), order_no))
            if cur.rowcount == 1:                          # 같은 주문은 한 번만 준다
                self._add(o[0], "buy", won=p["credit"], days=p["days"], ref=f"{p['label']} ({order_no})")
            self.db.commit()
        return "paid"

    def charge(self, user_id: int, won: int, ref: str) -> None:
        """충전금에서 뺀다. 모자라면 BillingError."""
        self.account(user_id)
        with self._lock:
            cur = self.db.execute("UPDATE billing_accounts SET credit_won = credit_won - ? WHERE user_id = ? AND credit_won >= ?", (won, user_id, won))
            if cur.rowcount != 1:
                self.db.rollback()
                raise BillingError(f"AI 충전금이 모자랍니다(1회 {won:,}원). [이용권·충전]에서 충전해 주세요")
            self.db.execute("INSERT INTO billing_ledger (user_id, ts, kind, won, ref) VALUES (?,?,?,?,?)", (user_id, self._clock(), "use", -won, ref))
            self.db.commit()

    def refund(self, user_id: int, won: int, ref: str) -> None:
        with self._lock:
            self._add(user_id, "back", won=won, ref=ref)
            self.db.commit()

    def adjust(self, user_id: int, days: float = 0, won: int = 0) -> dict:
        """관리자가 직접 더하거나 뺀다(환불 뒤 회수, 보상). 충전금은 0 아래로 내려가지 않는다."""
        a = self.account(user_id)
        if won < 0 and a["credit_won"] + won < 0:
            raise BillingError(f"충전금이 {a['credit_won']:,}원뿐입니다")
        if abs(days) > self.c.admin_max_days or abs(won) > self.c.admin_max_won:
            raise BillingError("한 번에 바꿀 수 있는 범위를 넘었습니다")
        with self._lock:
            self._add(user_id, "admin", won=won, days=days, ref="관리자 조정")
            self.db.commit()
        return self.account(user_id)


class Meter:
    """AI 를 부를 때 지금 회원(app.common.actor)의 충전금에서 뺀다. 대표 관리자(uid 0)와 서버 자체 작업은 빼지 않는다."""

    def __init__(self, billing: Billing):
        self.b = billing

    def price(self, kind: str) -> int:
        return int(self.b.c.ai_price_won[kind])

    def can_pay(self) -> bool:
        """지금 회원이 가장 싼 AI 한 번을 낼 수 있는가(자기 키가 없을 때 서버 키로 넘어갈지 정한다)."""
        u = actor.uid()
        return bool(u) and self.b.balance(u) >= min(self.b.c.ai_price_won.values())

    def note(self) -> str:
        u = actor.uid()
        if not u:
            return ""
        p = self.b.c.ai_price_won
        return f" 충전금에서 AI투자조언 1회 {p['advice']:,}원, 논의·의견 1회 {p['ask']:,}원이 빠집니다(지금 충전금 {self.b.balance(u):,}원, 실패하면 돌려드립니다)."

    def charge(self, kind: str) -> tuple[int, int, str]:
        u, won = actor.uid(), self.price(kind)
        ref = {"advice": "AI투자조언", "ask": "논의·의견"}.get(kind, kind)
        self.b.charge(u, won, ref)
        return u, won, ref

    def refund(self, fee: tuple[int, int, str]) -> None:
        self.b.refund(fee[0], fee[1], fee[2] + " 실패 환급")
