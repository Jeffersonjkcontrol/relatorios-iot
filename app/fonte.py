"""De onde as telas OEE e Paradas do menu tiram os dados: as máquinas do MES, com ele ativo; sem ele, as da
conta na plataforma. As duas listas têm o mesmo formato, o do filtro da tela: [{id, nome}]."""
from __future__ import annotations

from app.clients import PlatformClient, make_client
from app.config import settings
from app.mes import cadastros
from app.mes.config import SEM_CHAVE


class MaquinaDesconhecida(ValueError):
    pass


def _conferir(maquinas: list[dict], escolhida: str | None, onde: str) -> list[dict]:
    if escolhida and escolhida not in {m["id"] for m in maquinas}:
        raise MaquinaDesconhecida(f"Máquina não encontrada {onde}.")
    return maquinas


def maquinas_do_mes(escolhida: str = "") -> list[dict]:
    """`escolhida`: o id que a tela mandou ("" = todas)."""
    return _conferir([{"id": str(m["id"]), "nome": m["nome"]} for m in cadastros.listar_maquinas(so_ativas=True)],
                     escolhida, "no MES")


async def plataforma(platform: str, escolhida: str | None = "") -> tuple[PlatformClient, list[dict]]:
    """A conexão com a plataforma e as máquinas da conta."""
    base_url, token = settings.platform(platform)
    if not token:
        raise ValueError(SEM_CHAVE)
    client = make_client(platform, base_url, token)
    maquinas = [{"id": d["label"], "nome": d.get("name") or d["label"]}
                for d in await client.list_devices() if d.get("label")]
    return client, _conferir(maquinas, escolhida, "na plataforma")
