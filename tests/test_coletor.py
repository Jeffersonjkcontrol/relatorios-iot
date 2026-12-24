"""Coleta do MES no jkcontrol.online: o que é pedido, o que acontece quando a plataforma
cai, a base de antes do histórico, como o dispositivo vira máquina e a troca de origem."""
import asyncio
import sqlite3

import httpx
import pytest

from apoio import t, todas, um
from app.clients import ValuePoint
from app.mes import cadastros, coletor as mod, config

MIN = 60_000
HORA = 60 * MIN


class Plataforma:
    """O jkcontrol.online visto pelo coletor: leituras por (dispositivo, variável), na ordem em
    que chegaram, e o registro de cada consulta feita."""

    def __init__(self, *dispositivos):
        self.leituras = {d: {} for d in dispositivos}
        self.nomes = {}                           # {dispositivo: nome}; sem nome, o próprio label
        self.consultas = []
        self.listagens = 0                        # quantas vezes pediram a lista completa da conta
        self.fora_do_ar = None                    # exceção que toda consulta passa a levantar
        self.falhas = {}                          # {(dispositivo, variável): exceção}

    def publicar(self, dispositivo, variavel, *pontos):
        for ts, valor, *ctx in pontos:
            self.leituras.setdefault(dispositivo, {}).setdefault(variavel, []).append(
                ValuePoint(ts, valor, ctx[0] if ctx else None))

    async def list_devices(self):
        self.listagens += 1
        return [{"label": d, "name": self.nomes.get(d, d)} for d in self.leituras]

    async def ultimas_leituras(self):
        if self.fora_do_ar:
            raise self.fora_do_ar
        return {d: {v: ps[-1].timestamp_ms for v, ps in vs.items()} for d, vs in self.leituras.items()}

    async def get_values(self, dispositivo, variavel, ini, fim, page_size=5000):
        self.consultas.append((dispositivo, variavel))
        await asyncio.sleep(0)
        falha = self.fora_do_ar or self.falhas.get((dispositivo, variavel))
        if falha:
            raise falha
        janela = [p for p in self.leituras[dispositivo].get(variavel, []) if ini <= p.timestamp_ms <= fim]
        return sorted(janela, key=lambda p: p.timestamp_ms)[-page_size:]

    async def get_values_completos(self, dispositivo, variavel, ini, fim):
        return await self.get_values(dispositivo, variavel, ini, fim)


def erro_http(codigo):
    pedido = httpx.Request("GET", "https://nexus.exemplo/api/devices/data")
    return httpx.HTTPStatusError("erro", request=pedido, response=httpx.Response(codigo, request=pedido))


SEM_REDE = httpx.ConnectError("All connection attempts failed", request=httpx.Request("GET", "https://nexus.exemplo"))


@pytest.fixture()
def coleta(banco, maq, monkeypatch):
    """`passar(agora)` roda uma passada do coletor com o relógio naquele instante."""
    plataforma = Plataforma("inj01", "inj02")
    relogio = [t(8)]
    monkeypatch.setenv("MES_COLETOR", "1")
    monkeypatch.setattr(mod.settings, "jkcontrol_token", "ag_teste")
    monkeypatch.setattr(mod, "make_client", lambda *_: plataforma)
    monkeypatch.setattr(mod, "agora_ms", lambda: relogio[0])
    monkeypatch.setattr(mod, "PAUSA_ENTRE_FATIAS_S", 0)
    monkeypatch.setattr(mod.coletor, "iniciar", lambda: None)
    config.set_("ativo", True)
    config.set_("backfill_dias", "1")
    col = mod.Coletor()

    def passar(agora):
        relogio[0] = agora
        plataforma.consultas.clear()
        return asyncio.run(col.passada())

    passar.coletor, passar.plataforma, passar.banco = col, plataforma, banco
    return passar


def cursor():
    return int(config.get("coletor_cursor_ms", "0"))


# ------------------------------------------------------------------ o que é pedido
def test_primeira_coleta_traz_o_estado_de_antes_do_historico(coleta):
    """Sem a última leitura anterior à janela, as peças até a 1ª leitura do contador não
    teriam base e a cavidade, publicada há semanas, seria desconhecida."""
    p = coleta.plataforma
    p.publicar("inj01", "cavidade", (t(8, dia=-20), 2), (t(8, dia=-15), 4))
    p.publicar("inj01", "injecao_hora", (t(5, dia=-1), 900), (t(7, dia=-1), 1000), (t(9, dia=-1), 1040), (t(7), 1100))
    p.publicar("inj01", "ciclo", (t(7, 30), 25979, {"molde": "Tampa|#89-0001|#30seg"}))
    r = coleta(t(8))                                       # a janela começa às 08:00 da véspera

    assert r.pecas == 100                                  # 40 + 60: a leitura das 07:00 da véspera é a base
    assert um(coleta.banco, "SELECT cavidades FROM moldes") == 4
    assert um(coleta.banco, "SELECT COUNT(*) FROM sinais WHERE variavel = 'cavidade'") == 1    # só a última
    assert um(coleta.banco, "SELECT duracao_ms FROM ciclos") == 25979                          # o ciclo vem em ms
    assert cursor() == t(8) and coleta.coletor.fase == "ao_vivo"


def test_sem_dias_de_historico_a_coleta_tambem_comeca(coleta):
    config.set_("backfill_dias", "0")
    coleta.plataforma.publicar("inj01", "ciclo", (t(7, 55), 30000))
    assert coleta(t(8)).ciclos == 1 and cursor() == t(8)


def test_maquina_que_entra_depois_traz_o_estado_e_o_historico_dela(coleta):
    """A coleta já está andando; a injetora nova publicou a cavidade há semanas e produz desde ontem."""
    p, id2 = coleta.plataforma, cadastros.obter_maquina_por_codigo("inj02")["id"]
    p.publicar("inj01", "ciclo", (t(20, dia=-1), 30000), (t(7, 50), 30000))
    coleta(t(8))
    p.publicar("inj02", "cavidade", (t(8, dia=-15), 4))
    p.publicar("inj02", "injecao_hora", (t(20, dia=-1), 500), (t(7, 45), 900), (t(8, 15), 940))
    p.publicar("inj02", "ciclo", (t(21, dia=-1), 30000), (t(8, 10), 30000))
    mod.anotar_entrada([id2, 999])                         # o que a ativação deixa; a 999 está inativa
    p.falhas[("inj02", "ciclo")] = SEM_REDE
    with pytest.raises(httpx.ConnectError):
        coleta(t(8, 16))
    assert (cursor(), config.get(mod.CHAVE_ENTRANDO)) == (t(8), f"{id2},999")      # caiu no meio: começa de novo

    p.falhas.clear()
    r = coleta(t(8, 17))
    assert (r.ciclos, um(coleta.banco, "SELECT SUM(pecas) FROM contagens WHERE maquina_id = ?", id2)) == (2, 440)
    assert um(coleta.banco, "SELECT valor FROM sinais WHERE maquina_id = ? AND variavel = 'cavidade'", id2) == 4
    assert p.consultas.count(("inj01", "ciclo")) == 1      # as outras não voltam no tempo com ela
    assert (cursor(), config.get(mod.CHAVE_ENTRANDO)) == (t(8, 17), "999")         # uma vez só
    coleta(t(8, 40)); coleta(t(8, 41))
    assert p.consultas == []


def test_so_pede_o_que_pode_ter_leitura_nova(coleta):
    p = coleta.plataforma
    p.publicar("inj01", "op_rfid", (t(6), 1, {"op_rfid": "4711"}))
    p.publicar("inj01", "ciclo", (t(7, 59), 30000, {"op_rfid": "4711"}))
    p.publicar("inj02", "cavidade", (t(6), 2))
    coleta(t(8))
    assert set(p.consultas) == {("inj01", "op_rfid"), ("inj01", "ciclo"), ("inj02", "cavidade")}   # quem nunca publicou, não

    p.publicar("inj01", "ciclo", (t(8, 0, 30), 30000, {"op_rfid": "4711"}))
    coleta(t(8, 1))
    assert p.consultas == [("inj01", "ciclo")]             # o cartão das 6h e a cavidade já vieram
    coleta(t(8, 2))
    assert p.consultas == [("inj01", "ciclo")]             # repete os últimos minutos (sobreposição)
    coleta(t(8, 20))                                       # a janela ainda parte de 07:52
    coleta(t(8, 21))
    assert p.consultas == []                               # nada novo: fica só a listagem
    assert um(coleta.banco, "SELECT COUNT(*) FROM ciclos") == 2


def test_leitura_atrasada_nao_esconde_a_mais_nova(coleta):
    """Dispositivo que manda a hora própria: a leitura velha que chega por último vira a
    'última' da listagem. Só porque ela é de antes da janela a variável não pode ficar de fora."""
    p = coleta.plataforma
    p.publicar("inj01", "op_rfid", (t(5), 1, {"op_rfid": "1"}))
    coleta(t(8))
    p.publicar("inj01", "op_rfid", (t(8, 0, 40), 1, {"op_rfid": "2"}), (t(6), 1, {"op_rfid": "atrasada"}))
    coleta(t(8, 1))
    assert [r["codigo"] for r in todas(coleta.banco, "SELECT codigo FROM sinais WHERE variavel = 'op' ORDER BY ts_ms")] == ["1", "2"]


# ------------------------------------------------------------- a plataforma fora do ar
def test_queda_da_internet_nao_deixa_buraco(coleta):
    """Três horas sem rede, muito mais que os 10 min de sobreposição: nada se perde."""
    p = coleta.plataforma
    p.publicar("inj01", "injecao_hora", (t(7, 45), 1000))
    p.publicar("inj01", "ciclo", (t(7, 50), 30000))
    coleta(t(8))
    p.fora_do_ar = SEM_REDE
    for m in range(5, 180, 25):
        with pytest.raises(httpx.ConnectError):
            coleta(t(8, m))
        assert cursor() == t(8)                            # o cursor espera
    # enquanto isso as máquinas seguiram publicando
    p.publicar("inj01", "injecao_hora", *[(t(8) + i * 15 * MIN, 1000 + 30 * i) for i in range(1, 13)])
    p.publicar("inj01", "ciclo", *[(t(8) + i * MIN, 30000) for i in range(1, 181)])
    p.fora_do_ar = None
    r = coleta(t(11))
    assert (r.pecas, r.ciclos) == (360, 180)
    assert um(coleta.banco, "SELECT SUM(pecas) FROM contagens") == 360
    assert cursor() == t(11) and coleta.coletor.ultimo_erro == ""


def test_uma_consulta_que_falha_segura_a_passada_inteira(coleta):
    """Antes o erro era engolido como 'variável inexistente' e o cursor andava por cima."""
    p = coleta.plataforma
    p.publicar("inj01", "ciclo", (t(7, 50), 30000))
    p.publicar("inj01", "injecao_hora", (t(7, 45), 1000))
    coleta(t(8))
    p.publicar("inj01", "ciclo", (t(8, 30), 30000))
    p.publicar("inj01", "injecao_hora", (t(8, 30), 1060))
    p.falhas[("inj01", "ciclo")] = erro_http(500)
    with pytest.raises(httpx.HTTPStatusError):
        coleta(t(8, 31))
    assert cursor() == t(8)
    p.falhas.clear()
    r = coleta(t(9))
    assert (r.pecas, r.ciclos) == (60, 1) and cursor() == t(9)


def test_o_laco_mostra_a_falha_em_palavras(coleta):
    col = coleta.coletor
    casos = [(SEM_REDE, "Sem resposta da plataforma"), (httpx.ReadTimeout("demorou"), "Sem resposta da plataforma"),
             (erro_http(401), "recusou o token (HTTP 401)"), (erro_http(503), "respondeu com erro (HTTP 503)"),
             (ValueError("outra coisa"), "ValueError: outra coisa")]
    for falha, texto in casos:
        col._registrar_erro(falha)
        assert texto in col.status()["ultimo_erro"] and col.status()["fase"] == "erro"


def test_maquina_que_nao_existe_na_conta(coleta):
    p = coleta.plataforma
    del p.leituras["inj02"]
    p.publicar("inj01", "ciclo", (t(7, 50), 30000))
    assert coleta(t(8)).ciclos == 1                        # a que existe é coletada
    assert coleta.coletor.ultimo_erro == "inj02: não existe na plataforma"

    p.leituras = {"de_outra_empresa": {}}                  # token trocado: nenhuma existe
    with pytest.raises(RuntimeError, match="Confira o token"):
        coleta(t(9))
    assert cursor() == t(8)


# ---------------------------------------------------- como o dispositivo vira máquina
def ativas():
    return [m["codigo"] for m in cadastros.listar_maquinas(so_ativas=True)]


def test_dispositivo_novo_entra_sozinho(coleta):
    """Criado na plataforma com a coleta já ligada: ninguém clica em nada."""
    p = coleta.plataforma
    p.publicar("inj01", "ciclo", (t(7, 59), 30000))
    coleta(t(8))
    p.nomes["inj03"] = "Injetora 03"
    p.publicar("inj03", "cavidade", (t(8, dia=-3), 4))
    p.publicar("inj03", "injecao_hora", (t(7, 45), 100))
    coleta(t(8, 1))
    assert ativas() == ["inj01", "inj02"] and p.listagens == 0         # sem ciclo ainda: pode ser um gateway

    p.publicar("inj03", "ciclo", (t(8, 1, 30), 31000))
    p.publicar("inj03", "injecao_hora", (t(8, 1, 40), 104))
    r = coleta(t(8, 2))
    m = cadastros.obter_maquina_por_codigo("inj03")
    assert (m["plataforma"], m["nome"], m["tipo"], m["ativo"]) == ("jkcontrol", "Injetora 03", "injetora", 1)
    assert (r.ciclos, r.pecas) == (1, 4)                   # o que publicou antes de entrar é a base
    assert um(coleta.banco, "SELECT valor FROM sinais WHERE maquina_id = ? AND variavel = 'cavidade'", m["id"]) == 4
    coleta(t(8, 3))
    assert p.listagens == 1                                # dali em diante é uma máquina como as outras


def test_quem_fica_de_fora_e_quando_volta(coleta):
    p, inj02 = coleta.plataforma, cadastros.obter_maquina_por_codigo("inj02")
    with coleta.banco.get_conn() as c:                     # o gestor tirou dos painéis
        c.execute("UPDATE maquinas SET ativo = 0, atualizado_ms = criado_ms + 1 WHERE id = ?", (inj02["id"],))
    for d in ("inj01", "inj02"):
        p.publicar(d, "ciclo", (t(7, 50), 30000))
    p.publicar("porta", "aberta", (t(7, 50), 1))
    p.publicar("parada_ha_meses", "ciclo", (t(8, dia=-31), 30000))
    p.publicar("parada_ha_meses", "ota_update", (t(7, 50), 1))             # comando da plataforma, não produção
    coleta(t(8))
    assert ativas() == ["inj01"] and p.listagens == 0
    p.publicar("parada_ha_meses", "ciclo", (t(8, 0, 30), 30000))
    coleta(t(8, 1))
    assert ativas() == ["inj01", "parada_ha_meses"]

    # quem já é máquina fica nos painéis depois de um mês sem produzir, mesmo ativando de novo
    p.publicar("inj01", "ciclo", (t(8, dia=40), 30000))
    coleta(t(8, 1, dia=40))
    r = asyncio.run(mod.ativar_mes("jkcontrol"))
    assert (r["maquinas"], r["calados"]) == (2, 0) and ativas() == ["inj01", "parada_ha_meses"]


def test_sem_ciclo_num_banco_antigo_entra_quando_passa_a_ter(coleta):
    """Até a versão 1.17 o dispositivo sem ciclo era guardado como máquina inativa."""
    with coleta.banco.get_conn() as c:
        c.execute("INSERT INTO maquinas (plataforma, codigo, nome, ativo, criado_ms, atualizado_ms) "
                  "VALUES ('jkcontrol', 'inj03', 'Injetora 03', 0, 5, 5)")
    coleta.plataforma.publicar("inj01", "ciclo", (t(7, 50), 30000))
    coleta(t(8))
    assert ativas() == ["inj01", "inj02"]
    coleta.plataforma.publicar("inj03", "ciclo", (t(6), 30000), (t(8, 0, 30), 30000))
    assert coleta(t(8, 1)).ciclos == 2                     # o que ele já tinha publicado também vem
    assert ativas() == ["inj01", "inj02", "inj03"]


def test_a_coleta_ligada_espera_a_primeira_maquina(coleta):
    """Instalação nova: a coleta é ligada antes de qualquer máquina publicar."""
    p, col = coleta.plataforma, coleta.coletor
    with coleta.banco.get_conn() as c:
        c.execute("DELETE FROM maquinas")
    col._registrar_erro(SEM_REDE)                          # de antes de a plataforma responder
    coleta(t(8))
    st = col.status()
    assert "A primeira entra sozinha" in st["ultima_passada"]["aviso"]
    assert (st["fase"], st["ultimo_erro"], bool(st["ultimo_ok_ms"]), cursor()) == ("ao_vivo", "", True, 0)
    p.publicar("inj01", "ciclo", (t(8, 0, 30), 30000))
    assert coleta(t(8, 1)).ciclos == 1 and cursor() == t(8, 1)
    assert ativas() == ["inj01"] and "aviso" not in col.status()["ultima_passada"]


def test_so_maquinas_novas_nao_percorrem_a_lacuna_antiga(coleta):
    """Instalação que ficou três meses parada e volta só com dispositivos novos: cada um traz os
    dias de histórico da configuração, não os três meses."""
    p = coleta.plataforma
    with coleta.banco.get_conn() as c:
        c.execute("DELETE FROM maquinas")
    config.set_("coletor_cursor_ms", t(8, dia=-90))
    p.publicar("inj09", "ciclo", (t(9, dia=-1), 30000), (t(7, 50), 30000))
    assert coleta(t(8)).ciclos == 2 and cursor() == t(8)
    assert len(p.consultas) == 5                           # o estado de antes + 1 dia em fatias de 6 h


# ------------------------------------------------------- quem coletava de outra origem
def test_v20_desliga_a_coleta_de_quem_vinha_de_outra_plataforma(tmp_path):
    from app.mes import db
    from app.mes.schema import MIGRATIONS

    def instalacao(nome, *cfg):
        c = sqlite3.connect(tmp_path / nome)
        c.executescript("\n".join(MIGRATIONS[:19]) + "\nPRAGMA user_version = 19;")
        c.executemany("INSERT INTO config (chave, valor, atualizado_ms) VALUES (?, ?, 1)", cfg)
        c.execute("INSERT INTO maquinas (plataforma, codigo, nome, criado_ms, atualizado_ms) VALUES ('ubidots', 'inj01', 'Injetora 01', 1, 2)")
        c.execute("INSERT INTO ciclos (maquina_id, ts_ms, duracao_ms) VALUES (1, 5, 30000)")
        c.commit(); c.close()
        db.usar_banco(tmp_path / nome); db.garantir_schema()
        return {r["chave"]: r["valor"] for r in todas(db, "SELECT chave, valor FROM config")}

    original = db.DB_PATH
    try:
        assert instalacao("a.db", ("plataforma", "ubidots"), ("ativo", "1"), ("coletor_cursor_ms", "77"), ("intervalo_s", "30")) == \
            {"plataforma": "jkcontrol", "ativo": "0", "coletor_cursor_ms": "77", "intervalo_s": "30"}
        # as máquinas e o histórico ficam como estavam até o gestor ativar na origem nova
        assert todas(db, "SELECT plataforma, codigo, ativo FROM maquinas") == [{"plataforma": "ubidots", "codigo": "inj01", "ativo": 1}]
        assert um(db, "SELECT COUNT(*) FROM ciclos") == 1
        # quem já coletava do jkcontrol.online segue ligado; quem nunca ativou, também não muda
        assert instalacao("b.db", ("plataforma", "jkcontrol"), ("ativo", "1")) == {"plataforma": "jkcontrol", "ativo": "1"}
        assert instalacao("c.db") == {}
    finally:
        db.usar_banco(original)


def maquinas_de_antes(banco, *codigos):
    with banco.get_conn() as c:
        for cod in codigos:
            c.execute("INSERT INTO maquinas (plataforma, codigo, nome, criado_ms, atualizado_ms) VALUES ('antiga', ?, ?, 1, 1)", (cod, cod))


def test_na_origem_nova_so_entra_o_que_e_dela(coleta):
    """As máquinas da origem antiga saem dos painéis com o histórico guardado. O dispositivo
    com o mesmo código de uma delas é a mesma máquina."""
    p, banco = coleta.plataforma, coleta.banco
    with banco.get_conn() as c:
        c.execute("DELETE FROM maquinas")
    maquinas_de_antes(banco, "inj01", "inj02", "inj07")
    antigas = {m["codigo"]: m["id"] for m in cadastros.listar_maquinas()}
    with banco.get_conn() as c:
        c.executemany("INSERT INTO ciclos (maquina_id, ts_ms, duracao_ms) VALUES (?, 5, 30000)", [(i,) for i in antigas.values()])
    config.set_("ativo", False)
    p.leituras.clear()
    p.nomes["empresa_inj01"] = "Injetora 01"
    p.publicar("empresa_inj01", "ciclo", (t(7), 30000))
    p.publicar("INJ02", "ciclo", (t(7), 30000))
    p.publicar("inj07", "ciclo", (t(7, dia=-45), 30000))   # calado: nem a antiga segue
    p.publicar("porta", "aberta", (t(7), 1))

    def ativar():
        return asyncio.run(mod.ativar_mes("jkcontrol"))
    assert ativar() == {"maquinas": 2, "novas": 2, "sairam": 2, "sem_ciclo": 1, "calados": 1}
    assert ativas() == ["inj02", "empresa_inj01"]          # em ordem de nome: inj02, Injetora 01
    por = {(m["plataforma"], m["codigo"]): m for m in cadastros.listar_maquinas()}
    assert por["jkcontrol", "inj02"]["id"] == antigas["inj02"]             # segue com o que já tinha
    assert {k: m["ativo"] for k, m in por.items()} == {
        ("jkcontrol", "inj02"): 1, ("jkcontrol", "empresa_inj01"): 1, ("antiga", "inj01"): 0, ("antiga", "inj07"): 0}
    assert um(banco, "SELECT COUNT(*) FROM ciclos") == 3
    st = mod.coletor.status()
    assert (st["ativo"], st["fase"]) == (True, "parado")   # a tela mostra "Começando…"

    # as duas vão trazer o estado em que estão, uma vez só: ativar de novo não repete
    assert mod._ids(config.get(mod.CHAVE_ENTRANDO)) == {m["id"] for m in cadastros.listar_maquinas(so_ativas=True)}
    config.set_(mod.CHAVE_ENTRANDO, "")
    assert (ativar()["novas"], config.get(mod.CHAVE_ENTRANDO)) == (0, "")

    p.publicar("inj07", "ciclo", (t(7, 59), 30000))        # voltou: é a mesma de antes
    coleta(t(8))
    assert cadastros.obter_maquina(antigas["inj07"])["plataforma"] == "jkcontrol" and "inj07" in ativas()


def test_verificar_a_conta(coleta):
    p = coleta.plataforma
    p.publicar("inj01", "ciclo", (t(7), 30000))
    p.publicar("inj01", "producao", (t(7), 10))            # o contador com o nome de outro firmware
    p.publicar("inj02", "ciclo", (t(7, dia=-45), 30000))
    conta = asyncio.run(mod.reconhecer_conta("jkcontrol"))
    assert [(d["label"], d["tipo"]) for d in conta["dispositivos"]] == [("inj01", "injetora"), ("inj02", "calado")]
    assert {p: (v["label"], v["existe"], v["maquinas"]) for p, v in conta["papeis"].items() if p in ("ciclo", "contador", "refugo", "cod_fun")} == \
        {"ciclo": ("ciclo", True, 2), "contador": ("producao", True, 1), "refugo": ("refugo", False, 0), "cod_fun": ("", False, 0)}
    asyncio.run(mod.ativar_mes("jkcontrol"))
    assert config.get("var_contador") == "producao"
    p.leituras.clear()
    with pytest.raises(ValueError, match="ainda não tem nenhum dispositivo"):
        asyncio.run(mod.reconhecer_conta("jkcontrol"))


# --------------------------------------------------------------- cliente e telas
def test_cliente_insiste_no_que_e_passageiro(monkeypatch):
    from app.clients import nexus
    original, pedidos, esperas, roteiro = httpx.AsyncClient, [], [], []

    def responder(request):
        pedidos.append(str(request.url))
        r = roteiro.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def dormir(s):
        esperas.append(s)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(responder)))
    monkeypatch.setattr(nexus.asyncio, "sleep", dormir)
    cli = nexus.NexusCoreClient("http://192.168.0.10:8080/", "ag_teste")

    def pedir(*respostas):
        pedidos.clear(); esperas.clear(); roteiro[:] = respostas
        return asyncio.run(cli.ultimas_leituras())

    conta = [{"label": "inj01", "variables": {"ciclo": {"value": 1, "timestamp": "2026-12-24T01:50:54.061Z"}, "vazia": {}}},
             {"label": "parada", "variables": {}}, {"name": "sem label"}]
    assert pedir(httpx.Response(200, json=conta)) == {"inj01": {"ciclo": 1798077054061}, "parada": {}}
    assert pedidos == ["http://192.168.0.10:8080/api/devices/data"]   # a plataforma instalada na fábrica
    assert pedir(httpx.Response(503), httpx.ConnectError("caiu"), httpx.Response(200, json=conta))
    assert len(pedidos) == 3 and esperas == [1.0, 2.0]
    assert pedir(httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json=[])) == {}
    assert esperas == [7.0]
    for respostas, erro, tentativas in (([httpx.Response(502)] * 3, httpx.HTTPStatusError, 3),
                                        ([httpx.ConnectError("x")] * 3, httpx.ConnectError, 3),
                                        ([httpx.Response(401)], httpx.HTTPStatusError, 1),        # não passa sozinho
                                        ([httpx.ReadTimeout("x")], httpx.ReadTimeout, 1),         # prenderia a tela
                                        ([httpx.Response(200, json={"message": "?"})], ValueError, 1)):
        with pytest.raises(erro):
            pedir(*respostas)
        assert len(pedidos) == tentativas


def test_ciclo_da_plataforma_vem_em_milissegundos():
    from app.mes.ingestao import duracao_ms
    from app.transforms import format_value, get_transform
    assert format_value(33962, get_transform("jkcontrol", "ciclo")) == "33,962 s"
    assert duracao_ms(33962, "jkcontrol") == 33962
    assert duracao_ms(585, "jkcontrol") == 585             # toque rápido na bancada, não 585 segundos


def test_ao_vivo_diz_quem_nao_publica_a_variavel(monkeypatch):
    import time

    from app import live

    class Conta:
        consultas = []

        async def list_devices(self):
            return [{"label": "inj01", "name": "Injetora 01"}, {"label": "porta", "name": "Porta"}]

        async def list_variables(self, variable_label=None):
            return [{"label": variable_label, "device": {"label": "inj01"}}]

        async def get_values(self, dispositivo, variavel, ini, fim, page_size):
            self.consultas.append(dispositivo)
            return [ValuePoint(int(time.time() * 1000) - 5000, 34000)]

    monkeypatch.setattr(live, "_client", lambda _: Conta())
    monkeypatch.setattr(live, "_CACHE", {})
    a, b = asyncio.run(live.get_live_snapshot("jkcontrol", "ciclo"))
    assert (a["name"], a["status"], a["last_value"], a["unit"]) == ("Injetora 01", "ativo", 34.0, "s")
    assert (b["name"], b["status"], b["error"]) == ("Porta", "erro", "Não publica a variável 'ciclo'")
    assert Conta.consultas == ["inj01"]


def test_previa_do_relatorio_converte_uma_vez_so(monkeypatch):
    """Mínimo, máximo e média saíam convertidos duas vezes (0,034 s num ciclo de 34 s)."""
    from app import main as principal

    class Conta:
        async def get_values(self, *_):
            return [ValuePoint(t(8), 33000), ValuePoint(t(9), 35000, {"op_rfid": "1"})]

    monkeypatch.setattr(principal, "_client", lambda _: Conta())
    d = asyncio.run(principal.api_preview("jkcontrol", "inj01", "ciclo"))
    assert {k: d["stats"][k] for k in ("min", "max", "mean")} == {"min": "33,000 s", "max": "35,000 s", "mean": "34,000 s"}
    assert (d["stats"]["min_raw"], d["points"][0]["value"]) == (33000, "35,000 s")
    d = asyncio.run(principal.api_preview("jkcontrol", "inj01", "injecao_hora"))       # sem conversão: como veio
    assert d["stats"]["mean"] == "34.000,000"


def test_telas_mostram_so_a_origem_atual(banco):
    from fastapi.testclient import TestClient

    from app import main as principal
    from app.auth import COOKIE_NAME, create_session_cookie
    from app.auth.db import create_user
    create_user("gestor_t", "senha-de-teste", "gestor")
    cli = TestClient(principal.app)
    cli.cookies.set(COOKIE_NAME, create_session_cookie("gestor_t"))
    for pagina in ("/config", "/live", "/", "/oee", "/paradas", "/mes"):
        html = cli.get(pagina).text
        assert "JKControl (jkcontrol.online)" in html and "ubidots" not in html.lower(), pagina
    assert "Origem dos dados" in cli.get("/config").text
    r = cli.get("/api/devices?platform=ubidots")           # link salvo de antes
    assert (r.status_code, r.json()["detail"]) == (400, "Plataforma desconhecida: ubidots")
