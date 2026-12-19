"""Retenção dos ciclos brutos.

Com 45 máquinas são ~90 mil leituras de ciclo por dia. Elas servem para o ciclo
real recente (status, OEE estimado, saúde da contagem); depois de muito tempo
só ocupam disco. Peças, paradas, OPs, lotes e refugo NÃO são apagados.

Antes de apagar, o resumo dos ciclos fica gravado no próprio lote (quantos,
médio, mínimo, máximo, desvio) — a genealogia do lote continua completa.
Só saem ciclos de lotes já encerrados antes do corte (ou sem lote).
"""
from __future__ import annotations

import logging

from app.mes import config, lotes
from app.mes.db import agora_ms, get_conn

log = logging.getLogger("mes.retencao")
DIA_MS = 86_400_000
BLOCO = 20_000


def expurgar_processo(agora: int | None = None) -> int:
    """Leituras automáticas do módulo Processo e receitas (as manuais ficam)."""
    from app.mes import processo
    n = processo.expurgar(config.get_int("retencao_processo_dias", 365), agora)
    if n:
        log.info("Retenção: %d leitura(s) de processo automática(s) apagada(s)", n)
    return n


def expurgar_leituras_extrusao(agora: int | None = None) -> int:
    """Leituras cruas de rpm das extrusoras (o kg e as paradas já estão gravados)."""
    from app.mes import extrusao
    n = extrusao.expurgar_leituras(config.get_int("retencao_leituras_dias", 35), agora)
    if n:
        log.info("Retenção: %d leitura(s) de rpm de extrusora apagada(s)", n)
    return n


def corte_ms(agora: int | None = None) -> int | None:
    dias = config.get_int("retencao_ciclos_dias", 400)
    if dias <= 0:
        return None
    return (agora or agora_ms()) - dias * DIA_MS


def expurgar(agora: int | None = None) -> int:
    """Apaga ciclos brutos mais antigos que a retenção. Devolve quantos apagou."""
    corte = corte_ms(agora)
    if corte is None:
        return 0
    total = 0
    while True:
        with get_conn() as c:
            ids = [r[0] for r in c.execute(
                "SELECT x.id FROM ciclos x LEFT JOIN lotes l ON l.id = x.lote_id "
                "WHERE x.ts_ms < ? AND (x.lote_id IS NULL OR l.id IS NULL OR l.fim_ms < ?) LIMIT ?",
                (corte, corte, BLOCO))]
            if not ids:
                break
            marcas = ",".join("?" * len(ids))
            afetados = [r[0] for r in c.execute(
                f"SELECT DISTINCT lote_id FROM ciclos WHERE id IN ({marcas}) AND lote_id IS NOT NULL", ids)]
            lotes.recalcular_lotes(c, afetados)          # grava o resumo enquanto os ciclos existem
            c.execute(f"DELETE FROM ciclos WHERE id IN ({marcas})", ids)
            total += len(ids)
    if total:
        log.info("Retenção: %d ciclo(s) bruto(s) apagado(s) (anteriores a %d dias)",
                 total, config.get_int("retencao_ciclos_dias", 400))
    return total
