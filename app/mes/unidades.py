"""Unidade da quantidade produzida: peça (contada) ou quilo (pesado).

A unidade é a do produto (`produtos.unidade`, PC por padrão). Injetora conta peças
inteiras; extrusora produz em kg, com até 3 casas — também na OP sem produto (a que
nasceu do cartão) e na produção sem OP. Unidade que o ERP manda com outro
nome (UN, PÇ, CX...) continua contando como peça — só KG muda a regra, e o texto
gravado no produto não é alterado.

Peças e kg nunca se somam: os totais da fábrica saem por unidade.
"""
from __future__ import annotations

import math

PC, KG = "PC", "KG"
ORDEM = (PC, KG)
_INFO = {PC: {"sigla": "pç", "nome": "peças", "casas": 0},
         KG: {"sigla": "kg", "nome": "kg", "casas": 3}}


def sql_tipo(alias: str = "pr", ordem: str | None = None, contagem: str | None = None,
             maquina: str | None = None) -> str:
    """Expressão SQL do tipo (PC/KG) de uma linha, a partir dos aliases da consulta.

    - `alias` (produtos): vale a unidade do produto;
    - `ordem` (ordens): OP sem produto usa a unidade gravada na OP — KG quando é de
      extrusora (`ordens.unidade`);
    - `contagem` (contagens): linha da extrusora (tem rotações) é sempre kg, com ou sem OP;
    - `maquina` (maquinas, junto com `ordem`): o que não tem OP numa extrusora (refugo,
      lote) é kg.
    Fora isso, peça: OP do cartão numa injetora, produção sem OP."""
    un = f"{alias}.unidade"
    if ordem:
        extra = f", CASE WHEN {ordem}.id IS NULL AND {maquina}.tipo = 'extrusora' THEN 'KG' END" if maquina else ""
        un = f"COALESCE({alias}.unidade, {ordem}.unidade{extra})"
    cond = f"{un} = 'KG'"
    if contagem:
        cond = f"{contagem}.rotacoes IS NOT NULL OR {cond}"
    return f"(CASE WHEN {cond} THEN 'KG' ELSE 'PC' END)"


def tipo(unidade) -> str:
    """PC ou KG — o que vale para a conta."""
    return KG if str(unidade or "").strip().upper() == KG else PC


def da_linha(produto_unidade, unidade_op=None) -> str:
    """PC/KG de uma OP: a unidade do produto; sem produto, a gravada na OP (KG quando a
    OP nasceu do cartão numa extrusora)."""
    return tipo(produto_unidade if produto_unidade is not None else unidade_op)


def sigla(unidade) -> str:
    return _INFO[tipo(unidade)]["sigla"]


def casas(unidade) -> int:
    return _INFO[tipo(unidade)]["casas"]


def info(unidade) -> dict:
    u = tipo(unidade)
    return {"unidade": u, **_INFO[u]}


def quantidade(valor, unidade, campo: str = "Quantidade", minimo: int = 1, obrigatorio: bool = True):
    """Valida uma quantidade na unidade do produto.

    Peça: inteiro, exatamente como sempre foi (a parte decimal é descartada).
    Kg: decimal com até 3 casas, maior que zero.
    """
    from app.mes import cadastros
    if tipo(unidade) == PC:
        return cadastros._inteiro(valor, campo, minimo, obrigatorio=obrigatorio)
    q = cadastros._decimal(valor, campo, obrigatorio=obrigatorio)
    if q is None:
        return None
    if not math.isfinite(q):
        raise ValueError(f"{campo}: número inválido.")
    q = round(q, 3)
    if q <= 0:
        raise ValueError(f"{campo}: precisa ser maior que zero.")
    return q


def arredondar(valor, unidade):
    """Tira o ruído de ponto flutuante das contas em kg (10,3 − 0,1 = 10,2, não 10,200000000000001).
    Peça volta intacta."""
    if valor is None or tipo(unidade) == PC:
        return valor
    return round(valor, 3)


def progresso(boas, quantidade) -> tuple[float | None, bool]:
    """(% feito, chegou à quantidade planejada?). Sem quantidade: (None, False).
    100% só quando ela foi atingida: 4.999 de 5.000 é 99,9%."""
    if not quantidade or quantidade < 0:
        return None, False
    if boas >= quantidade:
        return 100.0, True
    return min(99.9, round(boas / quantidade * 100, 1)), False


def fmt(valor, unidade, com_sigla: bool = True) -> str:
    """Número no padrão brasileiro com a sigla: 1.234 pç · 1.234,5 kg."""
    if valor is None:
        return "—"
    n = casas(unidade)
    s = f"{float(valor):,.{n}f}"
    if n:
        s = s.rstrip("0").rstrip(".")
    s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} {sigla(unidade)}" if com_sigla else s


def totais(por_unidade: dict) -> list[dict]:
    """{"PC": 1200, "KG": 35.5} → lista na ordem fixa (peças primeiro), só o que tem quantidade."""
    out = []
    for u in ORDEM:
        q = por_unidade.get(u) or 0
        if q:
            out.append({"unidade": u, "sigla": sigla(u), "quantidade": arredondar(q, u)})
    return out


def texto_totais(lista: list[dict]) -> str:
    """"12.340 pç · 3.420,5 kg" (ou "0 pç" quando não houve produção)."""
    return " · ".join(fmt(t["quantidade"], t["unidade"]) for t in lista) or fmt(0, PC)


def do_produto(c, produto_id: int | None) -> str:
    if not produto_id:
        return PC
    row = c.execute("SELECT unidade FROM produtos WHERE id = ?", (produto_id,)).fetchone()
    return tipo(row[0]) if row else PC


def da_ordem(c, ordem_id: int | None, maquina_id: int | None = None) -> str:
    """Unidade de uma OP. Sem OP, a da máquina: extrusora produz em kg."""
    if not ordem_id:
        if maquina_id and c.execute("SELECT 1 FROM maquinas WHERE id = ? AND tipo = 'extrusora'",
                                    (maquina_id,)).fetchone():
            return KG
        return PC
    row = c.execute("SELECT p.unidade, o.unidade FROM ordens o LEFT JOIN produtos p ON p.id = o.produto_id "
                    "WHERE o.id = ?", (ordem_id,)).fetchone()
    return da_linha(row[0], row[1]) if row else PC
