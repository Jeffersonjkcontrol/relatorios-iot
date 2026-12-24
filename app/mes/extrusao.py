"""Extrusoras: kg pela rotação do motor (docs/PLANO_EXTRUSAO.md, Fase 2).

    kg = k × rotações ÷ 60        k = vazão específica, em kg/h por rpm do motor

O k é o do produto da OP naquela extrusora; sem ele, o padrão da extrusora; sem
nenhum, as rotações ficam gravadas com kg = 0 e o "aplicar desde…" do cadastro do
k recalcula. Recalibrar vale dali em diante: cada linha guarda o k que usou
(`contagens.fator`).

De onde sai o kg (`maquinas.extr_fonte`):

- rpm: as leituras do inversor ficam em `extrusao_leituras`. Entre duas leituras
  seguidas — as duas na rotação mínima ou acima, a até 90 s uma da outra — a
  rotação é integrada (trapézio) e repartida numa grade de 1 minuto: cada minuto
  com produção vira uma linha em `contagens` (ts_ms = fim do minuto, ref_ms =
  meio, como OP e lote decidem). Lacuna maior não soma kg. Os minutos que uma
  passada toca são recalculados das leituras gravadas: reprocessar não muda nada.
- rotacoes: totalizador do gateway. O delta entre leituras é a produção, como no
  totalizador de peças das injetoras, mas sem "zerar na troca de OP" (as OPs se
  separam pelos cartões) e com o teto do salto pela rpm máxima. A rpm continua
  vindo, para o status e as paradas.

Paradas: a rpm vira uma série 0/1 com histerese — parada quando fica
`extr_parada_min_s` abaixo da rotação mínima (início na primeira leitura
abaixo); fim quando volta e fica 30 s acima. Entre duas leituras vale a última:
uma lacuna depois de leituras abaixo da mínima conta como parada. A série entra
no tratamento de paradas das injetoras, sem o desconto do alerta (o instante já
é o real). Abaixo da nominal e acima da mínima não é parada: é performance.

Rosca em vazio (com `extr_carga_min`): na rotação mínima ou acima, mas com a
corrente do motor abaixo da carga mínima — falta de material. Não soma kg e,
passado o tempo de parada, é parada. A corrente vale até 90 s depois de lida;
sem corrente, a leitura conta como com carga.

Cartões (OP, motivo, operador, qualidade), execuções, lotes e webhooks são os
mesmos das injetoras. Pesagens, aplicação do k e histórico: extrusao_calibracao.py.
"""
from __future__ import annotations

import bisect
import sqlite3
from dataclasses import dataclass

from app.mes import cadastros, eventos, ordens, processo, tempo, unidades
from app.mes.db import agora_ms, get_conn
from app.mes.ingestao import (JANELA_EVENTO_MS, PAPEIS_DE_SINAL, Opcoes, Ponto, Resumo, _gravar_sinais,
                              _ingerir_paradas, _ingerir_refugos, _numero, _ordenados, _Ops,
                              associar_apontamentos, instante_de_atribuicao)
from app.mes.lotes import FIM_DOS_TEMPOS, Atribuidor

MINUTO_MS = 60_000
LACUNA_MS = 90_000                 # entre duas leituras de rpm; mais que isso = sem dados, não soma kg
RETORNO_MS = 30_000                # a parada acaba quando a rpm volta e fica 30 s acima da mínima
SEM_DADOS_MS = 3 * MINUTO_MS       # status: sem leitura de rpm há mais que isso
FOLGA_PARADAS_MS = 15 * MINUTO_MS  # a histerese é refeita desde (1ª leitura da passada − tempo mínimo − folga)
RPM_MIN_PADRAO = 50.0
PARADA_MIN_S_PADRAO = 120
RPM_MAX_PADRAO = 6000.0            # teto do salto do totalizador quando a máquina não tem o seu
TIPOS = ("injetora", "extrusora")
FONTES = ("rpm", "rotacoes")
# Papéis coletados de uma extrusora (os de injeção — ciclo, contador, alerta... — não existem nela)
PAPEIS = ("rpm", "rotacoes", "corrente", "op", "motivo", "funcionario", "qualidade", "refugo")
# Lista sugerida de códigos de parada da extrusão (Configurações → Códigos de parada): nome e tipo
MOTIVOS_SUGERIDOS = (
    ("Troca de tela (filtro)", "setup"), ("Troca de matriz", "setup"), ("Troca de cor / material", "setup"),
    ("Purga / limpeza da rosca", "setup"), ("Aquecimento (partida a frio)", "setup"),
    ("Setup de partida (ajuste do processo)", "setup"), ("Falta de material", "parada"),
    ("Quebra do produto / balão", "parada"), ("Puxador / bobinador", "parada"),
    ("Resfriamento / calibrador", "parada"), ("Manutenção mecânica", "parada"), ("Manutenção elétrica", "parada"),
    ("Falta de energia", "parada"), ("Sem programação", "planejada"), ("Refeição / troca de turno", "planejada"),
)


def eh_extrusora(maquina) -> bool:
    return bool(maquina) and dict(maquina).get("tipo") == "extrusora"


def papeis(maquina) -> tuple[str, ...]:
    """O que coletar desta extrusora: a rpm sempre; o totalizador só se ele é a fonte do kg;
    a corrente do motor só se há carga mínima (para saber quando a rosca gira em vazio)."""
    m = dict(maquina)
    return tuple(p for p in PAPEIS if (p != "rotacoes" or m.get("extr_fonte") == "rotacoes")
                 and (p != "corrente" or m.get("extr_carga_min") is not None))


@dataclass(frozen=True)
class Parametros:
    fonte: str
    rpm_min: float
    parada_ms: int
    rpm_max: float
    reducao: float | None
    carga_min: float | None = None       # corrente (A) abaixo da qual a rosca gira em vazio


def parametros(maquina) -> Parametros:
    m = dict(maquina)
    rpm_min = m.get("extr_rpm_min")
    return Parametros(
        fonte=m.get("extr_fonte") if m.get("extr_fonte") in FONTES else "rpm",
        rpm_min=float(rpm_min) if rpm_min is not None else RPM_MIN_PADRAO,
        parada_ms=max(1, int(m.get("extr_parada_min_s") or PARADA_MIN_S_PADRAO)) * 1000,
        rpm_max=float(m.get("extr_rpm_max") or RPM_MAX_PADRAO),
        reducao=float(m["extr_reducao"]) if m.get("extr_reducao") else None,
        carga_min=float(m["extr_carga_min"]) if m.get("extr_carga_min") is not None else None,
    )


def kg_de(fator: float | None, rotacoes: float | None) -> float:
    """kg = k × rotações ÷ 60 (sem k, zero: as rotações ficam para recalcular depois)."""
    if not fator or not rotacoes or rotacoes <= 0:
        return 0
    return round(fator * rotacoes / 60, 6)


# ------------------------------------------------------------------- vazões
_SQL_VAZAO = ("SELECT id, produto_id, k, rpm_nominal, vazao_nominal_kg_h FROM extrusao_vazoes "
              "WHERE maquina_id = ? AND (produto_id = ? OR produto_id IS NULL) "
              "ORDER BY produto_id IS NULL LIMIT 1")


def vazao(c: sqlite3.Connection, maquina_id: int, produto_id: int | None) -> dict | None:
    """A vazão que vale: a do produto nesta extrusora; senão, o padrão da extrusora."""
    row = c.execute(_SQL_VAZAO, (maquina_id, produto_id)).fetchone()
    return dict(row) if row else None


class Fatores:
    """Vazão vigente para cada OP numa extrusora, com cache (uma passada, um recálculo)."""

    def __init__(self, c: sqlite3.Connection, maquina_id: int):
        self.c, self.mid = c, maquina_id
        self._produto: dict[int, int | None] = {}
        self._vazao: dict[int | None, dict | None] = {}

    def produto(self, ordem_id: int | None) -> int | None:
        if ordem_id is None:
            return None
        if ordem_id not in self._produto:
            row = self.c.execute("SELECT produto_id FROM ordens WHERE id = ?", (ordem_id,)).fetchone()
            self._produto[ordem_id] = row["produto_id"] if row else None
        return self._produto[ordem_id]

    def vazao(self, ordem_id: int | None) -> dict | None:
        produto = self.produto(ordem_id)
        if produto not in self._vazao:
            self._vazao[produto] = vazao(self.c, self.mid, produto)
        return self._vazao[produto]

    def k(self, ordem_id: int | None) -> float | None:
        v = self.vazao(ordem_id)
        return v["k"] if v else None


# ------------------------------------------------------------- leituras de rpm
def gravar_leituras(c: sqlite3.Connection, maquina_id: int, pontos: list[Ponto]) -> int:
    linhas = [(maquina_id, p.ts_ms, v) for p in pontos if (v := _numero(p.valor)) is not None]
    antes = c.total_changes
    c.executemany(
        "INSERT INTO extrusao_leituras (maquina_id, ts_ms, rpm) VALUES (?, ?, ?) "
        "ON CONFLICT (maquina_id, ts_ms) DO UPDATE SET rpm = excluded.rpm WHERE rpm IS NULL", linhas)
    return c.total_changes - antes


def gravar_corrente(c: sqlite3.Connection, maquina_id: int, pontos: list[Ponto]) -> int:
    """Corrente do motor (A), na mesma linha da rpm do mesmo instante (o firmware publica juntas)."""
    linhas = [(maquina_id, p.ts_ms, v) for p in pontos if (v := _numero(p.valor)) is not None]
    antes = c.total_changes
    c.executemany(
        "INSERT INTO extrusao_leituras (maquina_id, ts_ms, corrente) VALUES (?, ?, ?) "
        "ON CONFLICT (maquina_id, ts_ms) DO UPDATE SET corrente = excluded.corrente WHERE corrente IS NULL", linhas)
    return c.total_changes - antes


def _leituras(c: sqlite3.Connection, maquina_id: int, ini_ms: int, fim_ms: int) -> list[tuple[int, float]]:
    return [(r[0], r[1]) for r in c.execute(
        "SELECT ts_ms, rpm FROM extrusao_leituras WHERE maquina_id = ? AND ts_ms >= ? AND ts_ms <= ? "
        "AND rpm IS NOT NULL ORDER BY ts_ms", (maquina_id, ini_ms, fim_ms))]


def em_vazio(rpm: float | None, corrente: float | None, corrente_ms: int | None, ts_ms: int,
             par: Parametros) -> bool:
    """A rosca gira (rotação mínima ou acima) com o motor sem carga: falta de material."""
    return (par.carga_min is not None and rpm is not None and corrente is not None and corrente_ms is not None
            and ts_ms - corrente_ms <= LACUNA_MS and rpm >= par.rpm_min and corrente < par.carga_min)


def _leituras_com_vazio(c: sqlite3.Connection, maquina_id: int, ini_ms: int, fim_ms: int,
                        par: Parametros) -> list[tuple[int, float, bool]]:
    """[(instante, rpm, em vazio)] — a corrente lida vale até 90 s (amostra e retém)."""
    out: list[tuple[int, float, bool]] = []
    corrente = corrente_ms = None
    for ts, rpm, corr in c.execute(
            "SELECT ts_ms, rpm, corrente FROM extrusao_leituras WHERE maquina_id = ? AND ts_ms >= ? "
            "AND ts_ms <= ? ORDER BY ts_ms", (maquina_id, ini_ms - LACUNA_MS, fim_ms)):
        if corr is not None:
            corrente, corrente_ms = corr, ts
        if rpm is None or ts < ini_ms:
            continue
        out.append((ts, rpm, em_vazio(rpm, corrente, corrente_ms, ts, par)))
    return out


def leituras_efetivas(c: sqlite3.Connection, maquina_id: int, ini_ms: int, fim_ms: int,
                      par: Parametros) -> list[tuple[int, float]]:
    """As leituras de rpm que valem para kg e paradas: em vazio contam como rotação zero."""
    if par.carga_min is None:
        return _leituras(c, maquina_id, ini_ms, fim_ms)
    return [(ts, 0.0 if vazio else rpm) for ts, rpm, vazio in _leituras_com_vazio(c, maquina_id, ini_ms, fim_ms, par)]


def trechos_vazio(c: sqlite3.Connection, maquina_id: int, ini_ms: int, fim_ms: int,
                  par: Parametros) -> list[tuple[int, int]]:
    """Intervalos [a, b) em que a rosca girou em vazio (cada leitura vale até a próxima, por até 90 s)."""
    if par.carga_min is None:
        return []
    leit = _leituras_com_vazio(c, maquina_id, ini_ms - LACUNA_MS, fim_ms + LACUNA_MS, par)
    out: list[tuple[int, int]] = []
    for i, (ts, _rpm, vazio) in enumerate(leit):
        if not vazio:
            continue
        b = min(leit[i + 1][0] if i + 1 < len(leit) else ts + LACUNA_MS, ts + LACUNA_MS)
        if out and out[-1][1] >= ts:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((ts, b))
    return out


def fracao_em(trechos: list[tuple[int, int]], ini_ms: int, fim_ms: int) -> float:
    """Fração de [ini, fim) coberta pelos trechos (ordenados, sem sobreposição)."""
    if fim_ms <= ini_ms or not trechos:
        return 0.0
    i = bisect.bisect_right([b for _a, b in trechos], ini_ms)
    soma = 0
    while i < len(trechos) and trechos[i][0] < fim_ms:
        soma += max(0, min(fim_ms, trechos[i][1]) - max(ini_ms, trechos[i][0]))
        i += 1
    return min(1.0, soma / (fim_ms - ini_ms))


def integrar(leituras: list[tuple[int, float]], rpm_min: float,
             lacuna_ms: int = LACUNA_MS) -> dict[int, tuple[float, float]]:
    """{início do minuto: (rotações, segundos produzindo)}.

    A rpm é linear entre duas leituras seguidas; o trecho só conta se as duas estão
    na rotação mínima ou acima e a até `lacuna_ms` uma da outra. Cada trecho é
    cortado nas viradas de minuto (a integral exata da reta em cada pedaço)."""
    soma: dict[int, list[float]] = {}
    for (ta, va), (tb, vb) in zip(leituras, leituras[1:]):
        dt = tb - ta
        if dt <= 0 or dt > lacuna_ms or va < rpm_min or vb < rpm_min:
            continue
        t = ta
        while t < tb:
            m0 = t - t % MINUTO_MS
            t1 = min(tb, m0 + MINUTO_MS)
            v0 = va + (vb - va) * (t - ta) / dt
            v1 = va + (vb - va) * (t1 - ta) / dt
            acc = soma.setdefault(m0, [0.0, 0.0])
            acc[0] += (v0 + v1) / 2 * (t1 - t) / MINUTO_MS      # rpm × minutos = rotações
            acc[1] += (t1 - t) / 1000
            t = t1
    return {m: (round(r, 6), round(s, 3)) for m, (r, s) in soma.items()}


def _tocar(atrib: Atribuidor, linha) -> None:
    """A linha mudou de lote/OP ou de quantidade: os totais de antes também se refazem."""
    if linha["lote_id"]:
        atrib.lotes_tocados.add(linha["lote_id"])
    if linha["ordem_id"]:
        atrib.ordens_tocadas.add(linha["ordem_id"])


def _recalcular_minutos(c: sqlite3.Connection, maquina_id: int, primeira_ms: int, ultima_ms: int,
                        par: Parametros, atrib: Atribuidor, fatores: Fatores, resumo: Resumo) -> None:
    """Refaz, das leituras gravadas, os minutos que as leituras [primeira, última] tocam."""
    m_ini = (primeira_ms - LACUNA_MS) // MINUTO_MS * MINUTO_MS
    m_fim = (ultima_ms + LACUNA_MS) // MINUTO_MS * MINUTO_MS
    calc = integrar(leituras_efetivas(c, maquina_id, m_ini - LACUNA_MS, m_fim + MINUTO_MS + LACUNA_MS, par),
                    par.rpm_min)
    existentes = {r["ts_ms"]: r for r in c.execute(
        "SELECT id, ts_ms, ordem_id, lote_id, rotacoes, segundos, fator, pecas FROM contagens "
        "WHERE maquina_id = ? AND ts_ms > ? AND ts_ms <= ? AND contador IS NULL",
        (maquina_id, m_ini, m_fim + MINUTO_MS))}
    for m in range(m_ini, m_fim + 1, MINUTO_MS):
        ts, ref = m + MINUTO_MS, m + MINUTO_MS // 2
        rot, seg = calc.get(m, (0.0, 0.0))
        ex = existentes.get(ts)
        if rot <= 0:
            if ex is not None and (ex["rotacoes"] or ex["pecas"]):
                c.execute("UPDATE contagens SET rotacoes = 0, segundos = 0, rpm_media = NULL, pecas = 0, "
                          "lote_id = NULL WHERE id = ?", (ex["id"],))
                _tocar(atrib, ex)
                resumo.kg -= ex["pecas"] or 0
            continue
        ordem_id = atrib.ordem_em(ref)
        if ex is not None and ex["ordem_id"] == ordem_id and ex["fator"] is not None:
            fator = ex["fator"]            # o minuto já gravado guarda o k de quando foi feito
        else:
            fator = fatores.k(ordem_id)
        kg = kg_de(fator, rot)
        lote_id = atrib.lote_para(ref, ordem_id, None) if kg > 0 else None
        rpm_media = round(rot * 60 / seg, 3) if seg else None
        if ex is None:
            c.execute(
                "INSERT INTO contagens (maquina_id, ts_ms, ref_ms, contador, pecas, ordem_id, lote_id, rotacoes, "
                "rpm_media, segundos, fator) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
                (maquina_id, ts, ref, kg, ordem_id, lote_id, rot, rpm_media, seg, fator))
            resumo.contagens += 1
            resumo.kg += kg
        elif (ex["ordem_id"], ex["lote_id"], ex["rotacoes"], ex["segundos"], ex["fator"], ex["pecas"]) != \
                (ordem_id, lote_id, rot, seg, fator, kg):
            c.execute("UPDATE contagens SET ref_ms = ?, pecas = ?, ordem_id = ?, lote_id = ?, rotacoes = ?, "
                      "rpm_media = ?, segundos = ?, fator = ? WHERE id = ?",
                      (ref, kg, ordem_id, lote_id, rot, rpm_media, seg, fator, ex["id"]))
            _tocar(atrib, ex)
            resumo.kg += kg - (ex["pecas"] or 0)


# --------------------------------------------------------- totalizador de rotações
def delta_rotacoes(anterior: float | None, atual: float, intervalo_s: float,
                   rpm_max: float) -> tuple[float, int]:
    """(rotações, anomalia) entre duas leituras do totalizador — como `calcular_delta`,
    sem o "zerou na troca de OP". anomalia: 0 = normal, 1 = totalizador reiniciou
    (o gateway religou sem guardar), 2 = salto impossível descartado."""
    if anterior is None:
        return 0.0, 0                     # primeira leitura: só estabelece a base
    teto = max(1.0, intervalo_s) * rpm_max / 60
    delta = atual - anterior
    if delta < 0:
        return (float(atual), 1) if atual <= teto else (0.0, 2)
    if delta > teto:
        return 0.0, 2
    return float(delta), 0


def _ingerir_totalizador(c: sqlite3.Connection, maquina, pontos: list[Ponto], par: Parametros,
                         atrib: Atribuidor, fatores: Fatores, resumo: Resumo, so_base: bool = False) -> None:
    mid = maquina["id"]
    ult = c.execute("SELECT ts_ms, contador FROM contagens WHERE maquina_id = ? AND contador IS NOT NULL "
                    "ORDER BY ts_ms DESC LIMIT 1", (mid,)).fetchone()
    ts_ant, val_ant = (ult["ts_ms"], ult["contador"]) if ult else (None, None)
    # rosca em vazio: a parte do salto do totalizador que girou sem material não é produção
    vazio = trechos_vazio(c, mid, min(p.ts_ms for p in pontos) - LACUNA_MS if ts_ant is None else ts_ant,
                          max(p.ts_ms for p in pontos), par) if pontos and par.carga_min is not None else []
    for p in pontos:
        valor = _numero(p.valor)
        if valor is None or valor < 0:
            continue
        if ts_ant is not None and p.ts_ms <= ts_ant:
            continue                       # já ingerido: a série é só-acréscimo
        intervalo_s = (p.ts_ms - ts_ant) / 1000 if ts_ant is not None else 0
        rot, anomalia = (0.0, 0) if so_base else delta_rotacoes(val_ant, valor, intervalo_s, par.rpm_max)
        if rot > 0 and vazio:
            rot *= 1 - fracao_em(vazio, ts_ant, p.ts_ms)
        ref = instante_de_atribuicao(ts_ant, p.ts_ms)
        ordem_id = atrib.ordem_em(ref)
        fator = fatores.k(ordem_id) if rot > 0 else None
        kg = kg_de(fator, rot)
        lote_id = atrib.lote_para(ref, ordem_id, None) if kg > 0 else None
        seg = round(intervalo_s, 3) if ts_ant is not None else None
        c.execute(
            "INSERT INTO contagens (maquina_id, ts_ms, ref_ms, contador, pecas, anomalia, ordem_id, lote_id, "
            "rotacoes, rpm_media, segundos, fator) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (mid, p.ts_ms, ref, valor, kg, anomalia, ordem_id, lote_id, round(rot, 6),
             round(rot * 60 / seg, 3) if seg else None, seg, fator))
        resumo.contagens += 1
        resumo.kg += kg
        resumo.reinicios_contador += anomalia == 1
        resumo.saltos_descartados += anomalia == 2
        ts_ant, val_ant = p.ts_ms, valor


# ------------------------------------------------------------------- paradas
def transicoes(leituras: list[tuple[int, float]], rpm_min: float, parada_ms: int, estado: bool | None,
               retorno_ms: int = RETORNO_MS) -> list[tuple[int, int]]:
    """Série 0/1 das leituras de rpm, com histerese: [(instante, 1 = parou | 0 = voltou)].

    `estado` é o último já gravado (True = parada aberta, False = produzindo, None =
    sem histórico). A parada começa na primeira leitura abaixo da mínima e vale se a
    rpm fica abaixo por `parada_ms`; acaba na primeira leitura de volta, se fica
    acima por `retorno_ms`. Entre duas leituras vale a última (amostra e retém)."""
    out: list[tuple[int, int]] = []
    cand: int | None = None              # 1ª leitura do outro lado, ainda sem confirmar
    for ts, rpm in leituras:
        abaixo = rpm < rpm_min
        if estado is True:               # parada: espera a rpm voltar e ficar
            if not abaixo:
                if cand is None:
                    cand = ts
                elif ts - cand >= retorno_ms:
                    out.append((cand, 0))
                    estado, cand = False, None
            elif cand is not None and ts - cand >= retorno_ms:
                out.append((cand, 0))    # ficou acima até esta leitura: voltou, e parou de novo agora
                estado, cand = False, ts
            else:
                cand = None
        elif abaixo:                     # produzindo (ou sem histórico): espera a rpm cair e ficar
            if cand is None:
                cand = ts
            elif ts - cand >= parada_ms:
                out.append((cand, 1))
                estado, cand = True, None
        else:
            if cand is not None and ts - cand >= parada_ms:
                out.append((cand, 1))    # ficou abaixo até esta leitura: parou, e voltou agora
                estado, cand = True, ts
            else:
                cand = None
                if estado is None:
                    out.append((ts, 0))  # sem histórico: daqui em diante sabe-se que produzia
                    estado = False
    return out


def _transicoes_da_passada(c: sqlite3.Connection, maquina_id: int, primeira_ms: int,
                           par: Parametros) -> list[tuple[int, int]]:
    """Refaz a histerese desde o último estado gravado (ou um pouco antes da passada,
    o que for mais recente): o resultado só depende das leituras."""
    ult = c.execute("SELECT ts_ms, valor FROM sinais WHERE maquina_id = ? AND variavel = 'parada' "
                    "ORDER BY ts_ms DESC LIMIT 1", (maquina_id,)).fetchone()
    estado = (ult["valor"] >= 0.5) if ult else None
    desde = primeira_ms - par.parada_ms - FOLGA_PARADAS_MS
    if ult:
        desde = max(desde, ult["ts_ms"] + 1)
    return transicoes(leituras_efetivas(c, maquina_id, desde, FIM_DOS_TEMPOS, par), par.rpm_min, par.parada_ms,
                      estado)


# --------------------------------------------------------------- orquestração
def processar(c: sqlite3.Connection, maquina: dict, series: dict[str, list[Ponto]], opcoes: Opcoes,
              turnos: list[tempo.Turno], agora: int, so_base: bool = False) -> Resumo:
    """Ingere as séries de UMA extrusora dentro da transação de `c` (o equivalente de
    `ingestao.processar_maquina`)."""
    resumo = Resumo(maquinas=1)
    mid = maquina["id"]
    par = parametros(maquina)
    ser = {papel: _ordenados(series.get(papel)) for papel in PAPEIS}
    proc = {papel: _ordenados(pontos) for papel, pontos in series.items()
            if papel.startswith(processo.PREFIXO_PAPEL) and pontos} if opcoes.processo else {}
    todos = [p.ts_ms for lista in ser.values() for p in lista]
    if not todos:
        if proc:
            processo.ingerir(c, maquina, proc, agora)
        return resumo
    mais_antigo = min(todos)

    for papel in PAPEIS_DE_SINAL:
        if ser.get(papel):
            chave = opcoes.ctx_op if papel == "op" else opcoes.variaveis.get(papel, papel)
            _gravar_sinais(c, mid, papel, ser[papel], chave)

    # 1º as execuções (quem está na máquina), depois os fatos que dependem delas
    ops = _Ops(c, maquina, opcoes, agora, resumo)
    ops.sincronizar(ser["op"], [])
    rpm = ser["rpm"]
    gravar_leituras(c, mid, rpm)
    gravar_corrente(c, mid, ser["corrente"])
    atrib = Atribuidor(c, maquina, turnos,
                       desde_ms=mais_antigo - par.parada_ms - FOLGA_PARADAS_MS - LACUNA_MS - MINUTO_MS)
    fatores = Fatores(c, mid)

    if par.fonte == "rotacoes":
        _ingerir_totalizador(c, maquina, ser["rotacoes"], par, atrib, fatores, resumo, so_base)
    elif rpm:
        _recalcular_minutos(c, mid, rpm[0].ts_ms, rpm[-1].ts_ms, par, atrib, fatores, resumo)
    trans = _transicoes_da_passada(c, mid, rpm[0].ts_ms, par) if rpm else []
    if trans:
        _ingerir_paradas(c, maquina, [Ponto(ts, v) for ts, v in trans], opcoes, atrib, None, resumo, agora,
                         sem_atraso=True)
    if proc:
        processo.ingerir(c, maquina, proc, agora)
    if trans or ser["motivo"] or ser["funcionario"]:
        associar_apontamentos(c, mid, mais_antigo, agora, opcoes.codigos_liberacao)
    _ingerir_refugos(c, maquina, ser["refugo"], opcoes, atrib, ops, resumo, agora)

    atrib.finalizar()
    ordens.notificar_meta(c, atrib.ordens_tocadas | set(ops.sairam))
    for ordem_id, ts in ops.sairam.items():
        ordens.definir_status_apos_saida(c, ordem_id, opcoes.auto_concluir_na_troca,
                                         publicar=agora - ts <= JANELA_EVENTO_MS)
    from app.mes import extrusao_calibracao     # pesagens esperando estas leituras
    extrusao_calibracao.atualizar_pendentes(c, maquina, agora)
    resumo.kg = round(resumo.kg, 6)
    return resumo


def refatorar(c: sqlite3.Connection, maquina_id: int, ids: list[int]) -> None:
    """Linhas que mudaram de OP (início retroativo, correção de execução): o kg passa
    a usar o k do produto da OP nova. Chamado por `lotes.reatribuir` antes dos lotes."""
    if not ids:
        return
    fatores = Fatores(c, maquina_id)
    for i in range(0, len(ids), 400):
        bloco = ids[i:i + 400]
        for r in c.execute(f"SELECT id, ordem_id, rotacoes FROM contagens WHERE id IN ({','.join('?' * len(bloco))})",
                           bloco).fetchall():
            fator = fatores.k(r["ordem_id"]) if (r["rotacoes"] or 0) > 0 else None
            kg = kg_de(fator, r["rotacoes"])
            c.execute("UPDATE contagens SET fator = ?, pecas = ?, lote_id = CASE WHEN ? > 0 THEN lote_id END "
                      "WHERE id = ?", (fator, kg, kg, r["id"]))


def recalcular_kg(c: sqlite3.Connection, maquina, vazao_id: int, desde_ms: int,
                  turnos: list[tempo.Turno]) -> dict:
    """"Aplicar desde…": refaz o kg das linhas da extrusora a partir de `desde_ms` que
    usam esta vazão (as de outros produtos, com vazão própria, ficam como estão)."""
    from app.mes import lotes
    mid = maquina["id"]
    fatores = Fatores(c, mid)
    linhas = c.execute(
        "SELECT id, ordem_id, lote_id, rotacoes, fator, pecas FROM contagens WHERE maquina_id = ? "
        "AND ref_ms >= ? AND rotacoes IS NOT NULL", (mid, desde_ms)).fetchall()
    mudadas, lotes_antes, ordens_antes = 0, set(), set()
    for r in linhas:
        v = fatores.vazao(r["ordem_id"])
        if not v or v["id"] != vazao_id:
            continue
        kg = kg_de(v["k"], r["rotacoes"])
        if r["fator"] == v["k"] and r["pecas"] == kg:
            continue
        c.execute("UPDATE contagens SET fator = ?, pecas = ?, lote_id = CASE WHEN ? > 0 THEN lote_id END "
                  "WHERE id = ?", (v["k"], kg, kg, r["id"]))
        mudadas += 1
        if r["lote_id"]:
            lotes_antes.add(r["lote_id"])
        if r["ordem_id"]:
            ordens_antes.add(r["ordem_id"])
    if mudadas:
        lotes.reatribuir(c, dict(maquina), desde_ms, None, turnos)   # lote para quem passou a ter kg
        lotes.recalcular_lotes(c, lotes_antes)
        lotes.recalcular_ordens(c, ordens_antes)
    return {"linhas": mudadas}


# ------------------------------------------------------------------ situação
def situacao(c: sqlite3.Connection, maquinas, agora: int) -> dict[int, dict]:
    """Agora em cada extrusora: última rpm, kg/h, k vigente — para o cartão da máquina."""
    out: dict[int, dict] = {}
    abertas = {r["maquina_id"]: r["ordem_id"] for r in c.execute(
        "SELECT maquina_id, ordem_id FROM ordem_execucoes WHERE fim_ms IS NULL")}
    for m in maquinas:
        if not eh_extrusora(m):
            continue
        par = parametros(m)
        ult = c.execute("SELECT ts_ms, rpm FROM extrusao_leituras WHERE maquina_id = ? AND rpm IS NOT NULL "
                        "ORDER BY ts_ms DESC LIMIT 1", (m["id"],)).fetchone()
        k = Fatores(c, m["id"]).k(abertas.get(m["id"]))
        rpm = ult["rpm"] if ult else None
        corrente, vazio = None, False
        if par.carga_min is not None and ult:
            cr = c.execute("SELECT ts_ms, corrente FROM extrusao_leituras WHERE maquina_id = ? AND ts_ms <= ? "
                           "AND corrente IS NOT NULL ORDER BY ts_ms DESC LIMIT 1", (m["id"], ult["ts_ms"])).fetchone()
            if cr:
                corrente = round(cr["corrente"], 1)
                vazio = em_vazio(rpm, cr["corrente"], cr["ts_ms"], ult["ts_ms"], par)
        produzindo = rpm is not None and rpm >= par.rpm_min and not vazio
        out[m["id"]] = {
            "rpm": round(rpm, 1) if rpm is not None else None,
            "rpm_ms": ult["ts_ms"] if ult else None,
            "rpm_rosca": round(rpm / par.reducao, 1) if rpm is not None and par.reducao else None,
            "recente": bool(ult) and agora - ult["ts_ms"] <= SEM_DADOS_MS,
            "acima_minima": produzindo,
            "rpm_min": par.rpm_min,
            "vazio": vazio, "corrente": corrente, "carga_min": par.carga_min,
            "fonte": par.fonte,
            "k": k,
            "kg_h": round(k * rpm, 1) if k and produzindo else (0 if k else None),
        }
    return out


def kg_h_referencia(c: sqlite3.Connection, maquina_id: int, ini_ms: int, fim_ms: int) -> float | None:
    """kg/h que a extrusora sustentou no período (percentil 80 dos minutos produzindo):
    a referência da performance quando não há vazão nominal — como o percentil 20 do
    ciclo nas injetoras. Precisa de 20 minutos."""
    taxas = sorted(r[0] * 3600 / r[1] for r in c.execute(
        "SELECT pecas, segundos FROM contagens WHERE maquina_id = ? AND ref_ms >= ? AND ref_ms < ? "
        "AND rotacoes IS NOT NULL AND pecas > 0 AND segundos >= 30", (maquina_id, ini_ms, fim_ms)))
    if len(taxas) < 20:
        return None
    return taxas[int(len(taxas) * 0.8)]


# ------------------------------------------------------------------ cadastro
def listar_maquinas() -> list[dict]:
    """Máquinas com o tipo e os parâmetros de extrusora (Configurações)."""
    with get_conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, codigo, nome, plataforma, ativo, tipo, extr_fonte, extr_rpm_min, extr_parada_min_s, "
            "extr_rpm_max, extr_reducao, extr_carga_min FROM maquinas ORDER BY ativo DESC, nome COLLATE NOCASE")]


def configurar_maquina(maquina_id: int, dados: dict) -> dict:
    """Tipo da máquina e parâmetros da extrusora."""
    sets, vals = [], []
    if "tipo" in dados:
        tipo = str(dados["tipo"] or "").strip().lower()
        if tipo not in TIPOS:
            raise ValueError("Tipo: use 'injetora' ou 'extrusora'.")
        sets.append("tipo = ?"); vals.append(tipo)
    if "extr_fonte" in dados:
        fonte = str(dados["extr_fonte"] or "").strip().lower()
        if fonte not in FONTES:
            raise ValueError("Fonte do kg: use 'rpm' (rotação do inversor) ou 'rotacoes' (totalizador).")
        sets.append("extr_fonte = ?"); vals.append(fonte)
    if "extr_rpm_min" in dados:
        sets.append("extr_rpm_min = ?")
        vals.append(cadastros._decimal(dados["extr_rpm_min"], "Rotação mínima", 0, obrigatorio=True))
    if "extr_parada_min_s" in dados:
        sets.append("extr_parada_min_s = ?")
        vals.append(cadastros._inteiro(dados["extr_parada_min_s"], "Tempo mínimo de parada (s)", 10, 3600))
    for campo, rotulo, minimo in (("extr_rpm_max", "Rotação máxima", 1), ("extr_reducao", "Redução motor ÷ rosca", 0.01),
                                  ("extr_carga_min", "Carga mínima do motor", 0)):
        if campo in dados:
            sets.append(f"{campo} = ?"); vals.append(cadastros._decimal(dados[campo], rotulo, minimo))
    if not sets:
        raise ValueError("Nada para alterar.")
    with get_conn() as c:
        if not c.execute("SELECT 1 FROM maquinas WHERE id = ?", (maquina_id,)).fetchone():
            raise LookupError("Máquina não encontrada.")
        c.execute(f"UPDATE maquinas SET {', '.join(sets)}, atualizado_ms = ? WHERE id = ?",
                  [*vals, agora_ms(), maquina_id])
        return dict(c.execute("SELECT * FROM maquinas WHERE id = ?", (maquina_id,)).fetchone())


def produtos_kg() -> list[dict]:
    """Produtos em kg (os únicos que uma extrusora faz) para o cadastro das vazões."""
    with get_conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, codigo, descricao FROM produtos WHERE ativo = 1 AND UPPER(TRIM(COALESCE(unidade, ''))) = 'KG' "
            "ORDER BY codigo COLLATE NOCASE LIMIT 2000")]


def listar_vazoes(maquina_id: int | None = None) -> list[dict]:
    sql = ("SELECT v.*, q.codigo AS maquina_codigo, q.nome AS maquina_nome, p.codigo AS produto_codigo, "
           "p.descricao AS produto_descricao FROM extrusao_vazoes v JOIN maquinas q ON q.id = v.maquina_id "
           "LEFT JOIN produtos p ON p.id = v.produto_id")
    args: list = []
    if maquina_id:
        sql += " WHERE v.maquina_id = ?"
        args.append(maquina_id)
    with get_conn() as c:
        return [dict(r) for r in c.execute(
            sql + " ORDER BY q.nome COLLATE NOCASE, v.produto_id IS NOT NULL, p.codigo", args)]


ORIGENS_K = {"cadastro": "Cadastro", "calibracao": "Pesagem aplicada", "api": "API", "exclusao": "Vazão excluída"}


def salvar_vazao(dados: dict, usuario: str = "", origem: str = "cadastro") -> dict:
    """Vazão de um produto numa extrusora (sem produto = o padrão da extrusora).

    Preenche-se pelo ponto de referência — "a ___ rpm faz ___ kg/h" — ou direto pelo
    k (com a rotação nominal, a vazão nominal sai de k × rpm). `aplicar_desde`
    (instante) refaz o kg já gravado desde então; sem ele, o k novo vale dali em diante."""
    with get_conn() as c:
        return gravar_vazao(c, dados, usuario, origem)


def gravar_vazao(c: sqlite3.Connection, dados: dict, usuario: str = "", origem: str = "cadastro",
                 calibracao_id: int | None = None) -> dict:
    """`salvar_vazao` dentro da transação de quem chama (a pesagem aplicada usa a mesma).
    Cada k novo vai para o histórico e gera o webhook extrusao.fator_aplicado."""
    try:
        maquina_id = int(dados.get("maquina_id"))
    except (TypeError, ValueError):
        raise ValueError("Informe a extrusora.")
    rpm = cadastros._decimal(dados.get("rpm_nominal"), "Rotação nominal", 0.001)
    kg_h = cadastros._decimal(dados.get("vazao_nominal_kg_h"), "Vazão nominal (kg/h)", 0.001)
    k = cadastros._decimal(dados.get("k"), "k (kg/h por rpm)", 0.000001)
    if rpm and kg_h:
        k = kg_h / rpm
    elif k and rpm:
        kg_h = k * rpm
    elif k and kg_h:
        rpm = kg_h / k
    if not k:
        raise ValueError("Informe a rotação e a vazão do ponto de referência (a ___ rpm faz ___ kg/h) ou o k.")
    k = round(k, 9)
    desde = dados.get("aplicar_desde")
    desde_ms = None
    if desde not in (None, ""):
        desde_ms = int(desde) if str(desde).isdigit() else tempo.parse_local(str(desde))
    agora = agora_ms()
    m = c.execute("SELECT * FROM maquinas WHERE id = ?", (maquina_id,)).fetchone()
    if not m:
        raise LookupError("Máquina não encontrada.")
    if not eh_extrusora(m):
        raise ValueError(f"A {m['nome']} não está cadastrada como extrusora.")
    produto_id, produto_codigo = None, None
    codigo = str(dados.get("produto_codigo") or "").strip()
    if dados.get("produto_id") or codigo:
        p = (c.execute("SELECT id, codigo, unidade FROM produtos WHERE id = ?", (dados["produto_id"],))
             if dados.get("produto_id") else
             c.execute("SELECT id, codigo, unidade FROM produtos WHERE codigo = ?", (codigo,))).fetchone()
        if not p:
            raise ValueError(f"Produto '{dados.get('produto_id') or codigo}' não encontrado.")
        if unidades.tipo(p["unidade"]) != unidades.KG:
            raise ValueError(f"O produto {p['codigo']} está em peças — a extrusora produz em kg.")
        produto_id, produto_codigo = p["id"], p["codigo"]
    atual = c.execute("SELECT * FROM extrusao_vazoes WHERE maquina_id = ? AND COALESCE(produto_id, 0) = ?",
                      (maquina_id, produto_id or 0)).fetchone()
    k_anterior = atual["k"] if atual else None
    if atual:
        mudou_k = abs(atual["k"] - k) > 1e-12
        c.execute("UPDATE extrusao_vazoes SET k = ?, rpm_nominal = ?, vazao_nominal_kg_h = ?, revisao = revisao + ?, "
                  "atualizado_por = ?, atualizado_ms = ? WHERE id = ?",
                  (k, rpm, round(kg_h, 3) if kg_h else None, 1 if mudou_k else 0, usuario, agora, atual["id"]))
        vazao_id = atual["id"]
    else:
        mudou_k = True
        vazao_id = c.execute(
            "INSERT INTO extrusao_vazoes (maquina_id, produto_id, k, rpm_nominal, vazao_nominal_kg_h, "
            "atualizado_por, atualizado_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (maquina_id, produto_id, k, rpm, round(kg_h, 3) if kg_h else None, usuario, agora)).lastrowid
    recalculo = None
    if desde_ms is not None:
        recalculo = recalcular_kg(c, m, vazao_id, desde_ms, cadastros.turnos_ativos())
    out = dict(c.execute("SELECT * FROM extrusao_vazoes WHERE id = ?", (vazao_id,)).fetchone())
    out["recalculo"] = recalculo
    if mudou_k:
        _registrar_k(c, m, produto_id, produto_codigo, k, k_anterior, origem, calibracao_id, usuario, agora,
                     desde_ms, recalculo)
    return out


def _registrar_k(c: sqlite3.Connection, maquina, produto_id: int | None, produto_codigo: str | None,
                 k: float | None, k_anterior: float | None, origem: str, calibracao_id: int | None,
                 usuario: str, agora: int, desde_ms: int | None = None, recalculo: dict | None = None) -> None:
    """Histórico do k (k None = vazão excluída) + webhook extrusao.fator_aplicado."""
    c.execute("INSERT INTO extrusao_k_historico (maquina_id, produto_id, k, k_anterior, origem, calibracao_id, "
              "usuario, criado_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
              (maquina["id"], produto_id, k, k_anterior, origem, calibracao_id, usuario, agora))
    eventos.publicar(c, "extrusao.fator_aplicado", {
        "maquina": maquina["codigo"], "maquina_nome": maquina["nome"], "produto_codigo": produto_codigo,
        "k": k, "k_anterior": k_anterior, "origem": origem, "calibracao_id": calibracao_id, "usuario": usuario,
        "aplicar_desde_ms": desde_ms, "linhas_recalculadas": (recalculo or {}).get("linhas", 0)})


def excluir_vazao(vazao_id: int, usuario: str = "") -> None:
    """O kg já gravado não muda (cada linha guarda o k que usou)."""
    with get_conn() as c:
        v = c.execute("SELECT v.*, p.codigo AS produto_codigo FROM extrusao_vazoes v "
                      "LEFT JOIN produtos p ON p.id = v.produto_id WHERE v.id = ?", (vazao_id,)).fetchone()
        if not v:
            raise LookupError("Vazão não encontrada.")
        m = c.execute("SELECT * FROM maquinas WHERE id = ?", (v["maquina_id"],)).fetchone()
        c.execute("DELETE FROM extrusao_vazoes WHERE id = ?", (vazao_id,))
        _registrar_k(c, m, v["produto_id"], v["produto_codigo"], None, v["k"], "exclusao", None, usuario, agora_ms())


def vazao_nominal(c: sqlite3.Connection, maquina_id: int, produto_id: int | None) -> float | None:
    """kg/h nominal do produto na extrusora (base da performance no OEE)."""
    v = vazao(c, maquina_id, produto_id)
    if not v:
        return None
    if v["vazao_nominal_kg_h"]:
        return v["vazao_nominal_kg_h"]
    return v["k"] * v["rpm_nominal"] if v["rpm_nominal"] else None


# ------------------------------------------------------------------ retenção
def expurgar_leituras(dias: int, agora: int | None = None) -> int:
    """Apaga leituras cruas de rpm mais antigas que `dias` (o kg e as paradas ficam:
    estão em `contagens` e `paradas`)."""
    if dias <= 0:
        return 0
    corte = (agora or agora_ms()) - dias * 86_400_000
    with get_conn() as c:
        return c.execute("DELETE FROM extrusao_leituras WHERE ts_ms < ?", (corte,)).rowcount
