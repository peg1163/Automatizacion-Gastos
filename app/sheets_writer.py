from __future__ import annotations

import logging
from pathlib import Path

from google.oauth2 import service_account
from googleapiclient.discovery import build

from app.models import ExpenseRecord

LOGGER = logging.getLogger(__name__)


class GoogleSheetsWriteError(Exception):
    """Error controlado al escribir en Google Sheets."""


class GoogleSheetsWriter:
    SCOPES = ("https://www.googleapis.com/auth/spreadsheets",)

    def __init__(
        self,
        credentials_path: Path,
        spreadsheet_id: str,
        worksheet_name: str,
    ) -> None:
        self.credentials_path = credentials_path
        self.spreadsheet_id = spreadsheet_id
        self.worksheet_name = worksheet_name

        credentials = service_account.Credentials.from_service_account_file(
            str(credentials_path),
            scopes=self.SCOPES,
        )
        self.service = build(
            "sheets",
            "v4",
            credentials=credentials,
            cache_discovery=False,
        )

    def ensure_headers(self) -> None:
        expected_headers = ExpenseRecord.headers()
        header_range = self._header_range()
        try:
            response = (
                self.service.spreadsheets()
                .values()
                .get(
                    spreadsheetId=self.spreadsheet_id,
                    range=self._sheet_range(header_range),
                )
                .execute()
            )
            values = response.get("values") or [[]]
            current_headers = values[0]
            if current_headers == expected_headers:
                return

            (
                self.service.spreadsheets()
                .values()
                .update(
                    spreadsheetId=self.spreadsheet_id,
                    range=self._sheet_range(header_range),
                    valueInputOption="RAW",
                    body={"values": [expected_headers]},
                )
                .execute()
            )
            LOGGER.info("Encabezados asegurados en Google Sheets")
        except Exception as exc:  # noqa: BLE001
            raise GoogleSheetsWriteError("No se pudieron asegurar los encabezados") from exc

    def append_record(self, record: ExpenseRecord) -> None:
        try:
            (
                self.service.spreadsheets()
                .values()
                .append(
                    spreadsheetId=self.spreadsheet_id,
                    range=self._sheet_range(self._append_range()),
                    valueInputOption="RAW",
                    insertDataOption="INSERT_ROWS",
                    body={"values": [record.to_row()]},
                )
                .execute()
            )
            LOGGER.info(
                "Registro agregado a Google Sheets",
                extra={"id_registro": record.id_registro},
            )
        except Exception as exc:  # noqa: BLE001
            raise GoogleSheetsWriteError("No se pudo escribir el gasto en Google Sheets") from exc

    def _sheet_range(self, cell_range: str) -> str:
        safe_name = self.worksheet_name.replace("'", "''")
        return f"'{safe_name}'!{cell_range}"

    def _header_range(self) -> str:
        last_column = self._column_letter(len(ExpenseRecord.headers()))
        return f"A1:{last_column}1"

    def _append_range(self) -> str:
        last_column = self._column_letter(len(ExpenseRecord.headers()))
        return f"A:{last_column}"

    @staticmethod
    def _column_letter(index: int) -> str:
        result = ""
        current = index
        while current > 0:
            current, remainder = divmod(current - 1, 26)
            result = chr(65 + remainder) + result
        return result
