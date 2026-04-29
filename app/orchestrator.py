from __future__ import annotations

import logging
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.config import AppConfig
from app.file_storage import FileStorage
from app.models import (
    IncomingTelegramMessage,
    PendingExpenseConfirmation,
    ParsedExpense,
    PendingReceipt,
    ReceiptSubmission,
    UserTextMetadata,
    to_relative_path,
)
from app.openai_parser import OpenAIExpenseParser, OpenAIResponseError
from app.state_store import TelegramStateStore
from app.supabase_writer import SupabaseExpenseWriter, SupabaseWriteError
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

CATEGORY_DISPLAY_NAMES = {
    "Alimentacion": "AlimentaciÃ³n",
    "Transporte": "Transporte",
    "Salud": "Salud",
    "Hogar": "Hogar",
    "Compras": "Compras",
    "Educacion": "EducaciÃ³n",
    "Servicios": "Servicios",
    "Trabajo": "Trabajo",
    "Entretenimiento": "Entretenimiento",
    "Otros": "Otros",
}

CONFIRMATION_APPROVE_TEXT = "confirmado"
CONFIRMATION_RETRY_TEXT = "intentar otra vez"


class ExpenseOrchestrator:
    def __init__(
        self,
        config: AppConfig,
        telegram_handler: TelegramHandler,
        file_storage: FileStorage,
        openai_parser: OpenAIExpenseParser,
        supabase_writer: SupabaseExpenseWriter,
        state_store: TelegramStateStore,
    ) -> None:
        self.config = config
        self.telegram_handler = telegram_handler
        self.file_storage = file_storage
        self.openai_parser = openai_parser
        self.supabase_writer = supabase_writer
        self.state_store = state_store

    def run_forever(self) -> None:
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
        self.state_store.clear_pending_confirmation(message.chat_id, message.sender_id)

        if message.text:
            preferred_account = self.state_store.get_selected_account(
                message.chat_id, message.sender_id
            )
            preferred_account_id = preferred_account[0] if preferred_account else None
            preferred_account_name = preferred_account[1] if preferred_account else None
            submission = ReceiptSubmission(
                source_message=message,
                user_text=message.text,
                selected_account_id=preferred_account_id,
                selected_account_name=preferred_account_name,
            )
            self._process_submission(submission)
            return

        preferred_account = self.state_store.get_selected_account(
            message.chat_id, message.sender_id
        )
        preferred_account_id = preferred_account[0] if preferred_account else None
        preferred_account_name = preferred_account[1] if preferred_account else None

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
            selected_account_id=preferred_account_id,
            selected_account_name=preferred_account_name,
        )
        self.state_store.set_pending_receipt(pending_receipt)
        prompt_text, reply_markup = self._build_pending_receipt_prompt(
            preferred_account_name=preferred_account_name
        )
        self._safe_reply(
            message.chat_id,
            prompt_text,
            reply_to_message_id=message.message_id,
            reply_markup=reply_markup,
        )

    def _handle_text_message(self, message: IncomingTelegramMessage) -> None:
        pending_confirmation = self.state_store.get_pending_confirmation(
            message.chat_id, message.sender_id
        )
        if pending_confirmation is not None:
            self._handle_confirmation_response(message, pending_confirmation)
            return

        pending_receipt = self.state_store.get_pending_receipt(
            message.chat_id,
            message.sender_id,
        )
        if pending_receipt is None:
            preferred_account = self.state_store.get_selected_account(
                message.chat_id, message.sender_id
            )
            preferred_account_id = preferred_account[0] if preferred_account else None
            preferred_account_name = preferred_account[1] if preferred_account else None
            submission = ReceiptSubmission(
                source_message=message,
                user_text=message.text,
                selected_account_id=preferred_account_id,
                selected_account_name=preferred_account_name,
            )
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
        selected_account = self._match_account_by_exact_name(message.text or "")
        if selected_account is not None:
            selected_account_id, selected_account_name = selected_account
            updated_pending = PendingReceipt(
                chat_id=pending_receipt.chat_id,
                message_id=pending_receipt.message_id,
                sender_id=pending_receipt.sender_id,
                sender_username=pending_receipt.sender_username,
                sender_full_name=pending_receipt.sender_full_name,
                file_id=pending_receipt.file_id,
                file_unique_id=pending_receipt.file_unique_id,
                attachment_kind=pending_receipt.attachment_kind,
                created_at=pending_receipt.created_at,
                selected_account_id=selected_account_id,
                selected_account_name=selected_account_name,
            )
            self.state_store.set_pending_receipt(updated_pending)
            self.state_store.set_selected_account(
                message.chat_id,
                message.sender_id,
                selected_account_id,
                selected_account_name,
            )
            self._safe_reply(
                message.chat_id,
                (
                    f'Cuenta "{selected_account_name}" seleccionada. '
                    'Ahora enviame el detalle del gasto. Si el monto no se ve claro en la imagen, incluyelo (por ejemplo: "almuerzo 24.50").'
                ),
                reply_to_message_id=message.message_id,
            )
            return

        submission = ReceiptSubmission(
            source_message=source_message,
            user_text=message.text,
            selected_account_id=pending_receipt.selected_account_id,
            selected_account_name=pending_receipt.selected_account_name,
        )

        processed_successfully = self._process_submission(submission)
        if processed_successfully:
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
        if submission.selected_account_id is not None:
            user_text_metadata.account_id = submission.selected_account_id
            user_text_metadata.account_name = submission.selected_account_name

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

        expense_payload = self._build_expense_payload(
            message=message,
            parsed_expense=parsed_expense,
            user_text_metadata=user_text_metadata,
            image_path=attachment_path,
            registered_at=registered_at,
        )

        try:
            resolved_account_id, resolved_account = (
                self.supabase_writer.resolve_account_for_expense(expense_payload)
            )
        except SupabaseWriteError:
            LOGGER.exception(
                "Error resolviendo cuenta para confirmacion de gasto",
                extra={
                    "message_id": message.message_id,
                    "sender_id": message.sender_id,
                },
            )
            self._safe_processing_error(
                chat_id=message.chat_id,
                message_id=message.message_id,
                has_attachment=attachment_path is not None,
            )
            return False

        expense_payload["account_id"] = resolved_account_id
        resolved_account_name = str(resolved_account.get("nombre") or "").strip()

        summary_message = self._build_success_message(
            parsed_expense=parsed_expense,
            user_text_metadata=user_text_metadata,
            resolved_account_name=resolved_account_name,
        )

        confirmation = PendingExpenseConfirmation(
            chat_id=message.chat_id,
            sender_id=message.sender_id,
            source_message_id=message.message_id,
            summary_message=summary_message,
            expense_payload=expense_payload,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self.state_store.set_pending_confirmation(confirmation)

        self._safe_reply(
            message.chat_id,
            self._build_confirmation_request_message(summary_message),
            reply_to_message_id=message.message_id,
            reply_markup=self._build_confirmation_keyboard(),
        )
        LOGGER.info(
            "Gasto pendiente de confirmacion",
            extra={
                "message_id": message.message_id,
                "medio_pago": user_text_metadata.payment_method,
                "categoria": parsed_expense.categoria,
                "sender_id": message.sender_id,
                "account_id": resolved_account_id,
            },
        )
        return True

    def _build_expense_payload(
        self,
        message: IncomingTelegramMessage,
        parsed_expense: ParsedExpense,
        user_text_metadata: UserTextMetadata,
        image_path,
        registered_at: datetime,
    ) -> dict[str, object]:
        payload = {
            "fecha_consumo": parsed_expense.fecha_consumo,
            "comercio": parsed_expense.comercio,
            "monto": parsed_expense.monto,
            "moneda": parsed_expense.moneda,
            "tipo_comprobante": parsed_expense.tipo_comprobante,
            "numero_comprobante": parsed_expense.numero_comprobante,
            "categoria": parsed_expense.categoria,
            "confianza_extraccion": parsed_expense.confianza_extraccion,
            "requiere_revision": parsed_expense.requiere_revision,
            "source": "telegram",
            "account_id": user_text_metadata.account_id,
            "metadata": {
                "fecha_registro": registered_at.isoformat(),
                "tipo_movimiento": parsed_expense.tipo_movimiento,
                "medio_pago": user_text_metadata.payment_method,
                "descripcion_usuario": user_text_metadata.user_description,
                "account_name_detectada": user_text_metadata.account_name,
                "telegram_message_id": message.message_id,
                "telegram_user_id": message.sender_id,
                "telegram_username": message.sender_username,
                "telegram_full_name": message.sender_full_name,
                "image_path": (
                    to_relative_path(image_path, self.config.project_root)
                    if image_path is not None
                    else ""
                ),
            },
        }
        return payload

    def _build_success_message(
        self,
        parsed_expense: ParsedExpense,
        user_text_metadata: UserTextMetadata,
        resolved_account_name: str | None = None,
    ) -> str:
        amount_text = (
            f"{parsed_expense.monto:.2f}" if parsed_expense.monto is not None else "N/A"
        )
        category_text = CATEGORY_DISPLAY_NAMES.get(
            parsed_expense.categoria, parsed_expense.categoria
        )
        account_text = (
            resolved_account_name
            or user_text_metadata.account_name
            or "Cuenta por defecto"
        )
        description_text = parsed_expense.comercio or "Sin descripcion"
        return (
            "GASTO\n"
            f"Monto: {amount_text}\n"
            f"Categoría: {category_text}\n"
            f"Cuenta: {account_text}\n"
            f"Descripción: {description_text}"
        )

    def _build_confirmation_request_message(self, summary_message: str) -> str:
        return (
            f"{summary_message}\n\n"
            "Confirmas este gasto?\n"
            "Selecciona una opcion: Confirmado o Intentar otra vez."
        )

    def _build_confirmation_keyboard(self) -> dict[str, Any]:
        return {
            "keyboard": [
                [{"text": "Confirmado"}],
                [{"text": "Intentar otra vez"}],
            ],
            "resize_keyboard": True,
            "one_time_keyboard": True,
            "input_field_placeholder": "Confirmado / Intentar otra vez",
        }

    def _is_confirmation_approved(self, text: str | None) -> bool:
        normalized = self._normalize_text((text or "").strip())
        return normalized == CONFIRMATION_APPROVE_TEXT

    def _is_confirmation_retry(self, text: str | None) -> bool:
        normalized = self._normalize_text((text or "").strip())
        return normalized == CONFIRMATION_RETRY_TEXT

    def _handle_confirmation_response(
        self,
        message: IncomingTelegramMessage,
        pending_confirmation: PendingExpenseConfirmation,
    ) -> None:
        if self._is_confirmation_retry(message.text):
            self.state_store.clear_pending_confirmation(message.chat_id, message.sender_id)
            self._safe_reply(
                message.chat_id,
                "No se guardo el gasto. Enviame nuevamente el gasto o el comprobante para intentarlo otra vez.",
                reply_to_message_id=message.message_id,
                reply_markup={"remove_keyboard": True},
            )
            return

        if not self._is_confirmation_approved(message.text):
            self._safe_reply(
                message.chat_id,
                "Responde con una opcion valida: Confirmado o Intentar otra vez.",
                reply_to_message_id=message.message_id,
                reply_markup=self._build_confirmation_keyboard(),
            )
            return

        try:
            inserted_record = self.supabase_writer.save_expense_to_supabase(
                pending_confirmation.expense_payload
            )
        except SupabaseWriteError:
            LOGGER.exception(
                "Error insertando gasto confirmado en Supabase",
                extra={
                    "message_id": message.message_id,
                    "sender_id": message.sender_id,
                    "source_message_id": pending_confirmation.source_message_id,
                },
            )
            self._safe_reply(
                message.chat_id,
                "No se pudo guardar el gasto confirmado. Intenta otra vez.",
                reply_to_message_id=message.message_id,
                reply_markup={"remove_keyboard": True},
            )
            return

        resolved_account_id = str(inserted_record.get("_resolved_account_id") or "").strip()
        resolved_account_name = str(
            inserted_record.get("_resolved_account_name") or ""
        ).strip()
        if resolved_account_id and resolved_account_name:
            self.state_store.set_selected_account(
                message.chat_id,
                message.sender_id,
                resolved_account_id,
                resolved_account_name,
            )

        self.state_store.mark_processed(
            message.chat_id, pending_confirmation.source_message_id
        )
        self.state_store.clear_pending_confirmation(message.chat_id, message.sender_id)

        self._safe_reply(
            message.chat_id,
            "Gasto confirmado y guardado en la base.",
            reply_to_message_id=message.message_id,
            reply_markup={"remove_keyboard": True},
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
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.telegram_handler.send_message(
                chat_id=chat_id,
                text=text,
                reply_to_message_id=reply_to_message_id,
                reply_markup=reply_markup,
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
        account_id, account_name = self._resolve_account_from_text(cleaned_text)
        return UserTextMetadata(
            raw_text=cleaned_text,
            payment_method=payment_method,
            user_description=user_description,
            account_id=account_id,
            account_name=account_name,
        )

    def _build_pending_receipt_prompt(
        self,
        preferred_account_name: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        base_text = (
            'Archivo recibido. Ahora enviame el medio de pago y una nota breve, por ejemplo: "yape almuerzo". Si el monto no se ve claro en la imagen, agregalo en el texto (ejemplo: "yape almuerzo 24.50").'
        )
        if preferred_account_name:
            return (
                (
                    f"{base_text}\n"
                    f'Usare tu cuenta seleccionada: {preferred_account_name}. '
                    "Si quieres cambiarla, responde solo con el nombre exacto de otra cuenta."
                ),
                None,
            )

        accounts = self._list_accounts_for_prompt(limit=6)
        if not accounts:
            return base_text, None

        account_labels = []
        keyboard_rows: list[list[dict[str, str]]] = []
        for account in accounts:
            candidate_id = account.get("id")
            if not candidate_id:
                continue
            account_name = str(account.get("nombre") or "").strip()
            if not account_name:
                continue
            account_type = str(account.get("tipo") or "").strip().lower()
            label = f"{account_name} ({account_type})" if account_type else account_name
            account_labels.append(label)
            keyboard_rows.append([{"text": account_name}])

        if not account_labels or not keyboard_rows:
            return base_text, None

        joined_accounts = ", ".join(account_labels)
        text = (
            f"{base_text}\n"
            f"Cuentas disponibles: {joined_accounts}.\n"
            'Si aplica, incluye el nombre de la cuenta en tu texto. Ejemplo: "almuerzo 24.50 BCP".'
        )
        reply_markup = {
            "keyboard": keyboard_rows,
            "resize_keyboard": True,
            "one_time_keyboard": True,
            "input_field_placeholder": "Selecciona una cuenta y escribe el gasto",
        }
        return text, reply_markup

    def _list_accounts_for_prompt(self, limit: int) -> list[dict[str, Any]]:
        try:
            return self.supabase_writer.list_accounts_for_user(
                user_id=self.config.supabase_user_id,
                only_active=True,
                limit=limit,
            )
        except SupabaseWriteError:
            LOGGER.warning("No se pudieron obtener cuentas para el prompt de Telegram")
            return []

    def _match_account_by_exact_name(self, user_text: str) -> tuple[str, str] | None:
        normalized_text = self._normalize_text(user_text.strip())
        if not normalized_text:
            return None

        accounts = self._list_accounts_for_prompt(limit=25)
        for account in accounts:
            account_id = account.get("id")
            account_name = str(account.get("nombre") or "").strip()
            if not account_id or not account_name:
                continue
            if self._normalize_text(account_name) != normalized_text:
                continue
            return str(account_id), account_name

        return None

    def _resolve_account_from_text(self, user_text: str) -> tuple[str | None, str | None]:
        accounts = self._list_accounts_for_prompt(limit=25)
        if not accounts:
            return None, None

        normalized_text = self._normalize_text(user_text)
        best_match_id: str | None = None
        best_match_name: str | None = None
        best_match_length = 0

        for account in accounts:
            candidate_id = account.get("id")
            if not candidate_id:
                continue
            account_name = str(account.get("nombre") or "").strip()
            if not account_name:
                continue
            normalized_account_name = self._normalize_text(account_name)
            if len(normalized_account_name) < 3:
                continue
            if normalized_account_name not in normalized_text:
                continue
            if len(normalized_account_name) <= best_match_length:
                continue

            best_match_length = len(normalized_account_name)
            best_match_id = str(candidate_id)
            best_match_name = account_name

        return best_match_id, best_match_name

    @staticmethod
    def _normalize_text(value: str) -> str:
        normalized = unicodedata.normalize("NFKD", value.casefold())
        return "".join(
            character for character in normalized if not unicodedata.combining(character)
        )
