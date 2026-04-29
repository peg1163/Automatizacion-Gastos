from __future__ import annotations

import base64
import json
import logging
import mimetypes
from pathlib import Path
from typing import Any

from openai import OpenAI

from app.models import ParsedExpense

LOGGER = logging.getLogger(__name__)


class OpenAIResponseError(Exception):
    """Error controlado del parser con OpenAI."""


class OpenAIExpenseParser:
    def __init__(self, api_key: str, model: str) -> None:
        self.client = OpenAI(api_key=api_key)
        self.model = model

    def parse_expense(
        self,
        user_text: str,
        attachment_path: Path | None = None,
    ) -> ParsedExpense:
        prompt = self._build_prompt(user_text, has_attachment=attachment_path is not None)
        content: list[dict[str, str]] = [{"type": "input_text", "text": prompt}]
        if attachment_path is not None:
            content.append(self._build_attachment_content(attachment_path))

        response = self.client.responses.create(
            model=self.model,
            input=[
                {
                    "role": "user",
                    "content": content,
                }
            ],
            text={"format": self._json_schema()},
        )

        raw_output = self._extract_response_text(response)
        LOGGER.info(
            "Respuesta recibida desde OpenAI",
            extra={"openai_response_id": getattr(response, "id", None)},
        )

        try:
            payload = json.loads(raw_output)
        except json.JSONDecodeError as exc:
            raise OpenAIResponseError("OpenAI devolvio JSON invalido") from exc

        return ParsedExpense.from_dict(payload)

    def _build_prompt(self, user_text: str, has_attachment: bool) -> str:
        source_instruction = (
            "Analiza el comprobante adjunto junto con el texto del usuario y devuelve exclusivamente el JSON solicitado."
            if has_attachment
            else "Analiza solo el texto del usuario y devuelve exclusivamente el JSON solicitado. Si no hay suficiente informacion, devuelve null en los campos faltantes."
        )
        return f"""
{source_instruction}

Reglas obligatorias:
- Prioriza exactitud sobre completitud.
- No inventes datos.
- Si un campo no es visible o no es confiable, devuelve null.
- Si no hay archivo adjunto, usa unicamente el texto del usuario como fuente.
- No confundas el medio de pago con el comercio. Si el texto menciona yape, plin, efectivo o un banco, eso no es el comercio salvo que el comprobante lo muestre explicitamente como emisor del cobro.
- fecha_consumo debe estar en formato YYYY-MM-DD o null.
- monto debe ser numerico y representar el total pagado.
- moneda debe ser un codigo corto como PEN, USD o EUR; si no es clara, null.
- tipo_comprobante debe ser una etiqueta corta como Boleta, Factura, Ticket, Voucher, Recibo u Otro.
- numero_comprobante debe contener el correlativo visible o null.
- categoria debe ser exactamente una de estas opciones:
  Alimentacion, Transporte, Salud, Hogar, Compras, Educacion, Servicios, Trabajo, Entretenimiento, Otros.
- tipo_movimiento debe ser exactamente "Consumo" o "Ingreso".
- Usa "Ingreso" solo si hay evidencia clara de dinero que entra (abono, deposito, pago recibido, sueldo, transferencia recibida). En caso de duda usa "Consumo".
- confianza_extraccion debe ser un numero entre 0 y 1.
- requiere_revision debe ser true si la imagen es borrosa, hay ambiguedad, faltan datos clave o la confianza es menor a 0.85.

Texto del usuario: "{user_text}"
""".strip()

    def _build_attachment_content(self, attachment_path: Path) -> dict[str, str]:
        mime_type, _ = mimetypes.guess_type(attachment_path.name)
        if attachment_path.suffix.lower() == ".pdf":
            encoded = base64.b64encode(attachment_path.read_bytes()).decode("ascii")
            return {
                "type": "input_file",
                "filename": attachment_path.name,
                "file_data": f"data:application/pdf;base64,{encoded}",
            }

        if not mime_type:
            mime_type = "image/jpeg"

        encoded = base64.b64encode(attachment_path.read_bytes()).decode("ascii")
        data_url = f"data:{mime_type};base64,{encoded}"
        return {
            "type": "input_image",
            "image_url": data_url,
        }

    def _json_schema(self) -> dict[str, Any]:
        return {
            "type": "json_schema",
            "name": "expense_extraction",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "fecha_consumo": {"type": ["string", "null"]},
                    "comercio": {"type": ["string", "null"]},
                    "monto": {"type": ["number", "null"]},
                    "moneda": {"type": ["string", "null"]},
                    "tipo_comprobante": {"type": ["string", "null"]},
                    "numero_comprobante": {"type": ["string", "null"]},
                    "categoria": {
                        "type": "string",
                        "enum": [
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
                        ],
                    },
                    "tipo_movimiento": {
                        "type": "string",
                        "enum": ["Consumo", "Ingreso"],
                    },
                    "confianza_extraccion": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "requiere_revision": {"type": "boolean"},
                },
                "required": [
                    "fecha_consumo",
                    "comercio",
                    "monto",
                    "moneda",
                    "tipo_comprobante",
                    "numero_comprobante",
                    "categoria",
                    "tipo_movimiento",
                    "confianza_extraccion",
                    "requiere_revision",
                ],
            },
        }

    @staticmethod
    def _extract_response_text(response: Any) -> str:
        output_text = getattr(response, "output_text", None)
        if output_text:
            return output_text

        output_items = getattr(response, "output", None) or []
        for item in output_items:
            for content_item in getattr(item, "content", []) or []:
                text = getattr(content_item, "text", None)
                if text:
                    return text

        raise OpenAIResponseError("OpenAI no devolvio texto utilizable")
