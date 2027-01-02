"""YAML 설정 로더. 모든 기준값은 configs/*.yaml 에서 읽는다."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml
from typing import Literal

from pydantic import BaseModel, Field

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


class PhoneVerifyCfg(BaseModel):
    """가입 때 휴대폰 문자 인증(app.api.sms). 값은 configs/default.yaml 에 둔다."""
    enabled: bool
    one_account_per_phone: bool
    code_len: int = Field(ge=4, le=8)
    code_ttl_min: float = Field(gt=0)
    resend_sec: int = Field(ge=1)
    max_tries: int = Field(ge=1)
    verified_ttl_min: float = Field(gt=0)
    max_per_phone_per_day: int = Field(ge=1)
    max_per_ip_per_hour: int = Field(ge=1)
    max_per_hour: int = Field(ge=1)
    pending_min: float = Field(gt=0)
    timeout_sec: float = Field(gt=0)
    api_url: str
    text: str


class AuthCfg(BaseModel):
    cookie_name: str
    session_days: int
    max_failures: int
    lockout_min: int
    global_max_failures_per_hour: int
    admin_id: str
    username_min_len: int
    username_max_len: int
    password_min_len: int
    password_max_len: int
    password_iterations: int
    name_max_len: int
    max_signups_per_hour: int = Field(ge=1)
    oauth_state_min: int = Field(ge=1)
    oauth_timeout_sec: float = Field(gt=0)
    seen_write_min: int = Field(default=5, ge=1)      # 회원의 '마지막 접속' 시각을 이 간격으로만 고쳐 적는다(요청마다 쓰지 않게)
    login_log_limit: int = Field(default=200, ge=10)  # 관리자 화면에 보이는 로그인 기록 수
    phone_verify: PhoneVerifyCfg


class BillingCfg(BaseModel):
    enabled: bool
    trial_days: float = Field(gt=0)
    pass_days: int = Field(ge=1)
    pass_won: int = Field(ge=100)
    credit_packs: list[int]
    ai_price_won: dict[str, int]
    pay_base_url: str
    pay_timeout_sec: float = Field(gt=0)
    pay_methods: list[str]
    key_file: str
    admin_max_days: int = Field(ge=1)
    admin_max_won: int = Field(ge=1)
    refund_mail: str = "jdgp@jdgp.co.kr"   # 충전금 환불 요청을 받는 담당자 메일(실제 발송은 결제 서버의 storyai.coin.refund-mail)
    refund_business_days: int = 1         # 회원에게 안내하는 환불 소요 기간(영업일)
    refund_fee_won: int = Field(default=1000, ge=0)   # 충전금 환불 때 빼는 거래수수료(원)
    stuck_order_min: int = Field(default=10, ge=1)    # 결제창을 연 뒤 이 시간이 지나도 끝나지 않은 주문을 관리자 화면에 '미완료'로 보인다
    stuck_order_days: int = Field(default=14, ge=1)   # 미완료 주문을 보여 주는 기간
    expiry_push_days: float = Field(default=1, gt=0)  # 저절로 보내는 만료 알림과 이용 화면 위 띠는 이만큼 남았을 때(무료 3일 회원에게 가입 직후 보내지 않도록 expiring_days 와 따로 둔다)
    expiry_push: bool = True                          # 만료가 가까워지면(expiring_days) 그 회원 기기로 알림을 한 번 보낸다
    expiry_check_min: int = Field(default=30, ge=1)   # 만료 임박 회원을 찾는 간격(분)
    expiring_days: float = Field(default=3, gt=0)     # 이용 기간이 이만큼 남으면 '만료 임박'


class CompanyCfg(BaseModel):
    service: str
    name: str
    ceo: str
    biz_no: str
    mail_order_no: str
    addr: str
    tel: str
    email: str
    effective: str


class SiteCfg(BaseModel):
    """주소 나누기(2026-12-19 지시): 홈페이지 주소(home_hosts)에서는 소개 화면만 보이고, 이용 화면은 app_url 에서 연다.
    요청의 Host 가 home_hosts 에 없으면(로컬 PC·시험) 아무것도 바꾸지 않는다."""
    app_url: str = ""                     # 이용 화면 주소(끝에 / 없이). 비면 나누지 않는다
    home_hosts: list[str] = []            # 홈페이지로 쓰는 Host 들
    home_url: str = ""                    # 검색에 나올 대표 주소(끝에 / 없이)
    naver_verify: str = ""                # 네이버 서치어드바이저 소유확인 값. 비면 태그를 넣지 않는다
    google_verify: str = ""               # 구글 서치콘솔 소유확인 값
    cookie_domain: str = ""               # 로그인 쿠키를 함께 쓸 도메인(예: .coininvest.co.kr). Host 가 여기에 속할 때만 붙인다


class AdminCfg(BaseModel):
    """관리자 운영 도구(app.api.adminops): 공지·회원 메모 글자 수 상한."""
    notice_title_chars: int = 60
    notice_body_chars: int = 500
    notice_max_days: float = 90
    note_chars: int = 1000


class ClubCfg(BaseModel):
    """커뮤니티 1단계(app.api.community): 별명 · 기법 이야기 댓글 · 기록 인증 · 신고."""
    enabled: bool = True
    nick_min: int = 2
    nick_max: int = 12
    nick_change_days: int = 30
    reserved_nicks: list[str] = []
    comment_chars: int = 500
    comments_per_day: int = 20
    comment_gap_sec: float = 10
    note_chars: int = 200
    records_per_day: int = 10
    max_open: int = 5
    record_max_days: int = 30
    report_hide: int = 3
    report_chars: int = 200
    reports_per_day: int = 20
    list_limit: int = 50
    records_nav_min: int = 5
    blocked_words: list[str] = []


class DiaryCfg(BaseModel):
    """복기노트(app.api.diary): 투자원칙 · 매매 느낌 · 복기. 본인에게만 보인다."""
    enabled: bool = True
    max_rules: int = 10
    rule_chars: int = 120
    text_chars: int = 1000
    entries_per_day: int = 50
    max_feels: int = 30
    list_limit: int = 200
    few: int = 10


class SourceSite(BaseModel):
    name: str                             # 관리자 화면에 보이는 이름
    hosts: list[str] = []                 # 이 호스트(또는 그 아래)에서 넘어오면 이 경로로 본다
    alias: list[str] = []                 # utm_source 에 이렇게 적어도 같은 경로로 본다


class SourceCfg(BaseModel):
    """가입 경로 기록(app.api.source). known 의 순서대로 호스트를 맞춰 본다."""
    enabled: bool = True
    cookie_days: int = 30
    report_days: int = 30
    max_chars: int = 40
    max_rows_per_day: int = 200
    bots: list[str] = []
    known: dict[str, SourceSite] = {}


class QuizCfg(BaseModel):
    """차트 퀴즈(/quiz). 문제 파일은 app.jobs.quiz_build 가 이 값으로 만든다."""
    enabled: bool = True
    horizon_days: int = Field(default=7, ge=1)
    show_bars: int = Field(default=60, ge=30)
    warm_bars: int = Field(default=40, ge=20)
    min_move_pct: float = Field(default=3, ge=0)
    quiet_days: int = Field(default=20, ge=1)
    swing_pct: float = Field(default=8, gt=0)
    seed: int = 1
    coins: list[str] = []
    compare_min: int = Field(default=100, ge=1)
    per_ip_day: int = Field(default=5, ge=1)


class ServerCfg(BaseModel):
    host: str
    port: int
    shutdown_wait_sec: int = 3
    auth: AuthCfg
    billing: BillingCfg
    company: CompanyCfg
    site: SiteCfg = SiteCfg()
    admin: AdminCfg = AdminCfg()
    club: ClubCfg = ClubCfg()
    diary: DiaryCfg = DiaryCfg()
    source: SourceCfg = SourceCfg()
    quiz: QuizCfg = QuizCfg()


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
    climb_bars: int = Field(ge=2, le=24)
    climb_min_up_bars: int = Field(ge=1)
    climb_rise_min_pct: float = Field(gt=0)
    climb_max_bar_share: float = Field(gt=0, le=1)
    climb_vol_mult: float = Field(gt=0)
    run3_bars: int = Field(ge=2, le=10)
    run3_min_same: int = Field(ge=1)
    run3_min_pct: float = Field(gt=0)
    run3_vol_mult: float = Field(gt=0)
    moved_24h_pct: float
    min_turnover_24h_usdt: float
    vol_view_min_turnover_24h_usdt: float = Field(ge=0)
    funding_view_min_pct: float = Field(gt=0)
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
    rebound_pct: float
    rebound_min_drop_pct: float
    vol_spike_mult: float
    news_hours: int
    slow_check_sec: int


class PushCfg(BaseModel):
    enabled: bool
    key_file: str
    subject: str
    ttl_sec: int
    timeout_sec: float
    log_limit: int = Field(ge=1)
    log_seed_hours: float = Field(ge=0)
    allowed_hosts: list[str]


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
    stoch_len: int
    stoch_smooth: int
    stoch_high: float
    stoch_low: float
    ichimoku_tenkan: int
    ichimoku_kijun: int
    ichimoku_span: int
    fib_levels: list[float]
    fib_shallow: float
    fib_deep: float
    frames: list[str]
    frame_bars: int


class AdvisorQuick(BaseModel):
    label: str
    text: str


class AdvisorAuto(BaseModel):
    enabled: bool
    scope: str                 # watch | all
    on_watch_add: bool
    cooldown_min: float
    daily_max: int
    est_won_per_call: int = 100     # 화면 안내용 1회 사용료 추정(원)
    push: bool
    push_chars: int
    alert_question: str
    add_question: str
    review_question: str
    ta_question: str
    ta_ttl_min: float


class AdvisorCfg(BaseModel):
    enabled: bool
    model: str
    effort: str
    max_tokens: int
    fallback: bool
    key_file: str
    timeout_sec: float
    history_turns: int
    max_question_chars: int
    events_recent: int
    desc_chars: int
    quick: list[AdvisorQuick]
    auto: AdvisorAuto


class ScanCfg(BaseModel):
    """종목 훑기 자료(/api/tool/scan-pack): 모델을 부르지 않고 먼저 거르는 기준."""
    top: int = 24
    max_top: int = 60
    min_turnover_24h: float = 10_000_000
    rvol_cap: float = 5.0
    chg_unit_pct: float = 1.0
    oi_unit_pct: float = 2.0


class PaperAutoCfg(BaseModel):
    """조건 자동 진입의 처음 값(화면에서 조건마다 바꾼다)."""
    leverage: float = 5
    margin_pct: float = 5
    stop_pct: float = 2
    tp1_pct: float = 2
    tp2_pct: float = 4
    interval_min: float = 1
    interval_ta_min: float = 5
    signal_ttl_min: float = 10


class LivermoreCfg(BaseModel):
    """리버모어식 모의투자(app.live.livermore). 거래소 주문 없음. 규칙을 바꾸면 ver 도 바꿔 성적을 나눈다."""
    enabled: bool = True
    ver: str = "v1"
    check_sec: float = Field(default=2.0, gt=0)
    wait_sec: float = 15
    fresh_min: float = 5
    top: int = 20
    scan_top: int = 80
    min_turnover_usdt: float = 20_000_000
    market_symbol: str = "BTCUSDT"
    market_hours: int = 480
    pivot_hours: int = Field(default=480, ge=168)
    vol_x: float = 1.5
    leverage: float = 5
    full_pct: float = 30
    parts: list[float] = [0.2, 0.2, 0.2, 0.4]
    step_pct: float = 5
    stop_pct: float = 10
    trail_pct: float = 15
    idle_hours: float = 48
    cooldown_hours: float = 24
    max_open: int = 8
    max_hold_hours: float = 2160
    slip_pct: float = 0.05


class PaperCfg(BaseModel):
    """모의 투자 장부(app.live.paper): 가짜 자산으로 진입·손절·익절을 규칙대로 처리해 조언을 실측한다. 거래소 주문 없음."""
    enabled: bool = True
    start_equity_usdt: float = 10_000
    risk_pct: float = 1.0
    max_notional_x: float = 3.0
    fee_pct: float = 0.055
    tp1_frac: float = 0.5
    stop_to_entry: bool = True
    pending_ttl_min: float = 60
    max_hold_hours: float = 72
    max_open: int = 20
    check_sec: float = 2.0
    note_chars: int = 600
    max_orders: int = 40
    default_leverage: float = 5
    max_leverage: float = 25
    max_risk_pct: float = 5
    max_margin_pct: float = 30
    rule_chars: int = 200
    members: bool = False
    auto: PaperAutoCfg = PaperAutoCfg()
    livermore: LivermoreCfg = LivermoreCfg()


class TradeCfg(BaseModel):
    """바이비트 주문(app.live.trade): 사람이 화면에서 확인하고 누른 주문만 보낸다. 자동 주문 없음."""
    enabled: bool = False
    category: str = "linear"
    settle_coin: str = "USDT"
    max_order_usdt: float = Field(default=10_000, gt=0)
    max_leverage: float = Field(default=25, ge=1)
    fee_pct: float = 0.055
    confirm_ttl_sec: int = 60
    instruments_ttl_sec: int = 3600
    history_max: int = 50
    book_depth: int = 25
    book_ttl_ms: int = 800
    ws_private_url: str = "wss://stream.bybit.com/v5/private"
    ws_book_depth: int = 50
    ws_book_push_ms: int = 200
    ws_ping_sec: float = 20
    ws_retry_max_sec: float = 30
    ws_auth_ttl_ms: int = 10_000
    ws_account_fallback_sec: float = 5


class GuardCfg(BaseModel):
    """손실 지킴이(app.live.guard): 하루 손실 한도와 손절 없는 포지션·예약 주문을 알린다. 주문은 내지 않는다."""
    enabled: bool = False
    category: str = "linear"
    settle_coin: str = "USDT"
    check_sec: float = Field(default=30, gt=0)
    day_loss_pct: float = Field(default=3, gt=0)
    stop_pct: float = Field(default=8, gt=0)
    warn_frac: float = Field(default=0.7, gt=0, le=1)
    max_pct: float = Field(default=50, gt=0, lt=100)
    fail_alert: int = Field(default=5, ge=1)
    show_max: int = Field(default=4, ge=1)


class JournalCfg(BaseModel):
    """투자일지(app.live.journal): 회원 자신의 바이비트 거래를 API 키로 가져와 기록·복기한다."""
    enabled: bool = False
    members: bool = False
    base_url: str = "https://api.bybit.com"
    recv_window_ms: int = 5000
    timeout_sec: float = 10
    categories: list[str] = ["linear"]
    backfill_days: int = 90
    window_days: int = Field(default=7, ge=1, le=7)
    overlap_min: int = 60
    page_limit: int = Field(default=100, ge=1, le=100)
    max_pages: int = 50
    sync_min: float = 10
    note_chars: int = 2000
    list_max: int = 500
    tags: list[str] = []
    server_ip: str = ""
    key_file: str = "journal.key"
    allow_trade_key: bool = False
    allow_wallet_key: bool = False
    trade_key_require_ip: bool = True
    trading: TradeCfg = TradeCfg()
    guard: GuardCfg = GuardCfg()


class AdviceCfg(BaseModel):
    """AI투자조언(app.live.advice): 포지션별 점수·손절가·익절가·AI 추정 확률, 꺾임 감시."""
    enabled: bool
    model: str
    effort: str
    max_tokens: int
    scan: ScanCfg = ScanCfg()
    bars_5m: int
    bars_1h: int
    atr_len: int
    swing_bars_5m: int
    turn_min_atr: float
    turn_vol_ratio: float
    lead_interval: str
    lead_interval_ms: int
    lead_bars: int
    lead_run_bars: int
    lead_run_min: int
    lead_vol_ratio: float
    lead_flow_bars: int
    zone_bars_5m: int
    zone_min_bars: int
    zone_vol_mult: float
    zone_max: int
    entry_reach_atr: float
    reject_pivot_bars: int
    reject_fwd_bars: int
    reject_min_atr: float
    reject_tol_atr: float
    reject_min_touches: int
    reject_max: int
    flow_keep_min: int
    taker_win_bars: int
    taker_min_bars: int
    taker_net_pct: float
    taker_move_atr: float
    taker_dry_ratio: float
    taker_hold_atr: float
    taker_heavy_mult: float
    taker_heavy_share: float
    taker_scan_bars: int
    taker_spot_max: int
    oi_win_bars: int
    oi_chg_pct: float
    btc_symbol: str
    btc_win_bars: list[int]
    btc_corr_bars: int
    btc_corr_min: int
    profile_bins: int
    profile_area_pct: float
    emp_bars: int
    emp_min_bars: int
    emp_reach_bars: int
    emp_reach_mults: list[float]
    emp_after_bars: int
    emp_retest_bars: int
    emp_touch_bars: int
    monitor_sec: float
    facts_sec: float
    auto_refresh: bool
    auto_cooldown_min: float
    auto_daily_max: int
    note_chars: int
    push_chars: int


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


class CalendarFeed(BaseModel):
    name: str
    url: str
    members: bool = False           # false 면 관리자에게만 보인다


class CalendarCfg(BaseModel):
    """코인 일정 캘린더(app.live.calendar)."""
    file: str
    refresh_min: float = Field(gt=0)
    timeout_sec: float
    user_agent: str
    feeds: list[CalendarFeed]
    announce_name: str
    announce_types: list[str]
    symbol_name: str
    symbol_url: str
    news_keep_days: int
    news_title_chars: int
    title_chars: int
    note_chars: int
    max_events: int
    paste_lines: int
    ahead_days: int


class PriceAlertsCfg(BaseModel):
    """가격 도달 알림(app.live.levels)."""
    enabled: bool
    check_sec: float = Field(gt=0)
    max_active: int = Field(ge=1)
    default_hours: float = Field(gt=0)
    max_hours: float = Field(gt=0)
    realert_hours: float = Field(ge=0)
    note_chars: int
    recent_show: int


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
    advisor: AdvisorCfg
    advice: AdviceCfg
    paper: PaperCfg = PaperCfg()
    journal: JournalCfg = JournalCfg()
    push: PushCfg
    coin_info: CoinInfoCfg
    calendar: CalendarCfg
    price_alerts: PriceAlertsCfg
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
    prob_prior_n: int
    prob_min_n: int


class ResearchCfg(BaseModel):
    ta: TaResearchCfg


class CondRule(BaseModel):
    """직접 조합 조건의 한 줄: 항목 · 비교 · 값. 항목 목록과 값 범위는 app.live.conditions.FIELDS."""
    field: str
    op: Literal[">=", "<="]
    value: float


class UserCondition(BaseModel):
    id: str
    name: str = Field(min_length=1, max_length=30)
    desc: str = Field(default="", max_length=200)
    kind: Literal["surge", "gradual", "custom"]
    interval: Literal["60", "5"] = "60"                                    # 항목을 계산하는 봉 주기. "5" = 5분봉 기준(직접 조합만)
    top: int = Field(ge=1, le=50)
    min_turnover_24h_usdt: float = Field(ge=0)
    chg_24h_min: float | None = None
    chg_24h_max: float | None = None
    chg_1h_min: float | None = None
    rvol_recent_max: float | None = None
    bars: int | None = Field(default=None, ge=4, le=72)
    rise_min_pct: float | None = None
    rise_max_pct: float | None = None
    max_bar_pct: float | None = None
    min_up_bars: int | None = None
    min_oi_up_hours: int | None = None
    rules: list[CondRule] = Field(default_factory=list, max_length=12)     # kind=custom
    rank_by: str | None = None                                             # kind=custom: 이 항목이 큰 순서
    rank_desc: bool = True


class CondBlock(BaseModel):
    """편집기의 '자주 쓰는 조각': 한 번 눌러 항목으로 넣는 조합(값은 넣은 뒤 고칠 수 있다)."""
    name: str
    rules: list[CondRule]


class CondAutoCfg(BaseModel):
    """조건 자동 확인: 주기마다 실행해 새로 맞은 종목만 알린다(외부 유료 호출 없음)."""
    enabled: bool
    ids: list[str]
    interval_min: float = Field(gt=0)
    min_interval_min: float = Field(gt=0)
    max_interval_min: float = Field(gt=0)
    notify_empty: bool
    tick_sec: float = Field(gt=0)
    warmup_sec: float = Field(ge=0)
    realert_hours: float = Field(ge=0)
    push_max_symbols: int = Field(ge=1)


class UserConditionsCfg(BaseModel):
    shared_ids: list[str] = []          # 모든 회원에게 열어 두는 조건 id
    horizons_h: list[int]
    ta_bars: int
    ta_flow_bars: int
    ta_scan_max: int
    ta_stale_hours: int
    m5_bars: int
    m5_stale_bars: int
    m5_horizon_min: int
    history_dir: str
    history_ttl_hours: float
    auto: CondAutoCfg
    blocks: list[CondBlock]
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
