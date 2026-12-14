"""공용 픽스처. 여기의 데이터는 전부 모의(mock)/고정 표본이며 실제 시장 데이터가 아니다."""
from __future__ import annotations

import pytest

from app.common.config import load_config

H = 3_600_000
T0 = 1_780_000_000_000 - (1_780_000_000_000 % H)  # 고정 기준 시각(정시)


@pytest.fixture
def cfg(tmp_path):
    c = load_config()
    c.storage.data_dir = str(tmp_path / "data")
    c.storage.state_db = str(tmp_path / "data" / "state" / "jobs.sqlite")
    c.storage.reports_dir = str(tmp_path / "data" / "reports")
    c.live.events_db = str(tmp_path / "data" / "state" / "events.sqlite")
    c.live.advisor.auto.enabled = True      # 운영 기본값은 끔(사용료 절약). 테스트는 켠 상태의 간격·상한 동작을 본다
    c.live.advice.auto_refresh = True
    c.live.server.auth.password_iterations = 1000      # 테스트는 빠르게(운영 값은 설정 파일)
    return c


def mock_kline_rows(start: int, n: int, step: int = H, base: float = 100.0) -> list[list[str]]:
    """Bybit 형식(역순) 모의 kline 행."""
    rows = []
    for i in range(n):
        o = base + i
        rows.append([str(start + i * step), f"{o}", f"{o + 2}", f"{o - 1}", f"{o + 1}", "10", f"{10 * o}"])
    return rows[::-1]
