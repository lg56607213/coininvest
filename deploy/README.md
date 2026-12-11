# 운영 서버 (2026-12-11 배포)

| 항목 | 값 |
|---|---|
| 서버 | AWS Lightsail `coin-radar` · 서울(ap-northeast-2a) · Ubuntu 24.04 · 2GB/2vCPU/60GB · 월 $12 |
| 고정 IP | `coin-radar-ip` (SSH 전용) |
| 방화벽 | SSH(22)만 허용. HTTP/HTTPS 포트는 열지 않음 |
| 접속 주소 | https://www.coininvest.co.kr (맨주소 coininvest.co.kr 동일) |
| 외부 연결 | Cloudflare Tunnel `coin-radar` → 서버 127.0.0.1:8765 |
| 접근 제한 | Cloudflare Access 앱 `coin-radar`, 정책 `owner-email-only` (허용 이메일 1개, 일회용 코드 로그인) |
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
6. Cloudflare Access 앱으로 접속 제한
