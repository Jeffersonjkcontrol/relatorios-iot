"""Ficha técnica (módulo Ficha técnica): o que cada peça consome e onde é feita.

- Lista de materiais por PEÇA PRODUZIDA (boa ou ruim — a refugada também gastou
  resina), na unidade da matéria-prima, mais uma perda de processo em %.
- Resina: quantidade = (peso da peça + galho ÷ cavidades) ÷ 1000 kg — a tela
  calcula a partir do peso; quem preferir digita direto.
- Produto em kg (extrusão): materiais por KG PRODUZIDO. A tela ajuda com a
  formulação em %: PEAD 96% + master 3% + aditivo 1% → 0,96 / 0,03 / 0,01 kg por
  kg; a perda de processo continua em Perda %. Só a quantidade é gravada — o % é
  ela × 100 (`pct` e `formulacao_pct`, somando as matérias-primas em kg).
- Roteiro: molde (na extrusão, a matriz) e máquina preferida. Uma OP nova sem
  molde/máquina já vem com eles.

Cada vez que a ficha é salva a revisão sobe. A OP guarda a cópia da ficha quando
começa a produzir (ordem_materiais) — ver estoque.py.
"""
from __future__ import annotations

import sqlite3

from app.mes import cadastros, unidades
from app.mes.cadastros import _decimal, _inteiro, _linhas, _opcional
from app.mes.db import agora_ms, get_conn

_SQL_ITENS = """
    SELECT i.mp_id, i.quantidade, i.perda_pct, i.observacao,
           mp.codigo AS mp_codigo, mp.descricao AS mp_descricao, mp.unidade AS mp_unidade, mp.tipo AS mp_tipo
    FROM ficha_itens i JOIN materias_primas mp ON mp.id = i.mp_id
    WHERE i.produto_id = ? ORDER BY mp.tipo, mp.codigo COLLATE NOCASE
"""


def _cavidades(c: sqlite3.Connection, produto: dict, molde_id: int | None) -> int:
    if molde_id:
        row = c.execute("SELECT cavidades FROM moldes WHERE id = ?", (molde_id,)).fetchone()
        if row and row["cavidades"]:
            return int(row["cavidades"])
    return int(produto.get("cavidades") or 1)


def obter(produto_id: int) -> dict | None:
    """Ficha do produto (ou None se ainda não tem)."""
    produto = cadastros.obter_produto(produto_id)
    if not produto:
        raise ValueError("Produto não encontrado.")
    with get_conn() as c:
        f = c.execute("""
            SELECT f.*, m.codigo AS molde_codigo, q.codigo AS maquina_codigo, q.nome AS maquina_nome
            FROM fichas f LEFT JOIN moldes m ON m.id = f.molde_id LEFT JOIN maquinas q ON q.id = f.maquina_id
            WHERE f.produto_id = ?""", (produto_id,)).fetchone()
        if not f:
            return None
        f = dict(f)
        f["itens"] = _linhas(c.execute(_SQL_ITENS, (produto_id,)))
        f["cavidades"] = _cavidades(c, produto, f["molde_id"])
    f["produto_codigo"], f["produto_descricao"] = produto["codigo"], produto["descricao"]
    f["peso_g"] = produto.get("peso_g")
    f["unidade"] = unidades.tipo(produto.get("unidade"))
    if f["unidade"] == unidades.KG:          # formulação: kg de MP por kg de produto, em %
        for i in f["itens"]:
            i["pct"] = round(i["quantidade"] * 100, 4) if unidades.tipo(i["mp_unidade"]) == unidades.KG else None
        f["formulacao_pct"] = round(sum(i["pct"] for i in f["itens"] if i["pct"] is not None), 4)
    return f


def listar() -> list[dict]:
    """Produtos com o resumo da ficha (para a tabela da tela)."""
    with get_conn() as c:
        return _linhas(c.execute("""
            SELECT p.id AS produto_id, p.codigo AS produto_codigo, p.descricao AS produto_descricao,
                   f.revisao, f.atualizado_ms, f.atualizado_por, m.codigo AS molde_codigo,
                   q.codigo AS maquina_codigo,
                   (SELECT COUNT(*) FROM ficha_itens i WHERE i.produto_id = p.id) AS itens
            FROM produtos p LEFT JOIN fichas f ON f.produto_id = p.id
            LEFT JOIN moldes m ON m.id = f.molde_id LEFT JOIN maquinas q ON q.id = f.maquina_id
            WHERE p.ativo = 1 OR f.produto_id IS NOT NULL
            ORDER BY (f.produto_id IS NULL), p.codigo COLLATE NOCASE"""))


def _resolver_mp(c: sqlite3.Connection, item: dict) -> int:
    if item.get("mp_id"):
        row = c.execute("SELECT id FROM materias_primas WHERE id = ?", (int(item["mp_id"]),)).fetchone()
    else:
        codigo = str(item.get("mp_codigo") or "").strip()
        if not codigo:
            raise ValueError("Informe a matéria-prima de cada item da ficha.")
        row = c.execute("SELECT id FROM materias_primas WHERE codigo = ? COLLATE NOCASE", (codigo,)).fetchone()
        if not row:
            raise ValueError(f"Matéria-prima '{codigo}' não cadastrada.")
    if not row:
        raise ValueError("Matéria-prima não encontrada.")
    return row["id"]


def salvar(produto_id: int, dados: dict, usuario: str = "") -> int:
    """Grava a ficha inteira (roteiro + itens, que substituem os anteriores). Devolve a revisão."""
    produto = cadastros.obter_produto(produto_id)
    if not produto:
        raise ValueError("Produto não encontrado.")
    molde_id = None
    if dados.get("molde_id"):
        molde_id = int(dados["molde_id"])
    elif str(dados.get("molde_codigo") or "").strip():
        m = cadastros.obter_molde_por_codigo(str(dados["molde_codigo"]))
        if not m:
            raise ValueError(f"Molde '{dados['molde_codigo']}' não cadastrado.")
        molde_id = m["id"]
    maquina_id = _inteiro(dados.get("maquina_id"), "Máquina", obrigatorio=False)
    if maquina_id is None and str(dados.get("maquina") or "").strip():
        q = cadastros.obter_maquina_por_codigo(str(dados["maquina"]))
        if not q:
            raise ValueError(f"Máquina '{dados['maquina']}' não encontrada.")
        maquina_id = q["id"]
    galho = _decimal(dados.get("peso_galho_g"), "Peso do galho (g)", 0)
    observacao = _opcional(dados.get("observacao"), 1000)
    itens = dados.get("itens") or []
    if not isinstance(itens, list):
        raise ValueError("Itens da ficha inválidos.")
    agora = agora_ms()
    por = "Quantidade por " + ("kg" if unidades.tipo(produto.get("unidade")) == unidades.KG else "peça")
    with get_conn() as c:
        limpos, vistos = [], set()
        for item in itens:
            if not isinstance(item, dict):
                raise ValueError("Itens da ficha inválidos.")
            mp_id = _resolver_mp(c, item)
            if mp_id in vistos:
                raise ValueError("A mesma matéria-prima aparece duas vezes na ficha.")
            vistos.add(mp_id)
            qtd = _decimal(item.get("quantidade"), por, obrigatorio=True)
            if qtd <= 0:
                raise ValueError(f"{por}: precisa ser maior que zero.")
            perda = _decimal(item.get("perda_pct"), "Perda (%)", 0) or 0.0
            if perda > 100:
                raise ValueError("Perda (%): o máximo é 100.")
            limpos.append((mp_id, qtd, perda, _opcional(item.get("observacao"), 200)))
        atual = c.execute("SELECT revisao FROM fichas WHERE produto_id = ?", (produto_id,)).fetchone()
        revisao = (atual["revisao"] + 1) if atual else 1
        if atual:
            c.execute("UPDATE fichas SET molde_id = ?, maquina_id = ?, peso_galho_g = ?, observacao = ?, "
                      "revisao = ?, atualizado_ms = ?, atualizado_por = ? WHERE produto_id = ?",
                      (molde_id, maquina_id, galho, observacao, revisao, agora, usuario, produto_id))
        else:
            c.execute("INSERT INTO fichas (produto_id, molde_id, maquina_id, peso_galho_g, observacao, revisao, "
                      "atualizado_ms, atualizado_por) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      (produto_id, molde_id, maquina_id, galho, observacao, revisao, agora, usuario))
        c.execute("DELETE FROM ficha_itens WHERE produto_id = ?", (produto_id,))
        c.executemany("INSERT INTO ficha_itens (produto_id, mp_id, quantidade, perda_pct, observacao) "
                      "VALUES (?, ?, ?, ?, ?)", [(produto_id, *x) for x in limpos])
    return revisao


def excluir(produto_id: int) -> None:
    with get_conn() as c:
        c.execute("DELETE FROM fichas WHERE produto_id = ?", (produto_id,))


def roteiro(c: sqlite3.Connection, produto_id: int) -> dict:
    """Molde e máquina preferidos do produto (vazio se não tem ficha)."""
    row = c.execute("SELECT molde_id, maquina_id FROM fichas WHERE produto_id = ?", (produto_id,)).fetchone()
    return dict(row) if row else {}


def necessidade(produto_id: int, pecas: float) -> list[dict]:
    """Quanto de cada matéria-prima `pecas` peças (ou kg, em produto em kg) consomem pela ficha atual."""
    with get_conn() as c:
        itens = _linhas(c.execute(_SQL_ITENS, (produto_id,)))
    for i in itens:
        i["necessario"] = round(pecas * i["quantidade"] * (1 + i["perda_pct"] / 100), 4)
    return itens
