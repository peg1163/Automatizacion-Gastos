from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

CATEGORIES = (
    "Alimentacion",
    "Transporte",
    "Salud",
    "Hogar",
    "Compras",
    "Educacion",
    "Servicios",
    "Trabajo",
    "Entretenimiento",
    "Otros",
)

MOVEMENT_TYPES = (
    "Consumo",
    "Ingreso",
)


def _clean_optional_string(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _coerce_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass(slots=True)
class IncomingTelegramMessage:
    update_id: int
    chat_id: int
    message_id: int
    sender_id: int | None
    sender_username: str | None
    sender_full_name: str | None
    text: str | None
    attachment_kind: str | None
    attachment_file_id: str | None
    attachment_unique_id: str | None
    telegram_date: datetime | None

    @property
    def has_supported_attachment(self) -> bool:
        return self.attachment_kind in {"photo", "image_document", "pdf_document"}

    @property
    def is_unsupported_document(self) -> bool:
        return self.attachment_kind == "unsupported_document"


@dataclass(slots=True)
class PendingReceipt:
    chat_id: int
    message_id: int
    sender_id: int | None
    sender_username: str | None
    sender_full_name: str | None
    file_id: str
    file_unique_id: str | None
    attachment_kind: str
    created_at: str
    selected_account_id: str | None = None
    selected_account_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PendingReceipt":
        return cls(
            chat_id=int(payload["chat_id"]),
            message_id=int(payload["message_id"]),
            sender_id=(
                int(payload["sender_id"])
                if payload.get("sender_id") not in (None, "")
                else None
            ),
            sender_username=_clean_optional_string(payload.get("sender_username")),
            sender_full_name=_clean_optional_string(payload.get("sender_full_name")),
            file_id=str(payload["file_id"]),
            file_unique_id=_clean_optional_string(payload.get("file_unique_id")),
            attachment_kind=str(payload.get("attachment_kind", "photo")),
            created_at=str(payload["created_at"]),
            selected_account_id=_clean_optional_string(payload.get("selected_account_id")),
            selected_account_name=_clean_optional_string(
                payload.get("selected_account_name")
            ),
        )


@dataclass(slots=True)
class DownloadedTelegramFile:
    content: bytes
    extension: str
    telegram_file_path: str


@dataclass(slots=True)
class UserTextMetadata:
    raw_text: str
    payment_method: str
    user_description: str
    account_id: str | None = None
    account_name: str | None = None


@dataclass(slots=True)
class ParsedExpense:
    fecha_consumo: str | None
    comercio: str | None
    monto: float | None
    moneda: str | None
    tipo_comprobante: str | None
    numero_comprobante: str | None
    categoria: str
    tipo_movimiento: str
    confianza_extraccion: float
    requiere_revision: bool

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ParsedExpense":
        categoria = _clean_optional_string(payload.get("categoria")) or "Otros"
        if categoria not in CATEGORIES:
            categoria = "Otros"

        tipo_movimiento = (
            _clean_optional_string(payload.get("tipo_movimiento")) or "Consumo"
        )
        if tipo_movimiento not in MOVEMENT_TYPES:
            tipo_movimiento = "Consumo"

        confianza = _coerce_float(payload.get("confianza_extraccion"))
        if confianza is None:
            confianza = 0.0
        confianza = max(0.0, min(confianza, 1.0))

        return cls(
            fecha_consumo=_clean_optional_string(payload.get("fecha_consumo")),
            comercio=_clean_optional_string(payload.get("comercio")),
            monto=_coerce_float(payload.get("monto")),
            moneda=_clean_optional_string(payload.get("moneda")),
            tipo_comprobante=_clean_optional_string(payload.get("tipo_comprobante")),
            numero_comprobante=_clean_optional_string(
                payload.get("numero_comprobante")
            ),
            categoria=categoria,
            tipo_movimiento=tipo_movimiento,
            confianza_extraccion=confianza,
            requiere_revision=bool(payload.get("requiere_revision", False)),
        )


@dataclass(slots=True)
class ReceiptSubmission:
    source_message: IncomingTelegramMessage
    user_text: str
    selected_account_id: str | None = None
    selected_account_name: str | None = None


@dataclass(slots=True)
class PendingExpenseConfirmation:
    chat_id: int
    sender_id: int | None
    source_message_id: int
    summary_message: str
    expense_payload: dict[str, Any]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PendingExpenseConfirmation":
        return cls(
            chat_id=int(payload["chat_id"]),
            sender_id=(
                int(payload["sender_id"])
                if payload.get("sender_id") not in (None, "")
                else None
            ),
            source_message_id=int(payload["source_message_id"]),
            summary_message=str(payload.get("summary_message", "")),
            expense_payload=dict(payload.get("expense_payload") or {}),
            created_at=str(payload["created_at"]),
        )


def to_relative_path(value: Path, project_root: Path) -> str:
    try:
        return str(value.relative_to(project_root))
    except ValueError:
        return str(value)
