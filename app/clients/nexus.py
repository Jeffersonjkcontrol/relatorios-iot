from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from app.clients.base import ValuePoint

_SSL = None
_TENTATIVAS = 3
_PASSAGEIROS = (429, 502, 503, 504)       # limite de requisições, ou a plataforma reiniciando


def _contexto_tls():
    """Contexto TLS montado uma vez por processo. Um `httpx.AsyncClient()` novo carrega os
    certificados de novo (~0,8 s de CPU, travando o loop) — com uma requisição por
    máquina × variável, cada fatia da coleta levava mais de um minuto."""
    global _SSL
    if _SSL is None:
        _SSL = httpx.create_ssl_context()
    return _SSL


class NexusCoreClient:
    """Cliente do backend NEXUS CORE: o jkcontrol.online, ou a mesma plataforma instalada
    na rede da fábrica (muda só o endereço, em JKCONTROL_BASE_URL).

    - Auth: `Authorization: Bearer ag_...`
    - Base: `/api`
    - Listar dispositivos retorna array direto, com variaveis embutidas
    - Historico em `/api/devices/:label/variables/:var/data` com timestamp ISO 8601
    - Filtro de grupo: campo `group` (string) no proprio dispositivo - filtramos localmente
    """

    def __init__(self, base_url: str, token: str, timeout: float = 25.0):
        if not token:
            raise ValueError("Falta a chave de leitura da plataforma. Cole uma chave em Configurações → Coleta MES.")
        self.host = base_url.rstrip("/")
        self.api = f"{self.host}/api"
        self.token = token
        self.timeout = timeout
        self._devices_cache: list[dict[str, Any]] | None = None

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        """GET. O que costuma passar sozinho (conexão que caiu, 429, 502 a 504) é tentado
        até 3 vezes; o que não passa sobe para quem chamou. Demora (timeout) não repete:
        prenderia a tela por mais de um minuto."""
        espera = 1.0
        async with httpx.AsyncClient(timeout=self.timeout, verify=_contexto_tls()) as client:
            for tentativa in range(1, _TENTATIVAS + 1):
                ultima = tentativa == _TENTATIVAS
                try:
                    r = await client.get(url, headers=self._headers(), params=params)
                except (httpx.NetworkError, httpx.RemoteProtocolError):
                    if ultima:
                        raise
                else:
                    if ultima or r.status_code not in _PASSAGEIROS:
                        r.raise_for_status()
                        try:
                            return r.json()
                        except ValueError:       # uma página da web: o endereço é de outro serviço
                            raise ValueError(f"{self.host} não respondeu como a plataforma. Confira o "
                                             "endereço no .env.") from None
                    pedido = r.headers.get("Retry-After", "")
                    if pedido.isdigit():
                        espera = max(espera, min(float(pedido), 10.0))
                await asyncio.sleep(espera)
                espera = min(espera * 2, 8.0)

    async def _all_devices(self) -> list[dict[str, Any]]:
        if self._devices_cache is None:
            data = await self._get(f"{self.api}/devices")
            self._devices_cache = data if isinstance(data, list) else []
        return self._devices_cache

    async def list_device_groups(self) -> list[dict[str, Any]]:
        devices = await self._all_devices()
        groups = sorted({d.get("group") for d in devices if d.get("group")})
        return [{"label": g, "name": g} for g in groups]

    async def list_devices(self, group_label: str | None = None) -> list[dict[str, Any]]:
        devices = await self._all_devices()
        if group_label:
            devices = [d for d in devices if d.get("group") == group_label]
        return [
            {
                "id": d.get("_id"),
                "label": d.get("label"),
                "name": d.get("name") or d.get("label"),
                "group": d.get("group"),
            }
            for d in devices
            if d.get("label")
        ]

    async def list_variables(
        self,
        device_label: str | None = None,
        group_label: str | None = None,
        variable_label: str | None = None,
    ) -> list[dict[str, Any]]:
        devices = await self._all_devices()
        out: list[dict[str, Any]] = []
        for d in devices:
            if device_label and d.get("label") != device_label:
                continue
            if group_label and d.get("group") != group_label:
                continue
            for v in d.get("variables") or []:
                vlabel = v.get("label")
                if not vlabel:
                    continue
                if variable_label and vlabel != variable_label:
                    continue
                out.append({
                    "label": vlabel,
                    "name": v.get("name") or vlabel,
                    "unit": v.get("unit"),
                    "device": {"label": d.get("label"), "name": d.get("name")},
                })
        return out

    async def valores(self) -> list[dict[str, Any]]:
        """Os dispositivos da conta com a última leitura de cada variável, numa consulta só:
        [{label, name, valores: {variável: leitura}}]. Variável que nunca publicou não vem.

        Dispensa as 100 leituras por variável que a listagem completa traz (medido com 8
        dispositivos: 8 kB contra 340 kB)."""
        data = await self._get(f"{self.api}/devices/data")
        if not isinstance(data, list):       # não confundir resposta estranha com "conta vazia"
            raise ValueError("Resposta inesperada da plataforma em /api/devices/data.")
        out = []
        for d in data:
            if d.get("label"):
                valores = {}
                for v, p in (d.get("variables") or {}).items():
                    ts_ms = _parse_ts((p or {}).get("timestamp"))
                    if ts_ms is not None:
                        valores[v] = ValuePoint(ts_ms, p.get("value"), p.get("context"))
                out.append({"label": d["label"], "name": d.get("name") or d["label"], "valores": valores})
        return out

    async def conta(self) -> list[dict[str, Any]]:
        """Os dispositivos da conta: [{label, name, leituras}], com `leituras` = {variável:
        instante da última}. É a base do MES: o que existe e quando cada um publicou."""
        return [{"label": d["label"], "name": d["name"],
                 "leituras": {v: p.timestamp_ms for v, p in d["valores"].items()}} for d in await self.valores()]

    async def ultimas_leituras(self) -> dict[str, dict[str, int]]:
        """{dispositivo: {variável: instante da última leitura}} da conta."""
        return {d["label"]: d["leituras"] for d in await self.conta()}

    async def so_le(self, device_label: str) -> bool:
        """A chave só serve para ler? As credenciais de um dispositivo a plataforma mostra a quem
        pode mexer nele (MANAGER e ADMIN) e nega às outras com 403, antes de procurar o dispositivo."""
        try:
            await self._get(f"{self.api}/devices/{quote(device_label, safe='')}/tokens")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 403:
                return True
            if e.response.status_code != 404:
                raise
        return False

    async def criar_token(self, device_label: str, nome: str) -> str:
        """Cria uma credencial do dispositivo e devolve o valor dela, que só aparece aqui.

        Pede uma chave ADMIN do mesmo usuário que criou o dispositivo (de outro, a plataforma
        responde 404). Não tenta de novo sozinho: se só a resposta se perdeu, sobrariam duas."""
        url = f"{self.api}/devices/{quote(device_label, safe='')}/tokens"
        async with httpx.AsyncClient(timeout=self.timeout, verify=_contexto_tls()) as client:
            r = await client.post(url, headers=self._headers(), json={"name": nome})
        r.raise_for_status()
        try:
            return r.json()["token"]
        except (ValueError, KeyError, TypeError):
            raise ValueError("Resposta inesperada da plataforma ao criar o acesso.") from None

    async def get_values(
        self,
        device_label: str,
        variable_label: str,
        start_ms: int | None = None,
        end_ms: int | None = None,
        page_size: int = 5000,
    ) -> list[ValuePoint]:
        """Até `page_size` leituras da janela numa requisição — as MAIS RECENTES, se
        houver mais. Para a janela inteira: `get_values_completos`. Variável que não existe
        no dispositivo devolve lista vazia; dispositivo que não existe, erro 404."""
        url = f"{self.api}/devices/{device_label}/variables/{variable_label}/data"
        return (await self._pagina(url, start_ms, end_ms, page_size, meta=False))[0]

    async def get_values_completos(
        self,
        device_label: str,
        variable_label: str,
        start_ms: int,
        end_ms: int,
        page_size: int = 5000,
    ) -> list[ValuePoint]:
        """TODAS as leituras da janela, em ordem (coletor do MES).

        A rota de histórico devolve só as `limit` leituras MAIS RECENTES da janela e
        só avisa quando se pede `withMeta=1` (`truncated`). Cortada, a janela é
        dividida ao meio até caber — senão o começo dela sumiria calado (com `rpm` a
        cada 2 s, uma fatia de 6 h tem 10.800 leituras)."""
        url = f"{self.api}/devices/{device_label}/variables/{variable_label}/data"
        return await self._janela(url, start_ms, end_ms, page_size)

    async def _janela(self, url: str, start_ms: int, end_ms: int, limite: int,
                      nivel: int = 0) -> list[ValuePoint]:
        pontos, cortada = await self._pagina(url, start_ms, end_ms, limite, meta=True)
        if cortada and end_ms - start_ms > 2000 and nivel < 24:
            meio = (start_ms + end_ms) // 2
            # as datas vão ao segundo e a rota inclui as duas pontas: a leitura da fronteira vem nas duas metades
            unicos = {p.timestamp_ms: p for p in
                      await self._janela(url, start_ms, meio, limite, nivel + 1)
                      + await self._janela(url, meio, end_ms, limite, nivel + 1)}
            return [unicos[t] for t in sorted(unicos)]
        return pontos

    async def _pagina(self, url: str, start_ms: int | None, end_ms: int | None, limite: int,
                      meta: bool) -> tuple[list[ValuePoint], bool]:
        """Uma requisição: (leituras, se a janela tinha mais que `limite`)."""
        params: dict[str, Any] = {"limit": limite}
        if meta:
            params["withMeta"] = 1
        if start_ms is not None:
            params["startDate"] = _ms_to_iso(start_ms)
        if end_ms is not None:
            params["endDate"] = _ms_to_iso(end_ms)
        data = await self._get(url, params)
        # {data: [...], truncated, ...} com withMeta; sem ele, ou antes da v3.10 da plataforma, só a
        # lista: aí, vindo o limite cheio, pode ter havido corte
        items = data if isinstance(data, list) else data.get("data", [])
        cortada = bool(data.get("truncated")) if isinstance(data, dict) else len(items) >= limite
        points: list[ValuePoint] = []
        for item in items:
            ts_ms = _parse_ts(item.get("timestamp"))
            if ts_ms is None:
                continue
            points.append(ValuePoint(
                timestamp_ms=ts_ms,
                value=item.get("value"),
                context=item.get("context"),
            ))
        return points, cortada


def _ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(ts: Any) -> int | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        # epoch (s ou ms)
        return int(ts if ts > 10**11 else ts * 1000)
    if isinstance(ts, str):
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return int(dt.timestamp() * 1000)
        except ValueError:
            return None
    return None
