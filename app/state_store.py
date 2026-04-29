from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.models import PendingExpenseConfirmation, PendingReceipt


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class TelegramStateStore:
    def __init__(self, state_file: Path, duplicate_cache_size: int = 5000) -> None:
        self.state_file = state_file
        self.duplicate_cache_size = duplicate_cache_size
        self._lock = threading.RLock()
        self._ensure_state_file()

    def _default_state(self) -> dict[str, Any]:
        return {
            "last_update_id": None,
            "processed_messages": {},
            "pending_receipts": {},
            "selected_accounts": {},
            "pending_confirmations": {},
        }

    def _ensure_state_file(self) -> None:
        if self.state_file.exists():
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self._write_state(self._default_state())

    def _read_state(self) -> dict[str, Any]:
        with self._lock:
            try:
                with self.state_file.open("r", encoding="utf-8") as handle:
                    return json.load(handle)
            except (FileNotFoundError, json.JSONDecodeError):
                state = self._default_state()
                self._write_state(state)
                return state

    def _write_state(self, state: dict[str, Any]) -> None:
        temp_file = self.state_file.with_suffix(".tmp")
        with temp_file.open("w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=True, indent=2)
        temp_file.replace(self.state_file)

    @staticmethod
    def _message_key(chat_id: int, message_id: int) -> str:
        return f"{chat_id}:{message_id}"

    @staticmethod
    def _pending_key(chat_id: int, sender_id: int | None) -> str:
        sender_token = str(sender_id) if sender_id is not None else "unknown"
        return f"{chat_id}:{sender_token}"

    def get_last_update_id(self) -> int | None:
        state = self._read_state()
        value = state.get("last_update_id")
        return int(value) if value is not None else None

    def set_last_update_id(self, update_id: int) -> None:
        with self._lock:
            state = self._read_state()
            state["last_update_id"] = update_id
            self._write_state(state)

    def is_processed(self, chat_id: int, message_id: int) -> bool:
        state = self._read_state()
        key = self._message_key(chat_id, message_id)
        return key in state.get("processed_messages", {})

    def mark_processed(self, chat_id: int, message_id: int) -> None:
        with self._lock:
            state = self._read_state()
            processed_messages: dict[str, str] = state.setdefault(
                "processed_messages", {}
            )
            processed_messages[self._message_key(chat_id, message_id)] = _utc_now_iso()

            while len(processed_messages) > self.duplicate_cache_size:
                oldest_key = next(iter(processed_messages))
                processed_messages.pop(oldest_key, None)

            self._write_state(state)

    def set_pending_receipt(self, pending_receipt: PendingReceipt) -> None:
        with self._lock:
            state = self._read_state()
            pending_receipts: dict[str, Any] = state.setdefault("pending_receipts", {})
            pending_receipts[
                self._pending_key(pending_receipt.chat_id, pending_receipt.sender_id)
            ] = pending_receipt.to_dict()
            self._write_state(state)

    def get_pending_receipt(
        self, chat_id: int, sender_id: int | None
    ) -> PendingReceipt | None:
        state = self._read_state()
        pending_receipts = state.get("pending_receipts", {})
        pending = pending_receipts.get(self._pending_key(chat_id, sender_id))
        if not pending and sender_id is not None:
            pending = pending_receipts.get(self._pending_key(chat_id, None))
        if not pending:
            pending = pending_receipts.get(str(chat_id))
        if not pending:
            return None
        return PendingReceipt.from_dict(pending)

    def clear_pending_receipt(self, chat_id: int, sender_id: int | None) -> None:
        with self._lock:
            state = self._read_state()
            pending_receipts: dict[str, Any] = state.setdefault("pending_receipts", {})
            pending_receipts.pop(self._pending_key(chat_id, sender_id), None)
            if sender_id is not None:
                pending_receipts.pop(self._pending_key(chat_id, None), None)
            pending_receipts.pop(str(chat_id), None)
            self._write_state(state)

    def set_pending_confirmation(
        self, confirmation: PendingExpenseConfirmation
    ) -> None:
        with self._lock:
            state = self._read_state()
            confirmations: dict[str, Any] = state.setdefault("pending_confirmations", {})
            confirmations[self._pending_key(confirmation.chat_id, confirmation.sender_id)] = (
                confirmation.to_dict()
            )
            self._write_state(state)

    def get_pending_confirmation(
        self,
        chat_id: int,
        sender_id: int | None,
    ) -> PendingExpenseConfirmation | None:
        state = self._read_state()
        confirmations = state.get("pending_confirmations", {})
        confirmation = confirmations.get(self._pending_key(chat_id, sender_id))
        if not confirmation and sender_id is not None:
            confirmation = confirmations.get(self._pending_key(chat_id, None))
        if not confirmation:
            return None
        return PendingExpenseConfirmation.from_dict(confirmation)

    def clear_pending_confirmation(self, chat_id: int, sender_id: int | None) -> None:
        with self._lock:
            state = self._read_state()
            confirmations: dict[str, Any] = state.setdefault("pending_confirmations", {})
            confirmations.pop(self._pending_key(chat_id, sender_id), None)
            if sender_id is not None:
                confirmations.pop(self._pending_key(chat_id, None), None)
            self._write_state(state)

    def set_selected_account(
        self,
        chat_id: int,
        sender_id: int | None,
        account_id: str,
        account_name: str,
    ) -> None:
        with self._lock:
            state = self._read_state()
            selected_accounts: dict[str, Any] = state.setdefault("selected_accounts", {})
            selected_accounts[self._pending_key(chat_id, sender_id)] = {
                "account_id": account_id,
                "account_name": account_name,
                "updated_at": _utc_now_iso(),
            }
            self._write_state(state)

    def get_selected_account(
        self,
        chat_id: int,
        sender_id: int | None,
    ) -> tuple[str, str] | None:
        state = self._read_state()
        selected_accounts = state.get("selected_accounts", {})
        selected = selected_accounts.get(self._pending_key(chat_id, sender_id))
        if not selected and sender_id is not None:
            selected = selected_accounts.get(self._pending_key(chat_id, None))
        if not selected:
            return None

        account_id = str(selected.get("account_id") or "").strip()
        account_name = str(selected.get("account_name") or "").strip()
        if not account_id or not account_name:
            return None
        return account_id, account_name
