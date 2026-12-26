"""Retenção dos ciclos brutos.

Com 45 máquinas são ~90 mil leituras de ciclo por dia. Elas servem para o ciclo
real recente (status, OEE estimado, saúde da contagem); depois de muito tempo
só ocupam disco. Peças, paradas, OPs, lotes e refugo NÃO são apagados.

Antes de apagar, o resumo dos ciclos fica gravado no próprio lote (quantos,
médio, típico, mínimo, máximo, desvio) — a genealogia do lote continua completa.
Só saem ciclos de lotes já encerrados antes do corte (ou sem lote).
"""
from __future__ import annotations

import logging

from app.mes import config, lotes
from app.mes.db import agora_ms, get_conn

log = logging.getLogger("mes.retencao")
DIA_MS = 86_400_000
BLOCO = 20                      # lotes por vez: cerca de 20 mil ciclos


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
            # o lote sai inteiro: cortado no meio, o resumo dele seria refeito só com os ciclos que sobraram
            ids = [r[0] for r in c.execute(
                "SELECT id FROM lotes WHERE fim_ms < ? AND EXISTS (SELECT 1 FROM ciclos WHERE lote_id = lotes.id) "
                "LIMIT ?", (corte, BLOCO))]
            if not ids:
                break
            lotes.recalcular_lotes(c, ids)               # grava o resumo enquanto os ciclos existem
            total += c.execute(f"DELETE FROM ciclos WHERE lote_id IN ({','.join('?' * len(ids))})", ids).rowcount
    with get_conn() as c:
        total += c.execute("DELETE FROM ciclos WHERE lote_id IS NULL AND ts_ms < ?", (corte,)).rowcount
    if total:
        log.info("Retenção: %d ciclo(s) bruto(s) apagado(s) (anteriores a %d dias)",
                 total, config.get_int("retencao_ciclos_dias", 400))
    return total
