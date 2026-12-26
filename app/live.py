"""Ao vivo: um cartão por máquina com o que está nela agora (OP, operador, produção, ciclo, parada).

Junta duas fontes:

- a última leitura de cada variável na plataforma, que vem para a conta inteira numa consulta só.
  É o mais novo que há: o crachá passado agora aparece na atualização seguinte;
- o que o MES guarda: meta e produção da OP, peças do dia, motivo da parada, previsão. Vai até a
  última passada da coleta, há um minuto no máximo.

Dispositivo fora do MES sai só com a primeira. O que não é máquina (medidor de água, gateway)
aparece quando publica uma das variáveis que a tela pediu a mais.
"""
from __future__ import annotations

import asyncio
import time
from statistics import median

import httpx

from app.cadastros import motivos_info, resolve_map
from app.clients import make_client
from app.config import settings
from app.mes import cadastros, config, conjunto, molde_ctx, ordens, previsao, producao
from app.mes.coletor import descrever_falha
from app.mes.db import agora_ms, get_conn
from app.mes.extrusao import RPM_MIN_PADRAO, SEM_DADOS_MS
from app.mes.ingestao import (ANTES_MOTIVO_MS, FOLGA_CARTAO_MS, MAX_IDADE_FUNC_MS, RETORNO_ESPURIO_MS, Ponto,
                              _numero, codigo_do_ponto, duracao_ms, op_do_contexto)
from app.transforms import apply_value, get_transform

VALE_S = 8                           # menos que os 10 s entre duas atualizações da tela
PRAZO_S = 12                         # plataforma lenta não prende a tela: saem os cartões do MES
JANELA_CICLO_MS = 30 * 60 * 1000     # ciclo típico e tendência
SEM_SINAL_MS = 3600 * 1000           # o contador sai a cada 15 min mesmo com a máquina parada
ESQUECE_MS = 24 * 3600 * 1000        # calada há mais que isso, o que ela publicou não descreve o agora
DE_MAQUINA = ("ciclo", "contador", "rpm", "rotacoes")            # o que só máquina publica
NO_CARTAO = ("ciclo", "contador", "parada", "motivo", "funcionario", "op", "rpm")
# Quem publica é o painel. (Cavidades e tempo de alerta é a plataforma que manda para ele.)
DO_PAINEL = (*NO_CARTAO, "rotacoes", "corrente", "qualidade", "refugo", "bloqueio", "reinicio")

_CACHE: dict[str, tuple[float, tuple[list[dict] | None, str]]] = {}
_TRAVA = asyncio.Lock()


async def ao_vivo(plataforma: str, extras: list[str]) -> dict:
    """Os cartões e, se a plataforma não respondeu, o motivo em `aviso`: aí eles saem só com o
    que o MES tinha coletado."""
    no_mes = await asyncio.to_thread(_codigos_do_mes)
    conta, aviso = await _da_plataforma(plataforma, no_mes)
    painel = await asyncio.to_thread(_Painel, plataforma, extras)      # o MES por último: o mais novo
    return {"cartoes": painel.cartoes(conta), "aviso": aviso, "coletado_ate_ms": painel.coletado_ate or None}


def variaveis_no_cartao() -> list[str]:
    """As variáveis que o cartão já mostra: ficam fora da lista de "mostrar também"."""
    variaveis = config.variaveis()
    return [variaveis[papel] for papel in NO_CARTAO if papel in variaveis]


# --------------------------------------------------------------- da plataforma
async def _da_plataforma(plataforma: str, no_mes: set[str]) -> tuple[list[dict] | None, str]:
    """(dispositivos com as últimas leituras, "") ou (None, por que não vieram). A resposta vale
    por 8 s, boa ou não: dez telas abertas são uma consulta só, também com a plataforma fora do ar."""
    async with _TRAVA:
        feita, resposta = _CACHE.get(plataforma, (0.0, None))
        if resposta is None or time.monotonic() - feita > VALE_S:
            try:
                resposta = await _consultar(plataforma, no_mes), ""
            except (httpx.HTTPError, ValueError, TimeoutError) as e:
                resposta = None, str(e) if isinstance(e, ValueError) else descrever_falha(e)
            _CACHE[plataforma] = time.monotonic(), resposta
        return resposta


async def _consultar(plataforma: str, no_mes: set[str]) -> list[dict]:
    """A conta e, em `ciclos`, os recentes de quem está rodando fora do MES. (Os das máquinas dele
    já estão no banco.)"""
    cliente = make_client(plataforma, *settings.platform(plataforma))
    prazo = asyncio.get_running_loop().time() + PRAZO_S
    async with asyncio.timeout_at(prazo):
        conta = await cliente.valores()
    agora, ciclo = agora_ms(), config.variaveis().get("ciclo")

    async def historico(d: dict) -> None:
        async with asyncio.timeout_at(prazo):
            pontos = await cliente.get_values(d["label"], ciclo, agora - JANELA_CICLO_MS, agora, 50)
        d["ciclos"] = [ms for p in sorted(pontos, key=lambda p: p.timestamp_ms)
                       if (ms := duracao_ms(p.value, plataforma, ciclo))]

    rodando = [d for d in conta if ciclo in d["valores"] and d["label"].lower() not in no_mes
               and agora - d["valores"][ciclo].timestamp_ms <= JANELA_CICLO_MS]
    # sem o histórico, o cartão sai só sem o ciclo típico
    await asyncio.gather(*map(historico, rodando), return_exceptions=True)
    return conta


# --------------------------------------------------------------------- do MES
def _codigos_do_mes() -> set[str]:
    return {m["codigo"].lower() for m in cadastros.listar_maquinas(so_ativas=True)} if config.mes_ativo() else set()


def _maquinas_do_mes(agora: int) -> dict[str, dict]:
    """{código: máquina}, como na tela Fábrica, com os ciclos recentes e a previsão da OP."""
    if not config.mes_ativo():
        return {}
    maquinas = producao.estado_maquinas()
    ops = ordens.listar(status="em_producao")
    ciclos: dict[int, list[int]] = {}
    with get_conn() as c:
        previsao.prever(c, ops, agora)
        for r in c.execute("SELECT maquina_id, duracao_ms FROM ciclos WHERE ts_ms >= ? AND maquina_id IN "
                           "(SELECT id FROM maquinas WHERE ativo = 1) ORDER BY maquina_id, ts_ms",
                           (agora - JANELA_CICLO_MS,)):
            ciclos.setdefault(r["maquina_id"], []).append(r["duracao_ms"])
    por_id = {o["id"]: o for o in ops}
    for m in maquinas:
        m["ciclos"] = ciclos.get(m["id"], [])
        o = por_id.get(m["op"]["id"]) if m["op"] else None
        if o:
            padrao = o["ciclo_efetivo_s"]
            if o["conjunto"]:                  # cada máquina roda uma peça: o ciclo é o do molde dela
                peca = conjunto.peca_na_maquina(o["linhas"], m["id"], (m["molde"] or {}).get("codigo"))
                padrao = peca["ciclo_s"] if peca else None
            m["op"] |= {"ciclo_padrao_s": padrao,
                        "previsao_ms": o.get("previsao_ms"), "atrasada": o.get("atrasada", False)}
    return {m["codigo"].lower(): m for m in maquinas}


# ----------------------------------------------------------------- os cartões
class _Painel:
    """Uma atualização da tela: o MES neste instante e o que vale para todos os cartões."""

    def __init__(self, plataforma: str, extras: list[str]):
        cfg = config.todas()
        self.agora, self.plataforma, self.extras = agora_ms(), plataforma, extras
        self.variaveis = config.variaveis(cfg)
        self.ctx_op, self.ctx_molde = cfg["ctx_op"].strip(), cfg["ctx_molde"].strip()
        self.ocioso_ms = max(1, config.get_int("ocioso_min", 3)) * 60 * 1000
        self.coletado_ate = int(cfg.get("coletor_cursor_ms") or 0)
        self.legenda, self.nomes = motivos_info(), resolve_map("funcionario")
        self.maquinas = _maquinas_do_mes(self.agora)

    def cartoes(self, conta: list[dict] | None) -> list[dict]:
        na_conta = {d["label"].lower() for d in conta or []}
        so_no_mes = [{"label": m["codigo"], "name": m["nome"], "valores": {}}
                     for codigo, m in self.maquinas.items() if codigo not in na_conta]
        return [cartao for d in [*(conta or []), *so_no_mes]
                if (cartao := self._cartao(d, self.maquinas.get(d["label"].lower()), conta is not None))]

    def _cartao(self, d: dict, m: dict | None, respondeu: bool) -> dict | None:
        lidas = {papel: Ponto(p.timestamp_ms, p.value, p.context) for papel, variavel in self.variaveis.items()
                 if (p := d["valores"].get(variavel))}
        extras = [self._extra(v, d["valores"][v]) for v in self.extras if v in d["valores"]]
        e_maquina = m is not None or any(papel in lidas for papel in DE_MAQUINA)
        if not e_maquina and not extras:
            return None
        ultima = max([p.ts_ms for papel, p in lidas.items() if papel in DO_PAINEL]
                     or [e["ts_ms"] for e in extras], default=None)
        calada_ms = max(0, self.agora - ultima) if ultima else None
        if calada_ms is None or calada_ms > ESQUECE_MS:
            lidas = {}
            if m and respondeu:                  # nem a OP que ficou aberta nela, talvez há meses
                m = {**m, "op": None, "producao_dia": None}
        rpm = lidas.get("rpm")
        if m and m["extrusora"] and not m["extrusora"]["recente"] and rpm and self.agora - rpm.ts_ms <= SEM_DADOS_MS:
            m = self._pela_rotacao(m, rpm)
        status, parada = self._situacao(lidas, m)
        if respondeu and (calada_ms is None or calada_ms > SEM_SINAL_MS):
            status, parada = "sem_dados", None
        op = self._op(lidas, m)
        return {
            "label": d["label"], "nome": m["nome"] if m else d["name"], "maquina": e_maquina, "no_mes": m is not None,
            "status": status if e_maquina else None, "parada": parada,
            "ultima_ms": ultima, "calada_s": None if calada_ms is None else round(calada_ms / 1000),
            "op": op, "operador": self._operador(lidas, m), "molde": self._molde(lidas, m),
            "ciclo": self._ciclo(d, lidas, m, op), "contador": self._contador(lidas, m, op),
            "producao_dia": m["producao_dia"] if m else None,
            "extrusora": m["extrusora"] if m else {"rpm": rpm.valor} if rpm else None,
            "extras": extras,
        }

    def _novidade(self, p: Ponto, m: dict | None) -> bool:
        """O MES ainda não viu esta leitura. A que ele já viu não vale de novo: desfaria o que o
        gestor fez depois na tela (pausar a OP, por exemplo)."""
        return not m or p.ts_ms > self.coletado_ate

    def _pela_rotacao(self, m: dict, rpm: Ponto) -> dict:
        """A extrusora do MES com a coleta atrasada, ou ainda na primeira: vale a última rotação publicada."""
        ex, valor = m["extrusora"], _numero(rpm.valor) or 0
        girando = valor >= ex["rpm_min"]
        return {**m, "status": "produzindo" if girando else "parada" if m["parada"] else "ociosa",
                "parada": None if girando else m["parada"],
                "extrusora": {**ex, "rpm": round(valor, 1), "vazio": False,
                              "kg_h": (round(ex["k"] * valor, 1) if girando else 0) if ex["k"] else None}}

    def _situacao(self, lidas: dict[str, Ponto], m: dict | None) -> tuple[str, dict | None]:
        """(status, parada em curso), pelas leituras. A extrusora do MES tem regras próprias
        (rotação mínima, rosca em vazio), que ele já aplicou."""
        status, parada = (m["status"], m["parada"]) if m else ("sem_dados", None)
        sinal, ciclo, rpm = lidas.get("parada"), lidas.get("ciclo"), lidas.get("rpm")
        if m and m["extrusora"]:
            pass
        elif sinal and (_numero(sinal.valor) or 0) >= 0.5 and not (ciclo and ciclo.ts_ms > sinal.ts_ms):
            status = "parada"
            if not parada:
                # Parou na última injeção. O aviso só vem minutos depois, e se repete quando o painel religa
                parada = {"inicio_ms": (ciclo or sinal).ts_ms, **producao.descrever_motivo(None, self.legenda)}
        elif sinal or ciclo:
            rodando = ciclo and self.agora - ciclo.ts_ms <= self.ocioso_ms
            status, parada = "produzindo" if rodando else "ociosa", None
        elif rpm:
            rodando = (_numero(rpm.valor) or 0) >= RPM_MIN_PADRAO and self.agora - rpm.ts_ms <= SEM_DADOS_MS
            status = "produzindo" if rodando else "ociosa"
        elif lidas and status == "sem_dados":
            status = "ociosa"                    # o painel publica, e ainda não saiu nenhum ciclo
        if parada:
            cartao = lidas.get("motivo")
            if cartao and self._novidade(cartao, m) and cartao.ts_ms >= parada["inicio_ms"] - ANTES_MOTIVO_MS:
                codigo = codigo_do_ponto(cartao, "motivo", self.variaveis["motivo"])
                motivo = producao.descrever_motivo(codigo, self.legenda)
                if motivo["classe"] != "producao":         # o de liberação não é motivo de parada
                    parada = {**parada, **motivo}
            parada = {**parada, "duracao_s": round((self.agora - parada["inicio_ms"]) / 1000)}
        return status, parada

    def _op(self, lidas: dict[str, Ponto], m: dict | None) -> dict | None:
        """A OP do MES, ou só o número da que o painel acabou de declarar, no cartão ou no ciclo."""
        atual = m["op"] if m else None
        vistas = []
        # a folga é do ciclo medido antes da troca de cartão, que chega depois dela com a OP anterior
        for papel, folga in (("op", RETORNO_ESPURIO_MS), ("ciclo", 0)):
            p = lidas.get(papel)
            numero = op_do_contexto(p.contexto, self.ctx_op) if p else None
            if numero:
                vistas.append((p.ts_ms + folga, numero, p))
        _, numero, p = max(vistas, key=lambda v: v[0], default=(0, None, None))
        if not numero or not self._novidade(p, m) or (atual and atual["numero"].lower() == numero.lower()):
            return atual
        return {"numero": numero}

    def _operador(self, lidas: dict[str, Ponto], m: dict | None) -> dict | None:
        """O último crachá, que vale por 24 h como na tela Fábrica."""
        cracha = lidas.get("funcionario")
        codigo = codigo_do_ponto(cracha, "funcionario", self.variaveis["funcionario"]) if cracha else None
        if codigo and self.agora - cracha.ts_ms <= MAX_IDADE_FUNC_MS:
            return {"codigo": codigo, "nome": self.nomes.get(codigo), "desde_ms": cracha.ts_ms}
        return m["operador"] if m else None

    def _contador(self, lidas: dict[str, Ponto], m: dict | None, op: dict | None) -> dict | None:
        """O contador do painel, quando a produção da OP não está no MES. Ele zera a cada cartão de
        OP, e com o cartão ainda sai uma vez com o total de antes: esse não é da que entrou."""
        p, cartao = lidas.get("contador"), lidas.get("op")
        pecas = _numero(p.valor) if p else None
        if pecas is None or (m and op is m["op"]) or (cartao and p.ts_ms <= cartao.ts_ms + FOLGA_CARTAO_MS):
            return None
        do_contador = op_do_contexto(p.contexto, self.ctx_op) or ""
        if do_contador.lower() != (op["numero"].lower() if op else ""):
            return None
        return {"pecas": int(pecas), "ts_ms": p.ts_ms}

    def _ciclo(self, d: dict, lidas: dict[str, Ponto], m: dict | None, op: dict | None) -> dict | None:
        p = lidas.get("ciclo")
        ms = duracao_ms(p.valor, self.plataforma, self.variaveis["ciclo"]) if p else None
        atual, ts = (ms / 1000, p.ts_ms) if ms else (m["ciclo_s"], m["ultimo_ciclo_ms"]) if m else (None, None)
        if atual is None:
            return None
        return {"atual_s": round(atual, 2), "ha_s": max(0, round((self.agora - ts) / 1000)),
                "padrao_s": (op or {}).get("ciclo_padrao_s"), **_ritmo(m["ciclos"] if m else d.get("ciclos", []))}

    def _molde(self, lidas: dict[str, Ponto], m: dict | None) -> dict | None:
        contexto = lidas["ciclo"].contexto if "ciclo" in lidas else None
        lido = molde_ctx.parse(contexto.get(self.ctx_molde)) if isinstance(contexto, dict) else None
        if lido:
            return {"codigo": lido.codigo, "descricao": lido.nome}
        return m["molde"] if m else None

    def _extra(self, variavel: str, p) -> dict:
        conversao = get_transform(self.plataforma, variavel)
        return {"variavel": variavel, "valor": apply_value(p.value, conversao), "ts_ms": p.timestamp_ms,
                "unidade": conversao.unit if conversao else "",
                "contexto": p.context if isinstance(p.context, dict) else {}}


def _ritmo(duracoes: list[int]) -> dict:
    """Ciclo típico dos últimos minutos e para onde vai (a segunda metade contra a primeira, com 5% de
    folga). É a mediana: o primeiro ciclo depois de uma parada vem com a parada inteira dentro."""
    tendencia = ""
    if len(duracoes) >= 6:
        meio = len(duracoes) // 2
        antes, depois = median(duracoes[:meio]), median(duracoes[meio:])
        tendencia = "subindo" if depois > antes * 1.05 else "descendo" if depois < antes * 0.95 else ""
    return {"tipico_s": round(median(duracoes) / 1000, 2) if duracoes else None, "tendencia": tendencia}
