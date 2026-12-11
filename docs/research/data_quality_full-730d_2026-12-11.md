# 품질 리포트 full-730d-20261211

- 모드: full / 기간: 730일 / 판정: FAIL
- 데이터 구분: **실제 데이터** (Bybit 공개 API, 수집 시각 2026-12-11 02:00 UTC)
- 요청 수 71497 / 재시도 20 / 소요 4929.4초

| 데이터셋 | 종목 | 행 수 | 기대 행 | 결측 | 중복 | 하드오류 | 갭 있는 종목 |
|---|---|---|---|---|---|---|---|
| kline | 516 | 7,315,558 | 7315871 | 313 | 0 | 0 | 30 |
| open_interest | 516 | 7,315,446 | 7315871 | 425 | 0 | 0 | 112 |
| funding | 516 | 1,776,455 | - | 3 | 0 | 0 | 3 |

## 결측 상위 (결측은 0으로 채우지 않고 보존)

| 종목 | 데이터셋 | 결측 | 결측률 | 첫 갭 |
|---|---|---|---|---|
| DATAUSDT | open_interest | 216 | 5.5032% | 2026-06-30 11:00 UTC ~ 2026-07-09 10:00 UTC |
| DATAUSDT | kline | 215 | 5.4777% | 2026-06-30 11:00 UTC ~ 2026-07-09 09:00 UTC |
| BLUAIUSDT | open_interest | 25 | 0.2519% | 2025-10-23 12:00 UTC ~ 2025-10-24 12:00 UTC |
| BLUAIUSDT | kline | 24 | 0.2418% | 2025-10-23 12:00 UTC ~ 2025-10-24 11:00 UTC |
| BIOUSDT | open_interest | 23 | 0.1337% | 2024-12-24 10:00 UTC ~ 2024-12-25 08:00 UTC |
| BIOUSDT | kline | 22 | 0.1279% | 2024-12-24 10:00 UTC ~ 2024-12-25 07:00 UTC |
| MONUSDT | open_interest | 18 | 0.1966% | 2025-11-24 14:00 UTC ~ 2025-11-25 07:00 UTC |
| MONUSDT | kline | 14 | 0.1529% | 2025-11-24 14:00 UTC ~ 2025-11-25 03:00 UTC |
| INITUSDT | open_interest | 4 | 0.0275% | 2025-04-14 08:00 UTC ~ 2025-04-14 11:00 UTC |
| LITUSDT | open_interest | 4 | 0.0482% | 2025-12-30 11:00 UTC ~ 2025-12-30 14:00 UTC |
| REDUSDT | open_interest | 4 | 0.0255% | 2025-02-26 07:00 UTC ~ 2025-02-26 10:00 UTC |
| ZKPUSDT | open_interest | 4 | 0.0471% | 2025-12-22 06:00 UTC ~ 2025-12-22 09:00 UTC |
| INITUSDT | kline | 3 | 0.0206% | 2025-04-14 08:00 UTC ~ 2025-04-14 10:00 UTC |
| NEWTUSDT | open_interest | 3 | 0.0232% | 2025-06-20 08:00 UTC ~ 2025-06-20 10:00 UTC |
| NILUSDT | open_interest | 3 | 0.0198% | 2025-03-20 11:00 UTC ~ 2025-03-20 13:00 UTC |
| PLUMEUSDT | open_interest | 3 | 0.0182% | 2025-01-24 07:00 UTC ~ 2025-01-24 09:00 UTC |
| REDUSDT | kline | 3 | 0.0192% | 2025-02-26 07:00 UTC ~ 2025-02-26 09:00 UTC |
| TRUMPUSDT | kline | 3 | 0.0181% | 2025-01-18 07:00 UTC ~ 2025-01-18 09:00 UTC |
| TRUMPUSDT | open_interest | 3 | 0.0181% | 2025-01-18 07:00 UTC ~ 2025-01-18 09:00 UTC |
| ZKPUSDT | kline | 3 | 0.0353% | 2025-12-22 06:00 UTC ~ 2025-12-22 08:00 UTC |
| ASTERUSDT | open_interest | 2 | 0.0186% | 2025-09-19 08:00 UTC ~ 2025-09-19 09:00 UTC |
| BABYUSDT | open_interest | 2 | 0.0135% | 2025-04-03 10:00 UTC ~ 2025-04-03 11:00 UTC |
| BREVUSDT | open_interest | 2 | 0.0241% | 2025-12-30 13:00 UTC ~ 2025-12-30 14:00 UTC |
| DRVUSDT | open_interest | 2 | 0.1498% | 2026-10-16 09:00 UTC ~ 2026-10-16 10:00 UTC |
| LITUSDT | kline | 2 | 0.0241% | 2025-12-30 11:00 UTC ~ 2025-12-30 12:00 UTC |
| METUSDT | open_interest | 2 | 0.0195% | 2025-10-10 10:00 UTC ~ 2025-10-10 11:00 UTC |
| MMTUSDT | open_interest | 2 | 0.0203% | 2025-10-27 10:00 UTC ~ 2025-10-27 11:00 UTC |
| NEWTUSDT | kline | 2 | 0.0155% | 2025-06-20 08:00 UTC ~ 2025-06-20 09:00 UTC |
| NILUSDT | kline | 2 | 0.0132% | 2025-03-20 11:00 UTC ~ 2025-03-20 12:00 UTC |
| PLUMEUSDT | kline | 2 | 0.0122% | 2025-01-24 07:00 UTC ~ 2025-01-24 08:00 UTC |
