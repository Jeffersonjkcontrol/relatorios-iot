"""Qualidade básica (módulo Qualidade): plano de inspeção por produto e inspeção
por amostragem nas OPs.

Plano: a cada N minutos de produção, inspecionar uma amostra de X peças.
Inspeção atrasada: OP em produção cujo plano venceu desde a última inspeção (ou
desde que a OP entrou na máquina, se ainda não teve nenhuma).

As tabelas existem sempre; a licença só decide se as telas e rotas aparecem.
"""
from __future__ import annotations

from app.mes import cadastros, eventos, lotes, ordens, tempo
from app.mes.db import agora_ms, get_conn

RESULTADOS = {"aprovado": "Aprovado", "reprovado": "Reprovado"}


# ------------------------------------------------------------------ planos
def listar_planos() -> list[dict]:
    with get_conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT pl.*, p.codigo AS produto_codigo, p.descricao AS produto_descricao "
            "FROM planos_inspecao pl JOIN produtos p ON p.id = pl.produto_id ORDER BY p.codigo COLLATE NOCASE")]


def salvar_plano(dados: dict) -> None:
    """Grava (ou remove, com intervalo vazio) o plano de inspeção de um produto."""
    produto_id = cadastros._inteiro(dados.get("produto_id"), "Produto")
    if not cadastros.obter_produto(produto_id):
        raise ValueError("Produto não encontrado.")
    intervalo = cadastros._inteiro(dados.get("intervalo_min"), "Intervalo (min)", 5, 24 * 60, obrigatorio=False)
    with get_conn() as c:
        if not intervalo:
            c.execute("DELETE FROM planos_inspecao WHERE produto_id = ?", (produto_id,))
            return
        amostra = cadastros._inteiro(dados.get("amostra") or 1, "Amostra (peças)", 1, 10000)
        instrucoes = cadastros._opcional(dados.get("instrucoes"), 500)
        c.execute(
            "INSERT INTO planos_inspecao (produto_id, intervalo_min, amostra, instrucoes, atualizado_ms) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (produto_id) DO UPDATE SET intervalo_min = excluded.intervalo_min, "
            "amostra = excluded.amostra, instrucoes = excluded.instrucoes, atualizado_ms = excluded.atualizado_ms",
            (produto_id, intervalo, amostra, instrucoes, agora_ms()))


def plano_da_ordem(ordem_id: int) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT pl.* FROM planos_inspecao pl JOIN ordens o ON o.produto_id = pl.produto_id "
                        "WHERE o.id = ?", (ordem_id,)).fetchone()
    return dict(row) if row else None


# ------------------------------------------------------------- inspeções
def registrar(dados: dict, usuario: str = "") -> int:
    return registrar_com_medidas(dados, usuario)["id"]


def registrar_com_medidas(dados: dict, usuario: str = "") -> dict:
    """Registra a inspeção e, se vierem em `medicoes` (módulo Controle estatístico), as
    medidas das peças da amostra. Peça com medida fora da especificação tem de estar
    entre as reprovadas. Devolve {id, medicoes: [{caracteristica, media, sinais...}]}."""
    ordem = ordens.obter(cadastros._inteiro(dados.get("ordem_id"), "OP"))
    if not ordem:
        raise ValueError("Ordem de produção não encontrada.")
    amostra = cadastros._inteiro(dados.get("amostra"), "Amostra (peças)", 1, 100000)
    reprovadas = cadastros._inteiro(dados.get("reprovadas") or 0, "Peças reprovadas", 0, amostra)
    resultado = str(dados.get("resultado") or ("reprovado" if reprovadas else "aprovado")).strip().lower()
    if resultado not in RESULTADOS:
        raise ValueError("Resultado inválido: use aprovado ou reprovado.")
    if resultado == "aprovado" and reprovadas == amostra:
        raise ValueError("Toda a amostra foi reprovada: o resultado não pode ser 'aprovado'.")
    observacao = cadastros._opcional(dados.get("observacao"), 500)
    if resultado == "reprovado" and not observacao:
        raise ValueError("Descreva o problema encontrado (observação) ao reprovar.")
    ts = agora_ms()
    with get_conn() as c:
        row = c.execute("SELECT maquina_id FROM ordem_execucoes WHERE ordem_id = ? ORDER BY "
                        "(fim_ms IS NULL) DESC, inicio_ms DESC LIMIT 1", (ordem["id"],)).fetchone()
        maquina_id = row["maquina_id"] if row else ordem.get("maquina_id")
        if not maquina_id:
            raise ValueError("A OP ainda não passou por nenhuma máquina.")
        itens = []
        medidas = dados.get("medicoes") or []
        if not isinstance(medidas, list) or any(
                v is not None and str(v).strip() for m in medidas if isinstance(m, dict)
                for v in (m.get("valores") if isinstance(m.get("valores"), list) else [m.get("valores")])):
            from app.mes import estatistica
            from app.modulos import registro
            if not registro.liberado("estatistica", escrita=True):
                raise ValueError("O módulo Controle estatístico não está liberado: registre a inspeção sem as medidas.")
            itens, pecas_fora = estatistica.preparar_da_inspecao(c, ordem, medidas, amostra)
            if len(pecas_fora) > reprovadas:
                raise ValueError(f"{len(pecas_fora)} peça(s) com medida fora da especificação, mas {reprovadas} "
                                 f"reprovada(s): confira as peças reprovadas.")
        lote_id = lotes.lote_para_refugo(c, maquina_id, ordem["id"], ts)
        iid = c.execute(
            "INSERT INTO inspecoes (ordem_id, maquina_id, lote_id, ts_ms, amostra, reprovadas, resultado, "
            "observacao, usuario) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ordem["id"], maquina_id, lote_id, ts, amostra, reprovadas, resultado, observacao, usuario or "")
        ).lastrowid
        eventos.publicar(c, "inspecao.registrada", {
            "ordem": ordem["numero"], "resultado": resultado, "amostra": amostra, "reprovadas": reprovadas,
            "observacao": observacao, "ts": tempo.ms_para_dt(ts).isoformat(timespec="seconds")})
        medicoes = estatistica.gravar_da_inspecao(c, itens, iid, ordem, maquina_id, lote_id, ts, usuario) \
            if itens else []
    return {"id": iid, "medicoes": medicoes}


def listar(ordem_id: int | None = None, limite: int = 200) -> list[dict]:
    sql = ("SELECT i.*, o.numero AS ordem_numero, q.nome AS maquina_nome, l.codigo AS lote_codigo "
           "FROM inspecoes i JOIN ordens o ON o.id = i.ordem_id JOIN maquinas q ON q.id = i.maquina_id "
           "LEFT JOIN lotes l ON l.id = i.lote_id")
    args: list = []
    if ordem_id is not None:
        sql += " WHERE i.ordem_id = ?"
        args.append(ordem_id)
    sql += " ORDER BY i.ts_ms DESC LIMIT ?"
    args.append(limite)
    with get_conn() as c:
        return [dict(r) for r in c.execute(sql, args)]


def situacao_ops(agora: int | None = None) -> dict[int, dict]:
    """{ordem_id: {proxima_ms, atrasada, intervalo_min, amostra, ultima_ms}} das OPs em produção com plano."""
    agora = agora or agora_ms()
    out = {}
    with get_conn() as c:
        for r in c.execute("""
            SELECT o.id, o.numero, pl.intervalo_min, pl.amostra, pl.instrucoes,
                   (SELECT MAX(ts_ms) FROM inspecoes i WHERE i.ordem_id = o.id) AS ultima_ms,
                   (SELECT MIN(inicio_ms) FROM ordem_execucoes e WHERE e.ordem_id = o.id AND e.fim_ms IS NULL) AS exec_ms
            FROM ordens o JOIN planos_inspecao pl ON pl.produto_id = o.produto_id
            WHERE o.status = 'em_producao'"""):
            base = max(x for x in (r["ultima_ms"], r["exec_ms"], 0) if x is not None)
            if not base:
                continue
            proxima = base + r["intervalo_min"] * 60000
            out[r["id"]] = {"numero": r["numero"], "proxima_ms": proxima, "atrasada": agora > proxima,
                            "intervalo_min": r["intervalo_min"], "amostra": r["amostra"],
                            "instrucoes": r["instrucoes"], "ultima_ms": r["ultima_ms"]}
    return out
