"""Moldes: o ciclo projetado contra o real de cada molde em cada injetora, e em qual delas ele rende mais.

A base são os lotes (OP × máquina × dia × turno): já trazem as peças, o refugo e o ciclo típico, e ficam
quando os ciclos brutos saem (`retencao.py`). A conta é leve, e o histórico não se perde.

- Molde do lote: o da OP como ela está hoje (completar a OP leva junto o que ela já tinha produzido); na OP de
  conjunto, o da peça daquela máquina. Vale o que a máquina informou quando a OP não tem molde ou quando ele
  é outro (o código do lote traz o molde).
- Ciclo projetado: o ciclo padrão do molde; sem ele, o da OP ou o do produto.
- Ciclo real: o típico (mediana), porque o primeiro ciclo depois de uma parada vem com a parada dentro.
- Produção: uma OP numa máquina; sem OP, um dia. O tempo dela vai do primeiro ciclo à última peça, enquanto a
  OP estava na máquina, sem o setup, as paradas planejadas e as de mais de 4 h sem motivo (noite, fim de semana).
- Paradas: a parte desse tempo com a máquina parada. Boas por hora: as peças boas por hora desse tempo.
- OP de produto em kg fica de fora: peça e kg não se somam (`unidades.py`).

Na comparação entre injetoras, cada PRODUÇÃO é uma amostra: os ciclos de uma mesma produção se parecem entre
si, e contar um por um daria certeza com uma OP só.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from itertools import combinations
from math import comb, prod, sqrt
from statistics import NormalDist

from app.cadastros import motivos_info
from app.fonte import MaquinaDesconhecida
from app.mes import cadastros, ordens, producao, unidades
from app.mes.db import agora_ms, get_conn
from app.mes.producao import HORA_MS

SEM_MOTIVO_MAX_MS = 4 * HORA_MS
MIN_PRODUCOES, MIN_HORAS = 3, 8     # de cada injetora, para comparar
DIF_MINIMA = 0.02                   # menos que isso, na prática, é igual
ACASO_MAX = 0.05
SEMANA_A_PARTIR_DE = 31             # dias no período: até aqui, o ciclo ao longo do tempo sai por dia

# A tela e o PDF explicam a conta com estas palavras
COMO_LER = [
    ("Ciclo projetado", "o ciclo padrão do cadastro do molde; sem ele, o da OP ou o do produto."),
    ("Ciclo real", "o ciclo típico (mediana) de todas as produções do período. Uma parada no meio não muda esse número."),
    ("Produção", "uma OP na injetora; sem OP, cada dia. O tempo vai do primeiro ciclo à última peça, sem contar o setup, as "
                 "paradas planejadas e as paradas de mais de 4 horas sem motivo."),
    ("Paradas", "a parte desse tempo em que a injetora ficou parada."),
    ("Boas por hora", "peças boas (produzidas menos refugo) por hora desse tempo. Junta o ciclo, as paradas, o refugo e as "
                      "cavidades abertas."),
    ("Em qual injetora rende mais", f"compara as peças boas por hora de cada produção. Só aponta uma injetora com pelo menos "
                                    f"{MIN_PRODUCOES} produções e {MIN_HORAS} horas em cada uma, e quando a diferença "
                                    f"dificilmente é acaso."),
]

_LOTES = f"""
    SELECT l.maquina_id, l.ordem_id, o.numero, o.status, l.dia, l.inicio_ms, l.fim_ms, l.pecas,
           l.refugo, l.ciclos, COALESCE(l.ciclo_tipico_ms, l.ciclo_medio_ms) / 1000 AS ciclo_s,
           m.id AS molde_id, m.codigo, m.descricao, COALESCE(o.cavidades, m.cavidades) AS cavidades,
           COALESCE(m.ciclo_padrao_s, o.ciclo_padrao_s, pr.ciclo_padrao_s) AS projetado_s
    FROM lotes l JOIN maquinas q ON q.id = l.maquina_id
    LEFT JOIN ordens o ON o.id = l.ordem_id
    LEFT JOIN produtos pr ON pr.id = o.produto_id
    LEFT JOIN moldes m ON m.id = COALESCE(CASE
        WHEN o.id IS NULL OR l.codigo LIKE '%.%.%.%.%' THEN NULL
        WHEN EXISTS (SELECT 1 FROM ordem_moldes WHERE ordem_id = o.id)      -- o.molde_id é só o primeiro do conjunto
        THEN (SELECT j.molde_id FROM ordem_moldes j WHERE j.ordem_id = o.id AND j.maquina_id = l.maquina_id)
        ELSE o.molde_id END, l.molde_id)
    WHERE q.ativo = 1 AND q.tipo <> 'extrusora' AND {unidades.sql_tipo("pr", ordem="o")} = 'PC'
      AND l.inicio_ms >= ? AND l.inicio_ms < ?
    ORDER BY l.inicio_ms"""


# ------------------------------------------------------------------- textos
def _num(v: float, casas: int = 1) -> str:
    return f"{v:.{casas}f}".replace(".", ",")


def _seg(v: float) -> str:
    return f"{_num(v, 1 if v >= 1 or round(v, 1) == round(v, 2) else 2)} s"


def _onde(maquina: str) -> str:
    """'na Injetora 01', 'em display_43b': o nome da máquina é livre."""
    return f"na {maquina}" if maquina.lower().startswith(("injetora", "máquina", "maquina")) else f"em {maquina}"


def _lista(itens: list[str]) -> str:
    return " e ".join([", ".join(itens[:-1]), itens[-1]] if len(itens) > 1 else itens)


def nome(m: dict) -> str:
    return m["codigo"] if m["descricao"] in ("", m["codigo"]) else f"{m['codigo']} — {m['descricao']}"


# -------------------------------------------------------------- contas puras
def _mediana(valores: list[tuple[float | None, int]]) -> float | None:
    """Mediana de (valor, peso): cada lote pesa pelos ciclos que tem."""
    com_ciclo = sorted((v, n) for v, n in valores if v and n)
    meio = sum(n for _, n in com_ciclo) / 2
    for v, n in com_ciclo:
        meio -= n
        if meio <= 0:
            return v
    return None


def _acaso(a: list[float], b: list[float]) -> float:
    """A chance de `a` ficar tão acima de `b` só por acaso (Mann-Whitney, uma cauda): em que parte das divisões
    possíveis das mesmas produções em dois grupos o primeiro ficaria ao menos tão à frente. Conta a posição
    de cada uma, não o valor: uma produção fora do comum não decide sozinha."""
    vitorias = sum((x > y) + (x == y) / 2 for x in a for y in b)
    n, m = len(a), len(b)
    if comb(n + m, n) > 5000:                       # com muitas produções, a curva normal dá o mesmo
        return 1 - NormalDist(n * m / 2, sqrt(n * m * (n + m + 1) / 12)).cdf(vitorias - 0.5)
    todas = a + b
    postos = [sum(y < x for y in todas) + sum(y == x for y in todas) / 2 for x in todas]
    grupos = [sum(g) for g in combinations(postos, n)]
    return sum(g >= sum(postos[:n]) - 1e-9 for g in grupos) / len(grupos)


class _Paradas:
    """As paradas de uma máquina, em ordem de início: quanto cada janela tem de parada e quanto sai da conta."""

    def __init__(self) -> None:
        self.inicios: list[int] = []
        self.trechos: list[tuple[int, int, bool]] = []      # início, fim, fora da conta

    def juntar(self, inicio: int, fim: int, fora: bool) -> None:
        self.inicios.append(inicio)
        self.trechos.append((inicio, fim, fora))

    def _a_partir_de(self, ts: int) -> list[tuple[int, int, bool]]:
        return self.trechos[max(0, bisect_right(self.inicios, ts) - 1):]

    def volta(self, ts: int) -> int:
        """Quando a máquina voltou a rodar, se em `ts` estava parada; senão, `ts` mesmo."""
        return next((b for a, b, _ in self._a_partir_de(ts)[:1] if a <= ts < b), ts)

    def em(self, ini: int, fim: int) -> tuple[int, int]:
        """(ms parada, ms fora da conta) entre `ini` e `fim`."""
        soma = [0, 0]
        for a, b, fora in self._a_partir_de(ini):
            if a >= fim:
                break
            soma[fora] += max(0, min(b, fim) - max(a, ini))
        return soma[0], soma[1]


def _medir(lotes: list, execucoes: list[tuple[int, int]], paradas: _Paradas) -> dict:
    """Uma produção: o ciclo típico, as peças e o tempo dela na máquina."""
    ciclo_s = _mediana([(x["ciclo_s"], x["ciclos"]) for x in lotes])
    um_ciclo = int((ciclo_s or 0) * 1000)           # o lote começa no FIM do primeiro ciclo, ou até 15 min antes
    ini, fim = paradas.volta(lotes[0]["inicio_ms"] - um_ciclo), max(x["fim_ms"] for x in lotes)
    na_maquina = [(max(a, ini), min(b, fim)) for a, b in execucoes if a < fim and b > ini]
    tempo = parado = 0
    for a, b in na_maquina or [(max(ini, x["inicio_ms"] - um_ciclo), x["fim_ms"]) for x in lotes]:    # sem OP: os lotes
        p, fora = paradas.em(a, b)
        tempo += b - a - fora
        parado += p
    pecas = sum(x["pecas"] for x in lotes)
    refugo = min(pecas, sum(x["refugo"] for x in lotes))
    return {"ordem": lotes[0]["numero"] or "", "ciclo_s": ciclo_s, "pecas": pecas, "refugo": refugo, "tempo": tempo,
            "parado": parado, "boas_h": (pecas - refugo) / tempo * HORA_MS if tempo else None}


def _arredondar(ciclo_s: float) -> float:
    """O ciclo como a tela mostra; a diferença sai do número que aparece."""
    return round(ciclo_s, 1 if ciclo_s >= 10 else 2)


def _linha(maquina: dict, projetado: float | None, producoes: list[dict], lotes: list, por_semana: bool) -> dict:
    """O molde numa injetora."""
    real = _mediana([(x["ciclo_s"], x["ciclos"]) for x in lotes])
    real = _arredondar(real) if real else None
    dif = round(real - projetado, 2) if real and projetado else None
    pecas, refugo, tempo, parado = (sum(p[k] for p in producoes) for k in ("pecas", "refugo", "tempo", "parado"))
    horas, boas = tempo / HORA_MS, pecas - refugo
    quando: dict[str, list] = defaultdict(list)
    for x in lotes:
        d = date.fromisoformat(x["dia"])
        quando[(d - timedelta(days=d.weekday()) if por_semana else d).isoformat()].append((x["ciclo_s"], x["ciclos"]))
    n = len(producoes)
    pouco = "" if n >= MIN_PRODUCOES and horas >= MIN_HORAS and boas else (
        f"{n} {'produção' if n == 1 else 'produções'}" + (f" em {_num(horas)} h" if n >= MIN_PRODUCOES else ""))
    return {
        "maquina_id": maquina["id"], "maquina": maquina["nome"], "ciclo_real_s": real, "dif_s": dif,
        "dif_pct": round(dif / projetado * 100, 1) if dif is not None else None,
        "producoes": n, "ordens": [p["ordem"] for p in producoes if p["ordem"]], "horas": round(horas, 1),
        "horas_paradas": round(parado / HORA_MS, 1), "pecas": pecas, "boas": boas, "refugo": refugo,
        "parado_pct": round(parado / tempo * 100, 1) if tempo else None,
        "refugo_pct": round(refugo / pecas * 100, 1) if pecas else None,
        "boas_h": round(boas / horas, 1) if tempo else None, "ultima_ms": max(x["fim_ms"] for x in lotes),
        "pouco_historico": pouco,
        "evolucao": [[d, _arredondar(c)] for d in sorted(quando) if (c := _mediana(quando[d]))],
        "_amostras": producoes,
        "_cavidades": sum((x["cavidades"] or 1) * x["pecas"] for x in lotes) / pecas if pecas else 1,
    }


# --------------------------------------------------------------- comparação
def _motivos(a: dict, b: dict) -> str:
    """Por que `a` rende mais que `b`. O que rende se multiplica: ciclo × paradas × refugo × cavidades; o que
    sobra são os ciclos demorados que não chegam a contar como parada."""
    fatores = {
        "ciclo": b["ciclo_real_s"] / a["ciclo_real_s"] if a["ciclo_real_s"] and b["ciclo_real_s"] else 1,
        "paradas": (100 - a["parado_pct"]) / max(0.1, 100 - b["parado_pct"]),
        "refugo": (100 - a["refugo_pct"]) / max(0.1, 100 - b["refugo_pct"]),
        "cavidades": a["_cavidades"] / b["_cavidades"],
    }
    fatores["demorados"] = a["boas_h"] / b["boas_h"] / prod(fatores.values())

    def texto(k: str, melhor: bool) -> str:
        mais = "menos" if melhor else "mais"
        if k == "ciclo":
            return f"ciclo {_seg(abs(a['ciclo_real_s'] - b['ciclo_real_s']))} mais {'curto' if melhor else 'longo'}"
        if k in ("paradas", "refugo"):
            campo = "parado_pct" if k == "paradas" else "refugo_pct"
            return f"{mais} {k} ({_num(a[campo])}% contra {_num(b[campo])}%)"
        if k == "cavidades":
            return f"{'mais' if melhor else 'menos'} cavidades abertas"
        return f"{mais} ciclos demorados"

    pesa = {k: abs(f - 1) >= (0.03 if k == "demorados" else 0.005) for k, f in fatores.items()}
    favor = [texto(k, True) for k, f in fatores.items() if pesa[k] and f > 1]
    contra = [texto(k, False) for k, f in fatores.items() if pesa[k] and f < 1]
    return (": " + _lista(favor) if favor else "") + (", mesmo com " + _lista(contra) if contra else "")


def _comparar(linhas: list[dict]) -> dict:
    """Em qual injetora o molde rende mais. `linhas`: as dele em todas as injetoras."""
    return {**_veredito(linhas), "barras": [{k: x[k] for k in ("maquina_id", "maquina", "boas_h", "pouco_historico")}
                                            for x in linhas]}


def _veredito(linhas: list[dict]) -> dict:
    if len(linhas) == 1:
        return {"situacao": "uma", "titulo": "Uma injetora só", "confianca": "",
                "texto": f"Neste período o molde só rodou {_onde(linhas[0]['maquina'])}. A comparação aparece quando "
                         f"ele rodar também em outra."}
    aptas = sorted((x for x in linhas if not x["pouco_historico"]), key=lambda x: -x["boas_h"])
    if len(aptas) < 2:
        return {"situacao": "pouco", "titulo": "Ainda não dá para comparar", "confianca": "",
                "texto": f"São precisas pelo menos {MIN_PRODUCOES} produções e {MIN_HORAS} horas do molde em cada uma "
                         f"de duas injetoras."}

    def boas(x):
        return [p["boas_h"] for p in x["_amostras"] if p["boas_h"] is not None]

    def rapidez(x):
        return [-p["ciclo_s"] for p in x["_amostras"] if p["ciclo_s"]]

    melhor, *outras = aptas
    chances = {x["maquina_id"]: _acaso(boas(melhor), boas(x)) for x in outras}
    iguais = [x for x in outras if melhor["boas_h"] / x["boas_h"] - 1 < DIF_MINIMA or chances[x["maquina_id"]] > ACASO_MAX]
    comparadas = sum(x["producoes"] for x in aptas)
    if not iguais:
        vice = outras[0]
        ganho = round((melhor["boas_h"] / vice["boas_h"] - 1) * 100)
        return {"situacao": "melhor", "melhor_id": melhor["maquina_id"], "titulo": melhor["maquina"],
                "texto": f"Faz {ganho}% mais peças boas por hora do que {_onde(vice['maquina'])}{_motivos(melhor, vice)}.",
                "confianca": f"Confiança {'alta' if max(chances.values()) <= 0.01 else 'média'}: "
                             f"{comparadas} produções comparadas."}
    juntas = [melhor, *iguais]
    perto = melhor["boas_h"] / iguais[-1]["boas_h"] - 1 < DIF_MINIMA
    texto = f"{_lista([x['maquina'] for x in juntas])} rendem parecido: " + (
        f"menos de {DIF_MINIMA:.0%} de diferença." if perto else
        "a diferença ainda pode ser acaso das paradas e do refugo de cada produção.")
    rapida, seguinte = sorted(juntas, key=lambda x: x["ciclo_real_s"] or float("inf"))[:2]
    if (seguinte["ciclo_real_s"] and seguinte["ciclo_real_s"] / rapida["ciclo_real_s"] - 1 >= DIF_MINIMA
            and _acaso(rapidez(rapida), rapidez(seguinte)) <= ACASO_MAX):
        texto += (f" O ciclo já mostra diferença: {_onde(rapida['maquina'])} ele é "
                  f"{_seg(seguinte['ciclo_real_s'] - rapida['ciclo_real_s'])} mais curto do que "
                  f"{_onde(seguinte['maquina'])}.")
    return {"situacao": "igual", "titulo": "Sem diferença clara", "texto": texto,
            "confianca": f"{comparadas} produções comparadas."}


# ------------------------------------------------------------------ consulta
def analisar(periodo: str = "90d", molde: str = "", maquina: str = "", janela: dict | None = None) -> dict:
    """O que a tela, o PDF, o CSV e a IA mostram. `molde` e `maquina`: o id ("" = todos); `janela`: o período já
    resolvido, com datas livres (IA). A comparação entre injetoras é sempre de todas, mesmo com uma escolhida."""
    p = janela or producao.resolver_periodo(periodo)
    ini, ate = p["ini_ms"], min(p["fim_ms"], agora_ms())
    injetoras = {str(m["id"]): m for m in cadastros.listar_maquinas(so_ativas=True) if m["tipo"] != "extrusora"}
    if maquina and maquina not in injetoras:
        raise MaquinaDesconhecida("Injetora não encontrada no MES.")
    escolhido = cadastros.obter_molde(int(molde)) if molde.isdigit() else None
    if molde and not escolhido:
        raise ValueError("Molde não encontrado.")
    legenda = motivos_info()
    with get_conn() as c:
        lotes = c.execute(_LOTES, (ini, ate)).fetchall()
        execucoes: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
        for e in c.execute("SELECT ordem_id, maquina_id, inicio_ms, COALESCE(fim_ms, ?) FROM ordem_execucoes "
                           "WHERE inicio_ms < ? AND COALESCE(fim_ms, ?) > ?", (ate, ate, ate, ini)):
            execucoes[e[0], e[1]].append((e[2], e[3]))
        paradas: dict[int, _Paradas] = defaultdict(_Paradas)
        for r in reversed(producao._paradas_no_periodo(c, ini, ate)):
            classe = producao.descrever_motivo(r["motivo_codigo"], legenda)["classe"]
            f = r["fim_ms"] if r["fim_ms"] is not None else ate
            if classe != "producao":
                paradas[r["maquina_id"]].juntar(r["inicio_ms"], f, classe != "parada" or (
                    r["motivo_codigo"] is None and f - r["inicio_ms"] > SEM_MOTIVO_MAX_MS))

    # molde -> injetora -> produção (a OP; sem OP, o dia) -> lotes
    arvore: dict[int, dict[int, dict]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    ficha: dict[int, dict] = {}
    sem_molde = {"ordens": {}, "encerradas": False, "sem_op": 0}
    for x in lotes:
        if x["molde_id"] is None:
            if x["pecas"] and maquina in ("", str(x["maquina_id"])) and not molde:
                if x["numero"]:
                    sem_molde["ordens"][x["numero"]] = True
                    sem_molde["encerradas"] |= x["status"] not in ordens.ABERTAS
                else:
                    sem_molde["sem_op"] += x["pecas"]
            continue
        arvore[x["molde_id"]][x["maquina_id"]][x["ordem_id"] or x["dia"]].append(x)
        ficha[x["molde_id"]] = {"id": x["molde_id"], "codigo": x["codigo"], "descricao": x["descricao"] or "",
                                "ciclo_projetado_s": x["projetado_s"]}          # sem ciclo no molde: o da OP mais recente
    por_semana = ate - ini > SEMANA_A_PARTIR_DE * 24 * HORA_MS
    moldes = []
    for f in sorted(ficha.values(), key=lambda f: f["codigo"].lower()):
        if (escolhido and f["id"] != escolhido["id"]) or (maquina and int(maquina) not in arvore[f["id"]]):
            continue
        linhas = []
        for mid, por_producao in arvore[f["id"]].items():
            producoes = [_medir(ls, execucoes[ls[0]["ordem_id"], mid], paradas[mid]) for ls in por_producao.values()]
            linhas.append(_linha(injetoras[str(mid)], f["ciclo_projetado_s"], producoes,
                                 [x for ls in por_producao.values() for x in ls], por_semana))
        linhas.sort(key=lambda x: (bool(x["pouco_historico"]), -(x["boas_h"] or 0)))
        comparacao = _comparar(linhas)
        for x in linhas:
            del x["_amostras"], x["_cavidades"]
        moldes.append({**f, "nome": nome(f), "comparacao": comparacao,
                       "linhas": [x for x in linhas if maquina in ("", str(x["maquina_id"]))]})
    opcoes = {f["id"]: nome(f) for f in ficha.values()}
    if escolhido:
        opcoes.setdefault(escolhido["id"], nome(escolhido))
    return {
        "periodo": p, "por_semana": por_semana, "moldes": moldes,
        "molde": nome(escolhido) if escolhido else "", "maquina": injetoras[maquina]["nome"] if maquina else "",
        "filtros": {"moldes": [{"id": k, "nome": v} for k, v in sorted(opcoes.items(), key=lambda kv: kv[1].lower())],
                    "maquinas": [{"id": m["id"], "nome": m["nome"]} for m in injetoras.values()]},
        "sem_molde": {**sem_molde, "ordens": list(sem_molde["ordens"])},
    }


def para_csv(d: dict) -> str:
    """A tabela da tela, uma linha por molde e injetora."""
    import csv
    import io
    from app.mes import tempo

    def br(v) -> str:
        return "" if v is None else str(v).replace(".", ",")

    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["molde", "descricao", "injetora", "ciclo_projetado_s", "ciclo_real_s", "diferenca_s", "diferenca_pct",
                "producoes", "horas", "paradas_pct", "pecas", "refugo", "refugo_pct", "boas_por_hora",
                "ultima_producao", "ordens"])
    for m in d["moldes"]:
        for x in m["linhas"]:
            w.writerow([m["codigo"], m["descricao"], x["maquina"], br(m["ciclo_projetado_s"]), br(x["ciclo_real_s"]),
                        br(x["dif_s"]), br(x["dif_pct"]), x["producoes"], br(x["horas"]), br(x["parado_pct"]), x["pecas"],
                        x["refugo"], br(x["refugo_pct"]), br(x["boas_h"]), tempo.fmt(x["ultima_ms"]),
                        ", ".join(x["ordens"])])
    return buf.getvalue()
