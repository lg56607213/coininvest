# SPEC — Coin Radar Lab 개발계획서 v1.0 (2026.12.11)

> 원본: `docs/SPEC_v1.0.pdf` (사용자 제공 PDF). 아래 본문은 PDF에서 텍스트만 추출한 사본이며 표 배치가 일부 흐트러져 있다. 해석이 애매하면 PDF를 기준으로 한다.
>
> **우선순위:** 2026-12-11 사용자 실행 지시가 이 문서의 Phase 0~1 범위를 아래와 같이 바꿨다. 둘이 충돌하면 사용자 지시를 따른다.
>
> | 항목 | SPEC v1.0 | 사용자 지시 (적용) |
> |---|---|---|
> | 시장 | 현물(spot) USDT 우선 | **category=linear (USDT 무기한 선물)** |
> | 봉 | 5분봉 중심 | **1시간봉 + 미결제약정 + 펀딩비** |
> | 샘플 | 대표 10종목 7일 | 10종목 7일 (동일) |
> | 확장 | 50종목 1년 | **전 종목 2년** |
> | 실시간 WS | Phase 1에 포함 | Phase 0~1에서는 보류 → **방향 전환으로 Phase 2 핵심** |
> | 제품 형태 | 일일 리포트·연구 도구 | **"보고서 형식이 아니라 실시간으로 확인하는 에이전트"** (2026-12-11 방향 전환) |
> | 화면 | 게이트 이후 | 실시간 라이브 화면을 Phase 2에서 먼저 만든다 |
> | 게이트 | Phase 3 이후 판정 | Phase 4 검증 게이트 통과 전에는 **모델 확률을 화면에 표시하지 않음**(관측값·과거 실측 빈도만) |
>
> 현재 Phase 구성은 `docs/roadmap.md` 를 따른다.

```text
COIN RADAR LAB / 00

개인 AI 코인 투자비서

개발계획서 및 Claude Code 실행 명세 | v1.0 | 2026.12.11

급등하기 전에 찾고,
하락하기 전에 경고한다.

바이비트 시장 데이터와 과거 급등·급락 사례를 기반으로 시장을 상시 감시하고, 사용자가 설정한 전략과 코인별 주요
이슈를 하나의 화면에서 분석하는 개인용 투자 연구 도구.

  1차 목표 내 PC에서 직접 사용하며 예측 성능을 검증한다. 실제 주문 없이 매매 시나리오와 모의투자를 기록한다.
   유료화·앱·AWS는 검증 이후 진행한다.

핵심 기능     개발 방향
급등·급락 전조  24시간 내 ±30% 이벤트의 사전 패턴을 발굴하고 실시간 유사 사례 탐색

투자 판단 보조  진입 후보 구간, 1·2차 손절/익절, 무효화 조건과 위험도 제시
개인 맞춤 전략  조건 조합, 직접 지정한 과거 차트 구간 검색, 알림과 성과 추적

코인 리서치    코인 개요, 공지, 언락·스냅샷·상장 등 일정과 근거 링크

검증 및 확장   백테스트, 실시간 모의투자, 성과 공개 가능 구조, AWS 이전 준비

문서 사용법: Claude Code에 본 문서를 전달하고 Phase 0부터 순차적으로 구현한다. 기재된 수치·조건은 개발 초기값이며 실측 성능
이나 수익 보장이 아니다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                    01
COIN RADAR LAB / 01

제품 범위 및 운영 원칙

개인 1인용 투자비서 MVP / 향후 구독형 SaaS로 전환할 수 있는 구조

분류      MVP 필수 기능                           후속 확장
시장 감시
예측 연구   현물 USDT 50종목, 5분봉·15분봉·1시간봉·4시간봉·일봉 200종목 이상 및 선물 보조 지표
매매 보조
리서치     ±30% 이벤트 탐색, 유사 패턴, 기준 확률 및 모델 검증   다중 거래소·고급 시계열 모델
사용자 경험
        진입·익절·손절 후보, 손익비, 가상 체결             읽기 전용 잔고 연동 검토

        코인 상세, 공식 공지, 이벤트 달력, 링크 등록         뉴스 자동화·언락 제공사 확장

        로컬 웹, 브라우저 알림, 일일 리포트               PWA·앱 푸시·회원·결제

제품이 답해야 하는 질문

지금 거래량이 비정상적으로 유입되는 종목은? 과거 30% 급등·급락 전의 어떤 구간과 비슷한가? 신호 이후 상승·하
락·횡보가 각각 얼마나 발생했는가? 이미 상승한 종목인가? 현재 리스크와 중요 이벤트는 무엇인가? 내가 지정한 조
건을 만족하는 종목은?

운영 원칙

① AI가 가격·확률을 지어내지 않는다. 수치 계산은 데이터 엔진이 수행하고 LLM은 설명에만 사용한다.
② 매집은 추정 표현만 사용한다. 거래량과 공격적 매수 체결은 실제 보유 주체를 식별하지 못한다.
③ 실제 계좌 주문, 레버리지 자동매매, 출금 권한은 MVP 범위에서 제외한다.
④ 데이터가 부족하거나 오래되면 분석 불가로 표시한다. 경고는 매매 명령이 아니다.

  성공 기준: 화려한 차트가 아니라 미래 데이터를 쓰지 않은 검증에서 단순 거래량 전략보다 추가적인 예측력이 있
  고, 실시간 모의투자에서 반복 확인되는지 여부.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                 02
COIN RADAR LAB / 02

로컬 아키텍처와 개발 환경

초기에는 Python 중심의 모듈형 단일 서비스. SaaS 수준의 복잡한 인프라는 보류.

계층        선택 기술 및 역할
데이터 수집    Python 3.12 후보, pybit 또는 httpx/websockets, REST 이력 + WebSocket 실시간
데이터 저장    Parquet + DuckDB: 대량 캔들·특징·학습 데이터. SQLite: 설정·알림·작업 이력·모의매매
분석        Polars/Pandas, NumPy, scikit-learn, LightGBM, DTW(후보 제한 후 적용)
API 및 화면  FastAPI + React/Vite/TypeScript, 차트 라이브러리, SSE 또는 WebSocket. 첫 실험 화면은
          Streamlit 가능
작업 실행     단일 수집/저장 프로세스, 별도 학습 작업, APScheduler 또는 작업 루프. 구조화 로그
테스트 및 배포  pytest, Playwright, Git, Docker Compose(선택). Windows/WSL2 및 로컬 실행 스크립트

데이터 처리 흐름

  Bybit REST / WS + 공지·이벤트 소스 → 수집·정합성 검사 → Parquet/DuckDB → 특징 추출 → 유사도·확률 모
  델 → 위험/매매 시나리오 → FastAPI → 개인 대시보드·알림·모의매매

PC 사양 및 용량 가정

초기 권장 RAM 16GB 이상, SSD 여유 100GB, CPU 4~8코어 수준. 확장 시 RAM 32GB, SSD 500GB 권장. GPU
는 초기 모델에 불필요하다. 50종목 × 365일 × 288개 5분봉 = 약 526만 행. 200종목 × 3년 = 약 6,307만 행(모든
기간 상장 가정).

API 서버는 127.0.0.1:8000, 웹은 127.0.0.1:5173 기본. PC 외부 공개 금지. 단일 writer 또는 스냅샷 교체로 DuckDB 다중 프로세
스 쓰기 충돌 방지. 절전·재부팅 후 재수집과 작업 복구 지원.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                                 03
COIN RADAR LAB / 03

시장 데이터 수집 설계

Bybit V5 공식 문서 기준. 실제 접근 가능 범위와 저장 권리는 초기 단계에서 확인.

데이터       API / 스트림                                 처리
종목·상장 상태  GET /v5/market/instruments-info           spot 명시, USDT, 상태·상장 이력 보관
과거 캔들     GET /v5/market/kline                      최대 1,000개/페이지 [1], 역순 정렬 보정, 누락 재
                                                    조회
현재 시세     GET /v5/market/tickers                    가격·24h 거래대금 등 스냅샷
실시간 캔들    kline.5.SYMBOL                            confirm=true 확정봉 [2], 미확정봉 별도
공개 체결     publicTrade.SYMBOL                        공격적 체결 방향, CVD. 수집 이후 우선 적용
호가·선물     orderbook, open interest, funding         2차. 선물과 현물 구분, 결측 표시
거래소 공지    GET /v5/announcements/index               공식 링크·발표 시각·이벤트 날짜 [3]

수집 알고리즘 및 품질

종목 목록을 매일 갱신하고 과거 상장폐지 종목도 확보 가능한 범위에서 포함한다. 시계열은 UTC millisecond로 저
장하고 화면은 KST 표시. (exchange, category, symbol, interval, open_time) 유일키 적용. 종목·월별 Parquet
분할, 체크포인트와 데이터 버전 관리.
재시도는 지수 백오프 및 jitter, 공식 호출 제한 준수 [4]. WS 재연결 후 마지막 확정봉부터 REST 보충. 중복·역순
·OHLC 오류·누락·비정상 거래대금 검증. 미수집 구간은 결측으로 보존하고 0으로 채우지 않는다.

  과거 체결·호가·상폐 데이터의 실제 보존 기간은 미확인. 확보가 안 되면 해당 특징은 별도 실시간 모델에서만 사
  용한다. 신규 상장 종목 및 거래량 부족 종목은 별도 분류한다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                                        04
COIN RADAR LAB / 04

±30% 급등·급락 이벤트 정의

사용자 요청의 일 30% 상승·하락을 명확한 학습 라벨로 변환

기본 이벤트: 신호 시점부터 향후 24시간

확정된 5분봉 종가 P(t)를 기준으로 미래 24시간(288봉)의 최고가 Hmax와 최저가 Lmin을 확인한다. 상승 이벤트:
Hmax / P(t) - 1 ≥ 0.30. 하락 이벤트: Lmin / P(t) - 1 ≤ -0.30. 이는 장중 도달 여부이지 일봉 종가 수익률이 아니다.

라벨       정의
UP30     향후 24h 중 +30% 가격에 도달
DOWN30   향후 24h 중 -30% 가격에 도달
BOTH     두 기준 모두 도달. 최초 도달 방향 및 시간 별도 저장
NONE     양쪽 모두 미도달
UNKNOWN  미래 데이터 부족, 상폐·거래 중단 등 결과 확인 불가

추가 선택 기준: UTC/KST 일봉 시가 대비 고가·저가 30%, 전일 종가 대비 당일 종가 30%, 1h/4h/24h/72h 및
±5·10·20·30% 임계치. 서로 다른 라벨의 학습·통계를 섞지 않는다.

사전 패턴 추출 및 중복 방지

이벤트 최초 도달 시점 기준 이전 1h·4h·12h·24h·72h 구간을 추출한다. 실제 모델 입력은 예측 시점까지의 확정봉
만 사용한다. 발생 직전 급등 구간이 포함되어 뒤늦은 경보가 되지 않도록 예측 시점의 이미 상승한 폭, 첫 도달까지
남은 시간도 기록한다.

양성뿐 아니라 유사 거래량 후 횡보·급락, 저유동성, 비트코인 동반 상승 등 음성 사례를 수집한다. 겹치는 24h 라벨
은 종목/이벤트 에피소드로 묶어 평가하고, 이벤트별 재알림 냉각시간 기본 4h를 둔다.

30% 이벤트는 드물 수 있다. 30% 모델을 주력으로 유지하되 5/10/20% 보조 모델로 비교한다. 실제 발생 빈도
·유효 표본 수가 부족하면 확률 대신 관측 사례만 표시한다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                          05
COIN RADAR LAB / 05

전조 특징 및 패턴 분석 엔진

단순 보조지표의 조합을 넘어 가격·거래량의 시계열 관계를 분석

특징 그룹     구현할 주요 변수
거래량 선행    RVOL(최근 거래량/과거 기준), 거래대금 z-score, 연속 급증 횟수, 거래량 기울기, 가격 대비 거
          래량 변화
매집/분산 추정  OBV·MFI·VWAP 이탈, 저점·고점 기울기, 상승/하락봉 거래량 차이, CVD 및 체결 불균형(실체
          결 있을 때)
변동성·돌파    ATR, Bollinger Band 폭·%B, 스퀴즈 지속시간, 이전 고저점과의 거리, 돌파 실패 횟수
추세·모멘텀    MA/EMA 교차, MACD, RSI, 다중 시간대 방향, 최근 1/4/24h 수익률
시장 및 유동성  BTC/ETH 수익률, 상대강도, 거래대금·스프레드, 상장 경과일, 시장 동조 여부
선물 보조     OI 변화, 펀딩비, 청산, 현물/선물 거래량 비율(데이터 충분할 때)

초기 패턴 라이브러리

P01 횡보 중 반복 거래량 유입 / P02 저점 상승·저항 압축 / P03 변동성 수렴 후 거래량 증가 / P04 급락 후 매수 흡
수 추정 / P05 거래량 증가에도 가격 정체·분산 의심 / P06 고점 하락 및 지지선 약화 / P07 급등 뒤 거래량 소진 /
P08 시장 대비 독립적 상대강도.

유사도 엔진

수익률·거래량 로그 비율 등 스케일 정규화, 시간대별 길이 고정. 특징 벡터 거리로 후보 100개를 우선 찾고 제한
DTW로 상위 K개 재정렬. 성공·실패 이웃을 함께 반환하고 코인·일자·패턴·결과·거리·출처를 저장한다.

유사도는 거리 기반 0~100 점수(정규화 방식 버전 관리)로 표시한다. 이를 상승 확률 %로 해석하지 않는다. 사용자 선택 차트도 동일
변환을 적용한다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0   06
COIN RADAR LAB / 06

확률 산출 및 모델 검증

검증 전에는 AI 예측률을 제품 화면에 표시하지 않는다.

두 가지 엔진을 병행

유사 사례 통계: 독립적인 유사 에피소드 n건 중 +30% 도달 k건의 비율 k/n 및 95% Wilson 구간 표시. 시장 전체
의 동일 기간 기준 발생률과 비교한다. 표본 50건 미만은 확률 공개 보류(초기 제안). 유사도 선택 기준은 검증 데이터
에서만 조정한다.

확률 모델: Logistic Regression 기준 모델 → LightGBM 이진 모델(UP30, DOWN30 별도). BOTH 가능하므로 두
확률 합이 100%일 필요 없다. 학습 가중치는 희귀 라벨 대응용으로 사용하되 검증은 자연 발생률 유지. 별도 시간 구
간에서 sigmoid/isotonic 보정 [5].

검증 단계   원칙
시간 순서
        예: 과거 60% 학습 / 다음 20% 튜닝·보정 / 마지막 20% 최종 테스트. 날짜 기준 전체 종목 동시
        분할

누수 방지   분할 경계에서 미래 라벨이 겹치는 최소 24h 제거, 필요시 최대 특징창 고려. 스케일러·이웃 인덱
        스도 학습 구간만

비교군     전체 발생률, RVOL 단독, 단순 추세 모델. 동일 시점·종목·거래 가능 조건

평가      PR-AUC, Precision@K, Recall, Brier score, calibration curve, lift, 오경보/일, 선행시간

실시간 검증  최소 30일 그림자 운용. 충분한 독립 이벤트가 없으면 90일 이상 연장. 예측 스냅샷 변경 금지

모델 출시 게이트(제안)

최종 미학습 구간에서 기준 전략 대비 Precision@K·lift 개선, Brier 성능 개선, 신뢰도 곡선 확인. 종목군·장세별 결과
와 불확실성 공개. 30% 이벤트 수가 부족하거나 성능 악화 시 확률 비공개 및 연구 모드 유지.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                                       07
COIN RADAR LAB / 07

매매구간 분석 및 모의매매

실제 주문을 하지 않는 시나리오 생성기. 매매 판단은 사용자에게 남긴다.

출력        산출 원칙
진입 후보 구간  최근 지지·저항, VWAP, ATR, 돌파 후 재확인. 현재 가격과 괴리 및 최대 추격폭 설정
1차 손절     직전 구조적 저점 또는 ATR 기반 무효화 가격. 진입 근거가 깨지는 조건 명시
2차 손절     최대 허용 위험 이내 비상 무효화 구간. 1차 일부 정리 후 잔여 포지션만 적용
1차 익절     가까운 저항 또는 검증된 R 배수 목표. 부분 청산 비율 설정
2차 익절     다음 저항, 변동성 목표 또는 추적 손절. 기간 만료 시 재평가
위험·관망     유동성, 스프레드, 이벤트, 데이터 지연, 예상 비용 대비 보상 부족 시 관망

가상 시나리오 예시 (실제 종목 아님)

진입 100 USDT, 1차 손절 96(50% 정리), 2차 손절 94(잔여 정리), 1차 익절 108(50% 정리), 2차 익절 112(잔여
정리). 전량 분할 손절 시 평균 손실 5%, 전량 분할 익절 시 평균 이익 10%로 비용 전 손익비 2:1. 갭·미체결·수수료
로 결과는 달라진다.
사용자 위험 예산 1만원, 최악의 계획 손절폭 6% 및 비용·슬리피지 0.5% 가정 시 명목 포지션 한도 약 15.38만원
(10,000/0.065). 이 값은 모의 계산 예시이며 실제 체결 손실을 보장하지 않는다.

모의체결 엔진

가상자금·현물만 기본. 다음 봉부터 주문 평가, 동일 봉에 익절·손절이 함께 발생하면 보수적으로 손절 먼저 또는 하위
봉으로 검증. 거래 수수료·슬리피지·호가 제약·부분체결 반영. 전략 A RVOL / B 유사도 / C 확률 / D 복합 전략 비교.
최대 낙폭·순손익·회전율·기대값 기록.

  실제 수익률, 승률 또는 매매 성공을 보장하지 않는다. 손절/익절 기본값과 위험 한도는 사용자 설정이며 최종 테
  스트를 보고 최적화하지 않는다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                               08
COIN RADAR LAB / 08

개인 패턴 설정과 알림

코딩 없이 사용자 본인의 경험을 전략으로 저장하고 자동으로 평가

기능        세부 명세
조건 빌더     AND/OR 그룹, >/<, 교차, 연속 충족, 기간 내 횟수, 시간대, 종목 필터, 상승/하락 방향
차트 구간 등록  과거 종목·시작/종료 구간 선택 → 템플릿 저장 → 유사 사례/현재 시장 검색
패턴 편집     이름, 설명, 지표 조건, 알림 여부, 최소 유사도, 쿨다운, 위험 한도, 버전 저장
알림        브라우저·로컬 알림함, 선택적 Telegram. 탐지/조건 변화/무효화/손절·익절 도달/이벤트 임박
일일 리포트    KST 지정 시간, 주요 신호, 실제 성과, 실패 신호, 오늘·내일 이벤트, 데이터 수집 상태

사용자 전략 예시: 반복 거래량 유입 후 수렴

15분봉 RVOL ≥ 2.0, 최근 12봉 내 RVOL 충족 3회 이상, 최근 4시간 가격 변화 -2%~+5%, Bollinger Band 폭의
과거 백분위 30 이하, 1시간봉 저점 기울기 양수. 거래대금 하한과 이미 급등한 종목 제외 조건 적용. 초기 실험 규칙
이며 검증된 신호가 아니다.

알림 데이터 계약

signal_id, symbol, category, detected_at, data_as_of, strategy_version, direction, reason_codes,
similarity_score, sample_count, p_up30, p_down30, baseline_rate, model_version, risk_flags,
entry_zone, stop_levels, target_levels, valid_until. 동일 종목/전략/봉 중복 금지.

  알림은 WATCH(관찰) → SETUP(조건 충족) → TRIGGER(돌파 확인) → INVALIDATED/EXPIRED(무효/만료)
  상태를 구분. 데이터 지연 시 STALE 표시, 확률 검증 전에는 null. 사용자 알림 이력과 실제 결과를 연결한다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                                                 09
COIN RADAR LAB / 09

코인 리서치 및 이벤트 비서

가격 분석만으로는 설명되지 않는 사건을 조사하고 출처와 시각을 표시

분류        수집·표시 요구사항
코인 프로필    프로젝트 목적, 체인/컨트랙트, 토큰 용도, 유통량·총량·시총·FDV, 공식 사이트 및 문서
언락·베스팅    일시, 수량, 유통량 대비 비중, 수령자 구분, cliff/linear, USD 추정 기준 시각
스냅샷·에어드롭  기준 시각/블록, 대상·자격 조건, 청구 기간, 공식 안내 링크. 지갑 연결·서명 요구 금지
시장 공지     상장·상폐, 거래 중지, 토큰 스왑, 메인넷·업그레이드, 보안 사고
뉴스·거버넌스   공식 공지 우선, 제안·투표·승인/예정 상태 구분. 소문·미확인 정보 분리
캘린더·리포트   D-7 / D-1 / 당일 알림, 시간 변경·취소 추적, 관심종목 필터

소스 및 조회 방식

Bybit 공지 API [3], 프로젝트 공식 문서·블로그·거버넌스·공식 발표를 우선한다. 언락은 Tokenomist [6] 또는
CoinMarketCap API [7]를 후보로 연동한다. API 비용·포함 종목·라이선스는 사전 검토. 초기에는 공식 링크를 수동
등록하고 자동화 가능한 소스만 추가한다.

이벤트 ID는 token_id + event_type + 원문 식별자 기준. published_at, first_seen_at, event_at, updated_at,
status, source_url, retrieved_at, confidence, raw_hash를 보존. 동일 티커 충돌은 chain + contract 기준으로
해결. 정보가 서로 다르면 병렬 표시하고 확정하지 않는다.

  LLM 리서치: 수집된 근거만 요약하고 각 사실에 링크와 기준 시각을 표시. “언락이 있으므로 반드시 하락” 같은 인
  과 단정 금지. 외부 문서는 신뢰되지 않은 데이터로 취급하고 지시문 실행을 금지한다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                10
COIN RADAR LAB / 10

화면 및 서비스 API 명세

로컬 웹 사용자 경험부터 구현하고 모바일은 반응형으로 대응

화면                         핵심 UI
홈 / 시장 레이더                 시장 상태, 상승·하락 전조 순위, 감시 종목, 신호 발생 시간, 데이터 신선도
종목 상세                      캔들·거래량·보조지표, 유사 과거 차트, 상승/하락 통계와 표본, 시나리오, 이벤트
전략 실험실                     조건 빌더, 패턴 선택, 과거 검색, 백테스트 실행 및 비교
이벤트 캘린더                    언락/스냅샷/상장/뉴스, 중요도·종목별 필터, 근거 링크
모의투자                       잔고·가상 포지션·분할체결·손익, 전략별 평가
AI 비서                      코인 질문, 오늘 위험 종목, 사용자 전략 탐색, 근거/데이터 기준 시각
관리자                        수집/누락/재시도/학습 작업, 버전, 로그, 백업, 알림 설정

메서드 / 경로                           역할
GET /api/market/scan               필터·정렬·페이지 기반 탐색 결과

GET /api/coins/{id}                가격·지표·리서치·이벤트 통합

GET /api/signals/{id}/matches      유사 사례, 실패 사례 및 관측 통계
POST /api/strategies               전략 규칙 저장·유효성 검사

POST /api/backtests                작업 ID 반환, 상태 별도 조회

GET /api/events                    기간·종목·유형별 이벤트

POST /api/assistant/query          근거를 포함한 분석 응답(주문 실행 없음)
GET /api/system/health             WS 연결, 수집 지연, 모델·DB 상태

API는 OpenAPI 계약, Pydantic 스키마, UTC 시간, 명확한 null/결측 상태, 일관된 오류 형식 사용. POST 작업은 idempotency key
적용.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                                              11
COIN RADAR LAB / 11

저장 구조와 코드 저장소

Claude Code가 기능별 모듈을 독립적으로 구현하도록 구성

테이블/파일                 핵심 필드 및 키
instruments            instrument_id, exchange, category, symbol, launch/delist_at, token_id
candles / trades       instrument_id, interval, ts, OHLCV, turnover, confirm / trade_id, side, price, size
features / labels      instrument_id, ts, feature_version, values / horizon, threshold, up, down, first_hit
patterns / strategies  id, rule_json, template_range, version, enabled, created_at
predictions / matches  signal_id, as_of, model_version, probabilities, scores / neighbor_id, distance,
                       outcome
events / sources       token_id, type, published_at, event_at, first_seen_at, status, url, revision
paper_orders / fills   strategy_id, signal_id, order_id, price, qty, fee, fill_at, realized_pnl
jobs / audits          job_id, checkpoint, status, error, config_hash, dataset_hash, timestamps

추천 프로젝트 구조

coin-radar-lab/
backend/app/{api, collectors, features, labels, similarity, models, risk, events, assistant, paper, jobs}/
frontend/src/{pages, components, api, charts}/
configs/ tests/ scripts/ docs/ models/ data/ (Git 제외)
.env.example pyproject.toml compose.yaml README.md CLAUDE.md

저장소에는 비밀키·실데이터·모델 대용량 파일을 커밋하지 않는다. 설정은 YAML과 환경변수, API 제공사들은
provider interface로 격리. 모델 artifact와 학습 메타데이터를 함께 버전 관리.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                                                           12
COIN RADAR LAB / 12

단계별 개발 로드맵

각 단계의 완료 조건을 통과한 뒤 다음 단계로 진행. 기간은 자체 개발 기준 목표치.

Phase      구현 내용                                 완료 기준
0 / 환경
           PC 사양 점검, Git 초기화, API 계약·약관 확인, 테    로컬 실행·공개 시세 조회 성공
1 / 수집     스트 환경
2 / 연구
3 / 모델     50종목 1년 5분봉, 캔들 WS, 재시도/복구            중복 0, 누락 리포트, 재시작 복원
4 / 개인 화면
5 / 매매 검증  ±30% 라벨, 특징, 패턴/유사도 검색                고정 fixture로 라벨·유사도 테스트
6 / 리서치
7 / 실사용    기준 모델, LightGBM, 시간분할·보정              미학습 비교 리포트, 누수 검사
8 / 상용화
           종목 상세, 레이더, 전략 빌더, 알림                 로컬에서 실제 신호 조회·편집

           분할 손절/익절, 모의 체결, 비용·위험                모의 거래 원장 재현성 검증

           공식 공지, 코인 개요, 이벤트, AI 비서              근거 링크, 날짜 변경, 실패 처리

           30~90일 이상 모의 운용, 200종목 확대 검토          성과·오경보·안정성 게이트

           AWS 이전, 계정·권한·결제·앱 검토                 라이선스·법률·부하·보안 통과

예상 일정과 예산

Phase 0~2: 1~2주 목표 / Phase 3~6: 추가 3~6주 목표 / Phase 7: 충분한 표본 확보까지 실사용. 일정은 추정이며
데이터 접근·PC 성능·개발 속도에 따라 달라진다. 로컬 AWS 비용 0원, 기존 PC 전기·외부 API 및 개발 도구 구독료
별도. AWS 이전 후 월 30~75만원은 과거 대화의 초기 예산 가정이며 실제 견적 아님.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                        13
COIN RADAR LAB / 13

테스트·안전·상용화 기준

사용자의 실제 투자비서로 쓰기 전에 반드시 통과해야 하는 검증 항목

검증       수용 기준(초기 목표)
데이터 정합성  대표 10종목 7일 샘플 REST/WS 대조. 중복 0, 미수집·미확정봉으로 신호 발생 금지.
라벨/지표    급등·급락·동시 도달·누락·시간 경계 fixture. MA/RSI/BB 등 독립 계산 대조.
시간 누수    특징 max timestamp ≤ prediction_at. 학습·보정·테스트 분리, 이웃 인덱스 동결.
실시간 지연   50종목에서 확정봉 후 10초 내 분석 P95 목표. 측정 후 조정. PC/네트워크 성능에 의존.
확률 품질    희귀 이벤트 평가, 보정 확인, 기준 대비 개선. 표본 부족이면 확률 비공개.
모의체결     부분청산, 수수료, 슬리피지, 동시 손절·익절 및 재시작 복구 테스트.
알림·이벤트   중복 방지, 변경·취소, 시간대, 오래된 데이터 표시, 소스 장애 대응.
보안·복구    localhost 바인딩, 읽기 전용 공개 API, 키 보호, 일일 백업·복원 시험.

AWS 이전 및 사업화 게이트

로컬 검증 이후 Docker로 수집/분석/API 작업 분리, S3 Parquet, 관리형 DB 및 모니터링 도입 검토. 무료/유료 회원
및 구독 9,900원은 후속 단계의 가격 가설이다. 데이터 상업적 사용·재배포 권리, 국내 투자 정보/권유 및 해외 거래
소 관련 규제, 결제·개인정보 규정을 전문가와 확인한다.

  중단 조건: 단순 기준 전략보다 예측력이 없거나 실시간에서 성능이 재현되지 않으면 앱·AWS·유료화 투자를 보류
  하고 연구 도구로 유지한다. 자동매매는 본 계획에 포함하지 않는다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0                                    14
COIN RADAR LAB / 14

Claude Code 실행 지시서

다음 내용을 Claude Code에 그대로 전달하여 순차적으로 진행

  역할: 너는 개인용 코인 투자 분석 도구의 시니어 개발자다. 이 PDF를 제품 요구사항과 개발 명세로 삼아 구현한
  다. 모든 설명·보고·문서는 한국어로 작성하고 코드 식별자는 영어를 사용한다.

1. 기존 폴더와 PC 환경을 확인하고 새 프로젝트 coin-radar-lab을 생성한다. 기존 프로젝트를 덮어쓰지 말고 새로운
Git 브랜치를 사용한다. 기술 선택은 본 문서를 기본으로 하되 호환성 문제는 근거와 대안을 기록한다.
2. 최초 작업 범위는 Phase 0~1이다. 공개 시장 API 접속, 10종목 7일 샘플 수집, 파일 저장, 확정봉 WS, 누락 복구
및 테스트를 구현한다. 성공 후 50종목 1년 범위로 확장한다. 실제 주문 API나 개인 거래 키는 요청하지 않는다.
3. docs/requirements.md, architecture.md, data-dictionary.md, roadmap.md, test-plan.md 및
CLAUDE.md를 작성한다. 구현 범위와 미완료 목록을 유지하고, 의존성 버전을 잠근다. README에 Windows 실행
/중지/재시작·백업 명령을 명시한다.
4. Phase마다 테스트 실행, 변경 파일 목록, 실제 데이터 샘플, 통과/실패 및 다음 단계의 진입 조건을 보고한다. 샘플
·fixture·mock과 실제 데이터는 명확히 구분한다. 오류를 숨기거나 예측 성능을 임의 생성하지 않는다.
5. 사용자가 승인한 범위에서만 다음 Phase를 진행한다. 유료 API 가입, 외부 서버 배포, API 키 발급, 실거래, 파일
삭제 등 비용·위험 작업은 명시적 승인 없이 하지 않는다. 기능은 모듈화하고 나중에 AWS로 옮길 수 있게 구성한다.

최초 완료 보고 양식

환경 및 실제 PC 사양 / 사용 API / 수집 종목·기간·행 수 / 결측·중복 결과 / 실행 명령 및 화면 주소 / 테스트 통과 수
/ 미해결 이슈 / 변경 파일과 Git 커밋 / 다음 Phase 제안.

COIN RADAR LAB | 개인용 개발계획서 · v1.0  15
COIN RADAR LAB / 15

참고 자료와 미확정 사항

공식 개발 문서 및 검증 방법의 출처. 확인일 2026.12.11.

[1] Bybit V5 - Get Kline

https://bybit-exchange.github.io/docs/v5/market/kline

[2] Bybit V5 - WebSocket Kline

https://bybit-exchange.github.io/docs/v5/websocket/public/kline

[3] Bybit V5 - Get Announcement

https://bybit-exchange.github.io/docs/v5/announcement

[4] Bybit V5 - Rate Limit Rules

https://bybit-exchange.github.io/docs/v5/rate-limit

[5] scikit-learn - Probability calibration

https://scikit-learn.org/stable/modules/calibration.html

[6] Tokenomist - API introduction

https://docs.unlocks.app/api-documents/introduction

[7] CoinMarketCap - Cryptocurrency API

https://coinmarketcap.com/api/documentation/pro-api-reference/cryptocurrency

[8] Bybit V5 - Instruments Info

https://bybit-exchange.github.io/docs/v5/market/instrument

[9] scikit-learn - TimeSeriesSplit

https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html

확인되지 않은 사항

실제 PC 사양, API 지역별 접근 가능 여부, 데이터의 종목별 보존 기간, 상업적 사용 권한, 이벤트 API 가격/포함 범위,
모델의 실측 예측 성능은 아직 확인하지 않았다. 본 문서는 개발 사양이며 실제 코드 구현이나 데이터 수집·백테스트
결과를 포함하지 않는다.

±30% 기준, 50종목부터 시작, 현물 우선, 모델 검증 및 단계별 일정은 사용자 요구를 구체화하기 위한 초기 설계 선택이다. 모든 임계
값은 설정으로 변경 가능하게 구현한다.

COIN RADAR LAB | 개인용 개발계획서 · v1.0  16
```
