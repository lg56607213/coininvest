"""YAML 설정 로더. 모든 기준값은 configs/*.yaml 에서 읽는다."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml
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
