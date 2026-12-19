# 운영 서버 (2026-12-11 배포)

| 항목 | 값 |
|---|---|
| 서버 | AWS Lightsail `coin-radar` · 서울(ap-northeast-2a) · Ubuntu 24.04 · 2GB/2vCPU/60GB · 월 $12 |
| 고정 IP | `coin-radar-ip` (SSH 전용) |
| 방화벽 | SSH(22)만 허용. HTTP/HTTPS 포트는 열지 않음 |
| 접속 주소 | 홈페이지 https://coininvest.co.kr · https://www.coininvest.co.kr / 이용 화면 https://r.coininvest.co.kr / 관리자 https://coininvest.co.kr/admin (`configs/default.yaml` `live.server.site`) |
| 외부 연결 | Cloudflare Tunnel `coin-radar` → 서버 127.0.0.1:8765 |
| 접근 제한 | 자체 비밀번호 화면(`app/api/auth.py`). 해시·세션 비밀값은 서버 `/etc/coin-radar.env`(600)에만. 로그인 1년 유지, IP당 5회 실패 시 15분·전체 1시간 30회 실패 시 차단 |
| DNS | coininvest.co.kr 네임서버 = Cloudflare (가비아에서 변경) |

## 서비스
- `coin-radar` (systemd, `deploy/coin-radar.service`): 실시간 감시 에이전트, 실패 시 10초 뒤 자동 재시작
- `cloudflared` (systemd): 터널. 설정 `/etc/cloudflared/config.yml` (`cloudflared-config.example.yml` 참고)

## 자주 쓰는 명령 (PC에서)
```bash
ssh -i ~/.ssh/coin-radar_rsa ubuntu@<고정IP>
sudo systemctl status coin-radar cloudflared
journalctl -u coin-radar -f
# 코드 갱신
cd ~/coin-radar-lab && git pull && .venv/bin/pip install -q -r requirements.lock && sudo systemctl restart coin-radar
# 사용자조건
cd ~/coin-radar-lab/backend && ../.venv/bin/python -m app.live.conditions run u2
```

## 처음 설치 순서
1. Lightsail 인스턴스 + 고정 IP, 방화벽에서 HTTP(80) 삭제
2. `git clone` 후 `bash deploy/server-setup.sh`
3. PC 의 `data/raw`, `data/reports`, `data/state/*.sqlite` 복사 (PC 에이전트는 먼저 중지)
4. `sudo systemctl enable --now coin-radar`
5. cloudflared 설치 → 터널 생성·DNS 연결 → `cloudflared service install`
6. 비밀번호 설정: `echo -n '<비밀번호>' | .venv/bin/python -m app.api.auth hash` 결과를 `/etc/coin-radar.env` 의 `COIN_RADAR_PASSWORD_HASH=` 에, `COIN_RADAR_SESSION_SECRET=` 에는 임의 긴 문자열 → `sudo systemctl restart coin-radar`
7. 간편 로그인(선택, 없으면 버튼이 안 보임): `/etc/coin-radar.env` 에 아래를 넣고 다시 시작
   - `COIN_RADAR_PUBLIC_URL=https://www.coininvest.co.kr`
   - 구글: Google Cloud Console → API 및 서비스 → 사용자 인증 정보 → OAuth 클라이언트 ID(웹 애플리케이션). 승인된 리디렉션 URI `https://www.coininvest.co.kr/auth/google/callback` → `COIN_RADAR_GOOGLE_CLIENT_ID=`, `COIN_RADAR_GOOGLE_CLIENT_SECRET=`
   - 카카오: Kakao Developers → 앱 만들기 → 카카오 로그인 켬, Redirect URI `https://www.coininvest.co.kr/auth/kakao/callback` → `COIN_RADAR_KAKAO_CLIENT_ID=`(REST API 키), Client Secret 을 켰으면 `COIN_RADAR_KAKAO_CLIENT_SECRET=`. 동의 항목은 닉네임만(선택)

## 이용권·충전 결제 (DEV_PLAN §9.25)
- 가격·기간·결제수단은 `configs/default.yaml` 의 `live.server.billing`, 사업자 정보는 `live.server.company`. 끄려면 `billing.enabled: false`.
- 서명 키 `data/state/billing_ed25519.pem` 은 처음 쓸 때 서버가 만든다(600). 이 키의 공개키가 결제 서버(StoryAI `storyai.coin.sign-public-key`)에 들어 있어야 결제창이 열린다. 키를 새로 만들면 공개키도 바꿔야 한다:
  `cd backend && ../.venv/bin/python -c "from app.common.config import load_config as L; from app.api.billing import StoryPay as S; c=L(); print(S(c.live.server.billing, c.resolve(c.live.events_db).parent/c.live.server.billing.key_file).public_key())"`
- 결제 서버는 결제가 끝나면 `https://www.coininvest.co.kr/api/billing/notify` 를 부른다(이 서버는 결제 서버에 다시 물어 확인한 뒤에만 지급).
- 충전금 환불: 회원이 요청하면 결제 서버가 jdgp@jdgp.co.kr 로 메일을 보낸다(결제 서버에 Resend 또는 SMTP 가 설정돼 있어야 함). 결제 서버 관리자 화면에서 결제를 취소한 뒤 관리자 페이지 [충전금 환불 요청]에서 [환불 완료]를 누른다.
