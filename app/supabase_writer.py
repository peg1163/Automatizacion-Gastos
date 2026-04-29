from __future__ import annotations

import logging
import os
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from dotenv import load_dotenv
from supabase import Client, create_client

LOGGER = logging.getLogger(__name__)

ALLOWED_CATEGORIES = {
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
}

EXPENSE_OPTIONAL_COLUMNS = (
    "fecha_consumo",
    "comercio",
    "monto",
    "moneda",
    "tipo_comprobante",
    "numero_comprobante",
    "categoria",
    "confianza_extraccion",
    "requiere_revision",
)

ACCOUNT_COLUMNS = (
    "id",
    "user_id",
    "nombre",
    "tipo",
    "saldo_actual",
    "limite_credito",
    "activo",
)

ACCOUNT_PROMPT_COLUMNS = (
    "id",
    "nombre",
    "tipo",
    "activo",
)

BALANCE_DEBIT_ACCOUNT_TYPES = {"debito", "efectivo"}


class SupabaseWriteError(Exception):
    """Error controlado al insertar gastos en Supabase."""


class SupabaseExpenseWriter:
    def __init__(
        self,
        supabase_url: str,
        supabase_key: str,
        fixed_user_id: str,
        auto_update_balances: bool = True,
    ) -> None:
        self.client: Client = create_client(supabase_url, supabase_key)
        self.fixed_user_id = fixed_user_id
        self.auto_update_balances = auto_update_balances

    def get_default_account(self, user_id: str) -> dict[str, Any]:
        try:
            response = (
                self.client.table("accounts")
                .select(",".join(ACCOUNT_COLUMNS))
                .eq("user_id", user_id)
                .eq("activo", True)
                .limit(1)
                .execute()
            )
        except Exception as exc:  # noqa: BLE001
            raise SupabaseWriteError(
                "No se pudo obtener la cuenta por defecto desde Supabase."
            ) from exc

        rows = response.data or []
        if rows:
            return rows[0]

        try:
            fallback_response = (
                self.client.table("accounts")
                .select(",".join(ACCOUNT_COLUMNS))
                .eq("user_id", user_id)
                .limit(1)
                .execute()
            )
        except Exception as exc:  # noqa: BLE001
            raise SupabaseWriteError(
                "No se pudo obtener la cuenta fallback desde Supabase."
            ) from exc

        fallback_rows = fallback_response.data or []
        if fallback_rows:
            return fallback_rows[0]

        raise SupabaseWriteError(
            f"No existe ninguna cuenta registrada para user_id={user_id}."
        )

    def list_accounts_for_user(
        self,
        user_id: str,
        *,
        only_active: bool = True,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(limit, 50))
        try:
            query = (
                self.client.table("accounts")
                .select(",".join(ACCOUNT_PROMPT_COLUMNS))
                .eq("user_id", user_id)
            )
            if only_active:
                query = query.eq("activo", True)

            response = query.limit(safe_limit).execute()
        except Exception as exc:  # noqa: BLE001
            raise SupabaseWriteError(
                "No se pudieron listar las cuentas desde Supabase."
            ) from exc

        return response.data or []

    def save_expense_to_supabase(
        self,
        expense_data: Mapping[str, Any],
    ) -> dict[str, Any]:
        input_payload = dict(expense_data)
        if not self.fixed_user_id:
            raise SupabaseWriteError(
                "SUPABASE_USER_ID no fue configurado y user_id es obligatorio en expenses."
            )

        categoria = input_payload.get("categoria")
        if categoria is not None and categoria not in ALLOWED_CATEGORIES:
            raise SupabaseWriteError(
                f"Categoria invalida: {categoria}. Debe ser una de: {', '.join(sorted(ALLOWED_CATEGORIES))}"
            )

        account_id, account = self.resolve_account_for_expense(input_payload)

        db_payload: dict[str, Any] = {
            column: input_payload.get(column, None) for column in EXPENSE_OPTIONAL_COLUMNS
        }
        raw_payload = deepcopy(input_payload)
        raw_payload["account_id"] = account_id
        raw_payload["source"] = "telegram"

        db_payload["requiere_revision"] = bool(input_payload.get("requiere_revision", False))
        db_payload["user_id"] = self.fixed_user_id
        db_payload["source"] = "telegram"
        db_payload["account_id"] = account_id
        db_payload["raw_data"] = raw_payload

        try:
            response = self.client.table("expenses").insert(db_payload).execute()
        except Exception as exc:  # noqa: BLE001
            raise SupabaseWriteError(
                "No se pudo insertar el gasto en Supabase."
            ) from exc

        inserted_rows = response.data or []
        if not inserted_rows:
            raise SupabaseWriteError(
                "Supabase no devolvio el registro insertado en expenses."
            )

        inserted_record = inserted_rows[0]
        LOGGER.info(
            "Gasto insertado en Supabase",
            extra={
                "expense_id": inserted_record.get("id"),
                "user_id": self.fixed_user_id,
                "categoria": inserted_record.get("categoria"),
                "account_id": account_id,
            },
        )

        if self.auto_update_balances:
            self._update_account_balance_if_required(
                account=account,
                amount=input_payload.get("monto"),
            )
        enriched_record = dict(inserted_record)
        enriched_record["_resolved_account_id"] = account_id
        enriched_record["_resolved_account_name"] = str(account.get("nombre") or "")
        return enriched_record

    # Mantiene compatibilidad con llamadas existentes del orquestador.
    def insert_expense(self, expense_data: Mapping[str, Any]) -> dict[str, Any]:
        return self.save_expense_to_supabase(expense_data)

    def resolve_account_for_expense(
        self, expense_data: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        input_payload = dict(expense_data)
        account_id = input_payload.get("account_id")
        if account_id:
            account = self._validate_account(
                account_id=str(account_id), user_id=self.fixed_user_id
            )
            return str(account["id"]), account

        account = self.get_default_account(self.fixed_user_id)
        return str(account["id"]), account

    def _validate_account(self, account_id: str, user_id: str) -> dict[str, Any]:
        try:
            response = (
                self.client.table("accounts")
                .select(",".join(ACCOUNT_COLUMNS))
                .eq("id", account_id)
                .eq("user_id", user_id)
                .limit(1)
                .execute()
            )
        except Exception as exc:  # noqa: BLE001
            raise SupabaseWriteError(
                "No se pudo validar la cuenta en Supabase."
            ) from exc

        rows = response.data or []
        if not rows:
            raise SupabaseWriteError(
                f"La cuenta {account_id} no existe o no pertenece al user_id configurado."
            )

        return rows[0]

    def _update_account_balance_if_required(
        self,
        account: Mapping[str, Any],
        amount: Any,
    ) -> None:
        account_type = str(account.get("tipo") or "").lower()
        if account_type not in BALANCE_DEBIT_ACCOUNT_TYPES:
            LOGGER.info(
                "Saldo de cuenta no actualizado por tipo de cuenta",
                extra={
                    "account_id": account.get("id"),
                    "tipo_cuenta": account.get("tipo"),
                },
            )
            return

        if amount in (None, ""):
            LOGGER.info(
                "Saldo de cuenta no actualizado por monto vacio",
                extra={"account_id": account.get("id")},
            )
            return

        try:
            amount_decimal = Decimal(str(amount))
        except (InvalidOperation, TypeError) as exc:
            raise SupabaseWriteError(
                f"El monto no es numerico y no se puede actualizar saldo: {amount}"
            ) from exc

        current_balance_raw = account.get("saldo_actual")
        try:
            current_balance_decimal = (
                Decimal(str(current_balance_raw))
                if current_balance_raw not in (None, "")
                else Decimal("0")
            )
        except (InvalidOperation, TypeError) as exc:
            raise SupabaseWriteError(
                f"saldo_actual invalido para la cuenta {account.get('id')}: {current_balance_raw}"
            ) from exc

        new_balance = current_balance_decimal - amount_decimal

        try:
            (
                self.client.table("accounts")
                .update({"saldo_actual": str(new_balance)})
                .eq("id", account["id"])
                .eq("user_id", account["user_id"])
                .execute()
            )
        except Exception as exc:  # noqa: BLE001
            raise SupabaseWriteError(
                f"El gasto se inserto, pero fallo la actualizacion de saldo para account_id={account.get('id')}."
            ) from exc

        LOGGER.info(
            "Saldo de cuenta actualizado",
            extra={
                "account_id": account.get("id"),
                "saldo_anterior": float(current_balance_decimal),
                "saldo_nuevo": float(new_balance),
            },
        )


def save_expense_to_supabase(data: dict[str, Any]) -> dict[str, Any]:
    load_dotenv()
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_KEY")
    supabase_user_id = os.getenv("SUPABASE_USER_ID")

    if not supabase_url or not supabase_key or not supabase_user_id:
        raise SupabaseWriteError(
            "Faltan variables de entorno requeridas: SUPABASE_URL, SUPABASE_KEY, SUPABASE_USER_ID"
        )

    writer = SupabaseExpenseWriter(
        supabase_url=supabase_url,
        supabase_key=supabase_key,
        fixed_user_id=supabase_user_id,
    )
    return writer.save_expense_to_supabase(data)


def get_default_account(user_id: str) -> dict[str, Any]:
    load_dotenv()
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_KEY")

    if not supabase_url or not supabase_key:
        raise SupabaseWriteError(
            "Faltan variables de entorno requeridas: SUPABASE_URL, SUPABASE_KEY"
        )

    writer = SupabaseExpenseWriter(
        supabase_url=supabase_url,
        supabase_key=supabase_key,
        fixed_user_id=user_id,
    )
    return writer.get_default_account(user_id=user_id)
