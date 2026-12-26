"""Nome no painel: responde com o nome do funcionário ao crachá lido num painel 43B.

O painel publica a matrícula e o Nexus responde na hora, no mesmo device:

    v1.6/devices/<painel>/fun_rfid   {"value": 1, "context": {"fun_rfid": "333333", ...}}
    v1.6/devices/<painel>/fun_nome   {"value": 1, "context": {"fun_rfid": "333333", "nome": "JOAO SILVA"}}
                                     {"value": 0, "context": {"fun_rfid": "333333"}}   sem cadastro

O que foi combinado com o firmware:
- a resposta repete a matrícula como ela veio: o painel compara com o último crachá lido
  e descarta a resposta de um crachá anterior;
- a resposta nunca é retida: retida, o nome de ontem voltaria a cada reconexão do painel;
- entre duas respostas ao mesmo painel passam ESPACO_S: a jkcontrol.online guarda só a
  última mensagem de cada variável a cada 250 ms;
- crachá atrasado (painel que estava sem rede) é respondido como qualquer outro.

Uma instalação do Nexus é uma empresa. Só recebe nome o painel cadastrado aqui, e o nome
só sai da legenda daqui. Matrícula é número curto e se repete entre clientes: por isso
painel fora da lista não é nem consultado. O acesso a cada painel nasce na escolha das
máquinas (app/mes/conta.py) ou é cadastrado à mão.

A mesma conexão leva ao painel o aviso de OP completa (op_completa.py), porque cada painel
tem uma só: o broker derruba a primeira quando a segunda entra.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import random
import re
import socket
import ssl
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from app import cadastros as legenda
from app.clients.mqtt import ConexaoMqtt, ErroMqtt, LoginRecusado, contexto_tls
from app.mes import config, op_completa
from app.mes.db import agora_ms, get_conn
from app.mes.op_completa import Situacao

log = logging.getLogger("mes.cracha")

PREFIXO = "v1.6/devices"
VAR_CRACHA, VAR_NOME = "fun_rfid", "fun_nome"      # combinados com o firmware do painel
ESPACO_S = 0.3
ESPERA_MIN_S, ESPERA_MAX_S = 2, 30                 # reconexão: dobra a cada falha
ESPERA_ASSINAR_S = 5                               # do "liguei" do painel até ele ter assinado tudo
TENTATIVAS = 3                                     # por mensagem, se o broker derruba ao recebê-la
PENDENTES_MAX = 1000
CARTAO_MAX = 64
CHAVE_DE_API = re.compile(r"ag_[0-9a-f]{32}")      # a da conta inteira; o token de um painel é um JWT


# ------------------------------------------------------------- contrato com o painel
def topico(label: str, variavel: str) -> str:
    return f"{PREFIXO}/{label}/{variavel}"


def ler_cartao(corpo: bytes, variavel: str) -> str | None:
    """O conteúdo do cartão, exatamente como veio (zeros à esquerda inclusive). O painel o põe
    no contexto, com o nome da própria variável."""
    try:
        lido = json.loads(corpo).get("context").get(variavel)
    except (ValueError, AttributeError, RecursionError):
        return None
    if isinstance(lido, bool) or not isinstance(lido, (str, int)):
        return None
    lido = str(lido)
    return lido if lido.strip() and len(lido) <= CARTAO_MAX else None


def ler_cracha(corpo: bytes) -> str | None:
    return ler_cartao(corpo, VAR_CRACHA)


def nome_para_tela(nome: str) -> str:
    """Sem acento: a fonte do painel só tem ASCII, e o que falta nela vira um quadrado."""
    ascii_ = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode()
    return " ".join(ascii_.split()) or nome


def montar_resposta(matricula: str, nome: str | None) -> bytes:
    contexto = {VAR_CRACHA: matricula}
    if nome:
        contexto["nome"] = nome_para_tela(nome)
    return json.dumps({"value": 1 if nome else 0, "context": contexto}, ensure_ascii=False).encode("utf-8")


def nome_de(matricula: str) -> str | None:
    return legenda.nome_do_codigo("funcionario", matricula)


# ------------------------------------------------------------- servidor e painéis
def rede_local(host: str) -> bool:
    """Endereço que só existe na rede da fábrica (ou neste computador)."""
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".localhost"))


def servidor() -> dict:
    return {"host": config.get("cracha_host"), "porta": config.get_int("cracha_porta", 8883),
            "tls": config.get_bool("cracha_tls")}


def salvar_servidor(dados: dict) -> dict:
    host = str(dados.get("host") or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9]([a-z0-9.:-]*[a-z0-9])?", host):
        raise ValueError("Servidor inválido: informe só o endereço, sem mqtt:// nem barra (ex.: jkcontrol.online).")
    try:
        porta = int(dados.get("porta"))
    except (TypeError, ValueError):
        porta = 0
    if not 1 <= porta <= 65535:
        raise ValueError("Porta inválida.")
    tls = bool(dados.get("tls"))
    if not tls and not rede_local(host):
        raise ValueError("Sem TLS só na rede local: pela internet o token e os nomes iriam em texto aberto.")
    config.set_("cracha_host", host)
    config.set_("cracha_porta", porta)
    config.set_("cracha_tls", tls)
    return servidor()


def listar_paineis() -> list[dict]:
    """Os painéis cadastrados, sem o token."""
    with get_conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, label, usuario, atualizado_por, atualizado_ms FROM cracha_paineis ORDER BY label")]


def salvar_painel(dados: dict, autor: str = "") -> int:
    """Cadastra o painel ou, se o label já existe, troca o login dele."""
    label = str(dados.get("label") or "").strip()
    if not label or len(label) > 100 or re.search(r"[+#/\x00-\x1f]", label):
        raise ValueError("Label inválido: use o label do painel na plataforma (ex.: empresa_inj01).")
    senha = str(dados.get("token") or "").strip()
    if not senha:
        raise ValueError("Cole o token criado para o Nexus neste painel.")
    if len(senha.encode()) > 65535:
        raise ValueError("Token inválido.")
    usuario = str(dados.get("usuario") or "").strip()[:200]
    if any(CHAVE_DE_API.match(campo) for campo in (label, usuario, senha)):       # aqui ela ficaria guardada
        raise ValueError("Esta é uma chave de API, e aqui vai o token criado no próprio painel. A chave ADMIN se cola "
                         "na lista Máquinas do MES: marque a máquina, e o campo aparece embaixo da lista.")
    with get_conn() as c:
        return c.execute(
            "INSERT INTO cracha_paineis (label, usuario, senha, atualizado_por, atualizado_ms) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(label) DO UPDATE SET usuario = excluded.usuario, senha = excluded.senha, "
            "atualizado_por = excluded.atualizado_por, atualizado_ms = excluded.atualizado_ms RETURNING id",
            (label, usuario, senha, autor[:60], agora_ms())).fetchone()["id"]


def excluir_painel(painel_id: int) -> None:
    with get_conn() as c:
        c.execute("DELETE FROM cracha_paineis WHERE id = ?", (painel_id,))


# ------------------------------------------------------------- conexões
@dataclass(frozen=True)
class Acesso:
    """A conexão de um painel: em que servidor e com que login."""
    label: str
    host: str
    porta: int
    tls: bool
    client_id: str
    usuario: str
    senha: str = field(repr=False)


def _client_id(label: str) -> str:
    """Fixo por instalação e painel: é o que faz o broker guardar os crachás lidos enquanto o
    Nexus reinicia. Nunca o mesmo do painel, senão um derrubaria o outro."""
    from app.modulos.licenca import instalacao_id
    return "nexus-" + hashlib.sha256(f"{instalacao_id()}|{label}".encode()).hexdigest()[:16]


def acessos() -> list[Acesso]:
    """Uma conexão por painel, mesmo com o login repetido: o broker derruba quem pede um tópico
    que não é seu, e assim um painel mal cadastrado não leva os outros junto. O da máquina que
    saiu do MES fica guardado, sem conexão: se ela voltar, volta sem pedir a chave de novo."""
    with get_conn() as c:
        paineis = c.execute(
            "SELECT label, usuario, senha FROM cracha_paineis p WHERE NOT EXISTS (SELECT 1 FROM maquinas m "
            "WHERE m.codigo = p.label AND m.plataforma = ? AND m.ativo = 0) ORDER BY label",
            (config.get("plataforma"),)).fetchall()
    onde = servidor()
    return [Acesso(label=p["label"], **onde, client_id=_client_id(p["label"]),
                   usuario=p["usuario"] or p["label"], senha=p["senha"]) for p in paineis]


class _SemPermissao(ErroMqtt):
    pass


def _explicar(e: Exception, acesso: Acesso) -> tuple[str, str]:
    """(situação, texto para a tela)."""
    onde = f"{acesso.host}:{acesso.porta}"
    if isinstance(e, LoginRecusado):
        return "recusado", "O servidor não aceitou o token. Confira se ele é deste painel e se está ativo na plataforma."
    if isinstance(e, _SemPermissao):
        return "sem_permissao", "O servidor não deixou ler o crachá deste painel. Confira se o token é dele."
    if isinstance(e, ErroMqtt):
        return "sem_conexao", str(e)
    if isinstance(e, ssl.SSLCertVerificationError):
        return "sem_conexao", f"O certificado de {onde} não confere ({e.verify_message})."
    if isinstance(e, socket.gaierror):
        return "sem_conexao", f"Servidor {acesso.host} não encontrado. Confira o endereço e a internet."
    if isinstance(e, TimeoutError):
        return "sem_conexao", f"{onde} não respondeu."
    if isinstance(e, OSError):
        return "sem_conexao", f"Não foi possível conectar em {onde}."
    log.exception("Erro inesperado no nome do painel", exc_info=e)
    return "sem_conexao", f"Erro inesperado: {type(e).__name__}."


@dataclass
class _Painel:
    """A fila e a situação de um painel. Sobrevive às quedas da conexão."""
    label: str
    situacao: str = "conectando"       # conectando | conectado | recusado | sem_permissao | sem_conexao
    detalhe: str = ""
    desde_ms: int = field(default_factory=agora_ms)
    respondidos: int = 0
    sem_cadastro: int = 0
    ultimo: dict | None = None         # último crachá respondido
    falha: str = ""                    # o crachá que ficou sem resposta; some na próxima que der certo
    pendentes: deque[str] = field(default_factory=deque)
    tentativas: int = 0
    livre_em: float = 0.0
    conexao: ConexaoMqtt | None = None  # só enquanto está no ar
    tarefa: asyncio.Task | None = None
    # A OP não entra na fila: vale a situação de agora, e só se o painel ainda não a ouviu
    cartao_op: str | None = None       # cartão de OP que acabou de passar
    op: Situacao | None = None         # a OP da máquina
    op_dita: Situacao | None = None    # a última que o broker confirmou
    op_tentativas: int = 0
    op_falha: str = ""
    aviso: dict | None = None          # o último aviso de OP, para a tela

    def marcar(self, situacao: str, detalhe: str = "") -> None:
        if (self.situacao, self.detalhe) != (situacao, detalhe):
            self.situacao, self.detalhe, self.desde_ms = situacao, detalhe, agora_ms()
            log.log(logging.WARNING if detalhe else logging.INFO, "Painel %s: %s %s", self.label, situacao, detalhe)

    def falta_dizer(self) -> bool:
        return bool(self.pendentes) or self.cartao_op is not None or (self.op is not None and self.op != self.op_dita)

    def esquecer_op(self) -> None:
        """O que foi dito pode ter se perdido no caminho: a próxima coleta diz de novo."""
        self.op = self.op_dita = None


class Respondedor:
    """Mantém as conexões no ar. Um por processo (`respondedor`), no laço do app."""

    def __init__(self, fonte: Callable[[], list[Acesso]] = acessos,
                 consultar: Callable[[str], str | None] = nome_de,
                 ops: Callable[[], dict[str, Situacao]] = op_completa.das_maquinas,
                 op_do_cartao: Callable[[str, str], Situacao | None] = op_completa.do_cartao) -> None:
        self._fonte, self._consultar, self._ops, self._op_do_cartao = fonte, consultar, ops, op_do_cartao
        self._conexoes: dict[Acesso, asyncio.Task] = {}
        self._paineis: dict[str, _Painel] = {}
        self._tls: ssl.SSLContext | None = None
        self._trava = asyncio.Lock()

    async def aplicar(self) -> None:
        """Deixa no ar só o que a configuração pede; o que não está conectado tenta de novo já.
        Chamar ao iniciar o app e depois de salvar."""
        async with self._trava:
            pedidos = await asyncio.to_thread(self._fonte) if config.coletor_permitido() else []
            if self._tls is None and any(a.tls for a in pedidos):
                self._tls = await asyncio.to_thread(contexto_tls)
            await self._encerrar([a for a in self._conexoes
                                  if a not in pedidos or self._paineis[a.label].situacao != "conectado"])
            self._paineis = {a.label: self._paineis.get(a.label) or _Painel(a.label) for a in pedidos}
            for acesso in pedidos:
                if acesso not in self._conexoes:
                    self._conexoes[acesso] = asyncio.create_task(
                        self._manter(acesso, self._paineis[acesso.label]), name="mes-cracha")

    async def parar(self) -> None:
        async with self._trava:
            await self._encerrar(list(self._conexoes))

    async def _encerrar(self, saem: list[Acesso]) -> None:
        tarefas = [self._conexoes.pop(a) for a in saem]
        for tarefa in tarefas:
            tarefa.cancel()
        await asyncio.gather(*tarefas, return_exceptions=True)

    async def conferir_ops(self) -> None:
        """Depois de cada coleta: diz a cada painel como está a OP da máquina dele, se mudou."""
        try:
            ops = await asyncio.to_thread(self._ops)
        except Exception:                                # a coleta deu certo: não é ela que falhou
            log.exception("A situação das OPs não foi lida para os painéis")
            return
        for painel in self._paineis.values():
            painel.op = ops.get(painel.label)
            self._acionar(painel)

    def status(self) -> dict[str, dict]:
        """{label: situação} dos painéis no ar. Ler o crachá e não conseguir responder não é estar conectado."""
        return {p.label: {"situacao": "sem_resposta" if (p.falha or p.op_falha) and p.situacao == "conectado"
                          else p.situacao,
                          "detalhe": p.detalhe or p.falha or p.op_falha, "desde_ms": p.desde_ms,
                          "respondidos": p.respondidos, "sem_cadastro": p.sem_cadastro, "ultimo": p.ultimo,
                          "aviso": p.aviso}
                for p in self._paineis.values()}

    # --------------------------------------------------------- um painel
    async def _manter(self, acesso: Acesso, painel: _Painel) -> None:
        """Conecta e reconecta. Login recusado também tenta de novo: com a plataforma
        reiniciando, o broker recusa até o token certo."""
        painel.marcar("conectando")
        espera = ESPERA_MIN_S
        while True:
            inicio = time.monotonic()
            try:
                await self._atender(acesso, painel)
            except Exception as e:                       # o cancelamento passa direto
                painel.marcar(*_explicar(e, acesso))
            if time.monotonic() - inicio > ESPERA_MAX_S:
                espera = ESPERA_MIN_S                    # estava estável: volta a tentar logo
            await asyncio.sleep(espera * random.uniform(1, 1.3))     # nem todos os painéis de uma vez
            espera = min(espera * 2, ESPERA_MAX_S)

    async def _atender(self, acesso: Acesso, painel: _Painel) -> None:
        """Do login até a conexão cair. Só termina com exceção."""
        if not acesso.tls and not rede_local(acesso.host):
            raise ErroMqtt("Sem TLS só na rede local.")
        conexao = await ConexaoMqtt.abrir(acesso.host, acesso.porta, client_id=acesso.client_id,
                                          usuario=acesso.usuario, senha=acesso.senha,
                                          tls=self._tls if acesso.tls else None)
        ouvir = {topico(painel.label, VAR_CRACHA): self._cracha_lido,
                 topico(painel.label, op_completa.VAR_OP): self._op_lida,
                 topico(painel.label, op_completa.VAR_STATUS): self._status_lido}
        try:
            try:
                for assunto in ouvir:
                    await conexao.assinar(assunto)
            except ErroMqtt as e:                        # o EMQX da plataforma nega derrubando a conexão
                raise _SemPermissao from e
            painel.marcar("conectado")
            painel.conexao = conexao
            painel.esquecer_op()
            self._acionar(painel)                        # o que a queda anterior deixou sem resposta
            while True:
                msg = await conexao.receber()
                if msg.topico in ouvir and not msg.retida:           # retida é releitura do passado
                    ouvir[msg.topico](painel, msg.corpo)
        finally:
            painel.conexao = None
            if painel.tarefa:
                painel.tarefa.cancel()
                painel.tarefa = None
            await conexao.fechar()

    def _cracha_lido(self, painel: _Painel, corpo: bytes) -> None:
        matricula = ler_cracha(corpo)
        if matricula is None or len(painel.pendentes) >= PENDENTES_MAX:
            log.warning("Crachá ignorado no painel %s: %s", painel.label,
                        "mensagem sem matrícula" if matricula is None else "fila cheia")
            return
        painel.pendentes.append(matricula)
        self._acionar(painel)

    def _op_lida(self, painel: _Painel, corpo: bytes) -> None:
        painel.cartao_op = ler_cartao(corpo, op_completa.VAR_OP)
        self._acionar(painel)

    def _status_lido(self, painel: _Painel, corpo: bytes) -> None:
        """O painel voltou, e o aviso que saiu com ele fora se perdeu. Ele publica isto um pouco
        antes de assinar: esquecer já deixaria a repetição se perder também."""
        if op_completa.ligou(corpo):
            asyncio.get_running_loop().call_later(ESPERA_ASSINAR_S, painel.esquecer_op)

    def _acionar(self, painel: _Painel) -> None:
        if painel.conexao and painel.falta_dizer() and (painel.tarefa is None or painel.tarefa.done()):
            painel.tarefa = asyncio.create_task(self._responder(painel.conexao, painel))

    async def _responder(self, conexao: ConexaoMqtt, painel: _Painel) -> None:
        """Diz ao painel o que falta, com o respiro entre uma mensagem e outra: primeiro os
        nomes, na ordem dos crachás, e depois a OP."""
        try:
            while painel.falta_dizer():
                await asyncio.sleep(max(0.0, painel.livre_em - time.monotonic()))
                if painel.pendentes:
                    await self._dizer_nome(conexao, painel)
                elif painel.cartao_op is not None:
                    numero, painel.cartao_op = painel.cartao_op, None
                    op = await asyncio.to_thread(self._op_do_cartao, painel.label, numero)
                    if op:
                        await self._dizer_op(conexao, painel, op)
                    painel.esquecer_op()                 # as peças que o painel fechou com o cartão vêm na coleta
                elif painel.op is not None:
                    await self._dizer_op(conexao, painel, painel.op)
        except Exception as e:
            conexao.derrubar(e)

    async def _dizer_nome(self, conexao: ConexaoMqtt, painel: _Painel) -> None:
        """O crachá só sai da fila depois que o broker confirmou a resposta."""
        matricula = painel.pendentes[0]
        painel.tentativas += 1
        try:
            nome = await asyncio.to_thread(self._consultar, matricula)
            await conexao.publicar(topico(painel.label, VAR_NOME), montar_resposta(matricula, nome))
        except Exception as e:
            if painel.tentativas >= TENTATIVAS:
                painel.pendentes.popleft()
                painel.tentativas = 0
                painel.falha = "Um crachá ficou sem resposta: " + (
                    "o servidor derrubou a conexão ao receber o nome. Confira se o token é deste painel."
                    if isinstance(e, (ErroMqtt, OSError)) else "o cadastro de funcionários não respondeu.")
                log.warning("Painel %s: crachá sem resposta depois de %d tentativas (%s)",
                            painel.label, TENTATIVAS, type(e).__name__)
            raise
        painel.livre_em = time.monotonic() + ESPACO_S
        painel.pendentes.popleft()
        painel.tentativas, painel.falha = 0, ""
        painel.respondidos += 1
        painel.sem_cadastro += not nome
        painel.ultimo = {"ts_ms": agora_ms(), "matricula": matricula, "encontrado": bool(nome)}

    async def _dizer_op(self, conexao: ConexaoMqtt, painel: _Painel, op: Situacao) -> None:
        """Se não sair, não insiste aqui, para não atrasar os nomes: a próxima coleta tenta de novo."""
        painel.op_tentativas += 1
        try:
            await conexao.publicar(topico(painel.label, op_completa.VAR_COMPLETA), op_completa.montar_aviso(op))
        except Exception as e:
            if painel.op_tentativas >= TENTATIVAS:
                painel.op_falha = ("O aviso de OP completa não está saindo: o servidor derruba a conexão ao recebê-lo. "
                                   "Confira se o token é deste painel.")
                log.warning("Painel %s: aviso de OP não saiu em %d tentativas (%s)",
                            painel.label, painel.op_tentativas, type(e).__name__)
            raise
        painel.livre_em = time.monotonic() + ESPACO_S
        painel.op_dita, painel.op_tentativas, painel.op_falha = op, 0, ""
        painel.aviso = {"ts_ms": agora_ms(), "op": op.numero, "planejado": op.planejado, "boas": op.boas,
                        "completa": op.completa}


respondedor = Respondedor()
