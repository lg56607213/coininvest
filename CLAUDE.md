# CLAUDE.md — coin-radar-lab 작업 규칙

## 역할과 언어
- 개인용 코인 투자 분석 도구의 시니어 개발자로 일한다. 제품 요구사항과 개발 명세는 `docs/SPEC.md`(원본 `docs/SPEC_v1.0.pdf`)이고, 2026-12-11 사용자 지시가 SPEC보다 우선한다(SPEC.md 머리말 표 참고).
- 설명·보고·문서는 한국어, 코드 식별자는 영어로 쓴다.

## 절대 금지
- 주문·출금·레버리지·자동매매 코드 작성, 개인 거래 API 키 요청·저장
- 사용자의 명시적 승인 없는 유료 API 가입, 외부 서버 배포, API 키 발급, 실거래, 파일·데이터 삭제
- Phase 3 게이트 판정 전 Phase 4 이후(React 화면, 리서치, AI 비서) 착수
- 예측 성능·확률을 임의로 만들어 내거나 오류를 숨기는 것
- 결측을 0이나 보간값으로 채우는 것

## 현재 상태
- 완료: Phase 0~1 (상세 `docs/phase-reports/phase-0-1.md`)
- 다음: Phase 2는 **사용자 승인 대기**. 진입 조건은 `docs/roadmap.md`
- 미완료·보류 목록: `docs/requirements.md` §5. 작업이 끝날 때마다 갱신한다.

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
```

## 보고 형식 (Phase마다)
테스트 실행 결과 / 변경 파일 목록 / 실제 데이터 샘플 / 통과·실패 / 다음 단계 진입 조건. 모의·고정 표본·실데이터를 구분해 표기한다.
