"""Cadastros mestres (módulo Cadastros mestres): clientes e fornecedores.

As duas tabelas têm o mesmo formato; o que muda é onde cada uma é usada:
- cliente    → produtos (cliente_id); a OP continua com o nome em texto
- fornecedor → matérias-primas e lotes de matéria-prima recebidos

Em modo integrado o ERP manda os cadastros pela API (/api/v1/clientes e
/api/v1/fornecedores), com o mesmo `codigo` como chave.
"""
from __future__ import annotations

import re
import sqlite3

from app.mes.cadastros import _bool, _linhas, _opcional, _texto
from app.mes.db import agora_ms, get_conn

TABELAS = {"clientes": "Cliente", "fornecedores": "Fornecedor"}
CAMPOS = ("codigo", "nome", "documento", "contato", "telefone", "email", "cidade", "uf", "observacao", "ativo")
_UF = {"AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA", "PB", "PR", "PE",
       "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO"}


def _tabela(tabela: str) -> str:
    if tabela not in TABELAS:
        raise ValueError("Cadastro desconhecido.")
    return tabela


def _dv_ok(digitos: str) -> bool:
    """Confere os dígitos verificadores de CPF (11) ou CNPJ (14)."""
    if len(set(digitos)) == 1:
        return False
    if len(digitos) == 11:
        pesos = [list(range(10, 1, -1)), list(range(11, 1, -1))]
    else:
        pesos = [[5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]]
    for i, p in enumerate(pesos):
        base = digitos[:len(p)]
        resto = sum(int(d) * w for d, w in zip(base, p)) % 11
        dv = 0 if resto < 2 else 11 - resto
        if int(digitos[len(p)]) != dv:
            return False
    return True


def documento(valor) -> str:
    """CNPJ/CPF só com dígitos. Vazio é aceito (cliente do exterior, cadastro rápido)."""
    d = re.sub(r"\D", "", str(valor or ""))
    if not d:
        return ""
    if len(d) not in (11, 14) or not _dv_ok(d):
        raise ValueError("CNPJ/CPF inválido: confira os números.")
    return d


def _limpar(dados: dict, rotulo: str) -> dict:
    email = _opcional(dados.get("email"), 120)
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("E-mail inválido.")
    uf = _opcional(dados.get("uf"), 2).upper()
    if uf and uf not in _UF:
        raise ValueError("UF inválida.")
    return {
        "codigo": _texto(dados.get("codigo"), "Código", 1, 40),
        "nome": _texto(dados.get("nome"), f"Nome do {rotulo.lower()}", 2, 120),
        "documento": documento(dados.get("documento")),
        "contato": _opcional(dados.get("contato"), 80),
        "telefone": _opcional(dados.get("telefone"), 40),
        "email": email,
        "cidade": _opcional(dados.get("cidade"), 80),
        "uf": uf,
        "observacao": _opcional(dados.get("observacao"), 500),
        "ativo": _bool(dados.get("ativo", 1)),
    }


def listar(tabela: str, busca: str = "", so_ativos: bool = False, limite: int = 1000) -> list[dict]:
    t = _tabela(tabela)
    sql = f"SELECT * FROM {t} WHERE 1 = 1"
    args: list = []
    if so_ativos:
        sql += " AND ativo = 1"
    if busca:
        like = f"%{busca.strip()}%"
        sql += " AND (codigo LIKE ? OR nome LIKE ? OR documento LIKE ? OR cidade LIKE ?)"
        args += [like, like, like, like]
    sql += " ORDER BY nome COLLATE NOCASE LIMIT ?"
    args.append(limite)
    with get_conn() as c:
        return _linhas(c.execute(sql, args))


def obter(tabela: str, item_id: int) -> dict | None:
    t = _tabela(tabela)
    with get_conn() as c:
        row = c.execute(f"SELECT * FROM {t} WHERE id = ?", (item_id,)).fetchone()
    return dict(row) if row else None


def achar(c: sqlite3.Connection, tabela: str, texto) -> int | None:
    """Id pelo código ou pelo nome exato (é o que as telas mandam no campo de texto)."""
    t = _tabela(tabela)
    s = str(texto or "").strip()
    if not s:
        return None
    row = c.execute(f"SELECT id FROM {t} WHERE codigo = ? COLLATE NOCASE OR nome = ? COLLATE NOCASE "
                    f"ORDER BY (codigo = ? COLLATE NOCASE) DESC LIMIT 1", (s, s, s)).fetchone()
    return row["id"] if row else None


def salvar(tabela: str, dados: dict, origem: str = "manual") -> int:
    """Cria ou atualiza pelo id (se vier) ou pelo código — idempotente para o ERP."""
    t = _tabela(tabela)
    v = _limpar(dados, TABELAS[t])
    agora = agora_ms()
    try:
        with get_conn() as c:
            item_id = int(dados["id"]) if dados.get("id") else None
            if item_id is None:
                row = c.execute(f"SELECT id FROM {t} WHERE codigo = ? COLLATE NOCASE", (v["codigo"],)).fetchone()
                item_id = row["id"] if row else None
            if item_id is None:
                return c.execute(
                    f"INSERT INTO {t} ({', '.join(CAMPOS)}, origem, criado_ms, atualizado_ms) "
                    f"VALUES ({', '.join('?' * len(CAMPOS))}, ?, ?, ?)",
                    [v[k] for k in CAMPOS] + [origem, agora, agora]).lastrowid
            cur = c.execute(f"UPDATE {t} SET {', '.join(k + ' = ?' for k in CAMPOS)}, atualizado_ms = ? "
                            f"WHERE id = ?", [v[k] for k in CAMPOS] + [agora, item_id])
            if cur.rowcount == 0:
                raise ValueError(f"{TABELAS[t]} não encontrado.")
            return item_id
    except sqlite3.IntegrityError:
        raise ValueError(f"Já existe um {TABELAS[t].lower()} com o código '{v['codigo']}'.")


def excluir(tabela: str, item_id: int) -> None:
    t = _tabela(tabela)
    usos = {"clientes": [("produtos", "cliente_id", "produto(s)")],
            "fornecedores": [("materias_primas", "fornecedor_id", "matéria(s)-prima(s)"),
                             ("lotes_mp", "fornecedor_id", "lote(s) recebido(s)")]}[t]
    with get_conn() as c:
        for tab, col, rotulo in usos:
            n = c.execute(f"SELECT COUNT(*) FROM {tab} WHERE {col} = ?", (item_id,)).fetchone()[0]
            if n:
                raise ValueError(f"{TABELAS[t]} usado em {n} {rotulo} — desative em vez de excluir.")
        c.execute(f"DELETE FROM {t} WHERE id = ?", (item_id,))
