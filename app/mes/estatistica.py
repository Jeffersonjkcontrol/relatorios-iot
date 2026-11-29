"""Controle estatístico (módulo Controle estatístico).

CARACTERÍSTICA = uma medida da peça (peso, diâmetro, altura...) com a
especificação do produto (LIE, LSE e nominal) e o tamanho do SUBGRUPO: quantas
peças se medem juntas a cada inspeção (1 a 10).

MEDIÇÃO = um subgrupo: os valores das n peças medidas juntas, na ordem das
peças, lançados na inspeção da OP (módulo Qualidade) ou avulsos (tela ou API).
Cada medição grava a OP, a máquina, o molde e o lote do instante, e a
rastreabilidade do lote mostra as medidas.

CARTAS DE CONTROLE
- subgrupo de 2 a 10: média e amplitude (X̄-R); sigma = média de R/d2(n);
- subgrupo 1: valor individual e amplitude móvel (I-AM); sigma = AM médio / 1,128.
O tamanho do subgrupo pode variar ponto a ponto (peça faltando): o limite da
média é centro ± 3·sigma/√n daquele ponto. Os limites saem do próprio período ou
ficam FIXADOS (média e sigma de referência) depois que o processo foi estudado —
por máquina, porque cada máquina é um processo; a referência sem máquina vale para
as máquinas que não têm a sua.

SINAIS avaliados em cada ponto:
  R1 ponto além do limite de controle (média ou amplitude);
  R2 7 pontos seguidos do mesmo lado da linha central;
  R3 6 pontos seguidos subindo ou descendo;
  R4 2 de 3 pontos seguidos além de 2 sigma, do mesmo lado;
  E  alguma peça fora da especificação.

CAPACIDADE: Cp/Cpk com a variação dentro do subgrupo e Pp/Ppk com a variação
total; preliminar com menos de 25 subgrupos. Sinal no último ponto vira alerta
na Fábrica e evento `medicao.fora_de_controle`. Nunca bloqueia a produção.

As tabelas existem sempre; a licença só decide se as telas e rotas aparecem.
"""
from __future__ import annotations

import csv
import io
import json
import math
import sqlite3
import statistics

from app.mes import cadastros, eventos, lotes, ordens, tempo
from app.mes.db import agora_ms, get_conn

# Constantes das cartas por tamanho de subgrupo
D2 = {2: 1.128, 3: 1.693, 4: 2.059, 5: 2.326, 6: 2.534, 7: 2.704, 8: 2.847, 9: 2.970, 10: 3.078}
D3 = {2: 0.0, 3: 0.0, 4: 0.0, 5: 0.0, 6: 0.0, 7: 0.076, 8: 0.136, 9: 0.184, 10: 0.223}
D4 = {2: 3.267, 3: 2.574, 4: 2.282, 5: 2.114, 6: 2.004, 7: 1.924, 8: 1.864, 9: 1.816, 10: 1.777}
D2_AM, D4_AM = 1.128, 3.267            # amplitude móvel de 2 pontos

MAX_N = 10
MIN_FIXAR = 10                         # subgrupos mínimos para fixar limites pelo período
MIN_CAPACIDADE = 25                    # abaixo disso a capacidade é preliminar
PONTOS_AVALIACAO = 50                  # últimos subgrupos usados para avaliar um ponto novo / alerta
JANELA_ALERTA_MS = 8 * 3_600_000       # alerta só de fluxo medido nas últimas 8 h
EPS = 1e-9

REGRAS = {
    "R1": "Ponto além do limite de controle",
    "R2": "7 pontos seguidos do mesmo lado da média",
    "R3": "6 pontos seguidos subindo ou descendo",
    "R4": "2 de 3 pontos além de 2 sigma",
    "E": "Peça fora da especificação",
}
MODOS = {"xr": "Média e amplitude (X̄-R)", "imr": "Individual e amplitude móvel (I-AM)"}
CLASSES = {"capaz": "Capaz (≥ 1,33)", "no_limite": "No limite (1,00 a 1,33)", "incapaz": "Não capaz (< 1,00)"}


def _num(v, campo: str) -> float | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        raise ValueError(f"{campo}: número inválido ({v}).")
    if not math.isfinite(x):
        raise ValueError(f"{campo}: número inválido ({v}).")
    return x


def fora_espec(valor: float, lie: float | None, lse: float | None) -> bool:
    return (lie is not None and valor < lie - EPS) or (lse is not None and valor > lse + EPS)


# --------------------------------------------------------------- características
_SQL_CAR = ("SELECT k.*, p.codigo AS produto_codigo, p.descricao AS produto_descricao "
            "FROM caracteristicas k JOIN produtos p ON p.id = k.produto_id")


def listar_caracteristicas(produto_id: int | None = None, so_ativas: bool = False) -> list[dict]:
    filtros, args = [], []
    if produto_id:
        filtros.append("k.produto_id = ?")
        args.append(produto_id)
    if so_ativas:
        filtros.append("k.ativo = 1")
    sql = _SQL_CAR + (" WHERE " + " AND ".join(filtros) if filtros else "")
    with get_conn() as c:
        rows = [dict(r) for r in c.execute(sql + " ORDER BY p.codigo COLLATE NOCASE, k.seq, k.nome", args)]
        uso = {r[0]: (r[1], r[2]) for r in c.execute(
            "SELECT caracteristica_id, COUNT(*), MAX(ts_ms) FROM medicoes GROUP BY caracteristica_id")}
        refs: dict[int, list[dict]] = {}
        for r in c.execute(_SQL_REF + " ORDER BY (l.maquina_id IS NOT NULL), q.nome"):
            refs.setdefault(r["caracteristica_id"], []).append(dict(r))
    for r in rows:
        r["medicoes"], r["ultima_ms"] = uso.get(r["id"], (0, None))
        r["limites"] = refs.get(r["id"], [])
        r["fixado"] = bool(r["limites"])
    return rows


def _car(c: sqlite3.Connection, cid) -> dict:
    row = c.execute(_SQL_CAR + " WHERE k.id = ?", (cid,)).fetchone()
    if not row:
        raise LookupError("Característica não encontrada.")
    return dict(row)


def obter_caracteristica(cid: int) -> dict:
    with get_conn() as c:
        return _car(c, cid)


def _produto_id(c: sqlite3.Connection, dados: dict) -> int:
    if dados.get("produto_id"):
        pid = cadastros._inteiro(dados.get("produto_id"), "Produto")
        if not c.execute("SELECT 1 FROM produtos WHERE id = ?", (pid,)).fetchone():
            raise ValueError("Produto não encontrado.")
        return pid
    cod = str(dados.get("produto_codigo") or dados.get("produto") or "").strip()
    if not cod:
        raise ValueError("Produto: valor obrigatório.")
    row = c.execute("SELECT id FROM produtos WHERE codigo = ? COLLATE NOCASE", (cod,)).fetchone()
    if not row:
        raise ValueError(f"Produto '{cod}' não cadastrado.")
    return row["id"]


def salvar_caracteristica(dados: dict) -> int:
    """Cria ou atualiza. Sem `id`, a chave é produto + nome (a API pode reenviar)."""
    nome = cadastros._texto(dados.get("nome"), "Nome da característica", 1, 60)
    unidade = cadastros._opcional(dados.get("unidade"), 12)
    nominal = _num(dados.get("nominal"), "Nominal")
    lie = _num(dados.get("lie"), "Limite inferior da especificação (LIE)")
    lse = _num(dados.get("lse"), "Limite superior da especificação (LSE)")
    if lie is None and lse is None:
        raise ValueError("Informe ao menos um limite da especificação (LIE ou LSE).")
    if lie is not None and lse is not None and lie >= lse:
        raise ValueError("O LIE deve ser menor que o LSE.")
    if nominal is not None and fora_espec(nominal, lie, lse):
        raise ValueError("O nominal deve ficar dentro da especificação.")
    casas = cadastros._inteiro(dados.get("casas") if dados.get("casas") not in (None, "") else 2,
                               "Casas decimais", 0, 4)
    subgrupo = cadastros._inteiro(dados.get("subgrupo") or 5, "Peças por subgrupo", 1, MAX_N)
    seq = cadastros._inteiro(dados.get("seq") or 0, "Ordem", 0, 999)
    ativo = cadastros._bool(dados.get("ativo", True))
    with get_conn() as c:
        produto_id = _produto_id(c, dados)
        cid = cadastros._inteiro(dados.get("id"), "Id", obrigatorio=False)
        if cid is None:
            row = c.execute("SELECT id FROM caracteristicas WHERE produto_id = ? AND nome = ? COLLATE NOCASE",
                            (produto_id, nome)).fetchone()
            cid = row["id"] if row else None
        outra = c.execute("SELECT id FROM caracteristicas WHERE produto_id = ? AND nome = ? COLLATE NOCASE "
                          "AND id <> ?", (produto_id, nome, cid or 0)).fetchone()
        if outra:
            raise ValueError(f"O produto já tem a característica '{nome}'.")
        if cid is None:
            return c.execute(
                "INSERT INTO caracteristicas (produto_id, nome, unidade, nominal, lie, lse, casas, subgrupo, ativo, "
                "seq, criado_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (produto_id, nome, unidade, nominal, lie, lse, casas, subgrupo, ativo, seq, agora_ms())).lastrowid
        atual = c.execute("SELECT subgrupo FROM caracteristicas WHERE id = ?", (cid,)).fetchone()
        if not atual:
            raise LookupError("Característica não encontrada.")
        c.execute("UPDATE caracteristicas SET produto_id=?, nome=?, unidade=?, nominal=?, lie=?, lse=?, casas=?, "
                  "subgrupo=?, ativo=?, seq=? WHERE id=?",
                  (produto_id, nome, unidade, nominal, lie, lse, casas, subgrupo, ativo, seq, cid))
        if (atual["subgrupo"] == 1) != (subgrupo == 1):   # trocou o tipo de carta: a referência não vale mais
            c.execute("DELETE FROM limites_controle WHERE caracteristica_id = ?", (cid,))
        return cid


def excluir_caracteristica(cid: int) -> None:
    with get_conn() as c:
        n = c.execute("SELECT COUNT(*) FROM medicoes WHERE caracteristica_id = ?", (cid,)).fetchone()[0]
        if n:
            raise ValueError(f"A característica tem {n} medição(ões): desative em vez de excluir.")
        if not c.execute("DELETE FROM caracteristicas WHERE id = ?", (cid,)).rowcount:
            raise LookupError("Característica não encontrada.")


_SQL_REF = ("SELECT l.*, q.nome AS maquina FROM limites_controle l LEFT JOIN maquinas q ON q.id = l.maquina_id")


def _ref(c: sqlite3.Connection, cid: int, maquina_id: int | None) -> dict | None:
    """Limites fixados que valem para a máquina: os dela; senão, os gerais (sem máquina).
    A carta de todas as máquinas usa só os gerais."""
    refs = {r["maquina_id"]: dict(r) for r in c.execute(_SQL_REF + " WHERE l.caracteristica_id = ?", (cid,))}
    return refs.get(maquina_id) if maquina_id and maquina_id in refs else refs.get(None)


# ------------------------------------------------------------- avaliação da carta
def _media_ponderada(pontos: list[dict]) -> float | None:
    soma = sum(p["n"] for p in pontos)
    return sum(p["media"] * p["n"] for p in pontos) / soma if soma else None


def _estimar(modo: str, pontos: list[dict]) -> tuple[float | None, float | None]:
    """(linha central, sigma dentro do subgrupo) estimados dos próprios pontos."""
    if not pontos:
        return None, None
    if modo == "xr":
        rs = [p["amplitude"] / D2[p["n"]] for p in pontos if 2 <= p["n"] <= MAX_N]
        return _media_ponderada(pontos), (statistics.fmean(rs) if rs else None)
    xs = [p["media"] for p in pontos]
    ams = [abs(xs[i] - xs[i - 1]) for i in range(1, len(xs))]
    return statistics.fmean(xs), (statistics.fmean(ams) / D2_AM if ams else None)


def _indices(mu: float, s: float | None, lie: float | None, lse: float | None) -> tuple[float | None, float | None]:
    if not s or s <= EPS:
        return None, None
    cp = (lse - lie) / (6 * s) if lie is not None and lse is not None else None
    lados = ([(lse - mu) / (3 * s)] if lse is not None else []) + ([(mu - lie) / (3 * s)] if lie is not None else [])
    return cp, (min(lados) if lados else None)


def _classe(indice: float | None) -> str | None:
    if indice is None:
        return None
    return "capaz" if indice >= 1.33 else ("no_limite" if indice >= 1.0 else "incapaz")


def _capacidade(car: dict, valores: list[float], sigma_dentro: float | None, subgrupos: int) -> dict | None:
    if len(valores) < 2:
        return None
    lie, lse = car.get("lie"), car.get("lse")
    mu = statistics.fmean(valores)
    s_total = statistics.stdev(valores)
    cp, cpk = _indices(mu, sigma_dentro, lie, lse)
    pp, ppk = _indices(mu, s_total, lie, lse)
    fora = sum(1 for v in valores if fora_espec(v, lie, lse))
    r2 = lambda x: None if x is None else round(x, 2)   # noqa: E731
    return {"valores": len(valores), "media": mu, "sigma_dentro": sigma_dentro, "sigma_total": s_total,
            "cp": r2(cp), "cpk": r2(cpk), "pp": r2(pp), "ppk": r2(ppk), "fora_espec": fora,
            "pct_fora": round(100 * fora / len(valores), 2), "classe": _classe(cpk if cpk is not None else ppk),
            "preliminar": subgrupos < MIN_CAPACIDADE}


def _histograma(valores: list[float], lie: float | None, lse: float | None) -> dict | None:
    if not valores:
        return None
    extremos = valores + [x for x in (lie, lse) if x is not None]
    lo, hi = min(extremos), max(extremos)
    if hi - lo <= EPS:
        lo, hi = lo - 0.5, hi + 0.5
    k = max(5, min(20, round(math.sqrt(len(valores)))))
    largura = (hi - lo) / k
    contagens = [0] * k
    for v in valores:
        contagens[min(k - 1, max(0, int((v - lo) / largura)))] += 1
    return {"de": lo, "largura": largura, "contagens": contagens}


def avaliar(car: dict, pontos: list[dict], ref: dict | None = None) -> dict:
    """Linha central, sigma, limites de cada ponto, sinais e capacidade.

    `pontos`: subgrupos em ordem de tempo, cada um com valores (lista), n, media e
    amplitude. Não altera a lista recebida."""
    modo = "imr" if car.get("subgrupo") == 1 else "xr"
    pts = [dict(p) for p in pontos]
    centro_p, sigma_p = _estimar(modo, pts)
    fixado = ref is not None
    centro, sigma = (ref["media"], ref["sigma"]) if fixado else (centro_p, sigma_p)
    if sigma is not None and sigma <= EPS:
        sigma = None
    lie, lse = car.get("lie"), car.get("lse")
    lado_seq = tend_seq = 0
    lado_ant = 0
    sinais: dict[str, int] = {}
    for i, p in enumerate(pts):
        n = p["n"] if modo == "xr" else 1
        regras = []
        if modo == "xr":
            p["r"] = p["amplitude"] if 2 <= p["n"] <= MAX_N else None
            k_n = p["n"] if p["r"] is not None else None
        else:
            p["r"] = abs(p["media"] - pts[i - 1]["media"]) if i else None
            k_n = None
        if sigma is not None and centro is not None:
            s = sigma / math.sqrt(n)
            p["lsc"], p["lic"] = centro + 3 * s, centro - 3 * s
            z = (p["media"] - centro) / s
            p["z"] = z
            if modo == "xr" and k_n:
                p["lc_r"], p["lsc_r"], p["lic_r"] = D2[k_n] * sigma, D4[k_n] * D2[k_n] * sigma, D3[k_n] * D2[k_n] * sigma
            elif modo == "imr":
                p["lc_r"], p["lsc_r"], p["lic_r"] = D2_AM * sigma, D4_AM * D2_AM * sigma, 0.0
            fora_r = p["r"] is not None and p.get("lsc_r") is not None and (
                p["r"] > p["lsc_r"] + EPS or (p["lic_r"] > 0 and p["r"] < p["lic_r"] - EPS))
            if abs(z) > 3 + EPS or fora_r:
                regras.append("R1")
            lado = 1 if z > EPS else (-1 if z < -EPS else 0)
            lado_seq = lado_seq + 1 if lado and lado == lado_ant else (1 if lado else 0)
            lado_ant = lado
            if lado_seq >= 7:
                regras.append("R2")
            if abs(z) > 2 + EPS:
                ult = [q.get("z") for q in pts[max(0, i - 2):i + 1]]
                if sum(1 for x in ult if x is not None and abs(x) > 2 + EPS and (x > 0) == (z > 0)) >= 2:
                    regras.append("R4")
        if i:
            d = p["media"] - pts[i - 1]["media"]
            dirc = 1 if d > EPS else (-1 if d < -EPS else 0)
            tend_seq = tend_seq + 1 if dirc and dirc == p_dir else (1 if dirc else 0)
            p_dir = dirc
            if tend_seq >= 5:                       # 5 subidas seguidas = 6 pontos
                regras.append("R3")
        else:
            p_dir = 0
        p["fora_espec"] = sum(1 for v in p["valores"] if fora_espec(v, lie, lse))
        if p["fora_espec"]:
            regras.append("E")
        p["regras"] = regras
        for r in regras:
            sinais[r] = sinais.get(r, 0) + 1
    ns = [p["n"] for p in pts]
    n_tipico = max(set(ns), key=ns.count) if ns and modo == "xr" else 1
    limites = {"fonte": "fixados" if fixado else "periodo", "centro": centro, "sigma": sigma,
               "n": n_tipico, "lsc": None, "lic": None, "lc_r": None, "lsc_r": None, "lic_r": None,
               "ref_ms": ref.get("ts_ms") if fixado else None, "ref_por": ref.get("usuario", "") if fixado else "",
               "ref_subgrupos": ref.get("subgrupos") if fixado else None,
               "ref_maquina_id": ref.get("maquina_id") if fixado else None,
               "ref_maquina": ref.get("maquina") if fixado else None}
    if sigma is not None and centro is not None:
        s = sigma / math.sqrt(n_tipico)
        limites.update(lsc=centro + 3 * s, lic=centro - 3 * s)
        if modo == "xr" and n_tipico >= 2:
            limites.update(lc_r=D2[n_tipico] * sigma, lsc_r=D4[n_tipico] * D2[n_tipico] * sigma,
                           lic_r=D3[n_tipico] * D2[n_tipico] * sigma)
        elif modo == "imr":
            limites.update(lc_r=D2_AM * sigma, lsc_r=D4_AM * D2_AM * sigma, lic_r=0.0)
    valores = [v for p in pts for v in p["valores"]]
    return {"modo": modo, "modo_nome": MODOS[modo], "limites": limites, "pontos": pts,
            "subgrupos": len(pts), "com_sinal": sum(1 for p in pts if p["regras"]), "sinais": sinais,
            "capacidade": _capacidade(car, valores, sigma_p, len(pts)),
            "histograma": _histograma(valores, lie, lse),
            "aviso": _aviso(modo, pts, sigma, sigma_p)}


def _aviso(modo: str, pts: list[dict], sigma: float | None, sigma_p: float | None) -> str | None:
    if sigma is not None or not pts:
        return None
    if modo == "xr" and not any(p["n"] >= 2 for p in pts):
        return "Sem subgrupos com 2 ou mais peças para estimar a variação."
    if modo == "imr" and len(pts) < 2:
        return "São precisos ao menos 2 pontos para estimar a variação."
    return "Os valores não variam: não dá para calcular os limites de controle (confira o instrumento ou as casas decimais)."


# ------------------------------------------------------------------- pontos
_SQL_PONTOS = """SELECT m.id, m.caracteristica_id, m.inspecao_id, m.ordem_id, m.maquina_id, m.molde_id, m.lote_id,
       m.ts_ms, m.n, m.valores, m.media, m.amplitude, m.minimo, m.maximo, m.usuario, m.observacao,
       q.nome AS maquina, o.numero AS ordem, l.codigo AS lote, mo.codigo AS molde
FROM medicoes m LEFT JOIN maquinas q ON q.id = m.maquina_id LEFT JOIN ordens o ON o.id = m.ordem_id
LEFT JOIN lotes l ON l.id = m.lote_id LEFT JOIN moldes mo ON mo.id = m.molde_id"""


def _linhas(rows) -> list[dict]:
    out = []
    for r in rows:
        d = dict(r)
        d["valores"] = json.loads(d["valores"])
        out.append(d)
    out.reverse()                     # as consultas vêm do mais novo para o mais velho
    return out


def _pontos(c: sqlite3.Connection, cid: int, ini_ms: int, fim_ms: int, maquina_id: int | None = None,
            limite: int = 1000) -> list[dict]:
    sql, args = _SQL_PONTOS + " WHERE m.caracteristica_id = ? AND m.ts_ms >= ? AND m.ts_ms < ?", [cid, ini_ms, fim_ms]
    if maquina_id:
        sql, args = sql + " AND m.maquina_id = ?", args + [maquina_id]
    return _linhas(c.execute(sql + " ORDER BY m.ts_ms DESC, m.id DESC LIMIT ?", args + [limite]))


def _ultimos(c: sqlite3.Connection, cid: int, maquina_id: int | None, ate_ms: int,
             n: int = PONTOS_AVALIACAO) -> list[dict]:
    return _linhas(c.execute(_SQL_PONTOS + " WHERE m.caracteristica_id = ? AND m.maquina_id IS ? AND m.ts_ms <= ? "
                             "ORDER BY m.ts_ms DESC, m.id DESC LIMIT ?", (cid, maquina_id, ate_ms, n)))


def _publico(car: dict) -> dict:
    return {k: car.get(k) for k in ("id", "produto_id", "produto_codigo", "produto_descricao", "nome", "unidade",
                                    "nominal", "lie", "lse", "casas", "subgrupo", "ativo")}


def carta(cid: int, ini_ms: int, fim_ms: int, maquina_id: int | None = None, limite: int = 1000) -> dict:
    with get_conn() as c:
        car = _car(c, cid)
        pts = _pontos(c, cid, ini_ms, fim_ms, maquina_id, limite)
        ref = _ref(c, cid, maquina_id)
    av = avaliar(car, pts, ref)
    maquinas = sorted({p["maquina"] for p in pts if p["maquina"]})
    return {"caracteristica": _publico(car), "maquinas": maquinas, **av}


def carta_processo(maquina_id: int, parametro_id: int, ini_ms: int, fim_ms: int, limite: int = 2000) -> dict:
    """Carta de valores individuais das leituras de um parâmetro de processo (módulo
    Processo e receitas). A especificação é a faixa da receita da última leitura."""
    with get_conn() as c:
        par = c.execute("SELECT * FROM processo_parametros WHERE id = ?", (parametro_id,)).fetchone()
        if not par:
            raise LookupError("Parâmetro não encontrado.")
        maq = c.execute("SELECT nome FROM maquinas WHERE id = ?", (maquina_id,)).fetchone()
        if not maq:
            raise LookupError("Máquina não encontrada.")
        rows = [dict(r) for r in c.execute(
            "SELECT l.id, l.ts_ms, l.valor, l.minimo, l.maximo, l.origem, l.usuario, o.numero AS ordem "
            "FROM processo_leituras l LEFT JOIN ordens o ON o.id = l.ordem_id WHERE l.maquina_id = ? "
            "AND l.parametro_id = ? AND l.ts_ms >= ? AND l.ts_ms < ? ORDER BY l.ts_ms DESC LIMIT ?",
            (maquina_id, parametro_id, ini_ms, fim_ms, limite))]
    rows.reverse()
    faixa = next((r for r in reversed(rows) if r["minimo"] is not None or r["maximo"] is not None), None)
    car = {"id": None, "nome": par["nome"], "unidade": par["unidade"], "casas": par["casas"], "subgrupo": 1,
           "nominal": None, "lie": faixa["minimo"] if faixa else None, "lse": faixa["maximo"] if faixa else None,
           "produto_codigo": None, "produto_descricao": None}
    pts = [{"id": r["id"], "ts_ms": r["ts_ms"], "n": 1, "valores": [r["valor"]], "media": r["valor"],
            "amplitude": 0.0, "maquina": maq["nome"], "ordem": r["ordem"], "lote": None, "molde": None,
            "usuario": r["usuario"], "origem": r["origem"]} for r in rows]
    av = avaliar(car, pts, None)
    return {"caracteristica": car, "parametro": dict(par), "maquinas": [maq["nome"]], **av}


def resumo(ini_ms: int, fim_ms: int, maquina_id: int | None = None) -> dict:
    """Uma linha por característica e máquina medidas no período, com a capacidade e os sinais."""
    filtro, args = "", [ini_ms, fim_ms]
    if maquina_id:
        filtro, args = " AND maquina_id = ?", args + [maquina_id]
    linhas = []
    with get_conn() as c:
        grupos = c.execute(f"SELECT caracteristica_id, maquina_id FROM medicoes WHERE ts_ms >= ? AND ts_ms < ?"
                           f"{filtro} GROUP BY caracteristica_id, maquina_id", args).fetchall()
        cars: dict[int, dict] = {}
        for g in grupos:
            cid = g["caracteristica_id"]
            car = cars.get(cid) or cars.setdefault(cid, _car(c, cid))
            pts = _pontos(c, cid, ini_ms, fim_ms, g["maquina_id"])
            av = avaliar(car, pts, _ref(c, cid, g["maquina_id"]))
            cap = av["capacidade"] or {}
            ult = av["pontos"][-1] if av["pontos"] else {}
            linhas.append({
                "caracteristica_id": cid, "caracteristica": car["nome"], "unidade": car["unidade"],
                "casas": car["casas"], "produto_codigo": car["produto_codigo"],
                "produto_descricao": car["produto_descricao"], "lie": car["lie"], "lse": car["lse"],
                "nominal": car["nominal"], "maquina_id": g["maquina_id"], "maquina": ult.get("maquina"),
                "modo": av["modo"], "fixado": av["limites"]["fonte"] == "fixados", "subgrupos": av["subgrupos"],
                "ultimo_ms": ult.get("ts_ms"), "media": cap.get("media"), "cpk": cap.get("cpk"),
                "ppk": cap.get("ppk"), "pct_fora": cap.get("pct_fora"), "classe": cap.get("classe"),
                "preliminar": cap.get("preliminar", True), "com_sinal": av["com_sinal"],
                "ultimo_sinal": ult.get("regras", [])})
        sem = [dict(r) for r in c.execute("""
            SELECT DISTINCT k.id, k.nome, p.codigo AS produto_codigo, o.numero AS ordem
            FROM caracteristicas k JOIN produtos p ON p.id = k.produto_id
            JOIN ordens o ON o.produto_id = k.produto_id AND o.status = 'em_producao'
            WHERE k.ativo = 1 AND NOT EXISTS (SELECT 1 FROM medicoes m WHERE m.caracteristica_id = k.id
                                              AND m.ordem_id = o.id)
            ORDER BY p.codigo, k.seq, k.nome""")]
    linhas.sort(key=lambda r: (not r["ultimo_sinal"], -r["com_sinal"], r["produto_codigo"] or "", r["caracteristica"],
                               r["maquina"] or ""))
    caps = [r for r in linhas if r["cpk"] is not None]
    geral = {"fluxos": len(linhas), "subgrupos": sum(r["subgrupos"] for r in linhas),
             "com_sinal": sum(1 for r in linhas if r["ultimo_sinal"]),
             "incapazes": sum(1 for r in caps if r["classe"] == "incapaz"),
             "cpk_min": min((r["cpk"] for r in caps), default=None)}
    return {"geral": geral, "linhas": linhas, "sem_medicao_na_op": sem}


def alertas(agora: int | None = None) -> list[dict]:
    """Fluxos (característica + máquina) medidos nas últimas 8 h cujo último ponto tem sinal."""
    agora = agora or agora_ms()
    out = []
    with get_conn() as c:
        fluxos = c.execute(
            "SELECT m.caracteristica_id, m.maquina_id FROM medicoes m JOIN caracteristicas k ON k.id = m.caracteristica_id "
            "WHERE k.ativo = 1 AND m.ts_ms > ? AND m.ts_ms <= ? GROUP BY m.caracteristica_id, m.maquina_id",
            (agora - JANELA_ALERTA_MS, agora + 60_000)).fetchall()
        for f in fluxos:
            car = _car(c, f["caracteristica_id"])
            pts = _ultimos(c, car["id"], f["maquina_id"], agora + 60_000)
            av = avaliar(car, pts, _ref(c, car["id"], f["maquina_id"]))
            ult = av["pontos"][-1]
            if ult["regras"]:
                out.append({"caracteristica_id": car["id"], "caracteristica": car["nome"], "unidade": car["unidade"],
                            "casas": car["casas"], "produto_codigo": car["produto_codigo"],
                            "maquina_id": f["maquina_id"], "maquina": ult["maquina"], "ts_ms": ult["ts_ms"],
                            "media": ult["media"], "ordem": ult["ordem"], "lote": ult["lote"],
                            "regras": ult["regras"], "sinais": [REGRAS[r] for r in ult["regras"]]})
    out.sort(key=lambda a: -a["ts_ms"])
    return out


# ------------------------------------------------------------------ medições
def _valores(brutos, car: dict) -> list[float]:
    if isinstance(brutos, str):
        brutos = [x for x in brutos.replace("\n", ";").replace("|", ";").split(";")]
    if not isinstance(brutos, (list, tuple)):
        raise ValueError("Valores: envie a lista dos valores medidos, na ordem das peças.")
    vals = [x for x in (_num(v, f"{car['nome']}, peça {i + 1}") for i, v in enumerate(brutos)) if x is not None]
    if not vals:
        raise ValueError(f"{car['nome']}: informe ao menos um valor medido.")
    if len(vals) > MAX_N:
        raise ValueError(f"{car['nome']}: no máximo {MAX_N} peças por subgrupo.")
    return vals


def _gravar(c: sqlite3.Connection, car: dict, valores: list[float], ts: int, maquina_id: int,
            ordem: dict | None, molde_id: int | None, lote_id: int | None, inspecao_id: int | None,
            usuario: str, observacao: str = "") -> dict:
    media = statistics.fmean(valores)
    fora = sum(1 for v in valores if fora_espec(v, car["lie"], car["lse"]))
    mid = c.execute(
        "INSERT INTO medicoes (caracteristica_id, inspecao_id, ordem_id, maquina_id, molde_id, lote_id, ts_ms, n, "
        "valores, media, amplitude, minimo, maximo, fora_espec, usuario, observacao) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (car["id"], inspecao_id, ordem["id"] if ordem else None, maquina_id, molde_id, lote_id, ts, len(valores),
         json.dumps(valores), media, max(valores) - min(valores), min(valores), max(valores), fora, usuario or "",
         (observacao or "")[:300])).lastrowid
    av = avaliar(car, _ultimos(c, car["id"], maquina_id, ts), _ref(c, car["id"], maquina_id))
    ponto = next((p for p in av["pontos"] if p["id"] == mid), None)
    regras = ponto["regras"] if ponto else []
    if regras:
        maq = c.execute("SELECT codigo FROM maquinas WHERE id = ?", (maquina_id,)).fetchone()
        lote = c.execute("SELECT codigo FROM lotes WHERE id = ?", (lote_id,)).fetchone() if lote_id else None
        eventos.publicar(c, "medicao.fora_de_controle", {
            "produto": car["produto_codigo"], "caracteristica": car["nome"], "unidade": car["unidade"],
            "maquina": maq["codigo"] if maq else None, "ordem": ordem["numero"] if ordem else None,
            "lote": lote["codigo"] if lote else None, "valores": valores, "media": media,
            "amplitude": max(valores) - min(valores), "lie": car["lie"], "lse": car["lse"],
            "regras": regras, "sinais": [REGRAS[r] for r in regras], "usuario": usuario,
            "ts": tempo.ms_para_dt(ts).isoformat(timespec="seconds")})
    return {"id": mid, "caracteristica_id": car["id"], "caracteristica": car["nome"], "n": len(valores),
            "media": media, "amplitude": max(valores) - min(valores), "fora_espec": fora, "regras": regras,
            "sinais": [REGRAS[r] for r in regras]}


def _ordem(c: sqlite3.Connection, ordem_id: int | None) -> dict | None:
    if not ordem_id:
        return None
    try:
        return ordens._obter(c, ordem_id)
    except ordens.OrdemNaoEncontrada:
        return None


def _maquina_da_ordem(c: sqlite3.Connection, ordem: dict) -> int:
    row = c.execute("SELECT maquina_id FROM ordem_execucoes WHERE ordem_id = ? ORDER BY "
                    "(fim_ms IS NULL) DESC, inicio_ms DESC LIMIT 1", (ordem["id"],)).fetchone()
    maquina_id = row["maquina_id"] if row else ordem.get("maquina_id")
    if not maquina_id:
        raise ValueError("A OP ainda não passou por nenhuma máquina.")
    return maquina_id


def _molde(c: sqlite3.Connection, maquina_id: int, ordem: dict | None, ts: int) -> int | None:
    from app.mes import processo
    ctx = processo.contexto(c, maquina_id, ts)
    if ordem is None or ctx["ordem_id"] == ordem["id"]:
        return ctx["molde_id"]
    return ordem.get("molde_id")


def registrar_medicao(dados: dict, usuario: str = "") -> dict:
    """Medição avulsa: {caracteristica_id | (produto_codigo + caracteristica), valores,
    ordem_id | ordem | maquina_id | maquina, ts_ms?, observacao?}."""
    agora = agora_ms()
    ts = cadastros._inteiro(dados.get("ts_ms"), "Data/hora (ts_ms)", obrigatorio=False) or agora
    if ts > agora + 5 * 60_000 or ts < agora - 31 * 86_400_000:
        raise ValueError("Data/hora fora do intervalo aceito (até 31 dias atrás).")
    observacao = cadastros._opcional(dados.get("observacao"), 300)
    with get_conn() as c:
        if dados.get("caracteristica_id"):
            car = _car(c, cadastros._inteiro(dados.get("caracteristica_id"), "Característica"))
        else:
            pid = _produto_id(c, dados)
            nome = str(dados.get("caracteristica") or "").strip()
            row = c.execute("SELECT id FROM caracteristicas WHERE produto_id = ? AND nome = ? COLLATE NOCASE",
                            (pid, nome)).fetchone()
            if not row:
                raise ValueError(f"Característica '{nome}' não cadastrada neste produto.")
            car = _car(c, row["id"])
        if not car["ativo"]:
            raise ValueError(f"A característica {car['nome']} está inativa.")
        valores = _valores(dados.get("valores"), car)
        ordem = None
        if dados.get("ordem_id") or dados.get("ordem"):
            if dados.get("ordem_id"):
                oid = cadastros._inteiro(dados["ordem_id"], "OP")
            else:
                row = c.execute("SELECT id FROM ordens WHERE numero = ?", (str(dados["ordem"]).strip(),)).fetchone()
                oid = row["id"] if row else None
            ordem = _ordem(c, oid)
            if not ordem:
                raise ValueError("Ordem de produção não encontrada.")
            maquina_id = _maquina_da_ordem(c, ordem)
        elif dados.get("maquina_id") or dados.get("maquina"):
            if dados.get("maquina_id"):
                row = c.execute("SELECT id FROM maquinas WHERE id = ?",
                                (cadastros._inteiro(dados["maquina_id"], "Máquina"),)).fetchone()
            else:
                row = c.execute("SELECT id FROM maquinas WHERE codigo = ? COLLATE NOCASE OR nome = ? COLLATE NOCASE",
                                (str(dados["maquina"]).strip(),) * 2).fetchone()
            if not row:
                raise ValueError("Máquina não encontrada.")
            maquina_id = row["id"]
            from app.mes import processo
            ctx = processo.contexto(c, maquina_id, ts)
            ordem = _ordem(c, ctx["ordem_id"])
        else:
            raise ValueError("Informe a máquina ou a OP da medição.")
        if ordem and ordem["produto_id"] != car["produto_id"]:
            raise ValueError(f"A característica {car['nome']} é do produto {car['produto_codigo']}, mas a OP "
                             f"{ordem['numero']} produz outro produto.")
        lote_id = lotes.lote_para_refugo(c, maquina_id, ordem["id"] if ordem else None, ts)
        return _gravar(c, car, valores, ts, maquina_id, ordem, _molde(c, maquina_id, ordem, ts), lote_id, None,
                       usuario, observacao)


def preparar_da_inspecao(c: sqlite3.Connection, ordem: dict, medicoes, amostra: int) -> tuple[list[dict], set[int]]:
    """Valida a grade de medidas da inspeção: [{caracteristica_id, valores: [v ou vazio por peça]}].
    Devolve os subgrupos a gravar e as peças (posição) com alguma medida fora da especificação."""
    if not isinstance(medicoes, list):
        raise ValueError("Medidas: envie uma lista de {caracteristica_id, valores}.")
    itens, pecas_fora, vistos = [], set(), set()
    for m in medicoes:
        if not isinstance(m, dict):
            raise ValueError("Medidas: cada item deve ser um objeto.")
        car = _car(c, cadastros._inteiro(m.get("caracteristica_id"), "Característica"))
        if car["produto_id"] != ordem["produto_id"]:
            raise ValueError(f"A característica {car['nome']} não é do produto desta OP.")
        if car["id"] in vistos:
            raise ValueError(f"A característica {car['nome']} veio repetida.")
        vistos.add(car["id"])
        brutos = m.get("valores") or []
        if not isinstance(brutos, list):
            raise ValueError(f"{car['nome']}: envie os valores como lista, na ordem das peças.")
        vals = []
        for i, v in enumerate(brutos):
            x = _num(v, f"{car['nome']}, peça {i + 1}")
            if x is None:
                continue
            if i >= amostra:
                raise ValueError(f"{car['nome']}: há medida na peça {i + 1}, mas a amostra é de {amostra} peça(s).")
            vals.append(x)
            if fora_espec(x, car["lie"], car["lse"]):
                pecas_fora.add(i)
        if not vals:
            continue
        if not car["ativo"]:
            raise ValueError(f"A característica {car['nome']} está inativa.")
        if len(vals) > MAX_N:
            raise ValueError(f"{car['nome']}: no máximo {MAX_N} peças por subgrupo.")
        itens.append({"car": car, "valores": vals})
    return itens, pecas_fora


def gravar_da_inspecao(c: sqlite3.Connection, itens: list[dict], inspecao_id: int, ordem: dict, maquina_id: int,
                       lote_id: int | None, ts: int, usuario: str) -> list[dict]:
    molde_id = _molde(c, maquina_id, ordem, ts)
    return [_gravar(c, it["car"], it["valores"], ts, maquina_id, ordem, molde_id, lote_id, inspecao_id, usuario)
            for it in itens]


def excluir_medicao(mid: int) -> None:
    with get_conn() as c:
        if not c.execute("DELETE FROM medicoes WHERE id = ?", (mid,)).rowcount:
            raise LookupError("Medição não encontrada.")


def medicoes_da_inspecao(c: sqlite3.Connection, inspecao_ids: list[int]) -> dict[int, list[dict]]:
    if not inspecao_ids:
        return {}
    marcas = ",".join("?" * len(inspecao_ids))
    out: dict[int, list[dict]] = {}
    for r in c.execute(f"SELECT m.inspecao_id, m.n, m.valores, m.media, m.amplitude, m.fora_espec, k.nome, k.unidade, "
                       f"k.casas FROM medicoes m JOIN caracteristicas k ON k.id = m.caracteristica_id "
                       f"WHERE m.inspecao_id IN ({marcas}) ORDER BY k.seq, k.nome", inspecao_ids):
        d = dict(r)
        d["valores"] = json.loads(d["valores"])
        out.setdefault(d.pop("inspecao_id"), []).append(d)
    return out


def medicoes_do_lote(c: sqlite3.Connection, lote_id: int) -> list[dict]:
    rows = [dict(r) for r in c.execute(
        "SELECT m.id, m.ts_ms, m.n, m.valores, m.media, m.amplitude, m.minimo, m.maximo, m.fora_espec, m.usuario, "
        "k.nome AS caracteristica, k.unidade, k.casas, k.lie, k.lse FROM medicoes m "
        "JOIN caracteristicas k ON k.id = m.caracteristica_id WHERE m.lote_id = ? ORDER BY m.ts_ms, k.seq, k.nome",
        (lote_id,))]
    for r in rows:
        r["valores"] = json.loads(r["valores"])
    return rows


# ----------------------------------------------------------- limites de controle
def fixar_limites(cid: int, dados: dict, usuario: str = "") -> dict:
    """Fixa média e sigma de referência para uma máquina (`maquina_id`) ou para todas
    (sem máquina): informados ({media, sigma}) ou calculados dos subgrupos do período
    ({ini_ms, fim_ms}), excluindo uma vez os pontos além dos limites (causa especial)."""
    media, sigma = _num(dados.get("media"), "Média de referência"), _num(dados.get("sigma"), "Sigma de referência")
    maquina_id = cadastros._inteiro(dados.get("maquina_id"), "Máquina", obrigatorio=False)
    excluidos, subgrupos = 0, None
    with get_conn() as c:
        car = _car(c, cid)
        if maquina_id and not c.execute("SELECT 1 FROM maquinas WHERE id = ?", (maquina_id,)).fetchone():
            raise ValueError("Máquina não encontrada.")
        if media is not None or sigma is not None:
            if media is None or sigma is None or sigma <= 0:
                raise ValueError("Informe a média e o sigma de referência (sigma maior que zero).")
        else:
            pts = _pontos(c, cid, int(dados["ini_ms"]), int(dados["fim_ms"]), maquina_id)
            if len(pts) < MIN_FIXAR:
                raise ValueError(f"São precisos ao menos {MIN_FIXAR} subgrupos no período para fixar os limites "
                                 f"(há {len(pts)}).")
            if not maquina_id and len({p["maquina_id"] for p in pts}) > 1:
                raise ValueError("O período mistura máquinas: escolha a máquina para fixar os limites dela.")
            av = avaliar(car, pts, None)
            bons = [p for p, a in zip(pts, av["pontos"]) if "R1" not in a["regras"]]
            if len(bons) < len(pts) and len(bons) >= MIN_FIXAR:
                excluidos = len(pts) - len(bons)
                av = avaliar(car, bons, None)
            media, sigma = av["limites"]["centro"], av["limites"]["sigma"]
            subgrupos = av["subgrupos"]
            if not sigma:
                raise ValueError(av["aviso"] or "Não há variação suficiente para calcular os limites.")
        c.execute("DELETE FROM limites_controle WHERE caracteristica_id = ? AND maquina_id IS ?", (cid, maquina_id))
        c.execute("INSERT INTO limites_controle (caracteristica_id, maquina_id, media, sigma, subgrupos, excluidos, ts_ms, "
                  "usuario) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (cid, maquina_id, media, sigma, subgrupos, excluidos, agora_ms(), usuario or ""))
    return {"media": media, "sigma": sigma, "subgrupos": subgrupos, "excluidos": excluidos, "maquina_id": maquina_id}


def liberar_limites(cid: int, maquina_id: int | None = None) -> None:
    """Volta a calcular pelo período (apaga a referência daquela máquina, ou a geral)."""
    with get_conn() as c:
        _car(c, cid)
        if not c.execute("DELETE FROM limites_controle WHERE caracteristica_id = ? AND maquina_id IS ?",
                         (cid, maquina_id)).rowcount:
            raise LookupError("Não há limites fixados para esta máquina.")


# ----------------------------------------------------------------------- csv
def csv_medicoes(ini_ms: int, fim_ms: int, caracteristica_id: int | None = None, maquina_id: int | None = None,
                 limite: int = 100_000) -> str:
    filtro, args = "", [ini_ms, fim_ms]
    if caracteristica_id:
        filtro, args = filtro + " AND m.caracteristica_id = ?", args + [caracteristica_id]
    if maquina_id:
        filtro, args = filtro + " AND m.maquina_id = ?", args + [maquina_id]
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["data_hora", "produto", "caracteristica", "unidade", "lie", "lse", "maquina", "op", "molde", "lote",
                "n", "valores", "media", "amplitude", "minimo", "maximo", "pecas_fora_espec", "usuario", "observacao"])
    br = lambda v: "" if v is None else f"{v:g}".replace(".", ",")   # noqa: E731
    with get_conn() as c:
        for r in c.execute(f"""
                SELECT m.*, k.nome, k.unidade, k.lie, k.lse, p.codigo AS prod, q.codigo AS maq, o.numero AS op,
                       mo.codigo AS molde_cod, l.codigo AS lote_cod
                FROM medicoes m JOIN caracteristicas k ON k.id = m.caracteristica_id
                JOIN produtos p ON p.id = k.produto_id LEFT JOIN maquinas q ON q.id = m.maquina_id
                LEFT JOIN ordens o ON o.id = m.ordem_id LEFT JOIN moldes mo ON mo.id = m.molde_id
                LEFT JOIN lotes l ON l.id = m.lote_id
                WHERE m.ts_ms >= ? AND m.ts_ms < ?{filtro} ORDER BY m.ts_ms, m.id LIMIT {int(limite)}""", args):
            w.writerow([tempo.ms_para_dt(r["ts_ms"]).strftime("%d/%m/%Y %H:%M:%S"), r["prod"], r["nome"], r["unidade"],
                        br(r["lie"]), br(r["lse"]), r["maq"] or "", r["op"] or "", r["molde_cod"] or "",
                        r["lote_cod"] or "", r["n"], " | ".join(br(v) for v in json.loads(r["valores"])),
                        br(r["media"]), br(r["amplitude"]), br(r["minimo"]), br(r["maximo"]), r["fora_espec"],
                        r["usuario"], r["observacao"]])
    return buf.getvalue()
