# data_pipeline/models.py
"""
SQLAlchemy ORM models.

⚠️ BẮT BUỘC dùng cú pháp LEGACY (Column(), declarative_base()).
KHÔNG được đổi sang Mapped[]/mapped_column()/DeclarativeBase — đó là
API chỉ có ở SQLAlchemy 2.0+. Airflow 2.9.2 pin SQLAlchemy 1.4.x ở
core, nên cú pháp 2.0-only sẽ làm MỌI DAG import module này crash
ngay lúc import (đã xảy ra thật — xem git history commit fix ngày
19, lỗi: "cannot import name 'DeclarativeBase' from 'sqlalchemy.orm'").

.venv local dùng SQLAlchemy 2.0.x nên legacy syntax vẫn chạy đúng ở
CẢ HAI môi trường — đây là lý do duy nhất chọn legacy, không phải sở
thích cá nhân. Trước khi sửa file này lần sau, LUÔN verify bằng:

    docker compose exec airflow python -c "from data_pipeline import models; print('OK')"

Xem thêm: docs/WEEK2.md mục 3 (bảng phân biệt 2 môi trường Python).
"""

from datetime import timedelta

from sqlalchemy import (
    ARRAY,
    DDL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy import text as sa_text  # cột BotFeedback.text trùng tên
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declarative_base, relationship
from sqlalchemy.sql import func
from sqlalchemy.types import DECIMAL

Base = declarative_base()


# ==========================================
# 1. TELEGRAM LAYER
# ==========================================


class TelegramChannel(Base):
    __tablename__ = "telegram_channels"

    id = Column(BigInteger, primary_key=True)
    username = Column(String(100), unique=True, nullable=False)
    title = Column(String(200), nullable=True)
    language = Column(String(10), nullable=True)  # 'en' | 'vi'
    credibility = Column(DECIMAL(3, 2), default=1.0, nullable=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)

    # Relationship (1-N) với TelegramMessage
    messages = relationship("TelegramMessage", back_populates="channel")


class TelegramMessage(Base):
    __tablename__ = "telegram_messages"

    # Khóa chính (channel_name, id) — nợ #15, migration e7c2a9d41f05.
    # `id` là msg_id của Telegram, chỉ duy nhất TRONG 1 kênh. Khóa cũ
    # PRIMARY KEY (id) + ON CONFLICT (id) DO NOTHING bỏ im lặng tin của
    # kênh khác trùng id (đo 2026-10-08: ước tính ~2.300 tin).
    # autoincrement=False: id luôn do Telegram cấp, không bao giờ tự sinh.
    id = Column(BigInteger, primary_key=True, autoincrement=False)
    channel_id = Column(BigInteger, ForeignKey("telegram_channels.id"), nullable=True)
    channel_name = Column(String(100), primary_key=True, nullable=False)
    message_text = Column(Text, nullable=True)
    language = Column(String(10), nullable=True)
    has_media = Column(Boolean, default=False, nullable=False)

    # Metrics
    views = Column(Integer, default=0, nullable=False)
    forwards = Column(Integer, default=0, nullable=False)
    reply_count = Column(Integer, default=0, nullable=False)

    # Lưu danh sách coin dưới dạng mảng chuỗi (ví dụ: ['BTC', 'ETH'])
    coins_mentioned = Column(ARRAY(String(20)), nullable=True)

    created_at = Column(DateTime, nullable=False)
    ingested_at = Column(DateTime, default=func.now(), nullable=False)
    # index tạo ở migration d4a9f21b8e37; khai báo ở đây để `alembic check` sạch
    is_processed = Column(Boolean, default=False, nullable=False, index=True)

    # --- Ngày 19: Engagement-Weighted Sentiment ---
    # Khớp đúng migration d4a9f21b8e37_add_sentiment_fields_to_telegram_.py
    # Lưu ý: sentiment_score là RAW score đã normalize signed (-1.000 -> 1.000),
    # CHƯA nhân engagement weight. Weighted score tính runtime lúc aggregate.
    sentiment_label = Column(String(10), nullable=True)
    sentiment_score = Column(DECIMAL(4, 3), nullable=True)
    sentiment_model_version = Column(String(50), nullable=True)
    sentiment_analyzed_at = Column(DateTime, nullable=True)

    # Relationship quay ngược lại TelegramChannel
    channel = relationship("TelegramChannel", back_populates="messages")


# ==========================================
# 2. MARKET DATA LAYER (BINANCE)
# ==========================================

# Độ dài mỗi khung. Nến (open_time) đóng lúc open_time + độ dài; chỉ nến đã
# đóng mới là dữ liệu "đã biết" tại một thời điểm (xem fetch_ohlcv_from_db).
TIMEFRAME_DURATION = {
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
}


class OHLCV(Base):
    __tablename__ = "ohlcv"
    __table_args__ = (
        # Chống trùng lặp dữ liệu nến: Cùng 1 coin, 1 khung giờ, 1 thời điểm chỉ có 1 record
        UniqueConstraint(
            "coin", "timeframe", "open_time", name="uq_ohlcv_coin_timeframe_time"
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    coin = Column(String(20), nullable=False)
    timeframe = Column(String(10), nullable=False)
    open_time = Column(DateTime, nullable=False)

    open = Column(DECIMAL(20, 8), nullable=True)
    high = Column(DECIMAL(20, 8), nullable=True)
    low = Column(DECIMAL(20, 8), nullable=True)
    close = Column(DECIMAL(20, 8), nullable=True)
    volume = Column(DECIMAL(20, 8), nullable=True)


# ==========================================
# 3. ANALYSIS LAYER (TECHNICAL INDICATORS)
# ==========================================


class TechnicalIndicator(Base):
    __tablename__ = "technical_indicators"
    __table_args__ = (
        UniqueConstraint(
            "coin", "timeframe", "calculated_at", name="uq_tech_ind_coin_timeframe_time"
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    coin = Column(String(20), nullable=False)
    timeframe = Column(String(10), nullable=False)
    calculated_at = Column(DateTime, nullable=False)

    rsi_14 = Column(DECIMAL(10, 4), nullable=True)
    macd_line = Column(DECIMAL(20, 8), nullable=True)
    macd_signal = Column(DECIMAL(20, 8), nullable=True)
    macd_histogram = Column(DECIMAL(20, 8), nullable=True)
    bb_upper = Column(DECIMAL(20, 8), nullable=True)
    bb_middle = Column(DECIMAL(20, 8), nullable=True)
    bb_lower = Column(DECIMAL(20, 8), nullable=True)
    ema_20 = Column(DECIMAL(20, 8), nullable=True)
    ema_50 = Column(DECIMAL(20, 8), nullable=True)
    atr_14 = Column(DECIMAL(20, 8), nullable=True)

    # Array lưu các mức hỗ trợ / kháng cự (S/R)
    support_levels = Column(ARRAY(DECIMAL(20, 8)), nullable=True)
    resistance_levels = Column(ARRAY(DECIMAL(20, 8)), nullable=True)

    confluence_score = Column(DECIMAL(5, 4), nullable=True)
    trend_direction = Column(String(20), nullable=True)


# ==========================================
# 4. SỔ TÍN HIỆU (MVP tuần 6, docs/MVP_DESIGN.md §3.2) — APPEND-ONLY
# ==========================================
# Bằng chứng forward-test cho người ngoài: ghi rồi thì KHÔNG sửa, không xóa.
# Lớp 1 (ở đây): trigger chặn UPDATE/DELETE/TRUNCATE. Lớp 2: role ứng dụng
# chỉ INSERT/SELECT (tuần 7, khi tạo user DB prod). Lớp 3: hash ngày công bố
# ngoài (dag_ledger_daily). Sai thì thêm dòng SignalCorrection, không sửa.
#
# Trigger gắn vào bảng bằng sự kiện "after_create" để Base.metadata.create_all
# (DB test, conftest.py) cũng có trigger — chỉ đặt trong migration thì test
# chạy trên bảng không trigger và xanh mà không chứng minh gì. Migration
# 0b5d7e3f9a21 chép cùng câu SQL (migration phải tự đứng được).
# SQL không dùng ký tự '%' (DDL() định dạng chuỗi bằng %) và không dùng ':'.

APPEND_ONLY_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION forbid_append_only_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION USING
        ERRCODE = 'insufficient_privilege',
        MESSAGE = 'bang ' || TG_TABLE_NAME || ' la append-only, cam ' || TG_OP;
END;
$$
"""


def append_only_trigger_sql(table: str) -> list[str]:
    return [
        f"CREATE TRIGGER {table}_no_update_delete BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION forbid_append_only_mutation()",
        f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_append_only_mutation()",
    ]


class SignalLog(Base):
    __tablename__ = "signal_log"
    __table_args__ = (
        UniqueConstraint(
            "coin", "as_of", "strategy_version", name="uq_signal_log_coin_asof_version"
        ),
        CheckConstraint(
            "direction IN ('long', 'short', 'neutral')", name="ck_signal_log_direction"
        ),
        CheckConstraint(
            "news_status IN ('confirmed', 'conflicted', 'neutral', 'no_data')",
            name="ck_signal_log_news_status",
        ),
        # should_trade ⇔ đủ 5 trường lệnh; không lệnh ⇔ cả 5 NULL
        CheckConstraint(
            "(should_trade AND entry_price IS NOT NULL AND stop_loss IS NOT NULL "
            "AND take_profit IS NOT NULL AND rr_ratio IS NOT NULL "
            "AND risk_level IS NOT NULL) OR (NOT should_trade AND entry_price IS NULL "
            "AND stop_loss IS NULL AND take_profit IS NULL AND rr_ratio IS NULL "
            "AND risk_level IS NULL)",
            name="ck_signal_log_trade_fields",
        ),
        CheckConstraint(
            "NOT should_trade OR direction <> 'neutral'",
            name="ck_signal_log_neutral_no_trade",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    as_of = Column(DateTime, nullable=False)  # naive UTC, mốc giờ tròn
    coin = Column(String(20), nullable=False)
    strategy_version = Column(String(20), nullable=False)
    strategy_hash = Column(String(64), nullable=False)
    code_version = Column(String(40), nullable=False)  # git sha

    direction = Column(String(8), nullable=False)
    confidence = Column(DECIMAL(6, 4), nullable=False)
    should_trade = Column(Boolean, nullable=False)
    technical_score = Column(DECIMAL(6, 4), nullable=False)
    sentiment_score = Column(DECIMAL(6, 4), nullable=True)  # NULL = không có dữ liệu
    news_score = Column(DECIMAL(6, 4), nullable=True)
    sentiment_available = Column(Boolean, nullable=False)
    news_status = Column(String(12), nullable=False)

    entry_price = Column(DECIMAL(20, 8), nullable=True)
    stop_loss = Column(DECIMAL(20, 8), nullable=True)
    take_profit = Column(DECIMAL(20, 8), nullable=True)
    rr_ratio = Column(DECIMAL(6, 3), nullable=True)
    risk_level = Column(String(8), nullable=True)

    # watermark dữ liệu đã dùng, weights_used, reasoning — để kiểm toán
    inputs = Column(JSONB, nullable=False)
    created_ts = Column(Float(precision=53), nullable=False)  # time.time()


class Advisory(Base):
    __tablename__ = "advisories"
    __table_args__ = (
        CheckConstraint(
            "explanation_status IN ('ok', 'llm_error', 'guardrail_blocked')",
            name="ck_advisories_status",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    signal_id = Column(
        BigInteger, ForeignKey("signal_log.id"), nullable=False, unique=True
    )
    message = Column(Text, nullable=False)
    explanation_status = Column(String(20), nullable=False)
    model = Column(String(100), nullable=False)
    prompt_sha256 = Column(String(64), nullable=False)
    news_ids = Column(ARRAY(String(150)), nullable=False)  # "kênh:msg_id"
    llm_latency_s = Column(Float(precision=53), nullable=True)  # NULL khi LLM lỗi
    created_ts = Column(Float(precision=53), nullable=False)


class SignalOutcome(Base):
    """Kết quả chấm 1 tín hiệu (ghi 1 lần khi đủ thời hạn, MVP_DESIGN §3.4)."""

    __tablename__ = "signal_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "signal_id", "evaluator_version", name="uq_signal_outcomes_signal_version"
        ),
        CheckConstraint(
            "outcome IN ('tp', 'sl', 'ambiguous_sl', 'expired', 'no_trade')",
            name="ck_signal_outcomes_outcome",
        ),
        CheckConstraint(
            "(outcome = 'no_trade' AND exit_time IS NULL AND exit_price IS NULL "
            "AND return_pct IS NULL AND bars_to_exit IS NULL) OR (outcome <> "
            "'no_trade' AND exit_time IS NOT NULL AND exit_price IS NOT NULL "
            "AND return_pct IS NOT NULL AND bars_to_exit IS NOT NULL)",
            name="ck_signal_outcomes_trade_fields",
        ),
        CheckConstraint(
            "evaluator_version = 'e1' OR "
            "((outcome = 'no_trade') = (bh_return_pct IS NULL))",
            name="ck_signal_outcomes_bh",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    signal_id = Column(BigInteger, ForeignKey("signal_log.id"), nullable=False)
    evaluator_version = Column(String(20), nullable=False)
    outcome = Column(String(16), nullable=False)
    exit_time = Column(DateTime, nullable=True)
    exit_price = Column(DECIMAL(20, 8), nullable=True)
    return_pct = Column(DECIMAL(10, 4), nullable=True)  # sau phí
    bars_to_exit = Column(Integer, nullable=True)
    # Giá đổi (%) từ close lúc as_of, theo giá — hướng áp ở bước phân tích
    fwd_return_4h = Column(DECIMAL(10, 4), nullable=False)
    fwd_return_24h = Column(DECIMAL(10, 4), nullable=False)
    fwd_return_72h = Column(DECIMAL(10, 4), nullable=False)
    # e2 (2026-10-27, Pan chốt): mua & giữ CÙNG khoảng, CÙNG phí với lệnh — từ
    # entry tới close nến 15m kết thúc lệnh, trừ 2 × phí. NULL khi không lệnh.
    # Dòng e1 (nếu có) không có cột này — ck_signal_outcomes_bh miễn cho e1.
    bh_return_pct = Column(DECIMAL(10, 4), nullable=True)
    evaluated_ts = Column(Float(precision=53), nullable=False)


class SignalCorrection(Base):
    """Ghi nhận một dòng signal_log sai — thêm dòng, không sửa dòng gốc."""

    __tablename__ = "signal_corrections"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    signal_id = Column(BigInteger, ForeignKey("signal_log.id"), nullable=False)
    reason = Column(Text, nullable=False)
    created_ts = Column(Float(precision=53), nullable=False)


class LedgerDay(Base):
    """
    Hash ngày của sổ (MVP_DESIGN §3.5): file JSON chuẩn hóa của MỘT ngày (gom
    dòng theo thời điểm GHI, created_ts/evaluated_ts) chứa prev_hash của ngày
    trước; day_hash = sha256(file). Sửa một ngày cũ làm vỡ mọi ngày sau.
    """

    __tablename__ = "ledger_days"

    day = Column(Date, primary_key=True)  # ngày UTC
    day_hash = Column(String(64), nullable=False, unique=True)
    prev_hash = Column(String(64), nullable=False)
    n_signal_log = Column(Integer, nullable=False)
    n_advisories = Column(Integer, nullable=False)
    n_signal_outcomes = Column(Integer, nullable=False)
    n_signal_corrections = Column(Integer, nullable=False)
    created_ts = Column(Float(precision=53), nullable=False)


APPEND_ONLY_TABLES = (
    SignalLog.__table__,
    Advisory.__table__,
    SignalOutcome.__table__,
    SignalCorrection.__table__,
    LedgerDay.__table__,
)
for _table in APPEND_ONLY_TABLES:
    event.listen(_table, "after_create", DDL(APPEND_ONLY_FUNCTION_SQL))
    for _sql in append_only_trigger_sql(_table.name):
        event.listen(_table, "after_create", DDL(_sql))


class BotUser(Base):
    """Người dùng bot Telegram (bảng thường, cập nhật được)."""

    __tablename__ = "bot_users"

    telegram_user_id = Column(BigInteger, primary_key=True, autoincrement=False)
    consent_at = Column(DateTime, nullable=True)  # NULL = chưa /dongy
    consent_text_sha256 = Column(String(64), nullable=True)
    subscribed = Column(Boolean, nullable=False)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class BotFeedback(Base):
    """
    Góp ý người dùng gửi bằng /gopy (B, Pan chọn 2026-11-21). Bot ghi dòng
    TRƯỚC, vòng đẩy tin chuyển sang bot cảnh báo SAU (forwarded_at) → bot cảnh
    báo lỗi thì góp ý không mất, vòng sau gửi lại. Tin chuyển cho Pan chỉ có
    id góp ý + nội dung, KHÔNG có telegram_user_id.

    ON DELETE CASCADE: người dùng xin xóa dữ liệu (điều 8) → DELETE dòng
    bot_users là xóa luôn góp ý của họ, không sót bảng phụ.
    """

    __tablename__ = "bot_feedback"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    telegram_user_id = Column(
        BigInteger,
        ForeignKey("bot_users.telegram_user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    text = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False)  # naive UTC
    forwarded_at = Column(DateTime, nullable=True)  # NULL = chưa chuyển cho Pan


class BotCommandLog(Base):
    """
    Đếm lượt dùng lệnh (D, Pan chọn 2026-11-21): tên lệnh + thời điểm + mã
    người dùng ĐÃ BĂM (HMAC-SHA256 với khóa bí mật BOT_USAGE_HASH_KEY, Pan
    duyệt 2026-11-21) — không nội dung. Đếm được số người hoạt động
    (COUNT DISTINCT user_hash) mà người đọc bảng không thấy telegram_user_id.

    Vì sao HMAC chứ không sha256 trần: id Telegram chỉ ~10 chữ số → thử hết
    10^10 giá trị trong vài phút là đảo ngược được sha256(id). Có khóa thì
    không thử được nếu không có khóa. Đây là BÍ DANH HÓA (pseudonymization),
    không phải ẩn danh: ai có khóa + id vẫn nối được — dùng đúng điều đó để
    xóa theo yêu cầu (bot.logic.usage_user_hash).
    """

    __tablename__ = "bot_command_log"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    command = Column(String(20), nullable=False)
    user_hash = Column(String(64), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False)  # naive UTC


class BotPushCursor(Base):
    """
    Mốc đẩy tin của bot (MVP_DESIGN §3.6): id advisories lớn nhất đã xử lý.
    Một dòng mỗi luồng đẩy (name, vd "advisories"); bảng thường, cập nhật được.
    Lưu trong DB (không phải biến trong RAM) để bot khởi động lại không gửi
    lại toàn bộ lịch sử và không bỏ sót tin giữa hai lần chạy.
    """

    __tablename__ = "bot_push_cursor"

    name = Column(String(50), primary_key=True)
    last_advisory_id = Column(BigInteger, nullable=False)
    updated_at = Column(DateTime, nullable=False)  # naive UTC


# Tên dòng nhịp của vòng đẩy tin — bot ghi, dag_monitor đọc. Để ở đây vì cả
# hai đều import models (Airflow không import được bot/: kéo python-telegram-bot).
BOT_HEARTBEAT_PUSH = "push"
# Nhịp của vòng trader testnet (trader/run.py, B9); cùng bảng, dòng riêng.
BOT_HEARTBEAT_TRADER = "trader"


class BotHeartbeat(Base):
    """
    Nhịp sống của bot (2026-10-27): vòng đẩy tin ghi mỗi 60 s, dag_monitor báo
    đỏ khi nhịp cũ (bot chết / không tới được DB), vòng lỗi liên tục, hoặc có tin
    gửi lỗi gần đây. Bot chạy ngoài Airflow nên on_failure_callback không phủ.
    Bảng thường, cập nhật được; một dòng mỗi luồng (name).
    """

    __tablename__ = "bot_heartbeat"

    name = Column(String(50), primary_key=True)
    started_at = Column(DateTime, nullable=False)  # naive UTC, tiến trình bot khởi động
    beat_at = Column(DateTime, nullable=False)  # vòng gần nhất, kể cả vòng lỗi
    last_ok_at = Column(DateTime, nullable=True)  # vòng gần nhất chạy hết không lỗi
    # CHỈ tên lớp exception: message của lỗi DB có thể chứa SQL/tham số
    last_error = Column(String(100), nullable=True)
    failed_sends = Column(BigInteger, nullable=False)  # cộng dồn, không tính chặn bot
    last_failed_at = Column(DateTime, nullable=True)


class MonitorState(Base):
    """Trạng thái gần nhất của từng check giám sát — chỉ cảnh báo khi ĐỔI trạng thái."""

    __tablename__ = "monitor_state"

    check_name = Column(String(50), primary_key=True)
    ok = Column(Boolean, nullable=False)
    detail = Column(Text, nullable=False)
    since = Column(
        DateTime, nullable=False
    )  # naive UTC, lúc chuyển sang trạng thái này
    checked_at = Column(DateTime, nullable=False)


class TelegramChannelState(Base):
    """
    Mốc + trạng thái từng kênh của telegram_realtime_sync (2026-11-21,
    D-2026-11-20d). Kênh lỗi chỉ báo khi ĐỔI trạng thái (như monitor_state),
    một kênh hỏng không làm DAG đỏ mỗi 15 phút.

    baseline_msg_id: id tin MỚI NHẤT lúc kênh được thêm (0 = kênh chưa có tin;
    NULL = chưa lấy được mốc). Watermark = max(MAX(id) trong telegram_messages,
    baseline_msg_id) — mốc phải nằm ở đây vì tin mới nhất có thể không có text
    (ảnh, sticker) nên không vào telegram_messages được.
    """

    __tablename__ = "telegram_channel_state"

    channel_name = Column(String(100), primary_key=True)
    baseline_msg_id = Column(BigInteger, nullable=True)
    baseline_at = Column(DateTime, nullable=True)  # naive UTC
    ok = Column(Boolean, nullable=False)
    detail = Column(Text, nullable=False)
    since = Column(
        DateTime, nullable=False
    )  # naive UTC, lúc chuyển sang trạng thái này
    checked_at = Column(DateTime, nullable=False)


# ==========================================
# 5. TRADER TESTNET (B9) — Binance USDⓈ-M Futures DEMO, tiền ảo
# ==========================================
# Mục tiêu: chứng minh tín hiệu được thực thi ĐÚNG LUẬT đã viết trước, không
# chứng minh lợi nhuận. Bằng chứng nằm ở 2 bảng APPEND-ONLY (trigger như sổ tín
# hiệu): testnet_events (mọi bước, kèm đầu vào đầy đủ để chạy lại
# trader.rules.decide) và testnet_balance_snapshots. testnet_trades là bảng
# TRẠNG THÁI (sửa được) cho đối soát tra nhanh — dựng lại được từ events, không
# phải bằng chứng. Key API lưu ĐÃ MÃ HOÁ (Fernet), không bao giờ ở dạng rõ.

TESTNET_TRADE_STATUSES = (
    "skipped",  # luật bỏ qua (decision = skip)
    "opening",  # đã ghi trước khi gửi entry (bot chết giữa chừng → phục hồi)
    "open",
    "open_no_tp",
    "naked",  # entry khớp, SL lỗi, đóng khẩn cấp cũng lỗi → báo ĐỎ
    "closed",
    # quyết định vào lệnh nhưng entry KHÔNG khớp sau cửa sổ thử lại (vd sàn lỗi
    # kéo dài); bỏ, không vào muộn với giá/SL cũ. Phiếu kiểm chấm trượt.
    "aborted",
)
TESTNET_EXIT_REASONS = ("tp", "sl", "het_han", "khan_cap_sl_loi", "dong_tay")


class TraderWallet(Base):
    __tablename__ = "testnet_wallets"
    __table_args__ = (
        # Trang công khai chỉ hiện MỘT ví (D1): tối đa 1 dòng is_public.
        Index(
            "uq_testnet_wallets_one_public",
            "is_public",
            unique=True,
            postgresql_where=sa_text("is_public"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(40), nullable=False, unique=True)
    api_key_enc = Column(Text, nullable=False)  # Fernet token
    private_key_enc = Column(Text, nullable=False)  # Fernet token của PEM Ed25519
    key_tail = Column(String(8), nullable=False)  # 4 ký tự cuối, để hiển thị
    is_public = Column(Boolean, nullable=False)
    autotrade = Column(Boolean, nullable=False)
    disabled_reason = Column(Text, nullable=True)  # tự tắt (vd NAKED) thì ghi lý do
    created_at = Column(DateTime, nullable=False)  # naive UTC


class TraderTrade(Base):
    __tablename__ = "testnet_trades"
    __table_args__ = (
        # Một tín hiệu chỉ được quyết MỘT lần trên một ví (chống vào lệnh trùng).
        UniqueConstraint(
            "wallet_id", "signal_id", name="uq_testnet_trades_wallet_signal"
        ),
        CheckConstraint(
            "decision IN ('enter', 'skip')", name="ck_testnet_trades_decision"
        ),
        CheckConstraint(
            "status IN (" + ", ".join(f"'{x}'" for x in TESTNET_TRADE_STATUSES) + ")",
            name="ck_testnet_trades_status",
        ),
        CheckConstraint(
            "(decision = 'skip' AND status = 'skipped' AND skip_reason IS NOT NULL)"
            " OR (decision = 'enter' AND status <> 'skipped' AND skip_reason IS NULL)",
            name="ck_testnet_trades_skip",
        ),
        CheckConstraint(
            "exit_reason IS NULL OR exit_reason IN ("
            + ", ".join(f"'{x}'" for x in TESTNET_EXIT_REASONS)
            + ")",
            name="ck_testnet_trades_exit_reason",
        ),
        CheckConstraint(
            "(status = 'closed') = (exit_reason IS NOT NULL AND closed_at IS NOT NULL)",
            name="ck_testnet_trades_closed",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    wallet_id = Column(Integer, ForeignKey("testnet_wallets.id"), nullable=False)
    signal_id = Column(BigInteger, ForeignKey("signal_log.id"), nullable=False)
    trader_version = Column(String(10), nullable=False)
    symbol = Column(String(20), nullable=False)
    decision = Column(String(8), nullable=False)
    skip_reason = Column(String(20), nullable=True)
    status = Column(String(16), nullable=False)
    side = Column(String(4), nullable=True)  # BUY | SELL (entry)
    qty = Column(DECIMAL(28, 12), nullable=True)
    sl_trigger = Column(DECIMAL(28, 12), nullable=True)
    tp_trigger = Column(DECIMAL(28, 12), nullable=True)
    entry_avg_price = Column(DECIMAL(28, 12), nullable=True)
    opened_at = Column(DateTime, nullable=True)  # naive UTC, lúc entry khớp
    exit_reason = Column(String(20), nullable=True)
    exit_avg_price = Column(DECIMAL(28, 12), nullable=True)
    closed_at = Column(DateTime, nullable=True)
    created_ts = Column(Float(precision=53), nullable=False)  # time.time()
    updated_ts = Column(Float(precision=53), nullable=False)


class TraderEvent(Base):
    """Nhật ký mọi bước (append-only). kind vd: decision, leverage_set,
    entry_sent, entry_filled, sl_placed, sl_error, emergency_closed,
    reconcile_closed, orphan_canceled… data = JSON chuỗi (Decimal → str)."""

    __tablename__ = "testnet_events"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    wallet_id = Column(Integer, ForeignKey("testnet_wallets.id"), nullable=False)
    signal_id = Column(BigInteger, ForeignKey("signal_log.id"), nullable=True)
    trader_version = Column(String(10), nullable=False)
    kind = Column(String(40), nullable=False)
    ts = Column(Float(precision=53), nullable=False)  # time.time() lúc xảy ra
    data = Column(JSONB, nullable=False)


class TraderBalanceSnapshot(Base):
    __tablename__ = "testnet_balance_snapshots"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    wallet_id = Column(Integer, ForeignKey("testnet_wallets.id"), nullable=False)
    ts = Column(Float(precision=53), nullable=False)
    wallet_balance = Column(DECIMAL(28, 12), nullable=False)
    available_balance = Column(DECIMAL(28, 12), nullable=False)
    unrealized_pnl = Column(DECIMAL(28, 12), nullable=False)


TESTNET_APPEND_ONLY_TABLES = (
    TraderEvent.__table__,
    TraderBalanceSnapshot.__table__,
)
for _table in TESTNET_APPEND_ONLY_TABLES:
    event.listen(_table, "after_create", DDL(APPEND_ONLY_FUNCTION_SQL))
    for _sql in append_only_trigger_sql(_table.name):
        event.listen(_table, "after_create", DDL(_sql))
