"""Previsão de término das OPs e situação da preventiva dos moldes.

Previsão: quanto falta ÷ ritmo. O ritmo vem da produção real da OP nas últimas
horas; sem produção recente, do ciclo padrão × cavidades (teórico) — na extrusora,
da vazão nominal do produto (kg/h). A previsão só existe para OP em produção —
parada/pausada não tem como terminar sozinha.
"""
from __future__ import annotations

import sqlite3

from app.mes import ritmo as nominal
from app.mes.db import agora_ms

JANELA_RITMO_MS = 2 * 3600 * 1000     # produção real das últimas 2 h
MIN_PECAS_RITMO = 1                   # menos que isso, usa o teórico
ATENCAO_PREVENTIVA = 0.9              # 90% do intervalo: avisar


def prever(c: sqlite3.Connection, ordens: list[dict], agora: int | None = None) -> None:
    """Acrescenta em cada OP em produção: previsao_ms, ritmo_h, previsao_base e atrasada."""
    agora = agora or agora_ms()
    rodando = [o for o in ordens if o.get("status") == "em_producao" and o.get("restante")]
    _prever_conjuntos(c, [o for o in rodando if o.get("linhas")], agora)
    rodando = [o for o in rodando if not o.get("linhas")]
    if not rodando:
        return
    ids = [o["id"] for o in rodando]
    ritmo = {r["ordem_id"]: (r["pecas"], r["ini"], r["fim"]) for r in c.execute(
        f"SELECT ordem_id, SUM(pecas) AS pecas, MIN(ref_ms) AS ini, MAX(ts_ms) AS fim FROM contagens "
        f"WHERE ordem_id IN ({','.join('?' * len(ids))}) AND ref_ms >= ? AND pecas > 0 GROUP BY ordem_id",
        [*ids, agora - JANELA_RITMO_MS])}
    for o in rodando:
        pecas_h, base = None, None
        if o["id"] in ritmo:
            pecas, ini, fim = ritmo[o["id"]]
            # o intervalo coberto vai do início do 1º bloco contado até agora (máquina pode ter parado)
            horas = max(agora - min(ini, agora - 15 * 60 * 1000), 15 * 60 * 1000) / 3600000
            if pecas >= MIN_PECAS_RITMO:
                pecas_h, base = pecas / horas, "real"
        if pecas_h is None:
            # a OP em produção está na máquina dela (abrir_execucao grava maquina_id)
            vazao = nominal.vazao_h(c, o.get("maquina_id"), o.get("produto_id"), o.get("unidade"))
            pecas_h = nominal.por_hora(o.get("ciclo_efetivo_s"), o.get("cavidades_efetivas"), o.get("unidade"), vazao)
            base = "teorico"
        if not pecas_h:
            continue
        o["ritmo_h"] = nominal.arredondar_h(pecas_h, o.get("unidade"))
        o["previsao_base"] = base
        o["previsao_ms"] = int(agora + o["restante"] / pecas_h * 3600000)
        _marcar_atraso(o)


def _marcar_atraso(o: dict) -> None:
    prazo = o.get("data_fim_prev")
    if prazo and o.get("previsao_ms"):
        from app.mes import tempo
        fim_do_prazo = tempo.parse_local(str(prazo)[:10]) + 86400000      # vale até o fim do dia
        o["atrasada"] = o["previsao_ms"] > fim_do_prazo


def _prever_conjuntos(c: sqlite3.Connection, ops: list[dict], agora: int) -> None:
    """OP de vários moldes: cada peça tem o seu ritmo; a OP termina quando a peça
    mais lenta terminar. ritmo_h da OP = conjuntos/h (o da peça gargalo)."""
    if not ops:
        return
    from app.mes.conjunto import CASA_CONTAGEM
    ids = [o["id"] for o in ops]
    ritmo = {(r["ordem_id"], r["linha_id"]): (r["pecas"], r["ini"]) for r in c.execute(
        f"SELECT l.ordem_id, l.id AS linha_id, SUM(k.pecas) AS pecas, MIN(k.ref_ms) AS ini "
        f"FROM ordem_moldes l JOIN contagens k ON k.ordem_id = l.ordem_id AND {CASA_CONTAGEM} "
        f"WHERE l.ordem_id IN ({','.join('?' * len(ids))}) AND k.ref_ms >= ? AND k.pecas > 0 "
        f"GROUP BY l.ordem_id, l.id", [*ids, agora - JANELA_RITMO_MS])}
    for o in ops:
        fim, conj_h, bases = None, None, set()
        for l in o["linhas"]:
            pecas_h, base = None, None
            if (o["id"], l["id"]) in ritmo:
                pecas, ini = ritmo[(o["id"], l["id"])]
                horas = max(agora - min(ini, agora - 15 * 60 * 1000), 15 * 60 * 1000) / 3600000
                if pecas >= MIN_PECAS_RITMO:
                    pecas_h, base = pecas / horas, "real"
            if pecas_h is None:
                pecas_h, base = nominal.por_hora(l.get("ciclo_s"), l.get("cavidades")), "teorico"
            l["ritmo_h"], l["previsao_base"] = (nominal.arredondar_h(pecas_h), base) if pecas_h else (None, None)
            if not l.get("restante_pecas"):
                continue                         # esta peça já fechou a quantidade
            if not pecas_h:
                fim = None
                break                            # sem ritmo numa peça: não dá para prever a OP
            l["previsao_ms"] = int(agora + l["restante_pecas"] / pecas_h * 3600000)
            fim = max(fim or 0, l["previsao_ms"])
            conj = pecas_h / l["pecas_por_conjunto"]
            conj_h = conj if conj_h is None else min(conj_h, conj)
            bases.add(base)
        if fim:
            o["previsao_ms"], o["ritmo_h"] = fim, nominal.arredondar_h(conj_h)
            o["previsao_base"] = "teorico" if "teorico" in bases else "real"
            _marcar_atraso(o)


def preventiva(m: dict) -> dict:
    """Situação da preventiva de um molde: ok | atencao | vencida | sem_plano."""
    intervalo = m.get("manut_intervalo_ciclos")
    desde = max(0, int(m.get("ciclos_acumulados") or 0) - int(m.get("ciclos_ultima_manut") or 0))
    if not intervalo:
        return {"batidas_desde": desde, "pct": None, "situacao": "sem_plano", "faltam": None}
    pct = desde / intervalo
    situacao = "vencida" if pct >= 1 else "atencao" if pct >= ATENCAO_PREVENTIVA else "ok"
    return {"batidas_desde": desde, "pct": round(pct * 100, 1), "situacao": situacao,
            "faltam": max(0, intervalo - desde)}
