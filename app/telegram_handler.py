from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from app.models import DownloadedTelegramFile, IncomingTelegramMessage

LOGGER = logging.getLogger(__name__)


class TelegramApiError(Exception):
    """Error al comunicarse con Telegram."""


class TelegramHandler:
    SUPPORTED_DOCUMENT_MIME_TYPES = {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/webp",
    }

    def __init__(self, bot_token: str, poll_timeout_seconds: int = 30) -> None:
        self.bot_token = bot_token
        self.poll_timeout_seconds = poll_timeout_seconds
        self.base_url = f"https://api.telegram.org/bot{bot_token}"
        self.file_base_url = f"https://api.telegram.org/file/bot{bot_token}"
        self.session = requests.Session()

    def fetch_updates(self, offset: int | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "timeout": self.poll_timeout_seconds,
            "allowed_updates": '["message"]',
        }
        if offset is not None:
            params["offset"] = offset

        response = self.session.get(
            f"{self.base_url}/getUpdates",
            params=params,
            timeout=self.poll_timeout_seconds + 10,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            raise TelegramApiError(f"Telegram getUpdates fallo: {payload}")
        return payload.get("result", [])

    def parse_update(self, update: dict[str, Any]) -> IncomingTelegramMessage | None:
        message = update.get("message")
        if not message:
            return None

        sender_user = message.get("from")
        sender_chat = message.get("sender_chat")
        photos = message.get("photo") or []
        largest_photo = photos[-1] if photos else None
        document = message.get("document")
        telegram_date = message.get("date")

        attachment_kind: str | None = None
        attachment_file_id: str | None = None
        attachment_unique_id: str | None = None

        if largest_photo:
            attachment_kind = "photo"
            attachment_file_id = largest_photo.get("file_id")
            attachment_unique_id = largest_photo.get("file_unique_id")
        elif document:
            mime_type = (document.get("mime_type") or "").lower()
            attachment_file_id = document.get("file_id")
            attachment_unique_id = document.get("file_unique_id")
            if mime_type in {"image/jpeg", "image/png", "image/webp"}:
                attachment_kind = "image_document"
            elif mime_type == "application/pdf":
                attachment_kind = "pdf_document"
            else:
                attachment_kind = "unsupported_document"

        sender_id: int | None = None
        sender_username: str | None = None
        sender_full_name: str | None = None

        if sender_user:
            sender_id = int(sender_user["id"])
            sender_username = sender_user.get("username")
            full_name_parts = [
                (sender_user.get("first_name") or "").strip(),
                (sender_user.get("last_name") or "").strip(),
            ]
            sender_full_name = " ".join(part for part in full_name_parts if part) or None
        elif sender_chat:
            sender_id = int(sender_chat["id"])
            sender_username = sender_chat.get("username")
            sender_full_name = (sender_chat.get("title") or "").strip() or None

        return IncomingTelegramMessage(
            update_id=int(update["update_id"]),
            chat_id=int(message["chat"]["id"]),
            message_id=int(message["message_id"]),
            sender_id=sender_id,
            sender_username=sender_username,
            sender_full_name=sender_full_name,
            text=(message.get("caption") or message.get("text") or "").strip() or None,
            attachment_kind=attachment_kind,
            attachment_file_id=attachment_file_id,
            attachment_unique_id=attachment_unique_id,
            telegram_date=(
                datetime.fromtimestamp(telegram_date, tz=timezone.utc)
                if telegram_date is not None
                else None
            ),
        )

    def download_file(self, file_id: str) -> DownloadedTelegramFile:
        metadata_response = self.session.get(
            f"{self.base_url}/getFile",
            params={"file_id": file_id},
            timeout=30,
        )
        metadata_response.raise_for_status()
        metadata_payload = metadata_response.json()
        if not metadata_payload.get("ok"):
            raise TelegramApiError(f"Telegram getFile fallo: {metadata_payload}")

        file_path = metadata_payload["result"]["file_path"]
        extension = Path(file_path).suffix.lower() or ".jpg"

        file_response = self.session.get(
            f"{self.file_base_url}/{file_path}",
            timeout=60,
        )
        file_response.raise_for_status()

        LOGGER.info(
            "Imagen descargada desde Telegram",
            extra={"telegram_file_path": file_path},
        )
        return DownloadedTelegramFile(
            content=file_response.content,
            extension=extension,
            telegram_file_path=file_path,
        )

    def send_message(
        self,
        chat_id: int,
        text: str,
        reply_to_message_id: int | None = None,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
        }
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        response = self.session.post(
            f"{self.base_url}/sendMessage",
            json=payload,
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise TelegramApiError(f"Telegram sendMessage fallo: {result}")
