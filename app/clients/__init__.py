from __future__ import annotations

from typing import Protocol

from app.clients.base import ValuePoint, date_to_ms
from app.clients.nexus import NexusCoreClient

__all__ = ["NexusCoreClient", "ValuePoint", "date_to_ms", "make_client", "PlatformClient"]


class PlatformClient(Protocol):
    async def list_device_groups(self) -> list[dict]: ...
    async def list_devices(self, group_label: str | None = None) -> list[dict]: ...
    async def list_variables(
        self,
        device_label: str | None = None,
        group_label: str | None = None,
        variable_label: str | None = None,
    ) -> list[dict]: ...
    async def get_values(
        self,
        device_label: str,
        variable_label: str,
        start_ms: int | None = None,
        end_ms: int | None = None,
        page_size: int = ...,
    ) -> list[ValuePoint]: ...
    # MES: a coleta, as máquinas da conta e o Ao vivo
    async def get_values_completos(
        self, device_label: str, variable_label: str, start_ms: int, end_ms: int,
    ) -> list[ValuePoint]: ...
    async def valores(self) -> list[dict]: ...
    async def conta(self) -> list[dict]: ...
    async def ultimas_leituras(self) -> dict[str, dict[str, int]]: ...
    async def so_le(self, device_label: str) -> bool: ...
    async def criar_token(self, device_label: str, nome: str) -> str: ...


def make_client(platform_id: str, base_url: str, token: str) -> PlatformClient:
    if platform_id == "jkcontrol":
        return NexusCoreClient(base_url=base_url, token=token)
    raise ValueError(f"Plataforma desconhecida: {platform_id}")
