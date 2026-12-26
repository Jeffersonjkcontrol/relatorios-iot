"""Broker MQTT 3.1.1 mínimo para os testes, com as regras da jkcontrol.online:

- o usuário é o label do device, e cada um só publica e assina no próprio label;
- tópico negado derruba a conexão, sem resposta (`deny_action = disconnect` do EMQX);
- com a sessão guardada, o que chega com o cliente fora é entregue na volta.

Monta e lê os pacotes por conta própria, sem usar nada de app/clients/mqtt.py.
"""
import asyncio
import struct
import time


def _str(b, pos):
    n = struct.unpack_from(">H", b, pos)[0]
    return b[pos + 2:pos + 2 + n].decode(), pos + 2 + n


def _pacote(cabecalho, corpo):
    assert len(corpo) < 16384
    n = len(corpo)
    return bytes([cabecalho]) + (bytes([n]) if n < 128 else bytes([n % 128 | 128, n // 128])) + corpo


class Broker:
    def __init__(self, logins, tls=None, porta=0):
        self.logins, self.tls, self.porta = dict(logins), tls, porta
        self.sessoes = {}             # client_id -> {"assina": set, "fila": list, "escritor": ... | None, "usuario": ...}
        self.logins_feitos = []       # (client_id, usuario, sessao_limpa)
        self.publicadas = []          # (instante, usuario, tópico, corpo, qos, retida)
        self.negar_publicacao = False  # True nega tudo; o nome de uma variável, só ela
        self.negadas = 0
        self._n = 0

    async def __aenter__(self):
        self._servidor = await asyncio.start_server(self._cliente, "127.0.0.1", self.porta, ssl=self.tls)
        self.porta = self._servidor.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self._servidor.close()
        self.derrubar_todos()
        await asyncio.sleep(0)

    def derrubar_todos(self):
        for s in self.sessoes.values():
            if s["escritor"]:
                s["escritor"].close()

    # --- o que o teste usa no papel do painel
    def painel_publica(self, topico, corpo, qos=0, retida=False):
        for s in self.sessoes.values():
            if topico in s["assina"]:
                self.entregar(s, topico, corpo, qos, retida)

    def entregar(self, sessao, topico, corpo, qos=0, retida=False):
        if sessao["escritor"] is None:
            sessao["fila"].append((topico, corpo, qos))
            return
        t = topico.encode()
        self._n += 1
        sessao["escritor"].write(_pacote(0x30 | qos << 1 | retida, struct.pack(">H", len(t)) + t
                                         + (struct.pack(">H", self._n) if qos else b"") + corpo))

    async def respostas(self, quantas, prazo=3.0):
        """Espera chegarem `quantas` publicações do Nexus."""
        fim = time.monotonic() + prazo
        while len(self.publicadas) < quantas and time.monotonic() < fim:
            await asyncio.sleep(0.005)
        return self.publicadas

    # --- protocolo
    @staticmethod
    async def _ler(leitor):
        cabecalho = (await leitor.readexactly(1))[0]
        tamanho = peso = 0
        while True:
            b = (await leitor.readexactly(1))[0]
            tamanho += (b & 127) * 128 ** peso
            peso += 1
            if b < 128:
                return cabecalho, await leitor.readexactly(tamanho)

    async def _cliente(self, leitor, escritor):
        sessao = None
        try:
            cabecalho, b = await self._ler(leitor)
            assert cabecalho == 0x10
            nome, pos = _str(b, 0)
            versao, marcas = b[pos], b[pos + 1]
            assert (nome, versao, marcas & 0b11000001) == ("MQTT", 4, 0b11000000)   # usuário, senha e bit reservado
            pos += 4
            client_id, pos = _str(b, pos)
            usuario, pos = _str(b, pos)
            senha, pos = _str(b, pos)
            assert pos == len(b)
            if self.logins.get(usuario) != senha:
                escritor.write(b"\x20\x02\x00\x05")
                return
            limpa = bool(marcas & 2)
            self.logins_feitos.append((client_id, usuario, limpa))
            guardada = None if limpa else self.sessoes.get(client_id)
            sessao = guardada or {"assina": set(), "fila": []}
            if guardada and guardada["escritor"]:
                guardada["escritor"].close()                                        # mesmo client_id: o novo assume
            sessao["escritor"], sessao["usuario"] = escritor, usuario
            self.sessoes[client_id] = sessao
            escritor.write(bytes([0x20, 2, 1 if guardada else 0, 0]))
            fila, sessao["fila"] = sessao["fila"], []
            for item in fila:
                self.entregar(sessao, *item)
            while True:
                cabecalho, b = await self._ler(leitor)
                tipo = cabecalho >> 4
                if tipo == 8:
                    assert cabecalho == 0x82
                    pos, codigos = 2, b""
                    while pos < len(b):
                        topico, pos = _str(b, pos)
                        if not topico.startswith(f"v1.6/devices/{usuario}/") or set(topico) & set("+#"):
                            return
                        sessao["assina"].add(topico)
                        codigos += bytes([b[pos]])
                        pos += 1
                    escritor.write(_pacote(0x90, b[:2] + codigos))
                elif tipo == 3:
                    qos, (topico, pos) = cabecalho >> 1 & 3, _str(b, 0)
                    if self.negar_publicacao in (True, topico.rsplit("/", 1)[-1]) \
                            or not topico.startswith(f"v1.6/devices/{usuario}/"):
                        self.negadas += 1
                        return
                    if qos:
                        escritor.write(b"\x40\x02" + b[pos:pos + 2])
                        pos += 2
                    self.publicadas.append((time.monotonic(), usuario, topico, b[pos:], qos, bool(cabecalho & 1)))
                elif tipo == 12:
                    escritor.write(b"\xd0\x00")
                elif tipo == 14:
                    return
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            if sessao and sessao["escritor"] is escritor:
                sessao["escritor"] = None
            escritor.close()
