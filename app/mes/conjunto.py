"""OP de conjunto: um produto completo montado com peças de moldes diferentes.

Exemplo: o "Balde 20 L completo" precisa de 1 corpo (molde M-CORPO na INJ05),
1 tampa (M-TAMPA na INJ12) e 1 alça (M-ALCA na INJ20). A OP é do produto
completo; cada molde é uma LINHA da OP, que roda na sua máquina.

Regras:
- A produção da OP é de CONJUNTOS: em cada linha, peças ÷ peças por conjunto
  (arredondado para baixo); a OP vale o MENOR desses números — a peça mais
  atrasada manda (gargalo). Não existe estoque separado de peça.
- Refugo: os conjuntos que não fecham por causa de peça refugada.
  qtd_produzida − qtd_refugo = conjuntos completos com peças boas.
- Qual linha recebe cada contagem: a do molde que a máquina informou; sem molde
  (ou com um molde que não é de nenhuma linha), a linha daquela máquina.
- Com uma linha só a OP é a normal (molde_id / maquina_id na própria OP).
"""
from __future__ import annotations

import sqlite3

from app.mes import cadastros
from app.mes.db import get_conn

MAX_LINHAS = 20

# contagem/refugo → linha: o molde casa; sem molde (ou molde fora do conjunto), a máquina casa
_FORA = "(SELECT x.molde_id FROM ordem_moldes x WHERE x.ordem_id = l.ordem_id)"
CASA_CONTAGEM = (f"(k.molde_id = l.molde_id OR (k.maquina_id = l.maquina_id AND "
                 f"(k.molde_id IS NULL OR k.molde_id NOT IN {_FORA})))")
_CASA_REFUGO = (f"(lt.molde_id = l.molde_id OR (r.maquina_id = l.maquina_id AND "
                f"(lt.molde_id IS NULL OR lt.molde_id NOT IN {_FORA})))")

_SQL = f"""
    SELECT l.id, l.ordem_id, l.molde_id, l.maquina_id, l.pecas_por_conjunto, l.seq,
           m.codigo AS molde_codigo, m.descricao AS molde_descricao,
           m.cavidades AS molde_cavidades, m.ciclo_padrao_s AS molde_ciclo_s,
           q.codigo AS maquina_codigo, q.nome AS maquina_nome, q.cavidades_padrao,
           COALESCE((SELECT SUM(k.pecas) FROM contagens k
                      WHERE k.ordem_id = l.ordem_id AND {CASA_CONTAGEM}), 0) AS pecas,
           COALESCE((SELECT SUM(r.quantidade) FROM refugos r LEFT JOIN lotes lt ON lt.id = r.lote_id
                      WHERE r.ordem_id = l.ordem_id AND {_CASA_REFUGO}), 0) AS refugo,
           (SELECT 1 FROM ordem_execucoes e WHERE e.ordem_id = l.ordem_id
             AND e.maquina_id = l.maquina_id AND e.fim_ms IS NULL) AS rodando
    FROM ordem_moldes l
    JOIN moldes m ON m.id = l.molde_id
    LEFT JOIN maquinas q ON q.id = l.maquina_id
"""


def _completar(l: dict) -> dict:
    ppc = max(1, l["pecas_por_conjunto"] or 1)
    l["boas"] = max(0, l["pecas"] - l["refugo"])
    l["conjuntos"] = l["pecas"] // ppc
    l["conjuntos_boas"] = l["boas"] // ppc
    l["ciclo_s"] = l["molde_ciclo_s"]
    l["cavidades"] = l["molde_cavidades"] or l["cavidades_padrao"] or 1
    l["rodando"] = bool(l["rodando"])
    return l


def linhas(c: sqlite3.Connection, ordem_ids) -> dict[int, list[dict]]:
    """{ordem_id: [linhas]} — só das OPs que são de conjunto."""
    ids = sorted({int(i) for i in ordem_ids})
    out: dict[int, list[dict]] = {}
    for i in range(0, len(ids), 500):
        bloco = ids[i:i + 500]
        for r in c.execute(_SQL + f" WHERE l.ordem_id IN ({','.join('?' * len(bloco))}) "
                                  "ORDER BY l.ordem_id, l.seq, l.id", bloco):
            out.setdefault(r["ordem_id"], []).append(_completar(dict(r)))
    return out


def totais(lista: list[dict]) -> tuple[int, int]:
    """(qtd_produzida, qtd_refugo) da OP em conjuntos."""
    produzida = min(l["conjuntos"] for l in lista)
    boas = min(l["conjuntos_boas"] for l in lista)
    return produzida, produzida - boas


def recalcular(c: sqlite3.Connection, ordem_ids) -> None:
    """Regrava produzida/refugo das OPs de conjunto (chamado depois da soma simples)."""
    for oid, lista in linhas(c, ordem_ids).items():
        produzida, refugo = totais(lista)
        c.execute("UPDATE ordens SET qtd_produzida = ?, qtd_refugo = ? WHERE id = ?", (produzida, refugo, oid))


def anexar(c: sqlite3.Connection, ops: list[dict]) -> list[dict]:
    """Acrescenta 'linhas' (com progresso de cada peça) nas OPs de conjunto."""
    alvo = [o for o in ops if o.get("conjunto")]
    if not alvo:
        return ops
    por_op = linhas(c, [o["id"] for o in alvo])
    for o in alvo:
        lista = por_op.get(o["id"], [])
        gargalo = min((l["conjuntos_boas"] for l in lista), default=None)
        for l in lista:
            ppc = l["pecas_por_conjunto"]
            l["necessarias"] = o["quantidade"] * ppc if o["quantidade"] else None
            l["restante_pecas"] = max(0, l["necessarias"] - l["boas"]) if l["necessarias"] else None
            l["pct"] = round(min(100.0, l["conjuntos_boas"] / o["quantidade"] * 100), 1) if o["quantidade"] else None
            l["gargalo"] = len(lista) > 1 and l["conjuntos_boas"] == gargalo
        o["linhas"] = lista
    return ops


def eh_conjunto(c: sqlite3.Connection, ordem_id: int) -> bool:
    return c.execute("SELECT 1 FROM ordem_moldes WHERE ordem_id = ? LIMIT 1", (ordem_id,)).fetchone() is not None


def molde_na_maquina(c: sqlite3.Connection, ordem_id: int, maquina_id: int) -> tuple[bool, int | None]:
    """(é conjunto?, molde da linha que roda nesta máquina)."""
    rows = c.execute("SELECT molde_id, maquina_id FROM ordem_moldes WHERE ordem_id = ? ORDER BY seq, id",
                     (ordem_id,)).fetchall()
    if not rows:
        return False, None
    for r in rows:
        if r["maquina_id"] == maquina_id:
            return True, r["molde_id"]
    return True, None


def peca_na_maquina(lista: list[dict], maquina_id: int, molde_codigo: str | None = None) -> dict | None:
    """A linha que roda nesta máquina: a do molde que ela informou, senão a planejada para ela."""
    return next((l for l in lista if molde_codigo and l["molde_codigo"] == molde_codigo),
                next((l for l in lista if l["maquina_id"] == maquina_id), None))


def maquinas(c: sqlite3.Connection, ordem_id: int) -> list[int]:
    return [r[0] for r in c.execute(
        "SELECT DISTINCT maquina_id FROM ordem_moldes WHERE ordem_id = ? AND maquina_id IS NOT NULL "
        "ORDER BY seq", (ordem_id,))]


# --------------------------------------------------------------- gravação
def normalizar(itens, origem: str = "manual") -> list[dict]:
    """Valida a lista recebida da tela/ERP: [{molde_id|molde_codigo, maquina_id|maquina,
    pecas_por_conjunto}]. Abre conexões próprias: chamar FORA de uma transação."""
    if itens is None:
        return []
    if not isinstance(itens, list):
        raise ValueError("Moldes da OP: lista inválida.")
    externo = origem != "manual"
    out, vistos = [], set()
    for n, it in enumerate(itens, start=1):
        if not isinstance(it, dict):
            raise ValueError("Moldes da OP: linha inválida.")
        molde = None
        if str(it.get("molde_id") or "").strip():
            molde = cadastros.obter_molde(int(it["molde_id"]))
        elif str(it.get("molde_codigo") or "").strip():
            codigo = str(it["molde_codigo"]).strip()
            molde = cadastros.obter_molde_por_codigo(codigo)
            if not molde and externo:
                molde = cadastros.obter_molde(cadastros.salvar_molde({"codigo": codigo, "descricao": codigo},
                                                                     origem=origem))
            elif not molde:
                raise ValueError(f"Molde '{codigo}' não cadastrado.")
        else:
            continue                                  # linha em branco na tela
        if not molde:
            raise ValueError(f"Linha {n}: molde não existe.")
        if molde["id"] in vistos:
            raise ValueError(f"O molde {molde['codigo']} aparece duas vezes na OP.")
        vistos.add(molde["id"])
        maquina = None
        if str(it.get("maquina_id") or "").strip():
            maquina = cadastros.obter_maquina(int(it["maquina_id"]))
            if not maquina:
                raise ValueError(f"Linha {n}: máquina não existe.")
        elif str(it.get("maquina") or "").strip():
            maquina = cadastros.obter_maquina_por_codigo(str(it["maquina"]).strip())
            if not maquina:
                raise ValueError(f"Máquina '{it['maquina']}' não cadastrada no MES.")
        ppc = cadastros._inteiro(it.get("pecas_por_conjunto") or 1, f"Peças por conjunto ({molde['codigo']})", 1, 1000)
        out.append({"molde_id": molde["id"], "molde_codigo": molde["codigo"],
                    "maquina_id": maquina["id"] if maquina else None, "pecas_por_conjunto": ppc})
    if len(out) > MAX_LINHAS:
        raise ValueError(f"No máximo {MAX_LINHAS} moldes por OP.")
    maqs = [l["maquina_id"] for l in out if l["maquina_id"]]
    if len(maqs) != len(set(maqs)):
        raise ValueError("Duas peças do conjunto na mesma máquina: cada molde precisa da sua máquina "
                         "(ou deixe a máquina em branco e defina depois).")
    return out


def gravar(c: sqlite3.Connection, ordem_id: int, lista: list[dict]) -> None:
    c.execute("DELETE FROM ordem_moldes WHERE ordem_id = ?", (ordem_id,))
    for seq, l in enumerate(lista):
        c.execute("INSERT INTO ordem_moldes (ordem_id, molde_id, maquina_id, pecas_por_conjunto, seq) "
                  "VALUES (?, ?, ?, ?, ?)", (ordem_id, l["molde_id"], l["maquina_id"], l["pecas_por_conjunto"], seq))


def assinatura(lista: list[dict]) -> list[tuple]:
    return [(l["molde_id"], l["maquina_id"], l["pecas_por_conjunto"]) for l in lista]


def ultimo_do_produto(produto_id: int) -> dict | None:
    """Moldes da última OP de conjunto do produto — a tela sugere a mesma estrutura."""
    with get_conn() as c:
        row = c.execute("SELECT o.id, o.numero FROM ordens o WHERE o.produto_id = ? AND EXISTS "
                        "(SELECT 1 FROM ordem_moldes l WHERE l.ordem_id = o.id) ORDER BY o.id DESC LIMIT 1",
                        (produto_id,)).fetchone()
        if not row:
            return None
        lista = c.execute("SELECT l.molde_id, l.maquina_id, l.pecas_por_conjunto, m.codigo AS molde_codigo "
                          "FROM ordem_moldes l JOIN moldes m ON m.id = l.molde_id WHERE l.ordem_id = ? "
                          "ORDER BY l.seq, l.id", (row["id"],)).fetchall()
    return {"ordem_numero": row["numero"], "moldes": [dict(r) for r in lista]}
