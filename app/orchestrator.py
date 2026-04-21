from __future__ import annotations

import logging
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from app.config import AppConfig
from app.file_storage import FileStorage
from app.models import (
    ExpenseRecord,
    IncomingTelegramMessage,
    ParsedExpense,
    PendingReceipt,
    ReceiptSubmission,
    UserTextMetadata,
    to_relative_path,
)
from app.openai_parser import OpenAIExpenseParser, OpenAIResponseError
from app.sheets_writer import GoogleSheetsWriteError, GoogleSheetsWriter
from app.state_store import TelegramStateStore
from app.telegram_handler import TelegramApiError, TelegramHandler

LOGGER = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class PaymentRule:
    payment_method: str
    keywords: tuple[str, ...]

    def matches(self, normalized_text: str) -> bool:
        return all(keyword in normalized_text for keyword in self.keywords)


PAYMENT_RULES = (
    PaymentRule(payment_method="Yape", keywords=("yape",)),
    PaymentRule(payment_method="Plin", keywords=("plin",)),
    PaymentRule(payment_method="Efectivo", keywords=("efectivo",)),
    PaymentRule(payment_method="Tarjeta BCP", keywords=("bcp", "visa")),
    PaymentRule(payment_method="Tarjeta BCP", keywords=("bcp", "tarjeta")),
    PaymentRule(payment_method="Tarjeta BBVA", keywords=("bbva",)),
    PaymentRule(payment_method="Tarjeta Interbank", keywords=("interbank",)),
)


class ExpenseOrchestrator:
    def __init__(
        self,
        config: AppConfig,
        telegram_handler: TelegramHandler,
        file_storage: FileStorage,
        openai_parser: OpenAIExpenseParser,
        sheets_writer: GoogleSheetsWriter,
        state_store: TelegramStateStore,
    ) -> None:
        self.config = config
        self.telegram_handler = telegram_handler
        self.file_storage = file_storage
        self.openai_parser = openai_parser
        self.sheets_writer = sheets_writer
        self.state_store = state_store

    def run_forever(self) -> None:
        self.sheets_writer.ensure_headers()
        offset = self._initial_offset()

        LOGGER.info("Aplicacion iniciada", extra={"offset_inicial": offset})

        while True:
            try:
                updates = self.telegram_handler.fetch_updates(offset=offset)
                for update in updates:
                    update_id = int(update["update_id"])
                    try:
                        self._handle_update(update)
                    except Exception:  # noqa: BLE001
                        LOGGER.exception(
                            "Fallo procesando update de Telegram",
                            extra={"update_id": update_id},
                        )
                    finally:
                        self.state_store.set_last_update_id(update_id)
                        offset = update_id + 1
            except Exception:  # noqa: BLE001
                LOGGER.exception("Fallo el ciclo de polling")
                time.sleep(5)

    def _handle_update(self, update: dict) -> None:
        incoming_message = self.telegram_handler.parse_update(update)
        if incoming_message is None:
            LOGGER.info("Update ignorado sin mensaje soportado")
            return

        if incoming_message.has_supported_attachment:
            self._handle_attachment_message(incoming_message)
            return

        if incoming_message.is_unsupported_document:
            self._safe_reply(
                incoming_message.chat_id,
                "Ese voucher no esta en un formato soportado. Enviame una foto, una imagen como documento, un PDF o escribe el gasto manualmente.",
                reply_to_message_id=incoming_message.message_id,
            )
            LOGGER.warning(
                "Documento no soportado recibido",
                extra={
                    "chat_id": incoming_message.chat_id,
                    "message_id": incoming_message.message_id,
                },
            )
            return

        if incoming_message.text:
            self._handle_text_message(incoming_message)
            return

        LOGGER.info(
            "Mensaje ignorado por no tener foto ni texto",
            extra={"message_id": incoming_message.message_id},
        )

    def _handle_attachment_message(self, message: IncomingTelegramMessage) -> None:
        if not message.attachment_file_id:
            self._safe_reply(
                message.chat_id,
                "No pude encontrar un archivo valido. Reintenta enviando la foto, el voucher o escribe el gasto manualmente.",
                reply_to_message_id=message.message_id,
            )
            LOGGER.warning(
                "Mensaje reportado con adjunto pero sin file_id",
                extra={"message_id": message.message_id},
            )
            return

        if self.state_store.is_processed(message.chat_id, message.message_id):
            LOGGER.info(
                "Mensaje duplicado omitido",
                extra={
                    "chat_id": message.chat_id,
                    "message_id": message.message_id,
                    "sender_id": message.sender_id,
                },
            )
            return

        self.state_store.clear_pending_receipt(message.chat_id, message.sender_id)

        if message.text:
            submission = ReceiptSubmission(
                source_message=message,
                user_text=message.text,
            )
            self._process_submission(submission)
            return

        pending_receipt = PendingReceipt(
            chat_id=message.chat_id,
            message_id=message.message_id,
            sender_id=message.sender_id,
            sender_username=message.sender_username,
            sender_full_name=message.sender_full_name,
            file_id=message.attachment_file_id,
            file_unique_id=message.attachment_unique_id,
            attachment_kind=message.attachment_kind or "photo",
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self.state_store.set_pending_receipt(pending_receipt)
        self._safe_reply(
            message.chat_id,
            'Archivo recibido. Ahora enviame el medio de pago y una nota breve, por ejemplo: "yape almuerzo" o "efectivo utiles 24.50".',
            reply_to_message_id=message.message_id,
        )

    def _handle_text_message(self, message: IncomingTelegramMessage) -> None:
        pending_receipt = self.state_store.get_pending_receipt(
            message.chat_id,
            message.sender_id,
        )
        if pending_receipt is None:
            submission = ReceiptSubmission(source_message=message, user_text=message.text)
            self._process_submission(submission)
            return

        if self._pending_is_expired(pending_receipt):
            self.state_store.clear_pending_receipt(message.chat_id, message.sender_id)
            self._safe_reply(
                message.chat_id,
                "El archivo pendiente vencio. Reenvia la foto, el voucher o el texto del gasto.",
                reply_to_message_id=message.message_id,
            )
            return

        source_message = IncomingTelegramMessage(
            update_id=message.update_id,
            chat_id=pending_receipt.chat_id,
            message_id=pending_receipt.message_id,
            sender_id=pending_receipt.sender_id,
            sender_username=pending_receipt.sender_username,
            sender_full_name=pending_receipt.sender_full_name,
            text=message.text,
            attachment_kind=pending_receipt.attachment_kind,
            attachment_file_id=pending_receipt.file_id,
            attachment_unique_id=pending_receipt.file_unique_id,
            telegram_date=message.telegram_date,
        )
        submission = ReceiptSubmission(source_message=source_message, user_text=message.text)

        self._process_submission(submission)
        self.state_store.clear_pending_receipt(message.chat_id, message.sender_id)

    def _process_submission(self, submission: ReceiptSubmission) -> bool:
        message = submission.source_message
        if self.state_store.is_processed(message.chat_id, message.message_id):
            LOGGER.info(
                "Envio duplicado detectado antes de procesar",
                extra={
                    "chat_id": message.chat_id,
                    "message_id": message.message_id,
                    "sender_id": message.sender_id,
                },
            )
            return False

        user_text_metadata = self._interpret_user_text(submission.user_text)
        registered_at = datetime.now(self.config.timezone)
        attachment_path = None

        if message.attachment_file_id:
            try:
                downloaded_file = self.telegram_handler.download_file(message.attachment_file_id)
            except Exception:  # noqa: BLE001
                LOGGER.exception(
                    "Error descargando adjunto desde Telegram",
                    extra={"message_id": message.message_id},
                )
                self._safe_processing_error(
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    has_attachment=True,
                )
                return False

            attachment_path = self.file_storage.save_receipt(
                content=downloaded_file.content,
                extension=downloaded_file.extension,
                telegram_message_id=message.message_id,
                created_at=registered_at,
            )

        try:
            parsed_expense = self.openai_parser.parse_expense(
                user_text=submission.user_text,
                attachment_path=attachment_path,
            )
        except OpenAIResponseError:
            LOGGER.exception(
                "Error de respuesta OpenAI",
                extra={
                    "message_id": message.message_id,
                    "attachment_path": str(attachment_path) if attachment_path else "",
                },
            )
            self._safe_processing_error(
                chat_id=message.chat_id,
                message_id=message.message_id,
                has_attachment=attachment_path is not None,
            )
            return False
        except Exception:  # noqa: BLE001
            LOGGER.exception(
                "Error llamando OpenAI",
                extra={
                    "message_id": message.message_id,
                    "attachment_path": str(attachment_path) if attachment_path else "",
                },
            )
            self._safe_processing_error(
                chat_id=message.chat_id,
                message_id=message.message_id,
                has_attachment=attachment_path is not None,
            )
            return False

        if parsed_expense.confianza_extraccion < self.config.extraction_min_confidence:
            LOGGER.warning(
                "Extraccion rechazada por baja confianza",
                extra={
                    "message_id": message.message_id,
                    "confianza_extraccion": parsed_expense.confianza_extraccion,
                    "umbral": self.config.extraction_min_confidence,
                },
            )
            self._safe_low_confidence_reply(
                chat_id=message.chat_id,
                message_id=message.message_id,
                has_attachment=attachment_path is not None,
            )
            return False

        record = self._build_record(
            message=message,
            parsed_expense=parsed_expense,
            user_text_metadata=user_text_metadata,
            image_path=attachment_path,
            registered_at=registered_at,
        )

        try:
            self.sheets_writer.append_record(record)
        except GoogleSheetsWriteError:
            LOGGER.exception(
                "Error escribiendo en Google Sheets",
                extra={
                    "message_id": message.message_id,
                    "id_registro": record.id_registro,
                    "sender_id": message.sender_id,
                },
            )
            self._safe_processing_error(
                chat_id=message.chat_id,
                message_id=message.message_id,
                has_attachment=attachment_path is not None,
            )
            return False

        self.state_store.mark_processed(message.chat_id, message.message_id)
        self._safe_reply(
            message.chat_id,
            self._build_success_message(record),
            reply_to_message_id=message.message_id,
        )
        LOGGER.info(
            "Gasto procesado correctamente",
            extra={
                "message_id": message.message_id,
                "id_registro": record.id_registro,
                "medio_pago": record.medio_pago,
                "categoria": record.categoria,
                "sender_id": record.telegram_user_id,
            },
        )
        return True

    def _build_record(
        self,
        message: IncomingTelegramMessage,
        parsed_expense: ParsedExpense,
        user_text_metadata: UserTextMetadata,
        image_path,
        registered_at: datetime,
    ) -> ExpenseRecord:
        deterministic_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"telegram:{message.chat_id}:{message.message_id}",
        )
        return ExpenseRecord(
            id_registro=str(deterministic_id),
            fecha_registro=registered_at.isoformat(),
            fecha_consumo=parsed_expense.fecha_consumo,
            comercio=parsed_expense.comercio,
            monto=parsed_expense.monto,
            moneda=parsed_expense.moneda,
            categoria=parsed_expense.categoria,
            medio_pago=user_text_metadata.payment_method,
            descripcion_usuario=user_text_metadata.user_description,
            tipo_comprobante=parsed_expense.tipo_comprobante,
            numero_comprobante=parsed_expense.numero_comprobante,
            confianza_extraccion=parsed_expense.confianza_extraccion,
            requiere_revision=parsed_expense.requiere_revision,
            image_path=(
                to_relative_path(image_path, self.config.project_root)
                if image_path is not None
                else ""
            ),
            telegram_message_id=message.message_id,
            telegram_user_id=message.sender_id,
            telegram_username=message.sender_username,
            telegram_full_name=message.sender_full_name,
        )

    def _build_success_message(self, record: ExpenseRecord) -> str:
        comercio = record.comercio or "Comercio no identificado"
        monto = f"{record.monto:.2f}" if record.monto is not None else "Monto no identificado"
        moneda = record.moneda or ""
        monto_text = f"{monto} {moneda}".strip()
        return (
            f"Registrado: {comercio} | {monto_text} | "
            f"{record.categoria} | {record.medio_pago}"
        )

    def _safe_processing_error(
        self,
        chat_id: int,
        message_id: int,
        has_attachment: bool,
    ) -> None:
        text = (
            "No pude procesar bien el comprobante. Toma otra foto o envia un voucher mas claro. Si prefieres, escribe el gasto manualmente con el monto, por ejemplo: yape almuerzo 24.50."
            if has_attachment
            else "No pude entender bien el gasto escrito. Reenvialo con mas detalle y el monto, por ejemplo: yape almuerzo 24.50."
        )
        self._safe_reply(chat_id, text, reply_to_message_id=message_id)

    def _safe_low_confidence_reply(
        self,
        chat_id: int,
        message_id: int,
        has_attachment: bool,
    ) -> None:
        text = (
            "No se proceso bien el comprobante porque la imagen no esta lo bastante clara. Toma otra foto o escribe el monto manualmente, por ejemplo: yape almuerzo 24.50."
            if has_attachment
            else "No pude confirmar bien el gasto escrito. Reenvialo con el monto manualmente, por ejemplo: yape almuerzo 24.50."
        )
        self._safe_reply(chat_id, text, reply_to_message_id=message_id)

    def _safe_reply(
        self,
        chat_id: int,
        text: str,
        reply_to_message_id: int | None = None,
    ) -> None:
        try:
            self.telegram_handler.send_message(
                chat_id=chat_id,
                text=text,
                reply_to_message_id=reply_to_message_id,
            )
        except TelegramApiError:
            LOGGER.exception(
                "No se pudo responder al usuario en Telegram",
                extra={"chat_id": chat_id, "reply_to_message_id": reply_to_message_id},
            )

    def _initial_offset(self) -> int | None:
        last_update_id = self.state_store.get_last_update_id()
        if last_update_id is None:
            return None
        return last_update_id + 1

    def _pending_is_expired(self, pending_receipt: PendingReceipt) -> bool:
        created_at = datetime.fromisoformat(pending_receipt.created_at)
        age_seconds = (datetime.now(timezone.utc) - created_at).total_seconds()
        return age_seconds > self.config.pending_receipt_ttl_seconds

    def _interpret_user_text(self, raw_text: str) -> UserTextMetadata:
        cleaned_text = " ".join(raw_text.split())
        normalized_text = self._normalize_text(cleaned_text)

        payment_method = "No identificado"
        tokens_to_remove: list[str] = []
        for rule in PAYMENT_RULES:
            if rule.matches(normalized_text):
                payment_method = rule.payment_method
                tokens_to_remove.extend(rule.keywords)
                break

        description_tokens = []
        for token in cleaned_text.split():
            normalized_token = self._normalize_text(token)
            if normalized_token in tokens_to_remove:
                continue
            description_tokens.append(token)

        user_description = " ".join(description_tokens).strip()
        return UserTextMetadata(
            raw_text=cleaned_text,
            payment_method=payment_method,
            user_description=user_description,
        )

    @staticmethod
    def _normalize_text(value: str) -> str:
        normalized = unicodedata.normalize("NFKD", value.casefold())
        return "".join(
            character for character in normalized if not unicodedata.combining(character)
        )
