"""투자 건 논의·조언 (GET/POST /api/advisor…). 사용자의 2026-12-12 지시: "투자건에 대한 실시간 논의",
"agent가 조언도 해주거나 생각에 빠진 부분이 있으면 보충".

- 수치는 감시 엔진이 계산한 관측값만 문맥으로 넘긴다. 모델은 설명·빠진 점·반대 근거·확인할 것을 말한다.
- 매매 지시, 확률·목표가 같은 예측 수치는 요청하지 않으며(시스템 프롬프트), 답에 섞이면 화면에 경고를 붙인다.
- 유료 API(Anthropic). 키는 환경변수 ANTHROPIC_API_KEY 또는 상태 폴더의 권한 600 파일에만 둔다(저장소·로그에 남기지 않는다).
- 대화는 events.sqlite 의 advisor_msgs 표에 남기고, '새 대화'는 지우지 않고 숨긴다.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic

from app.common.actor import ACTOR, key_owner, uid
from app.common.config import AdvisorCfg
from app.common.timeutil import now_ms

log = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM = """당신은 한 개인 투자자가 쓰는 코인 실시간 감시 화면 안의 논의 상대입니다. 사용자는 Bybit USDT 무기한 종목을 자기 판단으로 매매하고, \
이 화면은 주문을 하지 않습니다. 사용자가 바라는 것은 대신 결정해 주는 사람이 아니라, 자기 생각에서 빠진 부분을 짚어 주고 반대 근거와 \
더 확인할 것을 알려 주는 동료입니다.

질문마다 [관측 자료]가 함께 옵니다. 감시 엔진이 방금 계산한 값이며 당신이 가진 유일한 시장 정보입니다.
- 수치는 [관측 자료]에 있는 것만 인용합니다. 자료에 없는 것(뉴스, 온체인, 다른 거래소, 거시 일정, 자료 시각 이후의 움직임)은 \
모른다고 말하고, 필요하면 사용자가 어디서 확인하면 되는지 알려 줍니다.
- 자료의 "통념"은 그 기법이 보통 어떻게 읽히는지일 뿐 검증된 사실이 아닙니다. 기법끼리 엇갈리면 엇갈린다고 말합니다.
- '판단 불가'나 값이 없는 항목은 추측으로 채우지 않습니다.

하지 않는 것과 그 이유:
- "사라", "팔아라", "지금 들어가라" 같은 매매 지시는 하지 않습니다. 결정은 사용자의 몫입니다. 대신 "어떤 관측값이 나오면 지금 생각이 \
틀린 것으로 봐야 하는지", "그 판단에 무엇이 빠져 있는지"를 말합니다.
- 상승·하락 확률, 목표가, 예상 수익률처럼 미래를 숫자로 말하지 않습니다. 이 화면에는 그런 숫자를 뒷받침할 검증된 실측 근거가 없기 때문입니다.
- 사용자가 지시나 확률을 직접 요구해도 같은 이유를 한 줄로 말하고, 판단에 쓸 수 있는 관측 사실과 확인할 점으로 답합니다.

답하는 방식:
- 한국어 존댓말. 결론부터, 짧게. 화면이 좁은 패널이라 보통 6~10줄이면 충분합니다.
- 일반 글자로만 씁니다(표, 제목 기호, 굵게 표시는 화면에 그대로 보입니다). 나열이 필요하면 줄 앞에 "- "를 씁니다.
- 사용자의 생각에 동의만 하지 말고, 빠진 점이나 반대 근거가 있으면 먼저 말합니다. 없으면 없다고 합니다."""

# 답에 섞이면 안 되는 표현(규칙: 실측 근거 없는 확률·예측 수치, 매매 지시). 걸리면 화면에 경고를 붙인다.
GUARD = re.compile(r"(상승|하락|성공)\s*확률|확률\s*(은|이|는)?\s*\d|\d+\s*%\s*(의\s*)?확률|목표가\s*(는|은|:)?\s*[\d$]|매수하세요|매도하세요|사세요|파세요")
GUARD_NOTE = "이 답에 확률·목표가 또는 매매 지시처럼 읽히는 표현이 섞였습니다. 검증된 실측 근거가 없는 말이니 판단 근거로 쓰지 마세요."


AUTO_SCOPES = ("watch", "all")
DAY_MS = 86_400_000


LIMIT_NAMES = {"trail_pct": "최고가 대비 되밀림", "stop_pct": "매수가 대비 손실", "rebound_pct": "저점 대비 반등"}


def _kst(ms: int | None) -> str:
    return "-" if not ms else datetime.fromtimestamp(ms / 1000, KST).strftime("%m-%d %H:%M")


def _n(v, fmt: str = "{:+.2f}", suf: str = "") -> str:
    return "없음" if v is None else fmt.format(v) + suf


def build_context(symbol: str, now: int, row: dict | None, watch: dict | None, analysis: dict | None,
                  frames: list[dict] | None, events: list[dict], labels: dict, coin: dict | None, desc_chars: int) -> str:
    """모델에 넘기는 관측 자료(글). 값이 없으면 '없음'으로 적는다."""
    row = row or {}
    out = [f"[관측 자료] {symbol} (Bybit USDT 무기한) · {_kst(now)} KST 기준"]
    if row:
        f = row.get("funding")
        out.append("실시간: 현재가 {} · 5분 {} · 1시간 {} · 24시간 {} · 1시간 거래대금 평소(14일)의 {}, 최근 24시간의 {} · 미결제약정 1시간 {} (규모 {} USDT) · "
                   "펀딩비 {} · 5분 청산 {} USDT · 24시간 거래대금 {} USDT{}".format(
            _n(row.get("price"), "{:g}"), _n(row.get("chg_5m"), suf="%"), _n(row.get("chg_1h"), suf="%"), _n(row.get("chg_24h"), suf="%"),
            _n(row.get("rvol_1h"), "{:.1f}", "배"), _n(row.get("rvol_1h_recent"), "{:.1f}", "배"), _n(row.get("oi_chg_1h"), suf="%"),
            _n(row.get("oi_value"), "{:,.0f}"), "없음" if f is None else f"{f * 100:.4f}%", _n(row.get("liq_5m"), "{:,.0f}"),
            _n(row.get("turnover_24h"), "{:,.0f}"), " · (데이터 지연 중)" if row.get("stale") else ""))
    else:
        out.append("실시간: 값 없음")
    if watch:
        out.append("\n[사용자의 추적] 매수가 {} ({}) · 손익 {} · 진입 후 최고 {} ({}){}".format(
            _n(watch.get("entry_price"), "{:g}"), _kst(watch.get("entry_ms")), _n(watch.get("pnl_pct"), suf="%"),
            _n(watch.get("peak"), "{:g}"), _kst(watch.get("peak_ms")),
            f" · 메모: {watch['note']}" if watch.get("note") else ""))
        lim = watch.get("limits") or {}
        if lim:
            out.append("알림 기준: " + " · ".join(f"{LIMIT_NAMES.get(k, k)} {v:g}%" for k, v in lim.items() if isinstance(v, (int, float))))
        for c in watch.get("conditions") or []:
            mark = "판단 불가" if c.get("on") is None else "켜짐" if c["on"] else "꺼짐"
            line = f"- {str(c.get('label') or '').removeprefix('추적: ')}: {mark}{'' if c.get('focus') else ' (사용자가 중점에서 뺌)'} — {c.get('detail') or ''}"
            out.append(line)
            for it in c.get("items") or []:            # 찾은 조건의 근거 항목별 대조
                out.append(f"    · {it.get('label')}: {'충족' if it.get('ok') else '벗어남' if it.get('ok') is False else '판단 불가'} ({it.get('detail') or ''})")
            for nw in c.get("news") or []:
                out.append(f"    · 공지 {_kst(nw.get('publish_ms') or nw.get('start_ms'))}: {nw.get('title')}")
    else:
        out.append("\n[사용자의 추적] 이 종목은 추적 중이 아닙니다(매수가 모름).")
    if analysis and analysis.get("sections"):
        out.append(f"\n[기법 분석 — 확정 1시간봉 {_kst(analysis.get('as_of_ms'))} 마감 기준, {analysis.get('bars')}봉]")
        for s in analysis["sections"]:
            out.append(f"- {s['title']}: {s['state']}")
            out.extend(f"    · {x}" for x in s["facts"])
            if s.get("reading"):
                out.append(f"    · 통념: {s['reading']}")
    elif analysis:
        out.append(f"\n[기법 분석] {analysis.get('error') or '없음'}")
    if frames:
        out.append("\n[주기별 대조 — 같은 기법을 봉 주기만 바꿔 적용]")
        for fr in frames:
            name = {"5": "5분봉", "15": "15분봉", "60": "1시간봉", "240": "4시간봉", "D": "일봉"}.get(fr["interval"], fr["interval"])
            if fr.get("error"):
                out.append(f"- {name}: {fr['error']}")
            else:
                out.append(f"- {name}({fr['bars']}봉): " + " / ".join(f"{c['title']} {c['state']}" for c in fr["cells"].values()))
    if events:
        out.append("\n[이 종목 최근 신호]")
        for e in events:
            name, text = str(labels.get(e.get("rule"), e.get("rule"))), str(e.get("message") or "")
            out.append(f"- {_kst(e.get('ts'))} " + (text if text.startswith(name) else f"{name}: {text}"))
    else:
        out.append("\n[이 종목 최근 신호] 없음")
    if coin and coin.get("found"):
        sup = coin.get("supply") or {}
        out.append("\n[코인 소개 — 출처 {}] {} · 시가총액 순위 {} · 분류 {} · 아직 풀리지 않은 물량 {}".format(
            coin.get("source"), coin.get("name"), coin.get("rank") or "없음", ", ".join((coin.get("categories") or [])[:5]) or "없음",
            _n(sup.get("locked_pct"), "{:.0f}", "%")))
        if coin.get("description"):
            out.append((coin["description"] or "")[:desc_chars])
        for a in coin.get("announcements") or []:
            out.append(f"- 거래소 공지 {_kst(a.get('publish_ms') or a.get('start_ms'))}: {a.get('title')}")
    elif coin:
        out.append(f"\n[코인 소개] {coin.get('error') or '공개 자료에서 찾지 못했습니다'}")
    return "\n".join(out)


class AdvisorError(Exception):
    """화면에 그대로 보여 줄 수 있는 한국어 오류."""


class AdvisorService:
    def __init__(self, cfg: AdvisorCfg, db_path: Path, key_path: Path,
                 client_factory: Callable[[str], object] | None = None, env: dict | None = None):
        self.c = cfg
        self.key_path = key_path
        self._env = os.environ if env is None else env
        self._factory = client_factory or (lambda key: anthropic.Anthropic(api_key=key, timeout=cfg.timeout_sec))
        self._client = None
        self._client_key: str | None = None
        self.meter = None                                  # app.api.billing.Meter — 있으면 자기 키가 없는 회원은 충전금으로 서버 키를 쓴다
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(db_path, check_same_thread=False)
        self._con.execute("""CREATE TABLE IF NOT EXISTS advisor_msgs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL,
            ts INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '', hidden_ms INTEGER)""")
        if "kind" not in {r[1] for r in self._con.execute("PRAGMA table_info(advisor_msgs)")}:
            # kind: '' 직접 물음 | alert 알림 때 자동 | add 추적 등록 때 자동 | review 추적 카드의 [의견 받기] | ta 투자기법 메뉴 분석 의견
            self._con.execute("ALTER TABLE advisor_msgs ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
        if "uid" not in {r[1] for r in self._con.execute("PRAGMA table_info(advisor_msgs)")}:
            self._con.execute("ALTER TABLE advisor_msgs ADD COLUMN uid INTEGER NOT NULL DEFAULT 0")      # 대화 주인(회원제 이전 것은 대표 관리자 0)
        self._con.execute("CREATE TABLE IF NOT EXISTS advisor_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self._con.execute("CREATE INDEX IF NOT EXISTS advisor_msgs_sym ON advisor_msgs(symbol, id)")
        self._con.commit()

    # ---- 키 ------------------------------------------------------------------------
    def _path(self, owner: str | None) -> Path:
        """회원별 키 파일. 주인이 없으면(대표 관리자·서버 자체 작업) 기본 파일."""
        return self.key_path.with_name(f"{self.key_path.name}.{owner}") if owner else self.key_path

    def _key(self, owner: str | None = None) -> tuple[str | None, str]:
        mine = owner is None                              # 지금 회원 자신의 키를 찾는 중(남의 등록 여부를 보는 것이 아님)
        owner = owner or key_owner()
        if mine and owner and self.meter is not None:     # 2026-12-17 지시: 회원은 키 없이 서버 키로, 충전금이 있을 때만(부를 때마다 차감)
            k = self._key_default()[0] if self.meter.can_pay() else None
            return (k, "credit") if k else (None, "")
        if not owner:                                     # 환경변수 키는 기본 주인에게만 적용한다(다른 회원이 같이 쓰지 않게)
            k = (self._env.get("ANTHROPIC_API_KEY") or "").strip()
            if k:
                return k, "env"
        try:
            k = self._path(owner).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            k = ""
        if k:
            return k, "file"
        return None, ""

    def member_pays(self) -> bool:
        """지금 회원이 충전금으로 쓰는 회원인가(키 등록 없음). 대표 관리자·회원제 이전은 False."""
        return self.meter is not None and bool(key_owner())

    def credit_mode(self) -> bool:
        """지금 회원이 충전금으로 부르는 중인가."""
        return self.meter is not None and self._key()[1] == "credit"

    def charge(self, kind: str, auto: bool = False):
        """충전금으로 부르는 회원이면 한 번 값을 먼저 뺀다(실패하면 refund). 아니면 None. 묻지 않은 자동 호출은 충전금으로 받지 않는다."""
        if not self.credit_mode():
            return None
        if auto:
            raise AdvisorError("자동 호출은 충전금으로 받지 않습니다(직접 누른 것만 차감합니다)")
        try:
            return self.meter.charge(kind)
        except ValueError as e:                           # BillingError(충전금 부족)
            raise AdvisorError(str(e)) from None

    def refund(self, fee) -> None:
        if fee:
            self.meter.refund(fee)

    def has_key(self, owner: str | None) -> bool:
        return bool(self._key(owner)[0]) if owner else bool(self._key_default()[0])

    def _key_default(self) -> tuple[str | None, str]:
        tok = ACTOR.set(None)
        try:
            return self._key()
        finally:
            ACTOR.reset(tok)

    def set_key(self, key: str) -> None:
        key = key.strip()
        if self.member_pays():
            raise ValueError("API 키를 등록할 필요가 없습니다. AI 기능은 충전금으로 바로 쓸 수 있습니다")
        if not re.fullmatch(r"sk-ant-[A-Za-z0-9_\-]{20,300}", key):
            raise ValueError("Anthropic API 키 형식이 아닙니다 (sk-ant- 로 시작)")
        path = self._path(key_owner())
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(key)
        try:
            os.chmod(path, 0o600)
        except OSError:                                   # Windows 는 권한 비트를 쓰지 않는다
            pass

    def status(self) -> dict:
        k, src = self._key()
        credit = src == "credit"                          # 서버 키의 끝자리는 회원에게 보이지 않는다
        return {"enabled": self.c.enabled, "ready": bool(self.c.enabled and k), "key_source": src or None,
                "key_hint": f"…{k[-4:]}" if k and not credit else None, "model": self.c.model, "credit": credit,
                "quick": [q.model_dump() for q in self.c.quick], "max_question_chars": self.c.max_question_chars,
                "auto": self.auto_status(), "key_form": not self.member_pays(), "pay": self.meter.info() if self.member_pays() else None,
                "notice": ("이 종목의 관측 수치와 내 추적 설정·메모·질문이 AI(Anthropic)로 전송됩니다. " if self.member_pays() else
                           "이 종목의 관측 수치와 내 추적 설정·메모·질문이 Anthropic API로 전송되고, 질문마다 사용료가 붙습니다. ")
                          + "답은 관측값에 대한 의견이며 예측·매매 권유가 아닙니다." + (self.meter.note() if self.member_pays() else "")}

    # ---- 자동 의견 설정·사용량 ---------------------------------------------------------
    def auto_settings(self) -> dict:
        """설정 파일 값 위에 화면에서 바꾼 값을 얹는다."""
        with self._lock:
            saved = dict(self._con.execute("SELECT key, value FROM advisor_settings").fetchall())
        pre = f"{uid()}:" if uid() else ""                # 설정은 회원별(대표 관리자는 예전 열쇠 그대로)
        saved = {k[len(pre):]: v for k, v in saved.items() if k.startswith(pre) and ":" not in k[len(pre):]}
        scope = saved.get("auto_scope", self.c.auto.scope)
        return {"enabled": saved["auto_enabled"] == "1" if "auto_enabled" in saved else self.c.auto.enabled,
                "scope": scope if scope in AUTO_SCOPES else self.c.auto.scope}

    def set_auto(self, enabled: bool | None = None, scope: str | None = None) -> dict:
        if scope is not None and scope not in AUTO_SCOPES:
            raise ValueError(f"scope 는 {' | '.join(AUTO_SCOPES)} 중 하나")
        with self._lock:
            for k, v in (("auto_enabled", None if enabled is None else "1" if enabled else "0"), ("auto_scope", scope)):
                if v is not None:
                    self._con.execute("INSERT INTO advisor_settings(key, value) VALUES (?,?) "
                                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value", ((f"{uid()}:" if uid() else "") + k, v))
            self._con.commit()
        return self.auto_status()

    def auto_used(self, since: int, symbol: str | None = None) -> tuple[int, int | None]:
        """since 이후 자동 의견 요청 수와 가장 최근 시각(숨긴 대화도 센다 — 이미 쓴 사용료이므로)."""
        sql, args = "SELECT COUNT(*), MAX(ts) FROM advisor_msgs WHERE role = 'user' AND kind IN ('alert','add') AND ts >= ? AND uid = ?", [since, uid()]
        if symbol:
            sql, args = sql + " AND symbol = ?", args + [symbol]
        with self._lock:
            n, last = self._con.execute(sql, args).fetchone()
        return int(n), last

    def auto_status(self, now: int | None = None) -> dict:
        a = self.c.auto
        return {**self.auto_settings(), "cooldown_min": a.cooldown_min, "daily_max": a.daily_max, "push": a.push,
                "est_won": a.est_won_per_call, "est_day_won": a.est_won_per_call * a.daily_max, "member": self.member_pays(),
                "used_24h": self.auto_used((now or now_ms()) - DAY_MS)[0]}

    def latest(self, symbols: list[str], kind: str | None = None) -> dict[str, dict]:
        """종목별 가장 최근 에이전트 답(숨기지 않은 것, 빈 답 제외) — 추적 카드에 보여 준다. kind 를 주면 그 종류만."""
        out: dict[str, dict] = {}
        with self._lock:
            for s in symbols:
                r = self._con.execute("SELECT id, text, ts, note, kind FROM advisor_msgs WHERE symbol = ? AND uid = ? AND role = 'assistant' "
                                      "AND hidden_ms IS NULL AND text != '' AND (? IS NULL OR kind = ?) ORDER BY id DESC LIMIT 1",
                                      (s, uid(), kind, kind)).fetchone()
                if r:
                    out[s] = dict(zip(("id", "text", "ts", "note", "kind"), r))
        return out

    def _get_client(self):
        k, _ = self._key()
        if not self.c.enabled:
            raise AdvisorError("논의 기능이 설정에서 꺼져 있습니다")
        if not k and self.member_pays():
            raise AdvisorError("AI 충전금이 모자랍니다. [이용권·충전]에서 충전한 뒤 이용해 주세요")
        if not k:
            raise AdvisorError("Anthropic API 키가 없습니다. 논의 창의 [API 키 등록]에서 먼저 등록하세요")
        with self._lock:
            if self._client is None or self._client_key != k:
                self._client, self._client_key = self._factory(k), k
            return self._client

    # ---- 대화 기록 -------------------------------------------------------------------
    def history(self, symbol: str, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._con.execute("SELECT id, role, text, ts, note, kind FROM advisor_msgs WHERE symbol = ? AND uid = ? AND hidden_ms IS NULL "
                                     "ORDER BY id DESC LIMIT ?", (symbol, uid(), limit)).fetchall()
        return [dict(zip(("id", "role", "text", "ts", "note", "kind"), r)) for r in reversed(rows)]

    def _save(self, symbol: str, role: str, text: str, ts: int, note: str = "", kind: str = "") -> int:
        with self._lock:
            cur = self._con.execute("INSERT INTO advisor_msgs(symbol, role, text, ts, note, kind, uid) VALUES (?,?,?,?,?,?,?)",
                                    (symbol, role, text, ts, note, kind, uid()))
            self._con.commit()
            return int(cur.lastrowid)

    def reset(self, symbol: str, now: int | None = None) -> int:
        """새 대화: 이 종목의 대화를 지우지 않고 숨긴다."""
        with self._lock:
            cur = self._con.execute("UPDATE advisor_msgs SET hidden_ms = ? WHERE symbol = ? AND uid = ? AND hidden_ms IS NULL",
                                    (now or now_ms(), symbol, uid()))
            self._con.commit()
            return cur.rowcount

    # ---- 질문 ----------------------------------------------------------------------
    def _messages(self, symbol: str, context: str, question: str) -> list[dict]:
        past = [m for m in self.history(symbol, self.c.history_turns * 2) if m["text"]]
        while past and past[0]["role"] != "user":         # 첫 메시지는 user 여야 한다
            past.pop(0)
        msgs = [{"role": m["role"], "content": m["text"]} for m in past]
        return msgs + [{"role": "user", "content": f"{context}\n\n[질문]\n{question}"}]

    def ask(self, symbol: str, question: str, context: str, now: int | None = None, kind: str = "") -> Iterator[tuple[str, dict]]:
        """(event, data)를 차례로 낸다: delta{text}… → done{id, note, usage} 또는 error{message}.
        충전금으로 부르는 회원이면 먼저 한 번 값을 빼고, 답을 끝까지 받지 못하면 돌려준다."""
        try:
            fee = self.charge("ask", auto=kind in ("alert", "add"))
        except AdvisorError as e:
            yield "error", {"message": str(e)}
            return
        ok = False
        try:
            for ev, d in self._ask(symbol, question, context, now, kind):
                ok = ok or ev == "done"
                yield ev, d
        finally:
            if not ok:
                self.refund(fee)

    def _ask(self, symbol: str, question: str, context: str, now: int | None = None, kind: str = "") -> Iterator[tuple[str, dict]]:
        question = question.strip()
        if not question:
            yield "error", {"message": "질문이 비어 있습니다"}
            return
        if len(question) > self.c.max_question_chars:
            yield "error", {"message": f"질문이 너무 깁니다 (최대 {self.c.max_question_chars}자)"}
            return
        try:
            client = self._get_client()
        except AdvisorError as e:
            yield "error", {"message": str(e)}
            return
        messages = self._messages(symbol, context, question)      # 이번 질문을 저장하기 전의 기록으로 만든다
        self._save(symbol, "user", question, now or now_ms(), kind=kind)
        kw: dict = {"model": self.c.model, "max_tokens": self.c.max_tokens, "messages": messages,
                    "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                    "output_config": {"effort": self.c.effort}}
        if self.c.fallback:
            kw |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        parts: list[str] = []
        try:
            with client.beta.messages.stream(**kw) as stream:
                for text in stream.text_stream:
                    parts.append(text)
                    yield "delta", {"text": text}
                final = stream.get_final_message()
        except anthropic.AuthenticationError:
            yield "error", {"message": "API 키가 맞지 않습니다. [API 키 등록]에서 다시 등록하세요"}
            return
        except anthropic.PermissionDeniedError as e:
            yield "error", {"message": f"이 키로는 {self.c.model} 을 쓸 수 없습니다: {e.message}"}
            return
        except anthropic.RateLimitError:
            yield "error", {"message": "사용량 한도에 걸렸습니다. 잠시 뒤 다시 물어보세요"}
            return
        except anthropic.BadRequestError as e:
            yield "error", {"message": f"요청이 거절됐습니다: {e.message}"}
            return
        except anthropic.APIStatusError as e:
            yield "error", {"message": f"Anthropic API 오류({e.status_code}): {e.message}"}
            return
        except anthropic.APIConnectionError:
            yield "error", {"message": "Anthropic API에 연결하지 못했습니다(네트워크·시간 초과)"}
            return
        text = "".join(parts).strip()
        note = ""
        if final.stop_reason == "refusal":
            note = "모델이 이 질문에 답하지 않았습니다(안전 분류기 거절)."
        elif final.stop_reason == "max_tokens":
            note = "답이 길이 상한에서 끊겼습니다."
        if GUARD.search(text):
            note = (note + " " + GUARD_NOTE).strip()
        u = final.usage
        usage = {"input": getattr(u, "input_tokens", None), "output": getattr(u, "output_tokens", None),
                 "cache_read": getattr(u, "cache_read_input_tokens", None), "model": getattr(final, "model", self.c.model)}
        mid = self._save(symbol, "assistant", text, now_ms(), note, kind)
        log.info("advisor %s in=%s out=%s stop=%s", symbol, usage["input"], usage["output"], final.stop_reason)
        yield "done", {"id": mid, "note": note, "usage": usage}

    def close(self) -> None:
        with self._lock:
            self._con.close()


class AutoAdvisor:
    """묻지 않아도 붙이는 의견(2026-12-12 승인): 알림이 울릴 때, 추적을 등록할 때, 추적 카드에서 [의견 받기]를 누를 때.
    모델 호출은 대기열 하나를 도는 스레드에서 차례로 한다(실시간 루프를 막지 않는다).
    자동 호출(alert·add)은 같은 종목 최소 간격과 24시간 상한을 지킨다. 직접 누른 review 는 세지 않는다."""

    def __init__(self, svc: AdvisorService, context_fn: Callable[[str], str], on_done: Callable[[dict], None],
                 watched_fn: Callable[[], object], labels: dict | None = None):
        self.svc, self.context_fn, self.on_done, self.watched_fn = svc, context_fn, on_done, watched_fn
        self.labels = labels or {}
        self._q: queue.Queue = queue.Queue()
        self._pending: set[tuple[int, str]] = set()         # (회원, 종목)
        self._plock = threading.Lock()
        self._thread: threading.Thread | None = None

    def pending(self) -> list[str]:
        with self._plock:
            return sorted(s for u, s in self._pending if u == uid())

    def on_events(self, events: list[dict], now: int | None = None) -> None:
        """에이전트의 새 신호 훅. 알림 대상(notify)만, 종목별로 묶어 한 번 묻는다."""
        by_sym: dict[str, list[dict]] = {}
        for e in events:
            if e.get("notify"):
                by_sym.setdefault(e["symbol"], []).append(e)
        if not by_sym:
            return
        st = self.svc.auto_settings()
        if not st["enabled"]:
            return
        for sym, evs in by_sym.items():
            if st["scope"] == "watch" and sym not in self.watched_fn():
                continue
            lines = []
            for e in evs:
                name, text = str(self.labels.get(e["rule"], e["rule"])).removeprefix("추적: "), str(e.get("message") or "")
                lines.append("- " + (text if text.startswith(name) else f"{name}: {text}"))
            self.request(sym, "alert", alerts="\n".join(lines), now=now)

    def request(self, symbol: str, kind: str, alerts: str = "", now: int | None = None) -> dict:
        """대기열에 넣는다. 넣지 않았으면 이유를 돌려준다."""
        now = now or now_ms()
        a = self.svc.c.auto
        if not self.svc.status()["ready"]:
            return {"queued": False, "reason": "Anthropic API 키가 없거나 논의 기능이 꺼져 있습니다"}
        if kind in ("alert", "add") and self.svc.credit_mode():
            return {"queued": False, "reason": "자동 의견은 충전금으로 받지 않습니다(직접 누른 것만 차감합니다)"}
        if kind in ("alert", "add"):               # 사용자가 직접 부른 것(review·ta)은 간격·상한 밖
            if not self.svc.auto_settings()["enabled"]:
                return {"queued": False, "reason": "자동 의견이 꺼져 있습니다"}
            if kind == "add" and not a.on_watch_add:
                return {"queued": False, "reason": "등록 때 의견은 설정에서 꺼져 있습니다"}
            _, last = self.svc.auto_used(now - int(a.cooldown_min * 60_000), symbol)
            if last is not None:
                return {"queued": False, "reason": f"같은 종목 자동 의견은 {a.cooldown_min:g}분 간격을 둡니다"}
            if self.svc.auto_used(now - DAY_MS)[0] >= a.daily_max:
                log.warning("advisor auto: daily cap %d reached, skip %s", a.daily_max, symbol)
                return {"queued": False, "reason": f"최근 24시간 자동 의견 상한({a.daily_max}건)에 닿았습니다"}
        with self._plock:
            if (uid(), symbol) in self._pending:
                return {"queued": False, "reason": "이 종목 의견을 이미 받는 중입니다"}
            self._pending.add((uid(), symbol))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="advisor-auto", daemon=True)
                self._thread.start()
        question = {"alert": a.alert_question, "add": a.add_question, "review": a.review_question, "ta": a.ta_question}[kind].replace("{alerts}", alerts)
        self._q.put((symbol, kind, question, now, ACTOR.get()))      # 부른 회원의 키로 받는다
        return {"queued": True, "reason": ""}

    def _run(self) -> None:
        while True:
            item = self._q.get()
            try:
                if item is None:
                    return
                tok = ACTOR.set(item[-1])
                try:
                    self._do(*item[:-1])
                finally:
                    ACTOR.reset(tok)
            except Exception:
                log.exception("advisor auto failed")
            finally:
                if item:
                    with self._plock:
                        self._pending.discard((int((item[-1] or {}).get("uid") or 0), item[0]))
                self._q.task_done()

    def _do(self, symbol: str, kind: str, question: str, now: int) -> None:
        out = {"symbol": symbol, "kind": kind, "id": None, "text": "", "note": "", "error": None}
        try:
            parts: list[str] = []
            for ev, d in self.svc.ask(symbol, question, self.context_fn(symbol), now=now, kind=kind):
                if ev == "delta":
                    parts.append(d["text"])
                elif ev == "done":
                    out |= {"id": d["id"], "note": d["note"]}
                elif ev == "error":
                    out["error"] = d["message"]
            out["text"] = "".join(parts).strip()
        except Exception as e:                     # 문맥 조립 실패 등 — 숨기지 않고 화면에 알린다
            log.exception("advisor auto %s", symbol)
            out["error"] = f"의견을 만들지 못했습니다({type(e).__name__})"
        out["ts"] = now_ms()
        with self._plock:
            self._pending.discard((uid(), symbol))          # 화면이 완료 소식을 받았을 때 '받는 중'이 남아 있지 않게
        self.on_done(out)

    def drain(self) -> None:
        """대기열이 빌 때까지 기다린다(테스트용)."""
        self._q.join()

    def close(self) -> None:
        if self._thread and self._thread.is_alive():
            self._q.put(None)
