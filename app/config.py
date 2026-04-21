from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


def _resolve_path(project_root: Path, raw_value: str) -> Path:
    path = Path(raw_value).expanduser()
    if path.is_absolute():
        return path
    return (project_root / path).resolve()


@dataclass(slots=True, frozen=True)
class AppConfig:
    project_root: Path
    telegram_bot_token: str
    openai_api_key: str
    google_application_credentials: Path
    google_sheets_spreadsheet_id: str
    google_sheets_worksheet_name: str
    storage_dir: Path
    log_level: str
    openai_model: str
    telegram_poll_timeout_seconds: int
    state_file: Path
    log_file: Path
    timezone_name: str
    duplicate_cache_size: int
    pending_receipt_ttl_seconds: int
    extraction_min_confidence: float

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    @classmethod
    def from_env(cls) -> "AppConfig":
        project_root = Path(__file__).resolve().parent.parent
        load_dotenv(project_root / ".env", override=False)

        required_keys = [
            "TELEGRAM_BOT_TOKEN",
            "OPENAI_API_KEY",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "GOOGLE_SHEETS_SPREADSHEET_ID",
            "GOOGLE_SHEETS_WORKSHEET_NAME",
            "STORAGE_DIR",
            "LOG_LEVEL",
        ]
        missing_keys = [key for key in required_keys if not os.getenv(key)]
        if missing_keys:
            missing = ", ".join(missing_keys)
            raise ValueError(f"Faltan variables de entorno requeridas: {missing}")

        return cls(
            project_root=project_root,
            telegram_bot_token=os.environ["TELEGRAM_BOT_TOKEN"],
            openai_api_key=os.environ["OPENAI_API_KEY"],
            google_application_credentials=_resolve_path(
                project_root, os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
            ),
            google_sheets_spreadsheet_id=os.environ["GOOGLE_SHEETS_SPREADSHEET_ID"],
            google_sheets_worksheet_name=os.environ["GOOGLE_SHEETS_WORKSHEET_NAME"],
            storage_dir=_resolve_path(project_root, os.environ["STORAGE_DIR"]),
            log_level=os.environ["LOG_LEVEL"].upper(),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-5.4-mini"),
            telegram_poll_timeout_seconds=int(
                os.getenv("TELEGRAM_POLL_TIMEOUT_SECONDS", "30")
            ),
            state_file=_resolve_path(project_root, "state/telegram_state.json"),
            log_file=_resolve_path(project_root, "logs/app.log"),
            timezone_name=os.getenv("APP_TIMEZONE", "America/Lima"),
            duplicate_cache_size=int(os.getenv("DUPLICATE_CACHE_SIZE", "5000")),
            pending_receipt_ttl_seconds=int(
                os.getenv("PENDING_RECEIPT_TTL_SECONDS", "600")
            ),
            extraction_min_confidence=float(
                os.getenv("EXTRACTION_MIN_CONFIDENCE", "0.50")
            ),
        )

    def ensure_runtime_directories(self) -> None:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
