"""MRP — necessidade de matéria-prima (módulo MRP e compras).

Para cada matéria-prima, uma linha do tempo:
- começa no saldo do estoque;
- sai o que as OPs abertas ainda vão consumir (falta produzir × ficha da OP), na
  data em que a OP começa pelo PCP (sem PCP: agora — a conta conservadora);
- sai o que os pedidos de venda ainda não viraram OP (× ficha atual), no prazo
  do pedido (só com o módulo Pedidos);
- entra o que as compras em aberto ainda vão entregar, na data prevista.

Ruptura = primeiro instante em que o saldo projetado fica abaixo do mínimo.
"Pedir até" = ruptura − prazo de entrega do fornecedor. Sugestão de compra =
o que falta para o saldo final voltar ao mínimo, arredondado para cima no
múltiplo de compra.
"""
from __future__ import annotations

import math
import sqlite3
from datetime import timedelta

from app.mes import compras, ordens, tempo
from app.mes.cadastros import _decimal, _inteiro
from app.mes.db import agora_ms, get_conn

DIA_MS = 86_400_000
_EPS = 1e-4
SITUACOES = {"comprar_ja": "Comprar já", "planejar": "Comprar até a data", "compra_tarde": "Compra chega tarde",
             "ok": "Coberto"}


def _dia_ms(dia: str | None, padrao: int) -> int:
    if not dia:
        return padrao
    try:
        return max(padrao, tempo.parse_local(str(dia)[:10]))
    except ValueError:
        return padrao


def _fatores(c: sqlite3.Connection, sql: str, arg) -> list[tuple[int, float]]:
    return [(m["mp_id"], m["quantidade"] * (1 + (m["perda_pct"] or 0) / 100)) for m in c.execute(sql, (arg,))]


def _demandas(c: sqlite3.Connection, agora: int) -> tuple[dict[int, list], list[str]]:
    """{mp_id: [(ts_ms, quantidade, descrição)]} e a lista de produtos sem ficha."""
    from app.modulos import registro
    inicio_pcp: dict[int, int] = {}
    if registro.liberado("pcp"):
        from app.mes import pcp
        p = pcp.programar(agora)
        for m in p["maquinas"]:
            for b in m["ops"]:
                if b["inicio_ms"]:
                    inicio_pcp[b["ordem_id"]] = b["inicio_ms"]
    dem: dict[int, list] = {}
    sem_ficha: set[str] = set()
    for o in c.execute(f"SELECT o.id, o.numero, o.produto_id, o.quantidade, o.qtd_produzida, o.qtd_refugo, "
                       f"p.codigo AS produto_codigo FROM ordens o JOIN produtos p ON p.id = o.produto_id "
                       f"WHERE o.status IN ({','.join('?' * len(ordens.ABERTAS))}) AND o.quantidade > 0",
                       ordens.ABERTAS).fetchall():
        falta = max(0, o["quantidade"] - max(0, o["qtd_produzida"] - o["qtd_refugo"]))
        if not falta:
            continue
        mats = _fatores(c, "SELECT mp_id, quantidade, perda_pct FROM ordem_materiais WHERE ordem_id = ?", o["id"]) or \
            _fatores(c, "SELECT mp_id, quantidade, perda_pct FROM ficha_itens WHERE produto_id = ?", o["produto_id"])
        if not mats:
            sem_ficha.add(o["produto_codigo"])
        ts = inicio_pcp.get(o["id"], agora)
        for mp_id, fator in mats:
            dem.setdefault(mp_id, []).append((ts, falta * fator, f"OP {o['numero']}"))
    if registro.liberado("pedidos"):
        from app.mes import pedidos
        prazos = {r["id"]: (r["numero"], r["data_entrega"]) for r in c.execute(
            "SELECT id, numero, data_entrega FROM pedidos WHERE cancelado = 0")}
        for i in c.execute(pedidos._SQL_ITENS + " JOIN pedidos pe ON pe.id = i.pedido_id WHERE pe.cancelado = 0"):
            sem_op = i["quantidade"] - max(i["em_ops"], i["entregue"])
            if sem_op <= _EPS:
                continue
            mats = _fatores(c, "SELECT mp_id, quantidade, perda_pct FROM ficha_itens WHERE produto_id = ?",
                            i["produto_id"])
            if not mats:
                sem_ficha.add(i["produto_codigo"])
            numero, prazo_pedido = prazos[i["pedido_id"]]
            ts = _dia_ms(i["data_entrega"] or prazo_pedido, agora)
            for mp_id, fator in mats:
                dem.setdefault(mp_id, []).append((ts, sem_op * fator, f"pedido {numero} (sem OP)"))
    return dem, sorted(sem_ficha)


def calcular(agora: int | None = None) -> dict:
    agora = agora or agora_ms()
    hoje = tempo.ms_para_dt(agora).date()
    with get_conn() as c:
        dem, sem_ficha = _demandas(c, agora)
        sup = compras.a_receber(c)
        saldos = {r[0]: r[1] for r in c.execute(
            "SELECT item_id, SUM(quantidade) FROM estoque_movimentos WHERE item_tipo = 'mp' GROUP BY 1")}
        ultimo = {r[0]: r[1] for r in c.execute(
            "SELECT i.mp_id, r.preco_unitario FROM compra_recebimentos r JOIN compra_itens i ON i.id = r.item_id "
            "WHERE r.preco_unitario IS NOT NULL ORDER BY r.ts_ms")}
        mps = c.execute("SELECT m.*, f.nome AS fornecedor_nome FROM materias_primas m "
                        "LEFT JOIN fornecedores f ON f.id = m.fornecedor_id ORDER BY m.codigo COLLATE NOCASE").fetchall()
    itens = []
    for m in mps:
        mid = m["id"]
        demandas = dem.get(mid, [])
        entradas = sup.get(mid, [])
        saldo = round(saldos.get(mid) or 0.0, 4)
        if not m["ativo"] and not demandas and not entradas and abs(saldo) < _EPS:
            continue
        minimo = m["estoque_minimo"] or 0.0
        eventos_ = [(ts, -q, d) for ts, q, d in demandas] + \
                   [(_dia_ms(prev, agora), q, f"compra {num}") for prev, q, num in entradas]
        eventos_.sort(key=lambda e: (e[0], -e[1]))          # no mesmo instante, a entrada conta antes
        corrente, ruptura = saldo, (agora if saldo < minimo - _EPS else None)
        for ts, q, _ in eventos_:
            corrente += q
            if ruptura is None and corrente < minimo - _EPS:
                ruptura = ts
        nec_ops = sum(q for _, q, d in demandas if d.startswith("OP "))
        nec_ped = sum(q for _, q, d in demandas if not d.startswith("OP "))
        em_compra = sum(q for _, q, _n in entradas)
        projetado = saldo - nec_ops - nec_ped + em_compra
        sugestao = max(0.0, minimo - projetado)
        if sugestao > _EPS and m["lote_compra"]:
            sugestao = math.ceil(sugestao / m["lote_compra"] - 1e-9) * m["lote_compra"]
        prazo = m["prazo_compra_dias"] or 0
        pedir_ate = None
        if ruptura is not None:
            pedir_ate = (tempo.ms_para_dt(ruptura).date() - timedelta(days=prazo)).isoformat()
        if sugestao > _EPS:
            situacao = "comprar_ja" if pedir_ate is None or pedir_ate <= hoje.isoformat() else "planejar"
        elif ruptura is not None:
            situacao = "compra_tarde"
        else:
            situacao = "ok"
        itens.append({
            "mp_id": mid, "codigo": m["codigo"], "descricao": m["descricao"], "unidade": m["unidade"],
            "tipo": m["tipo"], "fornecedor_id": m["fornecedor_id"], "fornecedor": m["fornecedor_nome"] or "",
            "saldo": saldo, "necessidade_ops": round(nec_ops, 4), "necessidade_pedidos": round(nec_ped, 4),
            "em_compra": round(em_compra, 4), "minimo": m["estoque_minimo"], "projetado": round(projetado, 4),
            "sugestao": round(sugestao, 4), "ruptura_ms": ruptura, "pedir_ate": pedir_ate,
            "prazo_compra_dias": m["prazo_compra_dias"], "lote_compra": m["lote_compra"],
            "custo_unitario": m["custo_unitario"], "ultimo_preco": ultimo.get(mid),
            "situacao": situacao, "situacao_rotulo": SITUACOES[situacao],
            "eventos": [{"ts_ms": ts, "quantidade": round(q, 4), "origem": d} for ts, q, d in eventos_[:50]],
        })
    ordem = {"comprar_ja": 0, "compra_tarde": 1, "planejar": 2, "ok": 3}
    itens.sort(key=lambda i: (ordem[i["situacao"]], i["ruptura_ms"] or 2 ** 62, i["codigo"].lower()))
    return {"agora": agora, "itens": itens, "sem_ficha": sem_ficha,
            "resumo": {s: sum(1 for i in itens if i["situacao"] == s) for s in SITUACOES}}


def definir_parametros(mp_id: int, dados: dict) -> None:
    """Prazo de entrega do fornecedor e múltiplo de compra da matéria-prima."""
    prazo = _inteiro(dados.get("prazo_compra_dias"), "Prazo de entrega (dias)", 0) \
        if str(dados.get("prazo_compra_dias") or "").strip() != "" else None
    lote = _decimal(str(dados.get("lote_compra") or "").replace(",", "."), "Múltiplo de compra", 0) \
        if str(dados.get("lote_compra") or "").strip() != "" else None
    with get_conn() as c:
        if c.execute("UPDATE materias_primas SET prazo_compra_dias = ?, lote_compra = ? WHERE id = ?",
                     (prazo, lote or None, int(mp_id))).rowcount == 0:
            raise ValueError("Matéria-prima não encontrada.")


def gerar_compras(itens: list, usuario: str = "") -> list[int]:
    """Transforma as sugestões escolhidas em pedidos de compra — um por fornecedor."""
    if not isinstance(itens, list) or not itens:
        raise ValueError("Escolha ao menos uma matéria-prima.")
    hoje = tempo.ms_para_dt(agora_ms()).date()
    grupos: dict[int, list] = {}
    with get_conn() as c:
        for it in itens:
            m = c.execute("SELECT * FROM materias_primas WHERE id = ?", (int(it.get("mp_id") or 0),)).fetchone()
            if not m:
                raise ValueError("Matéria-prima não encontrada.")
            qtd = _decimal(str(it.get("quantidade") or "").replace(",", "."), f"Quantidade de {m['codigo']}",
                           obrigatorio=True)
            if qtd <= 0:
                raise ValueError(f"{m['codigo']}: quantidade precisa ser maior que zero.")
            if not m["fornecedor_id"]:
                raise ValueError(f"{m['codigo']} não tem fornecedor: defina em Configurações → Matérias-primas.")
            preco = c.execute("SELECT r.preco_unitario FROM compra_recebimentos r JOIN compra_itens i "
                              "ON i.id = r.item_id WHERE i.mp_id = ? AND r.preco_unitario IS NOT NULL "
                              "ORDER BY r.ts_ms DESC LIMIT 1", (m["id"],)).fetchone()
            grupos.setdefault(m["fornecedor_id"], []).append(
                {"mp_id": m["id"], "quantidade": qtd, "prazo": m["prazo_compra_dias"] or 0,
                 "preco_unitario": preco[0] if preco else m["custo_unitario"]})
    ids = []
    for fornecedor_id, linhas in grupos.items():
        prazo = max(x["prazo"] for x in linhas)
        ids.append(compras.salvar({
            "fornecedor_id": fornecedor_id, "data_pedido": hoje.isoformat(),
            "data_prevista": (hoje + timedelta(days=prazo)).isoformat() if prazo else None,
            "observacao": "gerada pela sugestão do MRP",
            "itens": [{"mp_id": x["mp_id"], "quantidade": x["quantidade"], "preco_unitario": x["preco_unitario"]}
                      for x in linhas]}, usuario, "mrp"))
    return ids
