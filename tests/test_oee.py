"""Tela OEE do menu e o PDF dela: com o MES ativo, os números da Fábrica; sem ele, a calculadora sobre a plataforma.

A OP que nasce do cartão não tem molde nem produto. O tempo ideal dela usa as cavidades que o painel informa:
com 1 peça por ciclo no lugar de 4, qualquer máquina que rodasse um quarto do tempo teria performance de 100%.
"""
import asyncio
import json

import pytest

from apoio import C, ingerir, t
from app import fonte
from app.ai import mes_tools, tools
from app.auth import permissoes
from app.cadastros import create_codigo
from app.clients.base import ValuePoint
from app.mes import cadastros, config, extrusao, operadores, producao
from app.mes.ingestao import Opcoes
from test_ia_mes import GESTOR
from test_paradas import entrar, texto_do_pdf

AGORA = t(18)
SEGUNDO = 1000


def ciclos(ini, fim, passo_s=30):
    """Leituras de ciclo (ms) de `ini` a `fim`: a máquina faz um a cada `passo_s`."""
    return [C(ts, passo_s * SEGUNDO) for ts in range(ini + passo_s * SEGUNDO, fim + 1, passo_s * SEGUNDO)]


def contador(leituras, cavidades, base=0):
    """O totalizador de peças depois de cada ciclo."""
    return [C(p.ts_ms, base + cavidades * (i + 1)) for i, p in enumerate(leituras)]


def manha(cavidades=4):
    """inj01 das 8h às 12h: roda 8h–9h e 10h–12h (parada sem motivo no meio), ciclos de 30 s."""
    rodando = ciclos(t(8), t(9)) + ciclos(t(10), t(12))
    return {"op": [C(t(8), 1, op_rfid="112729")], "cavidade": [C(t(7), cavidades)], "alerta": [C(t(7), 60)],
            "ciclo": rodando, "contador": [C(t(8), 0), *contador(rodando, cavidades)],
            "parada": [C(t(8), 0), C(t(9, 1), 1), C(t(10), 0), C(t(12, 1), 1)]}


@pytest.fixture()
def fabrica(banco, maq, monkeypatch):
    monkeypatch.setattr(producao, "agora_ms", lambda: AGORA)
    config.set_("ativo", "1")
    ingerir(banco, maq, agora=AGORA, opcoes=Opcoes.da_config(), **manha())
    return maq


@pytest.fixture()
def tela(fabrica, monkeypatch):
    monkeypatch.setattr(fonte.settings, "jkcontrol_token", "ag_teste")
    return entrar("gestor")


def ver(cli, **filtros):
    r = cli.get("/api/oee", params={"periodo": "hoje", **filtros})
    assert r.status_code == 200, r.text
    return r.json()


def da_maquina(ini, fim, maq):
    return producao.oee(ini, fim, maq["id"])["maquinas"][0]


# ------------------------------------------------------------ a conta do MES
def test_a_op_do_cartao_usa_as_cavidades_do_painel(fabrica):
    m = da_maquina(t(8), t(12), fabrica)
    assert (m["pecas"], m["planejado_s"], m["parado_s"], m["produzindo_s"]) == (1440, 14400, 3600, 10800)
    # 1.440 peças ÷ 4 cavidades = 360 ciclos de 30 s = as 3 horas que ela rodou
    assert (m["ideal_s"], m["performance"], m["disponibilidade"]) == (10800, 1.0, 0.75)


def test_a_performance_deixa_de_ficar_presa_em_100(banco, fabrica):
    # à tarde ela roda sem parar, mas metade dos ciclos sai em 45 s: a referência é o ciclo que ela sustenta (30 s)
    lentos = ciclos(t(14), t(15), 45) + ciclos(t(15), t(16))
    ingerir(banco, fabrica, agora=AGORA, opcoes=Opcoes.da_config(), ciclo=lentos,
            contador=contador(lentos, 4, base=1440), parada=[C(t(14), 0)])
    m = da_maquina(t(13, 40), t(16), fabrica)          # parada até as 14h
    assert m["ciclo_estimado"] and m["performance"] == pytest.approx((80 + 120) * 30 / 7200)


def test_cada_contagem_usa_as_cavidades_daquela_hora(banco, fabrica):
    """O painel passa de 4 para 2 cavidades no meio da OP: 240 peças a 2 valem o mesmo tempo que 480 a 4."""
    tarde = ciclos(t(14), t(15))
    ingerir(banco, fabrica, agora=AGORA, opcoes=Opcoes.da_config(), cavidade=[C(t(13), 2)], ciclo=tarde,
            contador=contador(tarde, 2, base=1440), parada=[C(t(14), 0)])
    m = da_maquina(t(8), t(15), fabrica)
    assert (m["pecas"], m["ideal_s"]) == (1440 + 240, 10800 + 3600)


def test_o_cadastro_vale_mais_que_o_painel_e_o_painel_mais_que_o_padrao_da_maquina(banco, fabrica):
    def ideal():
        return da_maquina(t(8), t(12), fabrica)["ideal_s"]
    cadastros.atualizar_maquina(fabrica["id"], {"cavidades_padrao": 2})
    assert ideal() == 10800                                            # as 4 do painel
    with banco.get_conn() as c:
        c.execute("UPDATE sinais SET valor = 0 WHERE variavel = 'cavidade'")
    assert ideal() == min(21600, 1440 / 2 * 30)                        # o painel não informou: as 2 da máquina
    with banco.get_conn() as c:
        c.execute("UPDATE ordens SET cavidades = 8, ciclo_padrao_s = 24")
    assert ideal() == 1440 / 8 * 24                                    # as da OP


def test_desempenho_do_operador_usa_as_mesmas_cavidades(banco, fabrica):
    with banco.get_conn() as c:
        c.execute("UPDATE ordens SET ciclo_padrao_s = 24")
        c.execute("INSERT INTO sinais (maquina_id, variavel, ts_ms, codigo) VALUES (?, 'funcionario', ?, '38')",
                  (fabrica["id"], t(8)))
    (p,) = operadores.relatorio(t(8), t(12))["operadores"]
    assert p["pecas"] == 1440 and p["desempenho"] == pytest.approx(360 * 24 / 10800)


def test_o_periodo_comeca_quando_o_mes_conhece_a_maquina(banco, fabrica):
    """A máquina entrou hoje às 7h; nos seis dias de antes o MES não sabe se ela rodou."""
    antes = da_maquina(t(6, dia=-6), t(12), fabrica)
    assert antes["planejado_s"] == 4 * 3600 == da_maquina(t(6), t(12), fabrica)["planejado_s"]
    assert antes["disponibilidade"] == 0.75
    # a última leitura de antes do histórico já dizia que ela estava parada: conta desde ali
    dois = cadastros.obter_maquina_por_codigo("inj02")
    vazia = da_maquina(t(6, dia=-6), t(12), dois)
    assert (vazia["planejado_s"], vazia["disponibilidade"], vazia["oee"]) == (0, None, None)
    ingerir(banco, dois, agora=AGORA, opcoes=Opcoes.da_config(), parada=[C(t(20, dia=-1), 1)])
    parada = da_maquina(t(6, dia=-6), t(12), dois)
    assert (parada["planejado_s"], parada["parado_s"], parada["disponibilidade"]) == (16 * 3600, 16 * 3600, 0)


def test_producao_sem_op_nao_mistura_os_moldes(banco, maq, monkeypatch):
    """Sem OP, cada molde tem o ciclo dele: 120 ciclos de 30 s e 60 de 40 s, com 2 cavidades cada um."""
    monkeypatch.setattr(producao, "agora_ms", lambda: AGORA)
    a, b = (cadastros.salvar_molde({"codigo": cod, "descricao": cod, "cavidades": 2, "ciclo_padrao_s": s})
            for cod, s in (("M-30", 30), ("M-40", 40)))
    with banco.get_conn() as c:
        for i, (molde, pecas) in enumerate([(a, 240), (b, 120)]):
            c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, molde_id) VALUES (?, ?, ?, ?, ?)",
                      (maq["id"], t(9 + i), t(8 + i, 30), pecas, molde))
    assert da_maquina(t(8), t(10), maq)["ideal_s"] == 120 * 30 + 60 * 40


# ------------------------------------------------------------- com o MES ativo
def test_mostra_o_oee_e_onde_foi_o_tempo(tela, banco, fabrica):
    create_codigo("motivo", "10", "Troca de molde", "Setup", classe="setup")
    with banco.get_conn() as c:
        c.execute("UPDATE ordens SET ciclo_padrao_s = 24")
        c.execute("UPDATE paradas SET motivo_codigo = '10' WHERE inicio_ms = ?", (t(9),))
        c.execute("INSERT INTO refugos (maquina_id, ts_ms, quantidade) VALUES (?, ?, 144)", (fabrica["id"], t(11)))
    d = ver(tela, inicio="2026-11-03T08:00", fim="2026-11-03T12:00", periodo="datas")
    assert (d["fonte"], d["maquina"], d["periodo"]["rotulo"]) == ("mes", "", "03/11/2026 08:00 a 03/11/2026 12:00")
    g = d["geral"]
    assert (g["disponibilidade"], g["performance"], g["qualidade"]) == (0.75, pytest.approx(0.8), 0.9)
    assert (g["pecas"], g["refugo"], g["planejado_s"], g["produzindo_s"], g["ideal_s"]) == (1440, 144, 14400, 10800, 8640)
    # setup 25%; 24 s no lugar de 30 perde 15% (0,75 × 0,2); refugo 6% (0,6 × 0,1); o que sobra é o OEE
    assert [(p["nome"], p["pct"], p["tempo_s"]) for p in d["perdas"]] == [
        ("Produção boa", pytest.approx(54), pytest.approx(7776)), ("Paradas", 0, 0), ("Setup", 25, 3600),
        ("Ritmo abaixo do padrão", pytest.approx(15), pytest.approx(2160)), ("Refugo", pytest.approx(6), pytest.approx(864))]
    (m,) = [x for x in d["por_maquina"] if x["oee"] is not None]
    assert (m["nome"], m["oee"], m["totais"][0]["quantidade"]) == ("Injetora 01", pytest.approx(0.54), 1440)


def test_avisa_o_que_pesa_no_numero(tela, banco):
    d = ver(tela)
    estimada, parte, sem_producao = d["avisos"]
    assert estimada.startswith("* Performance estimada") and d["cartoes"][2]["nome"] == "Performance *"
    assert "Injetora 01 (desde 03/11 08:00)" in parte and "sem produção" in sem_producao
    with banco.get_conn() as c:
        c.execute("UPDATE contagens SET pecas = pecas * 2")                    # contou em dobro
    d = ver(tela)
    assert d["geral"]["performance"] == 1 and any("limitada a 100%: Injetora 01." in a for a in d["avisos"])
    do_mes = json.loads(asyncio.run(mes_tools.executar("mes_oee", {"periodo": "hoje"}, GESTOR)))
    assert do_mes["avisos"] == d["avisos"]                                     # a IA avisa o mesmo
    with banco.get_conn() as c:
        c.execute("DELETE FROM ciclos WHERE ts_ms > ?", (t(8, 5),))            # 10 ciclos não servem de referência
    d = ver(tela)
    assert (d["geral"]["performance"], d["geral"]["oee"]) == (None, None) and any("poucos ciclos" in a for a in d["avisos"])
    assert [p["nome"] for p in d["perdas"]] == ["Rodando", "Paradas", "Setup"] and sum(p["pct"] for p in d["perdas"]) == pytest.approx(100)


def memorial(d):
    return {nome: (conta, valor) for nome, conta, valor in d["memorial"]}


def test_o_memorial_mostra_o_tempo_ideal_inteiro_e_diz_do_limite(tela, banco):
    d = ver(tela)
    assert memorial(d)["Tempo ideal"][1] == "3h 00m" and "Tempo ideal com o limite" not in memorial(d)
    assert memorial(d)["Performance"] == ("tempo ideal ÷ tempo rodando = 3h 00m ÷ 3h 00m", "100,0%")
    assert d["cartoes"][2]["nota"] == "tempo ideal de 3h 00m em 3h 00m rodando"
    with banco.get_conn() as c:
        c.execute("UPDATE contagens SET pecas = pecas * 2")                    # peças para 6 h, em 3 h rodando
    d = ver(tela)
    assert (memorial(d)["Tempo ideal"][1], memorial(d)["Tempo ideal com o limite"][1]) == ("6h 00m", "3h 00m")
    assert memorial(d)["Performance"] == ("tempo ideal com o limite ÷ tempo rodando = 3h 00m ÷ 3h 00m", "100,0%")
    assert d["cartoes"][2]["nota"] == "tempo ideal de 6h 00m em 3h 00m rodando, com o limite de 100%"
    texto = texto_do_pdf(tela.post("/relatorio_oee", data={"periodo": "hoje"}))
    assert "Tempo ideal com o limite" in texto and "6h 00m" in texto

    # a outra fez 1h30 em 3 h: o que sobra na primeira não cobre o que falta nela (4h30 ÷ 6h, e não 7h30 ÷ 6h)
    dois = cadastros.obter_maquina_por_codigo("inj02")
    ingerir(banco, dois, agora=AGORA, opcoes=Opcoes.da_config(), **{**manha(2), "op": []})
    with banco.get_conn() as c:
        c.execute("UPDATE sinais SET valor = 4 WHERE maquina_id = ? AND variavel = 'cavidade'", (dois["id"],))
    d = ver(tela)
    assert d["geral"]["performance"] == 0.75
    assert memorial(d)["Performance"] == ("tempo ideal com o limite ÷ tempo rodando = 4h 30m ÷ 6h 00m", "75,0%")
    assert d["cartoes"][2]["nota"] == "tempo ideal de 7h 30m em 6h 00m rodando, com o limite de 100% por máquina"

    with banco.get_conn() as c:                                                # a segunda perde a referência
        c.execute("DELETE FROM ciclos WHERE maquina_id = ?", (dois["id"],))
    assert memorial(ver(tela))["Performance"][0] == (
        "tempo ideal com o limite ÷ tempo rodando das máquinas com ritmo de referência = 3h 00m ÷ 3h 00m")
    with banco.get_conn() as c:
        c.execute("DELETE FROM ciclos")
    d = ver(tela)
    assert memorial(d)["Tempo ideal"][1] == "—" == memorial(d)["Performance"][1] and "0 s" not in str(d["memorial"])


def test_periodo_com_producao_e_quase_nenhum_tempo(tela, banco, fabrica, monkeypatch):
    with banco.get_conn() as c:
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas) VALUES (?, ?, ?, 4)", (fabrica["id"], t(6) + 300, t(6) + 200))
    monkeypatch.setattr(producao, "agora_ms", lambda: t(6) + 400)               # o dia fabril acabou de começar
    d = ver(tela)
    assert (d["geral"]["pecas"], d["geral"]["planejado_s"], d["perdas"]) == (4, 0, [])
    # tudo o que ela contou caiu dentro de uma parada
    with banco.get_conn() as c:
        c.execute("UPDATE paradas SET inicio_ms = ?, fim_ms = NULL WHERE inicio_ms = ?", (t(8), t(9)))
        c.execute("DELETE FROM paradas WHERE inicio_ms > ?", (t(8),))
    monkeypatch.setattr(producao, "agora_ms", lambda: AGORA)
    d = ver(tela, periodo="datas", inicio="2026-11-03T08:00")
    assert d["geral"]["oee"] is None and any("parada o tempo todo" in a and "Injetora 01" in a for a in d["avisos"])
    # rodou 0,3 s: a performance sai (no teto), e só um dos dois avisos vale
    with banco.get_conn() as c:
        c.execute("UPDATE paradas SET inicio_ms = inicio_ms + 300")
    d = ver(tela, periodo="datas", inicio="2026-11-03T08:00")
    assert d["geral"]["performance"] == 1 and any("limitada a 100%: Injetora 01." in a for a in d["avisos"])
    assert not any("parada o tempo todo" in a for a in d["avisos"])


def test_sao_os_mesmos_numeros_da_fabrica(tela):
    for periodo in ("hoje", "turno", "ontem", "7d", "30d"):
        aqui, la = ver(tela, periodo=periodo), tela.get("/api/mes/oee", params={"periodo": periodo}).json()
        assert (aqui["geral"], aqui["por_maquina"]) == (la["geral"], la["maquinas"]), periodo
        if aqui["perdas"]:
            assert sum(p["pct"] for p in aqui["perdas"]) == pytest.approx(100)
    assert ver(tela, periodo="ontem")["geral"]["oee"] is None and ver(tela, periodo="ontem")["perdas"] == []


def test_filtra_por_maquina_e_recusa_o_que_nao_existe(tela, fabrica):
    dois = cadastros.obter_maquina_por_codigo("inj02")["id"]
    assert [m["nome"] for m in ver(tela)["maquinas"]] == ["Injetora 01", "Injetora 02"]
    d = ver(tela, maquina=fabrica["id"])
    assert (d["maquina"], [m["nome"] for m in d["por_maquina"]]) == ("Injetora 01", ["Injetora 01"])
    assert ver(tela, maquina=dois)["geral"]["maquinas_com_producao"] == 0
    for desconhecida in ("999", "inj01"):
        assert tela.get("/api/oee", params={"maquina": desconhecida}).status_code == 404
    for inicio, fim in (("ontem", ""), ("2026-11-03T12:00", "2026-11-03T08:00"), ("2099-01-01", "")):
        r = tela.get("/api/oee", params={"periodo": "datas", "inicio": inicio, "fim": fim})
        assert r.status_code == 400, (inicio, fim)
    assert tela.get("/api/oee", params={"periodo": "datas"}).status_code == 400          # sem o início


def test_a_extrusora_entra_em_kg(tela, banco):
    dois = cadastros.obter_maquina_por_codigo("inj02")
    extrusao.configurar_maquina(dois["id"], {"tipo": "extrusora"})
    with banco.get_conn() as c:
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, rotacoes, segundos, fator) "
                  "VALUES (?, ?, ?, 50.5, 505, 60, 0.1)", (dois["id"], t(9), t(9) - 30_000))
    d = ver(tela)
    m = next(x for x in d["por_maquina"] if x["id"] == dois["id"])
    assert (m["kg"], m["performance"], m["sem_ritmo_nominal"]) == (50.5, None, True)
    assert [(x["unidade"], x["quantidade"]) for x in d["geral"]["totais"]] == [("PC", 1440), ("KG", 50.5)]
    texto = texto_do_pdf(tela.post("/relatorio_oee", data={"periodo": "hoje"}))
    assert "1.440 pç · 50,5 kg" in texto and "sem vazão" in texto


# --------------------------------------------------------------- PDF e página
def test_pdf_traz_os_numeros_da_tela(tela, fabrica):
    cadastros.atualizar_maquina(fabrica["id"], {"nome": "Injetora <01> & Cia"})
    datas = {"periodo": "datas", "inicio": "2026-11-03T08:00", "fim": "2026-11-03T12:00"}
    texto = texto_do_pdf(tela.post("/relatorio_oee", data=datas))
    for trecho in ("Relatório de OEE", "03/11/2026 08:00 a 03/11/2026 12:00", "Injetora <01> & Cia", "75,0%", "100,0% *",
                   "1.440", "Onde foi o tempo planejado", "Produção boa", "3h 00m", "1h 00m", "Memorial de cálculo"):
        assert trecho in texto, trecho
    assert "Máquina Injetora" not in texto and "None" not in texto
    dois = cadastros.obter_maquina_por_codigo("inj02")["id"]
    texto = texto_do_pdf(tela.post("/relatorio_oee", data={"periodo": "hoje", "maquina": dois}))
    assert "Injetora 02" in texto and "Nenhuma produção no período" in texto
    # o link que a IA gravou numa conversa antiga traz os campos de antes: recusa, e não sai o relatório de outra coisa
    antigo = {"platform": "jkcontrol", "device": "empresa_inj01", "variable": "ciclo", "start": "", "end": "", "ciclo_ideal": "30"}
    assert tela.post("/relatorio_oee", data=antigo).status_code == 422


def test_pdf_so_para_quem_pode_gerar_relatorio(tela, monkeypatch):
    assert 'id="o-pdf"' in tela.get("/oee").text
    monkeypatch.setattr(permissoes, "pode", lambda u, p: p != "relatorios")
    monkeypatch.setattr(permissoes, "do_usuario", lambda u: {p: p != "relatorios" for p in permissoes.PERMISSOES})
    operador = entrar("operador")
    pagina = operador.get("/oee")
    assert pagina.status_code == 200 and 'id="o-pdf"' not in pagina.text
    assert operador.post("/relatorio_oee", data={"periodo": "hoje"}).status_code == 403


# ----------------------------------------------------------- sem o MES (plataforma)
class Conta:
    """A plataforma com uma injetora de 30 s por ciclo; o ciclo vem em ms, e um deles é uma parada de 10 min."""

    async def list_devices(self):
        return [{"label": "empresa_inj01", "name": "Injetora 01"}, {"label": "empresa_medidor", "name": "Medidor"}]

    async def get_values_completos(self, label, variavel, ini, fim, page_size=5000):
        assert variavel == "ciclo"
        pontos = [*ciclos(t(8), t(10)), C(t(10, 10), 600_000)] if label == "empresa_inj01" else []
        return [ValuePoint(p.ts_ms, p.valor, None) for p in pontos if ini <= p.ts_ms < fim]

    get_values = get_values_completos


@pytest.fixture()
def sem_mes(tela, monkeypatch):
    config.set_("ativo", "0")
    monkeypatch.setattr(fonte, "make_client", lambda *_: Conta())
    return tela


DATAS = {"periodo": "datas", "inicio": "2026-11-03T08:00", "fim": "2026-11-03T12:00"}


def test_sem_o_mes_calcula_pelos_ciclos_da_plataforma(sem_mes):
    vazia = ver(sem_mes)                                # abrir a tela: as máquinas para escolher, sem conta nenhuma
    assert (vazia["fonte"], vazia["geral"], vazia["por_maquina"], vazia["perdas"]) == ("plataforma", None, [], [])
    assert [m["id"] for m in vazia["maquinas"]] == ["empresa_inj01", "empresa_medidor"]
    pedido = {**DATAS, "maquina": "empresa_inj01", "ciclo_ideal": 24, "cavidades": 4, "refugo": 96}
    d = ver(sem_mes, **pedido)
    g = d["geral"]
    # 240 ciclos de 30 s em 4 h = metade do tempo; 24 s de ideal = 80%; 960 peças com 96 de refugo = 90%
    assert (g["pecas"], g["refugo"], g["planejado_s"], g["produzindo_s"]) == (960, 96, 14400, 7200)
    assert (g["disponibilidade"], g["performance"], g["qualidade"], g["oee"]) == (
        0.5, pytest.approx(0.8), 0.9, pytest.approx(0.36))
    assert sum(p["pct"] for p in d["perdas"]) == pytest.approx(100)
    assert any("1 ciclo" in a for a in d["avisos"])                      # o de 10 min virou parada
    texto = texto_do_pdf(sem_mes.post("/relatorio_oee", data=pedido))
    assert "Injetora 01" in texto and "36,0%" in texto and "960" in texto
    d = ver(sem_mes, **{**pedido, "ciclo_ideal": 36})                    # mais rápida que o ideal informado
    assert (memorial(d)["Tempo ideal"][1], memorial(d)["Tempo ideal com o limite"][1]) == ("2h 24m", "2h 00m")
    assert d["geral"]["performance"] == 1 and d["cartoes"][2]["nota"].endswith("em 2h 00m rodando, com o limite de 100%")
    assert ver(sem_mes, **{**pedido, "maquina": "empresa_medidor"})["geral"]["oee"] is None


def test_sem_o_mes_pede_a_maquina_e_o_ciclo(sem_mes):
    assert sem_mes.get("/api/oee", params={**DATAS, "maquina": "empresa_inj01"}).status_code == 400
    assert sem_mes.get("/api/oee", params={**DATAS, "maquina": "outra", "ciclo_ideal": 24}).status_code == 404
    assert sem_mes.post("/relatorio_oee", data={**DATAS, "ciclo_ideal": 24}).status_code == 400


def test_a_ia_sem_o_mes_da_o_mesmo_numero(sem_mes, monkeypatch):
    monkeypatch.setattr(tools, "make_client", lambda *_: Conta())
    monkeypatch.setattr(tools, "_DEVICES_CACHE", {})
    d = asyncio.run(tools.t_compute_oee("jkcontrol", "inj01", "ciclo", "2026-11-03T08:00", "2026-11-03T12:00",
                                        ciclo_ideal=24, refugo=96, cavidades=4))
    assert (d["pecas_totais"], d["formatted"]["oee_pct"]) == (960, "36.0%")
    link = asyncio.run(tools.t_generate_report_link("oee", "jkcontrol", "inj01", "ciclo", "2026-11-03T08:00",
                                                    "2026-11-03T12:00", ciclo_ideal=24, refugo=96, cavidades=4))
    assert "36,0%" in texto_do_pdf(sem_mes.post(link["url"], data=link["params"]))


def test_plataforma_fora_do_ar_vira_aviso(sem_mes, monkeypatch):
    class Fora:
        async def list_devices(self):
            raise RuntimeError("sem resposta")
    monkeypatch.setattr(fonte, "make_client", lambda *_: Fora())
    r = sem_mes.get("/api/oee")
    assert (r.status_code, r.json()["detail"]) == (502, "sem resposta")
