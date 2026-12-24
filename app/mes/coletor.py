"""Coletor: busca os pontos novos na plataforma IoT (o jkcontrol.online ou a
instalação local dela) e entrega à ingestão.

Roda como tarefa em segundo plano dentro do próprio app (um único processo
uvicorn — não usar --workers > 1, senão haveria dois coletores).

Estratégia:
- Cada passada começa por uma consulta leve que diz, de todos os dispositivos da
  conta, quando cada variável publicou pela última vez. Depois é uma consulta por
  (máquina, variável), poucas em paralelo e só das que podem ter leitura nova.
- Falha da rede ou da plataforma interrompe a passada e o cursor não anda: a
  próxima recomeça do mesmo ponto. Uma queda de horas não deixa buraco.

Cada passada refaz os últimos minutos (sobreposição) para pegar pontos que
chegaram atrasados; a ingestão é idempotente, então isso não duplica nada.
Na ativação (ou depois de o app ficar desligado), a lacuna é percorrida em
fatias de 6 h — é o "histórico inicial". Dispositivo novo na conta vira máquina
sozinho quando publica o primeiro ciclo, e traz o mesmo histórico, só o dele.
"""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

from app.clients import make_client
from app.config import settings
from app.mes import cadastros, config, ingestao, ordens
from app.mes.db import agora_ms, get_conn
from app.mes.ingestao import Opcoes, Ponto, Resumo

log = logging.getLogger("mes.coletor")

SOBREPOSICAO_MS = 10 * 60 * 1000
FATIA_MS = 6 * 3600 * 1000           # histórico em fatias de 6 h
CONSULTAS_EM_PARALELO = 4
PAUSA_ENTRE_FATIAS_S = 0.3
FAXINA_A_CADA_S = 3600
DIA_MS = 86400 * 1000
# Até onde olhar para achar o estado anterior ao histórico (última cavidade, base do
# contador, se a máquina já estava parada...)
SEMENTE_DIAS = 400
# Dispositivo sem ciclo há mais que isso não vira máquina: entra quando voltar a publicar
CALADO_DIAS = 30
CHAVE_ENTRANDO = "coletor_entrando"  # config: ids das máquinas que ainda vão trazer o histórico


class Coletor:
    def __init__(self) -> None:
        self._tarefa: asyncio.Task | None = None
        self._trava = asyncio.Lock()
        self._acordar = asyncio.Event()
        # {(dispositivo, variável): última leitura} na passada anterior que terminou bem
        self._vistas: dict[tuple[str, str], int] = {}
        self._ultima_faxina = 0.0
        self._ultimo_expurgo_dia = -1     # retenção dos ciclos brutos: 1x por dia
        self.fase = "parado"             # parado | historico | ao_vivo | erro
        self.progresso = 0.0             # 0..1 durante o histórico
        self.ultimo_ok_ms: int | None = None
        self.ultimo_erro = ""
        self.ultimo_erro_ms: int | None = None
        self.ultima_passada: dict = {}
        self.acumulado = Resumo()

    # ------------------------------------------------------------ ciclo de vida
    def iniciar(self) -> None:
        if self._tarefa is None or self._tarefa.done():
            self._tarefa = asyncio.create_task(self._laco(), name="mes-coletor")

    async def parar(self) -> None:
        if self._tarefa and not self._tarefa.done():
            self._tarefa.cancel()
            try:
                await self._tarefa
            except (asyncio.CancelledError, Exception):
                pass
        self._tarefa = None

    def acordar(self) -> None:
        """Antecipa a próxima passada (ex.: logo após ativar o MES)."""
        self._acordar.set()

    async def _laco(self) -> None:
        await asyncio.sleep(2)           # deixa o app terminar de subir
        while True:
            intervalo = max(15, config.get_int("intervalo_s", 60))
            try:
                await self.passada()
                await self._estoque()
                await self._faxina()
            except asyncio.CancelledError:
                raise
            except Exception as e:       # nunca derruba o laço
                self._registrar_erro(e)
            self._acordar.clear()
            try:
                await asyncio.wait_for(self._acordar.wait(), timeout=intervalo)
            except asyncio.TimeoutError:
                pass

    async def _estoque(self) -> None:
        """Baixa automática do estoque pela produção (módulo Estoque)."""
        from app.modulos import registro
        if not registro.liberado("estoque", escrita=True):
            return
        from app.mes import estoque
        n = await asyncio.to_thread(estoque.sincronizar)
        if n:
            log.info("Estoque: %d movimento(s) lançado(s) pela produção", n)

    async def _faxina(self) -> None:
        """Tarefas de hora em hora: concluir OPs que não voltaram à máquina."""
        if time.monotonic() - self._ultima_faxina < FAXINA_A_CADA_S:
            return
        self._ultima_faxina = time.monotonic()
        from app import auditoria
        await asyncio.to_thread(auditoria.limpar_antigos)
        hoje = agora_ms() // 86_400_000
        if self._ultimo_expurgo_dia != hoje:
            from app.mes import retencao
            self._ultimo_expurgo_dia = hoje
            await asyncio.to_thread(retencao.expurgar)
            await asyncio.to_thread(retencao.expurgar_processo)
            await asyncio.to_thread(retencao.expurgar_leituras_extrusao)
        dias = config.get_int("auto_concluir_dias", 0)
        if dias > 0 and config.mes_ativo():
            n = await asyncio.to_thread(ordens.encerrar_inativas, dias)
            if n:
                log.info("%d OP(s) encerrada(s) por inatividade", n)

    def _registrar_erro(self, e: Exception) -> None:
        self.fase = "erro"
        self.ultimo_erro = descrever_falha(e)[:300]
        self.ultimo_erro_ms = agora_ms()
        log.warning("Falha na coleta: %s: %s", type(e).__name__, e)

    def status(self) -> dict:
        return {
            "ativo": config.mes_ativo(),
            "permitido": config.coletor_permitido(),
            "rodando": bool(self._tarefa and not self._tarefa.done()),
            "fase": self.fase,
            "progresso": round(self.progresso, 3),
            "ultimo_ok_ms": self.ultimo_ok_ms,
            "ultimo_erro": self.ultimo_erro,
            "ultimo_erro_ms": self.ultimo_erro_ms,
            "cursor_ms": int(config.get("coletor_cursor_ms", "0") or 0) or None,
            "ultima_passada": self.ultima_passada,
            "acumulado": self.acumulado.as_dict(),
        }

    # ------------------------------------------------------------------ passada
    async def passada(self) -> Resumo | None:
        """Uma rodada completa de coleta. Devolve None se o MES não estiver ativo."""
        if not config.mes_ativo() or not config.coletor_permitido():
            self.fase = "parado"
            return None
        async with self._trava:
            return await self._passada()

    async def _passada(self) -> Resumo:
        cfg = config.todas()
        plataforma = cfg["plataforma"]

        def ativas() -> list[dict]:
            return [m for m in cadastros.listar_maquinas(so_ativas=True) if m["plataforma"] == plataforma]

        total = Resumo()
        agora, t0 = agora_ms(), time.monotonic()
        base_url, token = settings.platform(plataforma)
        if not token:
            raise RuntimeError(f"Token da plataforma '{plataforma}' não configurado no .env.")
        cliente = make_client(plataforma, base_url, token)
        ultimas = await cliente.ultimas_leituras()
        tipos = classificar(ultimas, cfg)
        novos = cadastros.ainda_fora(plataforma, [d for d, tipo in tipos.items() if tipo in MAQUINA])
        if novos:
            nomes = {d.get("label"): d.get("name") for d in await cliente.list_devices()}
            cadastrar_dispositivos(plataforma, [{"label": d, "name": nomes.get(d), "tipo": tipos[d]} for d in novos])
            log.info("Entraram no MES: %s", ", ".join(novos))
        maquinas = ativas()
        if not maquinas:
            self.fase, self.ultimo_ok_ms, self.ultimo_erro = "ao_vivo", agora_ms(), ""
            self.ultima_passada = {"aviso": "Nenhuma máquina ainda. A primeira entra sozinha quando o "
                                            "dispositivo dela publicar um ciclo."}
            return total
        maquinas = existentes(maquinas, ultimas, total)
        opcoes = Opcoes.da_config(cfg)
        variaveis = variaveis_da_passada(maquinas, opcoes.variaveis)
        turnos = cadastros.turnos_ativos()

        async def coletar(quais: list[dict], ini: int, fim: int, so_a_ultima: bool = False) -> None:
            series = await self._buscar(cliente, quais, variaveis, ultimas, ini, fim, so_a_ultima)
            total.somar(await asyncio.to_thread(self._gravar, quais, series, opcoes, turnos))

        cursor = int(cfg.get("coletor_cursor_ms") or 0)
        dias = max(0, int(float(cfg.get("backfill_dias") or 0)))
        historico = agora - max(dias * DIA_MS, SOBREPOSICAO_MS)      # com 0 dias, só os últimos minutos
        inicio = cursor - SOBREPOSICAO_MS if cursor > 0 else historico
        pendentes = _ids(config.get(CHAVE_ENTRANDO, ""))
        entrando = [m for m in maquinas if cursor <= 0 or m["id"] in pendentes]
        if len(entrando) == len(maquinas):       # todas novas: o tempo desde o cursor não é de nenhuma
            inicio = max(inicio, historico)

        # Um caminho só no tempo: parte do histórico de quem está entrando e, do ponto em que
        # a coleta estava (`inicio`) em diante, segue com todas. O cursor só anda nesse trecho.
        ini = origem = min(inicio, historico) if entrando else inicio
        self.fase = "historico" if entrando or agora - cursor > FATIA_MS else "ao_vivo"
        self.progresso = 0.0
        if entrando:                     # antes de tudo, o estado em que a máquina já estava
            await coletar(entrando, origem - SEMENTE_DIAS * DIA_MS, origem, so_a_ultima=True)
        while ini < agora:
            so_quem_entra = ini < inicio
            fim = min(ini + FATIA_MS, inicio if so_quem_entra else agora)
            await coletar(entrando if so_quem_entra else maquinas, ini, fim)
            if not so_quem_entra:
                config.set_("coletor_cursor_ms", fim)
            self.progresso = (fim - origem) / (agora - origem)
            ini = fim
            if ini < agora:
                await asyncio.sleep(PAUSA_ENTRE_FATIAS_S)
        if entrando:                     # quem está inativa continua anotada, para quando for ativada
            config.set_(CHAVE_ENTRANDO, _texto(_ids(config.get(CHAVE_ENTRANDO, "")) - {m["id"] for m in entrando}))

        coletadas = {m["codigo"].lower() for m in maquinas}
        self._vistas = {(d, v): ts for d, lidas in ultimas.items() if d.lower() in coletadas
                        for v, ts in lidas.items()}
        self.fase, self.progresso = "ao_vivo", 1.0
        self.ultimo_ok_ms = agora_ms()
        self.ultimo_erro = "; ".join(total.erros[:3])
        self.ultima_passada = {**total.as_dict(), "duracao_s": round(time.monotonic() - t0, 1)}
        self.acumulado.somar(total)
        self.acumulado.erros = self.acumulado.erros[-20:]
        return total

    # -------------------------------------------------------------------- busca
    async def _buscar(self, cliente, maquinas: list[dict], variaveis: dict[str, str],
                      ultimas: dict[str, dict[str, int]], ini_ms: int, fim_ms: int,
                      so_a_ultima: bool = False) -> dict[int, dict[str, list[Ponto]]]:
        """{maquina_id: {papel: [pontos]}} da janela; com `so_a_ultima`, só a leitura mais
        recente dela (o estado anterior ao histórico: base do contador, cavidades, se a
        máquina já estava parada).

        A primeira falha cancela as outras consultas e sobe. Engolir o erro aqui faria o
        cursor andar por cima do que não veio — e a leitura estaria perdida."""
        semaforo = asyncio.Semaphore(CONSULTAS_EM_PARALELO)
        out: dict[int, dict[str, list[Ponto]]] = {m["id"]: {} for m in maquinas}
        labels = {label.lower(): label for label in ultimas}

        async def uma(maquina_id: int, papel: str, dispositivo: str, label: str) -> None:
            async with semaforo:
                if so_a_ultima:
                    pontos = await cliente.get_values(dispositivo, label, ini_ms, fim_ms, 1)
                else:                    # a janela inteira: a rota corta nas leituras mais recentes
                    pontos = await cliente.get_values_completos(dispositivo, label, ini_ms, fim_ms)
            out[maquina_id][papel] = [Ponto(p.timestamp_ms, p.value, p.context) for p in pontos]

        try:
            async with asyncio.TaskGroup() as grupo:
                for m in maquinas:
                    dispositivo = labels[m["codigo"].lower()]
                    papeis = papeis_da_maquina(m)            # cada tipo de máquina pede só os seus
                    for papel, label in variaveis.items():
                        if _coleta(papel, papeis) and self._pode_ter_leitura(
                                dispositivo, label, ultimas[dispositivo].get(label), ini_ms):
                            grupo.create_task(uma(m["id"], papel, dispositivo, label))
        except ExceptionGroup as g:
            raise g.exceptions[0] from None
        return out

    def _pode_ter_leitura(self, dispositivo: str, label: str, ultima_ms: int | None, ini_ms: int) -> bool:
        """Vale a pena consultar? Não, se a variável nunca publicou, ou se a última leitura é
        de antes da janela e já era a última na passada anterior.

        A comparação com a passada anterior é pelo dispositivo que manda a hora própria:
        a leitura atrasada que chega por último esconde, na listagem, a mais nova."""
        if ultima_ms is None:
            return False
        return ultima_ms >= ini_ms or self._vistas.get((dispositivo, label)) != ultima_ms

    # ------------------------------------------------------------------ gravação
    @staticmethod
    def _gravar(maquinas: list[dict], series: dict[int, dict[str, list[Ponto]]],
                opcoes: Opcoes, turnos: list) -> Resumo:
        """Roda em thread: uma transação por máquina, e a falha de uma não barra as outras."""
        total = Resumo()
        for maquina in maquinas:
            dados = series.get(maquina["id"]) or {}
            if not any(dados.values()):
                continue
            try:
                with get_conn() as c:
                    total.somar(ingestao.processar_maquina(c, maquina, dados, opcoes, turnos))
            except Exception as e:
                log.exception("Falha ao ingerir %s", maquina["codigo"])
                total.erros.append(f"{maquina['codigo']}: {type(e).__name__}: {e}"[:200])
        return total


coletor = Coletor()


def _ids(texto: str) -> set[int]:
    return {int(i) for i in texto.split(",") if i.strip().isdigit()}


def _texto(ids: set[int]) -> str:
    return ",".join(map(str, sorted(ids)))


def anotar_entrada(ids) -> None:
    """Máquinas que passam a ser coletadas agora: a próxima passada traz o histórico delas."""
    if ids:
        config.set_(CHAVE_ENTRANDO, _texto(_ids(config.get(CHAVE_ENTRANDO, "")) | set(ids)))


def existentes(maquinas: list[dict], ultimas: dict[str, dict[str, int]], resumo: Resumo) -> list[dict]:
    """As máquinas que têm dispositivo na conta; as outras saem no aviso da coleta.

    Nenhuma ter é outra coisa: token de outra conta ou endereço errado. Aí a passada para,
    para o cursor não andar enquanto isso."""
    na_conta = {label.lower() for label in ultimas}
    achadas = [m for m in maquinas if m["codigo"].lower() in na_conta]
    if not achadas:
        raise RuntimeError("Nenhuma das máquinas ativas existe na conta da plataforma. Confira o token e "
                           "o endereço no .env.")
    resumo.erros.extend(f"{m['codigo']}: não existe na plataforma" for m in maquinas
                        if m["codigo"].lower() not in na_conta)
    return achadas


def descrever_falha(e: Exception) -> str:
    """A falha da coleta em palavras do gestor. O que não é da rede sai como veio."""
    if isinstance(e, httpx.HTTPStatusError):
        codigo = e.response.status_code
        if codigo in (401, 403):
            return f"A plataforma recusou o token (HTTP {codigo}). Confira JKCONTROL_TOKEN no .env."
        return f"A plataforma respondeu com erro (HTTP {codigo}). A coleta continua de onde parou assim que ela voltar."
    if isinstance(e, httpx.TransportError):
        return "Sem resposta da plataforma. A coleta continua de onde parou assim que a conexão voltar."
    if isinstance(e, RuntimeError):
        return str(e)
    return f"{type(e).__name__}: {e}"


# --------------------------------------------------------- papéis por tipo de máquina
def papeis_da_maquina(maquina: dict) -> frozenset[str]:
    """O que pedir à plataforma para esta máquina. Extrusora: rotação e cartões; injetora:
    os papéis de sempre. (O Processo e receitas vale para as duas.)"""
    from app.mes import extrusao
    if extrusao.eh_extrusora(maquina):
        return frozenset(extrusao.papeis(maquina))
    return frozenset(ingestao.PAPEIS)


def _coleta(papel: str, papeis: frozenset[str]) -> bool:
    from app.mes import processo
    return papel in papeis or papel.startswith(processo.PREFIXO_PAPEL)


def variaveis_da_passada(maquinas: list[dict], variaveis: dict[str, str]) -> dict[str, str]:
    """Só os labels de que alguma máquina ativa precisa."""
    papeis = frozenset().union(*(papeis_da_maquina(m) for m in maquinas))
    return {papel: label for papel, label in variaveis.items() if _coleta(papel, papeis)}


# --------------------------------------------- dispositivos da conta e ativação do MES
MAQUINA = ("injetora", "rotacoes", "rpm")


def classificar(ultimas: dict[str, dict[str, int]], cfg: dict) -> dict[str, str]:
    """O que cada dispositivo da conta é para o MES, pelo que publica: {label: tipo}.

    'injetora' publica o ciclo; 'rotacoes' e 'rpm', a rotação do motor da extrusora (só com o
    módulo Extrusão na licença); 'calado' já publicou, mas não nos últimos CALADO_DIAS; e
    'sem_ciclo' é o resto (esteira, gateway...)."""
    from app.modulos import registro
    sinais = {"injetora": cfg["var_ciclo"].strip()}
    if registro.liberado("extrusao", escrita=True):
        sinais |= {"rotacoes": cfg["var_rotacoes"].strip(), "rpm": cfg["var_rpm"].strip()}
    limite = agora_ms() - CALADO_DIAS * DIA_MS

    def tipo(lidas: dict[str, int]) -> str:
        achados = [t for t, label in sinais.items() if label in lidas]
        if not achados:
            return "sem_ciclo"
        return achados[0] if max(lidas[sinais[t]] for t in achados) >= limite else "calado"
    return {d: tipo(lidas) for d, lidas in ultimas.items()}


async def reconhecer_conta(plataforma: str) -> dict:
    """Olha a conta na plataforma e diz o que o MES consegue coletar dela: o que cada
    dispositivo é e quais variáveis (por papel) estão publicadas."""
    base_url, token = settings.platform(plataforma)
    if not token:
        raise ValueError(f"Token da plataforma '{plataforma}' não configurado no .env.")
    cliente = make_client(plataforma, base_url, token)
    dispositivos = [d for d in await cliente.list_devices() if d.get("label")]
    if not dispositivos:
        raise ValueError("A conta ainda não tem nenhum dispositivo. Crie o primeiro na plataforma, "
                         "ou confira se o token é da empresa certa.")
    ultimas = await cliente.ultimas_leituras()
    publicadas = set().union(*ultimas.values())

    cfg = config.todas()
    papeis = {}
    for papel, chave in config.PAPEL_PARA_CONFIG.items():
        label = cfg.get(chave, "").strip()
        if label and label not in publicadas:
            # o label padrão não existe nesta conta: outro firmware pode usar outro nome
            label = next((alt for alt in config.ALTERNATIVAS.get(chave, []) if alt in publicadas), label)
        papeis[papel] = {
            "chave": chave, "descricao": config.DESCRICOES.get(chave, papel),
            "label": label, "existe": label in publicadas,
            "maquinas": sum(1 for lidas in ultimas.values() if label in lidas),
        }
    tipos = classificar(ultimas, cfg)
    return {
        "plataforma": plataforma,
        "dispositivos": [{"label": d["label"], "name": d.get("name") or d["label"],
                          "tipo": tipos.get(d["label"], "sem_ciclo")} for d in dispositivos],
        "papeis": papeis,
    }


def cadastrar_dispositivos(plataforma: str, dispositivos: list[dict]) -> dict:
    """Quem publica o ciclo (ou a rotação do motor) vira máquina, e a próxima passada traz o
    histórico dela. Os outros ficam de fora."""
    def coletadas() -> set[int]:
        return {m["id"] for m in cadastros.listar_maquinas(so_ativas=True) if m["plataforma"] == plataforma}

    antes = coletadas()
    entram = [d for d in dispositivos if d["tipo"] in MAQUINA]
    sairam = cadastros.trocar_de_origem(plataforma, [d["label"] for d in entram])
    cadastros.sincronizar_maquinas(plataforma, entram)
    cadastros.marcar_extrusoras(plataforma, {d["label"]: d["tipo"] for d in entram if d["tipo"] != "injetora"})
    agora = coletadas()
    anotar_entrada(agora - antes)
    calados = [d["label"] for d in dispositivos if d["tipo"] == "calado"]    # a que já é máquina fica
    return {"maquinas": len(agora), "novas": len(agora - antes), "sairam": sairam,
            "sem_ciclo": sum(1 for d in dispositivos if d["tipo"] == "sem_ciclo"),
            "calados": len(cadastros.ainda_fora(plataforma, calados))}


async def ativar_mes(plataforma: str) -> dict:
    """Liga o MES: cadastra os dispositivos da conta e dispara o histórico inicial."""
    conta = await reconhecer_conta(plataforma)
    for papel in conta["papeis"].values():
        if papel["existe"] and papel["label"] != config.get(papel["chave"]):
            config.set_(papel["chave"], papel["label"])      # ex.: contador 'producao' em vez de 'injecao_hora'
    resultado = cadastrar_dispositivos(plataforma, conta["dispositivos"])
    config.set_("plataforma", plataforma)
    config.set_("ativo", True)
    coletor.fase = "parado"              # "Começando…" na tela até a primeira passada
    coletor.iniciar()
    coletor.acordar()
    return resultado


def desativar_mes() -> None:
    """Pausa a coleta. Os dados já coletados ficam; ao reativar, a lacuna é preenchida."""
    config.set_("ativo", False)
