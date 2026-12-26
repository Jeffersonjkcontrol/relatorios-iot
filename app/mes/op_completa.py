"""OP completa no painel: avisa a máquina quando a OP dela chega à quantidade planejada.

O aviso vai no device do painel, pela mesma conexão do nome do crachá (cracha.py, que entrega):

    v1.6/devices/<painel>/op_completa   {"value": 1, "context": {"op_rfid": "1234", "planejado": 500, "boas": 500}}
                                        {"value": 0, "context": {"op_rfid": "1234", "planejado": 500, "boas": 120}}

O contrato com o firmware:
- o value é a situação da OP, não um evento: 1 é completa; 0, ainda não, ou deixou de estar
  (refugo lançado depois, quantidade aumentada). O mesmo aviso pode chegar mais de uma vez;
- o número vai como o cartão o trouxe: o painel compara com o último cartão de OP lido e
  descarta o aviso de outra OP;
- o aviso nunca é retido. Quem repete é o Nexus, quando o painel volta e quando o cartão
  passa de novo.

`boas` é a conta das telas: o que foi produzido, menos o refugo. Se a OP roda em mais de uma
máquina, soma todas, e todas são avisadas. Em OP de conjunto, conta a peça da máquina. OP sem
quantidade planejada não tem o que avisar. O aviso não encerra a OP.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field

from app.mes import config, ordens, unidades
from app.mes.db import get_conn

VAR_OP, VAR_COMPLETA, VAR_STATUS = "op_rfid", "op_completa", "status"     # combinados com o firmware do painel


@dataclass(frozen=True)
class Situacao:
    """A OP de uma máquina. Entre duas iguais só mudaram as peças boas, e isso não é novidade."""
    numero: str
    planejado: float
    completa: bool
    boas: float = field(compare=False)


# ------------------------------------------------------------- contrato com o painel
def montar_aviso(op: Situacao) -> bytes:
    contexto = {VAR_OP: op.numero, "planejado": op.planejado, "boas": op.boas}
    return json.dumps({"value": int(op.completa), "context": contexto}, ensure_ascii=False).encode("utf-8")


def ligou(corpo: bytes) -> bool:
    """O painel publica status 1 ao conectar; o 0 é o broker que publica quando ele some."""
    try:
        lido = json.loads(corpo)
    except (ValueError, RecursionError):
        return False
    return (lido.get("value") if isinstance(lido, dict) else lido) == 1


# ------------------------------------------------------------- a situação de cada máquina
def das_maquinas() -> dict[str, Situacao]:
    """{label do painel: a OP que está na máquina dele}, só das que têm quantidade planejada."""
    plataforma = config.get("plataforma")
    with get_conn() as c:
        abertas = c.execute(
            "SELECT p.label, e.maquina_id, e.ordem_id, (SELECT s.contexto FROM sinais s WHERE s.maquina_id = e.maquina_id "
            "AND s.variavel = 'op' ORDER BY s.ts_ms DESC LIMIT 1) AS cartao FROM cracha_paineis p "
            "JOIN maquinas m ON m.codigo = p.label AND m.plataforma = ? AND m.ativo = 1 "
            "JOIN ordem_execucoes e ON e.maquina_id = m.id AND e.fim_ms IS NULL", (plataforma,)).fetchall()
        situacoes = {r["label"]: _situacao(c, r["ordem_id"], r["maquina_id"], _numero_no_cartao(r["cartao"]))
                     for r in abertas}
    return {label: op for label, op in situacoes.items() if op}


def do_cartao(label: str, numero: str) -> Situacao | None:
    """A OP do cartão que o painel acabou de ler. Com o MES pausado a contagem está velha: não responde."""
    if not config.mes_ativo():
        return None
    plataforma = config.get("plataforma")
    with get_conn() as c:
        r = c.execute("SELECT m.id AS maquina_id, o.id AS ordem_id FROM maquinas m JOIN ordens o ON o.numero = ? "
                      "WHERE m.codigo = ? AND m.plataforma = ? AND m.ativo = 1",
                      (numero.strip(), label, plataforma)).fetchone()
        return _situacao(c, r["ordem_id"], r["maquina_id"], numero) if r else None


def _situacao(c: sqlite3.Connection, ordem_id: int, maquina_id: int, no_cartao: str) -> Situacao | None:
    o = ordens._obter(c, ordem_id)
    numero = no_cartao if no_cartao.strip().lower() == o["numero"].lower() else o["numero"]
    peca = next((l for l in o["linhas"] if l["maquina_id"] == maquina_id), None)          # OP de conjunto
    planejado, boas = (peca["necessarias"], peca["boas"]) if peca else (o["quantidade"], o["qtd_boas"])
    if not planejado:
        return None
    return Situacao(numero, planejado, unidades.progresso(boas, planejado)[1], boas)


def _numero_no_cartao(contexto: str | None) -> str:
    lido = json.loads(contexto) if contexto else None
    return str(lido.get(VAR_OP) or "") if isinstance(lido, dict) else ""
