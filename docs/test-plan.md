# 테스트 계획 (test-plan)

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

## 이후 Phase에서 추가할 테스트
- Phase 2: 라벨 fixture(UP30/DOWN30/BOTH/NONE/UNKNOWN, 시간 경계), MA/RSI/BB 독립 계산 대조, 특징 max timestamp ≤ prediction_at 전수 검사
- Phase 3: 시간 분할 경계 purge, 스케일러·이웃 인덱스 학습 구간 한정, 기준 모델 대비 리포트 재현성
- WS 도입 시: REST/WS 확정봉 대조, 재연결 후 REST 보충
