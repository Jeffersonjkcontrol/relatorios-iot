"""Telas da extrusão (aba Extrusão da Fábrica, Fase 3 do docs/PLANO_EXTRUSAO.md):
o gráfico por minuto, a saúde da coleta e o painel com as extrusoras agora, as
pesagens e os alertas. Só leitura."""
from __future__ import annotations

import sqlite3

from app.mes import extrusao, producao
from app.mes import extrusao_calibracao as calib
from app.mes.db import agora_ms, get_conn
from app.mes.extrusao import LACUNA_MS, MINUTO_MS

PONTOS_GRAFICO = 720              # pontos por série; períodos longos agregam em baldes maiores
DADO_MIN_PCT = 95.0               # abaixo disso a saúde avisa
DIF_TOTALIZADOR_PCT = 3.0         # rpm × totalizador: diferença que vale um aviso
ERRO_PESAGEM_PCT = 5.0            # pesado × estimado: erro médio que pede recalibrar


# ------------------------------------------------------------------ gráfico
def grafico(maquina_id: int, ini_ms: int, fim_ms: int) -> dict:
    """rpm (média, mínima e máxima por balde), kg/h, corrente, paradas, OPs e pesagens."""
    fim_ms = min(fim_ms, agora_ms())
    if fim_ms <= ini_ms:
        fim_ms = ini_ms + MINUTO_MS
    passo = max(1, -(-(fim_ms - ini_ms) // (PONTOS_GRAFICO * MINUTO_MS))) * MINUTO_MS
    with get_conn() as c:
        m = calib._extrusora(c, maquina_id)
        par = extrusao.parametros(m)
        rpm = [[r[0], round(r[1], 1), round(r[2], 1), round(r[3], 1)] for r in c.execute(
            "SELECT (ts_ms / ?) * ? AS b, AVG(rpm), MIN(rpm), MAX(rpm) FROM extrusao_leituras WHERE maquina_id = ? "
            "AND ts_ms >= ? AND ts_ms < ? AND rpm IS NOT NULL GROUP BY b ORDER BY b",
            (passo, passo, m["id"], ini_ms, fim_ms))]
        corrente = [[r[0], round(r[1], 1)] for r in c.execute(
            "SELECT (ts_ms / ?) * ? AS b, AVG(corrente) FROM extrusao_leituras WHERE maquina_id = ? "
            "AND ts_ms >= ? AND ts_ms < ? AND corrente IS NOT NULL GROUP BY b ORDER BY b",
            (passo, passo, m["id"], ini_ms, fim_ms))] if par.carga_min is not None else []
        kg_h = [[r[0], round(r[1] * 3_600_000 / passo, 2)] for r in c.execute(
            "SELECT (ref_ms / ?) * ? AS b, SUM(pecas) FROM contagens WHERE maquina_id = ? AND ref_ms >= ? "
            "AND ref_ms < ? AND rotacoes IS NOT NULL GROUP BY b ORDER BY b", (passo, passo, m["id"], ini_ms, fim_ms))]
        ops = [dict(r) for r in c.execute(
            "SELECT e.inicio_ms, e.fim_ms, o.numero, p.codigo AS produto_codigo FROM ordem_execucoes e "
            "JOIN ordens o ON o.id = e.ordem_id LEFT JOIN produtos p ON p.id = o.produto_id "
            "WHERE e.maquina_id = ? AND e.inicio_ms < ? AND (e.fim_ms IS NULL OR e.fim_ms > ?) ORDER BY e.inicio_ms",
            (m["id"], fim_ms, ini_ms))]
        pesagens = [dict(r) for r in c.execute(
            "SELECT id, ini_ms, fim_ms, kg_pesado, k_medido, aplicada FROM extrusao_calibracoes WHERE maquina_id = ? "
            "AND fim_ms > ? AND ini_ms < ? ORDER BY ini_ms", (m["id"], ini_ms, fim_ms))]
        aberta = c.execute("SELECT ordem_id FROM ordem_execucoes WHERE maquina_id = ? AND fim_ms IS NULL",
                           (m["id"],)).fetchone()
        v = extrusao.Fatores(c, m["id"]).vazao(aberta["ordem_id"] if aberta else None)
    paradas = [{"inicio_ms": e["inicio_ms"], "fim_ms": e["fim_ms"], "motivo": e["motivo"]["nome"],
                "cor": e["motivo"]["cor"], "classe": e["motivo"]["classe"], "duracao_s": e["duracao_s"]}
               for e in producao.paradas(ini_ms, fim_ms, m["id"])["eventos"]]
    return {"maquina": {"id": m["id"], "codigo": m["codigo"], "nome": m["nome"]}, "ini_ms": ini_ms,
            "fim_ms": fim_ms, "passo_ms": passo, "rpm": rpm, "kg_h": kg_h, "corrente": corrente,
            "paradas": paradas, "ops": ops, "pesagens": pesagens, "rpm_min": par.rpm_min,
            "rpm_nominal": v["rpm_nominal"] if v else None, "k": v["k"] if v else None,
            "carga_min": par.carga_min, "fonte": par.fonte}


# ------------------------------------------------------------------ saúde da coleta
_LACUNAS = """
    WITH x AS (SELECT ts_ms, rpm, ts_ms - LAG(ts_ms) OVER w AS dt FROM extrusao_leituras
               WHERE maquina_id = ? AND rpm IS NOT NULL AND ts_ms >= ? AND ts_ms <= ? WINDOW w AS (ORDER BY ts_ms))"""


def _saude_maquina(c: sqlite3.Connection, m, ini_ms: int, fim_ms: int, pesagens: list[dict]) -> dict:
    par = extrusao.parametros(m)
    mid, total = m["id"], max(1, fim_ms - ini_ms)
    a = c.execute(_LACUNAS + """
        SELECT COUNT(*) AS n, MIN(ts_ms) AS primeira, MAX(ts_ms) AS ultima,
               SUM(CASE WHEN dt <= ? THEN dt ELSE 0 END) AS coberto, SUM(dt <= ?) AS pares
        FROM x""", (mid, ini_ms, fim_ms, LACUNA_MS, LACUNA_MS)).fetchone()
    lacunas = [{"ini_ms": r[0], "fim_ms": r[1], "duracao_s": round(r[2] / 1000)} for r in c.execute(
        _LACUNAS + " SELECT ts_ms - dt, ts_ms, dt FROM x WHERE dt > ? ORDER BY dt DESC", (mid, ini_ms, fim_ms, LACUNA_MS))]
    # sem leitura no começo ou no fim do período também é lacuna
    if not a["n"]:
        lacunas = [{"ini_ms": ini_ms, "fim_ms": fim_ms, "duracao_s": round(total / 1000)}]
    else:
        if a["primeira"] - ini_ms > LACUNA_MS:
            lacunas.append({"ini_ms": ini_ms, "fim_ms": a["primeira"], "duracao_s": round((a["primeira"] - ini_ms) / 1000)})
        if fim_ms - a["ultima"] > LACUNA_MS:
            lacunas.append({"ini_ms": a["ultima"], "fim_ms": fim_ms, "duracao_s": round((fim_ms - a["ultima"]) / 1000)})
    lacunas.sort(key=lambda x: -x["duracao_s"])
    out = {
        "maquina_id": mid, "maquina": m["nome"], "codigo": m["codigo"], "fonte": par.fonte,
        "leituras": a["n"], "ultima_ms": c.execute(
            "SELECT MAX(ts_ms) FROM extrusao_leituras WHERE maquina_id = ? AND rpm IS NOT NULL", (mid,)).fetchone()[0],
        "pct_dado": round(min(100.0, (a["coberto"] or 0) / total * 100), 1),
        "intervalo_s": round(a["coberto"] / a["pares"] / 1000, 1) if a["pares"] else None,
        "lacunas": len(lacunas), "tempo_lacunas_s": sum(x["duracao_s"] for x in lacunas),
        "maiores_lacunas": lacunas[:5],
        "reinicios": None, "saltos": None, "rot_totalizador": None, "rot_rpm": None, "diferenca_rpm_pct": None,
        "carga_min": par.carga_min, "vazio_s": None,
    }
    if par.fonte == "rotacoes":
        t = c.execute("SELECT COALESCE(SUM(rotacoes), 0), COALESCE(SUM(anomalia = 1), 0), "
                      "COALESCE(SUM(anomalia = 2), 0) FROM contagens WHERE maquina_id = ? AND contador IS NOT NULL "
                      "AND ts_ms > ? AND ts_ms <= ?", (mid, ini_ms, fim_ms)).fetchone()
        # o totalizador conta toda rotação (também abaixo da mínima): a rpm entra inteira na comparação
        leit = extrusao.leituras_efetivas(c, mid, ini_ms - LACUNA_MS, fim_ms + LACUNA_MS, par)
        rot_rpm = calib.integrar_intervalo(leit, 0.0, ini_ms, fim_ms)[0]
        out.update(rot_totalizador=round(t[0], 1), reinicios=t[1], saltos=t[2], rot_rpm=round(rot_rpm, 1),
                   diferenca_rpm_pct=round((t[0] - rot_rpm) / rot_rpm * 100, 1) if rot_rpm > 0 else None)
    if par.carga_min is not None:
        out["vazio_s"] = round(sum(min(b, fim_ms) - max(x, ini_ms) for x, b in
                                   extrusao.trechos_vazio(c, mid, ini_ms, fim_ms, par)
                                   if min(b, fim_ms) > max(x, ini_ms)) / 1000)
    minhas = [p for p in pesagens if p["maquina_id"] == mid and p["confiavel"] and p["diferenca_pct"] is not None]
    pes, est = sum(p["kg_pesado"] for p in minhas), sum(p["kg_estimado"] for p in minhas)
    out["pesagens"] = {
        "n": len(minhas), "total": sum(p["maquina_id"] == mid for p in pesagens),
        "kg_pesado": round(pes, 3), "kg_estimado": round(est, 3),
        "diferenca_pct": round((pes - est) / est * 100, 1) if est else None,
        "erro_medio_pct": round(sum(abs(p["diferenca_pct"]) for p in minhas) / len(minhas), 1) if minhas else None}
    out["avisos"] = _avisos(out)
    return out


def _avisos(s: dict) -> list[str]:
    av = []
    if s["leituras"] == 0:
        av.append("Nenhuma leitura de rpm no período: confira o gateway e a variável rpm.")
    elif s["pct_dado"] < DADO_MIN_PCT:
        av.append(f"Só {calib.pct_br(s['pct_dado'])}% do período com leitura de rpm: confira a rede do gateway — "
                  f"lacuna não soma kg.")
    if s["reinicios"]:
        av.append(f"O totalizador reiniciou {s['reinicios']} vez(es) (o gateway religou sem guardar a contagem).")
    if s["saltos"]:
        av.append(f"{s['saltos']} salto(s) impossível(is) do totalizador descartado(s).")
    if s["diferenca_rpm_pct"] is not None and abs(s["diferenca_rpm_pct"]) > DIF_TOTALIZADOR_PCT:
        av.append(f"rpm e totalizador diferem {calib.pct_br(s['diferenca_rpm_pct'], sinal=True)}%: confira se os dois "
                  f"contam o motor (e não a rosca) e as lacunas de leitura.")
    e = s["pesagens"]["erro_medio_pct"]
    if e is not None and e > ERRO_PESAGEM_PCT:
        av.append(f"As pesagens erram {calib.pct_br(e)}% em média sobre o estimado: aplique um k medido.")
    return av


def saude(ini_ms: int, fim_ms: int, maquina_id: int | None = None, pesagens: list[dict] | None = None) -> list[dict]:
    """Por extrusora: % do período com leitura, lacunas, intervalo entre leituras, reinícios e
    saltos do totalizador, rpm × totalizador, rosca em vazio e pesado × estimado."""
    fim_ms = min(fim_ms, agora_ms())
    if pesagens is None:
        pesagens = calib.listar_pesagens(ini_ms, fim_ms, maquina_id, limite=2000)
    with get_conn() as c:
        sql, args = "SELECT * FROM maquinas WHERE ativo = 1 AND tipo = 'extrusora'", []
        if maquina_id:
            sql += " AND id = ?"
            args.append(maquina_id)
        return [_saude_maquina(c, m, ini_ms, fim_ms, pesagens)
                for m in c.execute(sql + " ORDER BY nome COLLATE NOCASE", args).fetchall()]


# ------------------------------------------------------------------ painel
def painel(ini_ms: int, fim_ms: int) -> dict:
    """Tudo o que a aba Extrusão mostra de uma vez."""
    agora = agora_ms()
    maquinas = [m for m in producao.estado_maquinas() if m.get("tipo") == "extrusora"]
    amostras = calib.amostras()
    with get_conn() as c:
        kg = {r[0]: (r[1] or 0, r[2] or 0) for r in c.execute(
            "SELECT k.maquina_id, SUM(k.pecas), SUM(CASE WHEN k.pecas > 0 THEN k.segundos END) FROM contagens k "
            "JOIN maquinas q ON q.id = k.maquina_id WHERE q.tipo = 'extrusora' AND k.ref_ms >= ? AND k.ref_ms < ? "
            "AND k.rotacoes IS NOT NULL GROUP BY k.maquina_id", (ini_ms, fim_ms))}
    total_kg = total_s = 0.0
    for m in maquinas:
        m["amostra"] = amostras.get(m["id"])
        kg_p, seg = kg.get(m["id"], (0, 0))
        m["kg_periodo"] = round(kg_p, 3)
        m["kg_h_periodo"] = round(kg_p * 3600 / seg, 1) if seg else None
        total_kg, total_s = total_kg + kg_p, total_s + seg
    pesagens = calib.listar_pesagens(ini_ms, fim_ms, limite=500)
    boas = [p for p in pesagens if p["confiavel"] and p["diferenca_pct"] is not None]
    return {
        "agora_ms": agora, "maquinas": maquinas, "pesagens": pesagens,
        "saude": saude(ini_ms, fim_ms, pesagens=pesagens), "vazoes": extrusao.listar_vazoes(),
        "alertas": calib.alertas(agora), "pares_k": calib.pares_k(),
        "kpis": {"extrusoras": len(maquinas), "produzindo": sum(m["status"] == "produzindo" for m in maquinas),
                 "kg": round(total_kg, 3), "kg_h": round(total_kg * 3600 / total_s, 1) if total_s else None,
                 "pesagens": len(pesagens), "aguardando": sum(p["pendente"] for p in pesagens),
                 "erro_medio_pct": round(sum(abs(p["diferenca_pct"]) for p in boas) / len(boas), 1) if boas else None},
    }
