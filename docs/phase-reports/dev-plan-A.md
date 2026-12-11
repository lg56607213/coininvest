# 1차 개발 단계 A 보고 — 화면 뼈대와 캔들 차트

작성일 2026-12-12. 명세: `docs/DEV_PLAN_v1.md` §1·§2·§2.1·§6. 같은 날 추가 지시(첫 화면 코인 검색, 실시간 레이더 메뉴, 코인 소개·주요 일정)를 함께 반영했다.

## 1. 완료 기준과 증명

| 완료 기준 | 증명 | 결과 |
|---|---|---|
| 레이더에서 코인을 누르면 1시간·5분 캔들이 보임 | `tests/test_klines.py::test_api_klines_1h_and_5m`, `test_1h_candles_from_store_with_live_bar_updating`, `test_5m_candles_fill_missing_from_rest_once` + 브라우저 확인(아래 3절) | 통과 |
| 진행 중 봉이 갱신됨 | `test_1h_candles_from_store_with_live_bar_updating`(같은 봉의 종가·거래대금·지표가 바뀜), `test_new_hour_confirms_previous_live_bar`, `test_rest_only_interval_caches_forming_bar` + 브라우저에서 6초 간격 두 번 읽어 값 변화 확인 | 통과 |
| 기존 화면 기능이 그대로 동작 | `tests/test_stage_a_ui.py::test_existing_screen_features_kept`, `test_tabs_and_views_exist` + 브라우저에서 레이더 표·타임라인·추적관리·조건 실행 확인 | 통과 |
| 기존 테스트 전부 통과 | `pytest -q` → **104 passed, 2 deselected**(live 표시 2개 제외). 기존 82개 포함, 신규 22개 | 통과 |

추가로 증명한 것:

- 지표 정의: 손계산 대조(`test_indicators_match_hand_calculation`), 뒤에 봉이 더 있어도 앞 값이 바뀌지 않음(`test_indicators_have_no_lookahead`).
- 빠진 봉은 만들지 않고 개수만 알림(`test_missing_bars_are_reported_not_filled`), OI·펀딩은 실제 표본 시각에만 표시(`test_oi_and_funding_only_at_real_sample_times`).
- 새 경로(`/api/klines`, `/api/coin/*/info`, `/api/conditions*`, `/static/*`)가 비밀번호 잠금 뒤에 있음(`test_new_paths_are_behind_password_lock`), 정적 파일 경로 이탈 차단·공용 캐시 금지(`test_static_served_private_and_no_traversal`).
- 언락 날짜를 만들어 내지 않음, 조회 실패를 숨기지 않음(`test_coin_info_found_cached_and_unlock_not_invented`, `test_coin_info_not_found_and_errors_are_shown`).

테스트 데이터는 모두 **모의(mock)·고정 표본**이다. 외부 호출은 `httpx.MockTransport`로 막았다.

## 2. 만든 것

- **화면 분리**: `static/index.html` + `style.css` + `app.js`(연결·탭) + `state.js` + `util.js` + `chart.js` + `detail.js` + `menu-home|radar|ta|conditions|trades.js`. 빌드 도구 없이 ES 모듈.
- **탭**: 코인 검색(첫 화면) · 실시간 레이더 · 투자기법 · 검색조건 · 추적관리. 주소 `#/s/종목`으로 코인 상세가 열려 새로고침·뒤로가기가 된다.
- **코인 상세(거래소 화면 배치, 보기 전용)**: 위에 가격 줄, 가운데 캔들 차트(5분·15분·1시간·4시간·1일, 이평 20·50·200, 볼린저, 거래대금·RSI·MACD·미결제약정·펀딩 보조 창, 신호 봉 표시, 추적 중이면 매수가 선), 오른쪽에 코인 소개·주요 일정·지금 상태·추적·신호 기록·평소 수준. 주문 기능은 없다.
- **캔들 API** `GET /api/klines`(`app/live/klines.py`): 저장분 + WS 확정봉 + 모자란 구간만 REST 보충, 진행 중 봉은 1시간·5분은 WS, 그 밖은 REST(3초 캐시).
- **지표 공용 모듈** `app/common/indicators.py`: 연구 코드(`ta_frequency.compute_symbol`)와 차트가 같은 정의를 쓴다. 기준값은 `research.ta`.
- **코인 소개·일정** `GET /api/coin/{symbol}/info`(`app/live/coininfo.py`): CoinGecko 공개 API(설명·분류·유통량), Bybit 공개 공지. 언락 날짜는 무료 자료가 없어 비율과 링크만.
- **실시간 레이더 정리**: 기본 "주목 상위 30" + 핵심 열 7개. 보기 묶음 7개, "열 모두 보기", 신호 타임라인 숨기기. 연결 상태는 점 하나(누르면 세부).
- **검색조건**: 저장된 사용자조건 목록과 [지금 실행](`GET /api/conditions`, `POST /api/conditions/{id}/run`). 결과는 기존처럼 `picks`에 남는다. 편집기는 단계 C.
- **차트 라이브러리**: TradingView Lightweight Charts 5.4.0(Apache-2.0)을 `static/vendor/`에 파일로 포함, `attributionLogo` 켬. Python 의존성 변화 없음.

## 3. 실데이터 확인 (2026-12-12 01:22~01:26 KST, 격리된 시험 구동)

저장 폴더를 임시 폴더로 돌리고 포트 18765로 띄운 시험용 에이전트(운영 기록과 분리)에서 브라우저로 확인했다. Bybit 공개 API·CoinGecko 공개 API **실제 데이터**다.

- 연결: 510종목, WS 3/3, 지연 p50 0.40초.
- CAPUSDT 1시간 차트: 캔들·이평20/50·볼린저·RSI 표시, 진행 중 봉 "시 0.13059 고 0.14101 저 0.12804 종 0.13974", 저장분이 없는 상태에서 REST 보충만으로 300봉 표시, 브라우저 콘솔 오류 0건.
- BTCUSDT 5분 차트: 6초 사이 진행 중 봉 종가 46830.9 → 46845.5, 거래대금 $13.6M → $14.1M, RSI 61.7 → 62.1 (갱신 확인).
- 코인 소개: CAP → "Cap", 시가총액 136위, 분류 4개, 영어 설명, 유통되지 않은 물량 84.4%(유통 1.56B / 최대 10.00B), 같은 티커 6개 안내. BTC → 한국어 설명, 4.18%.
- 검색: "pe" 입력 → PENGU, PENDLE, PEAQ, PEOPLE … 1000PEPE 순으로 제안.
- 검색조건 u1 [지금 실행] → 0종목("지금은 조건에 맞는 종목이 없습니다"). 시험 구동은 기준선이 없어 조건을 만족하는 행이 없었다.

## 4. 알려진 한계

- **언락 날짜 없음**: 무료 공개 API가 없다(DefiLlama emissions 402, 월 $300). 날짜가 필요하면 유료 가입 승인이 필요하다.
- **코인 설명 언어**: 출처에 한국어가 없으면 영어 원문이다.
- **티커 매칭**: 같은 티커를 쓰는 코인이 여럿이면 시가총액 최대를 고른다. 화면에 이름·출처를 함께 표시한다.
- **4시간·1일·15분 봉**은 저장분이 없어 볼 때마다 REST로 받는다(메모리 60개 종목·주기까지 보관).
- **5분·15분 차트의 미결제약정**은 1시간 표본만 점으로 이어 그린다.
- 화면 스크립트 자체의 자동 테스트는 없다(파일 연결·필수 요소 검사와 브라우저 수동 확인으로 대신함).
- 설명 문장(§2 "왜 이 종목이 나왔나"), 확률, 검색조건이 뽑은 시각 표시는 단계 B·C에서 붙인다.

## 5. 다음 단계 진입 조건

단계 A 완료 → B(투자기법)와 C(검색조건 편집기)를 시작할 수 있다. 둘은 서로 독립이다.
