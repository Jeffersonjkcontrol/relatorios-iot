"""Produção por operador (módulo Produção por operador).

Quem estava em cada máquina sai do cartão RFID do operador (sinal `funcionario`,
que a Nitron já publica). Cada batida abre um PERÍODO NO POSTO naquela máquina, que
termina no que vier primeiro:
- outra batida na mesma máquina (troca de operador; a mesma pessoa batendo de novo
  só emenda o período);
- o fim do turno em que a batida caiu (batida até 1 h antes do turno conta para ele);
- 12 h depois da batida (teto, para batida fora de turno ou sem turnos cadastrados).
Batida em outra máquina NÃO encerra o período: um operador pode cuidar de várias.

Para cada período: peças (contagem), refugo, paradas e o tempo-padrão das peças
(peças ÷ cavidades × ciclo padrão, como no OEE). Desempenho = tempo-padrão ÷
(tempo no posto − tempo parado).

Só produção: não é ponto, jornada nem folha — o tempo aqui é tempo de máquina.
Habilitação = em quais máquinas o operador está treinado/autorizado; com pelo menos
uma cadastrada, operador fora da lista vira alerta (nunca bloqueia a produção).
"""
from __future__ import annotations

import sqlite3
from datetime import date

from app.cadastros import _normalize_codigo, resolve_map
from app.mes import cadastros, tempo, unidades
from app.mes.cadastros import _opcional
from app.mes.db import agora_ms, get_conn
from app.mes.producao import _legenda, descrever_motivo

HORA_MS = 3600 * 1000
TETO_MS = 12 * HORA_MS            # período no posto nunca passa disso
_TIPO = unidades.sql_tipo("pr", ordem="o", contagem="k")        # PC/KG da contagem (extrusora: kg)
_TIPO_REFUGO = unidades.sql_tipo("pr", ordem="o", maquina="q")    # PC/KG do refugo
ANTECIPA_MS = HORA_MS             # batida até 1 h antes do turno conta para ele
VENCE_EM_DIAS = 30


# ------------------------------------------------------------ períodos no posto
def _limite_turno(ts: int, turnos: list[tempo.Turno]) -> int:
    if turnos:
        dia, t = tempo.classificar(ts, turnos)
        if t is None:
            dia, t = tempo.classificar(ts + ANTECIPA_MS, turnos)
        if t is not None:
            fim = tempo.janela_turno(dia, t)[1]
            if fim > ts:
                return min(fim, ts + TETO_MS)
    return ts + TETO_MS


def _codigo(row) -> str | None:
    cod = row["codigo"]
    if cod is None or str(cod).strip() == "":
        if row["valor"] is None:
            return None
        cod = _normalize_codigo(row["valor"])
    return str(cod).strip() or None


def periodos(c: sqlite3.Connection, ini_ms: int, ate_ms: int, turnos: list[tempo.Turno],
             maquina_id: int | None = None) -> list[dict]:
    """Períodos no posto [inicio, fim) recortados na janela, por máquina e operador.
    `aberto` = o período ainda não terminou (operador segue na máquina)."""
    filtro, args = "", [ini_ms - TETO_MS, ate_ms]
    if maquina_id:
        filtro = " AND s.maquina_id = ?"
        args.append(maquina_id)
    batidas = c.execute(f"""
        SELECT s.maquina_id, s.ts_ms, s.codigo, s.valor FROM sinais s JOIN maquinas q ON q.id = s.maquina_id
        WHERE q.ativo = 1 AND s.variavel = 'funcionario' AND s.ts_ms >= ? AND s.ts_ms < ?{filtro}
        ORDER BY s.maquina_id, s.ts_ms""", args).fetchall()
    por_maq: dict[int, list[tuple[int, str]]] = {}
    for b in batidas:
        cod = _codigo(b)
        if cod:
            por_maq.setdefault(b["maquina_id"], []).append((b["ts_ms"], cod))
    out = []
    for mid, lista in por_maq.items():
        brutos = []
        for i, (ts, cod) in enumerate(lista):
            fim = _limite_turno(ts, turnos)
            if i + 1 < len(lista):
                fim = min(fim, lista[i + 1][0])
            if brutos and brutos[-1]["codigo"] == cod and brutos[-1]["fim"] >= ts:
                brutos[-1]["fim"] = max(brutos[-1]["fim"], fim)       # mesma pessoa bateu de novo
            else:
                brutos.append({"maquina_id": mid, "codigo": cod, "inicio": ts, "fim": fim})
        for p in brutos:
            s, e = max(p["inicio"], ini_ms), min(p["fim"], ate_ms)
            if e > s:
                out.append({**p, "aberto": p["fim"] > ate_ms, "inicio": s, "fim": e,
                            "batida_ms": p["inicio"]})
    out.sort(key=lambda p: (p["inicio"], p["maquina_id"]))
    return out


def _medir(c: sqlite3.Connection, p: dict, legenda: dict) -> None:
    """Acrescenta peças, kg, refugo, paradas e tempo-padrão ao período.

    Tempo-padrão = o tempo ideal do `ritmo.py` (peças ÷ cavidades × ciclo padrão),
    somado aqui dentro do SQL. Kg (extrusora) fica fora do desempenho do operador e
    nunca se soma às peças."""
    mid, s, e = p["maquina_id"], p["inicio"], p["fim"]
    k = c.execute(f"""
        SELECT COALESCE(SUM(CASE WHEN x.un = 'PC' THEN x.pecas END), 0) AS pecas,
               COALESCE(SUM(CASE WHEN x.un = 'KG' THEN x.pecas END), 0) AS kg,
               SUM(CASE WHEN x.ciclo_s IS NOT NULL THEN x.pecas * x.ciclo_s / x.cav END) AS padrao_s,
               COALESCE(SUM(CASE WHEN x.ciclo_s IS NULL AND x.un = 'PC' THEN x.pecas END), 0) AS sem_padrao
        FROM (SELECT k.pecas, {_TIPO} AS un,
                     MAX(1, COALESCE(o.cavidades, m.cavidades, pr.cavidades, q.cavidades_padrao, 1)) AS cav,
                     CASE WHEN {_TIPO} = 'PC'
                          THEN COALESCE(o.ciclo_padrao_s, m.ciclo_padrao_s, pr.ciclo_padrao_s) END AS ciclo_s
              FROM contagens k JOIN maquinas q ON q.id = k.maquina_id
              LEFT JOIN ordens o ON o.id = k.ordem_id
              LEFT JOIN produtos pr ON pr.id = o.produto_id
              LEFT JOIN moldes m ON m.id = COALESCE(o.molde_id, k.molde_id)
              WHERE k.maquina_id = ? AND k.ref_ms >= ? AND k.ref_ms < ? AND k.pecas > 0) x""",
        (mid, s, e)).fetchone()
    refugo, refugo_kg = c.execute(
        f"SELECT COALESCE(SUM(CASE WHEN {_TIPO_REFUGO} = 'PC' THEN r.quantidade END), 0), "
        f"COALESCE(SUM(CASE WHEN {_TIPO_REFUGO} = 'KG' THEN r.quantidade END), 0) FROM refugos r "
        f"JOIN maquinas q ON q.id = r.maquina_id "
        f"LEFT JOIN ordens o ON o.id = r.ordem_id LEFT JOIN produtos pr ON pr.id = o.produto_id "
        f"WHERE r.maquina_id = ? AND r.ts_ms >= ? AND r.ts_ms < ?", (mid, s, e)).fetchone()
    parado, n = 0.0, 0
    for r in c.execute("SELECT inicio_ms, COALESCE(fim_ms, ?) AS fim_ms, motivo_codigo FROM paradas "
                       "WHERE maquina_id = ? AND inicio_ms < ? AND COALESCE(fim_ms, ?) > ?", (e, mid, e, e, s)):
        if descrever_motivo(r["motivo_codigo"], legenda)["classe"] == "producao":
            continue
        parado += max(0, min(r["fim_ms"], e) - max(r["inicio_ms"], s)) / 1000
        n += 1
    ops = [r[0] for r in c.execute(
        "SELECT DISTINCT o.numero FROM contagens k JOIN ordens o ON o.id = k.ordem_id WHERE k.maquina_id = ? "
        "AND k.ref_ms >= ? AND k.ref_ms < ? AND k.pecas > 0", (mid, s, e))]
    kg = round(k["kg"] or 0, 3)
    posto = (e - s) / 1000
    so_kg = kg > 0 and not k["pecas"]      # posto só em kg: fora de peças/h e do desempenho (sem vazão nominal)
    p.update(pecas=int(k["pecas"] or 0), refugo=min(int(refugo or 0), int(k["pecas"] or 0)),
             kg=kg, refugo_kg=min(round(refugo_kg or 0, 3), kg),
             padrao_s=float(k["padrao_s"] or 0), sem_padrao=int(k["sem_padrao"] or 0),
             posto_s=posto, parado_s=parado, paradas=n, ordens=ops,
             posto_kg_s=posto if so_kg else 0.0, parado_kg_s=parado if so_kg else 0.0)


# ------------------------------------------------------------------ habilitação
def listar_habilitacoes() -> list[dict]:
    nomes = resolve_map("funcionario")
    hoje = tempo.ms_para_dt(agora_ms()).date()
    with get_conn() as c:
        linhas = c.execute("""
            SELECT h.*, q.codigo AS maquina_codigo, q.nome AS maquina_nome FROM operador_habilitacoes h
            LEFT JOIN maquinas q ON q.id = h.maquina_id ORDER BY h.funcionario_codigo, q.nome""").fetchall()
    out = []
    for h in linhas:
        d = dict(h)
        d["funcionario"] = nomes.get(h["funcionario_codigo"]) or ""
        d["situacao"] = "valida"
        if h["valida_ate"]:
            dias = (date.fromisoformat(h["valida_ate"]) - hoje).days
            d["situacao"] = "vencida" if dias < 0 else ("vencendo" if dias <= VENCE_EM_DIAS else "valida")
            d["dias"] = dias
        out.append(d)
    return out


def salvar_habilitacao(dados: dict, usuario: str = "") -> dict:
    cod = _normalize_codigo(dados.get("funcionario_codigo") or "")
    if not cod:
        raise ValueError("Informe o código do cartão do operador.")
    maquinas = dados.get("maquinas")
    if maquinas is None:
        maquinas = [dados.get("maquina_id")]
    alvo = []
    for m in maquinas or [None]:
        alvo.append(int(m) if m not in (None, "", 0, "0") else None)
    valida = (dados.get("valida_ate") or "").strip() or None
    if valida:
        valida = tempo.parse_data(valida)
    obs = _opcional(dados.get("observacao"), 300)
    agora = agora_ms()
    with get_conn() as c:
        for mid in alvo:
            if mid is not None and not c.execute("SELECT 1 FROM maquinas WHERE id = ?", (mid,)).fetchone():
                raise ValueError("Máquina não encontrada.")
            atual = c.execute("SELECT id FROM operador_habilitacoes WHERE funcionario_codigo = ? AND "
                              "COALESCE(maquina_id, 0) = ?", (cod, mid or 0)).fetchone()
            if atual:
                c.execute("UPDATE operador_habilitacoes SET valida_ate = ?, observacao = ? WHERE id = ?",
                          (valida, obs, atual["id"]))
            else:
                c.execute("INSERT INTO operador_habilitacoes (funcionario_codigo, maquina_id, valida_ate, "
                          "observacao, criado_por, criado_ms) VALUES (?, ?, ?, ?, ?, ?)",
                          (cod, mid, valida, obs, usuario, agora))
    return {"funcionario_codigo": cod, "maquinas": len(alvo)}


def excluir_habilitacao(hid: int) -> None:
    with get_conn() as c:
        if not c.execute("DELETE FROM operador_habilitacoes WHERE id = ?", (hid,)).rowcount:
            raise ValueError("Habilitação não encontrada.")


def _habilitado_fn(c: sqlite3.Connection):
    """Função (codigo, maquina_id, dia) → True/False/None. None = nenhuma habilitação
    cadastrada (a checagem está desligada)."""
    regras: dict[str, list[tuple[int | None, str | None]]] = {}
    for h in c.execute("SELECT funcionario_codigo, maquina_id, valida_ate FROM operador_habilitacoes"):
        regras.setdefault(h["funcionario_codigo"], []).append((h["maquina_id"], h["valida_ate"]))
    if not regras:
        return lambda cod, mid, dia: None

    def habilitado(cod: str, mid: int, dia: str) -> bool:
        return any((m is None or m == mid) and (v is None or v >= dia) for m, v in regras.get(cod, []))
    return habilitado


# ------------------------------------------------------------------- relatório
def _vazio() -> dict:
    return {"pecas": 0, "refugo": 0, "kg": 0.0, "refugo_kg": 0.0, "padrao_s": 0.0, "sem_padrao": 0, "posto_s": 0.0, "parado_s": 0.0,
            "posto_kg_s": 0.0, "parado_kg_s": 0.0, "paradas": 0, "periodos": 0, "sem_habilitacao": 0}


def _somar(ag: dict, p: dict) -> None:
    for k in ("pecas", "refugo", "kg", "refugo_kg", "padrao_s", "sem_padrao", "posto_s", "parado_s",
              "posto_kg_s", "parado_kg_s", "paradas"):
        ag[k] += p[k]
    ag["periodos"] += 1
    if p.get("habilitado") is False:
        ag["sem_habilitacao"] += 1


def _indicadores(ag: dict) -> dict:
    # o tempo em máquina que só fez kg não tem ritmo nominal: fica fora de peças/h e do desempenho
    posto_pc = ag["posto_s"] - ag.get("posto_kg_s", 0.0)
    pecas, util = ag["pecas"], posto_pc - (ag["parado_s"] - ag.get("parado_kg_s", 0.0))
    com_padrao = pecas - ag["sem_padrao"]
    desemp = ag["padrao_s"] / util if util > 0 and ag["padrao_s"] else None
    return {**ag, "padrao_s": round(ag["padrao_s"]), "posto_s": round(ag["posto_s"]),
            "parado_s": round(ag["parado_s"]), "posto_kg_s": round(ag.get("posto_kg_s", 0.0)),
            "parado_kg_s": round(ag.get("parado_kg_s", 0.0)), "boas": pecas - ag["refugo"],
            "kg": round(ag["kg"], 3), "refugo_kg": round(ag["refugo_kg"], 3),
            "boas_kg": round(ag["kg"] - ag["refugo_kg"], 3),
            "refugo_pct": round(ag["refugo"] / pecas * 100, 2) if pecas else None,
            "pecas_hora": round(pecas / (posto_pc / 3600), 1) if posto_pc >= 60 else None,
            "desempenho": round(desemp, 4) if desemp is not None else None,
            "desempenho_parcial": desemp is not None and pecas > 0 and com_padrao < pecas}


def relatorio(ini_ms: int, fim_ms: int, maquina_id: int | None = None, funcionario: str | None = None) -> dict:
    """Produção por operador no período, com quebra por máquina e por dia."""
    ate = min(fim_ms, agora_ms())
    turnos = cadastros.turnos_ativos()
    legenda = _legenda()
    nomes = resolve_map("funcionario")
    with get_conn() as c:
        maqs = {r["id"]: dict(r) for r in c.execute("SELECT id, codigo, nome FROM maquinas")}
        lista = periodos(c, ini_ms, ate, turnos, maquina_id) if ate > ini_ms else []
        if funcionario:
            lista = [p for p in lista if p["codigo"] == funcionario]
        habilitado = _habilitado_fn(c)
        for p in lista:
            _medir(c, p, legenda)
            p["dia"] = tempo.dia_fabril(p["inicio"], turnos)
            p["habilitado"] = habilitado(p["codigo"], p["maquina_id"], p["dia"])
        filtro, args = "", [ini_ms, ate]
        if maquina_id:
            filtro, args = " AND k.maquina_id = ?", args + [maquina_id]
        total_pecas, total_kg = c.execute(
            f"SELECT COALESCE(SUM(CASE WHEN {_TIPO} = 'PC' THEN k.pecas END), 0), "
            f"COALESCE(SUM(CASE WHEN {_TIPO} = 'KG' THEN k.pecas END), 0) FROM contagens k JOIN maquinas q ON "
            f"q.id = k.maquina_id LEFT JOIN ordens o ON o.id = k.ordem_id LEFT JOIN produtos pr ON "
            f"pr.id = o.produto_id WHERE q.ativo = 1 AND k.ref_ms >= ? AND k.ref_ms < ? "
            f"AND k.pecas > 0{filtro}", args).fetchone()

    ops: dict[str, dict] = {}
    for p in lista:
        o = ops.setdefault(p["codigo"], {"codigo": p["codigo"], "nome": nomes.get(p["codigo"]) or "",
                                         "tot": _vazio(), "maq": {}, "dia": {}})
        _somar(o["tot"], p)
        _somar(o["maq"].setdefault(p["maquina_id"], _vazio()), p)
        _somar(o["dia"].setdefault(p["dia"], _vazio()), p)

    operadores = []
    for o in ops.values():
        operadores.append({
            "codigo": o["codigo"], "nome": o["nome"], "cadastrado": bool(o["nome"]),
            **_indicadores(o["tot"]), "maquinas": len(o["maq"]),
            "por_maquina": sorted(({"maquina_id": mid, "maquina": maqs.get(mid, {}).get("nome", "?"),
                                    **_indicadores(v)} for mid, v in o["maq"].items()),
                                  key=lambda x: -x["posto_s"]),
            "por_dia": [{"dia": d, **_indicadores(v)} for d, v in sorted(o["dia"].items())],
        })
    operadores.sort(key=lambda x: -x["pecas"])
    com_op = sum(p["pecas"] for p in lista)
    tot = _vazio()
    for p in lista:
        _somar(tot, p)
    return {
        "geral": {**_indicadores(tot), "operadores": len(operadores), "pecas_total": int(total_pecas),
                  "pecas_sem_operador": max(0, int(total_pecas) - com_op), "kg_total": round(total_kg, 3),
                  "totais": unidades.totais({unidades.PC: int(total_pecas), unidades.KG: total_kg}),
                  "cobertura_pct": round(com_op / total_pecas * 100, 1) if total_pecas else None,
                  "checa_habilitacao": _tem_habilitacao()},
        "operadores": operadores,
        "periodos": [{**{k: p[k] for k in ("maquina_id", "codigo", "inicio", "fim", "aberto", "dia", "habilitado",
                                            "pecas", "refugo", "kg", "refugo_kg", "paradas", "ordens")},
                      "maquina": maqs.get(p["maquina_id"], {}).get("nome", "?"),
                      "operador": nomes.get(p["codigo"]) or p["codigo"],
                      "posto_s": round(p["posto_s"]), "parado_s": round(p["parado_s"]),
                      "desempenho": _indicadores({**_vazio(), **{k: p[k] for k in (
                          "pecas", "refugo", "padrao_s", "sem_padrao", "posto_s", "parado_s")}})["desempenho"]}
                     for p in sorted(lista, key=lambda p: -p["inicio"])][:1000],
    }


def _tem_habilitacao() -> bool:
    with get_conn() as c:
        return c.execute("SELECT 1 FROM operador_habilitacoes LIMIT 1").fetchone() is not None


def agora_nas_maquinas() -> dict:
    """Quem está em cada máquina agora (período no posto aberto) e alertas de habilitação."""
    agora = agora_ms()
    turnos = cadastros.turnos_ativos()
    nomes = resolve_map("funcionario")
    with get_conn() as c:
        maqs = {r["id"]: dict(r) for r in c.execute("SELECT id, codigo, nome FROM maquinas WHERE ativo = 1")}
        abertos = [p for p in periodos(c, agora - TETO_MS, agora, turnos) if p["aberto"]]
        habilitado = _habilitado_fn(c)
    dia = tempo.dia_fabril(agora, turnos)
    postos = []
    for p in abertos:
        if p["maquina_id"] not in maqs:
            continue
        postos.append({"maquina_id": p["maquina_id"], "maquina": maqs[p["maquina_id"]]["nome"],
                       "codigo": p["codigo"], "operador": nomes.get(p["codigo"]) or p["codigo"],
                       "cadastrado": p["codigo"] in nomes, "desde_ms": p["batida_ms"],
                       "habilitado": habilitado(p["codigo"], p["maquina_id"], dia)})
    postos.sort(key=lambda x: x["maquina"])
    vencendo = [h for h in listar_habilitacoes() if h["situacao"] in ("vencendo", "vencida")]
    return {"postos": postos, "alertas": [x for x in postos if x["habilitado"] is False],
            "habilitacoes_vencendo": vencendo, "checa_habilitacao": habilitado("", 0, dia) is not None}


def _br(n: float) -> str:
    """Decimal no CSV: 1250,5 (sem zeros sobrando)."""
    return f"{n:.3f}".rstrip("0").rstrip(".").replace(".", ",")


def csv_relatorio(rel: dict) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["codigo", "operador", "maquinas", "horas_no_posto", "horas_paradas", "pecas", "refugo", "boas",
                "refugo_pct", "pecas_hora", "desempenho_pct", "kg", "refugo_kg"])
    for o in rel["operadores"]:
        w.writerow([o["codigo"], o["nome"], o["maquinas"], f"{o['posto_s'] / 3600:.2f}".replace(".", ","),
                    f"{o['parado_s'] / 3600:.2f}".replace(".", ","), o["pecas"], o["refugo"], o["boas"],
                    "" if o["refugo_pct"] is None else str(o["refugo_pct"]).replace(".", ","),
                    "" if o["pecas_hora"] is None else str(o["pecas_hora"]).replace(".", ","),
                    "" if o["desempenho"] is None else f"{o['desempenho'] * 100:.1f}".replace(".", ","),
                    _br(o["kg"]), _br(o["refugo_kg"])])
    return buf.getvalue()
