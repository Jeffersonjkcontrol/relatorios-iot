"""Estoque (módulo Estoque): matéria-prima por lote e produto acabado.

O estoque é um LIVRO DE MOVIMENTOS: o saldo é sempre a soma dos movimentos —
nunca um número guardado à parte que pode desencontrar. Corrigir é lançar outro
movimento (ajuste/estorno), nunca apagar.

Baixa automática pela produção (sincronizar):
- produção da OP → entra o acabado: peças boas (produzidas − refugo)
- consumo → sai a matéria-prima: peças PRODUZIDAS × quantidade da ficha × (1 + perda)
  e vai para o lote que estava abastecido na máquina naquele intervalo (consumo_mp);
  produção sem lote abastecido baixa da matéria-prima sem lote.
- É uma reconciliação: calcula quanto a OP DEVE ter movimentado e lança só a
  diferença. Rodar de novo não duplica; refugo apontado depois corrige sozinho.
- A OP guarda a cópia da ficha quando começa a produzir (ordem_materiais).

Saldo negativo é permitido (o chão de fábrica não espera o lançamento da nota),
mas aparece destacado.
"""
from __future__ import annotations

import sqlite3

from app.mes import parceiros, unidades
from app.mes.cadastros import _decimal, _inteiro, _linhas, _opcional, _texto
from app.mes.db import agora_ms, get_conn

DIA_MS = 86_400_000
MANUAIS = ("entrada", "saida", "ajuste")
TIPOS = {"entrada": "Entrada", "saida": "Saída", "ajuste": "Ajuste/inventário", "consumo_op": "Consumo da OP",
         "producao_op": "Produção da OP", "estorno": "Estorno"}
_EPS = 1e-4
_ABERTAS = ("planejada", "liberada", "em_producao", "pausada")


# ------------------------------------------------------------------ itens
def _item(c: sqlite3.Connection, item_tipo: str, item_id=None, codigo=None) -> dict:
    if item_tipo not in ("mp", "produto"):
        raise ValueError("Tipo de item inválido: use 'mp' ou 'produto'.")
    tabela = "materias_primas" if item_tipo == "mp" else "produtos"
    if item_id:
        row = c.execute(f"SELECT * FROM {tabela} WHERE id = ?", (int(item_id),)).fetchone()
    elif str(codigo or "").strip():
        row = c.execute(f"SELECT * FROM {tabela} WHERE codigo = ? COLLATE NOCASE", (str(codigo).strip(),)).fetchone()
    else:
        raise ValueError("Informe o item.")
    if not row:
        raise ValueError(("Matéria-prima" if item_tipo == "mp" else "Produto") + " não encontrado.")
    return dict(row)


def saldo(c: sqlite3.Connection, item_tipo: str, item_id: int, lote_mp_id: int | None = None) -> float:
    sql = "SELECT COALESCE(SUM(quantidade), 0) FROM estoque_movimentos WHERE item_tipo = ? AND item_id = ?"
    args: list = [item_tipo, item_id]
    if lote_mp_id is not None:
        sql += " AND lote_mp_id = ?"
        args.append(lote_mp_id)
    return round(c.execute(sql, args).fetchone()[0], 4)


def _inserir(c: sqlite3.Connection, item_tipo: str, item_id: int, quantidade: float, tipo: str, *,
             lote_mp_id=None, ordem_id=None, documento="", observacao="", usuario="", origem="manual",
             ts_ms=None) -> int:
    return c.execute(
        "INSERT INTO estoque_movimentos (ts_ms, item_tipo, item_id, lote_mp_id, quantidade, tipo, ordem_id, "
        "documento, observacao, usuario, origem) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (ts_ms or agora_ms(), item_tipo, item_id, lote_mp_id, round(quantidade, 4), tipo, ordem_id,
         documento, observacao, usuario, origem)).lastrowid


def _lote(c: sqlite3.Connection, mp_id: int, dados: dict, criar: bool) -> int | None:
    """Lote informado (id ou código). Na entrada, um código novo vira lote novo."""
    if dados.get("lote_mp_id"):
        row = c.execute("SELECT id, mp_id FROM lotes_mp WHERE id = ?", (int(dados["lote_mp_id"]),)).fetchone()
        if not row or row["mp_id"] != mp_id:
            raise ValueError("Lote não encontrado para essa matéria-prima.")
        return row["id"]
    codigo = str(dados.get("lote_codigo") or "").strip()
    if not codigo:
        return None
    row = c.execute("SELECT id FROM lotes_mp WHERE mp_id = ? AND codigo = ? COLLATE NOCASE",
                    (mp_id, codigo)).fetchone()
    if row:
        return row["id"]
    if not criar:
        raise ValueError(f"Lote '{codigo}' não encontrado para essa matéria-prima.")
    fornecedor = _opcional(dados.get("fornecedor"), 80)
    return c.execute(
        "INSERT INTO lotes_mp (mp_id, codigo, fornecedor, fornecedor_id, quantidade, recebido_ms, criado_ms) "
        "VALUES (?, ?, ?, ?, 0, ?, ?)",
        (mp_id, _texto(codigo, "Lote", 1, 60), fornecedor, parceiros.achar(c, "fornecedores", fornecedor),
         agora_ms(), agora_ms())).lastrowid


# ------------------------------------------------------------- lançamentos
def movimentar(dados: dict, usuario: str = "", origem: str = "manual") -> int:
    """Entrada, saída ou ajuste lançado por alguém (tela ou ERP)."""
    tipo = str(dados.get("tipo") or "")
    if tipo not in MANUAIS:
        raise ValueError("Tipo de movimento inválido: entrada, saida ou ajuste.")
    qtd = _decimal(dados.get("quantidade"), "Quantidade", obrigatorio=True)
    if tipo == "ajuste":
        if abs(qtd) < _EPS:
            raise ValueError("Ajuste de zero não muda nada.")
    elif qtd <= 0:
        raise ValueError("Quantidade: precisa ser maior que zero.")
    documento = _opcional(dados.get("documento"), 60)
    observacao = _opcional(dados.get("observacao"), 300)
    with get_conn() as c:
        item = _item(c, str(dados.get("item_tipo") or ""), dados.get("item_id"), dados.get("codigo"))
        lote = None
        if dados["item_tipo"] == "mp":
            lote = _lote(c, item["id"], dados, criar=(tipo == "entrada"))
            if lote and tipo == "entrada":       # lote.quantidade = total recebido do lote
                c.execute("UPDATE lotes_mp SET quantidade = COALESCE(quantidade, 0) + ? WHERE id = ?", (qtd, lote))
        valor = -qtd if tipo == "saida" else qtd
        return _inserir(c, dados["item_tipo"], item["id"], valor, tipo, lote_mp_id=lote, documento=documento,
                        observacao=observacao, usuario=usuario, origem=origem)


def inventariar(dados: dict, usuario: str = "", origem: str = "manual") -> dict:
    """Contagem física: lança o ajuste que leva o saldo ao contado (do item ou do lote)."""
    contado = _decimal(dados.get("contado"), "Quantidade contada", 0, obrigatorio=True)
    with get_conn() as c:
        item = _item(c, str(dados.get("item_tipo") or ""), dados.get("item_id"), dados.get("codigo"))
        lote = _lote(c, item["id"], dados, criar=False) if dados["item_tipo"] == "mp" else None
        atual = saldo(c, dados["item_tipo"], item["id"], lote)
        ajuste = round(contado - atual, 4)
        mov = None
        if abs(ajuste) >= _EPS:
            mov = _inserir(c, dados["item_tipo"], item["id"], ajuste, "ajuste", lote_mp_id=lote,
                           documento=_opcional(dados.get("documento"), 60) or "inventário",
                           observacao=_opcional(dados.get("observacao"), 300) or f"contado {contado:g}, sistema {atual:g}",
                           usuario=usuario, origem=origem)
    return {"saldo_anterior": atual, "contado": contado, "ajuste": ajuste, "movimento_id": mov}


def estornar(movimento_id: int, usuario: str = "") -> int:
    """Desfaz um lançamento manual com um movimento contrário (o original fica)."""
    with get_conn() as c:
        m = c.execute("SELECT * FROM estoque_movimentos WHERE id = ?", (movimento_id,)).fetchone()
        if not m:
            raise ValueError("Movimento não encontrado.")
        if m["tipo"] not in MANUAIS:
            raise ValueError("Movimento automático da produção não se estorna: ele se corrige sozinho "
                             "quando a produção ou o refugo da OP mudam.")
        if m["estornado_por"]:
            raise ValueError("Movimento já estornado.")
        novo = _inserir(c, m["item_tipo"], m["item_id"], -m["quantidade"], "estorno", lote_mp_id=m["lote_mp_id"],
                        documento=m["documento"], observacao=f"estorno do movimento #{m['id']}", usuario=usuario)
        c.execute("UPDATE estoque_movimentos SET estornado_por = ? WHERE id = ?", (novo, m["id"]))
        if m["tipo"] == "entrada" and m["lote_mp_id"]:
            c.execute("UPDATE lotes_mp SET quantidade = MAX(0, COALESCE(quantidade, 0) - ?) WHERE id = ?",
                      (m["quantidade"], m["lote_mp_id"]))
        return novo


def registrar_recebimento(lote_mp_id: int, antes: float | None, usuario: str = "") -> int | None:
    """Lote recebido pela tela de matérias-primas (ou na hora de abastecer): entra no
    estoque a diferença entre a quantidade nova do lote e a anterior."""
    with get_conn() as c:
        lote = c.execute("SELECT * FROM lotes_mp WHERE id = ?", (lote_mp_id,)).fetchone()
        if not lote:
            return None
        delta = round((lote["quantidade"] or 0) - (antes or 0), 4)
        if abs(delta) < _EPS:
            return None
        return _inserir(c, "mp", lote["mp_id"], delta, "entrada", lote_mp_id=lote_mp_id,
                        documento=f"lote {lote['codigo']}", usuario=usuario,
                        observacao="recebimento do lote" if not antes else "correção da quantidade recebida")


def definir_minimo(item_tipo: str, item_id: int, minimo) -> None:
    valor = _decimal(minimo, "Estoque mínimo", 0)
    tabela = {"mp": "materias_primas", "produto": "produtos"}.get(item_tipo)
    if not tabela:
        raise ValueError("Tipo de item inválido.")
    with get_conn() as c:
        if c.execute(f"UPDATE {tabela} SET estoque_minimo = ? WHERE id = ?", (valor, item_id)).rowcount == 0:
            raise ValueError("Item não encontrado.")


# -------------------------------------------------------- baixa pela produção
def _congelar_materiais(c: sqlite3.Connection, ordem_id: int, produto_id: int) -> None:
    if c.execute("SELECT 1 FROM ordem_materiais WHERE ordem_id = ? LIMIT 1", (ordem_id,)).fetchone():
        return
    c.execute("""INSERT INTO ordem_materiais (ordem_id, mp_id, quantidade, perda_pct, revisao)
                 SELECT ?, i.mp_id, i.quantidade, i.perda_pct, f.revisao
                 FROM ficha_itens i JOIN fichas f ON f.produto_id = i.produto_id WHERE i.produto_id = ?""",
              (ordem_id, produto_id))


def _alvo_op(c: sqlite3.Connection, o: sqlite3.Row) -> dict:
    """Quanto a OP deve ter movimentado: {(item_tipo, item_id, lote_mp_id): quantidade}."""
    produzida = o["qtd_produzida"] or 0
    alvo = {("produto", o["produto_id"], None): float(max(0, produzida - (o["qtd_refugo"] or 0)))}
    if produzida <= 0:
        return alvo
    _congelar_materiais(c, o["id"], o["produto_id"])
    maquinas = [r[0] for r in c.execute("SELECT DISTINCT maquina_id FROM contagens WHERE ordem_id = ?", (o["id"],))]
    # OP de conjunto: a ficha é do produto completo. As peças de cada máquina viram
    # "fração de conjunto" (÷ peças por conjunto ÷ nº de peças) para repartir o
    # consumo entre os lotes de MP abastecidos nas máquinas do conjunto.
    ppc = {r[0]: r[1] for r in c.execute(
        "SELECT maquina_id, pecas_por_conjunto FROM ordem_moldes WHERE ordem_id = ? AND maquina_id IS NOT NULL",
        (o["id"],))}
    n_pecas = c.execute("SELECT COUNT(*) FROM ordem_moldes WHERE ordem_id = ?", (o["id"],)).fetchone()[0] or 1
    for m in c.execute("SELECT mp_id, quantidade, perda_pct FROM ordem_materiais WHERE ordem_id = ?", (o["id"],)):
        fator = m["quantidade"] * (1 + (m["perda_pct"] or 0) / 100)
        restante = produzida
        if maquinas:
            marcas = ",".join("?" * len(maquinas))
            usos = c.execute(
                f"SELECT k.lote_mp_id, k.maquina_id, k.inicio_ms, k.fim_ms FROM consumo_mp k "
                f"JOIN lotes_mp l ON l.id = k.lote_mp_id WHERE l.mp_id = ? AND k.maquina_id IN ({marcas}) "
                f"ORDER BY k.inicio_ms", [m["mp_id"], *maquinas]).fetchall()
            for k in usos:
                pecas = c.execute(
                    "SELECT COALESCE(SUM(pecas), 0) FROM contagens WHERE ordem_id = ? AND maquina_id = ? "
                    "AND ref_ms >= ? AND ref_ms < ?",
                    (o["id"], k["maquina_id"], k["inicio_ms"], k["fim_ms"] or 2 ** 62)).fetchone()[0]
                if n_pecas > 1:
                    pecas = pecas / ppc.get(k["maquina_id"], 1) / n_pecas
                pecas = min(pecas, restante)
                if pecas > 0:
                    chave = ("mp", m["mp_id"], k["lote_mp_id"])
                    alvo[chave] = alvo.get(chave, 0.0) - pecas * fator
                    restante -= pecas
        if restante > 0:
            chave = ("mp", m["mp_id"], None)
            alvo[chave] = alvo.get(chave, 0.0) - restante * fator
    return alvo


def sincronizar(ordem_ids=None, agora: int | None = None) -> int:
    """Lança a diferença entre o que as OPs devem ter movimentado e o que já está
    no livro. Sem lista, olha as OPs em produção e as mexidas nos últimos 3 dias."""
    agora = agora or agora_ms()
    n = 0
    with get_conn() as c:
        if ordem_ids is None:
            ordem_ids = [r[0] for r in c.execute(
                "SELECT id FROM ordens WHERE produto_id IS NOT NULL "
                "AND (status IN ('em_producao', 'pausada') OR atualizado_ms >= ?)", (agora - 3 * DIA_MS,))]
        for oid in ordem_ids:
            o = c.execute("SELECT id, numero, produto_id, qtd_produzida, qtd_refugo FROM ordens WHERE id = ?",
                          (oid,)).fetchone()
            if not o or not o["produto_id"]:
                continue
            alvo = _alvo_op(c, o)
            atual = {(r["item_tipo"], r["item_id"], r["lote_mp_id"]): r["total"] for r in c.execute(
                "SELECT item_tipo, item_id, lote_mp_id, SUM(quantidade) AS total FROM estoque_movimentos "
                "WHERE ordem_id = ? AND tipo IN ('consumo_op', 'producao_op') GROUP BY 1, 2, 3", (oid,))}
            for chave in sorted(set(alvo) | set(atual), key=str):
                delta = round(alvo.get(chave, 0.0) - (atual.get(chave) or 0.0), 4)
                if abs(delta) < _EPS:
                    continue
                item_tipo, item_id, lote = chave
                _inserir(c, item_tipo, item_id, delta, "producao_op" if item_tipo == "produto" else "consumo_op",
                         lote_mp_id=lote, ordem_id=oid, documento=f"OP {o['numero']}", origem="auto", ts_ms=agora)
                n += 1
    return n


# --------------------------------------------------------------- consultas
def _empenho(c: sqlite3.Connection) -> dict[int, float]:
    """Matéria-prima que as OPs abertas ainda vão consumir (pelo que falta produzir)."""
    emp: dict[int, float] = {}
    for o in c.execute(f"SELECT id, produto_id, quantidade, qtd_produzida, qtd_refugo FROM ordens "
                       f"WHERE status IN ({','.join('?' * len(_ABERTAS))}) AND produto_id IS NOT NULL "
                       f"AND quantidade > 0", _ABERTAS).fetchall():
        falta = max(0, o["quantidade"] - max(0, o["qtd_produzida"] - o["qtd_refugo"]))
        if not falta:
            continue
        mats = c.execute("SELECT mp_id, quantidade, perda_pct FROM ordem_materiais WHERE ordem_id = ?",
                         (o["id"],)).fetchall() or c.execute(
            "SELECT mp_id, quantidade, perda_pct FROM ficha_itens WHERE produto_id = ?", (o["produto_id"],)).fetchall()
        for m in mats:
            emp[m["mp_id"]] = emp.get(m["mp_id"], 0.0) + falta * m["quantidade"] * (1 + (m["perda_pct"] or 0) / 100)
    return emp


def _situacao(s: dict) -> str:
    if s["saldo"] < -_EPS:
        return "negativo"
    if s.get("disponivel") is not None and s["disponivel"] < -_EPS:
        return "falta"
    if s["minimo"] is not None and s["saldo"] < s["minimo"]:
        return "abaixo"
    return "ok"


def saldos(item_tipo: str = "", busca: str = "") -> list[dict]:
    like = f"%{busca.strip()}%"
    out: list[dict] = []
    with get_conn() as c:
        totais = {(r["item_tipo"], r["item_id"]): (r["total"], r["ultimo"]) for r in c.execute(
            "SELECT item_tipo, item_id, SUM(quantidade) AS total, MAX(ts_ms) AS ultimo "
            "FROM estoque_movimentos GROUP BY 1, 2")}
        if item_tipo in ("", "mp"):
            emp = _empenho(c)
            for r in c.execute("SELECT m.*, f.nome AS fornecedor_nome FROM materias_primas m "
                               "LEFT JOIN fornecedores f ON f.id = m.fornecedor_id "
                               "WHERE (m.ativo = 1 OR m.id IN (SELECT item_id FROM estoque_movimentos "
                               "WHERE item_tipo = 'mp')) AND (m.codigo LIKE ? OR m.descricao LIKE ?) "
                               "ORDER BY m.codigo COLLATE NOCASE", (like, like)):
                total, ultimo = totais.get(("mp", r["id"]), (0.0, None))
                s = {"item_tipo": "mp", "item_id": r["id"], "codigo": r["codigo"], "descricao": r["descricao"],
                     "unidade": r["unidade"], "tipo": r["tipo"], "fornecedor": r["fornecedor_nome"] or "",
                     "minimo": r["estoque_minimo"], "saldo": round(total or 0, 4), "ultimo_ms": ultimo,
                     "empenhado": round(emp.get(r["id"], 0.0), 4)}
                s["disponivel"] = round(s["saldo"] - s["empenhado"], 4)
                s["situacao"] = _situacao(s)
                out.append(s)
        if item_tipo in ("", "produto"):
            a_produzir = {r[0]: r[1] for r in c.execute(
                f"SELECT produto_id, SUM(MAX(0, quantidade - MAX(0, qtd_produzida - qtd_refugo))) FROM ordens "
                f"WHERE status IN ({','.join('?' * len(_ABERTAS))}) AND produto_id IS NOT NULL GROUP BY 1",
                _ABERTAS)}
            for r in c.execute("SELECT * FROM produtos WHERE (ativo = 1 OR id IN (SELECT item_id FROM "
                               "estoque_movimentos WHERE item_tipo = 'produto')) AND (codigo LIKE ? OR "
                               "descricao LIKE ?) ORDER BY codigo COLLATE NOCASE", (like, like)):
                total, ultimo = totais.get(("produto", r["id"]), (0.0, None))
                s = {"item_tipo": "produto", "item_id": r["id"], "codigo": r["codigo"], "descricao": r["descricao"],
                     "unidade": r["unidade"], "tipo": "acabado", "cliente": r["cliente"] or "",
                     "minimo": r["estoque_minimo"], "saldo": round(total or 0, 4), "ultimo_ms": ultimo,
                     "a_produzir": a_produzir.get(r["id"], 0), "disponivel": None}
                s["situacao"] = _situacao(s)
                out.append(s)
    return out


def alertas() -> list[dict]:
    """Itens com saldo negativo, abaixo do mínimo ou sem matéria-prima para as OPs abertas."""
    return [s for s in saldos() if s["situacao"] != "ok"]


def lotes(mp_id: int) -> list[dict]:
    with get_conn() as c:
        return _linhas(c.execute("""
            SELECT l.id, l.codigo, l.fornecedor, l.quantidade AS recebido, l.recebido_ms,
                   COALESCE((SELECT SUM(m.quantidade) FROM estoque_movimentos m WHERE m.lote_mp_id = l.id), 0) AS saldo,
                   (SELECT MAX(k.inicio_ms) FROM consumo_mp k WHERE k.lote_mp_id = l.id) AS ultimo_uso
            FROM lotes_mp l WHERE l.mp_id = ? ORDER BY l.criado_ms DESC""", (mp_id,)))


def movimentos(item_tipo: str = "", item_id: int | None = None, ordem_id: int | None = None, tipo: str = "",
               ini_ms: int | None = None, fim_ms: int | None = None, limite: int = 500) -> list[dict]:
    sql = """
        SELECT e.*, COALESCE(mp.codigo, p.codigo) AS item_codigo, COALESCE(mp.descricao, p.descricao) AS item_descricao,
               COALESCE(mp.unidade, p.unidade) AS unidade, l.codigo AS lote_codigo, o.numero AS ordem_numero
        FROM estoque_movimentos e
        LEFT JOIN materias_primas mp ON e.item_tipo = 'mp' AND mp.id = e.item_id
        LEFT JOIN produtos p ON e.item_tipo = 'produto' AND p.id = e.item_id
        LEFT JOIN lotes_mp l ON l.id = e.lote_mp_id
        LEFT JOIN ordens o ON o.id = e.ordem_id
        WHERE 1 = 1"""
    args: list = []
    for cond, valor in (("e.item_tipo = ?", item_tipo or None), ("e.item_id = ?", item_id),
                        ("e.ordem_id = ?", ordem_id), ("e.tipo = ?", tipo or None),
                        ("e.ts_ms >= ?", ini_ms), ("e.ts_ms < ?", fim_ms)):
        if valor is not None:
            sql += " AND " + cond
            args.append(valor)
    sql += " ORDER BY e.ts_ms DESC, e.id DESC LIMIT ?"
    args.append(max(1, min(int(limite), 5000)))
    with get_conn() as c:
        linhas = _linhas(c.execute(sql, args))
    for m in linhas:
        m["tipo_nome"] = TIPOS.get(m["tipo"], m["tipo"])
    return linhas


def materiais_da_op(ordem_id: int) -> dict:
    """Previsto (ficha × quantidade da OP) x consumido (livro) de cada matéria-prima."""
    with get_conn() as c:
        o = c.execute("SELECT o.id, o.numero, o.produto_id, o.quantidade, o.qtd_produzida, o.qtd_refugo, o.status, "
                      "o.unidade, p.unidade AS produto_unidade FROM ordens o "
                      "LEFT JOIN produtos p ON p.id = o.produto_id WHERE o.id = ?", (ordem_id,)).fetchone()
        if not o:
            raise ValueError("Ordem não encontrada.")
        congelada = c.execute("SELECT 1 FROM ordem_materiais WHERE ordem_id = ? LIMIT 1", (ordem_id,)).fetchone()
        fonte = ("SELECT x.mp_id, x.quantidade, x.perda_pct FROM ordem_materiais x WHERE x.ordem_id = ?", ordem_id) \
            if congelada else ("SELECT x.mp_id, x.quantidade, x.perda_pct FROM ficha_itens x WHERE x.produto_id = ?",
                               o["produto_id"])
        itens = []
        for m in c.execute(fonte[0], (fonte[1],)).fetchall():
            mp = c.execute("SELECT codigo, descricao, unidade FROM materias_primas WHERE id = ?", (m["mp_id"],)).fetchone()
            fator = m["quantidade"] * (1 + (m["perda_pct"] or 0) / 100)
            consumido = -c.execute(
                "SELECT COALESCE(SUM(quantidade), 0) FROM estoque_movimentos WHERE ordem_id = ? AND item_tipo = 'mp' "
                "AND item_id = ? AND tipo = 'consumo_op'", (ordem_id, m["mp_id"])).fetchone()[0]
            itens.append({"mp_id": m["mp_id"], "mp_codigo": mp["codigo"], "mp_descricao": mp["descricao"],
                          "unidade": mp["unidade"], "por_peca": m["quantidade"], "perda_pct": m["perda_pct"],
                          "previsto": round((o["quantidade"] or 0) * fator, 4), "consumido": round(consumido, 4)})
        produzido = c.execute(
            "SELECT COALESCE(SUM(quantidade), 0) FROM estoque_movimentos WHERE ordem_id = ? AND tipo = 'producao_op'",
            (ordem_id,)).fetchone()[0]
    ordem = dict(o)
    ordem["unidade"] = unidades.da_linha(ordem.pop("produto_unidade"), ordem["unidade"])
    return {"ordem": ordem, "ficha_congelada": bool(congelada), "itens": itens,
            "acabado_lancado": round(produzido, 4)}
