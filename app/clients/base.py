"""O que é comum a qualquer plataforma: a leitura que os clientes devolvem e a
conversão das datas das telas."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass
class ValuePoint:
    timestamp_ms: int
    value: float
    context: dict[str, Any] | None = None

    @property
    def datetime_utc(self) -> datetime:
        return datetime.fromtimestamp(self.timestamp_ms / 1000, tz=timezone.utc)


def date_to_ms(dt_iso: str) -> int:
    """Converte 'YYYY-MM-DD' ou 'YYYY-MM-DDTHH:MM' em epoch ms (hora local)."""
    if not dt_iso:
        raise ValueError("Data vazia")
    if "T" not in dt_iso:
        dt_iso = f"{dt_iso}T00:00"
    dt = datetime.fromisoformat(dt_iso)
    return int(dt.timestamp() * 1000)
