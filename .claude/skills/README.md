# 디자인 스킬

Claude Code(VS Code)와 Claude가 이 저장소에서 화면 작업을 할 때 쓰는 디자인 스킬입니다.
2026-12-11에 원본 저장소에서 받아 내용을 검토한 뒤 넣었습니다. 업데이트하려면 아래 출처에서 같은 폴더를 다시 받아 덮어쓰면 됩니다.

| 스킬 | 출처 (받은 커밋) | 라이선스 | 쓰임 |
|---|---|---|---|
| `impeccable` (+ `.claude/agents/impeccable-*.md`) | github.com/pbakaus/impeccable (`fa4e80b`) | Apache-2.0 | `/impeccable audit · critique · polish · bolder · quieter · animate …` 디자인 점검·다듬기 |
| `taste-skill` | github.com/Leonxlnx/taste-skill (`952435f`) | MIT | 템플릿 티 안 나는 레이아웃·타이포·모션 규칙, 새 페이지 만들 때 |
| `emil-design-eng`, `animate`, `review-animations`, `improve-animations`, `find-animation-opportunities`, `animation-performance`, `animation-vocabulary`, `choreograph`, `gestures`, `interrupt-ui`, `fix-layout-shift`, `remove-animations`, `apple-design`, `pick-ui-library`, `prototype`, `break-ui`, `learn-taste`, `ask-emil` | github.com/emilkowalski/skills (`8191efe`) | MIT | 애니메이션·인터랙션 품질, UI 디테일 |

## 일부러 뺀 것

- **Impeccable 자동 훅**(`.claude/settings.json`): 원본은 파일을 고칠 때마다·작업이 끝날 때마다 Impeccable 엔진을 자동 실행합니다. 필요할 때 `/impeccable` 명령으로만 쓰도록 넣지 않았습니다. 켜고 싶으면 원본 저장소의 `.claude/settings.json` 훅을 이 저장소 `.claude/settings.json`에 추가하세요.
- **Impeccable 엔진 바이너리**: `scripts/impeccable`가 처음 실행될 때 GitHub 릴리스에서 플랫폼별 엔진을 내려받고 `engine-checksums.txt`로 검증합니다. 내려받은 엔진(`scripts/bin/`)은 `.gitignore`에 넣었습니다. 실행에는 `sh`가 필요하고, Windows에서는 `scripts/impeccable.cmd`를 씁니다.
- **Emil 스킬 중 모바일 앱 전용**(`animate-expo`, `mobile-native`, `write-swift`)과 Sonner 토스트 전용(`ask-sonner`)은 이 프로젝트와 맞지 않아 뺐습니다.

## 검토 메모

- Emil 스킬: 마크다운 지침만 있음.
- Taste Skill: 지침 + 예시 HTML/JS/CSS 에셋(약 40MB, 스톡 사진·아이콘 포함) + Node 스크립트. 스크립트는 공개 에셋(jsDelivr 아이콘, Wikimedia 사진, Google Fonts)을 받고 로컬 헤드리스 Chrome으로 화면을 찍습니다. 프로젝트 데이터를 외부로 보내는 코드는 없습니다.
- Impeccable: 지침 + 런처 스크립트. 런처는 GitHub 릴리스(github.com/pbakaus/impeccable/releases)에서만 엔진을 받고 체크섬을 확인합니다.
