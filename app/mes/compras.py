"""Pedidos de compra de matéria-prima (módulo MRP e compras).

- Compra = fornecedor + previsão de entrega + itens (matéria-prima, quantidade,
  preço unitário opcional, previsão do item opcional).
- Receber um item cria (ou completa) o lote da matéria-prima e dá entrada no
  estoque — numa transação só. O preço do recebimento vira o custo real do lote
  (média ponderada se o mesmo lote chegar em mais de uma vez).
- Só o setor fabril: sem contas a pagar, condição de pagamento ou nota de entrada.
  O nº da NF do fornecedor fica anotado no recebimento.

A situação é sempre calculada dos fatos: cancelado → recebido → recebido em
parte → aberto; atrasado quando a previsão passou e ainda falta receber.
"""
from __future__ import annotations

import sqlite3

from app.mes import estoque, eventos, parceiros, tempo
from app.mes.cadastros import _decimal, _linhas, _opcional
from app.mes.db import agora_ms, get_conn

SITUACOES = {"aberto": "Aberto", "parcial": "Recebido em parte", "recebido": "Recebido", "cancelado": "Cancelado"}
_EPS = 1e-4

_SQL_ITENS = """
    SELECT i.*, m.codigo AS mp_codigo, m.descricao AS mp_descricao, m.unidade,
      COALESCE((SELECT SUM(r.quantidade) FROM compra_recebimentos r WHERE r.item_id = i.id), 0) AS recebido
    FROM compra_itens i JOIN materias_primas m ON m.id = i.mp_id
"""


def _hoje() -> str:
    return tempo.ms_para_dt(agora_ms()).date().isoformat()


def _data(valor, campo: str) -> str | None:
    if valor is None or str(valor).strip() == "":
        return None
    try:
        return tempo.parse_data(str(valor))
    except ValueError:
        raise ValueError(f"{campo}: data inválida ('{valor}').")


def _proximo_numero(c: sqlite3.Connection) -> str:
    n = c.execute("SELECT COUNT(*) FROM compras").fetchone()[0] + 1
    while c.execute("SELECT 1 FROM compras WHERE numero = ?", (f"OC-{n:05d}",)).fetchone():
        n += 1
    return f"OC-{n:05d}"


def _preco(valor, campo: str = "Preço unitário") -> float | None:
    if valor is None or str(valor).strip() == "":
        return None
    return _decimal(str(valor).replace(",", "."), campo, 0)


def _resolver_mp(c: sqlite3.Connection, item: dict) -> int:
    if item.get("mp_id"):
        row = c.execute("SELECT id FROM materias_primas WHERE id = ?", (int(item["mp_id"]),)).fetchone()
        if not row:
            raise ValueError("Matéria-prima não encontrada.")
        return row["id"]
    codigo = str(item.get("mp_codigo") or "").strip()
    if not codigo:
        raise ValueError("Informe a matéria-prima de cada item.")
    row = c.execute("SELECT id FROM materias_primas WHERE codigo = ? COLLATE NOCASE", (codigo,)).fetchone()
    if not row:
        raise ValueError(f"Matéria-prima '{codigo}' não cadastrada.")
    return row["id"]


# ---------------------------------------------------------------- escrita
def salvar(dados: dict, usuario: str = "", origem: str = "manual") -> int:
    """Cria ou atualiza a compra (pelo id ou pelo número). Os itens enviados substituem
    os anteriores — mas item já recebido não sai e não fica menor que o recebido."""
    itens = dados.get("itens")
    if not isinstance(itens, list) or not itens:
        raise ValueError("A compra precisa de ao menos um item.")
    data_pedido = _data(dados.get("data_pedido"), "Data da compra") or _hoje()
    data_prevista = _data(dados.get("data_prevista"), "Previsão de entrega")
    if data_prevista and data_prevista < data_pedido:
        raise ValueError("A previsão de entrega não pode ser anterior à data da compra.")
    observacao = _opcional(dados.get("observacao"), 500)
    agora = agora_ms()
    with get_conn() as c:
        fornecedor_id = int(dados["fornecedor_id"]) if dados.get("fornecedor_id") else \
            parceiros.achar(c, "fornecedores", dados.get("fornecedor"))
        if fornecedor_id:
            row = c.execute("SELECT nome FROM fornecedores WHERE id = ?", (fornecedor_id,)).fetchone()
            if not row:
                raise ValueError("Fornecedor não encontrado.")
            fornecedor_nome = row["nome"]
        else:
            fornecedor_nome = _opcional(dados.get("fornecedor"), 120)
            if not fornecedor_nome:
                raise ValueError("Informe o fornecedor.")
            if origem != "erp":
                raise ValueError(f"Fornecedor '{fornecedor_nome}' não cadastrado (Gestão → Fornecedores).")
        compra_id = int(dados["id"]) if dados.get("id") else None
        numero = _opcional(dados.get("numero"), 40)
        if compra_id is None and numero:
            row = c.execute("SELECT id FROM compras WHERE numero = ?", (numero,)).fetchone()
            compra_id = row["id"] if row else None
        if compra_id is None:
            numero = numero or _proximo_numero(c)
            compra_id = c.execute(
                "INSERT INTO compras (numero, fornecedor_id, fornecedor_nome, data_pedido, data_prevista, observacao, "
                "origem, ref_externa, criado_por, criado_ms, atualizado_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (numero, fornecedor_id, fornecedor_nome, data_pedido, data_prevista, observacao, origem,
                 _opcional(dados.get("ref_externa"), 80), usuario, agora, agora)).lastrowid
        else:
            atual = c.execute("SELECT * FROM compras WHERE id = ?", (compra_id,)).fetchone()
            if not atual:
                raise ValueError("Compra não encontrada.")
            if atual["cancelado"]:
                raise ValueError("Compra cancelada: reabra-a para alterar.")
            numero = numero or atual["numero"]
            ref = _opcional(dados.get("ref_externa"), 80) if "ref_externa" in dados else atual["ref_externa"]
            try:
                c.execute("UPDATE compras SET numero = ?, fornecedor_id = ?, fornecedor_nome = ?, data_pedido = ?, "
                          "data_prevista = ?, observacao = ?, ref_externa = ?, atualizado_ms = ? WHERE id = ?",
                          (numero, fornecedor_id, fornecedor_nome, data_pedido, data_prevista, observacao, ref,
                           agora, compra_id))
            except sqlite3.IntegrityError:
                raise ValueError(f"Já existe uma compra com o número '{numero}'.")
        existentes = {r["mp_id"]: r for r in c.execute(_SQL_ITENS + " WHERE i.compra_id = ?", (compra_id,))}
        vistos = set()
        for item in itens:
            if not isinstance(item, dict):
                raise ValueError("Itens da compra inválidos.")
            mp_id = _resolver_mp(c, item)
            if mp_id in vistos:
                raise ValueError("A mesma matéria-prima aparece duas vezes na compra.")
            vistos.add(mp_id)
            qtd = _decimal(str(item.get("quantidade") or "").replace(",", "."), "Quantidade", obrigatorio=True)
            if qtd <= 0:
                raise ValueError("Quantidade: precisa ser maior que zero.")
            preco = _preco(item.get("preco_unitario"))
            prazo = _data(item.get("data_prevista"), "Previsão do item")
            obs = _opcional(item.get("observacao"), 200)
            if mp_id in existentes:
                ex = existentes[mp_id]
                if qtd + _EPS < ex["recebido"]:
                    raise ValueError(f"{ex['mp_codigo']}: já foram recebidos {ex['recebido']:g} — "
                                     f"a quantidade não pode ficar menor.")
                c.execute("UPDATE compra_itens SET quantidade = ?, preco_unitario = ?, data_prevista = ?, "
                          "observacao = ? WHERE id = ?", (qtd, preco, prazo, obs, ex["id"]))
            else:
                c.execute("INSERT INTO compra_itens (compra_id, mp_id, quantidade, preco_unitario, data_prevista, "
                          "observacao) VALUES (?, ?, ?, ?, ?, ?)", (compra_id, mp_id, qtd, preco, prazo, obs))
        for mp_id, ex in existentes.items():
            if mp_id in vistos:
                continue
            if ex["recebido"] > 0:
                raise ValueError(f"{ex['mp_codigo']} já foi recebido: não dá para tirar da compra.")
            c.execute("DELETE FROM compra_itens WHERE id = ?", (ex["id"],))
        eventos.publicar(c, "compra.salva", {"id": compra_id, "numero": numero, "fornecedor": fornecedor_nome,
                                             "data_prevista": data_prevista, "origem": origem})
    return compra_id


def cancelar(compra_id: int, sim: bool = True) -> None:
    with get_conn() as c:
        if c.execute("UPDATE compras SET cancelado = ?, atualizado_ms = ? WHERE id = ?",
                     (1 if sim else 0, agora_ms(), compra_id)).rowcount == 0:
            raise ValueError("Compra não encontrada.")


def excluir(compra_id: int) -> None:
    with get_conn() as c:
        if c.execute("SELECT 1 FROM compra_recebimentos r JOIN compra_itens i ON i.id = r.item_id "
                     "WHERE i.compra_id = ? LIMIT 1", (compra_id,)).fetchone():
            raise ValueError("Compra com recebimento: cancele em vez de excluir.")
        c.execute("DELETE FROM compras WHERE id = ?", (compra_id,))


def receber(item_id: int, dados: dict, usuario: str = "") -> int:
    """Recebimento: cria/completa o lote, dá entrada no estoque e guarda o preço no lote."""
    qtd = _decimal(str(dados.get("quantidade") or "").replace(",", "."), "Quantidade recebida", obrigatorio=True)
    if qtd <= 0:
        raise ValueError("Quantidade recebida: precisa ser maior que zero.")
    documento = _opcional(dados.get("documento"), 60)
    with get_conn() as c:
        item = c.execute(_SQL_ITENS + " WHERE i.id = ?", (item_id,)).fetchone()
        if not item:
            raise ValueError("Item da compra não encontrado.")
        compra = c.execute("SELECT * FROM compras WHERE id = ?", (item["compra_id"],)).fetchone()
        if compra["cancelado"]:
            raise ValueError("Compra cancelada.")
        falta = item["quantidade"] - item["recebido"]
        if qtd > falta * 1.10 + _EPS:      # tolera até 10% a mais (balança, arredondamento do fornecedor)
            raise ValueError(f"Recebimento muito maior que o que falta receber ({falta:g} {item['unidade']}).")
        preco = _preco(dados.get("preco_unitario"))
        if preco is None:
            preco = item["preco_unitario"]
        codigo_lote = str(dados.get("lote_codigo") or "").strip() or \
            f"{compra['numero']}-{c.execute('SELECT COUNT(*) FROM compra_recebimentos WHERE item_id = ?', (item_id,)).fetchone()[0] + 1}"
        lote_id = estoque._lote(c, item["mp_id"], {"lote_codigo": codigo_lote, "fornecedor": compra["fornecedor_nome"]},
                                criar=True)
        lote = c.execute("SELECT quantidade, custo_unitario FROM lotes_mp WHERE id = ?", (lote_id,)).fetchone()
        antes = lote["quantidade"] or 0
        custo = lote["custo_unitario"]
        if preco is not None:
            custo = preco if custo is None or antes <= 0 else (custo * antes + preco * qtd) / (antes + qtd)
        c.execute("UPDATE lotes_mp SET quantidade = ?, custo_unitario = ?, fornecedor_id = COALESCE(fornecedor_id, ?), "
                  "recebido_ms = COALESCE(recebido_ms, ?) WHERE id = ?",
                  (antes + qtd, custo, compra["fornecedor_id"], agora_ms(), lote_id))
        if preco is not None:     # sem custo-padrão ainda: o primeiro preço vira o padrão
            c.execute("UPDATE materias_primas SET custo_unitario = ? WHERE id = ? AND custo_unitario IS NULL",
                      (preco, item["mp_id"]))
        mov = estoque._inserir(c, "mp", item["mp_id"], qtd, "entrada", lote_mp_id=lote_id,
                               documento=documento or f"compra {compra['numero']}",
                               observacao=f"recebimento da compra {compra['numero']}", usuario=usuario)
        rec = c.execute("INSERT INTO compra_recebimentos (item_id, ts_ms, quantidade, preco_unitario, lote_mp_id, "
                        "movimento_id, documento, usuario) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (item_id, agora_ms(), qtd, preco, lote_id, mov, documento, usuario)).lastrowid
        eventos.publicar(c, "compra.recebida", {"compra": compra["numero"], "fornecedor": compra["fornecedor_nome"],
                                                "mp": item["mp_codigo"], "quantidade": qtd, "lote": codigo_lote,
                                                "documento": documento})
    return rec


def estornar_recebimento(recebimento_id: int, usuario: str = "") -> None:
    """Desfaz um recebimento lançado errado: estorna a entrada no estoque (o lote fica)."""
    with get_conn() as c:
        r = c.execute("SELECT * FROM compra_recebimentos WHERE id = ?", (recebimento_id,)).fetchone()
        if not r:
            raise ValueError("Recebimento não encontrado.")
    if r["movimento_id"]:
        try:
            estoque.estornar(r["movimento_id"], usuario)
        except ValueError as erro:
            if "já estornado" not in str(erro):
                raise
    with get_conn() as c:
        c.execute("DELETE FROM compra_recebimentos WHERE id = ?", (recebimento_id,))


# --------------------------------------------------------------- consultas
def _completar_item(i: dict, compra: dict) -> dict:
    i["prevista"] = i.get("data_prevista") or compra.get("data_prevista")
    i["a_receber"] = round(max(0.0, i["quantidade"] - i["recebido"]), 4)
    if i["recebido"] + _EPS >= i["quantidade"]:
        i["situacao"] = "recebido"
    elif i["recebido"] > 0:
        i["situacao"] = "parcial"
    else:
        i["situacao"] = "aberto"
    i["atrasado"] = bool(not compra["cancelado"] and i["a_receber"] > 0 and i["prevista"] and i["prevista"] < _hoje())
    i["valor"] = round(i["quantidade"] * i["preco_unitario"], 2) if i["preco_unitario"] is not None else None
    return i


def _montar(c: sqlite3.Connection, compras: list[dict], com_detalhe: bool = False) -> list[dict]:
    if not compras:
        return []
    ids = [p["id"] for p in compras]
    itens: dict[int, list] = {}
    for r in c.execute(_SQL_ITENS + f" WHERE i.compra_id IN ({','.join('?' * len(ids))}) ORDER BY i.id", ids):
        itens.setdefault(r["compra_id"], []).append(dict(r))
    for p in compras:
        p["itens"] = [_completar_item(i, p) for i in itens.get(p["id"], [])]
        if com_detalhe:
            for i in p["itens"]:
                i["recebimentos"] = _linhas(c.execute(
                    "SELECT r.*, l.codigo AS lote_codigo FROM compra_recebimentos r "
                    "LEFT JOIN lotes_mp l ON l.id = r.lote_mp_id WHERE r.item_id = ? ORDER BY r.ts_ms", (i["id"],)))
        sits = [i["situacao"] for i in p["itens"]]
        if p["cancelado"]:
            p["situacao"] = "cancelado"
        elif sits and all(s == "recebido" for s in sits):
            p["situacao"] = "recebido"
        elif any(s in ("parcial", "recebido") for s in sits):
            p["situacao"] = "parcial"
        else:
            p["situacao"] = "aberto"
        p["situacao_rotulo"] = SITUACOES[p["situacao"]]
        p["atrasado"] = any(i["atrasado"] for i in p["itens"])
        valores = [i["valor"] for i in p["itens"]]
        p["valor"] = round(sum(valores), 2) if valores and None not in valores else None
    return compras


def listar(filtro: str = "abertos", busca: str = "", limite: int = 500) -> list[dict]:
    sql = "SELECT * FROM compras WHERE 1 = 1"
    args: list = []
    if busca:
        like = f"%{busca.strip()}%"
        sql += (" AND (numero LIKE ? OR fornecedor_nome LIKE ? OR id IN (SELECT i.compra_id FROM compra_itens i "
                "JOIN materias_primas m ON m.id = i.mp_id WHERE m.codigo LIKE ? OR m.descricao LIKE ?))")
        args += [like] * 4
    sql += " ORDER BY cancelado, COALESCE(data_prevista, '9999'), id DESC LIMIT ?"
    args.append(limite)
    with get_conn() as c:
        lista = _montar(c, _linhas(c.execute(sql, args)))
    if filtro == "abertos":
        lista = [p for p in lista if p["situacao"] in ("aberto", "parcial")]
    elif filtro == "atrasados":
        lista = [p for p in lista if p["atrasado"]]
    return lista


def obter(compra_id: int) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM compras WHERE id = ?", (compra_id,)).fetchone()
        return _montar(c, [dict(row)], com_detalhe=True)[0] if row else None


def obter_por_numero(numero: str) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT id FROM compras WHERE numero = ?", (str(numero or "").strip(),)).fetchone()
    return obter(row["id"]) if row else None


def a_receber(c: sqlite3.Connection) -> dict[int, list[tuple[str | None, float, str]]]:
    """{mp_id: [(data prevista, quantidade a receber, nº da compra)]} das compras em aberto."""
    out: dict[int, list] = {}
    for r in c.execute(_SQL_ITENS.replace("FROM compra_itens i", ", c.numero AS compra_numero, "
                                          "COALESCE(i.data_prevista, c.data_prevista) AS prevista "
                                          "FROM compra_itens i JOIN compras c ON c.id = i.compra_id")
                       + " WHERE c.cancelado = 0"):
        falta = r["quantidade"] - r["recebido"]
        if falta > _EPS:
            out.setdefault(r["mp_id"], []).append((r["prevista"], round(falta, 4), r["compra_numero"]))
    return out
