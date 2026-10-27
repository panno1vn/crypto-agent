"""
agent/alerting.py

Kênh cảnh báo dùng chung — KHÔNG import DB/SQLAlchemy/models. Sự cố
2026-10-27: env Postgres hỏng làm mọi DAG đỏ, kể cả dag_monitor; cảnh báo lại
gửi từ trong monitor nên không ai được báo. Đường cảnh báo không được phụ
thuộc vào thứ nó báo hỏng.

- alert_config / send_alert: chuyển từ agent/monitor.py (monitor re-export).
- on_task_failure: on_failure_callback cho default_args của MỌI DAG. Airflow
  gọi khi task đỏ hẳn (hết retries), không gọi ở từng lần retry.
"""

from __future__ import annotations

import os
import re
from typing import Any, Optional

from data_pipeline.logger import get_logger

logger = get_logger(__name__)

# postgresql://user:pass@host → postgresql://user:***@host (lỗi kết nối có thể in DSN)
_DSN_SECRET = re.compile(r"(\w+://[^:/@\s]+):[^@\s]+@")
MAX_ERROR_CHARS = 300


class AlreadyAlerted(RuntimeError):
    """
    Task đỏ CÓ CHỦ ĐÍCH và đã tự báo theo cách riêng (dag_monitor: báo khi trạng
    thái ĐỔI, nhưng raise ở MỌI lượt còn check đỏ để task hiện đỏ). Callback bỏ
    qua để không gửi lại mỗi 15 phút.
    """


def alert_config(
    channel: Optional[str] = None,
) -> tuple[str, Optional[str], Optional[str]]:
    """
    ALERT_CHANNEL bắt buộc: "telegram" (ALERT_BOT_TOKEN + ALERT_CHAT_ID) hoặc
    "log" (chỉ ghi log — chọn TƯỜNG MINH khi chưa có bot, không phải default ngầm).
    Tách khỏi send_alert để agent/preflight_env kiểm được lúc khởi động, không
    đợi tới lần cảnh báo đầu tiên mới lộ cấu hình sai.
    """
    channel = channel or os.environ.get("ALERT_CHANNEL", "").strip()
    if channel == "log":
        return channel, None, None
    if channel != "telegram":
        raise RuntimeError(
            f"ALERT_CHANNEL phải là 'telegram' hoặc 'log', nhận {channel!r}"
        )
    token = os.environ.get("ALERT_BOT_TOKEN", "").strip()
    chat = os.environ.get("ALERT_CHAT_ID", "").strip()
    if not token or not chat:
        raise RuntimeError(
            "ALERT_CHANNEL=telegram cần ALERT_BOT_TOKEN và ALERT_CHAT_ID"
        )
    return channel, token, chat


def send_alert(message: str, channel: Optional[str] = None) -> None:
    channel, token, chat = alert_config(channel)
    if channel == "log":
        logger.warning(f"[ALERT] {message}")
        return
    import requests

    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat, "text": message},
        timeout=20,
    )
    r.raise_for_status()


HEARTBEAT_TIMEOUT_S = 10


def heartbeat_url() -> str:
    """
    HEARTBEAT_URL bắt buộc (healthchecks.io, Pan 2026-10-27): URL ping của
    heartbeat NGOÀI — bắt máy / Docker / Airflow chết, thứ mọi cảnh báo trong
    hệ thống chết theo. Giữ kín như token: ai có URL đều giả được "còn sống".
    """
    url = os.environ.get("HEARTBEAT_URL", "").strip()
    if not url:
        raise RuntimeError("Thiếu env HEARTBEAT_URL (URL ping healthchecks.io)")
    if not url.startswith("https://"):
        raise RuntimeError("HEARTBEAT_URL phải bắt đầu bằng https://")
    return url


def ping_heartbeat(url: Optional[str] = None) -> bool:
    """
    Báo dịch vụ ngoài "monitor còn chạy" — KHÔNG phải "mọi check xanh" (check
    đỏ đã có tin riêng). Ping lỗi → log, KHÔNG raise: không nhận ping quá
    period + grace thì dịch vụ ngoài tự báo, đó chính là tiếng báo động; raise
    ở đây chỉ thêm một tin trùng qua kênh có thể cũng đang hỏng (mạng).
    Log CHỈ tên lớp lỗi: message của requests chứa URL (bí mật).
    """
    url = url or heartbeat_url()
    import requests

    try:
        requests.get(url, timeout=HEARTBEAT_TIMEOUT_S).raise_for_status()
        return True
    except requests.RequestException as e:
        logger.warning(
            f"[HEARTBEAT] ping lỗi ({type(e).__name__}) — dịch vụ ngoài sẽ báo "
            "nếu kéo dài quá period + grace"
        )
        return False


def redact(text: str) -> str:
    return _DSN_SECRET.sub(r"\1:***@", text)


def format_task_failure(context: dict[str, Any]) -> str:
    ti = context["task_instance"]
    exc = context.get("exception")
    err = redact(f"{type(exc).__name__}: {exc}") if exc is not None else "(không có)"
    if len(err) > MAX_ERROR_CHARS:
        err = err[:MAX_ERROR_CHARS] + "…"
    return (
        "[crypto-agent] 🔴 TASK ĐỎ\n"
        f"{ti.dag_id}.{ti.task_id} · {context.get('run_id')} · "
        f"lần thử {ti.try_number}\n{err}"
    )


def on_task_failure(context: dict[str, Any]) -> None:
    """
    Không raise: lỗi trong callback Airflow chỉ ghi log, nên tự ghi đầy đủ
    traceback (vd ALERT_CHANNEL sai — preflight_env bắt được trước).
    """
    if isinstance(context.get("exception"), AlreadyAlerted):
        logger.info("[ALERT] task đỏ có chủ đích, đã báo theo trạng thái — bỏ qua")
        return
    try:
        send_alert(format_task_failure(context))
    except Exception:
        logger.error("[ALERT] không gửi được cảnh báo task đỏ", exc_info=True)
