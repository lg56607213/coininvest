# 데이터 사전 (data-dictionary)

공통: 시각은 모두 **UTC epoch millisecond (Int64)**, 표시할 때만 KST로 바꾼다. 가격·수량은 Float64(Bybit 원문은 문자열). 결측 구간은 행이 없는 상태로 남기고 0으로 채우지 않는다.

저장 경로: `data/raw/bybit/linear/{dataset}/symbol={SYMBOL}/data.parquet` (zstd). DuckDB 조회는 `ParquetStore.duckdb_query("SELECT ... FROM {kline}")` 로 한다.

## kline (1시간봉)
| 열 | 타입 | 설명 |
|---|---|---|
| symbol | String | 예: BTCUSDT |
| open_time | Int64 | 봉 시작 시각. **유일키 (symbol, open_time)** |
| close_time | Int64 | open_time + 3,600,000 |
| open/high/low/close | Float64 | 가격(USDT) |
| volume | Float64 | 거래량, 단위는 base coin |
| turnover | Float64 | 거래대금, 단위는 USDT |
| available_at | Int64 | = close_time. 확정 시각 |
| ingested_at | Int64 | 수집 시각. 같은 키가 겹치면 최신 수집분을 남긴다 |

## open_interest (미결제약정, 1h)
| 열 | 타입 | 설명 |
|---|---|---|
| symbol | String | |
| ts | Int64 | Bybit timestamp(정시). **유일키 (symbol, ts)** |
| open_interest | Float64 | 양측 합계, 단위는 base coin (BTCUSDT → BTC) |
| single_open_interest | Float64 (nullable) | 단측, base coin |
| available_at | Int64 | ts + 3,600,000 (보수적 가정, config `open_interest.availability_lag_ms`) |
| ingested_at | Int64 | |

## funding (펀딩비 이력)
| 열 | 타입 | 설명 |
|---|---|---|
| symbol | String | |
| ts | Int64 | fundingRateTimestamp(정산 시각). **유일키 (symbol, ts)** |
| funding_rate | Float64 | 예: 0.0001 = 0.01% |
| available_at | Int64 | ts + availability_lag_ms(기본 0) |
| ingested_at | Int64 | |

주기는 종목별로 1h/4h/8h이고, 같은 종목도 시기에 따라 바뀔 수 있다. 품질 검사는 허용 주기 `{1,2,4,8}h` 밖의 간격을 irregular로, 8h보다 긴 공백을 결측 구간으로 센다.

## 상태 DB `data/state/jobs.sqlite`
- `jobs(job_id PK, kind, args_json, config_hash, status[running|done|done_with_issues|banned|failed], started_at, finished_at, error, summary_json)`
- `tasks(job_id, symbol, dataset, status[done|failed], rows, fetched, error, updated_at)`, PK = (job_id, symbol, dataset)

## 품질 리포트 `data/reports/{job_id}_quality.{json,md}`
- summary: passed, criteria, worst_missing_ratio, hard_errors, 데이터셋별 rows/expected/missing/duplicates/hard_errors/symbols_with_gaps, requests, retries, elapsed_sec, failed_tasks
- details[]: 종목×데이터셋별 QualityResult (gaps는 앞 20개, gap_count 전체 수)
- hard_errors = duplicates + unconfirmed + ohlc_violations + nonpositive_price + negative_volume + misaligned_ts
