"""Cliente MQTT 3.1.1 enxuto: asyncio e só a biblioteca padrão.

Cobre o que o Nexus usa: entrar com usuário e senha (com ou sem TLS), sessão guardada
no broker, assinar, receber e publicar com confirmação (QoS 1). O resto do protocolo
(QoS 2, testamento, MQTT 5) fica de fora. Roda no laço do próprio app, sem uma thread
por conexão.

Publicar é sempre SEM retenção, e de propósito não há opção para isso: mensagem retida
volta a ser entregue toda vez que o equipamento reconecta.
"""
from __future__ import annotations

import asyncio
import ssl
from dataclasses import dataclass

import certifi

CONNECT, CONNACK, PUBLISH, PUBACK, SUBSCRIBE, SUBACK, PINGREQ, DISCONNECT = 1, 2, 3, 4, 8, 9, 12, 14
PACOTE_MAX = 1024 * 1024


class ErroMqtt(Exception):
    """O broker encerrou a conexão, parou de responder ou mandou algo inesperado."""


class LoginRecusado(ErroMqtt):
    """O broker respondeu, mas não aceitou o usuário e a senha."""


@dataclass(frozen=True)
class Mensagem:
    topico: str
    corpo: bytes
    retida: bool             # True = guardada no broker e entregue ao assinar: não é um evento novo


def contexto_tls() -> ssl.SSLContext:
    """Confere o certificado e o nome do servidor. Carregar as raízes é caro: guarde o
    resultado e use em todas as conexões."""
    return ssl.create_default_context(cafile=certifi.where())


def _texto(s: str) -> bytes:
    b = s.encode("utf-8")
    return len(b).to_bytes(2, "big") + b


def _tamanho(n: int) -> bytes:
    """Tamanho do pacote: 7 bits por byte, com o bit alto avisando que continua."""
    out = bytearray()
    while True:
        n, resto = divmod(n, 128)
        out.append(resto | (0x80 if n else 0))
        if not n:
            return bytes(out)


class ConexaoMqtt:
    """Uma conexão já autenticada. Caiu, acabou: quem usa abre outra."""

    def __init__(self, leitor: asyncio.StreamReader, escritor: asyncio.StreamWriter, keepalive_s: float) -> None:
        self._leitor, self._escritor = leitor, escritor
        self._keepalive_s = keepalive_s
        self._ultimo_id = 0
        self._confirmacoes: dict[tuple[int, int], asyncio.Future] = {}
        self._chegadas: asyncio.Queue[Mensagem | None] = asyncio.Queue()
        self._ultima_chegada = asyncio.get_running_loop().time()
        self._erro: Exception | None = None
        self._tarefas: list[asyncio.Task] = []

    @classmethod
    async def abrir(cls, host: str, porta: int, *, client_id: str, usuario: str, senha: str,
                    tls: ssl.SSLContext | None = None, keepalive_s: float = 30, prazo_s: float = 15) -> ConexaoMqtt:
        """Conecta e faz o login. A sessão fica guardada no broker (clean session = 0): o que
        for publicado enquanto o app estiver fora chega quando ele voltar com o mesmo client_id."""
        async with asyncio.timeout(prazo_s):
            leitor, escritor = await asyncio.open_connection(
                host, porta, ssl=tls, server_hostname=host if tls else None)
            conexao = cls(leitor, escritor, keepalive_s)
            try:
                marcas = 0b1100_0000                                  # com usuário e senha; sessão guardada
                conexao._enviar(CONNECT, 0, _texto("MQTT") + bytes([4, marcas])
                                + max(1, int(keepalive_s)).to_bytes(2, "big")
                                + _texto(client_id) + _texto(usuario) + _texto(senha))
                tipo, _, corpo = await conexao._ler()
                if tipo != CONNACK or len(corpo) != 2:
                    raise ErroMqtt("O servidor não respondeu como um broker MQTT.")
                if corpo[1] in (4, 5):
                    raise LoginRecusado("O broker não aceitou o usuário e a senha.")
                if corpo[1]:
                    raise ErroMqtt(f"O broker recusou a conexão (código {corpo[1]}).")
            except BaseException:
                escritor.close()
                raise
        conexao._tarefas = [asyncio.create_task(conexao._escutar()), asyncio.create_task(conexao._dar_sinal_de_vida())]
        return conexao

    # ---------------------------------------------------------------- uso
    async def assinar(self, topico: str) -> None:
        """Assina em QoS 1. Negado é ErroMqtt: uns brokers respondem que não, outros derrubam."""
        if (await self._pedir(SUBSCRIBE, b"", _texto(topico) + b"\x01", SUBACK))[:1] != b"\x01":
            raise ErroMqtt("O broker negou a assinatura.")

    async def publicar(self, topico: str, corpo: bytes) -> None:
        """QoS 1, sem retenção. Só volta depois que o broker confirmou."""
        await self._pedir(PUBLISH, _texto(topico), corpo, PUBACK)

    async def receber(self) -> Mensagem:
        """Próxima mensagem. Se a conexão caiu, entrega antes o que já tinha chegado."""
        msg = await self._chegadas.get()
        if msg is None:
            self._chegadas.put_nowait(None)
            raise self._erro or ErroMqtt("Conexão encerrada.")
        return msg

    def derrubar(self, erro: Exception) -> None:
        """Dá a conexão por perdida: `receber` e quem espera confirmação recebem o erro."""
        if self._erro is not None:
            return
        self._erro = erro
        for futuro in self._confirmacoes.values():
            if not futuro.done():
                futuro.set_exception(erro)
        self._chegadas.put_nowait(None)
        self._escritor.close()

    async def fechar(self) -> None:
        for tarefa in self._tarefas:
            tarefa.cancel()
        await asyncio.gather(*self._tarefas, return_exceptions=True)
        if self._erro is None:
            self._enviar(DISCONNECT, 0, b"")
            self.derrubar(ErroMqtt("Conexão encerrada."))
        try:
            async with asyncio.timeout(3):
                await self._escritor.wait_closed()
        except OSError:                                               # inclui o prazo estourado
            pass

    # ---------------------------------------------------------------- pacotes
    def _enviar(self, tipo: int, marcas: int, corpo: bytes) -> None:
        if self._erro is not None:
            raise self._erro
        self._escritor.write(bytes([tipo << 4 | marcas]) + _tamanho(len(corpo)) + corpo)

    async def _pedir(self, tipo: int, antes: bytes, depois: bytes, confirmacao: int, prazo_s: float = 10) -> bytes:
        """Manda um pacote numerado e espera a confirmação dele."""
        self._ultimo_id = self._ultimo_id % 65535 + 1
        chave = (confirmacao, self._ultimo_id)
        futuro = self._confirmacoes[chave] = asyncio.get_running_loop().create_future()
        try:
            self._enviar(tipo, 0b0010, antes + self._ultimo_id.to_bytes(2, "big") + depois)
            async with asyncio.timeout(prazo_s):
                await self._escritor.drain()
                return await futuro
        except TimeoutError:
            raise ErroMqtt("O broker não confirmou a tempo.") from None
        finally:
            del self._confirmacoes[chave]

    async def _ler(self) -> tuple[int, int, bytes]:
        try:
            cabecalho = (await self._leitor.readexactly(1))[0]
            tamanho = desloca = 0
            while True:
                byte = (await self._leitor.readexactly(1))[0]
                tamanho |= (byte & 0x7F) << desloca
                desloca += 7
                if not byte & 0x80:
                    break
                if desloca > 21:
                    raise ErroMqtt("O servidor não respondeu como um broker MQTT.")
            if tamanho > PACOTE_MAX:
                raise ErroMqtt("O broker mandou uma mensagem grande demais.")
            return cabecalho >> 4, cabecalho & 0x0F, await self._leitor.readexactly(tamanho)
        except asyncio.IncompleteReadError:
            raise ErroMqtt("O broker encerrou a conexão.") from None

    async def _escutar(self) -> None:
        try:
            while True:
                tipo, marcas, corpo = await self._ler()
                self._ultima_chegada = asyncio.get_running_loop().time()
                if tipo == PUBLISH:
                    self._chegou(marcas, corpo)
                elif tipo in (PUBACK, SUBACK):
                    futuro = self._confirmacoes.get((tipo, int.from_bytes(corpo[:2], "big")))
                    if futuro and not futuro.done():
                        futuro.set_result(corpo[2:])
                # o que sobra é a resposta ao sinal de vida: já contou como chegada
        except Exception as e:                                        # rede, TLS ou pacote ilegível
            self.derrubar(e)

    def _chegou(self, marcas: int, corpo: bytes) -> None:
        fim = 2 + int.from_bytes(corpo[:2], "big")
        topico, resto = corpo[2:fim].decode("utf-8"), corpo[fim:]
        if marcas >> 1 & 0b11:                                        # QoS 1: confirma
            self._enviar(PUBACK, 0, resto[:2])
            resto = resto[2:]
        self._chegadas.put_nowait(Mensagem(topico, resto, bool(marcas & 1)))

    async def _dar_sinal_de_vida(self) -> None:
        """Pinga o broker e percebe a conexão morta que o sistema ainda acha aberta."""
        agora = asyncio.get_running_loop().time
        try:
            while True:
                await asyncio.sleep(self._keepalive_s / 2)
                if agora() - self._ultima_chegada > self._keepalive_s * 1.5:
                    raise ErroMqtt("O broker parou de responder.")
                self._enviar(PINGREQ, 0, b"")
                await self._escritor.drain()
        except Exception as e:
            self.derrubar(e)
