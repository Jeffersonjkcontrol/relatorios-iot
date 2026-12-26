"""Custos de produção (módulo Custos): padrão x real por OP e por produto.

Não é contabilidade: é o custo direto do chão de fábrica, para saber quanto a
peça custou e onde a OP gastou mais que o previsto.

- Padrão por peça = Σ ficha (quantidade × (1 + perda)) × custo-padrão da MP
                  + custo da hora-máquina ÷ (3600 ÷ ciclo padrão × cavidades).
  Produto em kg (extrusora): o mesmo por kg, com a ficha por kg e a hora-máquina
  ÷ vazão nominal (kg/h) do produto na extrusora da OP (`ritmo.vazao_h`).
- Real da OP = matéria-prima baixada (estoque) valorizada pelo custo do LOTE
  consumido (sem custo no lote, o padrão da MP) — sem o módulo Estoque, produzidas
  × ficha — + horas em que a OP ocupou cada máquina (execuções, com as paradas)
  × R$/h da máquina.
- Real por peça boa = total ÷ (produzidas − refugo). O refugo aparece como o que
  ele custou: total × refugo ÷ produzidas.
- O custo da hora-máquina pode incluir energia, depreciação e o operador — é o
  número que a fábrica usa para orçar.
"""
from __future__ import annotations

import sqlite3

from app.mes import config, ordens, unidades
from app.mes import ritmo as nominal
from app.mes.cadastros import _decimal
from app.mes.db import agora_ms, get_conn

HORA_MS = 3_600_000
DIA_MS = 86_400_000
_EPS = 1e-9


def _hora_padrao() -> float | None:
    v = (config.get("custo_hora_padrao", "") or "").strip()
    try:
        return float(v.replace(",", ".")) if v else None
    except ValueError:
        return None


def _materiais(c: sqlite3.Connection, o: dict) -> list[sqlite3.Row]:
    sql = ("SELECT x.mp_id, x.quantidade, x.perda_pct, m.codigo, m.descricao, m.unidade, m.custo_unitario "
           "FROM {t} x JOIN materias_primas m ON m.id = x.mp_id WHERE x.{k} = ?")
    return c.execute(sql.format(t="ordem_materiais", k="ordem_id"), (o["id"],)).fetchall() or \
        c.execute(sql.format(t="ficha_itens", k="produto_id"), (o["produto_id"],)).fetchall()


def _calcular(c: sqlite3.Connection, o: dict, custo_maq: dict[int, tuple[str, float | None]],
              hora_padrao: float | None, agora: int, detalhe: bool = False) -> dict:
    faltando: list[str] = []
    mats = _materiais(c, o)
    # ---------------- padrão por peça
    mp_std = 0.0
    for m in mats:
        if m["custo_unitario"] is None:
            faltando.append(f"custo de {m['codigo']}")
        else:
            mp_std += m["quantidade"] * (1 + (m["perda_pct"] or 0) / 100) * m["custo_unitario"]
    if not mats:
        faltando.append("ficha técnica")
    maq_plan = o["maquina_id"] or c.execute("SELECT maquina_id FROM ordem_execucoes WHERE ordem_id = ? "
                                            "ORDER BY inicio_ms LIMIT 1", (o["id"],)).fetchone()
    if isinstance(maq_plan, sqlite3.Row):
        maq_plan = maq_plan[0]
    hora_std = (custo_maq.get(maq_plan, ("", None))[1] if maq_plan else None) or hora_padrao
    unidade = o.get("unidade") or unidades.PC
    ritmo = nominal.por_hora(o.get("ciclo_efetivo_s"), o["cavidades_efetivas"], unidade,
                             nominal.vazao_h(c, maq_plan, o.get("produto_id"), unidade))
    maq_std = None
    if o.get("linhas"):
        # conjunto: soma, peça a peça, a hora da máquina dela × tempo das peças de 1 conjunto
        maq_std = 0.0
        for l in o["linhas"]:
            hora_l = (custo_maq.get(l["maquina_id"], ("", None))[1] if l["maquina_id"] else None) or hora_padrao
            ritmo_l = nominal.por_hora(l.get("ciclo_s"), l["cavidades"])
            if not ritmo_l:
                faltando.append(f"ciclo padrão do molde {l['molde_codigo']}")
                maq_std = None
                break
            if hora_l is None:
                faltando.append("custo da hora-máquina")
                maq_std = None
                break
            maq_std += hora_l * l["pecas_por_conjunto"] / ritmo_l
    elif not ritmo:
        faltando.append(nominal.falta(unidade))
    elif hora_std is None:
        faltando.append("custo da hora-máquina")
    else:
        maq_std = hora_std / ritmo
    padrao_peca = round(mp_std + (maq_std or 0), 6)
    # ---------------- real: matéria-prima
    produzida, refugo = o["qtd_produzida"] or 0, o["qtd_refugo"] or 0
    boas = unidades.arredondar(max(0, produzida - refugo), unidade)
    linhas_mp = []
    consumo = c.execute(
        "SELECT e.item_id AS mp_id, e.lote_mp_id, -SUM(e.quantidade) AS qtd, m.codigo, m.descricao, m.unidade, "
        "m.custo_unitario AS custo_mp, l.codigo AS lote_codigo, l.custo_unitario AS custo_lote "
        "FROM estoque_movimentos e JOIN materias_primas m ON m.id = e.item_id "
        "LEFT JOIN lotes_mp l ON l.id = e.lote_mp_id WHERE e.ordem_id = ? AND e.tipo = 'consumo_op' "
        "GROUP BY e.item_id, e.lote_mp_id", (o["id"],)).fetchall()
    mp_teorico = not consumo and produzida > 0
    if consumo:
        for r in consumo:
            custo = r["custo_lote"] if r["custo_lote"] is not None else r["custo_mp"]
            linhas_mp.append({"mp_codigo": r["codigo"], "mp_descricao": r["descricao"], "unidade": r["unidade"],
                              "lote": r["lote_codigo"] or "", "quantidade": round(r["qtd"], 4), "custo_unitario": custo,
                              "fonte": "lote" if r["custo_lote"] is not None else "padrão",
                              "valor": round(r["qtd"] * custo, 4) if custo is not None else None})
    elif mp_teorico:
        for m in mats:
            q = produzida * m["quantidade"] * (1 + (m["perda_pct"] or 0) / 100)
            linhas_mp.append({"mp_codigo": m["codigo"], "mp_descricao": m["descricao"], "unidade": m["unidade"],
                              "lote": "", "quantidade": round(q, 4), "custo_unitario": m["custo_unitario"],
                              "fonte": "ficha",
                              "valor": round(q * m["custo_unitario"], 4) if m["custo_unitario"] is not None else None})
    for x in linhas_mp:
        if x["valor"] is None and f"custo de {x['mp_codigo']}" not in faltando:
            faltando.append(f"custo de {x['mp_codigo']}")
    mp_real = sum(x["valor"] or 0 for x in linhas_mp)
    # ---------------- real: hora-máquina
    linhas_maq: dict[int, dict] = {}
    for e in c.execute("SELECT maquina_id, inicio_ms, fim_ms FROM ordem_execucoes WHERE ordem_id = ?", (o["id"],)):
        nome, custo = custo_maq.get(e["maquina_id"], ("?", None))
        custo = custo if custo is not None else hora_padrao
        d = linhas_maq.setdefault(e["maquina_id"], {"maquina": nome, "horas": 0.0, "custo_hora": custo})
        d["horas"] += max(0, (e["fim_ms"] or agora) - e["inicio_ms"]) / HORA_MS
    for d in linhas_maq.values():
        d["horas"] = round(d["horas"], 3)
        d["valor"] = round(d["horas"] * d["custo_hora"], 4) if d["custo_hora"] is not None else None
        if d["valor"] is None and "custo da hora-máquina" not in faltando:
            faltando.append("custo da hora-máquina")
    maq_real = sum(d["valor"] or 0 for d in linhas_maq.values())
    horas = sum(d["horas"] for d in linhas_maq.values())
    total = mp_real + maq_real
    real_peca = total / boas if boas else None
    out = {
        "ordem_id": o["id"], "numero": o["numero"], "status": o["status"],
        "status_rotulo": ordens.ROTULOS.get(o["status"], o["status"]),
        "produto_id": o["produto_id"], "produto_codigo": o["produto_codigo"], "produto": o["produto_descricao"],
        "cliente": o["cliente"], "pedido": o["pedido"], "quantidade": o["quantidade"],
        "unidade": unidade, "sigla": unidades.sigla(unidade), "produzida": produzida, "refugo": refugo, "boas": boas, "horas": round(horas, 2),
        "concluida_ms": o["concluida_ms"], "iniciada_ms": o["iniciada_ms"],
        "mp_real": round(mp_real, 2), "maquina_real": round(maq_real, 2), "total_real": round(total, 2),
        "real_peca": round(real_peca, 6) if real_peca is not None else None,
        "padrao_peca": padrao_peca if padrao_peca > 0 else None,
        "padrao_mp_peca": round(mp_std, 6), "padrao_maquina_peca": round(maq_std, 6) if maq_std is not None else None,
        "padrao_total": round(padrao_peca * boas, 2) if padrao_peca > 0 else None,
        "refugo_valor": round(total * refugo / produzida, 2) if produzida else 0.0,
        "variacao_pct": round((real_peca / padrao_peca - 1) * 100, 1)
        if real_peca is not None and padrao_peca > _EPS else None,
        "mp_teorico": mp_teorico, "faltando": faltando, "completo": not faltando,
    }
    if detalhe:
        out["materiais"] = linhas_mp
        out["maquinas"] = list(linhas_maq.values())
        out["ficha"] = [{"mp_codigo": m["codigo"], "mp_descricao": m["descricao"], "unidade": m["unidade"],
                         "por_peca": m["quantidade"], "perda_pct": m["perda_pct"], "custo_unitario": m["custo_unitario"],
                         "valor_peca": round(m["quantidade"] * (1 + (m["perda_pct"] or 0) / 100) * m["custo_unitario"], 6)
                         if m["custo_unitario"] is not None else None} for m in mats]
        # no conjunto, cada peça tem o ritmo e a máquina dela: `padrao_maquina_peca` é a soma
        out["conjunto"] = bool(o.get("linhas"))
        out["ritmo_h"] = None if out["conjunto"] else nominal.arredondar_h(ritmo, unidade)
        out["custo_hora_padrao"] = None if out["conjunto"] else hora_std
    return out


def _custo_maquinas(c: sqlite3.Connection) -> dict[int, tuple[str, float | None]]:
    return {r["id"]: (r["nome"] or r["codigo"], r["custo_hora"]) for r in c.execute(
        "SELECT id, codigo, nome, custo_hora FROM maquinas")}


def da_ordem(ordem_id: int, agora: int | None = None) -> dict:
    o = ordens.obter(ordem_id)
    if not o or not o.get("produto_id"):
        raise ValueError("Ordem não encontrada ou sem produto.")
    with get_conn() as c:
        return _calcular(c, o, _custo_maquinas(c), _hora_padrao(), agora or agora_ms(), detalhe=True)


def listar(dias: int = 30, busca: str = "", agora: int | None = None) -> dict:
    """OPs em andamento e as concluídas nos últimos `dias`, e o resumo por produto."""
    agora = agora or agora_ms()
    desde = agora - max(1, min(int(dias), 3660)) * DIA_MS
    ops = [o for o in ordens.listar(status=["em_producao", "pausada", "concluida"], busca=busca, limite=5000)
           if o.get("produto_id") and (o["status"] != "concluida" or (o["concluida_ms"] or 0) >= desde)]
    with get_conn() as c:
        maq, hora = _custo_maquinas(c), _hora_padrao()
        linhas = [_calcular(c, o, maq, hora, agora) for o in ops]
    por: dict[int, dict] = {}
    for x in linhas:
        if x["status"] != "concluida" or not x["boas"]:
            continue
        p = por.setdefault(x["produto_id"], {"produto_id": x["produto_id"], "produto_codigo": x["produto_codigo"],
                                             "produto": x["produto"], "unidade": x["unidade"],
                                             "sigla": x["sigla"], "ops": 0, "boas": 0, "total_real": 0.0,
                                             "padrao_peca": x["padrao_peca"], "refugo_valor": 0.0, "completo": True})
        p["ops"] += 1
        p["boas"] += x["boas"]
        p["total_real"] += x["total_real"]
        p["refugo_valor"] += x["refugo_valor"]
        p["completo"] = p["completo"] and x["completo"]
    for p in por.values():
        p["real_peca"] = round(p["total_real"] / p["boas"], 6) if p["boas"] else None
        p["total_real"], p["refugo_valor"] = round(p["total_real"], 2), round(p["refugo_valor"], 2)
        p["variacao_pct"] = round((p["real_peca"] / p["padrao_peca"] - 1) * 100, 1) \
            if p["real_peca"] is not None and p["padrao_peca"] else None
    return {"ordens": linhas, "produtos": sorted(por.values(), key=lambda p: -p["total_real"]),
            "custo_hora_padrao": hora}


# ------------------------------------------------------------ parâmetros
def parametros() -> dict:
    with get_conn() as c:
        ultimo = {r[0]: r[1] for r in c.execute(
            "SELECT i.mp_id, r.preco_unitario FROM compra_recebimentos r JOIN compra_itens i ON i.id = r.item_id "
            "WHERE r.preco_unitario IS NOT NULL ORDER BY r.ts_ms")}
        mps = [dict(r) | {"ultimo_preco": ultimo.get(r["id"])} for r in c.execute(
            "SELECT id, codigo, descricao, unidade, tipo, ativo, custo_unitario FROM materias_primas "
            "ORDER BY ativo DESC, codigo COLLATE NOCASE")]
        maquinas = [dict(r) for r in c.execute(
            "SELECT id, codigo, nome, ativo, custo_hora FROM maquinas ORDER BY ativo DESC, nome COLLATE NOCASE")]
    return {"mps": mps, "maquinas": maquinas, "custo_hora_padrao": _hora_padrao()}


def salvar_parametros(dados: dict) -> None:
    """{mps: [{id, custo_unitario}], maquinas: [{id, custo_hora}], custo_hora_padrao}. Vazio = sem custo."""
    with get_conn() as c:
        for m in dados.get("mps") or []:
            c.execute("UPDATE materias_primas SET custo_unitario = ? WHERE id = ?",
                      (_decimal(m.get("custo_unitario"), "Custo da matéria-prima", 0), int(m["id"])))
        for m in dados.get("maquinas") or []:
            c.execute("UPDATE maquinas SET custo_hora = ? WHERE id = ?",
                      (_decimal(m.get("custo_hora"), "Custo da hora-máquina", 0), int(m["id"])))
    if "custo_hora_padrao" in dados:
        v = _decimal(dados.get("custo_hora_padrao"), "Hora-máquina padrão", 0)
        config.set_("custo_hora_padrao", "" if v is None else str(v))
