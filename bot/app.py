"""
bot/app.py

Bot Telegram cho closed beta (docs/MVP_DESIGN.md §3.6; D1, M4 Pan duyệt
2026-10-26). python-telegram-bot 21.x, long polling — KHÔNG webhook, không mở
cổng inbound.

Lệnh: /start (giới thiệu + điều khoản) → /dongy (ghi consent_at + sha256 điều
khoản) → /tinhieu [coin] · /theodoi · /ketqua · /cachhoatdong. Chưa đồng ý
thì không trả tín hiệu. /ketqua và /cachhoatdong công khai (Pan chốt
2026-10-27: kết quả — kể cả lỗ — ai cũng xem được TRƯỚC khi quyết định đồng ý,
không phải nộp đồng ý mới thấy). Chỉ hiển thị sổ của BOT_STRATEGY_VERSION.

Cơ chế người dùng (Pan chọn A+B+D 2026-11-21):
- A: /dongy từ chối người MỚI khi đã có MAX_BETA_USERS người từng đồng ý.
- B: /gopy <nội dung> (cần đồng ý điều khoản — điều 7 nêu việc lưu góp ý)
  → bot_feedback; vòng đẩy tin chuyển sang bot cảnh báo (bot/push.py).
- D: mọi tin nhắn → bot_command_log(tên lệnh, HMAC user id, thời điểm) ở
  handler nhóm -1, chạy TRƯỚC handler lệnh.

Lệnh trader B9 (file 19 §6, bước 5, 2026-12-04): /vi_ds · /autotrade <ví>
bat|tat [lý do] · /laiLo [ví] [YYYY-MM-DD]. CHỈ id trong TRADER_ALLOWED_TG_IDS,
CHỈ chat riêng; người khác nhận câu gợi ý như lệnh lạ. Bot không giữ key ví,
không gọi sàn: chỉ đọc/ghi bảng testnet_* (trader/stats.py, trader/store.py).

Chạy: python -m bot   (env bắt buộc: xem bot/config.py)
"""

from __future__ import annotations

import asyncio
import signal
import time
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from telegram import Bot, Update
from telegram.error import (
    BadRequest,
    Forbidden,
    InvalidToken,
    NetworkError,
    RetryAfter,
)
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bot import db, texts
from bot.config import (
    BOT_COINS,
    FEEDBACK_MAX_CHARS,
    FEEDBACK_MAX_PER_DAY,
    FEEDBACK_WINDOW,
    MAX_BETA_USERS,
    BotConfigError,
    BotSettings,
    load_settings,
)
from bot.format import (
    compute_stats,
    fit_telegram,
    format_day_stats,
    format_results,
    format_signal,
    format_summary,
    format_wallets,
)
from bot.logic import (
    ADMIN_COMMANDS,
    KNOWN_COMMANDS,
    AdminArgError,
    CoinArgError,
    FeedbackError,
    command_name,
    has_consent,
    is_trader_admin,
    may_consent,
    parse_autotrade_args,
    parse_coin_arg,
    parse_feedback,
    parse_lailo_args,
    usage_user_hash,
)
from bot.push import TransientSendError, UserBlocked, push_loop, utc_now
from data_pipeline.logger import get_logger
from trader import stats as trader_stats
from trader import store as trader_store
from trader.rules import TRADER_VERSION

logger = get_logger(__name__)

COMMANDS_HINT = (
    "Lệnh: /start · /dongy · /tinhieu [coin] · /theodoi · /ketqua · "
    "/cachhoatdong · /gopy <nội dung>"
)
ERROR_REPLY = "Có lỗi khi xử lý lệnh, đã ghi log. Bạn thử lại sau ít phút nhé."


class BotHandlers:
    """Handler giữ settings + session_factory (không dùng biến toàn cục)."""

    def __init__(self, settings: BotSettings, session_factory) -> None:
        self.settings = settings
        self.sf = session_factory
        self.consent_sha = texts.disclaimer_sha256()

    async def _reply(self, update: Update, text: str) -> None:
        await update.effective_message.reply_text(text)

    async def _consented(self, update: Update) -> bool:
        async with self.sf() as s:
            user = await db.get_user(s, update.effective_user.id)
        if has_consent(user, self.consent_sha):
            return True
        await self._reply(update, texts.NEED_CONSENT)
        return False

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        async with self.sf() as s:
            await db.ensure_user(s, update.effective_user.id, utc_now())
            await s.commit()
        await self._reply(update, texts.INTRO + "\n\n" + texts.DISCLAIMER)

    async def dongy(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = update.effective_user.id
        async with self.sf() as s:
            await db.lock_consent(s)  # đếm + ghi nguyên tử (giới hạn A)
            user = await db.get_user(s, uid)
            if user is None:
                reply = texts.NEED_START  # chưa /start → chưa được xem điều khoản
            elif not may_consent(user, await db.count_consented(s), MAX_BETA_USERS):
                reply = texts.BETA_FULL
            else:
                await db.record_consent(s, uid, self.consent_sha, utc_now())
                reply = texts.CONSENT_OK
            await s.commit()
        if reply is texts.BETA_FULL:
            logger.warning(f"[BOT] /dongy bị từ chối: đã đủ {MAX_BETA_USERS} người")
        await self._reply(update, reply)

    async def tinhieu(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._consented(update):
            return
        now = utc_now()
        version = self.settings.strategy_version
        if not context.args:
            async with self.sf() as s:
                rows = await db.latest_signals(s, BOT_COINS, version)
            await self._reply(update, format_summary(rows, now))
            return
        try:
            coin = parse_coin_arg(context.args[0])
        except CoinArgError as e:
            await self._reply(update, str(e))
            return
        async with self.sf() as s:
            found = await db.latest_signal(s, coin, version)
        if found is None:
            await self._reply(
                update, f"Chưa có tín hiệu {coin} trong sổ chiến lược {version}."
            )
            return
        sig, adv = found
        await self._reply(update, format_signal(sig, adv, now))

    async def theodoi(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._consented(update):
            return
        uid = update.effective_user.id
        async with self.sf() as s:
            user = await db.get_user(s, uid)
            new = not user.subscribed
            await db.set_subscribed(s, uid, new, utc_now())
            await s.commit()
        await self._reply(update, texts.SUBSCRIBED_ON if new else texts.SUBSCRIBED_OFF)

    async def ketqua(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        # Công khai: không gọi _consented (xem docstring module).
        version = self.settings.strategy_version
        async with self.sf() as s:
            rows = await db.outcome_rows(s, version)
        await self._reply(update, format_results(compute_stats(rows), version))

    async def cachhoatdong(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._reply(update, texts.HOW_IT_WORKS)

    async def gopy(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._consented(update):
            return
        try:
            body = parse_feedback(update.effective_message.text, FEEDBACK_MAX_CHARS)
        except FeedbackError as e:
            await self._reply(update, str(e))
            return
        uid, now = update.effective_user.id, utc_now()
        async with self.sf() as s:
            recent = await db.count_feedback_since(s, uid, now - FEEDBACK_WINDOW)
            if recent >= FEEDBACK_MAX_PER_DAY:
                reply = texts.FEEDBACK_LIMIT
            else:
                await db.add_feedback(s, uid, body, now)
                reply = texts.FEEDBACK_OK
            await s.commit()
        await self._reply(update, reply)

    # ------------------------------------------------ trader B9 (file 19 §6)
    async def _trader_admin(self, update: Update) -> bool:
        """Không phải Pan / không phải chat riêng → trả lời như lệnh lạ (không
        để lộ là có lệnh quản trị)."""
        u, c = update.effective_user, update.effective_chat
        if (
            u is not None
            and c is not None
            and is_trader_admin(u.id, c.type, self.settings.trader_admin_ids)
        ):
            return True
        logger.warning("[BOT] lệnh trader từ người/chat không được phép, đã từ chối")
        await self._reply(update, COMMANDS_HINT)
        return False

    async def vi_ds(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._trader_admin(update):
            return
        async with self.sf() as s:
            rows = await trader_stats.wallet_overview(s)
        await self._reply(update, fit_telegram(format_wallets(rows)))

    async def autotrade(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._trader_admin(update):
            return
        try:
            name, on, reason = parse_autotrade_args(context.args or [])
        except AdminArgError as e:
            await self._reply(update, str(e))
            return
        label = "bat" if on else "tat"
        async with self.sf() as s:
            try:
                msg = await trader_store.toggle_autotrade(
                    s,
                    name,
                    on,
                    reason=f"telegram /autotrade {label}"
                    + (f": {reason}" if reason else ""),
                    trader_version=TRADER_VERSION,
                )
            except LookupError as e:
                await self._reply(update, str(e))
                return
        logger.info(f"[BOT] /autotrade {name!r} {label}")
        note = (
            "Trader chỉ nhận tín hiệu có as_of từ lúc này."
            if on
            else "Vị thế đang mở KHÔNG bị đóng: chúng tự kết thúc theo SL/TP/72 giờ."
        )
        await self._reply(update, f"{msg}. {note}")

    async def lailo(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._trader_admin(update):
            return
        now_ts = time.time()
        today = datetime.fromtimestamp(now_ts, timezone.utc).date()
        try:
            name, day = parse_lailo_args(context.args or [], today)
        except AdminArgError as e:
            await self._reply(update, str(e))
            return
        async with self.sf() as s:
            try:
                ds = await trader_stats.collect_day(
                    s,
                    wallet_name=name,
                    strategy_version=self.settings.strategy_version,
                    day=day,
                    now_ts=now_ts,
                )
            except LookupError as e:
                await self._reply(update, str(e))
                return
        await self._reply(update, fit_telegram(format_day_stats(ds)))

    async def count_usage(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """
        D — nhóm -1, chạy trước mọi lệnh. Lỗi ghi (DB chết) → log ERROR có
        traceback rồi cho lệnh chạy tiếp: số đếm là số đo phụ, không được làm
        hỏng lệnh không cần DB (/cachhoatdong). Không raise ở đây vì PTB sẽ
        dừng cả update, người dùng không nhận được gì.
        """
        if update.effective_message is None or update.effective_user is None:
            return  # không có người gửi (vd bài đăng kênh) → không phải lượt dùng
        name = command_name(update.effective_message.text)
        user_hash = usage_user_hash(
            self.settings.usage_hash_key, update.effective_user.id
        )
        try:
            async with self.sf() as s:
                await db.log_command(s, name, user_hash, utc_now())
                await s.commit()
        except Exception:
            logger.exception(f"[BOT] không ghi được lượt dùng lệnh {name!r}")

    async def other(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._reply(update, COMMANDS_HINT)

    async def on_error(self, update: Optional[object], context: Any) -> None:
        # Không nuốt lỗi: log đầy đủ traceback, báo người dùng là có lỗi.
        logger.error("[BOT] handler lỗi", exc_info=context.error)
        if isinstance(update, Update) and update.effective_message is not None:
            await update.effective_message.reply_text(ERROR_REPLY)


def build_application(
    settings: BotSettings, session_factory, *, request=None, updates_request=None
) -> Application:
    """`request`/`updates_request`: thay lớp HTTP (test giả lập Telegram API)."""
    builder = ApplicationBuilder().token(settings.token)
    if request is not None:
        builder = builder.request(request)
    if updates_request is not None:
        builder = builder.get_updates_request(updates_request)
    app = builder.build()
    h = BotHandlers(settings, session_factory)
    app.add_handler(MessageHandler(filters.ALL, h.count_usage), group=-1)
    for name in KNOWN_COMMANDS + ADMIN_COMMANDS:
        app.add_handler(CommandHandler(name, getattr(h, name)))
    app.add_handler(MessageHandler(filters.ALL, h.other))
    app.add_error_handler(h.on_error)
    return app


def make_sender(app: Application):
    async def send(user_id: int, text: str) -> None:
        try:
            await app.bot.send_message(chat_id=user_id, text=text)
        except Forbidden as e:
            raise UserBlocked(str(e)) from e
        except RetryAfter as e:
            raise TransientSendError("RetryAfter", float(e.retry_after)) from e
        except BadRequest:
            # BadRequest LÀ lớp con của NetworkError trong PTB 21 → phải chặn
            # trước: lỗi vĩnh viễn (chat không tồn tại, text sai), thử lại vô ích.
            raise
        except NetworkError as e:
            # TimedOut, lỗi kết nối httpx, 5xx (PTB đổi mọi mã lạ thành NetworkError)
            cause = f"←{type(e.__cause__).__name__}" if e.__cause__ else ""
            raise TransientSendError(f"{type(e).__name__}{cause}") from e

    return send


def make_alert_bot(settings: BotSettings, *, request=None) -> Bot:
    """Bot cảnh báo: chỉ GỬI (không long-poll) → dùng chung token với Airflow."""
    if request is None:
        return Bot(settings.alert_token)
    return Bot(settings.alert_token, request=request, get_updates_request=request)


def make_forwarder(alert_bot: Bot, chat_id: int):
    async def forward(text: str) -> None:
        await alert_bot.send_message(chat_id=chat_id, text=text)

    return forward


async def initialize_or_raise(obj, token_env: str) -> None:
    """
    initialize() gọi getMe. Token sai → PTB raise InvalidToken với message
    chứa NGUYÊN token → traceback vào docker logs (luật: không in secret).
    Đổi thành lỗi chỉ nêu tên biến, cắt chuỗi nguyên nhân (from None).
    """
    try:
        await obj.initialize()
    except InvalidToken:
        raise BotConfigError(f"{token_env} bị Telegram từ chối (token sai)") from None


async def run(settings: BotSettings) -> None:
    engine = create_async_engine(settings.db_dsn, pool_pre_ping=True)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sf() as s:
            await db.check_schema(s)
        app = build_application(settings, sf)
        alert_bot = make_alert_bot(settings)
        # Token cảnh báo sai → dừng NGAY lúc khởi động, không đợi góp ý đầu tiên.
        await initialize_or_raise(alert_bot, "ALERT_BOT_TOKEN")
        await initialize_or_raise(app, "TELEGRAM_BOT_TOKEN")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        async with alert_bot, app:  # đã initialize ở trên; thoát → shutdown
            logger.info(
                f"[BOT] @{app.bot.username} chạy, sổ {settings.strategy_version}"
            )
            await app.start()
            await app.updater.start_polling()
            try:
                await push_loop(
                    sf,
                    make_sender(app),
                    strategy_version=settings.strategy_version,
                    consent_sha256=texts.disclaimer_sha256(),
                    forward=make_forwarder(alert_bot, settings.alert_chat_id),
                    stop=stop,
                )
            finally:
                await app.updater.stop()
                await app.stop()
    finally:
        await engine.dispose()


def main() -> None:
    settings = load_settings()  # thiếu env → BotConfigError trước mọi thứ khác
    asyncio.run(run(settings))
