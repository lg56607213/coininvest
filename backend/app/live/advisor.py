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
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic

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
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(db_path, check_same_thread=False)
        self._con.execute("""CREATE TABLE IF NOT EXISTS advisor_msgs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL,
            ts INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '', hidden_ms INTEGER)""")
        self._con.execute("CREATE INDEX IF NOT EXISTS advisor_msgs_sym ON advisor_msgs(symbol, id)")
        self._con.commit()

    # ---- 키 ------------------------------------------------------------------------
    def _key(self) -> tuple[str | None, str]:
        k = (self._env.get("ANTHROPIC_API_KEY") or "").strip()
        if k:
            return k, "env"
        try:
            k = self.key_path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None, ""
        return (k, "file") if k else (None, "")

    def set_key(self, key: str) -> None:
        key = key.strip()
        if not re.fullmatch(r"sk-ant-[A-Za-z0-9_\-]{20,300}", key):
            raise ValueError("Anthropic API 키 형식이 아닙니다 (sk-ant- 로 시작)")
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(key)
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:                                   # Windows 는 권한 비트를 쓰지 않는다
            pass

    def status(self) -> dict:
        k, src = self._key()
        return {"enabled": self.c.enabled, "ready": bool(self.c.enabled and k), "key_source": src or None,
                "key_hint": f"…{k[-4:]}" if k else None, "model": self.c.model,
                "quick": [q.model_dump() for q in self.c.quick], "max_question_chars": self.c.max_question_chars,
                "notice": "이 종목의 관측 수치와 내 추적 설정·메모·질문이 Anthropic API로 전송되고, 질문마다 사용료가 붙습니다. "
                          "답은 관측값에 대한 의견이며 예측·매매 권유가 아닙니다."}

    def _get_client(self):
        k, _ = self._key()
        if not self.c.enabled:
            raise AdvisorError("논의 기능이 설정에서 꺼져 있습니다")
        if not k:
            raise AdvisorError("Anthropic API 키가 없습니다. 논의 창의 [API 키 등록]에서 먼저 등록하세요")
        with self._lock:
            if self._client is None or self._client_key != k:
                self._client, self._client_key = self._factory(k), k
            return self._client

    # ---- 대화 기록 -------------------------------------------------------------------
    def history(self, symbol: str, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._con.execute("SELECT id, role, text, ts, note FROM advisor_msgs WHERE symbol = ? AND hidden_ms IS NULL "
                                     "ORDER BY id DESC LIMIT ?", (symbol, limit)).fetchall()
        return [dict(zip(("id", "role", "text", "ts", "note"), r)) for r in reversed(rows)]

    def _save(self, symbol: str, role: str, text: str, ts: int, note: str = "") -> int:
        with self._lock:
            cur = self._con.execute("INSERT INTO advisor_msgs(symbol, role, text, ts, note) VALUES (?,?,?,?,?)",
                                    (symbol, role, text, ts, note))
            self._con.commit()
            return int(cur.lastrowid)

    def reset(self, symbol: str, now: int | None = None) -> int:
        """새 대화: 이 종목의 대화를 지우지 않고 숨긴다."""
        with self._lock:
            cur = self._con.execute("UPDATE advisor_msgs SET hidden_ms = ? WHERE symbol = ? AND hidden_ms IS NULL",
                                    (now or now_ms(), symbol))
            self._con.commit()
            return cur.rowcount

    # ---- 질문 ----------------------------------------------------------------------
    def _messages(self, symbol: str, context: str, question: str) -> list[dict]:
        past = [m for m in self.history(symbol, self.c.history_turns * 2) if m["text"]]
        while past and past[0]["role"] != "user":         # 첫 메시지는 user 여야 한다
            past.pop(0)
        msgs = [{"role": m["role"], "content": m["text"]} for m in past]
        return msgs + [{"role": "user", "content": f"{context}\n\n[질문]\n{question}"}]

    def ask(self, symbol: str, question: str, context: str, now: int | None = None) -> Iterator[tuple[str, dict]]:
        """(event, data)를 차례로 낸다: delta{text}… → done{id, note, usage} 또는 error{message}."""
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
        self._save(symbol, "user", question, now or now_ms())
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
        mid = self._save(symbol, "assistant", text, now_ms(), note)
        log.info("advisor %s in=%s out=%s stop=%s", symbol, usage["input"], usage["output"], final.stop_reason)
        yield "done", {"id": mid, "note": note, "usage": usage}

    def close(self) -> None:
        with self._lock:
            self._con.close()
