"""YAML 설정 로더. 모든 기준값은 configs/*.yaml 에서 읽는다."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml
from typing import Literal

from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = PROJECT_ROOT / "configs" / "default.yaml"


class RetryCfg(BaseModel):
    max_attempts: int
    base_delay_sec: float
    max_delay_sec: float
    jitter_ratio: float


class ApiCfg(BaseModel):
    base_url: str
    timeout_sec: float
    max_requests_per_sec: float
    max_workers: int
    retry: RetryCfg
    ban_wait_sec: int
    retryable_ret_codes: list[int]


class UniverseCfg(BaseModel):
    contract_type: str
    settle_coin: str
    status: str
    symbol_types: list[str]
    instruments_page_limit: int


class SampleCfg(BaseModel):
    symbols: list[str]
    days: int


class FullCfg(BaseModel):
    days: int


class KlineCfg(BaseModel):
    interval: str
    interval_ms: int
    page_limit: int


class OpenInterestCfg(BaseModel):
    interval_time: str
    interval_ms: int
    page_limit: int
    availability_lag_ms: int


class FundingCfg(BaseModel):
    page_limit: int
    min_interval_ms: int
    allowed_intervals_ms: list[int]
    availability_lag_ms: int


class DatasetsCfg(BaseModel):
    kline: KlineCfg
    open_interest: OpenInterestCfg
    funding: FundingCfg


class QualityCfg(BaseModel):
    gap_refetch_rounds: int
    turnover_spike_ratio: float
    max_missing_ratio_sample: float
    max_missing_ratio_full: float


class StorageCfg(BaseModel):
    data_dir: str
    raw_subdir: str
    state_db: str
    reports_dir: str
    backups_dir: str
    parquet_compression: str


class AuthCfg(BaseModel):
    cookie_name: str
    session_days: int
    max_failures: int
    lockout_min: int
    global_max_failures_per_hour: int


class ServerCfg(BaseModel):
    host: str
    port: int
    auth: AuthCfg


class BaselineCfg(BaseModel):
    turnover_days: int
    turnover_min_samples: int
    recent_hours: int
    funding_days: int
    funding_low_q: float
    funding_high_q: float


class RulesCfg(BaseModel):
    rvol_1h: float
    rvol_1h_min_elapsed_frac: float
    rvol_5m: float
    rvol_5m_min_elapsed_frac: float
    rvol_recent_min: float
    price_5m_pct: float
    price_1h_pct: float
    oi_1h_pct: float
    funding_abs_min: float
    liq_5m_ratio: float
    liq_5m_min_usdt: float
    moved_24h_pct: float
    min_turnover_24h_usdt: float
    score_clip: float


class AlertsCfg(BaseModel):
    cooldown_min: int
    browser_min_rules: int


class WatchCfg(BaseModel):
    trail_pct: float
    stop_pct: float
    rsi_len: int
    rsi_high: float
    rsi_lookback_bars: int
    bb_len: int
    bb_k: float
    ma_len: int
    oi_drop_pct: float
    history_bars: int


class AnalysisCfg(BaseModel):
    bars: int
    cross_lookback_bars: int
    bw_lookback_bars: int
    squeeze_pctl: float
    expand_pctl: float
    swing_pct: float
    swing_bars: int
    flow_bars: int
    refresh_sec: float


class CoinInfoCfg(BaseModel):
    coingecko_url: str
    coingecko_page: str
    profile_ttl_hours: float
    timeout_sec: float
    user_agent: str
    announce_url: str
    announce_locale: str
    announce_limit: int
    announce_pages: int
    announce_ttl_min: float
    announce_show: int
    unlock_links: list[dict[str, str]]


class ChartCfg(BaseModel):
    intervals: dict[str, int]
    default_interval: str
    default_limit: int
    max_limit: int
    refresh_sec: float
    live_ttl_sec: float
    cache_symbols: int


class LiveCfg(BaseModel):
    ws_url: str
    topics: list[str]
    max_args_chars_per_conn: int
    subscribe_batch: int
    ping_interval_sec: float
    recv_timeout_sec: float
    reconnect_max_delay_sec: float
    stale_after_sec: float
    price_sample_sec: float
    universe_refresh_min: int
    sync_minute: int
    sync_days: int
    push_interval_sec: float
    oi_warmup_points: int
    server: ServerCfg
    baseline: BaselineCfg
    rules: RulesCfg
    alerts: AlertsCfg
    events_db: str
    history_hours: int
    chart: ChartCfg
    analysis: AnalysisCfg
    coin_info: CoinInfoCfg
    watch: WatchCfg


class TaResearchCfg(BaseModel):
    horizon_h: int
    big_move_pct: float
    ma_fast: int
    ma_slow: int
    ma_long: int
    bb_len: int
    bb_k: float
    rsi_len: int
    rsi_high: float
    rsi_low: float
    macd_fast: int
    macd_slow: int
    macd_signal: int
    vp_window_h: int
    vp_bin_pct: float
    donchian_h: int
    rvol_window_h: int
    rvol_mult: float
    min_turnover_24h_usdt: float
    split_ms: int


class ResearchCfg(BaseModel):
    ta: TaResearchCfg


class UserCondition(BaseModel):
    id: str
    name: str
    desc: str
    kind: Literal["surge", "gradual"]
    top: int
    min_turnover_24h_usdt: float
    chg_24h_min: float | None = None
    chg_24h_max: float | None = None
    chg_1h_min: float | None = None
    rvol_recent_max: float | None = None
    bars: int | None = None
    rise_min_pct: float | None = None
    rise_max_pct: float | None = None
    max_bar_pct: float | None = None
    min_up_bars: int | None = None
    min_oi_up_hours: int | None = None


class UserConditionsCfg(BaseModel):
    horizons_h: list[int]
    items: list[UserCondition]

    def get(self, cid: str) -> UserCondition:
        for c in self.items:
            if c.id == cid:
                return c
        raise KeyError(cid)


class AppConfig(BaseModel):
    exchange: str
    category: str
    api: ApiCfg
    universe: UniverseCfg
    sample: SampleCfg
    full: FullCfg
    datasets: DatasetsCfg
    quality: QualityCfg
    storage: StorageCfg
    live: LiveCfg
    research: ResearchCfg
    user_conditions: UserConditionsCfg

    def resolve(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else PROJECT_ROOT / p

    def config_hash(self) -> str:
        raw = json.dumps(self.model_dump(), sort_keys=True).encode()
        return hashlib.sha256(raw).hexdigest()[:12]


def load_config(path: str | Path | None = None) -> AppConfig:
    p = Path(path) if path else DEFAULT_CONFIG
    with open(p, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return AppConfig.model_validate(data)
