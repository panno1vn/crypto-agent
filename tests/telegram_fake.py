"""
Telegram Bot API giả lập ở BIÊN MẠNG (lớp HTTP của python-telegram-bot).

Luật repo: không mock, trừ phụ thuộc cần network/credential. Ở đây chỉ thay
lớp gửi HTTP (telegram.request.BaseRequest); Bot, Application, handler,
serialize/parse JSON đều là code thật của thư viện.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from telegram.request import BaseRequest, RequestData

BOT_USER = {"id": 999, "is_bot": True, "first_name": "Test", "username": "test_bot"}


class FakeTelegram(BaseRequest):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.forbidden_chats: set[int] = set()
        self.broken_chats: set[int] = set()
        self.delivered: list[tuple[int, str]] = []
        self._next_id = 1

    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    def sent(self) -> list[tuple[int, str]]:
        """Tin gửi THÀNH CÔNG (chat, text), theo thứ tự."""
        return list(self.delivered)

    async def do_request(
        self,
        url: str,
        method: str,
        request_data: Optional[RequestData] = None,
        read_timeout: Any = None,
        write_timeout: Any = None,
        connect_timeout: Any = None,
        pool_timeout: Any = None,
    ) -> tuple[int, bytes]:
        api = url.rsplit("/", 1)[-1]
        params = dict(request_data.parameters) if request_data else {}
        self.calls.append((api, params))
        if api == "getMe":
            return self._ok(BOT_USER)
        if api == "sendMessage":
            chat = int(params["chat_id"])
            if chat in self.forbidden_chats:
                return self._err(403, "Forbidden: bot was blocked by the user")
            if chat in self.broken_chats:
                return self._err(400, "Bad Request: chat not found")
            self._next_id += 1
            self.delivered.append((chat, params["text"]))
            return self._ok(
                {
                    "message_id": self._next_id,
                    "date": 0,
                    "chat": {"id": chat, "type": "private"},
                    "text": params["text"],
                }
            )
        if api == "getUpdates":
            return self._ok([])
        return self._ok(True)

    @staticmethod
    def _ok(result: Any) -> tuple[int, bytes]:
        return 200, json.dumps({"ok": True, "result": result}).encode()

    @staticmethod
    def _err(code: int, desc: str) -> tuple[int, bytes]:
        body = {"ok": False, "error_code": code, "description": desc}
        return code, json.dumps(body).encode()


def command_update(update_id: int, user_id: int, text: str) -> dict[str, Any]:
    """JSON một Update tin nhắn riêng (dạng Telegram gửi qua getUpdates)."""
    msg: dict[str, Any] = {
        "message_id": update_id,
        "date": 0,
        "chat": {"id": user_id, "type": "private"},
        "from": {"id": user_id, "is_bot": False, "first_name": "U"},
        "text": text,
    }
    if text.startswith("/"):
        cmd_len = len(text.split()[0])
        msg["entities"] = [{"type": "bot_command", "offset": 0, "length": cmd_len}]
    return {"update_id": update_id, "message": msg}
