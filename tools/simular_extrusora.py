"""Extrusora fictícia publicando no jkcontrol.online (NEXUS CORE).

Faz o papel do gateway de uma extrusora — o contrato da seção 4 de
docs/PLANO_EXTRUSAO.md — para desenvolver e demonstrar o módulo Extrusão sem
máquina de verdade. Publica pela rota HTTP de telemetria da plataforma
(POST /api/v1.6/devices/<rótulo>), sempre com o horário de cada leitura:

    rpm            rotação do motor lida do inversor, a cada 10 s
    corrente       corrente do motor (A), a cada 10 s
    rotacoes       totalizador de rotações do motor, a cada 1 min e na troca de OP
    temp_massa     temperatura da massa (°C), a cada 1 min
    pressao_massa  pressão da massa (bar), a cada 1 min
    op_rfid, fun_rfid, maq_rfid, quali_rfid
                   cartões, como nas injetoras: valor 1 e o conteúdo no contexto

Tudo sai de uma simulação determinística que começa em --origem, com semente
fixa: rodar de novo reproduz os mesmos valores nos mesmos instantes, e o
totalizador continua de onde estava (como se estivesse gravado no gateway). Só é
publicado o que vem depois do último ponto que já está na plataforma, então rodar
duas vezes não duplica nada.

O roteiro:
- OPs em sequência, de 3 produtos com vazões diferentes; a OP acaba quando a
  quantidade real chega à meta, e a troca é uma parada de setup;
- tela entupindo aos poucos (a pressão sobe e o kg por rotação cai) até a troca;
- falta de material: a rosca gira em vazio, com corrente baixa, e depois para;
- quebra do produto, às vezes sem cartão de motivo;
- micro-paradas mais curtas que o tempo mínimo de parada;
- ajustes de rotação pelo operador e rampa na partida;
- uma queda de rede de 7 min por dia: nada é publicado, o totalizador segue
  contando e os cartões saem depois, com o horário original;
- cartão do operador a cada turno (6h, 14h, 22h) e da qualidade no início da OP.

O kg "real" usa a variação do lote e o entupimento da tela; o MES só vai conhecer o
k cadastrado. O resumo no fim mostra os dois — é o gabarito para conferir a
ingestão e a calibração (--gabarito grava em JSON).

Uso, na raiz do projeto:

    ./python_runtime/python.exe tools/simular_extrusora.py --seco       # só mostra o que faria
    ./python_runtime/python.exe tools/simular_extrusora.py              # publica as últimas 24 h
    ./python_runtime/python.exe tools/simular_extrusora.py --ao-vivo    # ... e segue em tempo real

Endereço (JKCONTROL_BASE_URL, no .env) e chave: os que o Nexus deste computador usa.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import httpx  # noqa: E402

from app.clients.nexus import NexusCoreClient  # noqa: E402
from app.config import settings  # noqa: E402

FUSO = timezone(timedelta(hours=-3))          # Brasília, sem horário de verão
PASSO_MS = 10_000
MINUTO_MS = 60_000
HORA_MS = 60 * MINUTO_MS
DIA_MS = 24 * HORA_MS
PASSADO_MAX_MS = 29 * DIA_MS                  # a plataforma aceita horário do dispositivo até 30 dias atrás

ROTULO = "jkcontrol_extrusora_sim01"
NOME = "Extrusora 01 (simulada)"
GRUPO = "Simulação"
ORIGEM = "2026-12-01"
SEMENTE = 2026


@dataclass(frozen=True)
class Produto:
    nome: str
    k: float          # vazão específica: kg/h por rpm de motor
    rpm: int          # rotação nominal do motor
    carga: float      # torque relativo (pesa na corrente)
    pressao: float    # pressão da massa com tela limpa, na rotação nominal (bar)
    temp: float       # temperatura da massa (°C)


PRODUTOS = {
    "TB32": Produto("Tubo PEAD 32 mm", 0.105, 1200, 1.00, 160, 205),           # 126 kg/h
    "TB50": Produto("Tubo PEAD 50 mm", 0.140, 1100, 1.12, 185, 210),           # 154 kg/h
    "MG12": Produto("Mangueira PEBD 1/2 pol", 0.060, 1500, 0.78, 120, 185),    #  90 kg/h
}
SEQUENCIA = ["TB32", "TB50", "TB32", "MG12"]
METAS_KG = [900, 1500, 700, 450, 1200, 600]
PRIMEIRA_OP = 70001

MOTIVOS = {"41": "Troca de tela", "42": "Troca de produto (setup)",
           "43": "Falta de material", "44": "Quebra do produto"}
OPERADORES = {6: "101", 14: "102", 22: "103"}        # hora em que o turno começa -> crachá
POR_HORA = {"quebra": 1 / 10, "falta": 1 / 16, "micro": 1 / 5, "ajuste": 1 / 2}
UNIDADES = {"rpm": "rpm", "corrente": "A", "rotacoes": "rot", "temp_massa": "°C", "pressao_massa": "bar"}
CARTOES = ("op_rfid", "fun_rfid", "maq_rfid", "quali_rfid")

I_MAG = 34.0                  # A: motor girando sem carga
I_TORQUE = 86.0               # A: parcela do torque com material (produto de carga 1,0)
ENTUPIMENTO_HORA = 0.06 / 9   # perda de vazão por hora na rotação nominal (6% em ~9 h)


def no_passo(ms: float) -> int:
    """Arredonda uma duração para a grade de 10 s (no mínimo 1 passo)."""
    return max(PASSO_MS, int(round(ms / PASSO_MS)) * PASSO_MS)


def agora_ms() -> int:
    return int(time.time() * 1000)


def hora(ms: int, segundos: bool = False) -> str:
    return datetime.fromtimestamp(ms / 1000, FUSO).strftime("%d/%m %H:%M:%S" if segundos else "%d/%m %H:%M")


def iso(ms: int | None) -> str | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, FUSO).isoformat(timespec="seconds")


def br(n: float, casas: int = 0) -> str:
    s = f"{n:,.{casas}f}"
    return s.replace(",", "\0").replace(".", ",").replace("\0", ".")


@dataclass
class Pacote:
    ts: int
    variaveis: dict[str, tuple[float, dict]]
    atrasado: bool = False        # saiu da fila do gateway depois de uma queda de rede


@dataclass
class OP:
    numero: str
    produto: str
    meta_kg: float
    inicio_ms: int
    lote: float                   # variação da matéria-prima: multiplica o k
    fim_ms: int | None = None
    rot: float = 0.0
    kg: float = 0.0
    rot_janela: float = 0.0
    kg_janela: float = 0.0


@dataclass
class Parada:
    codigo: str
    inicio_ms: int                # primeira leitura com a rosca parada
    fim_ms: int | None = None     # primeira leitura com a rosca girando de novo
    cartao_ms: int | None = None
    vazio_ms: int | None = None   # falta de material: girando sem material desde aqui


class Extrusora:
    """O processo e o gateway: cada avancar() anda 10 s e devolve o que foi publicado."""

    def __init__(self, origem_ms: int, semente: int):
        self.semente = semente
        self.rng = random.Random(semente)
        self.t = origem_ms
        self.janela_ms = origem_ms            # o gabarito conta o que vem depois daqui
        self.rot = 0.0                        # rotações reais desde a origem (o gateway integra a 1 s)
        self.rot_janela = 0.0
        self.kg_janela = 0.0
        self.rpm = 0.0
        self.setpoint = 0.0
        self.material = True
        self.entupimento = 0.003
        self.limite_tela = self._limite_tela()
        self.pressao = 0.0
        self.estado = "parada"                # produzindo | partida | parada | vazio | micro
        self.ate_ms = origem_ms
        self.rampa_ini = origem_ms
        self.rampa_ms = MINUTO_MS
        self.desde_ms = origem_ms             # início do vazio ou da micro-parada
        self.op: OP | None = None
        self.n_op = -1
        self.parada: Parada | None = None
        self.agenda: list[tuple[int, str, dict]] = []
        self.fila: list[Pacote] = []          # cartões guardados durante a queda de rede
        self.ops: list[OP] = []
        self.paradas: list[Parada] = []
        self.micros: list[tuple[int, int]] = []
        self.quedas: dict[str, tuple[int, int]] = {}
        self.ultimo_cartao: dict[str, Pacote] = {}
        self._nova_op(origem_ms)
        self._agendar(origem_ms + MINUTO_MS, "fun_rfid", {"fun_rfid": self._operador(origem_ms)})
        self._partir(origem_ms, 3 * MINUTO_MS)

    # ── roteiro ───────────────────────────────────────────────────────────────
    @staticmethod
    def _operador(ms: int) -> str:
        h = datetime.fromtimestamp(ms / 1000, FUSO).hour
        return OPERADORES[6] if 6 <= h < 14 else OPERADORES[14] if 14 <= h < 22 else OPERADORES[22]

    def _limite_tela(self) -> float:
        return self.rng.uniform(0.05, 0.065)

    def _agendar(self, ts: int, var: str, ctx: dict) -> None:
        self.agenda.append((ts, var, ctx))

    def _partir(self, t: int, rampa_ms: int) -> None:
        self.estado, self.rampa_ini, self.rampa_ms = "partida", t, rampa_ms

    def _parar(self, t: int, codigo: str, dur_ms: float, cartao_min: float | None,
               vazio_ms: int | None = None) -> None:
        par = Parada(codigo, inicio_ms=t + PASSO_MS, vazio_ms=vazio_ms)
        if cartao_min is not None:
            par.cartao_ms = t + no_passo(cartao_min * MINUTO_MS)
            self._agendar(par.cartao_ms, "maq_rfid", {"maq_rfid": codigo})
        self.estado, self.ate_ms, self.parada = "parada", t + no_passo(dur_ms), par
        self.paradas.append(par)

    def _nova_op(self, t: int) -> None:
        if self.op:
            self.op.fim_ms = t
        self.n_op += 1
        cod = SEQUENCIA[self.n_op % len(SEQUENCIA)]
        self.op = OP(str(PRIMEIRA_OP + self.n_op), cod, METAS_KG[self.n_op % len(METAS_KG)], t,
                     lote=min(1.03, max(0.97, self.rng.gauss(1.0, 0.012))))
        self.ops.append(self.op)
        self.setpoint = PRODUTOS[cod].rpm * self.rng.uniform(0.96, 1.01)
        self._agendar(t, "op_rfid", {"op_rfid": self.op.numero})
        self._agendar(t + no_passo(self.rng.uniform(20, 40) * MINUTO_MS), "quali_rfid", {"status": "aprovado"})

    def _queda(self, t: int) -> tuple[int, int]:
        """A queda de rede do dia: 7 min, entre 1h e 5h."""
        dia = datetime.fromtimestamp(t / 1000, FUSO).date()
        chave = dia.isoformat()
        if chave not in self.quedas:
            r = random.Random(f"{self.semente}:rede:{chave}")
            meia_noite = int(datetime(dia.year, dia.month, dia.day, tzinfo=FUSO).timestamp() * 1000)
            ini = meia_noite + r.randint(60, 300) * MINUTO_MS
            self.quedas[chave] = (ini, ini + 7 * MINUTO_MS)
        return self.quedas[chave]

    # ── um passo de 10 s ──────────────────────────────────────────────────────
    def avancar(self) -> list[Pacote]:
        t = self.t + PASSO_MS
        prod = PRODUTOS[self.op.produto]
        if self.estado in ("parada", "micro"):
            rpm = 0.0
        elif self.estado == "partida":
            rpm = self.setpoint * min(1.0, (t - self.rampa_ini) / self.rampa_ms)
        else:                                               # produzindo ou girando em vazio
            rpm = self.setpoint * (1 + self.rng.gauss(0, 0.003))

        # o que girou e o que saiu no intervalo (trapézio entre as amostras)
        rot = (self.rpm + rpm) / 2 * PASSO_MS / MINUTO_MS
        kg = prod.k * self.op.lote * (1 - self.entupimento) * rot / 60 if self.material else 0.0
        self.rot += rot
        self.op.rot += rot
        self.op.kg += kg
        if t > self.janela_ms:
            self.rot_janela += rot
            self.kg_janela += kg
            self.op.rot_janela += rot
            self.op.kg_janela += kg
        if self.material:
            self.entupimento += ENTUPIMENTO_HORA * (PASSO_MS / HORA_MS) * (rpm / prod.rpm)

        medidas = self._medidas(prod, rpm)
        self.t, self.rpm = t, rpm

        local = datetime.fromtimestamp(t / 1000, FUSO)
        if local.hour in OPERADORES and local.minute == 0 and local.second == 0:
            r = random.Random(f"{self.semente}:fun:{t}")
            self._agendar(t + no_passo(r.uniform(2, 12) * MINUTO_MS), "fun_rfid",
                          {"fun_rfid": OPERADORES[local.hour]})

        self._transicoes(t, prod)
        return self._emitir(t, rpm, medidas)

    def _medidas(self, prod: Produto, rpm: float) -> tuple[float, float, float]:
        r = rpm / prod.rpm
        if rpm <= 0:
            corrente = abs(self.rng.gauss(0.3, 0.1))
        elif self.material:       # o torque da rosca cheia quase não muda com a rotação
            corrente = (I_MAG + I_TORQUE * prod.carga * (1 + 0.6 * self.entupimento) * (0.92 + 0.08 * r)
                        + self.rng.gauss(0, 1.2))
        else:
            corrente = I_MAG + 7 + self.rng.gauss(0, 1.0)
        if rpm > 0 and self.material:
            self.pressao = (prod.pressao * (1 + 4 * self.entupimento) * math.sqrt(max(r, 0.05))
                            + self.rng.gauss(0, 1.5))
        else:
            self.pressao = max(3.0, self.pressao * 0.7)
        temp = prod.temp + (1.5 if rpm <= 0 else 0.0) + self.rng.gauss(0, 0.8)
        return corrente, self.pressao, temp

    def _transicoes(self, t: int, prod: Produto) -> None:
        e, p = self.estado, PASSO_MS / HORA_MS
        if e == "produzindo":
            if self.op.kg >= self.op.meta_kg:
                self._parar(t, "42", self.rng.uniform(25, 45) * MINUTO_MS, self.rng.uniform(1, 3))
            elif self.entupimento >= self.limite_tela:
                self._parar(t, "41", self.rng.uniform(8, 15) * MINUTO_MS, self.rng.uniform(1, 3))
            elif self.rng.random() < POR_HORA["quebra"] * p:
                cartao = self.rng.uniform(1, 3) if self.rng.random() < 0.75 else None
                self._parar(t, "44", self.rng.uniform(3, 8) * MINUTO_MS, cartao)
            elif self.rng.random() < POR_HORA["falta"] * p:
                self.estado, self.material, self.desde_ms = "vazio", False, t + PASSO_MS
                self.ate_ms = t + no_passo(self.rng.uniform(3, 6) * MINUTO_MS)
            elif self.rng.random() < POR_HORA["micro"] * p:
                self.estado, self.desde_ms = "micro", t + PASSO_MS
                self.ate_ms = t + no_passo(self.rng.uniform(30, 90) * 1000)
            elif self.rng.random() < POR_HORA["ajuste"] * p:
                self.setpoint = min(1.04 * prod.rpm, max(0.90 * prod.rpm,
                                                         self.setpoint * self.rng.uniform(0.97, 1.03)))
        elif e == "partida":
            if t - self.rampa_ini >= self.rampa_ms:
                self.estado = "produzindo"
        elif e == "vazio" and t >= self.ate_ms:
            self._parar(t, "43", self.rng.uniform(10, 25) * MINUTO_MS, self.rng.uniform(1, 4),
                        vazio_ms=self.desde_ms)
        elif e == "micro" and t >= self.ate_ms:
            self.micros.append((self.desde_ms, t + PASSO_MS))
            self._partir(t, 30_000)
        elif e == "parada" and t >= self.ate_ms:
            par = self.parada
            par.fim_ms = t + PASSO_MS
            if par.codigo == "42":
                self._nova_op(t)
            if par.codigo == "41" or (par.codigo == "42" and self.rng.random() < 0.5):
                self.entupimento, self.limite_tela = 0.003, self._limite_tela()
            self.material, self.parada = True, None
            longa = par.fim_ms - par.inicio_ms > 20 * MINUTO_MS
            self._partir(t, 3 * MINUTO_MS if longa else 2 * MINUTO_MS)

    def _cartao(self, t: int, var: str, item: tuple[float, dict], atrasado: bool = False) -> Pacote:
        vs = {var: item}
        if var == "op_rfid":                  # o totalizador vai junto na troca de OP
            vs["rotacoes"] = (math.floor(self.rot), {})
        p = Pacote(t, vs, atrasado)
        self.ultimo_cartao[var] = p
        return p

    def cartoes_vigentes(self) -> list[Pacote]:
        """Os cartões que ainda valem agora: OP, operador, qualidade da OP atual e o motivo da
        parada aberta. Sem o totalizador, que só vale na troca de OP."""
        validos = {"op_rfid", "fun_rfid"}
        q = self.ultimo_cartao.get("quali_rfid")
        if q and q.ts >= self.op.inicio_ms:
            validos.add("quali_rfid")
        m = self.ultimo_cartao.get("maq_rfid")
        if m and self.parada and m.ts == self.parada.cartao_ms:
            validos.add("maq_rfid")
        return sorted((Pacote(p.ts, {k: v for k, v in p.variaveis.items() if k != "rotacoes"})
                       for var, p in self.ultimo_cartao.items() if var in validos), key=lambda p: p.ts)

    def _emitir(self, t: int, rpm: float, medidas: tuple[float, float, float]) -> list[Pacote]:
        devidos = sorted((a for a in self.agenda if a[0] <= t), key=lambda a: a[0])
        if devidos:
            self.agenda = [a for a in self.agenda if a[0] > t]
        cartoes = {var: (1, ctx) for _, var, ctx in devidos}
        ini, fim = self._queda(t)
        if ini <= t < fim:                    # sem rede: telemetria perdida, cartões na fila
            self.fila.extend(self._cartao(t, var, item, atrasado=True) for var, item in cartoes.items())
            return []
        saida, self.fila = self.fila, []
        corrente, pressao, temp = medidas
        vs: dict[str, tuple[float, dict]] = {"rpm": (round(rpm, 1), {}), "corrente": (round(corrente, 1), {})}
        if t % MINUTO_MS == 0:
            vs["rotacoes"] = (math.floor(self.rot), {})
            vs["temp_massa"] = (round(temp, 1), {})
            vs["pressao_massa"] = (round(pressao, 1), {})
        for var, item in cartoes.items():
            vs.update(self._cartao(t, var, item).variaveis)
        saida.append(Pacote(t, vs))
        return saida


# ── plataforma ────────────────────────────────────────────────────────────────
class Falhou(RuntimeError):
    pass


class Recusado(Falhou):
    """A plataforma recusou (4xx): tentar de novo não adianta."""


class Publicador:
    def __init__(self, http: httpx.AsyncClient, url: str, existentes: set[str]):
        self.http = http
        self.url = url
        self.criadas = set(existentes)
        self.enviados = 0

    def _corpo(self, p: Pacote) -> dict:
        corpo = {}
        for var, (valor, ctx) in p.variaveis.items():
            ctx = dict(ctx)
            if var not in self.criadas and var in UNIDADES:
                ctx["unit"] = UNIDADES[var]          # a plataforma pega a unidade do 1º ponto
            item = {"value": valor, "timestamp": p.ts}
            if ctx:
                item["context"] = ctx
            corpo[var] = item
        return corpo

    async def enviar(self, p: Pacote, tentativas: int = 6) -> None:
        corpo = self._corpo(p)
        espera, erro = 1.0, ""
        for _ in range(tentativas):
            try:
                r = await self.http.post(self.url, json=corpo)
            except httpx.TransportError as e:
                erro = f"rede ({e.__class__.__name__})"
            else:
                if r.status_code == 200:
                    ok = {x.get("variable") for x in (r.json().get("results") or []) if x.get("status") == "success"}
                    if set(corpo) - ok:
                        raise Recusado(f"{hora(p.ts, True)}: a plataforma não gravou {sorted(set(corpo) - ok)}")
                    self.criadas |= set(corpo)
                    self.enviados += 1
                    return
                if r.status_code not in (408, 429, 500, 502, 503, 504):
                    raise Recusado(f"{hora(p.ts, True)}: HTTP {r.status_code} {r.text[:200]}")
                erro = f"HTTP {r.status_code}"
            await asyncio.sleep(espera)
            espera = min(espera * 2, 30)
        raise Falhou(f"{hora(p.ts, True)}: sem resposta depois de {tentativas} tentativas ({erro})")

    async def historico(self, pacotes: list[Pacote], conc: int, sequencial_desde_ms: int) -> None:
        """Publica em paralelo (lotes de `conc`), mas em ordem quando um pacote cria variável
        (a plataforma criaria a variável duas vezes) e no fim (os últimos 100 pontos que ela
        guarda no dispositivo ficam na ordem certa)."""
        lote: list[Pacote] = []
        t0, n = time.monotonic(), len(pacotes)

        async def descarregar() -> None:
            if lote:
                await asyncio.gather(*(self.enviar(p) for p in lote))
                lote.clear()

        for i, p in enumerate(pacotes, 1):
            if set(p.variaveis) - self.criadas or p.ts >= sequencial_desde_ms:
                await descarregar()
                await self.enviar(p)
            else:
                lote.append(p)
                if len(lote) >= conc:
                    await descarregar()
            if i % 500 == 0 or i == n:
                await descarregar()
                ritmo = i / max(time.monotonic() - t0, 1e-3)
                print(f"  {br(i)}/{br(n)} pacotes ({i * 100 // n}%) · {br(ritmo)} por segundo", flush=True)


async def situacao(cli: NexusCoreClient, rotulo: str, agora: int) -> tuple[bool, set[str], int | None]:
    """O dispositivo existe? Que variáveis tem? Até quando já foi publicado?"""
    d = next((d for d in await cli._all_devices() if d.get("label") == rotulo), None)
    if d is None:
        return False, set(), None
    variaveis = {v.get("label") for v in d.get("variables") or [] if v.get("label")}
    ultimo = None
    for var in ("rpm", "rotacoes"):
        if var in variaveis:
            pts = await cli.get_values(rotulo, var, agora - 30 * DIA_MS, agora + 10 * MINUTO_MS, page_size=1)
            if pts:
                ultimo = max(ultimo or 0, pts[-1].timestamp_ms)
    return True, variaveis, ultimo


async def criar_dispositivo(http: httpx.AsyncClient, api: str, rotulo: str, nome: str, grupo: str) -> str:
    r = await http.post(f"{api}/devices", json={"name": nome, "label": rotulo, "group": grupo})
    if r.status_code in (200, 201):
        # a resposta traz a senha MQTT do dispositivo: só o rótulo interessa aqui, e nada é impresso
        criado = (r.json() or {}).get("label") or rotulo
        print(f"  dispositivo criado: {criado}" + (" (use --rotulo nas próximas vezes)" if criado != rotulo else ""))
        return criado
    msg = ""
    try:
        msg = (r.json() or {}).get("message") or ""
    except ValueError:
        pass
    if r.status_code == 403 and "imite" not in msg:
        print("  a chave não pode criar dispositivo; ele nasce na primeira publicação "
              "(nome = rótulo, grupo Auto-provisioned)")
        return rotulo
    raise SystemExit(f"Não consegui criar o dispositivo: HTTP {r.status_code} {msg or r.text[:200]}")


# ── gabarito ──────────────────────────────────────────────────────────────────
def montar_gabarito(sim: Extrusora, rotulo: str, origem: int, desde: int, ate: int,
                    pacotes: list[Pacote]) -> dict:
    def cruza(ini: int, fim: int | None) -> bool:
        return (fim is None or fim > desde) and ini <= ate

    ops = []
    for op in sim.ops:
        if not cruza(op.inicio_ms, op.fim_ms):
            continue
        prod = PRODUTOS[op.produto]
        ops.append({
            "op": op.numero, "produto": op.produto, "descricao": prod.nome, "meta_kg": op.meta_kg,
            "inicio": iso(op.inicio_ms), "fim": iso(op.fim_ms),
            "rotacoes_na_janela": round(op.rot_janela),
            "kg_reais_na_janela": round(op.kg_janela, 1),
            "kg_pelo_k_nominal": round(prod.k * op.rot_janela / 60, 1),
            "k_nominal": prod.k, "fator_do_lote": round(op.lote, 4),
        })
    paradas = [{
        "inicio": iso(p.vazio_ms or p.inicio_ms), "rosca_parou": iso(p.inicio_ms), "fim": iso(p.fim_ms),
        "minutos": None if p.fim_ms is None else round((p.fim_ms - (p.vazio_ms or p.inicio_ms)) / MINUTO_MS, 1),
        "codigo": p.codigo, "motivo": MOTIVOS[p.codigo], "cartao": iso(p.cartao_ms),
        "girando_em_vazio_desde": iso(p.vazio_ms),
    } for p in sim.paradas if cruza(p.vazio_ms or p.inicio_ms, p.fim_ms)]
    totalizador = [(p.ts, p.variaveis["rotacoes"][0]) for p in pacotes if "rotacoes" in p.variaveis]
    return {
        "dispositivo": rotulo, "origem": iso(origem), "semente": sim.semente,
        "janela": {"inicio": iso(desde), "fim": iso(ate)},
        "produtos": {c: {"nome": p.nome, "k": p.k, "rpm_nominal": p.rpm, "vazao_nominal_kg_h": round(p.k * p.rpm, 1)}
                     for c, p in PRODUTOS.items()},
        "motivos": MOTIVOS, "operadores": {f"{h}h": c for h, c in OPERADORES.items()},
        "ops": ops, "paradas": paradas,
        "micro_paradas": [{"inicio": iso(i), "fim": iso(f), "segundos": (f - i) // 1000}
                          for i, f in sim.micros if cruza(i, f)],
        "quedas_de_rede": [{"inicio": iso(i), "fim": iso(f)} for i, f in sorted(sim.quedas.values()) if cruza(i, f)],
        "totais": {
            "pacotes": len(pacotes),
            "rotacoes": round(sim.rot_janela),
            "kg_reais": round(sim.kg_janela, 1),
            "kg_pelo_k_nominal": round(sum(o["kg_pelo_k_nominal"] for o in ops), 1),
            "totalizador_primeiro": {"ts": iso(totalizador[0][0]), "valor": totalizador[0][1]} if totalizador else None,
            "totalizador_ultimo": {"ts": iso(totalizador[-1][0]), "valor": totalizador[-1][1]} if totalizador else None,
        },
    }


def imprimir(g: dict) -> None:
    curto = lambda s: s[8:10] + "/" + s[5:7] + " " + s[11:16] if s else "em andamento"  # noqa: E731
    print(f"\nGabarito de {curto(g['janela']['inicio'])} a {curto(g['janela']['fim'])}")
    print("OPs (o que caiu na janela):")
    for o in g["ops"]:
        real, nominal = o["kg_reais_na_janela"], o["kg_pelo_k_nominal"]
        dif = f"{(nominal / real - 1) * 100:+.1f}%".replace(".", ",") if real else "-"
        print(f"  {o['op']}  {o['descricao']:<23} meta {br(o['meta_kg']):>5} kg  "
              f"{curto(o['inicio'])} → {curto(o['fim']):<12}  {br(o['rotacoes_na_janela']):>10} rot  "
              f"{br(real, 1):>8} kg reais  (k nominal: {br(nominal, 1)} kg, {dif})")
    print("Paradas:")
    for p in g["paradas"]:
        extra = f", girando em vazio desde {p['girando_em_vazio_desde'][11:16]}" if p["girando_em_vazio_desde"] else ""
        cartao = f"cartão {p['cartao'][11:16]}" if p["cartao"] else "sem cartão"
        minutos = br(p["minutos"], 1) if p["minutos"] is not None else "aberta"
        print(f"  {curto(p['inicio'])} → {curto(p['fim'])}  {minutos:>5} min  {p['codigo']} {p['motivo']} "
              f"({cartao}{extra})")
    print(f"Micro-paradas (menos de 2 min): {len(g['micro_paradas'])}")
    for q in g["quedas_de_rede"]:
        print(f"Queda de rede: {curto(q['inicio'])} → {q['fim'][11:16]} (nada publicado)")
    t = g["totais"]
    print(f"Totais: {br(t['pacotes'])} pacotes · {br(t['rotacoes'])} rotações · {br(t['kg_reais'], 1)} kg reais · "
          f"{br(t['kg_pelo_k_nominal'], 1)} kg pelo k nominal")


# ── principal ─────────────────────────────────────────────────────────────────
async def ao_vivo(sim: Extrusora, pub: Publicador, fila: list[Pacote]) -> None:
    print("\nAo vivo — Ctrl+C para parar.", flush=True)
    ultimo_status = 0
    while True:
        while not fila:
            fila.extend(sim.avancar())
        p = fila[0]
        espera = (p.ts - agora_ms()) / 1000
        if espera > 0:
            await asyncio.sleep(espera)
        try:
            await pub.enviar(p, tentativas=3)
        except Recusado as e:
            raise SystemExit(f"Parei: {e}") from None
        except Falhou as e:
            print(f"  {e}; tento de novo em 30 s", flush=True)
            await asyncio.sleep(30)
            continue
        fila.pop(0)
        for var in CARTOES:
            if var in p.variaveis:
                ctx = p.variaveis[var][1]
                conteudo = next(iter(ctx.values()), "")
                extra = f" ({MOTIVOS.get(conteudo, '')})" if var == "maq_rfid" else ""
                print(f"  {hora(p.ts, True)}  cartão {var} {conteudo}{extra}{' (atrasado)' if p.atrasado else ''}",
                      flush=True)
        if "rpm" in p.variaveis and p.ts - ultimo_status >= MINUTO_MS:
            ultimo_status = p.ts
            op = sim.op
            print(f"  {hora(p.ts, True)}  rpm {br(p.variaveis['rpm'][0]):>5} · {br(p.variaveis['corrente'][0], 1):>5} A"
                  f" · OP {op.numero} {op.produto} {br(op.kg)}/{br(op.meta_kg)} kg · {sim.estado}", flush=True)


async def principal(a: argparse.Namespace) -> None:
    agora = agora_ms()
    origem = int(datetime.strptime(a.origem, "%Y-%m-%d").replace(tzinfo=FUSO).timestamp() * 1000)
    if origem >= agora:
        raise SystemExit("--origem precisa estar no passado")
    base, token = settings.platform("jkcontrol")
    api = f"{base.rstrip('/')}/api"
    try:
        existe, variaveis, ultimo = await situacao(NexusCoreClient(base, token), a.rotulo, agora)
    except httpx.HTTPStatusError as e:
        raise SystemExit(f"O jkcontrol.online recusou a leitura (HTTP {e.response.status_code}). "
                         "Confira a chave de leitura do Nexus.") from None

    desde = max(agora - int(a.horas * HORA_MS), origem)
    if ultimo is not None and ultimo > desde:
        desde = ultimo
    print(f"Dispositivo {a.rotulo}: " + (f"já existe, publicado até {hora(ultimo, True)}" if ultimo
                                         else "já existe, sem dados" if existe else "ainda não existe"))

    sim = Extrusora(origem, a.semente)
    sim.janela_ms = desde
    while sim.t + PASSO_MS <= desde:          # roda o roteiro desde a origem, sem publicar
        sim.avancar()
    contexto = []
    if ultimo is None:                        # 1ª vez: os cartões batidos antes da janela que ainda valem
        contexto = [p for p in sim.cartoes_vigentes() if p.ts > agora - PASSADO_MAX_MS]
    pacotes: list[Pacote] = []
    sobra: list[Pacote] = []
    while sim.t < agora:
        for p in sim.avancar():
            if p.ts > desde:
                (pacotes if p.ts <= agora else sobra).append(p)
    print(f"Janela: {hora(desde, True)} → {hora(agora, True)} · {br(len(pacotes))} pacotes"
          + (f" + {len(contexto)} cartões anteriores" if contexto else ""), flush=True)

    pub = None
    async with httpx.AsyncClient(timeout=30, headers={"Authorization": f"Bearer {token}"}) as http:
        rotulo = a.rotulo
        if not a.seco:
            if not existe:
                rotulo = await criar_dispositivo(http, api, a.rotulo, a.nome, a.grupo)
            pub = Publicador(http, f"{api}/v1.6/devices/{rotulo}", variaveis)
            try:
                await pub.historico(contexto + pacotes, a.conc, sequencial_desde_ms=agora - 15 * MINUTO_MS)
            except Falhou as e:
                raise SystemExit(f"Parei em {e} ({br(pub.enviados)} pacotes publicados). "
                                 "Rodar de novo continua de onde a plataforma parou.") from None

        g = montar_gabarito(sim, rotulo, origem, desde, agora, pacotes)
        imprimir(g)
        if a.gabarito:
            Path(a.gabarito).write_text(json.dumps(g, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"Gabarito gravado em {a.gabarito}")
        if a.ao_vivo and pub:
            await ao_vivo(sim, pub, sobra)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Extrusora fictícia publicando no jkcontrol.online")
    ap.add_argument("--horas", type=float, default=24, help="histórico a publicar (padrão 24 h, no máximo 29 dias)")
    ap.add_argument("--ao-vivo", action="store_true", help="depois do histórico, segue publicando em tempo real")
    ap.add_argument("--seco", action="store_true", help="não publica: só mostra o que publicaria")
    ap.add_argument("--gabarito", help="grava o gabarito da janela (OPs, paradas, kg) neste arquivo JSON")
    ap.add_argument("--rotulo", default=ROTULO)
    ap.add_argument("--nome", default=NOME)
    ap.add_argument("--grupo", default=GRUPO)
    ap.add_argument("--origem", default=ORIGEM, help="início do roteiro, AAAA-MM-DD (padrão %(default)s)")
    ap.add_argument("--semente", type=int, default=SEMENTE)
    ap.add_argument("--conc", type=int, default=6, help="publicações em paralelo no histórico (1 a 16)")
    a = ap.parse_args()
    if not 0 <= a.horas <= 29 * 24:
        ap.error("--horas vai de 0 a 696 (a plataforma aceita horário do dispositivo até 30 dias atrás)")
    a.conc = min(16, max(1, a.conc))
    try:
        asyncio.run(principal(a))
    except KeyboardInterrupt:
        print("\nParado.")


if __name__ == "__main__":
    main()
