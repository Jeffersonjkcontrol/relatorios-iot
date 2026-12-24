"""As máquinas do MES: quais dispositivos da conta entram, e o acesso do Nexus à plataforma e ao crachá.

Quem escolhe é o gestor, na lista de Configurações → Coleta MES. Dispositivo novo aparece lá e
espera: a conta também tem o que não é máquina (gateway, medidor de água, painel de bancada).

São duas chaves de API. A de leitura (VIEWER) lê as máquinas a cada minuto e fica guardada: vem do
.env ou é trocada na tela. Para responder o crachá, o Nexus precisa também de uma credencial em
cada dispositivo, que a plataforma só deixa criar com uma chave ADMIN. Essa apaga dispositivo, então
não fica guardada: chega do navegador, é usada e descartada, sem passar por banco, log, auditoria
ou resposta.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3

import httpx

from app.clients import make_client
from app.config import settings
from app.mes import cadastros, config, cracha, ordens
from app.mes.coletor import DIA_MS, anotar_entrada, coletor, descrever_falha, inicio_do_historico, recusou_a_chave
from app.mes.db import agora_ms, get_conn

log = logging.getLogger("mes.conta")

CALADO_DIAS = 30                     # sem ciclo há mais que isso, o "marcar todas" não marca
NOME_DO_ACESSO = "Nexus MES"         # como a credencial aparece na plataforma, com o código da instalação
ACESSOS_EM_PARALELO = 4


class SemChave(ValueError):
    pass


def _cliente(plataforma: str, chave: str = ""):
    base_url, em_uso = settings.platform(plataforma)
    if not (chave or em_uso):
        raise SemChave(config.SEM_CHAVE)
    return make_client(plataforma, base_url, chave or em_uso)


async def _da_plataforma(plataforma: str) -> list[dict]:
    conta = await _cliente(plataforma).conta()
    if not conta:
        raise ValueError("A conta ainda não tem nenhum dispositivo. Crie o primeiro na plataforma, "
                         "ou confira se a chave de leitura é da empresa certa.")
    return conta


def _ativas(plataforma: str) -> list[dict]:
    return [m for m in cadastros.listar_maquinas(so_ativas=True) if m["plataforma"] == plataforma]


# ------------------------------------------------------------- o que a conta tem
def _sinais(cfg: dict) -> dict[str, str]:
    """{tipo: variável} do que só máquina publica: o ciclo da injetora e, com o módulo Extrusão
    na licença, a rotação do motor da extrusora."""
    from app.modulos import registro
    sinais = {"injetora": cfg["var_ciclo"].strip()}
    if registro.liberado("extrusao", escrita=True):
        sinais |= {"rotacoes": cfg["var_rotacoes"].strip(), "rpm": cfg["var_rpm"].strip()}
    return sinais


def _reconhecer(leituras: dict[str, int], sinais: dict[str, str]) -> tuple[str, int | None]:
    """(tipo, último ciclo ou rotação) de um dispositivo, pelo que ele publica. Sem nada de
    máquina, ('', None)."""
    achados = [tipo for tipo, variavel in sinais.items() if variavel in leituras]
    return (achados[0], max(leituras[sinais[t]] for t in achados)) if achados else ("", None)


def _papeis(conta: list[dict], cfg: dict) -> dict[str, dict]:
    """Cada dado que o MES lê: a variável, se ela existe na conta e quantos dispositivos publicam."""
    publicadas = set().union(*(d["leituras"] for d in conta))
    papeis = {}
    for papel, chave in config.PAPEL_PARA_CONFIG.items():
        label = cfg.get(chave, "").strip()
        if label and label not in publicadas:
            # o label padrão não existe nesta conta: outro firmware pode usar outro nome
            label = next((alt for alt in config.ALTERNATIVAS.get(chave, []) if alt in publicadas), label)
        papeis[papel] = {
            "chave": chave, "descricao": config.DESCRICOES.get(chave, papel),
            "label": label, "existe": label in publicadas,
            "maquinas": sum(1 for d in conta if label in d["leituras"]),
        }
    return papeis


def _adotar_nomes(papeis: dict[str, dict]) -> None:
    """Ex.: o contador desta conta é 'producao', e não 'injecao_hora'."""
    for papel in papeis.values():
        if papel["existe"] and papel["label"] != config.get(papel["chave"]):
            config.set_(papel["chave"], papel["label"])


async def listar(plataforma: str) -> dict:
    """Os dispositivos da conta, com o que cada um publica e se já está no MES. No fim, a máquina
    que não existe mais na plataforma (apagada, ou com outro label), para o gestor poder tirar.

    Sem a plataforma, vêm só as máquinas do MES, que ainda dá para tirar, e o motivo em `erro`.
    `pede_chave`: a chave de leitura falta, ou a plataforma a recusa."""
    conta, erro, pede_chave = [], "", False
    try:
        conta = await _da_plataforma(plataforma)
    except (httpx.HTTPError, ValueError) as e:
        pede_chave = isinstance(e, SemChave) or recusou_a_chave(e)
        erro = str(e) if isinstance(e, ValueError) else descrever_falha(e)
        erro = erro.removesuffix(config.ONDE_COLAR).strip()        # quem lê já está nessa tela
    cfg = config.todas()
    sinais, limite = _sinais(cfg), agora_ms() - CALADO_DIAS * DIA_MS
    no_mes = {m["codigo"].lower(): m for m in _ativas(plataforma)}
    dispositivos = []
    for d in conta:
        tipo, ultimo = _reconhecer(d["leituras"], sinais)
        maquina = no_mes.pop(d["label"].lower(), None)
        dispositivos.append({
            "label": d["label"], "name": maquina["nome"] if maquina else d["name"], "tipo": tipo,
            "ultimo_ms": ultimo, "calado": ultimo is not None and ultimo < limite,
            "no_mes": maquina is not None, "existe": True})
    dispositivos += [{"label": m["codigo"], "name": m["nome"], "tipo": "", "ultimo_ms": None, "calado": False,
                      "no_mes": True, "existe": None if erro else False} for m in no_mes.values()]
    return {"dispositivos": dispositivos, "papeis": {} if erro else _papeis(conta, cfg),
            "erro": erro, "pede_chave": pede_chave}


# ------------------------------------------------------------- quem entra e quem sai
def incluir_maquinas(plataforma: str, dispositivos: list[dict]) -> list[int]:
    """Os dispositivos passam a ser máquinas, e a próxima passada da coleta traz o histórico
    deles. Devolve os ids dos que entraram agora.

    Quem já foi do MES volta com o nome e o histórico que tinha; também a máquina que era
    coletada de outra plataforma com o mesmo código."""
    cfg, agora, turnos = config.todas(), agora_ms(), cadastros.turnos_ativos()
    sinais, historico = _sinais(cfg), inicio_do_historico(agora, cfg)
    entraram = []
    with get_conn() as c:
        for d in dispositivos:
            publica = _reconhecer(d.get("leituras") or {}, sinais)[0]
            tipo, fonte = ("extrusora", publica) if publica in ("rpm", "rotacoes") else ("injetora", "rpm")
            m = c.execute("SELECT * FROM maquinas WHERE codigo = ? ORDER BY plataforma = ? DESC, atualizado_ms DESC "
                          "LIMIT 1", (d["label"], plataforma)).fetchone()
            if m is None:
                nome = str(d.get("name") or d["label"]).strip()[:120]
                entraram.append(c.execute(
                    "INSERT INTO maquinas (plataforma, codigo, nome, tipo, extr_fonte, criado_ms, atualizado_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (plataforma, d["label"], nome, tipo, fonte, agora, agora)).lastrowid)
                continue
            if m["ativo"] and m["plataforma"] == plataforma:
                continue
            if m["ativo"]:                       # ainda constava na origem anterior
                saiu = _coletado_ate()
                _sair(c, m, saiu, turnos)
            else:
                saiu = m["atualizado_ms"]
            if saiu < historico:                 # ficou fora mais tempo do que o histórico traz
                _encerrar_parada(c, m["id"], saiu)
            if tipo == "extrusora" and m["criado_ms"] == m["atualizado_ms"]:      # o gestor nunca editou
                c.execute("UPDATE maquinas SET tipo = 'extrusora', extr_fonte = ? WHERE id = ?", (fonte, m["id"]))
            c.execute("UPDATE maquinas SET plataforma = ?, ativo = 1, atualizado_ms = ? WHERE id = ?",
                      (plataforma, agora, m["id"]))
            entraram.append(m["id"])
    anotar_entrada(entraram)
    return entraram


def tirar_maquinas(plataforma: str, codigos: list[str], autor: str = "") -> int:
    """As máquinas saem dos painéis e param de ser coletadas; o histórico fica. Devolve quantas."""
    alvo = {c.lower() for c in codigos}
    saem = [m for m in _ativas(plataforma) if m["codigo"].lower() in alvo]
    ate, turnos = _coletado_ate(), cadastros.turnos_ativos()
    with get_conn() as c:
        for m in saem:
            _sair(c, m, ate, turnos, autor)
    return len(saem)


def _coletado_ate() -> int:
    """O instante a que a coleta chegou. Ligada, é agora há pouco; pausada, o dia em que parou."""
    return int(config.get("coletor_cursor_ms") or 0) or agora_ms()


def _sair(c: sqlite3.Connection, maquina, quando: int, turnos: list, autor: str = "") -> None:
    """`quando`: até onde ela foi coletada. A parada aberta não fecha aqui: se a máquina voltar
    logo, as leituras dizem quando acabou; se demorar, `incluir_maquinas` fecha neste instante."""
    c.execute("UPDATE maquinas SET ativo = 0, atualizado_ms = ? WHERE id = ?", (quando, maquina["id"]))
    ordens.pausar_na_maquina(c, maquina["id"], quando, turnos, autor, "a máquina saiu do MES")


def _encerrar_parada(c: sqlite3.Connection, maquina_id: int, fim_ms: int) -> None:
    """Fecha a parada que estava aberta quando a máquina saiu. Sem isso ela iria até a primeira
    leitura da volta, semanas depois, por cima do que a máquina produziu fora do MES."""
    ev = c.execute("SELECT id, inicio_ms FROM paradas WHERE maquina_id = ? AND fim_ms IS NULL",
                   (maquina_id,)).fetchone()
    if ev:
        fim = max(fim_ms, ev["inicio_ms"])
        c.execute("UPDATE paradas SET fim_ms = ? WHERE id = ?", (fim, ev["id"]))
        c.execute("INSERT OR IGNORE INTO sinais (maquina_id, variavel, ts_ms, valor) VALUES (?, 'parada', ?, 0)",
                  (maquina_id, fim))


async def escolher(plataforma: str, incluir: list[str], tirar: list[str], chave: str = "",
                   autor: str = "") -> dict:
    """Aplica a escolha do gestor. Com a chave ADMIN, cria também o acesso do crachá em toda
    máquina do MES que está sem.

    Acesso que não sai não desfaz a escolha: a máquina é coletada do mesmo jeito, o motivo volta
    na resposta e basta tentar de novo."""
    if chave:
        _conferir_formato(chave)
    conta = {d["label"].lower(): d for d in await _cliente(plataforma).conta()} if incluir or chave else {}
    sumiram = [label for label in incluir if label.lower() not in conta]
    if sumiram:
        raise ValueError(f"Não existe mais na plataforma: {', '.join(sumiram)}. Atualize a lista.")

    if incluir:
        _adotar_nomes(_papeis(list(conta.values()), config.todas()))
    sairam = tirar_maquinas(plataforma, tirar, autor)
    entraram = len(incluir_maquinas(plataforma, [conta[label.lower()] for label in incluir]))
    if entraram or sairam:
        log.info("Máquinas do MES: %d entraram, %d saíram", entraram, sairam)

    acessos = {"criados": 0, "falhas": [], "erro": ""}
    if chave:
        no_mes = [conta[m["codigo"].lower()]["label"] for m in _ativas(plataforma) if m["codigo"].lower() in conta]
        acessos = await _criar_acessos(_cliente(plataforma, chave), _sem_acesso(no_mes), autor)
    await cracha.respondedor.aplicar()
    coletor.acordar()
    return {"entraram": entraram, "sairam": sairam, "acessos": acessos}


# ------------------------------------------------------------- a chave de leitura
def _conferir_formato(chave: str) -> None:
    if not re.fullmatch(r"ag_[!-~]+", chave):
        raise ValueError("Chave inválida: a chave de API da plataforma começa com ag_.")


async def trocar_chave(plataforma: str, chave: str) -> dict:
    """Passa a ler a plataforma com outra chave. Esta fica guardada, então só entra a que a
    plataforma aceita e que não serve para mais nada além de ler."""
    _conferir_formato(chave)
    cliente = _cliente(plataforma, chave)
    try:
        conta = await cliente.conta()
        so_le = await cliente.so_le(conta[0]["label"] if conta else "nenhum")
    except httpx.HTTPError as e:
        raise ValueError(_por_que(e, RECUSAS_AO_LER)) from None
    if not so_le:
        raise ValueError("Esta chave pode mais do que ler, e aqui ela ficaria guardada. Gere outra com o nível "
                         "VIEWER (Apenas Leitura). A chave ADMIN é pedida na lista de máquinas, depois de marcar uma.")
    settings.trocar_chave(chave)
    log.info("Chave de leitura da plataforma trocada")
    if coletor.fase == "erro":           # o erro era da chave antiga
        coletor.fase, coletor.ultimo_erro = "parado", ""
    coletor.acordar()
    return {"dispositivos": len(conta)}


# ------------------------------------------------------------- acesso ao crachá
def _sem_acesso(labels: list[str]) -> list[str]:
    """Os painéis que o Nexus não alcança: sem credencial aqui, ou com uma que a plataforma recusa."""
    no_ar = cracha.respondedor.status()
    servem = {p["label"] for p in cracha.listar_paineis()
              if no_ar.get(p["label"], {}).get("situacao") not in ("recusado", "sem_permissao")}
    return [label for label in labels if label not in servem]


async def _criar_acessos(cliente, labels: list[str], autor: str) -> dict:
    """Cria na plataforma uma credencial do Nexus em cada painel e guarda para o crachá."""
    from app.modulos.licenca import instalacao_id
    nome = f"{NOME_DO_ACESSO} {instalacao_id()}"
    vaga, criados, falhas, erro = asyncio.Semaphore(ACESSOS_EM_PARALELO), [], [], ""

    async def criar(label: str) -> None:
        async with vaga:
            try:
                token = await cliente.criar_token(label, nome)
            except httpx.HTTPStatusError as e:
                if e.response.status_code in (401, 403):
                    raise                        # é a chave, não o dispositivo: não adianta seguir
                falhas.append({"label": label, "motivo": _por_que(e, RECUSAS_AO_CRIAR)})
                return
        cracha.salvar_painel({"label": label, "token": token}, autor)
        criados.append(label)

    try:
        if labels:
            await criar(labels[0])               # a chave errada para aqui, numa tentativa só
        async with asyncio.TaskGroup() as grupo:
            for label in labels[1:]:
                grupo.create_task(criar(label))
    except* (httpx.HTTPError, ValueError) as g:
        erro = _por_que(g.exceptions[0], RECUSAS_AO_CRIAR)
    return {"criados": len(criados), "falhas": falhas, "erro": erro}


RECUSAS_AO_LER = {
    401: "A plataforma não reconheceu a chave. Confira se ela foi copiada inteira.",
    403: "A plataforma não deixou esta chave ler os dispositivos. Confira se a conta está ativa."}
RECUSAS_AO_CRIAR = {
    401: RECUSAS_AO_LER[401],
    403: "Esta chave não pode criar acessos. Gere uma com o nível ADMIN (Total).",
    404: "A chave não alcança este dispositivo: ela tem que ser do usuário que criou o dispositivo na plataforma."}


def _por_que(e: Exception, recusas: dict[int, str]) -> str:
    """Por que a plataforma não fez o que se pediu com a chave, em palavras do gestor."""
    if isinstance(e, httpx.HTTPStatusError):
        codigo = e.response.status_code
        return recusas.get(codigo, f"A plataforma respondeu com erro (HTTP {codigo}).")
    return "Sem resposta da plataforma. Tente de novo em instantes." if isinstance(e, httpx.HTTPError) else str(e)


# ------------------------------------------------------------- liga e desliga
async def ativar(plataforma: str) -> dict:
    """Liga a coleta das máquinas escolhidas e dispara o histórico inicial. Quem era coletado de
    outra plataforma sai dos painéis, com o histórico guardado."""
    _adotar_nomes(_papeis(await _da_plataforma(plataforma), config.todas()))
    outras = [m for m in cadastros.listar_maquinas(so_ativas=True) if m["plataforma"] != plataforma]
    ate, turnos = _coletado_ate(), cadastros.turnos_ativos()
    with get_conn() as c:
        for m in outras:
            _sair(c, m, ate, turnos)
    config.set_("plataforma", plataforma)
    config.set_("ativo", True)
    coletor.fase = "parado"              # "Começando…" na tela até a primeira passada
    coletor.iniciar()
    coletor.acordar()
    return {"maquinas": len(_ativas(plataforma)), "sairam": len(outras)}


def desativar() -> None:
    """Pausa a coleta. Os dados já coletados ficam; ao reativar, a lacuna é preenchida."""
    config.set_("ativo", False)
