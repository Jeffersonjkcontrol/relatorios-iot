"""OEE: a tela OEE do menu e o PDF dela.

Com o MES ativo, os números são os dele, os mesmos da Fábrica (`producao.oee`): as paradas, as peças, o refugo e
o ciclo padrão das OPs, de todas as máquinas da coleta.

Sem o MES, a tela é uma calculadora de UMA injetora (`compute_oee`, uma função pura, testável sem API): os ciclos
lidos da plataforma e o que a pessoa informa. As contas, em segundos:
- cada leitura de `ciclo` vale um ciclo; peças = ciclos × cavidades; boas = peças − refugo
- tempo rodando = soma dos ciclos; ciclo maior que `outlier_factor` vezes o ideal conta como parada
- Disponibilidade = tempo rodando ÷ período; Performance = ciclos × ciclo ideal ÷ tempo rodando
- Qualidade = boas ÷ peças; OEE = as três multiplicadas

Os textos que acompanham os números (`_apresentar`) saem daqui, para a tela e o PDF mostrarem o mesmo.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass

from app import fonte
from app.clients.base import ValuePoint
from app.config import PLATFORMS
from app.mes import config as mes_config
from app.mes import producao, tempo, unidades
from app.mes.unidades import KG, PC
from app.reports.comum import fmt_dur, fmt_pct
from app.transforms import Transform, apply_value, get_transform


@dataclass
class OEEResult:
    # Inputs
    ciclo_ideal_s: float
    pecas_nao_conformes: int
    janela_inicio_ms: int
    janela_fim_ms: int
    outlier_factor: float
    outlier_threshold_s: float

    # Contagens
    ciclos: int
    cavidades: int
    pecas_totais: int
    pecas_boas: int
    ciclos_descartados: int
    tempo_descartado_s: float

    # Tempos (segundos)
    tempo_planejado_s: float
    tempo_produzindo_s: float
    tempo_parado_s: float
    ciclo_medio_s: float
    ciclo_min_s: float
    ciclo_max_s: float

    # KPIs (fracao 0-1)
    disponibilidade: float
    performance: float
    qualidade: float
    oee: float

    # Diagnostico
    warnings: list[str]


def _ciclos_em_segundos(points: list[ValuePoint], transform: Transform | None) -> list[float]:
    """Aplica o transform (ex.: ms->s) e devolve so valores numericos > 0."""
    out: list[float] = []
    for p in points:
        v = p.value
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            continue
        if transform:
            v = apply_value(v, transform)
        if not isinstance(v, (int, float)) or v <= 0:
            continue
        out.append(float(v))
    return out


def compute_oee(
    points: list[ValuePoint],
    ciclo_ideal_s: float,
    pecas_nao_conformes: int,
    start_ms: int | None,
    end_ms: int | None,
    transform: Transform | None = None,
    outlier_factor: float = 3.0,
    cavidades: int = 1,
) -> OEEResult:
    """outlier_factor: ciclos > ciclo_ideal * factor sao tratados como paradas/anomalias
    e excluidos dos KPIs (informados separadamente). 0 desabilita o filtro.
    cavidades: pecas que saem em cada ciclo."""
    warnings: list[str] = []

    todos = _ciclos_em_segundos(points, transform)
    threshold = ciclo_ideal_s * outlier_factor if (outlier_factor > 0 and ciclo_ideal_s > 0) else 0

    if threshold > 0:
        ciclos = [c for c in todos if c <= threshold]
        outliers = [c for c in todos if c > threshold]
    else:
        ciclos = todos
        outliers = []

    descartados = len(outliers)
    tempo_descartado = sum(outliers)
    pecas_totais = len(ciclos) * cavidades

    if descartados > 0:
        warnings.append(f"{descartados} ciclo(s) de mais de {fmt_dur(threshold)} contaram como parada: "
                        f"{fmt_dur(tempo_descartado)} no total.")

    if pecas_totais == 0:
        return OEEResult(
            ciclo_ideal_s=ciclo_ideal_s,
            pecas_nao_conformes=pecas_nao_conformes,
            janela_inicio_ms=start_ms or 0,
            janela_fim_ms=end_ms or 0,
            outlier_factor=outlier_factor,
            outlier_threshold_s=threshold,
            ciclos=0, cavidades=cavidades,
            pecas_totais=0, pecas_boas=0,
            ciclos_descartados=descartados,
            tempo_descartado_s=tempo_descartado,
            tempo_planejado_s=0, tempo_produzindo_s=0, tempo_parado_s=0,
            ciclo_medio_s=0, ciclo_min_s=0, ciclo_max_s=0,
            disponibilidade=0, performance=0, qualidade=0, oee=0,
            warnings=warnings + ["Nenhum ciclo no período para calcular o OEE."],
        )

    if pecas_nao_conformes > pecas_totais:
        warnings.append(f"O refugo informado ({pecas_nao_conformes}) passa do total de peças ({pecas_totais}): "
                        "a qualidade para em 0%.")
        pecas_nao_conformes = pecas_totais

    pecas_boas = pecas_totais - pecas_nao_conformes
    tempo_produzindo_s = sum(ciclos)

    # Janela planejada: usa start/end se informados; caso contrario, primeiro->ultimo ponto
    if start_ms is not None and end_ms is not None:
        tempo_planejado_s = (end_ms - start_ms) / 1000.0
    elif points:
        tempo_planejado_s = (points[-1].timestamp_ms - points[0].timestamp_ms) / 1000.0
    else:
        tempo_planejado_s = tempo_produzindo_s

    if tempo_planejado_s <= 0:
        tempo_planejado_s = tempo_produzindo_s
        warnings.append("Janela planejada inválida; usando a soma dos ciclos como tempo planejado.")

    if tempo_produzindo_s > tempo_planejado_s:
        warnings.append(f"A soma dos ciclos ({fmt_dur(tempo_produzindo_s)}) passa do período "
                        f"({fmt_dur(tempo_planejado_s)}): a disponibilidade para em 100%.")
        tempo_produzindo_s = tempo_planejado_s

    tempo_parado_s = max(0.0, tempo_planejado_s - tempo_produzindo_s)

    # KPIs
    disponibilidade = tempo_produzindo_s / tempo_planejado_s if tempo_planejado_s > 0 else 0
    if ciclo_ideal_s > 0 and tempo_produzindo_s > 0:
        performance = (ciclo_ideal_s * len(ciclos)) / tempo_produzindo_s
        if performance > 1.0:
            warnings.append(f"A máquina rodou mais rápido que o ciclo ideal informado (a performance daria "
                            f"{fmt_pct(performance * 100)} e para em 100%): confira o ciclo ideal.")
            performance = 1.0
    else:
        performance = 0
        if ciclo_ideal_s <= 0:
            warnings.append("Ciclo ideal não informado — Performance = 0.")

    qualidade = pecas_boas / pecas_totais if pecas_totais > 0 else 0
    oee = disponibilidade * performance * qualidade

    return OEEResult(
        ciclo_ideal_s=ciclo_ideal_s,
        pecas_nao_conformes=pecas_nao_conformes,
        janela_inicio_ms=start_ms or (points[0].timestamp_ms if points else 0),
        janela_fim_ms=end_ms or (points[-1].timestamp_ms if points else 0),
        outlier_factor=outlier_factor,
        outlier_threshold_s=threshold,
        ciclos=len(ciclos),
        cavidades=cavidades,
        pecas_totais=pecas_totais,
        pecas_boas=pecas_boas,
        ciclos_descartados=descartados,
        tempo_descartado_s=tempo_descartado,
        tempo_planejado_s=tempo_planejado_s,
        tempo_produzindo_s=tempo_produzindo_s,
        tempo_parado_s=tempo_parado_s,
        ciclo_medio_s=sum(ciclos) / len(ciclos),
        ciclo_min_s=min(ciclos),
        ciclo_max_s=max(ciclos),
        disponibilidade=disponibilidade,
        performance=performance,
        qualidade=qualidade,
        oee=oee,
        warnings=warnings,
    )


def to_dict(r: OEEResult) -> dict:
    return asdict(r)


# ------------------------------------------------------------- a tela e o PDF
def _periodo(nome: str, inicio: str, fim: str) -> dict:
    if nome != "datas":
        return producao.resolver_periodo(nome)
    if not inicio:
        raise ValueError("Escolha o início do período.")
    p = producao.resolver_periodo(nome, inicio, fim)
    if p["ate_ms"] <= p["ini_ms"]:
        raise ValueError("Confira as datas: o início precisa vir antes do fim e não pode estar no futuro.")
    return p


def _do_mes(p: dict, maquina: str) -> dict:
    maquinas = fonte.maquinas_do_mes(maquina)
    o = producao.oee(p["ini_ms"], p["fim_ms"], int(maquina) if maquina else None)
    return {"maquinas": maquinas, "geral": o["geral"], "por_maquina": o["maquinas"], "avisos": avisos_do_mes(o["maquinas"])}


def avisos_do_mes(maquinas: list[dict]) -> list[str]:
    """O que quem lê os números de `producao.oee` precisa saber sobre eles."""
    com = [m for m in maquinas if m["quantidade"]]
    out = []
    if any(m["performance"] is not None and (m["ciclo_estimado"] or m["vazao_estimada"]) for m in com):
        out.append("* Performance estimada: sem ciclo padrão (injetora) ou vazão nominal (extrusora) no cadastro, a "
                   "referência é o ritmo que a própria máquina sustentou no período.")

    def nomes(condicao) -> str:
        return ", ".join(m["nome"] for m in com if condicao(m))
    for quais, texto in (
        (nomes(lambda m: m["sem_ritmo_nominal"]), "Sem vazão nominal (kg/h) no cadastro, a performance não sai: {}."),
        (nomes(lambda m: m["unidade"] == PC and not m["ideal_s"]),
         "Sem ciclo padrão no cadastro e com poucos ciclos no período para servir de referência, a performance não sai: {}."),
        (nomes(lambda m: m["ideal_s"] and m["performance"] is None),
         "Produção contada com a máquina parada o tempo todo, a performance não sai: {}. Confira as paradas e a contagem."),
        (nomes(lambda m: m["performance"] is not None and m["ideal_s"] > 1.05 * m["produzindo_s"]),
         "A produção contada passa do que cabe no tempo rodando, e a performance foi limitada a 100%: {}. Confira o ciclo "
         "padrão, as cavidades e a contagem."),
        (", ".join(f"{m['nome']} (desde {tempo.fmt(m['desde_ms'], '%d/%m %H:%M')})" for m in com if m["desde_ms"]),
         "O MES só tem dados de parte do período, e o tempo de antes não entra na conta: {}."),
    ):
        if quais:
            out.append(texto.format(quais))
    if com and len(com) < len(maquinas):
        out.append("Máquina sem produção no período aparece na tabela, mas fica fora dos números de cima.")
    return out


async def _da_plataforma(platform: str, p: dict, maquina: str, ciclo_ideal: float, cavidades: int, refugo: int) -> dict:
    """A calculadora, no formato do MES. Sem máquina escolhida, só a lista delas."""
    client, maquinas = await fonte.plataforma(platform, maquina)
    if not maquina:
        return {"maquinas": maquinas, "geral": None, "por_maquina": [], "avisos": []}
    if ciclo_ideal <= 0:
        raise ValueError("Informe o ciclo ideal, em segundos.")
    if not 1 <= cavidades <= 128 or refugo < 0:
        raise ValueError("Confira as cavidades (de 1 a 128) e o refugo (de 0 para cima).")
    variavel = mes_config.get("var_ciclo").strip() or "ciclo"
    pontos = await client.get_values_completos(maquina, variavel, p["ini_ms"], p["ate_ms"])
    r = compute_oee(pontos, ciclo_ideal, refugo, p["ini_ms"], p["ate_ms"], get_transform(platform, variavel), cavidades=cavidades)
    fez = r.pecas_totais > 0
    tempos = {"planejado_s": round(r.tempo_planejado_s), "produzindo_s": round(r.tempo_produzindo_s),
              "parado_s": round(r.tempo_parado_s), "setup_s": None, "planejada_s": 0}
    contas = {"disponibilidade": r.disponibilidade if fez else None, "performance": r.performance if fez else None,
              "qualidade": r.qualidade if fez else None, "oee": r.oee if fez else None,
              "pecas": r.pecas_totais, "kg": 0, "refugo": r.pecas_nao_conformes if fez else 0, "totais": unidades.totais({PC: r.pecas_totais})}
    ideal = ciclo_ideal * r.ciclos
    geral = {**contas, **tempos, "refugo_kg": 0, "maquinas_com_producao": int(fez), "produzindo_com_ritmo_s": tempos["produzindo_s"],
             "ideal_s": round(min(ideal, r.tempo_produzindo_s)), "ideal_sem_limite_s": round(ideal)}
    item = {**contas, **tempos, "id": maquina, "nome": next(m["nome"] for m in maquinas if m["id"] == maquina),
            "quantidade": r.pecas_totais, "unidade": PC, "ciclo_estimado": False, "vazao_estimada": False, "sem_ritmo_nominal": False}
    if fez:
        r.warnings.append(f"Ciclo ideal informado: {_num(ciclo_ideal)} s. A máquina fez {unidades.fmt(r.ciclos, PC, com_sigla=False)} ciclo(s), "
                          f"com {cavidades} peça(s) em cada um e {_num(r.ciclo_medio_s)} s em média (de {_num(r.ciclo_min_s)} a {_num(r.ciclo_max_s)} s).")
    return {"maquinas": maquinas, "geral": geral, "por_maquina": [item], "avisos": r.warnings}


def _num(v: float) -> str:
    return f"{v:.1f}".replace(".", ",")


def _perdas(g: dict) -> list[dict]:
    """Onde foi o tempo planejado: o que virou produção boa (o OEE) e o que se perdeu em cada parte. Soma 100%."""
    d, p, q = g["disponibilidade"], g["performance"], g["qualidade"]
    if d is None or not g["planejado_s"]:
        return []
    setup = (g["setup_s"] or 0) / g["planejado_s"]
    partes = [("Paradas", 1 - d - setup), *([("Setup", setup)] if g["setup_s"] is not None else [])]
    if None in (p, q):                                   # sem ritmo de referência: só até onde a conta vai
        partes = [("Rodando", d), *partes]
    else:
        partes = [("Produção boa", d * p * q), *partes, ("Ritmo abaixo do padrão", d * (1 - p)), ("Refugo", d * p * (1 - q))]
    return [{"nome": nome, "pct": max(0.0, x) * 100, "tempo_s": max(0.0, x) * g["planejado_s"]} for nome, x in partes]


def _apresentar(d: dict, maquina: str, do_mes: bool) -> dict:
    """Os cartões, o resumo e o memorial de cálculo em texto. Sem produção: os cartões sem valor e mais nada."""
    g = d["geral"]
    if g is None:
        return {"cartoes": [], "resumo": [], "perdas": [], "memorial": []}

    def pct(v: float | None) -> str:
        return fmt_pct(None if v is None else v * 100)
    a, p, q = g["disponibilidade"], g["performance"], g["qualidade"]
    fez = g["maquinas_com_producao"] > 0
    rodando, planejado, ideal, sem_limite, ritmo = (fmt_dur(g[k]) for k in (
        "produzindo_s", "planejado_s", "ideal_s", "ideal_sem_limite_s", "produzindo_com_ritmo_s"))
    limite = "" if ideal == sem_limite else ", com o limite de 100%" + (" por máquina" if g["maquinas_com_producao"] > 1 else "")
    estimada = any(m["performance"] is not None and (m["ciclo_estimado"] or m["vazao_estimada"]) for m in d["por_maquina"])
    total = unidades.texto_totais(g["totais"])
    refugos = unidades.totais({PC: g["refugo"], KG: g["refugo_kg"]})
    refugo = unidades.texto_totais(refugos) if refugos else unidades.fmt(0, g["totais"][0]["unidade"] if fez else PC)
    notas = [maquina or f"{g['maquinas_com_producao']} de {len(d['por_maquina'])} máquinas com produção",
             f"rodou {rodando} de {planejado}" if fez else "",
             "" if p is None else f"tempo ideal de {sem_limite} em {ritmo} rodando{limite}", f"{refugo} de refugo" if fez else ""]
    nomes = ["OEE", "Disponibilidade", "Performance *" if estimada else "Performance", "Qualidade"]
    cartoes = [{"nome": n, "valor": v, "nota": t} for n, v, t in zip(nomes, (g["oee"], a, p, q), notas)]
    if not fez:
        return {"cartoes": cartoes, "resumo": [], "perdas": [], "memorial": []}

    resumo = [["Produção", total], ["Refugo", refugo], ["Tempo planejado", planejado], ["Rodando", rodando],
              ["Parado (com o setup)" if do_mes else "Parado", fmt_dur(g["parado_s"])]]
    if g["planejada_s"]:
        resumo.append(["Paradas planejadas (fora da conta)", fmt_dur(g["planejada_s"])])
    boas = unidades.fmt(g["pecas"] - g["refugo"], PC) if g["pecas"] else unidades.fmt(g["kg"] - g["refugo_kg"], KG)
    memorial = [
        ["Tempo planejado", "o período das máquinas com produção, sem as paradas planejadas" if do_mes else "o período", planejado],
        ["Tempo ideal", "peças ÷ cavidades × ciclo padrão (na extrusora, kg ÷ vazão nominal)" if do_mes
         else "ciclos × ciclo ideal", sem_limite if g["ideal_sem_limite_s"] else "—"],
        *([["Tempo ideal com o limite", "até o tempo que cada máquina rodou, para a performance não passar de 100%", ideal]]
          if limite else []),
        ["Disponibilidade", f"tempo rodando ÷ tempo planejado = {rodando} ÷ {planejado}", pct(a)],
        ["Performance", f"tempo ideal{' com o limite' if limite else ''} ÷ tempo rodando"
         + ("" if ritmo == rodando else " das máquinas com ritmo de referência")
         + ("" if p is None else f" = {ideal} ÷ {ritmo}"), pct(p)],
        ["Qualidade", f"boas ÷ total = {boas} ÷ {total}" if len(g["totais"]) == 1
         else "a das peças e a do kg, cada uma com o peso do tempo rodando das suas máquinas", pct(q)],
        ["OEE", f"{pct(a)} × {pct(p)} × {pct(q)}", pct(g["oee"])]]
    return {"cartoes": cartoes, "resumo": resumo, "perdas": _perdas(g), "memorial": memorial}


async def analisar(periodo: str = "7d", maquina: str = "", inicio: str = "", fim: str = "",
                   ciclo_ideal: float = 0, cavidades: int = 1, refugo: int = 0) -> dict:
    """O que a tela e o PDF mostram. `periodo`: os de `producao.resolver_periodo`, ou "datas" com `inicio` e `fim`.
    `maquina`: o id que veio em `maquinas` ("" = todas; sem o MES o cálculo é de uma só). Os três últimos só valem
    sem o MES, que tem o ciclo, as cavidades e o refugo de cada OP."""
    p = await asyncio.to_thread(_periodo, periodo, inicio, fim)
    mes = mes_config.mes_ativo()
    if mes:
        d = await asyncio.to_thread(_do_mes, p, maquina)
    else:
        d = await _da_plataforma(PLATFORMS[0]["id"], p, maquina, ciclo_ideal, cavidades, refugo)
    nome = next((m["nome"] for m in d["maquinas"] if m["id"] == maquina), "")
    return {"fonte": "mes" if mes else "plataforma", "periodo": p, "maquina": nome, **d, **_apresentar(d, nome, mes)}
