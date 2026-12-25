"""Análise de paradas: a tela Paradas do menu e o PDF dela.

Com o MES ativo, as paradas são as dele, as mesmas da Fábrica: o motivo do cartão ou apontado na
tela, o funcionário, a OP e só as máquinas da coleta (a extrusora também).

Sem o MES, são reconstruídas das leituras da plataforma, máquina por máquina:
- `parada`   (0/1)  1 = máquina parada, 0 = rodando (marca o início e o fim do evento)
- `maq_rfid`        cartão do MOTIVO da parada
- `fun_rfid`        crachá do FUNCIONÁRIO que está na máquina

`build_stop_events` é uma função pura (testável sem API). Os totais saem todos de
`producao.somar_paradas`, para a tela, o PDF, a Fábrica e a IA darem o mesmo número.
"""
from __future__ import annotations

import asyncio

from app.cadastros import codigos_da_classe
from app.clients import make_client
from app.clients.base import ValuePoint
from app.config import PLATFORMS, settings
from app.mes import cadastros, producao
from app.mes import config as mes_config
from app.mes.ingestao import Ponto, codigo_do_ponto

VAR_PARADA, VAR_MOTIVO, VAR_FUNCIONARIO = "parada", "maq_rfid", "fun_rfid"
# Tolerância pra associar o cartão do motivo fora da janela exata da parada
TOLERANCIA_MOTIVO_MS = 2 * 60 * 1000       # 2 minutos
# Idade máxima do crachá para considerar o funcionário na máquina
MAX_IDADE_FUNCIONARIO_MS = 24 * 3600 * 1000  # 24 horas


class MaquinaDesconhecida(ValueError):
    pass


def _norm_bool(v) -> bool | None:
    """Converte o value da variável `parada` em bool (1/0). None se não numérico."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v >= 0.5
    return None


def _cartoes(pontos: list[ValuePoint], papel: str, variavel: str) -> list[tuple[int, str]]:
    """(instante, código) de cada cartão batido. O código vem no contexto; no firmware antigo, no valor."""
    lidos = [(p.timestamp_ms, codigo_do_ponto(Ponto(p.timestamp_ms, p.value, p.context), papel, variavel)) for p in pontos]
    return sorted((ts, codigo) for ts, codigo in lidos if codigo)


def build_stop_events(
    parada_points: list[ValuePoint],
    motivos: list[tuple[int, str]],
    funcionarios: list[tuple[int, str]],
    start_ms: int,
    end_ms: int,
) -> list[dict]:
    """Reconstrói os eventos de parada a partir das transições de `parada`.

    `motivos` e `funcionarios`: (instante, código) de cada cartão, em ordem. Devolve os eventos com
    inicio_ms, fim_ms (None = em andamento), motivo_codigo e funcionario_codigo. A série que já
    começa parada tem o início na borda da janela.
    """
    # ---- 1) Janelas de parada pelas transições ----
    eventos: list[dict] = []
    estado: bool | None = None
    inicio: int | None = None
    for p in sorted(parada_points, key=lambda p: p.timestamp_ms):
        b = _norm_bool(p.value)
        if b is None or b == estado:
            continue
        if b:
            inicio = start_ms if estado is None else p.timestamp_ms
        elif inicio is not None:
            eventos.append({"inicio_ms": inicio, "fim_ms": p.timestamp_ms})
            inicio = None
        estado = b
    if inicio is not None:
        eventos.append({"inicio_ms": inicio, "fim_ms": None})

    # ---- 2) Motivo: o cartão mais perto do início, dentro da parada ± tolerância; um cartão vale uma vez ----
    usados: set[int] = set()
    for ev in eventos:
        fim = ev["fim_ms"] if ev["fim_ms"] is not None else end_ms
        perto = [(abs(ts - ev["inicio_ms"]), i) for i, (ts, _) in enumerate(motivos)
                 if i not in usados and ev["inicio_ms"] - TOLERANCIA_MOTIVO_MS <= ts <= fim + TOLERANCIA_MOTIVO_MS]
        ev["motivo_codigo"] = None
        if perto:
            i = min(perto)[1]
            usados.add(i)
            ev["motivo_codigo"] = motivos[i][1]
        # ---- 3) Funcionário: o último crachá antes do fim, com no máximo 24 h ----
        na_maquina = [codigo for ts, codigo in funcionarios if fim - MAX_IDADE_FUNCIONARIO_MS <= ts <= fim]
        ev["funcionario_codigo"] = na_maquina[-1] if na_maquina else None
    return eventos


async def da_plataforma(platform: str, ini_ms: int, fim_ms: int, device: str | None = None, limite: int = 300) -> dict:
    """As paradas lidas direto da plataforma, no formato de `producao.somar_paradas` + `maquinas`."""
    base_url, token = settings.platform(platform)
    if not token:
        raise ValueError(mes_config.SEM_CHAVE)
    client = make_client(platform, base_url, token)
    maquinas = [{"id": d["label"], "nome": d.get("name") or d["label"]}
                for d in await client.list_devices() if d.get("label")]
    alvo = [m for m in maquinas if not device or m["id"] == device]
    if device and not alvo:
        raise MaquinaDesconhecida("Máquina não encontrada na plataforma.")
    liberacao = codigos_da_classe("producao")        # o cartão que libera a máquina não é motivo

    async def serie(label: str, variavel: str) -> list[ValuePoint]:
        try:
            return await client.get_values(label, variavel, ini_ms, fim_ms, page_size=5000)
        except Exception:
            return []  # variável inexistente nesta máquina -> vazio, sem erro

    async def uma(m: dict) -> list[dict]:
        paradas, motivos, funcionarios = await asyncio.gather(
            *[serie(m["id"], v) for v in (VAR_PARADA, VAR_MOTIVO, VAR_FUNCIONARIO)])
        batidas = [b for b in _cartoes(motivos, "motivo", VAR_MOTIVO) if b[1] not in liberacao]
        return [{"id": None, "maquina_id": m["id"], "maquina_nome": m["nome"], "ordem_numero": None,
                 "motivo_origem": "rfid" if ev["motivo_codigo"] else None, **ev}
                for ev in build_stop_events(paradas, batidas, _cartoes(funcionarios, "funcionario", VAR_FUNCIONARIO),
                                            ini_ms, fim_ms)]

    linhas = [ev for eventos in await asyncio.gather(*[uma(m) for m in alvo]) for ev in eventos]
    linhas.sort(key=lambda ev: -ev["inicio_ms"])     # as mais recentes primeiro
    return {"maquinas": maquinas, **producao.somar_paradas(linhas, ini_ms, fim_ms, limite)}


def _do_mes(p: dict, maquina: str, limite: int) -> dict:
    maquinas = [{"id": str(m["id"]), "nome": m["nome"]} for m in cadastros.listar_maquinas(so_ativas=True)]
    if maquina and maquina not in {m["id"] for m in maquinas}:
        raise MaquinaDesconhecida("Máquina não encontrada no MES.")
    return {"maquinas": maquinas,
            **producao.paradas(p["ini_ms"], p["fim_ms"], int(maquina) if maquina else None, limite)}


async def analisar(periodo: str = "7d", maquina: str = "", limite: int = 300) -> dict:
    """O que a tela e o PDF mostram. `maquina`: o id que veio em `maquinas` ("" = todas); `limite`: quantos
    eventos listar (os totais são sempre do período inteiro)."""
    p = await asyncio.to_thread(producao.resolver_periodo, periodo)
    if mes_config.mes_ativo():
        fonte, d = "mes", await asyncio.to_thread(_do_mes, p, maquina, limite)
    else:
        fonte, d = "plataforma", await da_plataforma(PLATFORMS[0]["id"], p["ini_ms"], p["ate_ms"], maquina, limite)
    return {"fonte": fonte, "periodo": p, "maquina": next((m["nome"] for m in d["maquinas"] if m["id"] == maquina), ""), **d}
