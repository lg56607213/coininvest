# 아키텍처 (architecture)

## 1. 현재 구성 (Phase 0~1)
```
Bybit V5 공개 REST ──► collectors (http: 호출제한·재시도 / bybit_public: 정규화·확정봉 필터)
                          │
                          ▼
                    jobs/backfill (범위 계산·병렬·체크포인트) ──► jobs/state (SQLite: jobs, tasks)
                          │
                          ▼
                    storage/parquet_store (종목별 Parquet, 원자적 교체, DuckDB 조회)
                          │
                          ├──► quality/validate (중복·결측·미확정·OHLC·간격) ──► data/reports/*.md|json
                          └──► storage/asof (available_at ≤ as_of 관문, 누수 검사)  ──► (Phase 2 특징)
```

## 2. 디렉터리
```
coin-radar-lab/
  backend/app/
    common/      config.py(YAML→pydantic), timeutil.py(UTC ms, KST 표시)
    collectors/  http.py(PublicHttpClient, RateLimiter), bybit_public.py(BybitPublicProvider, MarketDataProvider)
    storage/     parquet_store.py, asof.py
    quality/     validate.py
    jobs/        backfill.py(CLI), state.py(SQLite), cli.py(운영 보조)
  configs/default.yaml   모든 기준값
  scripts/*.ps1          Windows 실행·중지·재시작·상태·백업·테스트
  tests/                 오프라인(모의) + live 마커(실데이터)
  docs/                  SPEC, 요구사항, 아키텍처, 데이터 사전, 로드맵, 테스트 계획, phase 보고서
  data/ logs/ backups/ models/   (Git 제외)
```
SPEC §11의 `api, features, labels, similarity, models, risk, events, assistant, paper` 모듈은 해당 Phase에 착수할 때 만든다(빈 폴더를 미리 만들지 않음).

## 3. 기술 선택과 호환성 기록
| 계층 | SPEC 후보 | 채택 | 근거 / 대안 |
|---|---|---|---|
| 언어 | Python 3.12 | Python 3.12.10 (설치본) | SPEC과 일치 |
| HTTP | pybit 또는 httpx | **httpx 0.29.0** | 공개 GET 4개만 필요. 재시도·호출 제한·403 처리 정책을 직접 통제하고 의존성을 줄인다. pybit는 주문 API까지 포함하므로 P-1 취지상 쓰지 않는다. |
| 데이터프레임 | Polars/Pandas | **Polars 2.2.0** | 2.x 메이저 신버전. 사용 API(write_parquet, unique, join_asof)는 Context7 문서로 확인했다. 문제가 생기면 1.x로 고정하는 것이 대안. |
| 분석 DB | DuckDB | **DuckDB 2.0.1** | read_parquet glob 조회. 2.0 문서 확인 |
| 파일 | Parquet | pyarrow 26.0.1 + zstd | |
| 상태 DB | SQLite | 표준 라이브러리 sqlite3 | 작업 이력·체크포인트 |
| 설정 | YAML + env | PyYAML 6.0.4 + pydantic 2.14.4 | 스키마 검증 |
| 테스트 | pytest | pytest 9.2.0 | |
| 실시간 | websockets | 미도입 | WS는 보류 항목 |
| 스크립트 | — | Windows PowerShell 5.1 | .ps1은 **UTF-8 BOM**으로 저장(5.1은 BOM이 없으면 cp949로 읽어 한글이 깨짐). 파이썬 코드를 `-c`로 넘기면 큰따옴표가 제거되므로 `python -m app.jobs.cli` 모듈 방식으로 실행 |

## 4. 핵심 설계 결정
1. **확정봉만 저장**: kline은 `open_time + interval ≤ 서버 응답 time` 인 봉만 저장한다(실측: 최신 1개 봉은 항상 진행 중).
2. **available_at 열**: 모든 행에 공개 시각을 저장한다. kline은 close_time, OI는 ts + 1h(보수적, 공식 의미 미명시), 펀딩은 정산 ts. 특징 계산은 `storage/asof.filter_asof` 를 거친 데이터만 쓴다.
3. **결정적 페이지네이션**: kline·OI는 정확히 page_limit개 격자점을 담는 시간 창으로 나눠 요청한다(Bybit가 start/end 범위 안에서 어느 쪽 1000개를 주는지에 의존하지 않음).
4. **펀딩 적응형 분할**: 종목별 펀딩 주기가 1h/4h/8h로 다르고 과거에 바뀔 수 있어, 응답이 200개로 꽉 차면 창을 반으로 나눠 재조회한다.
5. **저장 단위**: 1시간봉 2년은 종목당 약 17,520행이라 종목당 Parquet 1파일로 둔다. SPEC의 월 분할은 5분봉을 도입할 때 적용한다. 쓰기는 tmp 파일에 쓴 뒤 `os.replace` 로 바꾼다(중단해도 파일이 깨지지 않음).
6. **단일 writer**: 수집 프로세스 하나만 쓴다(PID 파일). 종목별로 파일이 달라 스레드 간 쓰기 충돌이 없다.
7. **AWS 이전 대비**: Provider 인터페이스와 Store 경로 추상화를 둔다. S3로 옮길 때는 ParquetStore 구현만 바꾸면 된다.

## 5. Bybit V5 공식 문서 확인 결과와 SPEC과의 차이 (확인일 2026-12-11)
| 항목 | 공식 문서 / 실측 | SPEC v1.0 기재 | 차이·대응 |
|---|---|---|---|
| Kline `GET /v5/market/kline` | category 기본 linear, interval `60`=1h, limit 1~1000(기본 200), 응답 startTime **역순**, 미확정봉은 close=최근가 | 1000/페이지, 역순 보정 | 일치. 미확정봉 필터 추가 |
| Instruments `GET /v5/market/instruments-info` | limit 1~1000(기본 500), **linear 500개 초과 → cursor 필수**. status 기본 Trading+PendingOpen, `Closed`·`PreLaunch` 필터 가능. `symbolType`(stock/ETF/commodity/forex/innovation), `fundingInterval`(분) 제공 | spot 명시 | linear는 커서 페이지네이션 필요. TradFi 무기한이 섞여 있어 symbolType으로 제외 |
| OI `GET /v5/market/open-interest` | category linear/inverse만, intervalTime `5min,15min,30min,1h,4h,1d`, limit 1~200(기본 50), cursor. 2년 전 조회 가능(실측) | "2차, OI" 개괄만 | timestamp 의미(스냅샷/집계) 미명시 → available_at = ts+1h 보수 처리 |
| Funding `GET /v5/market/funding/history` | limit 1~200, **startTime만 단독 전달 시 오류**, 종목별 주기 상이 | "funding" 개괄만 | 항상 start+end 함께 전달, 적응형 분할 |
| 호출 제한 | HTTP **IP당 5초 600회**. 초과 시 403 "access too frequent" → 모든 세션 종료 후 **최소 10분 대기**. retCode 10006은 UID 기준 한도(비공개 API). 공개 엔드포인트 응답에 `X-Bapi-Limit*` 헤더 없음(실측) | "공식 호출 제한 준수" | 초당 15회 전역 리미터, 403이면 즉시 작업 정지 후 재개 안내 |
| 상폐 종목 | `status=Closed` 로 목록은 나오지만(USDT 무기한 319개) **kline 빈 배열**(실측) | "상폐 종목도 확보 가능한 범위에서 포함" | REST로는 확보 불가 → 생존편향 이슈로 기록 |
| WebSocket | (미사용) | Phase 1 포함 | 사용자 지시 범위 밖 → 보류 |

## 6. 실측 종목 수 (2026-12-11 00:3x UTC)
- linear 전체(Trading 기본 필터): 956 = USDT 무기한 848(코인 405 + innovation 111 + stock 256 + ETF 68 + commodity 4 + forex 4) + USDC 무기한 68 + USDT 기한물 40
- **수집 유니버스(USDT 무기한·Trading·코인[""/innovation]) = 516**
- 펀딩 주기 분포(USDT 무기한 848): 480분 470, 240분 373, 60분 5
- 상장 2년 이상 경과(USDT 무기한 848 중): 270
- Closed USDT 무기한: 319 (이력 조회 불가)
