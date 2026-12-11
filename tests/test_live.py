"""실제 Bybit 공개 API 호출 테스트 (실데이터). 기본 제외: pytest -m live"""
from __future__ import annotations

import pytest

from app.collectors.bybit_public import BybitPublicProvider
from app.collectors.http import PublicHttpClient
from app.common.timeutil import floor_to, now_ms

pytestmark = pytest.mark.live
H = 3_600_000


@pytest.fixture
def prov(cfg):
    http = PublicHttpClient(cfg.api)
    yield BybitPublicProvider(cfg, http)
    http.close()


def test_live_universe_nonempty(prov):
    u = prov.universe()
    assert len(u) > 100 and all(i.settle_coin == "USDT" for i in u)


def test_live_btc_last_24h(prov):
    end = floor_to(now_ms(), H) - H
    df = prov.kline("BTCUSDT", end - 23 * H, end)
    assert df.height == 24 and (df["close_time"] <= now_ms()).all()
    oi = prov.open_interest("BTCUSDT", end - 23 * H, end - H)
    assert oi.height >= 20
    fr = prov.funding("BTCUSDT", end - 3 * 86_400_000, end, 8 * H)
    assert fr.height >= 8
