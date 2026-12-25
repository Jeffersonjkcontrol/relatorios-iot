"""As máquinas do MES: o gestor escolhe entre os dispositivos da conta, e o Nexus cria na
plataforma o acesso ao crachá de cada uma com uma chave ADMIN que não fica guardada."""
import asyncio
import json

import httpx
import pytest

from apoio import t, todas, um
from app.mes import cadastros, coletor as mod, config, conta, cracha, ordens
from broker_mqtt import Broker
from test_coletor import SEM_REDE, coleta, cursor, erro_http  # noqa: F401 (fixture)
from test_cracha import ate, fun_rfid, funcionario, lido
from test_fase1 import chave, cliente, como  # noqa: F401 (fixtures)

ADMIN, NOVA = "ag_" + "a" * 64, "ag_" + "b" * 64
LEITURA = "ag_teste"                                      # a do .env nos testes
NADA = {"criados": 0, "falhas": [], "erro": ""}


class PelaChave:
    """A conta como uma chave de API a vê: a excluída não lê nada, e só a ADMIN cria acesso."""

    def __init__(self, plataforma, chave):
        self.plataforma, self.chave = plataforma, chave

    def __getattr__(self, nome):
        return getattr(self.plataforma, nome)

    async def conta(self):
        if self.chave in self.plataforma.excluidas:
            raise erro_http(401)
        return await self.plataforma.conta()

    async def ultimas_leituras(self):
        return {d["label"]: d["leituras"] for d in await self.conta()}

    async def so_le(self, _label):
        return self.chave != ADMIN

    async def criar_token(self, label, nome):
        p = self.plataforma
        p.pedidos.append((label, nome))
        await asyncio.sleep(0)
        falha = p.recusas.get(label) or (None if self.chave == ADMIN else erro_http(403))
        if falha:
            raise falha
        return f"token-{len(p.pedidos)}-{label}"


@pytest.fixture()
def nexus(coleta, monkeypatch):
    p = coleta.plataforma
    p.pedidos, p.recusas, p.excluidas, p.nomes = [], {}, set(), {"inj03": "Injetora 03"}
    for m in (mod, conta):
        monkeypatch.setattr(m, "make_client", lambda _plataforma, _url, chave: PelaChave(p, chave))
    return coleta


def escolher(incluir=(), tirar=(), chave=""):
    return asyncio.run(conta.escolher("jkcontrol", list(incluir), list(tirar), chave, "ana"))


def no_mes():
    return [m["codigo"] for m in cadastros.listar_maquinas(so_ativas=True)]


def credenciais(banco):
    return {r["label"]: r["senha"] for r in todas(banco, "SELECT label, senha FROM cracha_paineis ORDER BY label")}


# ------------------------------------------------------------- a lista
def test_a_lista_mostra_a_conta_e_quem_esta_no_mes(nexus):
    p = nexus.plataforma
    del p.leituras["inj02"]                                # apagada na plataforma, continua no MES
    p.nomes = {"inj01": "DISPLAY_01", "inj03": "Injetora 03"}
    p.publicar("inj01", "ciclo", (t(7, 50), 30000))
    p.publicar("inj03", "ciclo", (t(7, 59), 30000))
    p.publicar("inj03", "producao", (t(7, 59), 5))
    p.publicar("antiga", "ciclo", (t(8, dia=-31), 30000))
    p.publicar("antiga", "ota_update", (t(7), 1))          # comando da plataforma, não produção
    p.publicar("agua", "vazao", (t(7, 59), 3))
    r = asyncio.run(conta.listar("jkcontrol"))
    assert [tuple(d.values()) for d in r["dispositivos"]] == [
        # label, nome, tipo, último ciclo, calado, no MES, existe
        ("inj01", "Injetora 01", "injetora", t(7, 50), False, True, True),
        ("inj03", "Injetora 03", "injetora", t(7, 59), False, False, True),
        ("antiga", "antiga", "injetora", t(8, dia=-31), True, False, True),
        ("agua", "agua", "", None, False, False, True),
        ("inj02", "Injetora 02", "", None, False, True, False)]
    contador, parada = r["papeis"]["contador"], r["papeis"]["parada"]
    assert (contador["label"], contador["existe"], contador["maquinas"]) == ("producao", True, 1)
    assert (parada["label"], parada["existe"], parada["maquinas"]) == ("parada", False, 0)

    p.leituras = {}
    r = asyncio.run(conta.listar("jkcontrol"))
    assert "nenhum dispositivo" in r["erro"] and not r["pede_chave"]


def test_sem_a_plataforma_ainda_da_para_tirar(nexus, cliente):
    p = nexus.plataforma
    p.publicar("inj03", "ciclo", (t(7, 50), 30000))
    p.fora_do_ar = SEM_REDE
    como(cliente, "gest")
    r = cliente.get("/api/mes/conta").json()
    assert "Sem resposta da plataforma" in r["erro"] and (r["pede_chave"], r["papeis"]) == (False, {})
    assert [(d["label"], d["no_mes"], d["existe"]) for d in r["dispositivos"]] == [("inj01", True, None), ("inj02", True, None)]
    url = "/api/mes/conta/maquinas"
    r = cliente.post(url, json={"incluir": ["inj03"], "tirar": ["inj01"]})
    assert r.status_code == 502 and "Sem resposta da plataforma" in r.json()["detail"]
    assert no_mes() == ["inj01", "inj02"]
    assert cliente.post(url, json={"tirar": ["inj01"]}).json()["sairam"] == 1 and no_mes() == ["inj02"]


# ------------------------------------------------------------- a chave de leitura
def em_uso():
    return mod.settings.platform("jkcontrol")[1]


def test_a_chave_recusada_se_troca_na_tela(nexus, cliente, caplog):
    caplog.set_level("DEBUG")
    p, url = nexus.plataforma, "/api/mes/conta/chave"
    p.publicar("inj01", "ciclo", (t(7, 50), 30000))
    p.excluidas = {LEITURA}                                # alguém excluiu a chave na plataforma
    with pytest.raises(httpx.HTTPStatusError):
        nexus(t(8))
    for papel in ("oper", "supe"):
        como(cliente, papel)
        assert cliente.post(url, json={"chave": NOVA}).status_code == 403
    como(cliente, "gest")
    r = cliente.get("/api/mes/conta").json()
    assert (r["erro"], r["pede_chave"]) == ("A plataforma recusou a chave de leitura (HTTP 401).", True)
    assert [d["label"] for d in r["dispositivos"]] == ["inj01", "inj02"]

    mod.coletor._acordar.clear()
    mod.coletor._registrar_erro(erro_http(401))
    trocada = cliente.post(url, json={"chave": f" {NOVA}\n"})
    assert (trocada.status_code, trocada.json()) == (200, {"dispositivos": 2})
    assert em_uso() == NOVA and mod.coletor._acordar.is_set()
    situacao = cliente.get("/api/mes/status").json()
    assert (situacao["fase"], situacao["ultimo_erro"]) == ("parado", "")
    assert cliente.get("/api/mes/conta").json()["erro"] == ""
    assert nexus(t(8, 1)).ciclos == 1                      # a coleta segue de onde estava

    # guardada, mas não aparece em tela, registro nem auditoria
    from app import auditoria
    assert [(x["usuario"], x["detalhe"]) for x in auditoria.listar()
            if x["acao"] == "Trocou a chave de leitura da plataforma" and x["status"] < 400] == [("gest", "")]
    telas = [cliente.get(u).text for u in ("/config", "/api/mes/config", "/api/mes/conta", "/api/mes/cracha", "/api/mes/status")]
    for onde in (trocada.text, *telas, caplog.text, json.dumps(auditoria.listar(), default=str), json.dumps(config.todas())):
        assert NOVA not in onde and NOVA[:12] not in onde
    assert cliente.post("/api/mes/config", json={config.CHAVE_TROCADA: "x"}).status_code == 200 and em_uso() == NOVA


@pytest.mark.parametrize("ruim, falha, texto", [
    (ADMIN, None, "nível VIEWER"), (NOVA, erro_http(401), "não reconheceu a chave"), (NOVA, erro_http(403), "conta está ativa"),
    (NOVA, erro_http(503), "HTTP 503"), (NOVA, SEM_REDE, "Sem resposta"), ("", None, "começa com ag_"),
    ("mes_abc", None, "começa com ag_"), ("ag_com espaço", None, "começa com ag_"), ("ag_x\nHost: y", None, "começa com ag_")])
def test_so_guarda_a_chave_que_funciona_e_que_so_le(nexus, cliente, ruim, falha, texto):
    nexus.plataforma.fora_do_ar = falha
    como(cliente, "gest")
    r = cliente.post("/api/mes/conta/chave", json={"chave": ruim})
    assert r.status_code == 400 and texto in r.json()["detail"]
    assert em_uso() == LEITURA and config.get(config.CHAVE_TROCADA) == ""


def test_vale_a_chave_que_mudou_por_ultimo(nexus, monkeypatch):
    asyncio.run(conta.trocar_chave("jkcontrol", NOVA))
    assert em_uso() == NOVA
    outra = "ag_" + "c" * 64
    monkeypatch.setattr(mod.settings, "jkcontrol_token", outra)      # trocada depois no .env
    assert em_uso() == outra
    asyncio.run(conta.trocar_chave("jkcontrol", NOVA))
    assert em_uso() == NOVA


def test_instalacao_nova_sem_chave_no_env(nexus, cliente, monkeypatch):
    monkeypatch.setattr(mod.settings, "jkcontrol_token", "")
    como(cliente, "gest")
    r = cliente.get("/api/mes/conta").json()
    assert (r["erro"], r["pede_chave"]) == ("Falta a chave de leitura da plataforma.", True)
    for resposta in (cliente.post("/api/mes/ativar"), cliente.get("/api/devices", params={"platform": "jkcontrol"})):
        assert resposta.status_code == 400 and resposta.json()["detail"] == config.SEM_CHAVE
    with pytest.raises(RuntimeError, match="Coleta MES"):
        nexus(t(8))
    assert "sem chave" in cliente.get("/config").text
    assert cliente.post("/api/mes/conta/chave", json={"chave": NOVA}).status_code == 200
    assert em_uso() == NOVA and "chave configurada" in cliente.get("/config").text
    assert nexus(t(8, 1)) is not None


# ------------------------------------------------------------- entra
def test_dispositivo_novo_espera_o_gestor_e_traz_o_historico(nexus):
    p = nexus.plataforma
    p.publicar("inj01", "ciclo", (t(7, 50), 30000))
    p.publicar("inj03", "cavidade", (t(8, dia=-15), 4))
    p.publicar("inj03", "producao", (t(20, dia=-2), 100), (t(20, dia=-1), 500), (t(7, 45), 900))
    p.publicar("inj03", "ciclo", (t(7, 59), 30000))
    assert nexus(t(8)).ciclos == 1 and cadastros.obter_maquina_por_codigo("inj03") is None

    assert escolher(["inj03"]) == {"entraram": 1, "sairam": 0, "acessos": NADA}
    assert config.get("var_contador") == "producao"        # o nome que o totalizador tem nesta conta
    assert cracha.respondedor.aplicado == 1 and mod.coletor._acordar.is_set()
    r = nexus(t(8, 1))
    m = cadastros.obter_maquina_por_codigo("inj03")
    assert (m["plataforma"], m["nome"], m["tipo"], m["ativo"]) == ("jkcontrol", "Injetora 03", "injetora", 1)
    assert (r.ciclos, r.pecas) == (1, 800)                 # o que fez antes do histórico é a base
    assert um(nexus.banco, "SELECT valor FROM sinais WHERE maquina_id = ? AND variavel = 'cavidade'", m["id"]) == 4

    assert escolher(["inj03"])["entraram"] == 0            # duas telas abertas
    with pytest.raises(ValueError, match="Não existe mais na plataforma: sumiu. Atualize a lista"):
        escolher(["sumiu"], ["inj01"])
    assert no_mes() == ["inj01", "inj02", "inj03"]         # e nada se aplica pela metade


def test_sem_maquina_marcada_a_coleta_espera(nexus):
    p = nexus.plataforma
    p.publicar("inj01", "ciclo", (t(7, 50), 30000))
    assert escolher(tirar=["inj01", "INJ02", "inj99"]) == {"entraram": 0, "sairam": 2, "acessos": NADA}
    assert nexus(t(8)).ciclos == 0
    assert "Marque as máquinas" in nexus.coletor.status()["ultima_passada"]["aviso"]
    assert (nexus.coletor.fase, cursor()) == ("ao_vivo", 0)


# ------------------------------------------------------------- sai e volta
def producao(banco, codigo="inj01"):
    mid = cadastros.obter_maquina_por_codigo(codigo)["id"]
    return um(banco, "SELECT SUM(pecas) FROM contagens WHERE maquina_id = ?", mid)


def paradas(banco):
    return [(r["inicio_ms"], r["fim_ms"]) for r in todas(banco, "SELECT inicio_ms, fim_ms FROM paradas ORDER BY inicio_ms")]


def test_tirar_e_por_de_volta_logo_nao_perde_nada(nexus):
    p, op = nexus.plataforma, {"op_rfid": "4711"}
    config.set_("alerta_parada_s", "0")
    p.publicar("inj01", "op_rfid", (t(7), 1, op))
    p.publicar("inj01", "injecao_hora", (t(7, 30), 1000, op), (t(7, 45), 1090, op))
    p.publicar("inj01", "parada", (t(7), 0), (t(7, 50), 1))
    nexus(t(8))
    ordem = ordens.obter_por_numero("4711")
    assert (ordem["status"], producao(nexus.banco), paradas(nexus.banco)) == ("em_producao", 90, [(t(7, 50), None)])

    nexus.relogio[0] = t(8, 5)
    assert escolher(tirar=["inj01"])["sairam"] == 1
    assert ordens.obter(ordem["id"])["status"] == "pausada"
    assert "a máquina saiu do MES" in ordens.historico(ordem["id"])[0]["detalhe"]
    p.publicar("inj01", "injecao_hora", (t(8, 45), 1120, op))
    p.publicar("inj01", "parada", (t(8, 30), 0))
    p.publicar("inj02", "ciclo", (t(8, 50), 30000))
    nexus(t(9))
    assert {d for d, _ in p.consultas} == {"inj02"}

    escolher(["inj01"])
    nexus(t(10))
    assert (producao(nexus.banco), paradas(nexus.banco)) == (120, [(t(7, 50), t(8, 30))])
    assert um(nexus.banco, "SELECT SUM(pecas) FROM contagens WHERE ordem_id = ?", ordem["id"]) == 120
    assert ordens.obter(ordem["id"])["status"] == "pausada"
    p.publicar("inj01", "op_rfid", (t(10, 5), 1, op))
    nexus(t(10, 6))
    assert ordens.obter(ordem["id"])["status"] == "em_producao"


def test_de_volta_semanas_depois_so_conta_o_que_o_historico_traz(nexus):
    """Vinte dias fora do MES, produzindo: nada disso é parada nem produção de um turno só."""
    p = nexus.plataforma
    config.set_("alerta_parada_s", "0")
    p.publicar("inj01", "injecao_hora", (t(7), 1000), (t(7, 45), 1090))
    p.publicar("inj01", "parada", (t(7), 0), (t(7, 50), 1))
    nexus(t(8))
    escolher(tirar=["inj01"])                              # sai parada
    p.publicar("inj01", "parada", (t(9), 0), (t(9, dia=20), 1), (t(10, dia=20), 0))
    p.publicar("inj01", "injecao_hora", (t(10, 45, dia=19), 89000), (t(7, dia=20), 90000), (t(9, dia=20), 90040))
    p.publicar("inj02", "ciclo", (t(10, 50, dia=20), 30000))
    nexus(t(11, dia=20))

    escolher(["inj01"])
    nexus(t(11, 1, dia=20))                                # o histórico é de 1 dia
    assert producao(nexus.banco) == 90 + 1000 + 40
    assert paradas(nexus.banco) == [(t(7, 50), t(8)), (t(9, dia=20), t(10, dia=20))]


def test_tirar_com_a_coleta_pausada_ha_dias(nexus):
    """A máquina foi coletada até o dia em que a coleta parou, e não até a hora em que saiu."""
    p = nexus.plataforma
    config.set_("alerta_parada_s", "0")
    p.publicar("inj01", "parada", (t(7), 0), (t(7, 50), 1))
    nexus(t(8))
    conta.desativar()
    p.publicar("inj01", "parada", (t(9), 0), (t(9, dia=9), 1), (t(10, dia=9), 0))
    p.publicar("inj02", "ciclo", (t(10, dia=9), 30000))
    nexus.relogio[0] = t(11, dia=9)
    escolher(tirar=["inj01"])
    asyncio.run(conta.ativar("jkcontrol"))
    nexus(t(11, 1, dia=9))
    escolher(["inj01"])
    nexus(t(11, 2, dia=9))
    assert paradas(nexus.banco) == [(t(7, 50), t(8)), (t(9, dia=9), t(10, dia=9))]


def test_op_que_roda_em_duas_maquinas_segue_na_que_ficou(nexus):
    p, op = nexus.plataforma, {"op_rfid": "4711"}
    for d in ("inj01", "inj02"):
        p.publicar(d, "op_rfid", (t(7), 1, op))
    nexus(t(8))
    ordem = ordens.obter_por_numero("4711")["id"]
    escolher(tirar=["inj01"])
    assert ordens.obter(ordem)["status"] == "em_producao"
    assert [e["maquina_nome"] for e in ordens.execucoes(ordem) if e["fim_ms"] is None] == ["Injetora 02"]
    escolher(tirar=["inj02"])
    assert ordens.obter(ordem)["status"] == "pausada"


def test_tirar_com_o_historico_em_andamento(nexus):
    """A passada já tem a máquina na lista dela: para de gravar na hora e, se a máquina
    voltar antes de terminar, a próxima passada traz o que ficou para trás."""
    p, id1 = nexus.plataforma, cadastros.obter_maquina_por_codigo("inj01")["id"]
    p.publicar("inj01", "ciclo", *[(t(h, dia=-1), 30000) for h in range(9, 24)], *[(t(h), 30000) for h in range(8)])
    p.publicar("inj02", "ciclo", (t(7), 30000))
    ler, passos = p.get_values, []

    async def com_o_gestor_mexendo(dispositivo, variavel, ini, fim, n=5000):
        if (dispositivo, n) == ("inj01", 5000):
            passos.append(1)
            nexus.relogio[0] += 1000
            if len(passos) == 2:
                conta.tirar_maquinas("jkcontrol", ["inj01"])
            if len(passos) == 4 and volta:
                conta.incluir_maquinas("jkcontrol", [{"label": "inj01", "leituras": {}}])
        return await ler(dispositivo, variavel, ini, fim, n)
    p.get_values = com_o_gestor_mexendo

    volta = False
    nexus(t(8))
    parte = um(nexus.banco, "SELECT COUNT(*) FROM ciclos WHERE maquina_id = ?", id1)
    assert 0 < parte < 23 and no_mes() == ["inj02"]

    volta, passos[:] = True, []
    conta.incluir_maquinas("jkcontrol", [{"label": "inj01", "leituras": {}}])
    nexus(t(8, 1))
    assert um(nexus.banco, "SELECT COUNT(*) FROM ciclos WHERE maquina_id = ?", id1) < 23
    assert config.get(mod.CHAVE_ENTRANDO) == str(id1)
    p.get_values = ler
    nexus(t(8, 2))
    assert um(nexus.banco, "SELECT COUNT(*) FROM ciclos WHERE maquina_id = ?", id1) == 23
    assert config.get(mod.CHAVE_ENTRANDO) == ""


def test_quem_acorda_durante_a_passada_ganha_outra(coleta, monkeypatch):
    """O gestor inclui uma máquina enquanto a coleta roda: não espera o minuto seguinte."""
    col, passadas, dormir = coleta.coletor, [], asyncio.sleep

    async def passada():
        passadas.append(1)
        if len(passadas) == 2:
            raise asyncio.CancelledError
        col.acordar()

    async def nada():
        pass
    for nome, falso in (("passada", passada), ("_estoque", nada), ("_faxina", nada)):
        monkeypatch.setattr(col, nome, falso)
    monkeypatch.setattr(mod.asyncio, "sleep", lambda _s: dormir(0))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(col._laco(), 5))
    assert len(passadas) == 2


# ------------------------------------------------------------- outra origem
def test_quem_vinha_de_outra_plataforma(nexus):
    """Instalação que coletava de outra origem: quem tem o mesmo código continua com o nome e o
    histórico; o resto sai dos painéis ao ativar, com a OP pausada."""
    p, banco = nexus.plataforma, nexus.banco
    with banco.get_conn() as c:
        c.execute("UPDATE maquinas SET plataforma = 'ubidots'")
        c.execute("INSERT INTO paradas (maquina_id, inicio_ms) VALUES (1, ?)", (t(6, dia=-9),))
    produto = cadastros.salvar_produto({"codigo": "P-1", "descricao": "Tampa"})
    ordem = ordens.criar({"numero": "4711", "produto_id": produto, "quantidade": 10})
    ordens.iniciar(ordem, maquina_id=2)
    config.set_("ativo", False)
    config.set_("coletor_cursor_ms", t(8, dia=-9))         # até aqui a origem antiga foi coletada
    p.publicar("INJ01", "ciclo", (t(7, 50), 30000))
    assert [d["no_mes"] for d in asyncio.run(conta.listar("jkcontrol"))["dispositivos"]] == [False] * 3
    del p.leituras["inj01"], p.leituras["inj02"]

    assert escolher(["INJ01"])["entraram"] == 1
    m = cadastros.obter_maquina(1)
    assert (m["plataforma"], m["codigo"], m["nome"], m["ativo"]) == ("jkcontrol", "inj01", "Injetora 01", 1)
    assert paradas(banco) == [(t(6, dia=-9), t(8, dia=-9))]                     # não atravessa a troca
    assert ordens.obter(ordem)["status"] == "em_producao"

    assert asyncio.run(conta.ativar("jkcontrol")) == {"maquinas": 1, "sairam": 1}
    assert config.mes_ativo() and no_mes() == ["inj01"]
    assert ordens.obter(ordem)["status"] == "pausada"
    assert nexus(t(8)).ciclos == 1
    conta.desativar()
    assert nexus(t(9)) is None and no_mes() == ["inj01"]


# ------------------------------------------------------------- acesso ao crachá
def test_cria_o_acesso_de_cada_maquina_uma_vez(nexus):
    from app.modulos.licenca import instalacao_id
    p, banco = nexus.plataforma, nexus.banco
    cracha.salvar_painel({"label": "inj01", "token": "feito-a-mao"}, "ana")
    p.publicar("inj03", "ciclo", (t(7, 50), 30000))
    p.publicar("agua", "vazao", (t(7, 50), 3))
    r = escolher(["inj03"], chave=ADMIN)
    assert r == {"entraram": 1, "sairam": 0, "acessos": {"criados": 2, "falhas": [], "erro": ""}}
    nome = f"Nexus MES {instalacao_id()}"
    assert p.pedidos == [("inj02", nome), ("inj03", nome)]           # nem quem já tem, nem quem não é do MES
    assert credenciais(banco) == {"inj01": "feito-a-mao", "inj02": "token-1-inj02", "inj03": "token-2-inj03"}
    assert escolher(chave=ADMIN)["acessos"] == NADA and len(p.pedidos) == 2

    # credencial que a plataforma recusa (excluída lá) é trocada; queda da internet não
    cracha.respondedor.situacoes = {"inj01": "sem_conexao", "inj02": "recusado", "inj03": "sem_permissao"}
    assert escolher(chave=ADMIN)["acessos"]["criados"] == 2
    assert credenciais(banco) == {"inj01": "feito-a-mao", "inj02": "token-3-inj02", "inj03": "token-4-inj03"}


@pytest.mark.parametrize("falha, texto", [
    (erro_http(401), "não reconheceu a chave"), (erro_http(403), "nível ADMIN"), (SEM_REDE, "Sem resposta")])
def test_chave_errada_para_na_primeira_tentativa(nexus, falha, texto):
    p = nexus.plataforma
    p.publicar("inj03", "ciclo", (t(7, 50), 30000))
    p.recusas = dict.fromkeys(("inj01", "inj02", "inj03"), falha)
    r = escolher(["inj03"], chave=ADMIN)
    assert r["entraram"] == 1 and no_mes() == ["inj01", "inj02", "inj03"]       # a escolha vale do mesmo jeito
    assert (r["acessos"]["criados"], r["acessos"]["falhas"]) == (0, []) and texto in r["acessos"]["erro"]
    assert len(p.pedidos) == 1 and credenciais(nexus.banco) == {}


def test_um_dispositivo_que_a_chave_nao_alcanca_nao_barra_os_outros(nexus):
    p = nexus.plataforma
    p.publicar("inj03", "ciclo", (t(7, 50), 30000))
    p.recusas = {"inj01": erro_http(404), "inj03": erro_http(500)}
    r = escolher(["inj03"], chave=ADMIN)["acessos"]
    assert (r["criados"], r["erro"]) == (1, "") and list(credenciais(nexus.banco)) == ["inj02"]
    assert [f["label"] for f in r["falhas"]] == ["inj01", "inj03"]
    assert "usuário que criou" in r["falhas"][0]["motivo"] and "HTTP 500" in r["falhas"][1]["motivo"]
    # a que não existe mais na plataforma nem é pedida
    del p.leituras["inj01"]
    p.pedidos.clear()
    escolher(chave=ADMIN)
    assert [label for label, _ in p.pedidos] == ["inj03"]


def test_a_chave_admin_nao_fica_em_lugar_nenhum(nexus, cliente, caplog):
    caplog.set_level("DEBUG")
    p, url = nexus.plataforma, "/api/mes/conta/maquinas"
    p.publicar("inj03", "ciclo", (t(7, 50), 30000))
    for papel in ("oper", "supe"):
        como(cliente, papel)
        assert cliente.get("/api/mes/conta").status_code == cliente.post(url, json={"incluir": ["inj03"]}).status_code == 403
    como(cliente, "gest")
    p.recusas = {"inj02": erro_http(404)}
    r = cliente.post(url, json={"incluir": ["inj03"], "tirar": [], "chave": f" {ADMIN} "})
    assert r.status_code == 200 and r.json()["acessos"]["criados"] == 2
    assert [(d["label"], d["no_mes"]) for d in cliente.get("/api/mes/conta").json()["dispositivos"]] == \
        [("inj01", True), ("inj02", True), ("inj03", True)]
    cliente.post(url, json={"incluir": [], "tirar": ["inj01", "inj02"], "chave": ""})

    from app import auditoria
    assert [x["detalhe"] for x in auditoria.listar()
            if (x["usuario"], x["acao"]) == ("gest", "Escolheu as máquinas do MES")] == ["tirar=inj01, inj02", "incluir=inj03"]
    with nexus.banco.get_conn() as c:
        banco = "\n".join(c.iterdump())
    for onde in (r.text, cliente.get("/api/mes/cracha").text, cliente.get("/api/mes/config").text, caplog.text,
                 json.dumps(auditoria.listar(), default=str), banco):
        assert ADMIN not in onde and ADMIN[:20] not in onde
    assert "token-1-inj01" in banco and "token-1-inj01" not in r.text + caplog.text

    # o que não é chave nem lista não chega à plataforma
    p.pedidos.clear()
    for ruim in ({"chave": "mes_abc"}, {"chave": "ag_com espaço"}, {"chave": "ag_x\nHost: y"}, {"incluir": "inj03"}, {"tirar": [1]}):
        assert cliente.post(url, json={"tirar": ["inj03"], **ruim}).status_code == 400, ruim
    assert p.pedidos == [] and no_mes() == ["inj03"]


def test_trinta_paineis_cada_um_recebe_o_seu_nome(nexus, monkeypatch):
    """Tudo de uma vez: marca as máquinas, cria os acessos, conecta, e os crachás passados ao
    mesmo tempo voltam cada um no seu painel. Fora do MES, o painel fica sem resposta."""
    p, labels = nexus.plataforma, [f"painel{n:02}" for n in range(1, 31)]
    for n, label in enumerate(labels, 1):
        p.publicar(label, "ciclo", (t(7, 50), 30000))
        funcionario(f"{n:06}", f"Pessoa Número {n}")
    conta.tirar_maquinas("jkcontrol", ["inj01", "inj02"])
    monkeypatch.setattr(cracha, "respondedor", cracha.Respondedor())

    async def tudo():
        async with Broker({}) as b:
            cracha.salvar_servidor({"host": "127.0.0.1", "porta": b.porta, "tls": False})
            criar = PelaChave.criar_token

            async def na_plataforma(self, label, nome):
                b.logins[label] = await criar(self, label, nome)
                return b.logins[label]
            monkeypatch.setattr(PelaChave, "criar_token", na_plataforma)
            r, resp = await conta.escolher("jkcontrol", labels, [], ADMIN, "ana"), cracha.respondedor
            assert (r["entraram"], r["acessos"]["criados"]) == (30, 30)
            try:
                for label in labels:
                    await ate(resp, "conectado", label)
                for n, label in enumerate(labels, 1):
                    b.painel_publica(fun_rfid(label), lido(f"{n:06}"))
                nomes = {topico.split("/")[2]: json.loads(corpo)["context"]["nome"]
                         for _, _, topico, corpo, *_ in await b.respostas(30)}
                assert nomes == {label: f"Pessoa Numero {n}" for n, label in enumerate(labels, 1)}

                await conta.escolher("jkcontrol", [], ["painel07"])
                assert "painel07" not in resp.status() and len(resp.status()) == 29
                logins = len(b.logins_feitos)
                await conta.escolher("jkcontrol", ["painel07"], [])      # volta sem pedir a chave de novo
                await ate(resp, "conectado", "painel07")
                assert len(b.logins_feitos) == logins + 1 and len(p.pedidos) == 30     # os outros nem piscaram
            finally:
                await resp.parar()
    asyncio.run(asyncio.wait_for(tudo(), 40))


def test_o_painel_da_maquina_fora_do_mes(nexus, cliente):
    como(cliente, "gest")
    escolher(chave=ADMIN)
    escolher(tirar=["inj01"])
    assert [a.label for a in cracha.acessos()] == ["inj02"]
    fora, dentro = cliente.get("/api/mes/cracha").json()["paineis"]
    assert (fora["label"], fora["situacao"], fora["detalhe"]) == ("inj01", "desligado", "A máquina está fora do MES.")
    # um painel que não é máquina do MES (cadastrado à mão) segue conectado
    cracha.salvar_painel({"label": "portaria", "token": "x"}, "ana")
    assert [a.label for a in cracha.acessos()] == ["inj02", "portaria"]


# ------------------------------------------------------------- o cliente
def test_cliente_cria_o_acesso_numa_tentativa_so(monkeypatch):
    from app.clients import nexus as modulo
    original, pedidos, roteiro = httpx.AsyncClient, [], []

    def responder(request):
        pedidos.append(request)
        return roteiro.pop(0)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(responder)))
    cli = modulo.NexusCoreClient("https://nexus.exemplo/", ADMIN)

    def criar(resposta, label="inj01"):
        pedidos.clear(); roteiro[:] = [resposta]
        return asyncio.run(cli.criar_token(label, "Nexus MES ABC"))
    assert criar(httpx.Response(201, json={"_id": "1", "name": "Nexus MES ABC", "token": "jwt"}), "inj 01/a") == "jwt"
    (r,) = pedidos
    assert (r.method, r.url.raw_path, json.loads(r.content)) == \
        ("POST", b"/api/devices/inj%2001%2Fa/tokens", {"name": "Nexus MES ABC"})
    assert r.headers["authorization"] == f"Bearer {ADMIN}"
    for codigo in (403, 404, 503):
        with pytest.raises(httpx.HTTPStatusError):
            criar(httpx.Response(codigo, json={"message": "x"}))
        assert len(pedidos) == 1                           # repetir poderia deixar duas credenciais
    for estranha in (httpx.Response(201, json={}), httpx.Response(200, text="<html>"), httpx.Response(200, json=[])):
        with pytest.raises(ValueError, match="inesperada"):
            criar(estranha)


def test_cliente_reconhece_a_chave_que_so_le(monkeypatch):
    from app.clients import nexus as modulo
    original, pedidos = httpx.AsyncClient, []

    def so_le(codigo, label="inj01"):
        def responder(request):
            pedidos.append(request)
            return httpx.Response(codigo, json=[])
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(responder)))
        return asyncio.run(modulo.NexusCoreClient("https://nexus.exemplo", NOVA).so_le(label))
    assert so_le(403, "inj 01/a") is True
    assert (pedidos[0].method, pedidos[0].url.raw_path) == ("GET", b"/api/devices/inj%2001%2Fa/tokens")
    assert (so_le(200), so_le(404)) == (False, False)      # 404: a chave passou, só o dispositivo não existe
    with pytest.raises(httpx.HTTPStatusError):
        so_le(401)
