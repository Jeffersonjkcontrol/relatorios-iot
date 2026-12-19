"""Pedidos de venda (módulo Pedidos): o que o cliente pediu, para quando, e o
caminho até a entrega.

- Pedido = cliente + prazo + itens (produto, quantidade, prazo do item opcional).
- "Gerar OP" de um item cria a OP com produto, quantidade, cliente, nº do pedido
  e o prazo — e fica ligada ao item (ordens.pedido_item_id).
- Entrega registrada baixa o acabado do estoque (se o módulo Estoque estiver ativo).
- Nada de preço, faturamento ou nota: a NF é emitida no emissor da empresa; aqui
  só se anota o número dela na entrega.

A situação do pedido é sempre calculada a partir dos fatos (itens, OPs, entregas):
cancelado → entregue → pronto → entregue em parte → em produção → aberto.
"""
from __future__ import annotations

import sqlite3

from app.mes import eventos, ordens, parceiros, tempo, unidades
from app.mes.cadastros import _decimal, _linhas, _opcional
from app.mes.db import agora_ms, get_conn

SITUACOES = {"aberto": "Aberto", "em_producao": "Em produção", "pronto": "Pronto para entregar",
             "parcial": "Entregue em parte", "entregue": "Entregue", "cancelado": "Cancelado"}
_EPS = 1e-6

_SQL_ITENS = f"""
    SELECT i.*, p.codigo AS produto_codigo, p.descricao AS produto_descricao, p.unidade,
      COALESCE((SELECT SUM(e.quantidade) FROM pedido_entregas e WHERE e.item_id = i.id), 0) AS entregue,
      COALESCE((SELECT SUM(CASE WHEN o.status = 'concluida' THEN MAX(0, o.qtd_produzida - o.qtd_refugo)
                                ELSE MAX(o.quantidade, o.qtd_produzida - o.qtd_refugo) END)
                FROM ordens o WHERE o.pedido_item_id = i.id AND o.status != 'cancelada'), 0) AS em_ops,
      COALESCE((SELECT SUM(MAX(0, o.qtd_produzida - o.qtd_refugo)) FROM ordens o
                WHERE o.pedido_item_id = i.id AND o.status != 'cancelada'), 0) AS produzido,
      (SELECT COUNT(*) FROM ordens o WHERE o.pedido_item_id = i.id
        AND o.status IN ({",".join(repr(s) for s in ordens.ABERTAS)})) AS ops_abertas
    FROM pedido_itens i JOIN produtos p ON p.id = i.produto_id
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
    n = c.execute("SELECT COUNT(*) FROM pedidos").fetchone()[0] + 1
    while c.execute("SELECT 1 FROM pedidos WHERE numero = ?", (f"PV-{n:05d}",)).fetchone():
        n += 1
    return f"PV-{n:05d}"


def _resolver_produto(c: sqlite3.Connection, item: dict, origem: str) -> int:
    if item.get("produto_id"):
        row = c.execute("SELECT id FROM produtos WHERE id = ?", (int(item["produto_id"]),)).fetchone()
        if not row:
            raise ValueError("Produto não encontrado.")
        return row["id"]
    codigo = str(item.get("produto_codigo") or "").strip()
    if not codigo:
        raise ValueError("Informe o produto de cada item.")
    row = c.execute("SELECT id FROM produtos WHERE codigo = ? COLLATE NOCASE", (codigo,)).fetchone()
    if row:
        return row["id"]
    if origem == "manual":
        raise ValueError(f"Produto '{codigo}' não cadastrado.")
    agora = agora_ms()      # ERP manda o item que o MES ainda não conhece: cria, como nas OPs
    return c.execute("INSERT INTO produtos (codigo, descricao, origem, criado_ms, atualizado_ms) VALUES (?, ?, ?, ?, ?)",
                     (codigo, _opcional(item.get("produto_descricao"), 120) or codigo, origem, agora, agora)).lastrowid


# ---------------------------------------------------------------- escrita
def salvar(dados: dict, usuario: str = "", origem: str = "manual") -> int:
    """Cria ou atualiza o pedido (pelo id ou pelo número). Os itens enviados substituem
    os anteriores — mas item com OP ou entrega não sai e não fica menor que o entregue."""
    itens = dados.get("itens")
    if not isinstance(itens, list) or not itens:
        raise ValueError("O pedido precisa de ao menos um item.")
    data_pedido = _data(dados.get("data_pedido"), "Data do pedido") or _hoje()
    data_entrega = _data(dados.get("data_entrega"), "Prazo de entrega")
    if data_entrega and data_entrega < data_pedido:
        raise ValueError("O prazo de entrega não pode ser anterior à data do pedido.")
    observacao = _opcional(dados.get("observacao"), 500)
    agora = agora_ms()
    with get_conn() as c:
        cliente_id = int(dados["cliente_id"]) if dados.get("cliente_id") else \
            parceiros.achar(c, "clientes", dados.get("cliente"))
        if cliente_id:
            row = c.execute("SELECT nome FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
            if not row:
                raise ValueError("Cliente não encontrado.")
            cliente_nome = row["nome"]
        else:
            cliente_nome = _opcional(dados.get("cliente"), 120)
            if not cliente_nome:
                raise ValueError("Informe o cliente.")
            if origem == "manual":
                raise ValueError(f"Cliente '{cliente_nome}' não cadastrado (Gestão → Clientes).")
        pedido_id = int(dados["id"]) if dados.get("id") else None
        numero = _opcional(dados.get("numero"), 40)
        if pedido_id is None and numero:
            row = c.execute("SELECT id FROM pedidos WHERE numero = ?", (numero,)).fetchone()
            pedido_id = row["id"] if row else None
        if pedido_id is None:
            numero = numero or _proximo_numero(c)
            pedido_id = c.execute(
                "INSERT INTO pedidos (numero, cliente_id, cliente_nome, data_pedido, data_entrega, observacao, origem, "
                "ref_externa, criado_por, criado_ms, atualizado_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (numero, cliente_id, cliente_nome, data_pedido, data_entrega, observacao, origem,
                 _opcional(dados.get("ref_externa"), 80), usuario, agora, agora)).lastrowid
        else:
            atual = c.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
            if not atual:
                raise ValueError("Pedido não encontrado.")
            if atual["cancelado"]:
                raise ValueError("Pedido cancelado: reabra-o para alterar.")
            numero = numero or atual["numero"]
            ref = _opcional(dados.get("ref_externa"), 80) if "ref_externa" in dados else atual["ref_externa"]
            try:
                c.execute("UPDATE pedidos SET numero = ?, cliente_id = ?, cliente_nome = ?, data_pedido = ?, "
                          "data_entrega = ?, observacao = ?, ref_externa = ?, atualizado_ms = ? WHERE id = ?",
                          (numero, cliente_id, cliente_nome, data_pedido, data_entrega, observacao, ref, agora, pedido_id))
            except sqlite3.IntegrityError:
                raise ValueError(f"Já existe um pedido com o número '{numero}'.")
        existentes = {r["produto_id"]: r for r in c.execute(_SQL_ITENS + " WHERE i.pedido_id = ?", (pedido_id,))}
        vistos = set()
        for item in itens:
            if not isinstance(item, dict):
                raise ValueError("Itens do pedido inválidos.")
            pid = _resolver_produto(c, item, origem)
            if pid in vistos:
                raise ValueError("O mesmo produto aparece duas vezes no pedido.")
            vistos.add(pid)
            qtd = _decimal(item.get("quantidade"), "Quantidade", obrigatorio=True)
            if qtd <= 0:
                raise ValueError("Quantidade: precisa ser maior que zero.")
            prazo = _data(item.get("data_entrega"), "Prazo do item")
            obs = _opcional(item.get("observacao"), 200)
            if pid in existentes:
                ex = existentes[pid]
                if qtd + _EPS < ex["entregue"]:
                    raise ValueError(f"{ex['produto_codigo']}: já foram entregues {ex['entregue']:g} — "
                                     f"a quantidade não pode ficar menor.")
                c.execute("UPDATE pedido_itens SET quantidade = ?, data_entrega = ?, observacao = ? WHERE id = ?",
                          (qtd, prazo, obs, ex["id"]))
            else:
                c.execute("INSERT INTO pedido_itens (pedido_id, produto_id, quantidade, data_entrega, observacao) "
                          "VALUES (?, ?, ?, ?, ?)", (pedido_id, pid, qtd, prazo, obs))
        for pid, ex in existentes.items():
            if pid in vistos:
                continue
            if ex["entregue"] > 0 or c.execute("SELECT 1 FROM ordens WHERE pedido_item_id = ? LIMIT 1",
                                               (ex["id"],)).fetchone():
                raise ValueError(f"{ex['produto_codigo']} já tem OP ou entrega: não dá para tirar do pedido.")
            c.execute("DELETE FROM pedido_itens WHERE id = ?", (ex["id"],))
        eventos.publicar(c, "pedido.salvo", {"id": pedido_id, "numero": numero, "cliente": cliente_nome,
                                             "data_entrega": data_entrega, "origem": origem})
    return pedido_id


def cancelar(pedido_id: int, sim: bool = True) -> None:
    with get_conn() as c:
        if c.execute("UPDATE pedidos SET cancelado = ?, atualizado_ms = ? WHERE id = ?",
                     (1 if sim else 0, agora_ms(), pedido_id)).rowcount == 0:
            raise ValueError("Pedido não encontrado.")


def excluir(pedido_id: int) -> None:
    with get_conn() as c:
        if c.execute("SELECT 1 FROM ordens o JOIN pedido_itens i ON i.id = o.pedido_item_id WHERE i.pedido_id = ? "
                     "LIMIT 1", (pedido_id,)).fetchone() or c.execute(
                "SELECT 1 FROM pedido_entregas e JOIN pedido_itens i ON i.id = e.item_id WHERE i.pedido_id = ? LIMIT 1",
                (pedido_id,)).fetchone():
            raise ValueError("Pedido com OP ou entrega: cancele em vez de excluir.")
        c.execute("DELETE FROM pedidos WHERE id = ?", (pedido_id,))


def _item_e_pedido(c: sqlite3.Connection, item_id: int) -> tuple[dict, dict]:
    item = c.execute(_SQL_ITENS + " WHERE i.id = ?", (item_id,)).fetchone()
    if not item:
        raise ValueError("Item do pedido não encontrado.")
    pedido = c.execute("SELECT * FROM pedidos WHERE id = ?", (item["pedido_id"],)).fetchone()
    return _completar_item(dict(item), dict(pedido)), dict(pedido)


def gerar_op(item_id: int, dados: dict | None = None, usuario: str = "") -> int:
    """Cria a OP do item (quantidade sugerida: o que ainda não está em OP nem entregue)."""
    dados = dados or {}
    with get_conn() as c:
        item, pedido = _item_e_pedido(c, item_id)
    if pedido["cancelado"]:
        raise ValueError("Pedido cancelado.")
    un = unidades.tipo(item.get("unidade"))
    sugestao = round(item["sugestao_op"], 3) if un == unidades.KG else int(item["sugestao_op"] + 0.999)
    qtd = unidades.quantidade(dados.get("quantidade") or sugestao, un, "Quantidade")
    oid = ordens.criar({"produto_id": item["produto_id"], "quantidade": qtd, "cliente": pedido["cliente_nome"],
                        "pedido": pedido["numero"], "data_fim_prev": item["prazo"],
                        "maquina_id": dados.get("maquina_id") or None,
                        "observacao": _opcional(dados.get("observacao"), 500)}, usuario)
    with get_conn() as c:
        c.execute("UPDATE ordens SET pedido_item_id = ? WHERE id = ?", (item_id, oid))
    return oid


def registrar_entrega(item_id: int, dados: dict, usuario: str = "", baixar_estoque: bool = False) -> int:
    qtd = _decimal(dados.get("quantidade"), "Quantidade entregue", obrigatorio=True)
    if qtd <= 0:
        raise ValueError("Quantidade entregue: precisa ser maior que zero.")
    documento = _opcional(dados.get("documento"), 60)
    with get_conn() as c:
        item, pedido = _item_e_pedido(c, item_id)
        if pedido["cancelado"]:
            raise ValueError("Pedido cancelado.")
        if qtd > item["a_entregar"] + _EPS:
            raise ValueError(f"Entrega maior que o que falta entregar ({item['a_entregar']:g}).")
        entrega_id = c.execute(
            "INSERT INTO pedido_entregas (item_id, ts_ms, quantidade, documento, observacao, usuario) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, agora_ms(), qtd, documento, _opcional(dados.get("observacao"), 300), usuario)).lastrowid
    if baixar_estoque:
        from app.mes import estoque
        mov = estoque.movimentar({"tipo": "saida", "item_tipo": "produto", "item_id": item["produto_id"],
                                  "quantidade": qtd, "documento": documento or f"pedido {pedido['numero']}",
                                  "observacao": f"entrega do pedido {pedido['numero']}"}, usuario)
        with get_conn() as c:
            c.execute("UPDATE pedido_entregas SET movimento_id = ? WHERE id = ?", (mov, entrega_id))
    with get_conn() as c:
        eventos.publicar(c, "pedido.entrega", {"pedido": pedido["numero"], "cliente": pedido["cliente_nome"],
                                               "produto": item["produto_codigo"], "quantidade": qtd,
                                               "documento": documento})
    return entrega_id


def estornar_entrega(entrega_id: int, usuario: str = "") -> None:
    """Desfaz uma entrega lançada errado (e devolve o acabado ao estoque, se tinha baixado)."""
    with get_conn() as c:
        e = c.execute("SELECT * FROM pedido_entregas WHERE id = ?", (entrega_id,)).fetchone()
        if not e:
            raise ValueError("Entrega não encontrada.")
        if e["romaneio_id"]:
            rom = c.execute("SELECT numero FROM romaneios WHERE id = ?", (e["romaneio_id"],)).fetchone()
            raise ValueError(f"Entrega feita pelo romaneio {rom['numero'] if rom else ''}: estorne a saída no "
                             f"romaneio (Gestão → Expedição).")
    if e["movimento_id"]:
        from app.mes import estoque
        try:
            estoque.estornar(e["movimento_id"], usuario)
        except ValueError as erro:
            if "já estornado" not in str(erro):
                raise
    with get_conn() as c:
        c.execute("DELETE FROM pedido_entregas WHERE id = ?", (entrega_id,))


# --------------------------------------------------------------- consultas
def _completar_item(i: dict, pedido: dict) -> dict:
    i["prazo"] = i.get("data_entrega") or pedido.get("data_entrega")
    i["a_entregar"] = round(max(0.0, i["quantidade"] - i["entregue"]), 4)
    i["sugestao_op"] = round(max(0.0, i["quantidade"] - max(i["em_ops"], i["entregue"])), 4)
    if i["entregue"] + _EPS >= i["quantidade"]:
        i["situacao"] = "entregue"
    elif max(i["produzido"], i["entregue"]) + _EPS >= i["quantidade"]:
        i["situacao"] = "pronto"
    elif i["entregue"] > 0:
        i["situacao"] = "parcial"
    elif i["em_ops"] > 0:
        i["situacao"] = "em_producao"
    else:
        i["situacao"] = "aberto"
    return i


def _situacao_pedido(p: dict) -> str:
    if p["cancelado"]:
        return "cancelado"
    sits = [i["situacao"] for i in p["itens"]]
    if sits and all(s == "entregue" for s in sits):
        return "entregue"
    if sits and all(s in ("entregue", "pronto") for s in sits):
        return "pronto"
    if any(s in ("parcial", "entregue") for s in sits):
        return "parcial"
    if any(s == "em_producao" for s in sits) or any(i["em_ops"] > 0 for i in p["itens"]):
        return "em_producao"
    return "aberto"


def _previsoes(ordem_ids: set[int]) -> dict[int, int]:
    """Fim previsto das OPs: pelo PCP (com turnos e fila) se o módulo está liberado;
    senão só das OPs rodando, pelo ritmo."""
    if not ordem_ids:
        return {}
    from app.modulos import registro
    if registro.liberado("pcp"):
        from app.mes import pcp
        return {k: v for k, v in pcp.fim_por_ordem().items() if k in ordem_ids}
    from app.mes import previsao
    ops = [o for o in ordens.listar(status=["em_producao"], limite=5000) if o["id"] in ordem_ids]
    with get_conn() as c:
        previsao.prever(c, ops)
    return {o["id"]: o["previsao_ms"] for o in ops if o.get("previsao_ms")}


def _montar(c: sqlite3.Connection, pedidos: list[dict], com_detalhe: bool = False) -> list[dict]:
    if not pedidos:
        return []
    ids = [p["id"] for p in pedidos]
    marcas = ",".join("?" * len(ids))
    itens: dict[int, list] = {}
    for r in c.execute(_SQL_ITENS + f" WHERE i.pedido_id IN ({marcas}) ORDER BY i.id", ids):
        itens.setdefault(r["pedido_id"], []).append(dict(r))
    ops_por_item: dict[int, list] = {}
    for o in c.execute(f"SELECT o.id, o.numero, o.status, o.quantidade, o.qtd_produzida, o.qtd_refugo, "
                       f"o.pedido_item_id, q.nome AS maquina_nome FROM ordens o LEFT JOIN maquinas q ON q.id = o.maquina_id "
                       f"JOIN pedido_itens i ON i.id = o.pedido_item_id WHERE i.pedido_id IN ({marcas}) ORDER BY o.id", ids):
        ops_por_item.setdefault(o["pedido_item_id"], []).append(dict(o))
    abertas = {o["id"] for lista in ops_por_item.values() for o in lista if o["status"] in ordens.ABERTAS}
    fim = _previsoes(abertas)
    hoje = _hoje()
    for p in pedidos:
        p["itens"] = [_completar_item(i, p) for i in itens.get(p["id"], [])]
        for i in p["itens"]:
            i["ops"] = ops_por_item.get(i["id"], [])
            for o in i["ops"]:
                o["status_rotulo"] = ordens.ROTULOS.get(o["status"], o["status"])
                o["previsao_ms"] = fim.get(o["id"])
            previstos = [o["previsao_ms"] for o in i["ops"] if o["previsao_ms"]]
            i["previsao_ms"] = max(previstos) if previstos else None
            prazo_ms = tempo.parse_local(i["prazo"]) + 86_400_000 if i["prazo"] else None
            pendente = i["situacao"] not in ("entregue",)
            i["atrasado"] = bool(pendente and i["prazo"] and i["prazo"] < hoje)
            i["em_risco"] = bool(pendente and prazo_ms and i["previsao_ms"] and i["previsao_ms"] > prazo_ms)
            if com_detalhe:
                i["entregas"] = _linhas(c.execute("SELECT * FROM pedido_entregas WHERE item_id = ? ORDER BY ts_ms",
                                                  (i["id"],)))
        p["situacao"] = _situacao_pedido(p)
        p["situacao_rotulo"] = SITUACOES[p["situacao"]]
        ativo = p["situacao"] not in ("entregue", "cancelado")
        p["atrasado"] = ativo and any(i["atrasado"] for i in p["itens"])
        p["em_risco"] = ativo and any(i["em_risco"] for i in p["itens"])
        prev = [i["previsao_ms"] for i in p["itens"] if i["previsao_ms"]]
        p["previsao_ms"] = max(prev) if prev else None
        p["total"] = round(sum(i["quantidade"] for i in p["itens"]), 4)
        p["total_entregue"] = round(sum(i["entregue"] for i in p["itens"]), 4)
        tot: dict[str, float] = {}
        ent: dict[str, float] = {}               # peças e kg não se somam
        for i in p["itens"]:
            u = unidades.tipo(i["unidade"])
            tot[u] = tot.get(u, 0) + i["quantidade"]
            ent[u] = ent.get(u, 0) + i["entregue"]
        p["totais"], p["totais_entregue"] = unidades.totais(tot), unidades.totais(ent)
    return pedidos


def listar(filtro: str = "abertos", busca: str = "", limite: int = 500) -> list[dict]:
    sql = "SELECT * FROM pedidos WHERE 1 = 1"
    args: list = []
    if busca:
        like = f"%{busca.strip()}%"
        sql += (" AND (numero LIKE ? OR cliente_nome LIKE ? OR id IN (SELECT i.pedido_id FROM pedido_itens i "
                "JOIN produtos p ON p.id = i.produto_id WHERE p.codigo LIKE ? OR p.descricao LIKE ?))")
        args += [like] * 4
    sql += " ORDER BY cancelado, COALESCE(data_entrega, '9999'), id DESC LIMIT ?"
    args.append(limite)
    with get_conn() as c:
        lista = _montar(c, _linhas(c.execute(sql, args)))
    if filtro == "abertos":
        lista = [p for p in lista if p["situacao"] not in ("entregue", "cancelado")]
    elif filtro == "atrasados":
        lista = [p for p in lista if p["atrasado"] or p["em_risco"]]
    return lista


def obter(pedido_id: int) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM pedidos WHERE id = ?", (pedido_id,)).fetchone()
        if not row:
            return None
        return _montar(c, [dict(row)], com_detalhe=True)[0]


def obter_por_numero(numero: str) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT id FROM pedidos WHERE numero = ?", (str(numero or "").strip(),)).fetchone()
    return obter(row["id"]) if row else None


def carteira() -> list[dict]:
    """Por produto: quanto falta entregar nos pedidos abertos x OPs abertas x estoque."""
    with get_conn() as c:
        abertos = [p for p in _montar(c, _linhas(c.execute("SELECT * FROM pedidos WHERE cancelado = 0")))
                   if p["situacao"] not in ("entregue", "cancelado")]
        por: dict[int, dict] = {}
        for p in abertos:
            for i in p["itens"]:
                if i["a_entregar"] <= 0:
                    continue
                d = por.setdefault(i["produto_id"], {"produto_id": i["produto_id"], "produto_codigo": i["produto_codigo"],
                                                     "produto_descricao": i["produto_descricao"], "unidade": i["unidade"],
                                                     "a_entregar": 0.0, "pedidos": 0, "prazo": None})
                d["a_entregar"] += i["a_entregar"]
                d["pedidos"] += 1
                if i["prazo"] and (d["prazo"] is None or i["prazo"] < d["prazo"]):
                    d["prazo"] = i["prazo"]
        if not por:
            return []
        marcas = ",".join("?" * len(por))
        a_produzir = {r[0]: r[1] for r in c.execute(
            f"SELECT produto_id, SUM(MAX(0, quantidade - MAX(0, qtd_produzida - qtd_refugo))) FROM ordens "
            f"WHERE status IN ({','.join('?' * len(ordens.ABERTAS))}) AND produto_id IN ({marcas}) GROUP BY 1",
            [*ordens.ABERTAS, *por])}
        estoque = {r[0]: r[1] for r in c.execute(
            f"SELECT item_id, SUM(quantidade) FROM estoque_movimentos WHERE item_tipo = 'produto' "
            f"AND item_id IN ({marcas}) GROUP BY 1", list(por))}
    hoje = _hoje()
    for pid, d in por.items():
        d["a_entregar"] = round(d["a_entregar"], 4)
        d["em_ops"] = round(a_produzir.get(pid) or 0, 4)
        d["estoque"] = round(estoque.get(pid) or 0, 4)
        d["falta"] = round(max(0.0, d["a_entregar"] - max(0.0, d["estoque"]) - d["em_ops"]), 4)
        d["atrasado"] = bool(d["prazo"] and d["prazo"] < hoje)
    return sorted(por.values(), key=lambda d: (d["prazo"] or "9999", d["produto_codigo"]))
