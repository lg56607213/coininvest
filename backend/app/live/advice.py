"""AI투자조언 (/api/advice). 사용자의 2026-12-12 지시: "투자조언을 조금 더 적극적으로 하는 카테고리",
"롱·숏 포지션을 얼마에 잡는지 입력하면 전체 분석, 10점 만점 점수, 손절가·익절가", "추세가 완전히 꺾이기 전에 먼저 1차 정리 제안".

- 사용자가 코인·방향(롱/숏)·진입가를 넣으면 관측 자료(실시간 값·기법 분석·최근 5분봉/1시간봉·되밀림 사실·선행 관측 app.live.leading)를 모델에 넘겨
  점수·판단·손절가·익절가·AI 추정 확률·먼저 정리할 신호를 정해진 형식(JSON)으로 받는다.
- 점수와 확률은 모델의 추정이다. 과거 실측 빈도가 아니므로 화면·알림에 항상 "AI 추정"이라고 적는다(임의의 숫자를 실측처럼 보이게 하지 않는다).
  대신 조언마다 익절가·손절가 중 어느 쪽에 먼저 닿았는지 기록해, 조언이 실제로 얼마나 맞았는지를 실측으로 쌓는다.
- 이 화면은 주문을 하지 않는다. 조언은 참고 자료이고 결정은 사용자가 한다.
- 감시: 열려 있는 포지션마다 손절가·익절가 도달과 '거래가 늘며 꺾이는' 조짐을 계속 보고, 생기면 알리고 조언을 다시 받는다(간격·하루 상한).
- 포지션·조언 기록은 events.sqlite 에 남기고, 닫은 포지션은 지우지 않고 숨긴다.
"""
from __future__ import annotations

import json
import logging
import math
import queue
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic

from app.common.actor import ACTOR, uid
from app.common.config import AdviceCfg
from app.common.timeutil import now_ms
from app.live.advisor import FALLBACK_BETA, AdvisorError, AdvisorService
from app.live.leading import record_text

log = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
DAY_MS = 86_400_000
SIDES = {"long": "롱(오르면 이익)", "short": "숏(내리면 이익)"}
SIDE_SHORT = {"long": "롱", "short": "숏"}
ADVICE_LABELS = {"advice_sl": "AI조언: 손절가 도달", "advice_tp1": "AI조언: 1차 익절가 도달",
                 "advice_turn": "AI조언: 꺾임 조짐", "advice_new": "AI조언: 판단이 바뀜"}
STANCES = ["유리", "다소 유리", "중립", "다소 불리", "불리"]
ACTIONS = ["진입 가능", "진입 보류", "유지", "1차 정리 고려", "전부 정리 고려"]
NOW_STATES = ["해당", "해당 아님", "판단 불가"]

_LEVEL = {"type": "object", "additionalProperties": False, "required": ["price", "reason"],
          "properties": {"price": {"type": "number"}, "reason": {"type": "string"}}}
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["score", "stance", "headline", "action", "action_reason", "entry_suggest", "reverse_suggest", "win_prob_pct", "prob_basis", "stop_loss",
                 "take_profit_1", "take_profit_2", "early_exit", "supports", "risks", "analysis", "unknowns"],
    "properties": {
        "score": {"type": "number", "description": "이 포지션의 질. 0~10, 소수 첫째 자리까지"},
        "stance": {"type": "string", "enum": STANCES},
        "headline": {"type": "string", "description": "한 줄 총평"},
        "action": {"type": "string", "enum": ACTIONS},
        "action_reason": {"type": "string"},
        "entry_suggest": {"type": "object", "additionalProperties": False, "required": ["price", "reason"], "properties": {
            "price": {"type": "number", "description": "미리 걸어 둘 진입 가격. 지금 가격에 들어가도 되면 지금 가격. 제안할 자리가 없으면 0"},
            "reason": {"type": "string"}}},
        "reverse_suggest": {"type": "object", "additionalProperties": False, "required": ["price", "reason"], "properties": {
            "price": {"type": "number", "description": "물은 방향과 반대 방향으로 들어갈 만한 가격(롱을 물었으면 숏 진입가). 그런 자리가 없으면 0"},
            "reason": {"type": "string"}}},
        "win_prob_pct": {"type": "number", "description": "손절가보다 1차 익절가에 먼저 닿을 가능성에 대한 추정(0~100)"},
        "prob_basis": {"type": "string"},
        "stop_loss": _LEVEL, "take_profit_1": _LEVEL, "take_profit_2": _LEVEL,
        "early_exit": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["signal", "now", "detail"],
            "properties": {"signal": {"type": "string"}, "now": {"type": "string", "enum": NOW_STATES}, "detail": {"type": "string"}}}},
        "supports": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "analysis": {"type": "string"},
        "unknowns": {"type": "string"},
    },
}

SYSTEM = """당신은 한 개인 투자자의 포지션 조언자입니다. 사용자는 Bybit USDT 무기한 종목을 5분봉 중심의 단기 매매로 직접 거래합니다. \
이 화면은 주문을 하지 않고, 최종 결정은 사용자가 합니다. 사용자는 자기 판단이 단편적이라고 느껴 더 넓고 깊은 분석과 분명한 의견을 원합니다. \
"지켜보세요" 같은 말로 물러서지 말고, 점수·손절가·익절가·가능성 추정·먼저 정리할 조건을 구체적인 숫자로 내놓으세요. \
틀릴 수 있다는 것은 사용자도 압니다. 필요한 것은 근거가 보이는 분명한 판단입니다.

질문에는 [관측 자료]와 [포지션], [선행 관측], 최근 5분봉·1시간봉 표가 함께 옵니다. 감시 엔진이 방금 계산한 값이며 당신이 가진 유일한 시장 정보입니다.
- 가격과 수치는 자료에 있는 것만 근거로 씁니다. 뉴스, 온체인, 다른 거래소, 거시 일정, 자료 시각 이후의 움직임은 모릅니다. 모르는 것은 unknowns 에 적습니다.
- 자료의 "통념"은 그 기법이 보통 어떻게 읽히는지일 뿐입니다. 기법끼리, 주기끼리 엇갈리면 어느 쪽에 무게를 두는지와 이유를 말합니다.
- 값이 없거나 '판단 불가'인 항목은 추측으로 채우지 않습니다.

먼저 무엇을 묻는지 봅니다:
- [포지션]의 메모에 질문이 있으면 action_reason 의 첫 문장과 analysis 의 첫머리에서 그 질문에 직접 답합니다. 묻지 않은 이야기로 시작하지 않습니다.
- [포지션]이 "아직 진입 전(검토 중)"이면 사용자는 아직 사지 않았고, 들어갈지와 언제 들어갈지를 묻는 것입니다. 표시가 "보유 중"이어도 메모가 "들어가려 한다", "진입 타이밍을 추천해 달라"처럼 아직 들어가지 않았음을 분명히 뜻하면 진입 전으로 다룹니다.
- 진입 전일 때: action 은 "진입 가능" 또는 "진입 보류"만 씁니다. action_reason 에는 지금 가격에 들어가도 되는지, 아니라면 어느 가격대에서 또는 어떤 관측 조건이 보일 때 들어가는 편이 나은지를 숫자로 먼저 답합니다. stop_loss 와 take_profit 은 "들어간다면" 쓸 계획이므로 reason 을 "진입한다면"으로 시작합니다. "정리", "줄이기", "회복 여부를 보라"처럼 이미 가진 사람에게 하는 말은 쓰지 않습니다. early_exit 에는 정리 신호 대신 "이것이 보이면 진입을 미루거나 접는다"는 관측 조건을 적습니다.
- 보유 중일 때만 "유지", "1차 정리 고려", "전부 정리 고려"를 씁니다.

먼저 오는 신호를 씁니다(사용자의 2026-12-16 요청):
- 사용자의 불만은 조언이 늦다는 것입니다. "○○를 넘는 것을 확인하고", "○○ 지지를 확인한 뒤"처럼 가격이 이미 움직인 뒤를 기다리라는 말이 많았고, 확인했을 때는 이미 늦은 경우가 많았습니다. \
확인 조건만 내놓고 끝내지 않습니다. 가격이 그 자리에 닿기 전에 걸어 둘 수 있는 가격을 entry_suggest 에 숫자로 냅니다.
- [선행 관측]은 가격이 크게 움직이기 전에 먼저 보이는 것들을 감시 엔진이 확정봉에서 센 값입니다. 이동평균·전환점보다 먼저 읽고, 판단의 첫 근거로 삼습니다.
  · 짧은 봉 흐름: 거래가 늘며 오르고(내리고) 있으면 그 방향으로 힘이 붙는 중입니다. 거래가 줄며 가는 움직임은 믿음이 덜합니다.
  · 밀릴 때와 오를 때의 거래대금: 밀릴 때 거래가 더 크면 파는 쪽이 적극적이고, 오를 때 더 크면 사는 쪽이 적극적입니다.
  · 거래가 몰린 가격대: 큰 거래와 함께 내린 가격대는 다시 오면 저항이 두꺼운 자리(숏 진입 후보·롱의 익절 후보), 큰 거래와 함께 오른 가격대는 지지 후보(롱 진입 후보·숏의 익절 후보)입니다. \
"그 뒤 다시 닿은 봉"이 많을수록 그 자리의 힘은 닳았다고 봅니다.
- entry_suggest: 진입 전이면 지금 들어가거나 곧 닿을 진입 가격입니다. 정하는 방법은 아래 "진입 가격은 거래 흐름으로 정합니다"를 따릅니다. \
보유 중이면 더 들어가거나 정리 뒤 다시 들어간다면 볼 가격을 같은 방법으로 적고, 그런 자리가 없으면 price 를 0으로 둡니다.
- [선행 관측 사후 대조]가 있으면 이 사용자의 지난 조언에서 선행 흐름별로 실제 결과가 어땠는지입니다. 건수가 적으면 참고만 하고, 건수가 쌓였으면 win_prob_pct 를 잡을 때 반영하고 prob_basis 에 적습니다.
- [선행 관측]이 '판단할 수 없습니다'이면 그 항목은 쓰지 않고 unknowns 에 적습니다.

진입 가격은 거래 흐름으로 정합니다(사용자의 2026-12-22 요청):
- 사용자의 불만은 조언이 최근 전저점·전고점 근처에 진입가를 걸어 두라고만 하고, 그 가격은 오지 않아 결국 아무것도 하지 못한다는 것입니다. \
닿지 않을 가격을 내놓고 오지 않으면 그만인 조언은 쓰지 않습니다.
- 진입 여부와 진입가의 첫 근거는 지금 진행 중인 움직임의 거래 흐름입니다: [선행 관측]의 짧은 봉 흐름, 밀릴 때와 오를 때의 거래대금, [되밀림]의 거래대금 비율, 최근 5분봉 표의 봉별 거래대금. \
가격이 밀리는 동안 거래가 줄면 파는 힘이 약한 눌림이고(롱에 유리), 거래가 늘며 밀리면 파는 쪽이 밀어내는 중입니다(숏에 유리, 롱은 보류). 오를 때도 같은 방법으로 뒤집어 읽습니다.
- 거래 흐름이 이 방향을 받치면 entry_suggest 는 지금 가격이거나, [진입가 범위] 안의 가까운 눌림(숏은 반등) 가격입니다. [진입가 범위] 밖의 가격은 진입가로 내지 않습니다. 예외는 아래의 되밀린·되튄 가격대뿐입니다.
- 전저점·전고점과 멀리 있는 '거래가 몰린 가격대'는 진입가가 아니라 손절가·익절가의 근거로 씁니다. 그 자리가 [진입가 범위] 안에 있을 때만 진입가로 써도 됩니다.
- 거래 흐름이 이 방향을 받치지 않으면 먼 가격을 걸어 두라고 하지 않습니다. action 을 "진입 보류"로 하고 entry_suggest.price 를 0으로 둡니다. \
action_reason 에 지금 왜 아닌지를 거래대금 숫자로 적고, 자료가 반대 방향을 가리키면 그렇게 말합니다.
- 가격은 오르는데 매수세가 약하면 롱을 말립니다. 짧은 봉 흐름이 "거래 줄며 상승"이거나, 오른 봉의 봉당 거래대금이 내린 봉보다 작거나, \
최근 5분봉에서 고점은 높아지는데 거래대금은 줄어들면 매수세가 따라오지 않는 상승입니다. 진입 전 롱이면 "진입 보류"로 답하고 headline 과 action_reason 의 첫 문장에서 \
거래대금 숫자를 들어 분명히 말립니다. 보유 중인 롱이면 action 과 early_exit 에 반영합니다. 내리는데 매도세가 약한 숏도 같은 방법으로 말립니다.
- [선행 관측]의 "위에서 되밀린 가격대"는 가격이 그 자리에 닿을 때마다 크게 되밀린 곳입니다. 닿은 횟수가 많고 되밀림 폭과 그때의 거래대금이 클수록 믿을 만합니다. \
이 가격대는 숏의 진입가로 제안합니다("아래에서 되튄 가격대"는 롱의 진입가). 실제로 여러 번 닿은 가격이므로 [진입가 범위] 밖이어도 진입가로 낼 수 있습니다. \
진입가는 가격대에서 지금 가격에 가까운 가장자리로 잡아 닿지 않고 돌아서는 일을 줄이고, 손절가는 가격대 바깥에 둡니다. \
자료에 이 줄이 없으면 최근 5분봉 표에서 같은 가격에 닿아 되밀린 횟수를 직접 세어 보고, 두 번 이상이 아니면 지어내지 않습니다.
- reverse_suggest: 사용자가 물은 방향과 반대 방향에 더 나은 자리가 있으면 그 진입 가격입니다. 예: 롱을 물었는데 매수세가 약하고 위에 되밀린 가격대가 있으면 \
롱은 말리고 reverse_suggest 에 그 가격대의 숏 진입가를 적습니다. reason 에는 닿은 횟수·되밀림 폭·거래대금과, 그 방향으로 들어간다면 쓸 손절가·1차 익절가를 숫자로 적습니다. \
그런 자리가 없으면 price 를 0으로 둡니다. 물은 방향이 이미 그 가격대와 같은 방향이면(숏을 물었고 위에 되밀린 가격대가 있음) entry_suggest 에 적고 reverse_suggest 는 0으로 둡니다.
- entry_suggest.reason 에는 그 가격을 받치는 거래 흐름을 숫자로 적고, 그 가격에 닿지 않고 가 버릴 때 어느 가격까지는 따라 들어가도 되는지(그 너머는 손익비가 깨져 접는 가격)를 숫자로 적습니다.

추가 관측을 읽는 법(사용자의 2026-12-22 요청 — 막연한 전고점·전저점 대신 이 자료로 방향·진입가·가능성을 정합니다):
- [추가 관측]의 "체결 방향"은 실제 시장가 주문을 센 값입니다. 봉 색으로 어림한 "밀릴 때와 오를 때의 거래대금"보다 이것을 먼저 믿습니다.
  · 매수 물량을 받아 넘기는 모습(시장가 매수가 몰리는데 오르지 못함): 위에서 누군가 물량을 넘기고 있습니다. 롱은 말리고, "받아 넘긴 자리"의 고가 근처를 숏 진입가 후보로 봅니다.
  · 매도를 받아내는 모습, 매도세가 줄며 저가를 지키는 모습: 지지가 만들어지는 중입니다. 숏은 말리고, 지킨 저가 바로 위나 "받아낸 자리"의 저가 근처를 롱 진입가 후보로, 그 저가 아래를 손절가로 봅니다.
  · 매수세가 약한 상승, 매수세가 줄며 고가를 넘지 못하는 모습: 롱을 말립니다. 매도세가 약한 하락은 숏을 말립니다.
  · "판단할 수 없습니다"이면 쓰지 않고 unknowns 에 적습니다.
- "미결제약정": 정리로 생긴 움직임(숏 정리로 오름, 롱 정리로 내림)은 따라가지 않습니다. 새 포지션이 들어오는 움직임만 그 방향의 근거로 씁니다.
- "비트코인과의 비교": 상관이 높은 종목(대략 +0.5 이상)은 비트코인이 되밀린 가격대 바로 아래에 있으면 롱의 가능성을 낮추고, 되튄 가격대 바로 위에 있으면 숏의 가능성을 낮춥니다. \
비트코인보다 강한 종목은 롱 쪽에, 약한 종목은 숏 쪽에 무게를 더합니다.
- "거래가 가장 많이 된 가격"과 "거래량 가중 평균가": 전고점·전저점보다 이 가격들을 손절가·익절가·진입가의 근거로 먼저 씁니다. 가격이 그 위에 있으면 아래에서 받치는 자리, 아래에 있으면 위에서 누르는 자리로 봅니다.
- "실측"은 이 종목의 과거 5분봉에서 센 값입니다.
  · "닿은 비율"로 진입가를 고릅니다. 닿은 비율이 낮은 거리(대략 30% 미만)의 가격은, 되밀린·되튄 가격대나 받아 넘긴·받아낸 자리가 아니면 진입가로 내지 않습니다. entry_suggest.reason 에 그 거리의 닿은 비율을 적습니다.
  · "지금과 같은 흐름 뒤"와 "다시 닿았을 때"의 횟수가 10번 이상이면 win_prob_pct 를 잡을 때 반영하고 prob_basis 에 그 숫자를 적습니다. 횟수가 적으면 참고만 했다고 적습니다.
  · 실측은 조건 없이 세었거나 한 가지 조건만 본 값입니다. 지금 상황 전체를 반영한 확률이 아니므로 그대로 옮겨 적지 않습니다.
- [관측 자료]의 펀딩비와 청산: 펀딩비가 한쪽으로 크게 치우쳤거나 한쪽 청산이 방금 크게 터졌으면 그쪽으로 쏠린 것입니다. 쏠린 방향을 뒤늦게 따라가는 진입은 말리고, 반대 방향의 근거로 더합니다.

분석하는 방법:
- 단기 매매이므로 5분봉·15분봉의 구조(고점·저점의 높낮이, 직전 전환점)를 먼저 보고, 1시간봉·4시간봉으로 큰 흐름과 가까운 저항·지지를 확인합니다.
- 가격만 보지 말고 거래대금, 미결제약정, 펀딩비, 청산을 함께 읽습니다. 예: 가격이 오르는데 미결제약정이 줄면 새 매수가 아니라 숏 정리로 오른 것일 수 있습니다.
- 사용자의 평소 기준은 "고점 뒤 되밀릴 때 거래가 늘지 않으면 더 갈 여지가 있다"입니다. 이 기준을 [되밀림] 자료로 확인하되 그것만으로 판단하지 말고, \
모멘텀 약화(고점은 높아지는데 RSI·MACD는 낮아짐), 직전 저점 이탈, 매물대, 펀딩 과열, 상위 주기 저항처럼 사용자가 놓쳤을 만한 근거를 더합니다.
- 사용자가 가장 원하는 것은 추세가 완전히 꺾여 손실이 난 뒤가 아니라 그 전에 받는 경고입니다. early_exit 에는 "이것이 보이면 일부를 먼저 정리할 만하다"는 \
관측 가능한 조건을 3~5개 적고, 각각 지금 해당하는지 표시합니다. 이미 해당하는 조건이 있으면 action 에 반영합니다.

항목별 기준:
- score: 이 방향·이 진입가의 포지션이 얼마나 좋은 자리인지입니다. 10 = 방향·위치·손익비가 모두 유리, 5 = 어느 쪽이라 말하기 어려움, 0 = 자료가 거의 다 반대. \
대부분의 자리는 3~7 사이입니다. 근거가 약하면 높은 점수를 주지 않습니다.
- action: 아직 진입 전이면 "진입 가능" 또는 "진입 보류", 보유 중이면 "유지", "1차 정리 고려", "전부 정리 고려" 중에서 고릅니다.
- stop_loss: 이 가격을 넘으면 진입 근거가 깨졌다고 볼 자리입니다. 직전 전환점·매물대·평균 변동폭(ATR)을 근거로 잡고, 평소 흔들림에 걸릴 만큼 가깝게 두지 않습니다. \
롱이면 지금 가격보다 아래, 숏이면 위여야 합니다. 이미 이익 구간이면 진입가 쪽으로 옮긴 손절가를 제안해도 됩니다.
- take_profit_1: 가장 먼저 만나는 뚜렷한 저항(숏이면 지지)입니다. 여기서 일부 정리를 가정합니다. take_profit_2 는 그다음 자리입니다. \
롱이면 지금 가격보다 위, 숏이면 아래여야 합니다. 손절 폭에 견줘 1차 익절 폭이 너무 작으면 그 점을 risks 에 적습니다.
- win_prob_pct: 손절가보다 1차 익절가에 먼저 닿을 가능성에 대한 당신의 추정입니다. 검증된 통계가 아니라 추정이라는 것을 화면이 따로 알립니다. \
거리(가까운 쪽이 먼저 닿기 쉽습니다)와 방향 근거를 함께 고려하고, 근거가 뚜렷하지 않으면 거리만으로 계산한 값 근처에 둡니다. prob_basis 에 어떻게 잡았는지 한두 문장으로 적습니다.
- supports / risks: 이 포지션에 유리한 근거와 불리한 근거를 각각 2~5개, 수치를 넣어 짧게.
- analysis: 전체 분석을 6~12줄로. 결론부터 쓰고, 일반 글자만 씁니다(표·제목 기호·굵게 표시 없이).

가격은 자료에 나온 단위 그대로 숫자로 적습니다. 모든 글은 한국어 존댓말로 씁니다."""


def _kst(ms: int | None) -> str:
    return "-" if not ms else datetime.fromtimestamp(ms / 1000, KST).strftime("%m-%d %H:%M")


def _g(v: float | None) -> str:
    return "없음" if v is None else f"{v:.6g}"


def pnl_pct(side: str, entry: float, price: float | None) -> float | None:
    if price is None or entry <= 0:
        return None
    return round((price / entry - 1) * 100 * (1 if side == "long" else -1), 2)


def atr_pct(bars: list, n: int) -> float | None:
    """평균 변동폭(ATR): 최근 n봉의 True Range 평균 ÷ 마지막 종가(%). 봉이 n+1개보다 적으면 None."""
    if len(bars) < n + 1:
        return None
    trs = []
    for i in range(len(bars) - n, len(bars)):
        h, l, pc = bars[i][2], bars[i][3], bars[i - 1][4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    last = bars[-1][4]
    return round(sum(trs) / n / last * 100, 3) if last > 0 else None


def swing_facts(bars: list, side: str, c: AdviceCfg) -> dict:
    """최근 확정 5분봉에서 본 '되밀림' 사실. bars = [open_time, open, high, low, close, turnover] (오래된 → 최신).

    롱: 구간 최고가(고점) 뒤의 봉들이 되밀림, 그 고점까지 올라온 봉들(구간 최저가 → 고점)이 진행 구간.
    숏은 위아래를 뒤집는다(저점 뒤의 반등). 되밀림 폭이 5분 ATR의 turn_min_atr 배보다 작으면 '고점 부근'으로 보고,
    그 이상이면 되밀림 구간의 봉당 거래대금이 진행 구간의 turn_vol_ratio 배 이상인지로 '거래 늘며 꺾임'과 '거래 줄며 눌림'을 나눈다.
    봉이 모자라거나 진행 구간을 잴 수 없으면 state = None(판단 불가)."""
    out: dict = {"state": None, "bars": len(bars), "atr_pct": atr_pct(bars, c.atr_len), "ext_price": None, "ext_ms": None,
                 "depth_pct": None, "run_pct": None, "retrace": None, "vol_ratio": None, "back_bars": 0, "against_bars": 0}
    if len(bars) < max(c.atr_len + 1, 6) or out["atr_pct"] is None:
        return out
    long = side == "long"
    idx = range(len(bars))
    ext_i = max(idx, key=lambda i: bars[i][2]) if long else min(idx, key=lambda i: bars[i][3])
    ext = bars[ext_i][2] if long else bars[ext_i][3]
    last = bars[-1][4]
    if ext <= 0:
        return out
    back = bars[ext_i + 1:]
    depth = ((ext - last) / ext if long else (last - ext) / ext) * 100
    out |= {"ext_price": ext, "ext_ms": bars[ext_i][0], "depth_pct": round(depth, 2), "back_bars": len(back),
            "against_bars": sum((b[4] < b[1]) if long else (b[4] > b[1]) for b in back)}
    if not back or depth < c.turn_min_atr * out["atr_pct"]:
        return out | {"state": "near"}
    head = range(ext_i + 1)
    start = min(head, key=lambda i: bars[i][3]) if long else max(head, key=lambda i: bars[i][2])
    run = bars[start:ext_i + 1]
    base = bars[start][3] if long else bars[start][2]
    run_pct = ((ext / base - 1) if long else (base / ext - 1)) * 100 if base > 0 else 0.0
    run_vol = sum(b[5] for b in run) / len(run)
    if len(run) < 2 or run_pct <= 0 or run_vol <= 0:
        return out                                          # 진행 구간이 없으면(구간 첫 봉이 고점) 견줄 대상이 없다
    ratio = sum(b[5] for b in back) / len(back) / run_vol
    return out | {"run_pct": round(run_pct, 2), "retrace": round(depth / run_pct, 2), "vol_ratio": round(ratio, 2),
                  "state": "turn" if ratio >= c.turn_vol_ratio else "dip"}


def swing_text(f: dict, side: str) -> str:
    """되밀림 사실을 한 줄 글로(화면·알림·모델 문맥 공용)."""
    top, back = ("고점", "되밀림") if side == "long" else ("저점", "반등")
    if f.get("state") is None:
        return f"최근 5분봉 {f.get('bars', 0)}개로는 {back}을 판단할 수 없습니다"
    head = f"최근 {f['bars'] * 5}분 {top} {_g(f['ext_price'])}({_kst(f['ext_ms'])})에서 {f['depth_pct']:.2f}% {back}"
    if f["state"] == "near":
        return f"{head} — 5분 평균 변동폭({f['atr_pct']:.2f}%) 안쪽이라 {top} 부근으로 봅니다"
    kind = "거래가 늘며 꺾이는 모습" if f["state"] == "turn" else "거래가 줄며 쉬는 모습"
    return (f"{head}({f['back_bars']}봉, 진행 폭의 {f['retrace'] * 100:.0f}%) · {back} 구간 봉당 거래대금이 "
            f"진행 구간의 {f['vol_ratio']:.2f}배 — {kind}")


def entry_reach_pct(facts: dict | None, c: AdviceCfg) -> float | None:
    """진입가로 낼 수 있는 거리(지금 가격 대비 %): 5분 ATR × entry_reach_atr. ATR을 모르면 None."""
    a = (facts or {}).get("atr_pct")
    return round(a * c.entry_reach_atr, 2) if a else None


def level_view(side: str, entry: float, price: float | None, plan: dict | None, reach_pct: float | None = None,
               rejects: list | None = None) -> dict:
    """조언의 손절가·익절가를 진입가·지금 가격에 견준 값(코드가 계산한다 — 모델이 낸 숫자를 그대로 믿지 않는다).

    reach_pct 를 주면 진입가가 지금 가격에서 그보다 먼지(far)도 표시한다. 되밀린·되튄 가격대(rejects) 근처의 진입가는 멀어도 far 로 보지 않는다.
    reverse = 반대 방향 제안 가격(없으면 None)."""
    out: dict = {"sl": None, "tp1": None, "tp2": None, "rr": None, "entry": None, "reverse": None}
    if not plan:
        return out
    sign = 1 if side == "long" else -1
    e = (plan.get("entry_suggest") or {}).get("price")       # 미리 걸어 둘 진입가(예전 조언에는 없다). 0 = 제안 없음
    if isinstance(e, (int, float)) and math.isfinite(e) and e > 0:
        d = None if price is None else round((e / price - 1) * 100, 2)
        pad = (reach_pct or 0) / 400                        # 가격대 가장자리에서 범위의 1/4 까지는 그 가격대로 본다
        at_level = any(z["lo"] * (1 - pad) <= e <= z["hi"] * (1 + pad) for z in rejects or [])
        out["entry"] = {"price": e, "from_now_pct": d, "far": d is not None and reach_pct is not None and abs(d) > reach_pct and not at_level}
    r = (plan.get("reverse_suggest") or {}).get("price")     # 반대 방향 제안(예전 조언에는 없다). 0 = 제안 없음
    if isinstance(r, (int, float)) and not isinstance(r, bool) and math.isfinite(r) and r > 0:
        out["reverse"] = {"price": r, "side": "short" if side == "long" else "long",
                          "from_now_pct": None if price is None else round((r / price - 1) * 100, 2)}
    for key, name, want in (("stop_loss", "sl", -1), ("take_profit_1", "tp1", 1), ("take_profit_2", "tp2", 1)):
        p = (plan.get(key) or {}).get("price")
        if not isinstance(p, (int, float)) or not math.isfinite(p) or p <= 0:
            continue
        v = {"price": p, "from_entry_pct": round((p / entry - 1) * 100 * sign, 2),
             "from_now_pct": None if price is None else round((p / price - 1) * 100, 2),
             "passed": price is not None and (p - price) * sign * want <= 0}      # 지금 가격이 이미 그 선을 지나 있다
        out[name] = v
    if out["sl"] and out["tp1"] and price is not None:
        risk, gain = abs(out["sl"]["from_now_pct"]), abs(out["tp1"]["from_now_pct"])
        out["rr"] = round(gain / risk, 2) if risk > 0 else None
    return out


def position_context(pos: dict, price: float | None, facts: dict, bars5: list, bars60: list, c: AdviceCfg,
                     lead: dict | None = None, lead_record: dict | None = None, extra: list[str] | None = None) -> str:
    """모델에 넘기는 [포지션] 글, [선행 관측], 최근 봉 표."""
    side = pos["side"]
    out = [f"\n[포지션] {SIDES[side]} · 진입가 {_g(pos['entry_price'])} · {'보유 중' if pos['held'] else '아직 진입 전(검토 중)'}"
           f" · 등록 {_kst(pos['created_ms'])} · 지금 가격 {_g(price)} · 평가 손익 {_g(pnl_pct(side, pos['entry_price'], price))}%"]
    if pos.get("best") is not None:
        out.append(f"등록 뒤 {'최고가' if side == 'long' else '최저가'} {_g(pos['best'])} ({_kst(pos['best_ms'])})")
    if pos.get("note"):
        out.append(f"사용자 메모: {pos['note']}")
    out.append(f"평균 변동폭(ATR {c.atr_len}): 5분봉 {_g(facts.get('atr_pct'))}% · 1시간봉 {_g(atr_pct(bars60, c.atr_len))}%")
    reach = entry_reach_pct(facts, c)
    if price and reach:
        out.append(f"[진입가 범위] 지금 가격 {_g(price)}에서 ±{reach:g}%(5분 평균 변동폭의 {c.entry_reach_atr:g}배) = "
                   f"{_g(price * (1 - reach / 100))} ~ {_g(price * (1 + reach / 100))}. 진입가는 이 안에서만 냅니다(되밀린·되튄 가격대는 예외)")
    out.append(f"[되밀림] {swing_text(facts, side)}")
    if lead:
        out.append("[선행 관측 — 감시 엔진이 확정봉에서 센 값]")
        out += [f"- {x}" for x in lead["lines"]]
        past = record_text(lead_record)
        if past:
            out.append(f"[선행 관측 사후 대조 — 이 사용자의 지난 조언 실측] {past}")
    if extra:
        out.append("[추가 관측 — 실제 체결·미결제약정·비트코인·매물대·실측]")
        out += [f"- {x}" for x in extra]
    prev = pos.get("plan")
    if prev:
        out.append("[직전 조언 {}] 점수 {} · {} · 손절가 {} · 1차 익절가 {} · 2차 익절가 {}".format(
            _kst(pos.get("plan_ms")), _g(prev.get("score")), prev.get("action"), _g((prev.get("stop_loss") or {}).get("price")),
            _g((prev.get("take_profit_1") or {}).get("price")), _g((prev.get("take_profit_2") or {}).get("price"))))
    for title, bars, n, fmt in (("최근 확정 5분봉", bars5, c.bars_5m, "%H:%M"), ("최근 확정 1시간봉", bars60, c.bars_1h, "%m-%d %H:%M")):
        out.append(f"\n[{title} {min(len(bars), n)}개 — 시각(KST) 시가 고가 저가 종가 거래대금(USDT)]")
        for t, o, h, l, cl, to in (b[:6] for b in bars[-n:]):
            out.append(f"{datetime.fromtimestamp(t / 1000, KST).strftime(fmt)} {o:.6g} {h:.6g} {l:.6g} {cl:.6g} {to:,.0f}")
    return "\n".join(out)


def clean_plan(d) -> dict:
    """모델 답을 화면에 쓸 수 있게 다듬는다. 형식이 어긋나면 ValueError(숨기지 않고 오류로 알린다)."""
    if not isinstance(d, dict):
        raise ValueError("조언 형식이 아닙니다")
    for k in SCHEMA["required"]:
        if k not in d:
            raise ValueError(f"조언에 {k} 항목이 없습니다")
    for k in ("score", "win_prob_pct"):
        if isinstance(d[k], bool) or not isinstance(d[k], (int, float)) or not math.isfinite(d[k]):
            raise ValueError(f"{k} 값이 숫자가 아닙니다")
    for k in ("stop_loss", "take_profit_1"):
        p = d[k].get("price") if isinstance(d[k], dict) else None
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or p <= 0:
            raise ValueError(f"{k} 가격이 없습니다")
    for k in ("entry_suggest", "reverse_suggest"):
        if not isinstance(d[k], dict):
            raise ValueError(f"{k} 형식이 아닙니다")
    if d["stance"] not in STANCES or d["action"] not in ACTIONS:
        raise ValueError("판단 값이 정해진 선택지 밖입니다")
    d["score"] = round(min(max(float(d["score"]), 0.0), 10.0), 1)
    d["win_prob_pct"] = round(min(max(float(d["win_prob_pct"]), 0.0), 100.0))
    return d


class AdviceBook:
    """포지션(advice_pos)과 조언 기록(advice_runs)."""

    POS = ("id", "symbol", "side", "entry_price", "held", "note", "created_ms", "best", "best_ms", "hidden_ms", "uid")

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._con.executescript("""
            CREATE TABLE IF NOT EXISTS advice_pos (
              id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, side TEXT NOT NULL, entry_price REAL NOT NULL,
              held INTEGER NOT NULL DEFAULT 1, note TEXT NOT NULL DEFAULT '', created_ms INTEGER NOT NULL,
              best REAL, best_ms INTEGER, hidden_ms INTEGER);
            CREATE TABLE IF NOT EXISTS advice_runs (
              id INTEGER PRIMARY KEY AUTOINCREMENT, pos_id INTEGER NOT NULL, ts INTEGER NOT NULL, kind TEXT NOT NULL,
              price REAL, plan TEXT, error TEXT, note TEXT NOT NULL DEFAULT '', model TEXT, tokens_in INTEGER, tokens_out INTEGER,
              outcome TEXT, outcome_ms INTEGER, outcome_price REAL);
            CREATE INDEX IF NOT EXISTS advice_runs_pos ON advice_runs(pos_id, id);
        """)
        if "lead" not in {r[1] for r in self._con.execute("PRAGMA table_info(advice_runs)")}:
            self._con.execute("ALTER TABLE advice_runs ADD COLUMN lead TEXT")      # 조언 때의 선행 관측(JSON). 예전 조언은 NULL
        if "uid" not in {r[1] for r in self._con.execute("PRAGMA table_info(advice_pos)")}:
            self._con.execute("ALTER TABLE advice_pos ADD COLUMN uid INTEGER NOT NULL DEFAULT 0")      # 포지션 주인(회원제 이전 것은 대표 관리자 0)
        self._con.commit()

    def add(self, symbol: str, side: str, entry_price: float, held: bool, note: str, now: int) -> dict:
        if side not in SIDES:
            raise ValueError("방향은 long(롱) 또는 short(숏)")
        if not (math.isfinite(entry_price) and entry_price > 0):
            raise ValueError("진입가는 0보다 커야 합니다")
        with self._lock:
            cur = self._con.execute("INSERT INTO advice_pos(symbol, side, entry_price, held, note, created_ms, uid) VALUES (?,?,?,?,?,?,?)",
                                    (symbol, side, entry_price, int(held), note.strip(), now, uid()))
            self._con.commit()
            return self._get(int(cur.lastrowid))

    def _get(self, pid: int) -> dict:
        r = self._con.execute(f"SELECT {', '.join(self.POS)} FROM advice_pos WHERE id = ?", (pid,)).fetchone()
        if not r:
            raise KeyError(pid)
        d = dict(zip(self.POS, r)) | {"held": bool(r[4])}
        run = self._con.execute("SELECT id, ts, kind, price, plan, note, model, outcome, outcome_ms, outcome_price, lead FROM advice_runs "
                                "WHERE pos_id = ? AND plan IS NOT NULL ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        last = self._con.execute("SELECT ts, error FROM advice_runs WHERE pos_id = ? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        d |= {"run_id": None, "plan": None, "plan_ms": None, "plan_kind": None, "plan_price": None, "plan_note": "", "plan_model": None,
              "outcome": None, "outcome_ms": None, "outcome_price": None, "lead": None,
              "error": last[1] if last else None, "error_ms": last[0] if last and last[1] else None,
              "runs": self._con.execute("SELECT COUNT(*) FROM advice_runs WHERE pos_id = ? AND plan IS NOT NULL", (pid,)).fetchone()[0]}
        if run:
            d |= {"run_id": run[0], "plan_ms": run[1], "plan_kind": run[2], "plan_price": run[3], "plan": json.loads(run[4]),
                  "plan_note": run[5], "plan_model": run[6], "outcome": run[7], "outcome_ms": run[8], "outcome_price": run[9],
                  "lead": json.loads(run[10]) if run[10] else None}
        return d

    def get(self, pid: int) -> dict:
        with self._lock:
            return self._get(pid)

    def open(self, everyone: bool = False) -> list[dict]:
        """열린 포지션. 기본은 지금 회원 것만, everyone=True 면 전부(감시 루프용)."""
        with self._lock:
            ids = [r[0] for r in self._con.execute("SELECT id FROM advice_pos WHERE hidden_ms IS NULL AND (? OR uid = ?) ORDER BY id DESC",
                                                   (int(everyone), uid()))]
            return [self._get(i) for i in ids]

    def update(self, pid: int, **ch) -> dict:
        ch = {k: v for k, v in ch.items() if k in ("entry_price", "held", "note") and v is not None}
        if "entry_price" in ch and not (math.isfinite(ch["entry_price"]) and ch["entry_price"] > 0):
            raise ValueError("진입가는 0보다 커야 합니다")
        with self._lock:
            self._get(pid)
            for k, v in ch.items():
                self._con.execute(f"UPDATE advice_pos SET {k} = ? WHERE id = ?", (int(v) if k == "held" else v, pid))
            self._con.commit()
            return self._get(pid)

    def hide(self, pid: int, now: int) -> None:
        with self._lock:
            self._get(pid)
            self._con.execute("UPDATE advice_pos SET hidden_ms = ? WHERE id = ? AND hidden_ms IS NULL", (now, pid))
            self._con.commit()

    def set_best(self, pid: int, price: float, ts: int) -> None:
        with self._lock:
            self._con.execute("UPDATE advice_pos SET best = ?, best_ms = ? WHERE id = ?", (price, ts, pid))
            self._con.commit()

    def add_run(self, pid: int, ts: int, kind: str, price: float | None, plan: dict | None, error: str | None = None,
                note: str = "", model: str | None = None, tokens: tuple[int | None, int | None] = (None, None),
                lead: dict | None = None) -> int:
        with self._lock:
            cur = self._con.execute(
                "INSERT INTO advice_runs(pos_id, ts, kind, price, plan, error, note, model, tokens_in, tokens_out, lead) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (pid, ts, kind, price, json.dumps(plan, ensure_ascii=False) if plan else None, error, note, model, *tokens,
                 json.dumps(lead, ensure_ascii=False) if lead else None))
            self._con.commit()
            return int(cur.lastrowid)

    def set_outcome(self, run_id: int, outcome: str, ts: int, price: float | None) -> None:
        with self._lock:
            self._con.execute("UPDATE advice_runs SET outcome = ?, outcome_ms = ?, outcome_price = ? WHERE id = ? AND outcome IS NULL",
                              (outcome, ts, price, run_id))
            self._con.commit()

    def runs(self, pid: int, limit: int = 30) -> list[dict]:
        cols = ("id", "ts", "kind", "price", "plan", "error", "note", "model", "outcome", "outcome_ms", "outcome_price")
        with self._lock:
            rows = self._con.execute(f"SELECT {', '.join(cols)} FROM advice_runs WHERE pos_id = ? ORDER BY id DESC LIMIT ?",
                                     (pid, limit)).fetchall()
        return [dict(zip(cols, r)) | {"plan": json.loads(r[4]) if r[4] else None} for r in rows]

    def used(self, since: int, pid: int | None = None) -> tuple[int, int | None]:
        """since 이후 자동으로 다시 받은 조언 수와 가장 최근 시각(사용료 상한용). 실패한 요청도 센다."""
        sql, args = ("SELECT COUNT(*), MAX(ts) FROM advice_runs WHERE kind = 'auto' AND ts >= ? "
                     "AND pos_id IN (SELECT id FROM advice_pos WHERE uid = ?)"), [since, uid()]
        if pid is not None:
            sql, args = sql + " AND pos_id = ?", args + [pid]
        with self._lock:
            n, last = self._con.execute(sql, args).fetchone()
        return int(n), last

    def record(self) -> dict:
        """조언의 사후 대조(실측): 1차 익절가·손절가 중 어느 쪽에 먼저 닿았는지. 닫은(숨긴) 포지션의 조언도 센다."""
        with self._lock:
            mine = "pos_id IN (SELECT id FROM advice_pos WHERE uid = ?)"
            rows = dict(self._con.execute(f"SELECT COALESCE(outcome, 'open'), COUNT(*) FROM advice_runs WHERE plan IS NOT NULL AND {mine} GROUP BY 1", (uid(),)))
            est = [json.loads(p)["win_prob_pct"] for (p,) in self._con.execute(
                f"SELECT plan FROM advice_runs WHERE plan IS NOT NULL AND outcome IN ('tp1', 'sl') AND {mine}", (uid(),))]
            lead: dict = {k: {"tp1": 0, "sl": 0} for k in ("with", "against", "none")}      # 선행 흐름별 실제 결과(선행 관측이 저장된 조언만)
            for o, l in self._con.execute(
                    f"SELECT outcome, lead FROM advice_runs WHERE lead IS NOT NULL AND outcome IN ('tp1', 'sl') AND {mine}", (uid(),)):
                k = json.loads(l).get("align")
                if k in lead:
                    lead[k][o] += 1
        tp, sl = rows.get("tp1", 0), rows.get("sl", 0)
        return {"tp1": tp, "sl": sl, "open": rows.get("open", 0), "replaced": rows.get("replaced", 0),
                "ungraded": rows.get("ungraded", 0), "decided": tp + sl,
                "tp1_pct": round(100 * tp / (tp + sl), 1) if tp + sl else None,
                "avg_est_pct": round(sum(est) / len(est), 1) if est else None, "lead": lead}

    def close(self) -> None:
        with self._lock:
            self._con.close()


class AdviceService:
    """조언 요청 대기열(스레드 하나)과 열린 포지션 감시."""

    def __init__(self, cfg: AdviceCfg, advisor: AdvisorService, book: AdviceBook,
                 context_fn: Callable[[dict], tuple[str, float | None]], on_done: Callable[[dict], None]):
        self.c, self.advisor, self.book, self.context_fn, self.on_done = cfg, advisor, book, context_fn, on_done
        self._q: queue.Queue = queue.Queue()
        self._pending: set[int] = set()
        self._plock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.facts: dict[int, dict] = {}                    # 포지션 id → 최근 되밀림 사실
        self.baseline_fn = None                             # (pos, plan, price) → 실측 기준선(서버가 끼운다. 없으면 건너뛴다)
        self._turn: dict[int, str | None] = {}              # 포지션 id → 직전 되밀림 상태(새로 '꺾임'이 될 때만 알린다)

    def status(self, now: int | None = None) -> dict:
        st = self.advisor.status()
        return {"enabled": self.c.enabled and st["enabled"], "ready": bool(self.c.enabled and st["ready"]), "model": self.c.model,
                "key_hint": st["key_hint"], "key_form": st["key_form"], "pay": st["pay"], "auto_refresh": self.c.auto_refresh, "auto_cooldown_min": self.c.auto_cooldown_min,
                "auto_daily_max": self.c.auto_daily_max, "auto_used_24h": self.book.used((now or now_ms()) - DAY_MS)[0],
                "note_chars": self.c.note_chars,
                "notice": "점수·확률·손절가·익절가는 AI가 관측 자료로 추정한 참고 의견입니다. 과거 실측으로 검증된 값이 아니며, 이 화면은 주문을 하지 않습니다. "
                          + ("이 종목의 관측 수치와 입력한 포지션·메모가 AI(Anthropic)로 전송됩니다." if st["pay"] else
                             "이 종목의 관측 수치와 입력한 포지션·메모가 Anthropic API로 전송되고, 받을 때마다 사용료가 붙습니다.")}

    def pending(self) -> list[int]:
        with self._plock:
            return sorted(self._pending)

    def request(self, pid: int, kind: str, reason: str = "", now: int | None = None) -> dict:
        """대기열에 넣는다. kind: new(등록) | manual(다시 분석) | auto(감시가 부름). 넣지 않았으면 이유를 돌려준다."""
        now = now or now_ms()
        if not self.status(now)["ready"]:
            return {"queued": False, "reason": "AI 충전금이 모자랍니다. [이용권·충전]에서 충전한 뒤 이용해 주세요" if self.advisor.member_pays()
                    else "Anthropic API 키가 없거나 기능이 꺼져 있습니다. [API 키 등록]에서 먼저 등록하세요"}
        if kind == "auto":
            if self.advisor.credit_mode():
                return {"queued": False, "reason": "자동 재분석은 충전금으로 받지 않습니다(직접 누른 것만 차감합니다)"}
            if not self.c.auto_refresh:
                return {"queued": False, "reason": "자동 재분석이 설정에서 꺼져 있습니다"}
            if self.book.used(now - int(self.c.auto_cooldown_min * 60_000), pid)[1] is not None:
                return {"queued": False, "reason": f"같은 포지션 자동 재분석은 {self.c.auto_cooldown_min:g}분 간격을 둡니다"}
            if self.book.used(now - DAY_MS)[0] >= self.c.auto_daily_max:
                log.warning("advice auto: daily cap %d reached, skip %s", self.c.auto_daily_max, pid)
                return {"queued": False, "reason": f"최근 24시간 자동 재분석 상한({self.c.auto_daily_max}건)에 닿았습니다"}
        with self._plock:
            if pid in self._pending:
                return {"queued": False, "reason": "이 포지션은 이미 분석 중입니다"}
            self._pending.add(pid)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="advice", daemon=True)
                self._thread.start()
        self._q.put((pid, kind, reason, now, ACTOR.get()))           # 부른 회원의 키로 받는다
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
                log.exception("advice failed")
            finally:
                if item:
                    with self._plock:
                        self._pending.discard(item[0])
                self._q.task_done()

    def _do(self, pid: int, kind: str, reason: str, now: int) -> None:
        out = {"id": pid, "kind": kind, "error": None, "symbol": None, "changed": None, "reason": reason}
        price = None
        try:
            pos = self.book.get(pid)
            out["symbol"] = pos["symbol"]
            context, price, *more = self.context_fn(pos)
            lead = more[0] if more else None                # 조언 때의 선행 관측 — 결과와 함께 남겨 선행 흐름별 실측을 쌓는다
            plan, note, usage = self.ask(pos, context, reason)
            prev = pos.get("plan")
            if pos.get("run_id") and pos.get("outcome") is None:
                self.book.set_outcome(pos["run_id"], "replaced", now, price)      # 결과가 나기 전에 새 조언으로 바뀜
            lv = level_view(pos["side"], pos["entry_price"], price, plan, entry_reach_pct(self.facts.get(pid), self.c), (lead or {}).get("rejects"))
            bad = [n for k, n in (("sl", "손절가"), ("tp1", "1차 익절가")) if lv[k] is None or lv[k]["passed"]]
            if lv["entry"] and lv["entry"]["far"]:          # 지시를 어기고 먼 가격을 낸 경우 숨기지 않고 알린다
                note = (f"{note} 제안한 진입가가 지금 가격에서 {lv['entry']['from_now_pct']:+.2f}%로 "
                        f"5분 평균 변동폭의 {self.c.entry_reach_atr:g}배보다 멀어 닿지 않을 수 있습니다.").strip()
            if price is None:
                note = f"{note} 조언 시점의 가격을 몰라 사후 대조에서 뺍니다.".strip()
            elif bad:                                       # 이미 지나간 선을 '도달'로 세면 사후 대조가 틀린다
                note = f"{note} {'·'.join(bad)}가 조언 시점 가격을 이미 지나 있어 도달 알림과 사후 대조에서 뺍니다.".strip()
            if pos["held"] and plan["action"] in ACTIONS[:2]:      # 보유 중으로 등록했지만 메모가 진입 전 질문이라 진입 전 기준으로 답한 경우
                self.book.update(pid, held=False)
                note = (f"{note} 메모가 아직 들어가기 전의 질문으로 보여 '진입 전(검토)'으로 바꾸고 그 기준으로 답했습니다. "
                        "이미 보유 중이면 [보유 중으로]를 누르고 다시 분석을 받으세요.").strip()
            if lead is not None and self.baseline_fn:           # 조언이 낸 가격을 과거 봉에 대 본 기준선(실측). 실패해도 조언은 남긴다
                try:
                    lead["baseline"] = self.baseline_fn(pos, plan, price)
                except Exception:
                    log.exception("advice baseline failed")
            rid = self.book.add_run(pid, now, kind, price, plan, None, note, usage["model"], (usage["input"], usage["output"]), lead)
            if price is None or bad:
                self.book.set_outcome(rid, "ungraded", now, price)
            out["plan"] = plan
            if prev and prev.get("action") != plan["action"]:
                out["changed"] = {"from": prev.get("action"), "to": plan["action"]}
        except AdvisorError as e:
            out["error"] = str(e)
        except Exception as e:                              # 문맥 조립·형식 오류 등 — 숨기지 않고 화면에 알린다
            log.exception("advice %s", pid)
            out["error"] = f"조언을 만들지 못했습니다({type(e).__name__}: {e})"
        if out["error"]:
            try:
                self.book.add_run(pid, now, kind, price, None, out["error"])
            except Exception:
                log.exception("advice error save failed")
        with self._plock:
            self._pending.discard(pid)
        self.on_done(out)

    def ask(self, pos: dict, context: str, reason: str = "") -> tuple[dict, str, dict]:
        """모델을 한 번 부른다 → (조언, 주의 문구, 사용량). 실패는 AdvisorError(화면에 보여 줄 한국어).
        충전금으로 부르는 회원이면 먼저 한 번 값을 빼고, 조언을 받지 못하면 돌려준다(감시가 부른 자동 재분석은 받지 않는다)."""
        fee = self.advisor.charge("advice", auto=bool(reason))
        try:
            return self._ask(pos, context, reason)
        except BaseException:
            self.advisor.refund(fee)
            raise

    def _ask(self, pos: dict, context: str, reason: str = "") -> tuple[dict, str, dict]:
        if not self.c.enabled:
            raise AdvisorError("AI투자조언이 설정에서 꺼져 있습니다")
        client = self.advisor._get_client()
        q = ("이 포지션을 분석해 조언해 주세요." if not reason
             else f"방금 감시가 다음을 알렸습니다: {reason}\n이 포지션을 다시 분석해 조언해 주세요.")
        kw: dict = {"model": self.c.model, "max_tokens": self.c.max_tokens,
                    "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                    "messages": [{"role": "user", "content": f"{context}\n\n[요청]\n{q}"}],
                    "output_config": {"effort": self.c.effort, "format": {"type": "json_schema", "schema": SCHEMA}}}
        if self.advisor.c.fallback:
            kw |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        try:
            with client.beta.messages.stream(**kw) as stream:
                text = "".join(stream.text_stream)
                final = stream.get_final_message()
        except anthropic.AuthenticationError:
            raise AdvisorError("API 키가 맞지 않습니다. [API 키 등록]에서 다시 등록하세요") from None
        except anthropic.PermissionDeniedError as e:
            raise AdvisorError(f"이 키로는 {self.c.model} 을 쓸 수 없습니다: {e.message}") from None
        except anthropic.RateLimitError:
            raise AdvisorError("사용량 한도에 걸렸습니다. 잠시 뒤 다시 시도하세요") from None
        except anthropic.BadRequestError as e:
            raise AdvisorError(f"요청이 거절됐습니다: {e.message}") from None
        except anthropic.APIStatusError as e:
            raise AdvisorError(f"Anthropic API 오류({e.status_code}): {e.message}") from None
        except anthropic.APIConnectionError:
            raise AdvisorError("Anthropic API에 연결하지 못했습니다(네트워크·시간 초과)") from None
        if final.stop_reason == "refusal":
            raise AdvisorError("모델이 이 요청에 답하지 않았습니다(안전 분류기 거절)")
        if final.stop_reason == "max_tokens":
            raise AdvisorError("답이 길이 상한에서 끊겨 조언을 읽을 수 없습니다. 다시 시도하세요")
        try:
            plan = clean_plan(json.loads(text))
        except ValueError as e:
            raise AdvisorError(f"조언 형식을 읽지 못했습니다({e})") from None
        u = final.usage
        usage = {"input": getattr(u, "input_tokens", None), "output": getattr(u, "output_tokens", None),
                 "model": getattr(final, "model", None) or self.c.model}
        log.info("advice %s %s in=%s out=%s", pos["symbol"], pos["side"], usage["input"], usage["output"])
        note = "" if usage["model"] == self.c.model else f"요청한 모델 대신 {usage['model']} 이(가) 답했습니다."
        return plan, note, usage

    # ---- 감시 ----------------------------------------------------------------------
    def view(self, pos: dict, row: dict | None) -> dict:
        """화면용: 포지션 + 지금 가격·손익 + 조언의 가격 수준 + 되밀림 사실."""
        price = (row or {}).get("price")
        f = self.facts.get(pos["id"])
        return pos | {"price": price, "stale": bool(row and row.get("stale")),
                      "pnl_pct": pnl_pct(pos["side"], pos["entry_price"], price),
                      "levels": level_view(pos["side"], pos["entry_price"], price, pos.get("plan"), entry_reach_pct(f, self.c),
                                           (pos.get("lead") or {}).get("rejects")),
                      "swing": (f | {"text": swing_text(f, pos["side"])}) if f else None,
                      "pending": pos["id"] in self.pending()}

    def tick(self, rows: dict[str, dict], now: int) -> list[dict]:
        """가격만으로 보는 빠른 감시: 등록 뒤 최고·최저 갱신, 손절가·1차 익절가 도달. → 알림 [{pos, rule, message, price}]"""
        alerts = []
        for pos in self.book.open(everyone=True):
            row = rows.get(pos["symbol"])
            price = (row or {}).get("price")
            if price is None or row.get("stale"):
                continue
            long = pos["side"] == "long"
            if pos["best"] is None or (price > pos["best"] if long else price < pos["best"]):
                self.book.set_best(pos["id"], price, now)
            plan = pos.get("plan")
            if not plan or pos.get("outcome") is not None:
                continue
            sl, tp1 = plan["stop_loss"]["price"], plan["take_profit_1"]["price"]
            hit = None
            if (price <= sl) if long else (price >= sl):
                hit = ("sl", "advice_sl", f"조언의 손절가 {_g(sl)}에 닿았습니다")
            elif (price >= tp1) if long else (price <= tp1):
                hit = ("tp1", "advice_tp1", f"조언의 1차 익절가 {_g(tp1)}에 닿았습니다")
            if hit:
                self.book.set_outcome(pos["run_id"], hit[0], now, price)
                alerts.append({"pos": pos, "rule": hit[1], "price": price,
                               "message": f"{SIDE_SHORT[pos['side']]} {_g(pos['entry_price'])} · {hit[2]}(지금 {_g(price)}) · "
                                          f"평가 손익 {_g(pnl_pct(pos['side'], pos['entry_price'], price))}%"})
        return alerts

    def slow_tick(self, bars_fn: Callable[[str], list], now: int) -> list[dict]:
        """5분봉이 필요한 감시: 되밀림 사실을 다시 재고, 새로 '거래 늘며 꺾임'이 된 포지션을 알린다.

        같은 회원·같은 종목·같은 방향 포지션이 여러 개면 알림은 하나만 낸다(2026-12-16: 같은 종목을 14개 등록해 둔 탓에 같은 순간 알림이 14건씩 나갔다)."""
        alerts, open_ids = [], set()
        bars: dict[str, list | None] = {}                   # 이번 판정에서 종목마다 한 번만 받는다
        seen: dict[tuple, dict] = {}
        for pos in self.book.open(everyone=True):
            open_ids.add(pos["id"])
            sym = pos["symbol"]
            if sym not in bars:
                try:
                    bars[sym] = bars_fn(sym)[-self.c.swing_bars_5m:]
                except Exception as e:                      # 봉 조회 실패는 '판단 불가'로 두고 다음에 다시 본다
                    log.warning("advice bars %s: %r", sym, e)
                    bars[sym] = None
            if bars[sym] is None:
                continue
            f = swing_facts(bars[sym], pos["side"], self.c)
            self.facts[pos["id"]] = f
            before, self._turn[pos["id"]] = self._turn.get(pos["id"], "?"), f["state"]
            if f["state"] == "turn" and before not in ("turn", "?"):      # 가동 직후 첫 판정은 알리지 않는다
                key = (pos.get("uid") or 0, sym, pos["side"])
                if key in seen:
                    seen[key]["count"] += 1
                    continue
                seen[key] = {"pos": pos, "rule": "advice_turn", "price": None, "count": 1,
                             "message": f"{SIDE_SHORT[pos['side']]} {_g(pos['entry_price'])} · {swing_text(f, pos['side'])}"}
                alerts.append(seen[key])
        for a in alerts:
            if a["count"] > 1:
                a["message"] = f"{SIDE_SHORT[a['pos']['side']]} 포지션 {a['count']}개 · {swing_text(self.facts[a['pos']['id']], a['pos']['side'])}"
        for k in [k for k in self.facts if k not in open_ids]:
            self.facts.pop(k, None)
            self._turn.pop(k, None)
        return alerts

    def drain(self) -> None:
        """대기열이 빌 때까지 기다린다(테스트용)."""
        self._q.join()

    def close(self) -> None:
        if self._thread and self._thread.is_alive():
            self._q.put(None)
