# Coin Radar Lab

내 PC에 상주하며 Bybit USDT 무기한 전 종목을 **실시간으로 감시하는 개인용 에이전트**입니다.
보고서를 만드는 도구가 아니라, 켜 두면 지금 거래대금·가격·미결제약정·펀딩·청산이 비정상적으로 움직이는 종목을 라이브 화면과 알림으로 바로 보여줍니다.
수집해 둔 2년치 과거 데이터는 "평소 수준" 기준선과 "과거에 같은 조건 뒤 어떻게 됐나" 대조에 씁니다.
**주문·출금 기능은 없고 개인 API 키도 쓰지 않습니다.** 신호는 매매 권유가 아닙니다.

> 현재: 과거 데이터 수집(Phase 0~1) 완료. 실시간 감시 에이전트(Phase 2) 구현 완료, 24시간 연속 운행 검증 중 → [docs/roadmap.md](docs/roadmap.md)

- 명세: [docs/SPEC.md](docs/SPEC.md) · 요구사항: [docs/requirements.md](docs/requirements.md) · 아키텍처: [docs/architecture.md](docs/architecture.md)
- 데이터 사전: [docs/data-dictionary.md](docs/data-dictionary.md) · 로드맵: [docs/roadmap.md](docs/roadmap.md) · 테스트: [docs/test-plan.md](docs/test-plan.md)
- 현재 단계: Phase 0~1 완료 → [docs/phase-reports/phase-0-1.md](docs/phase-reports/phase-0-1.md)

## 요구 환경
Windows 10/11, Python 3.12, 디스크 여유 수 GB (전 종목 2년 1시간봉 기준). 아래 명령은 프로젝트 폴더의 PowerShell에서 실행합니다.

## 설치 (최초 1회)
```powershell
cd C:\Users\lg566\coin-radar-lab
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.lock
.\.venv\Scripts\python -m pip install -e . --no-deps
# 스크립트 실행이 막히면(현재 창에만 적용):
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

## 실시간 감시 에이전트
```powershell
.\scripts\agent-start.ps1        # 백그라운드 상주 시작 (첫 동기화 약 2~3분)
.\scripts\agent-status.ps1       # 실행 여부, 연결·지연·신호 수, 로그 끝부분
.\scripts\agent-stop.ps1         # 중지
```
브라우저에서 http://127.0.0.1:8765 를 엽니다(이 PC에서만 접속 가능). 레이더 표·신호 타임라인·종목 상세·연결 상태가 1초마다 갱신됩니다.
신호는 관측값과 평소 대비 배수만 보여 주며 확률이나 매매 권유가 아닙니다. 기준값은 `configs/default.yaml` 의 `live:` 에서 바꿉니다.
에이전트와 과거 수집(`collect.ps1`)은 같은 파일을 쓰므로 동시에 실행되지 않게 막혀 있습니다.

**보유 추적**: 화면 위쪽 "보유 추적"에 종목과 매수가를 넣으면 진입 후 최고가·수익률과 흐름 약화 조건
(최고가 대비 되밀림, 매수가 대비 손실, 1시간 RSI 과열 후 꺾임, 볼린저 상단 위→안, 1시간 20이평 이탈,
가격·OI 동반 감소, 펀딩비 과열, 청산 동반 하락)을 실시간으로 점검하고, 조건이 새로 켜지면 알림을 보냅니다.
기준값은 `configs/default.yaml` 의 `live.watch`. 조건은 사용자가 정한 점검 기준이며 매매 지시가 아닙니다.

**사용자조건**: 사용자가 이름 붙여 저장한 종목 찾기 기준(`configs/default.yaml` `user_conditions`).
결과는 지금 관측값 순위이며 확률이 아니다. 뽑힌 종목과 실제 진입은 `events.sqlite` `picks` 표에 남고,
`review` 는 그 뒤 4·24시간 실제 등락으로 조건별 성적(과거 실측)을 보여 준다.

| id | 이름 | 설명 |
|---|---|---|
| u1 | 사용자조건1 | 급등 매수세 — 5분·1시간 동시 상승 + OI 증가 + 거래대금 폭증 (TRUST를 찾은 기준) |
| u2 | 사용자조건2 | 점진 매수세 — 12시간 계단식 상승 + OI 꾸준히 증가, 한 방 급등 없음 (CAP을 찾은 기준) |

```powershell
cd backend; ..\.venv\Scripts\python -m app.live.conditions list | run u1 | run u2 | entry u2 CAPUSDT 0.107 | review
```

## 과거 데이터 수집
```powershell
.\scripts\collect.ps1 -Mode sample            # 10종목 × 7일 샘플 (수 초)
.\scripts\collect.ps1 -Mode full              # 전 종목(약 516개) × 2년, 백그라운드 (약 1~1.5시간)
.\scripts\status.ps1                          # 실행 여부, 최근 작업, 로그 끝부분
```
같은 명령을 다시 실행하면 저장된 범위 바깥(새로 확정된 봉 등)만 추가로 받습니다(증분·멱등).
결과 리포트는 `data\reports\{job_id}_quality.md`, 로그는 `logs\{job_id}.log` 에 남습니다.

## 중지
```powershell
.\scripts\stop.ps1
```
파일은 원자적으로 교체되므로 중간에 멈춰도 Parquet가 깨지지 않습니다.

## 재시작 (중단된 작업 재개)
```powershell
.\scripts\restart.ps1        # 마지막 미완료 job을 같은 job-id로 재개, 완료된 종목은 건너뜀
# 직접 지정: .\scripts\collect.ps1 -Mode full -JobId full-730d-20261211
```
PC 절전·재부팅 뒤에도 `restart.ps1` 하나로 이어서 받을 수 있습니다.
HTTP 403(IP 호출 한도 초과)으로 멈췄다면 공식 권고에 따라 **10분 이상 기다린 뒤** 재시작하세요.

## 백업 / 복원
```powershell
.\scripts\stop.ps1                                  # 일관된 백업을 위해 먼저 중지 권장
.\scripts\backup.ps1                                # backups\coin-radar-YYYYMMDD-HHmm.zip 생성
Expand-Archive backups\coin-radar-YYYYMMDD-HHmm.zip -DestinationPath . -Force   # 복원
```

## 테스트
```powershell
.\scripts\test.ps1           # 오프라인 테스트 (모의 데이터)
.\scripts\test.ps1 -Live     # + 실제 Bybit 공개 API 테스트
```

## 데이터 조회 예시
```powershell
.\.venv\Scripts\python -c "from app.common.config import load_config; from app.storage.parquet_store import ParquetStore; print(ParquetStore(load_config()).duckdb_query('SELECT symbol, count(*) n FROM {kline} GROUP BY 1 ORDER BY n DESC LIMIT 5'))"
```

## 설정
모든 기준값(호출 제한, 기간, 종목 필터, 품질 기준)은 [configs/default.yaml](configs/default.yaml) 에 있습니다. 비밀키는 필요 없습니다.
