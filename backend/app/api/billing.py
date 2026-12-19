"""이용권·AI 충전(2026-12-17 지시). 가입하면 며칠 무료 → 그 뒤에는 7일 이용권이 있어야 화면을 쓴다. AI 는 충전금에서 뺀다.

- 이용 기한(`billing_accounts.until_ms`): 처음 보는 회원에게 무료 기간을 준다(승인제 때부터 있던 회원은 이 기능이 켜진 날부터 센다).
  이용권을 사면 남은 기한 뒤에 날짜를 더한다. 관리자는 기한 없이 쓴다.
- 충전금(`credit_won`): AI 를 한 번 부를 때마다 정해진 금액을 뺀다. 실패하면 돌려준다. 자기 API 키를 등록한 회원은 그 키로 부르고 빼지 않는다.
- 결제: 키움페이 상점이 StoryAI 서버(api.todayhero.co.kr) 하나에 묶여 있어 그 서버가 결제창 값과 승인 확인을 맡는다.
  이 서버는 주문을 만들고(주문번호 CW…/CC…) 요청에 서명한다(Ed25519, 개인키는 이 서버에만). 지급은 "StoryAI 에 직접 물어 PAID·금액이 맞을 때"만 한다
  — 누가 `/api/billing/notify` 를 불러도 확인 없이는 아무것도 주지 않는다.
- 금액은 모두 부가세 포함 결제 금액(원)이고 StoryAI 의 `CoinProduct` 와 같아야 한다.
- 환불(2026-12-17 지시): 결제해서 충전한 예치금 중 쓰지 않은 금액만 환불 요청할 수 있다(이용권·관리자가 넣어 준 금액은 제외).
  요청하면 그 금액을 충전금에서 묶어 두고(빼 두고) 결제 서버를 통해 담당자 메일로 보낸다. 담당자가 결제를 취소한 뒤 관리자 페이지에서
  [환불 완료]를 누르고, 거절하면 묶어 둔 금액을 돌려준다.
  거래수수료(2026-12-19 지시): 실제 환불액 = 요청 금액 − refund_fee_won(1,000원). 충전금에서는 요청 금액 전부를 뺀다.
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
KST_MS = 9 * 3_600_000               # 관리자 집계의 하루는 KST 기준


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

    def refund_request(self, req_no: str, login: str, amount: int, detail: str) -> None:
        """충전금 환불 요청을 결제 서버에 보낸다 → 담당자 메일. 실패하면 BillingError."""
        ts = int(time.time())
        body = {"reqNo": req_no, "login": login, "amount": amount, "ts": ts, "detail": detail,
                "signature": self.sign(req_no, login, "refund", amount, ts)}
        try:
            r = httpx.post(f"{self.c.pay_base_url}/api/coin/refund-request", json=body, timeout=self.c.pay_timeout_sec)
        except httpx.HTTPError:
            r = None
        if r is None or r.status_code != 200:
            raise BillingError(f"환불 요청을 보내지 못했습니다. 잠시 뒤 다시 시도하거나 {self.c.refund_mail} 로 아이디와 함께 알려 주세요")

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
            CREATE TABLE IF NOT EXISTS billing_refunds (
              req_no TEXT PRIMARY KEY, user_id INTEGER NOT NULL, amount INTEGER NOT NULL,
              status TEXT NOT NULL DEFAULT 'REQUESTED', created_ms INTEGER NOT NULL, done_ms INTEGER, detail TEXT NOT NULL DEFAULT '');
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
        plan = "admin" if admin else ("pass" if self._has_pass(user["id"]) else "trial")
        return {"admin": admin, "plan": plan, "active": admin or a["until_ms"] > self._clock(), "until_ms": a["until_ms"], "credit_won": a["credit_won"],
                "trial_days": self.c.trial_days, "prices": dict(self.c.ai_price_won), "methods": list(self.c.pay_methods),
                "refundable_won": 0 if admin else self.refundable(user["id"]), "refund_open": None if admin else self.open_refund(user["id"]),
                "refund_mail": self.c.refund_mail, "refund_days": self.c.refund_business_days, "refund_fee": self.c.refund_fee_won,
                "products": [{"code": k, "label": p["label"], "won": p["won"], "kind": "pass" if p["days"] else "credit"}
                             for k, p in self.products.items()]}

    def _has_pass(self, user_id: int) -> bool:
        """이용권을 산 적이 있는가(있으면 '구독 중', 없으면 무료 '체험판')."""
        with self._lock:
            return self.db.execute("SELECT 1 FROM billing_orders WHERE user_id = ? AND status = 'PAID' AND product = 'pass7' LIMIT 1",
                                   (user_id,)).fetchone() is not None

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

    # ---- 충전금 환불 ----------------------------------------------------------------------
    def _paid_credit(self, user_id: int) -> list[tuple]:
        rows = self.db.execute("SELECT order_no, amount, paid_ms, product FROM billing_orders WHERE user_id = ? AND status = 'PAID' ORDER BY paid_ms",
                               (user_id,)).fetchall()
        return [r for r in rows if self.products.get(r[3], {}).get("credit")]

    def refundable(self, user_id: int) -> int:
        """환불할 수 있는 금액 = 지금 충전금과 (결제로 충전한 금액 − 이미 환불 요청한 금액) 중 작은 쪽."""
        bal = self.account(user_id)["credit_won"]
        with self._lock:
            paid = sum(r[1] for r in self._paid_credit(user_id))
            asked = self.db.execute("SELECT COALESCE(SUM(amount), 0) FROM billing_refunds WHERE user_id = ? AND status IN ('REQUESTED', 'DONE')",
                                    (user_id,)).fetchone()[0]
        return max(0, min(bal, paid - asked))

    def open_refund(self, user_id: int) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT req_no, amount, created_ms FROM billing_refunds WHERE user_id = ? AND status = 'REQUESTED'",
                                (user_id,)).fetchone()
        return {"req_no": r[0], "amount": r[1], "created_ms": r[2]} if r else None

    def request_refund(self, user: dict, name: str = "") -> dict:
        """쓰지 않은 유료 충전금 전부를 환불 요청한다. 금액은 바로 충전금에서 빼 두고, 보내지 못하면 되돌린다."""
        if user.get("role") == "admin":
            raise BillingError("관리자 계정은 환불할 충전금이 없습니다")
        if self.pay is None:
            raise BillingError("결제가 설정되지 않았습니다")
        uid = user["id"]
        if self.open_refund(uid):
            raise BillingError("처리 중인 환불 요청이 있습니다. 끝난 뒤 다시 요청해 주세요")
        amount = self.refundable(uid)
        if amount <= 0:
            raise BillingError("환불할 수 있는 충전금이 없습니다(결제로 충전한 금액 중 쓰지 않은 금액만 환불됩니다)")
        fee = self.c.refund_fee_won
        if amount <= fee:
            raise BillingError(f"환불 가능 충전금 {amount:,}원이 거래수수료 {fee:,}원 이하라 환불할 금액이 없습니다")
        now, req_no = self._clock(), f"CR{uid}-{secrets.token_hex(8)}"
        with self._lock:
            orders = self._paid_credit(uid)
        kst = lambda ms: time.strftime("%Y-%m-%d %H:%M", time.gmtime(ms / 1000 + 9 * 3600))
        detail = (f"회원 이름: {name or '-'} (회원 번호 {uid})\n요청 시각: {kst(now)} (KST)\n"
                  f"환불 요청 충전금 {amount:,}원 − 거래수수료 {fee:,}원 = 실제 환불(결제 취소) 금액 {amount - fee:,}원\n"
                  "결제로 충전한 내역(취소할 결제를 여기서 고르세요):\n"
                  + "\n".join(f"  - {o[0]} · {o[1]:,}원 · {kst(o[2])}" for o in orders))
        with self._lock:
            cur = self.db.execute("UPDATE billing_accounts SET credit_won = credit_won - ? WHERE user_id = ? AND credit_won >= ?", (amount, uid, amount))
            if cur.rowcount != 1:
                self.db.rollback()
                raise BillingError("충전금이 바뀌었습니다. 새로 고친 뒤 다시 요청해 주세요")
            self.db.execute("INSERT INTO billing_ledger (user_id, ts, kind, won, ref) VALUES (?,?,?,?,?)", (uid, now, "refund", -amount, f"환불 요청 ({req_no})"))
            self.db.execute("INSERT INTO billing_refunds (req_no, user_id, amount, created_ms, detail) VALUES (?,?,?,?,?)", (req_no, uid, amount, now, detail))
            self.db.commit()
        try:
            self.pay.refund_request(req_no, user["username"], amount, detail)
        except BillingError:
            with self._lock:
                self.db.execute("UPDATE billing_refunds SET status = 'FAILED', done_ms = ? WHERE req_no = ?", (self._clock(), req_no))
                self._add(uid, "back", won=amount, ref="환불 요청을 보내지 못해 되돌림")
                self.db.commit()
            raise
        return {"req_no": req_no, "amount": amount, "fee": fee, "net": amount - fee}

    def refunds(self, limit: int = 50) -> list[dict]:
        """관리자 표: 처리 중인 것 먼저, 그다음 최근 것."""
        with self._lock:
            rows = self.db.execute("SELECT req_no, user_id, amount, status, created_ms, done_ms, detail FROM billing_refunds "
                                   "WHERE status != 'FAILED' ORDER BY status != 'REQUESTED', created_ms DESC LIMIT ?", (limit,)).fetchall()
        return [dict(zip(("req_no", "user_id", "amount", "status", "created_ms", "done_ms", "detail"), r)) for r in rows]

    # ---- 관리자 대시보드 --------------------------------------------------------------------
    def overview(self, days: int = 14) -> dict:
        """관리자 화면용 집계. 날짜는 KST 기준 하루 단위. 금액은 결제 완료(PAID) 주문만 센다(환불로 취소한 금액은 빼지 않는다 —
        취소는 결제 서버에서 하고 여기에는 환불 요청 기록만 있다)."""
        now = self._clock()
        day0 = (now + KST_MS) // DAY_MS                     # 오늘(KST)의 날 번호
        start = lambda d: d * DAY_MS - KST_MS               # 그 날 0시(KST)의 시각
        kind = lambda code: "pass" if self.products.get(code, {}).get("days") else "credit"
        label = lambda code: self.products.get(code, {}).get("label", code)
        with self._lock:
            paid = self.db.execute("SELECT order_no, user_id, product, amount, paid_ms FROM billing_orders WHERE status = 'PAID' "
                                   "ORDER BY paid_ms DESC, rowid DESC").fetchall()
            stuck = self.db.execute("SELECT order_no, user_id, product, amount, created_ms FROM billing_orders WHERE status = 'READY' "
                                    "AND created_ms < ? AND created_ms > ? ORDER BY created_ms DESC, rowid DESC LIMIT 100",
                                    (now - self.c.stuck_order_min * 60_000, now - self.c.stuck_order_days * DAY_MS)).fetchall()
            accts = self.db.execute("SELECT user_id, until_ms, credit_won FROM billing_accounts").fetchall()
            use = self.db.execute("SELECT user_id, ts, won, kind, ref FROM billing_ledger WHERE kind = 'use' "
                                  "OR (kind = 'back' AND ref LIKE '%실패 환급')").fetchall()
            pending = self.db.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM billing_refunds WHERE status = 'REQUESTED'").fetchone()
        sums = {k: {"won": 0, "n": 0, "pass_won": 0, "credit_won": 0} for k in ("today", "d7", "d30", "all")}
        series = [{"day": start(day0 - i), "won": 0, "n": 0} for i in range(days - 1, -1, -1)]
        per_user: dict[int, dict] = {}
        for no, uid, code, amount, ts in paid:
            ago = day0 - (ts + KST_MS) // DAY_MS
            for key, lim in (("today", 0), ("d7", 6), ("d30", 29), ("all", 10 ** 9)):
                if ago <= lim:
                    s = sums[key]
                    s["won"] += amount
                    s["n"] += 1
                    s[kind(code) + "_won"] += amount
            if 0 <= ago < days:
                series[days - 1 - ago]["won"] += amount
                series[days - 1 - ago]["n"] += 1
            u = per_user.setdefault(uid, {"paid_won": 0, "paid_n": 0, "passes": 0, "ai_n": 0, "ai_won": 0})
            u["paid_won"] += amount
            u["paid_n"] += 1
            u["passes"] += kind(code) == "pass"
        ai = {"d7_n": 0, "d7_won": 0, "all_n": 0, "all_won": 0}
        for uid, ts, won, k, _ref in use:                   # 실패해서 돌려준 호출은 횟수·금액에서 뺀다
            n = 1 if k == "use" else -1
            u = per_user.setdefault(uid, {"paid_won": 0, "paid_n": 0, "passes": 0, "ai_n": 0, "ai_won": 0})
            u["ai_n"] += n
            u["ai_won"] -= won
            ai["all_n"] += n
            ai["all_won"] -= won
            if day0 - (ts + KST_MS) // DAY_MS <= 6:
                ai["d7_n"] += n
                ai["d7_won"] -= won
        accounts = {uid: {"until_ms": until, "credit_won": credit, "active": until > now, "days_left": round((until - now) / DAY_MS, 1)}
                    for uid, until, credit in accts}
        return {"now": now, "sums": sums, "series": series, "ai": ai, "per_user": per_user, "accounts": accounts,
                "credit_total": sum(a["credit_won"] for a in accounts.values()),
                "refund_pending": {"n": pending[0], "won": pending[1]},
                "paid": [{"order_no": no, "user_id": uid, "product": label(code), "kind": kind(code), "amount": amount, "paid_ms": ts}
                         for no, uid, code, amount, ts in paid[:200]],
                "stuck": [{"order_no": no, "user_id": uid, "product": label(code), "amount": amount, "created_ms": ts}
                          for no, uid, code, amount, ts in stuck],
                "expiring_days": self.c.expiring_days, "stuck_min": self.c.stuck_order_min}

    def history(self, user_id: int, limit: int = 100) -> dict:
        """한 회원의 장부와 주문(관리자 화면 '내역')."""
        with self._lock:
            orders = self.db.execute("SELECT order_no, product, amount, status, created_ms, paid_ms FROM billing_orders WHERE user_id = ? "
                                     "ORDER BY created_ms DESC LIMIT ?", (user_id, limit)).fetchall()
        return {"ledger": self.ledger(user_id, limit),
                "orders": [{"order_no": o[0], "product": self.products.get(o[1], {}).get("label", o[1]), "amount": o[2], "status": o[3],
                            "created_ms": o[4], "paid_ms": o[5]} for o in orders]}

    def decide_refund(self, req_no: str, done: bool) -> None:
        """done: 결제를 취소(환불)했다. 거절: 묶어 둔 충전금을 회원에게 돌려준다."""
        with self._lock:
            r = self.db.execute("SELECT user_id, amount FROM billing_refunds WHERE req_no = ? AND status = 'REQUESTED'", (req_no,)).fetchone()
            if r is None:
                raise BillingError("처리할 환불 요청이 없습니다")
            self.db.execute("UPDATE billing_refunds SET status = ?, done_ms = ? WHERE req_no = ?", ("DONE" if done else "REJECTED", self._clock(), req_no))
            if not done:
                self._add(r[0], "back", won=r[1], ref=f"환불 요청 거절로 되돌림 ({req_no})")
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
        return (f" 이용료는 충전금에서 부과됩니다: AI투자조언 1회 {p['advice']:,}원, 논의·의견 1회 {p['ask']:,}원"
                f"(지금 충전금 {self.b.balance(u):,}원, 답을 받지 못하면 돌려드립니다).")

    def info(self) -> dict:
        """화면용: 지금 충전금과 1회 가격."""
        u = actor.uid()
        return {"credit_won": self.b.balance(u) if u else 0, "prices": dict(self.b.c.ai_price_won), "subscribe": "/subscribe"}

    def charge(self, kind: str) -> tuple[int, int, str]:
        u, won = actor.uid(), self.price(kind)
        ref = {"advice": "AI투자조언", "ask": "논의·의견"}.get(kind, kind)
        self.b.charge(u, won, ref)
        return u, won, ref

    def refund(self, fee: tuple[int, int, str]) -> None:
        self.b.refund(fee[0], fee[1], fee[2] + " 실패 환급")
