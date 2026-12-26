"""Ritmo nominal: quanto a máquina deveria produzir por hora, pelo cadastro.

Uma regra só para OEE, previsão, PCP e custos:

- peça (injetora): 3600 ÷ ciclo padrão × cavidades;
- kg (extrusora): a vazão nominal (kg/h) do produto naquela extrusora
  (`extrusao.vazao_nominal`, cadastro de vazões), que chega em `vazao_h`: o OEE a
  busca por máquina e produto; previsão, PCP e custos por OP, com `vazao_h()`. Sem
  vazão as funções devolvem None e cada tela mostra "sem vazão nominal", como já faz
  com "sem ciclo padrão". Produto em kg fora de uma extrusora não tem vazão.

A ordem das operações é a mesma das contas que existiam em cada lugar, para os
números das injetoras não mudarem nem na última casa. A produção por operador soma
o mesmo tempo ideal dentro do SQL (`operadores._medir`), com as mesmas regras.

No que já foi produzido (OEE e operador), as cavidades de cada contagem são as do
cadastro: OP, molde ou produto. A OP que nasce do cartão não tem nenhum dos três:
valem as que o painel informava naquela hora e, sem elas, as da máquina
(`SQL_CAVIDADES`, a mesma ordem que a ingestão usa para contar peças).

O molde é o da OP (`sql_molde`). Na OP de conjunto cada máquina roda uma peça, com
o molde dela: valem o ciclo e as cavidades desse molde, nunca os do primeiro da
lista, que é o que fica em `ordens.molde_id`.
"""
from __future__ import annotations

import sqlite3

from app.mes import unidades

# Para uma consulta com contagens k, máquina q, ordem o, produto pr e molde m (o de `sql_molde`)
SQL_CONJUNTO = "EXISTS (SELECT 1 FROM ordem_moldes WHERE ordem_id = o.id)"
# O ciclo do produto não serve para o conjunto: um número só não vale para peças de moldes diferentes
SQL_CICLO_PRODUTO = f"CASE WHEN NOT {SQL_CONJUNTO} THEN pr.ciclo_padrao_s END"
SQL_CICLO = f"COALESCE(o.ciclo_padrao_s, m.ciclo_padrao_s, {SQL_CICLO_PRODUTO})"
SQL_CAVIDADES = """MAX(1, COALESCE(o.cavidades, m.cavidades, pr.cavidades,
    (SELECT CASE WHEN ROUND(s.valor) BETWEEN 1 AND 128 THEN CAST(ROUND(s.valor) AS INTEGER) END FROM sinais s
      WHERE s.maquina_id = k.maquina_id AND s.variavel = 'cavidade' AND s.ts_ms <= k.ref_ms
      ORDER BY s.ts_ms DESC LIMIT 1), q.cavidades_padrao, 1))"""


def sql_molde(x: str = "k") -> str:
    """O molde de cada linha de `x` (contagens ou lotes) da ordem o. No conjunto, a mesma regra do
    `conjunto.py`: o que ficou gravado nela, se for de uma das peças; senão, o da peça desta máquina."""
    return f"""COALESCE(CASE WHEN {SQL_CONJUNTO} THEN COALESCE(
        (SELECT molde_id FROM ordem_moldes WHERE ordem_id = o.id AND molde_id = {x}.molde_id),
        (SELECT molde_id FROM ordem_moldes WHERE ordem_id = o.id AND maquina_id = {x}.maquina_id))
        ELSE o.molde_id END, {x}.molde_id)"""


def vazao_h(c: sqlite3.Connection, maquina_id: int | None, produto_id: int | None, unidade) -> float | None:
    """kg/h nominal de uma OP em kg na extrusora: a vazão do produto nela, senão o padrão dela.
    None para peça, para máquina que não é extrusora e sem vazão cadastrada."""
    if unidades.tipo(unidade) != unidades.KG or not maquina_id:
        return None
    m = c.execute("SELECT tipo FROM maquinas WHERE id = ?", (maquina_id,)).fetchone()
    if not m or m["tipo"] != "extrusora":
        return None
    from app.mes import extrusao        # aqui dentro: extrusao puxa ingestão e ordens
    return extrusao.vazao_nominal(c, maquina_id, produto_id)


def por_hora(ciclo_s, cavidades=None, unidade=unidades.PC, vazao_h=None) -> float | None:
    """Unidades por hora (peças/h ou kg/h); None = sem referência cadastrada."""
    if unidades.tipo(unidade) == unidades.KG:
        return vazao_h or None
    if not ciclo_s:
        return None
    return 3600 / ciclo_s * (cavidades or 1)


def tempo_ideal_s(quantidade, ciclo_s, cavidades=None, unidade=unidades.PC, vazao_h=None) -> float | None:
    """Segundos que a quantidade levaria no ritmo nominal (base da Performance do OEE)."""
    if unidades.tipo(unidade) == unidades.KG:
        return quantidade / vazao_h * 3600 if vazao_h else None
    if not ciclo_s:
        return None
    return quantidade / max(1, cavidades or 1) * ciclo_s


def falta(unidade) -> str:
    """O que falta cadastrar para existir o ritmo nominal."""
    return "vazão nominal" if unidades.tipo(unidade) == unidades.KG else "ciclo padrão"


def arredondar_h(valor, unidade=unidades.PC):
    """Ritmo para mostrar: peças/h inteiro (como sempre foi); kg/h com 1 casa."""
    if not valor:
        return None
    return round(valor, 1) if unidades.tipo(unidade) == unidades.KG else round(valor)
