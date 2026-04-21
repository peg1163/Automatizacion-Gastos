from __future__ import annotations

from datetime import datetime
from pathlib import Path


class FileStorage:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir

    def save_receipt(
        self,
        content: bytes,
        extension: str,
        telegram_message_id: int,
        created_at: datetime,
    ) -> Path:
        safe_extension = extension if extension.startswith(".") else f".{extension}"
        target_dir = self.base_dir / created_at.strftime("%Y") / created_at.strftime("%m")
        target_dir.mkdir(parents=True, exist_ok=True)

        filename = (
            f"{created_at.strftime('%Y%m%dT%H%M%S')}_{telegram_message_id}{safe_extension}"
        )
        target_path = target_dir / filename
        target_path.write_bytes(content)
        return target_path

