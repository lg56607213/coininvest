# 테스트 계획 (test-plan)

> 방향(2026-12-11): 실시간 감시 에이전트. Phase 2 테스트는 아래 "Phase 2 (실시간)" 절을 따른다.

## 데이터 구분 규칙
| 구분 | 위치 | 설명 |
|---|---|---|
| 모의(mock) | `tests/conftest.py`, 각 테스트 내부 | 고정 기준 시각 T0 기반 합성 데이터. 실제 시장 데이터가 아니다 |
| 실데이터 live | `tests/test_live.py` (`-m live`) | Bybit 공개 API 실호출. 기본 실행에서는 제외 |
| 실데이터 수집 | `data/raw/...` + `data/reports/*` | 백필 결과. 리포트에 "실제 데이터"와 수집 시각을 표기 |

## 실행
```powershell
.\scripts\test.ps1          # 오프라인 테스트
.\scripts\test.ps1 -Live    # + 실데이터 live 테스트
```

## 테스트 목록 (Phase 0~1)
| 파일 | 검증 내용 | 연관 요구사항 |
|---|---|---|
| test_collectors.py | 시간 창 분할(겹침·누락 없음), kline 역순 정렬·미확정봉 제거, OI·펀딩 available_at, 리미터 간격, 10006 재시도, 403 정지, 비재시도 오류, 펀딩 적응형 분할, kline 파라미터·페이지 | R-04~06, R-09 |
| test_storage_quality.py | upsert 중복 제거·멱등·원자적 쓰기, DuckDB 조회, 갭·중복·OHLC 탐지, 미확정봉 탐지, 펀딩 불규칙 간격·공백 | R-07, R-08 |
| test_asof.py | **누수 검사**: 진행 중 봉 제외, 무작위 as-of 20회에서 max(available_at) ≤ as_of이고 과도한 제거도 없는지, 미래 행 감지 시 예외, OI as-of 조인이 공개된 값만 쓰는지 | R-12, P-2 |
| test_backfill.py | 일시 누락 갭 재조회 복구, 영구 결측 보존(0 채움 없음), 같은 job 재개 시 재수집 생략, 새 job 증분 수집, 리포트 판정 | R-08, R-10, R-11 |
| test_live.py | 유니버스 100개 이상, BTCUSDT 24h kline 24개 확정봉, OI·펀딩 조회 | R-02, R-03 |

## 수용 기준 (Phase 1)
- 오프라인 테스트 전부 통과
- 샘플: 하드오류 0, 결측 0 (config `max_missing_ratio_sample: 0.0`)
- 전 종목: 하드오류 0, 종목별 kline·OI 결측률 ≤ 1% (config `max_missing_ratio_full`). 넘는 종목은 목록으로 보고한다(숨기지 않음)
- 재시작 복원: 같은 job-id로 재개하면 완료 task를 다시 받지 않는다(test_backfill)

## Phase 2 (실시간) 테스트
WS 메시지는 실제 연결 대신 **녹화된 메시지 재생기**(`MarketStream` 모의 구현)로 넣는다. 녹화본은 실데이터지만 고정 표본이므로 "고정 표본"으로 표기한다.

| 대상 | 검증 내용 | 연관 요구사항 |
|---|---|---|
| stream | 토픽 분할이 연결당 문자열 상한을 넘지 않음, ping 주기, 끊김 → 백오프 재연결, 재연결 시 재구독 | R-20, R-21 |
| state | tickers snapshot+delta 병합(빠진 필드 유지), snapshot 전 delta 폐기, 진행 중 봉 갱신 | R-23 |
| 확정봉 저장 | confirm=false 미저장, confirm=true만 upsert, 중복 수신 멱등 | R-22 |
| 보충 | 끊긴 구간을 REST로 채움, 채우지 못한 구간은 결측으로 남김(0 채움 없음) | R-21, P-4 |
| baseline | 기준선이 계산 시각 이전 확정 데이터만 씀(`assert_no_lookahead`) | R-24, P-2 |
| signals | 규칙별 fixture: 기준 바로 아래/위, 쿨다운 중복 억제, STALE 종목 신호 없음 | R-24~R-28 |
| 문구 | 신호·알림 문구에 확률·매수/매도 표현이 없는지 검사 | P-8, P-9 |
| api | 127.0.0.1 바인딩, SSE가 바뀐 종목만 전송 | R-27 |
| 실데이터 live | 24시간 연속 운행: 무중단, 확정봉 결측 0, REST/WS 확정봉 일치율 100%, 수신→화면 지연 분포 | Phase 2 완료 기준 |

구현된 오프라인 테스트: `tests/test_live_agent.py` 18개(모의 데이터). 2026-12-11 전체 58 passed.

## 이후 Phase에서 추가할 테스트
- Phase 3: 라벨 fixture(UP30/DOWN30/BOTH/NONE/UNKNOWN_ORDER, 시간 경계), 과거 사례 대조 빈도가 as-of로만 계산되는지, 유사도 검색 fixture
- Phase 4: 시간 분할 경계 purge, 스케일러·이웃 인덱스 학습 구간 한정, 기준 모델 대비 결과 재현성, 게이트 전 모델 점수 비노출 검사
- Phase 5: 대화 답변의 수치가 엔진 값과 일치하는지
