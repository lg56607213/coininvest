# CLAUDE.md — coin-radar-lab 작업 규칙

## 역할과 언어
- 개인용 코인 **실시간 감시 에이전트**의 시니어 개발자로 일한다. 제품 요구사항과 개발 명세는 `docs/SPEC.md`(원본 `docs/SPEC_v1.0.pdf`)이고, 2026-12-11 사용자 지시가 SPEC보다 우선한다(SPEC.md 머리말 표 참고).
- 방향(2026-12-11): "보고서 형식이 아니라 실시간으로 확인하는 에이전트". 새 기능은 "켜 두면 지금 보이는가"를 기준으로 설계하고, 과거 데이터는 기준선·과거 사례 대조에 쓴다.
- **1차 개발(2026-12-12 사용자 지시): `docs/DEV_PLAN_v1.md` 가 현재 개발 명세이며 SPEC·roadmap보다 우선한다.** 메뉴 3개(투자기법 · 검색조건 · 추적관리)와 캔들 차트를 만든다. 회원가입·결제·배포는 범위 밖이다. 단계 A~E 순서로 진행한다.
- 원격 저장소: https://github.com/lg56607213/coininvest (작업이 끝나면 커밋 후 push)
- 설명·보고·문서는 한국어, 코드 식별자는 영어로 쓴다.

## 절대 금지
- 주문·출금·레버리지·자동매매 코드 작성, 개인 거래 API 키 요청·저장
- 사용자의 명시적 승인 없는 유료 API 가입, 외부 서버 배포, API 키 발급, 실거래, 파일·데이터 삭제
- `docs/DEV_PLAN_v1.md` §3.4 방식(과거 실측 빈도 + 표본 수 표시) 밖의 확률·예측 점수를 화면·알림에 표시하는 것. 상승확률·하락확률은 2026-12-12 지시로 §3.4 방식에 한해 표시한다. 학습 모델의 예측 점수는 Phase 4 검증 게이트 통과 전까지 계속 금지
- 신호·알림에 "매수/매도하라" 같은 매매 지시 문구를 쓰는 것
- 예측 성능·확률을 임의로 만들어 내거나 오류를 숨기는 것
- 결측을 0이나 보간값으로 채우는 것

## 현재 상태
- 완료: Phase 0~1 (상세 `docs/phase-reports/phase-0-1.md`)
- 진행: Phase 2 **실시간 감시 에이전트 MVP** 구현 완료(2026-12-11 승인, R-20~R-31, 설계 `docs/architecture.md` §7). PC 상주 운행 중, 24시간 완료 기준 검증 대기
- 완료: `docs/DEV_PLAN_v1.md` 단계 A(화면 뼈대·캔들 차트·코인 검색 첫 화면·코인 소개, 2026-12-12, `docs/phase-reports/dev-plan-A.md`)
- 완료(2026-12-12 추가 지시, `docs/DEV_PLAN_v1.md` §9): 코인 화면 기법 분석 탭, 검색조건 화면 추가·직접 조합(지표 항목 포함), 추적관리 중점 항목·찾은 조건 근거 변동 알림, 휴대폰 푸시(Web Push), 홈 화면 아이콘, 돋보기 종목 선택, 투자기법 메뉴(코인 검색 → 기법 11개·주기별 대조), 투자 건 논의·조언(Anthropic API, 2026-12-12 승인), 알림·추적 등록 때 자동 의견과 추적 카드 의견(2026-12-12 승인, 간격·24시간 상한), 투자기법 메뉴 분석 의견, 검색조건 설명(왜 나왔나·항목 뜻)과 조건별 과거 실측 상승·하락 확률(§3.4 방식, `app.research.cond_history`), 사용자조건4·5(최근 3개월 탐색으로 찾은 조합, §9.10), 레이더 기준 "꾸준한 상승(5분봉)"(§9.11)
- 다음: 단계 B(투자기법 메뉴에 신호별 과거 실측 비율·표본 수 붙이기), 단계 C의 남은 부분(조건 자동 실행·사후 대조 표), 단계 D(거래 기록). 단계가 끝날 때마다 이 줄을 갱신한다.
- 사용자 확인 대기: 운영 화면 논의 창에서 Anthropic API 키 등록(키는 채팅·저장소에 두지 않는다). 등록 뒤 자동 의견의 실제 답 품질·비용 확인
- 미완료·보류 목록: `docs/requirements.md` §6. 작업이 끝날 때마다 갱신한다.

## 코드 규칙
- 기준값은 모두 `configs/default.yaml`. 코드에 임계치를 상수로 넣지 않는다.
- 특징·라벨 계산 입력은 반드시 `app.storage.asof.filter_asof` 를 거치고, 테스트에서 `assert_no_lookahead` 로 검사한다.
- 시간은 UTC epoch ms(Int64)로 저장하고 KST는 표시할 때만 쓴다.
- 새 데이터셋은 `available_at` 열을 가져야 한다.
- 거래소 접근은 `MarketDataProvider` 인터페이스 뒤에 둔다(AWS 이전 대비).
- 의존성을 바꾸면 `pyproject.toml`(정확한 버전)과 `requirements.lock`(`pip freeze --exclude-editable`)을 함께 갱신한다.
- `.ps1` 은 UTF-8 BOM으로 저장한다(PowerShell 5.1 한글 깨짐 방지).

## 명령
```powershell
.\.venv\Scripts\python -m pytest -q            # 오프라인 테스트(모의 데이터)
.\.venv\Scripts\python -m pytest -q -m live    # 실데이터 API 테스트
.\scripts\collect.ps1 -Mode sample|full        # 수집 시작(백그라운드)
.\scripts\status.ps1 / stop.ps1 / restart.ps1 / backup.ps1
.\scripts\agent-start.ps1 / agent-status.ps1 / agent-stop.ps1   # 실시간 에이전트, http://127.0.0.1:8765
cd backend; ..\.venv\Scripts\python -m app.live.conditions list|run u1|run u2|entry <id> <SYM> <px>|review   # 사용자조건
```

## 보고 형식 (Phase마다)
테스트 실행 결과 / 변경 파일 목록 / 실제 데이터 샘플 / 통과·실패 / 다음 단계 진입 조건. 모의·고정 표본·실데이터를 구분해 표기한다.
