"""Previsão de término das OPs e situação da preventiva dos moldes.

Previsão: quanto falta ÷ ritmo. O ritmo vem da produção real da OP nas últimas
horas; sem produção recente, do ciclo padrão × cavidades (teórico). A previsão só
existe para OP em produção — parada/pausada não tem como terminar sozinha.
"""
from __future__ import annotations

import sqlite3

from app.mes.db import agora_ms

JANELA_RITMO_MS = 2 * 3600 * 1000     # produção real das últimas 2 h
MIN_PECAS_RITMO = 1                   # menos que isso, usa o teórico
ATENCAO_PREVENTIVA = 0.9              # 90% do intervalo: avisar


def prever(c: sqlite3.Connection, ordens: list[dict], agora: int | None = None) -> None:
    """Acrescenta em cada OP em produção: previsao_ms, ritmo_h, previsao_base e atrasada."""
    agora = agora or agora_ms()
    rodando = [o for o in ordens if o.get("status") == "em_producao" and o.get("restante")]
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
        if pecas_h is None and o.get("ciclo_efetivo_s"):
            pecas_h, base = 3600 / o["ciclo_efetivo_s"] * (o.get("cavidades_efetivas") or 1), "teorico"
        if not pecas_h:
            continue
        o["ritmo_h"] = round(pecas_h)
        o["previsao_base"] = base
        o["previsao_ms"] = int(agora + o["restante"] / pecas_h * 3600000)
        prazo = o.get("data_fim_prev")
        if prazo:
            from app.mes import tempo
            fim_do_prazo = tempo.parse_local(str(prazo)[:10]) + 86400000      # vale até o fim do dia
            o["atrasada"] = o["previsao_ms"] > fim_do_prazo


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
