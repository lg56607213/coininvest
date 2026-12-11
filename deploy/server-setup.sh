#!/usr/bin/env bash
# AWS Lightsail Ubuntu 24.04 서버 준비: 파이썬 환경 + 저장소 + 상주 서비스.
# 서버에서 실행: bash deploy/server-setup.sh   (저장소를 먼저 clone 한 뒤)
set -euo pipefail
ROOT=/home/ubuntu/coin-radar-lab
sudo apt-get update -q
sudo apt-get install -y -q python3.12-venv git sqlite3
sudo timedatectl set-ntp true            # 시계 오차 방지(에이전트 지연 측정에 영향)
cd "$ROOT"
[ -d .venv ] || python3.12 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.lock
.venv/bin/pip install -q --no-deps -e .
mkdir -p data logs
sudo cp deploy/coin-radar.service /etc/systemd/system/coin-radar.service
sudo systemctl daemon-reload
echo "준비 완료. 데이터 복사 후: sudo systemctl enable --now coin-radar"
