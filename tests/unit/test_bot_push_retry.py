"""
bot/push.send_with_retry: thử lại lỗi TẠM, không thử lại lỗi vĩnh viễn.

Hàm thuần (send + sleep truyền vào) → test không cần Telegram hay DB. Phần nối
với lỗi THẬT của python-telegram-bot nằm ở tests/unit/test_bot_app.py.
"""

import pytest

from bot.push import (
    RETRY_AFTER_CAP_S,
    RETRY_DELAYS_S,
    TransientSendError,
    UserBlocked,
    send_with_retry,
)


class Script:
    """send giả: lần gọi thứ i raise outcomes[i] (None = gửi OK)."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def __call__(self, uid, text):
        self.calls += 1
        o = self.outcomes.pop(0) if self.outcomes else None
        if o is not None:
            raise o


class Sleeps:
    def __init__(self):
        self.waits = []

    async def __call__(self, s):
        self.waits.append(s)


def tmp(kind="TimedOut", retry_after=None):
    return TransientSendError(kind, retry_after)


async def test_gui_duoc_ngay_khong_thu_lai():
    send, sleep = Script(None), Sleeps()
    assert await send_with_retry(send, 1, "t", sleep=sleep) == 0
    assert send.calls == 1 and sleep.waits == []


async def test_loi_tam_mot_lan_roi_duoc():
    send, sleep = Script(tmp(), None), Sleeps()
    assert await send_with_retry(send, 1, "t", sleep=sleep) == 1
    assert send.calls == 2 and sleep.waits == [RETRY_DELAYS_S[0]]


async def test_het_luot_thi_raise_va_ghi_so_lan_thu_lai():
    send, sleep = Script(tmp(), tmp(), tmp(), None), Sleeps()
    with pytest.raises(TransientSendError) as ei:
        await send_with_retry(send, 1, "t", sleep=sleep)
    assert send.calls == len(RETRY_DELAYS_S) + 1 == 3
    assert sleep.waits == list(RETRY_DELAYS_S) == [2.0, 5.0]
    assert ei.value.retries_used == 2


@pytest.mark.parametrize("err", [UserBlocked("x"), ValueError("400 bad request")])
async def test_loi_vinh_vien_khong_thu_lai(err):
    send, sleep = Script(err, None), Sleeps()
    with pytest.raises(type(err)):
        await send_with_retry(send, 1, "t", sleep=sleep)
    assert send.calls == 1 and sleep.waits == []


async def test_retry_after_cho_dung_so_giay_telegram_doi():
    send, sleep = Script(tmp("RetryAfter", 7.0), None), Sleeps()
    assert await send_with_retry(send, 1, "t", sleep=sleep) == 1
    assert sleep.waits == [7.0]


async def test_retry_after_qua_tran_thi_bo_khong_treo_vong():
    send, sleep = Script(tmp(), tmp("RetryAfter", RETRY_AFTER_CAP_S + 1)), Sleeps()
    with pytest.raises(TransientSendError) as ei:
        await send_with_retry(send, 1, "t", sleep=sleep)
    assert send.calls == 2 and sleep.waits == [2.0]
    assert ei.value.retries_used == 1


async def test_log_chi_ghi_ten_loi(caplog):
    send = Script(TransientSendError("TimedOut"), None)
    await send_with_retry(send, 42, "t", sleep=Sleeps())
    msgs = [r.getMessage() for r in caplog.records]
    assert any("user 42 lỗi tạm (TimedOut)" in m and "lần 2/3" in m for m in msgs)
