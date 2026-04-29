from __future__ import annotations

from typing import Any

from app.supabase_writer import SupabaseWriteError, save_expense_to_supabase


def insert_expense(expense_data: dict[str, Any]) -> dict[str, Any]:
    try:
        return save_expense_to_supabase(expense_data)
    except SupabaseWriteError as exc:
        raise RuntimeError(f"Error al insertar en Supabase: {exc}") from exc


if __name__ == "__main__":
    sample_expense = {
        "fecha_consumo": "2026-04-21",
        "comercio": "Tambo",
        "monto": 18.5,
        "moneda": "PEN",
        "tipo_comprobante": "boleta",
        "numero_comprobante": "B001-12345",
        "categoria": "Alimentacion",
        "confianza_extraccion": 0.94,
        "requiere_revision": False,
    }

    try:
        inserted = insert_expense(sample_expense)
        print(f"Registro insertado en expenses con id: {inserted.get('id')}")
    except Exception as exc:  # noqa: BLE001
        print(f"No se pudo insertar el gasto: {exc}")
