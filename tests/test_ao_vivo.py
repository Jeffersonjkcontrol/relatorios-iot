"""Dashboard ao vivo (app/live.py): o que está em cada máquina agora, com o que a plataforma tem de
mais novo por cima do que o MES guardou."""
import asyncio
import json
from contextlib import contextmanager

import pytest

from apoio import MOLDE, t
from app import cadastros as legenda, live
from app.ai import mes_tools
from app.mes import cadastros, config, ordens, producao
from app.mes.db import get_conn
from test_coletor import SEM_REDE, coleta, erro_http  # noqa: F401 (fixture)
from test_extrusao import extrusora
from test_fase1 import chave, cliente, como  # noqa: F401 (fixtures)
from test_ia_mes import OPERADOR

OP = {"op_rfid": "4711"}
SEM_MOTIVO = "Sem motivo apontado"


@pytest.fixture()
def tela(coleta, monkeypatch):
    """`tela(agora, *extras)`: os cartões daquele instante, por dispositivo. inj01 e inj02 estão no
    MES, e `tela.coletar(agora)` é uma passada do coletor."""
    p = coleta.plataforma
    monkeypatch.setattr(live, "make_client", lambda *_: p)
    monkeypatch.setattr(live, "_CACHE", {})
    monkeypatch.setattr(live, "_TRAVA", asyncio.Lock())
    for m in (live, producao):
        monkeypatch.setattr(m, "agora_ms", lambda: coleta.relogio[0])

    def ver(agora, *extras):
        coleta.relogio[0] = agora
        live._CACHE.clear()
        ver.resposta = asyncio.run(live.ao_vivo("jkcontrol", list(extras)))
        return {c["label"]: c for c in ver.resposta["cartoes"]}

    ver.plataforma, ver.coletar = p, coleta
    legenda.create_codigo("funcionario", "1001", "Ana Souza")
    legenda.create_codigo("funcionario", "1002", "Bia Lima")
    legenda.create_codigo("motivo", "30", "Troca de molde", classe="setup")
    legenda.create_codigo("motivo", "99", "Liberada", classe="producao")
    return ver


def ordem(numero, quantidade=1000, **dados):
    produto = cadastros.obter_produto_por_codigo("TP-01")
    pid = produto["id"] if produto else cadastros.salvar_produto({"codigo": "TP-01", "descricao": "Tampa azul"})
    oid = ordens.criar({"numero": numero, "produto_id": pid, "quantidade": quantidade, **dados})
    ordens.liberar(oid)
    return oid


# ------------------------------------------------------------- fora do MES
def test_painel_fora_do_mes_ja_mostra_op_operador_e_producao(tela):
    """O painel de bancada, que ninguém marcou no MES: tudo sai das últimas leituras dele."""
    p = tela.plataforma
    p.nomes["painel"] = "Painel de teste"
    p.publicar("painel", "op_rfid", (t(9), 1, OP))
    p.publicar("painel", "fun_rfid", (t(8, 50), 1, {"fun_rfid": "1001"}))
    p.publicar("painel", "parada", (t(9, 34), 0))
    # o primeiro ciclo depois da parada traz a parada inteira: não entra no típico
    p.publicar("painel", "ciclo", (t(9, 35), 271000, OP), *[(t(9, 35, 20 * i), 20000, {**OP, "molde": MOLDE}) for i in range(1, 6)])
    p.publicar("painel", "injecao_hora", (t(9, 30, 3), 184, OP))
    c = tela(t(9, 37))["painel"]
    assert (c["nome"], c["maquina"], c["no_mes"], c["status"], c["parada"]) == ("Painel de teste", True, False, "produzindo", None)
    assert c["operador"] == {"codigo": "1001", "nome": "Ana Souza", "desde_ms": t(8, 50)}
    assert c["op"] == {"numero": "4711"} and c["contador"] == {"pecas": 184, "ts_ms": t(9, 30, 3)}
    assert c["ciclo"] == {"atual_s": 20.0, "ha_s": 20, "padrao_s": None, "tipico_s": 20.0, "tendencia": ""}
    assert c["molde"] == {"codigo": "89-0001", "descricao": "Tampa"}
    assert (c["ultima_ms"], c["calada_s"], c["producao_dia"]) == (t(9, 36, 40), 20, None)


def test_contagem_de_antes_do_cartao_nao_vale_para_a_op_que_entrou(tela):
    """Com o cartão o painel ainda publica uma vez o total de antes; no 1º cartão, já com a OP nova."""
    p = tela.plataforma
    p.publicar("painel", "injecao_hora", (t(9), 306, OP))
    p.publicar("painel", "op_rfid", (t(9), 1, {"op_rfid": "4712"}))
    p.publicar("sem_op", "injecao_hora", (t(9), 50))
    p.publicar("novo", "injecao_hora", (t(9), 1858, OP))
    p.publicar("novo", "op_rfid", (t(9), 1, OP))
    cartoes = tela(t(9, 5))
    assert cartoes["novo"]["op"] == {"numero": "4711"} and cartoes["novo"]["contador"] is None
    assert cartoes["painel"]["op"] == {"numero": "4712"} and cartoes["painel"]["contador"] is None
    assert cartoes["sem_op"]["op"] is None and cartoes["sem_op"]["contador"] == {"pecas": 50, "ts_ms": t(9)}
    p.publicar("painel", "injecao_hora", (t(9, 15), 12, {"op_rfid": "4712"}))
    assert tela(t(9, 16))["painel"]["contador"] == {"pecas": 12, "ts_ms": t(9, 15)}


def test_ciclo_da_op_anterior_logo_depois_da_troca_nao_a_traz_de_volta(tela):
    p = tela.plataforma
    ordem("4711"), ordem("4712")
    for d in ("inj01", "painel"):                                              # no MES e fora dele
        p.publicar(d, "op_rfid", (t(8), 1, OP), (t(9), 1, {"op_rfid": "4712"}))
    tela.coletar(t(9, 0, 30))
    for d in ("inj01", "painel"):
        p.publicar(d, "ciclo", (t(9, 0, 40), 60000, OP))                       # medido antes da troca
    assert [tela(t(9, 1))[d]["op"]["numero"] for d in ("inj01", "painel")] == ["4712", "4712"]
    for d in ("inj01", "painel"):
        p.publicar(d, "ciclo", (t(9, 5), 60000, OP))                           # já não é resto da troca
    assert [tela(t(9, 5, 10))[d]["op"]["numero"] for d in ("inj01", "painel")] == ["4711", "4711"]


def test_parada_fora_do_mes_conta_da_ultima_injecao(tela):
    p = tela.plataforma

    def parada(agora):
        c = tela(agora)["painel"]
        assert c["status"] == "parada"
        return c["parada"]["inicio_ms"], c["parada"]["nome"]

    p.publicar("painel", "ciclo", (t(9), 20000, OP))
    p.publicar("painel", "maq_rfid", (t(8, 40), 1, {"maq_rfid": "30"}))        # de uma parada anterior
    p.publicar("painel", "parada", (t(9, 5), 1), (t(9, 30), 1))                # religou e repetiu o aviso
    assert parada(t(9, 40)) == (t(9), SEM_MOTIVO)
    p.publicar("painel", "maq_rfid", (t(9, 41), 1, {"maq_rfid": "30"}))
    assert parada(t(9, 42)) == (t(9), "Troca de molde")
    p.publicar("painel", "maq_rfid", (t(9, 43), 1, {"maq_rfid": "99"}))        # o de liberação não é motivo
    assert parada(t(9, 44)) == (t(9), SEM_MOTIVO)
    p.publicar("painel", "ciclo", (t(9, 45), 20000, OP))                       # voltou
    c = tela(t(9, 46))["painel"]
    assert (c["status"], c["parada"]) == ("produzindo", None)
    assert tela(t(9, 49))["painel"]["status"] == "ociosa"                      # 4 min sem ciclo, sem aviso de parada


def test_ociosa_diz_ha_quanto_tempo_foi_o_ultimo_ciclo(tela):
    p = tela.plataforma
    for d in ("inj01", "painel"):                                              # no MES e fora dele
        p.publicar(d, "parada", (t(8), 0))
        p.publicar(d, "ciclo", (t(9), 20000))
    tela.coletar(t(9, 1))
    cartoes = tela(t(9, 12))
    assert [(cartoes[d]["status"], cartoes[d]["ciclo"]["ha_s"]) for d in ("inj01", "painel")] == [("ociosa", 720)] * 2
    p.fora_do_ar = SEM_REDE                                                    # só com o que o MES tem
    assert tela(t(9, 14))["inj01"]["ciclo"]["ha_s"] == 840


def test_painel_ligado_que_ainda_nao_produziu_esta_ocioso(tela):
    p = tela.plataforma
    for d in ("inj01", "painel"):                                              # no MES e fora dele
        p.publicar(d, "injecao_hora", (t(9), 0))
    p.publicar("inj02", "alertaparada", (t(9), 60))                            # quem manda é a plataforma, não o painel
    tela.coletar(t(9, 1))
    cartoes = tela(t(9, 5))
    assert [cartoes[d]["status"] for d in ("inj01", "painel", "inj02")] == ["ociosa", "ociosa", "sem_dados"]
    assert tela(t(10, 1))["painel"]["status"] == "sem_dados"                   # calado há mais de 1 h


def test_sem_sinal_e_a_leitura_que_ja_nao_diz_nada(tela):
    p = tela.plataforma
    p.publicar("painel", "op_rfid", (t(8), 1, OP))
    p.publicar("painel", "fun_rfid", (t(8), 1, {"fun_rfid": "7"}))
    p.publicar("painel", "parada", (t(8, 30), 1))
    p.publicar("painel", "injecao_hora", (t(9), 306, OP))
    assert tela(t(10))["painel"]["status"] == "parada"
    # O tempo de alerta é a plataforma que manda para o painel: não é sinal dele
    p.publicar("painel", "alertaparada", (t(10, 1), 60))
    c = tela(t(10, 2))["painel"]
    assert (c["status"], c["parada"], c["ultima_ms"], c["calada_s"]) == ("sem_dados", None, t(9), 62 * 60)
    assert c["op"] == {"numero": "4711"} and c["contador"]["pecas"] == 306     # como ela ficou
    assert c["operador"] == {"codigo": "7", "nome": None, "desde_ms": t(8)}
    c = tela(t(9, 1, dia=1))["painel"]                                         # um dia depois
    assert (c["status"], c["op"], c["contador"], c["operador"], c["ultima_ms"]) == ("sem_dados", None, None, None, t(9))


def test_o_que_nao_e_maquina_so_aparece_se_pedirem_a_variavel(tela):
    p = tela.plataforma
    p.publicar("agua", "nivel_pct", (t(9), 83.4, {"rssi": -71}))
    p.publicar("painel", "ciclo", (t(9), 20000))
    assert "agua" not in tela(t(9, 1))
    cartoes = tela(t(9, 1), "nivel_pct", "ciclo")
    c = cartoes["agua"]
    assert (c["maquina"], c["status"], c["ultima_ms"]) == (False, None, t(9))
    assert c["extras"] == [{"variavel": "nivel_pct", "valor": 83.4, "unidade": "", "ts_ms": t(9), "contexto": {"rssi": -71}}]
    assert [(e["variavel"], e["valor"], e["unidade"]) for e in cartoes["painel"]["extras"]] == [("ciclo", 20.0, "s")]


# ------------------------------------------------------------- no MES
def test_maquina_do_mes_mostra_meta_producao_do_dia_e_previsao(tela):
    p = tela.plataforma
    ordem("4711", ciclo_padrao_s=30, data_fim_prev="2026-11-02")
    p.publicar("inj01", "op_rfid", (t(8), 1, OP))
    p.publicar("inj01", "fun_rfid", (t(7, 50), 1, {"fun_rfid": "1001"}))
    p.publicar("inj01", "injecao_hora", (t(8), 0, OP), (t(9), 120, OP), (t(10), 240, OP))
    p.publicar("inj01", "refugo", (t(9, 30), 6, {**OP, "unidade": "peca"}))
    p.publicar("inj01", "ciclo", *[(t(9, 30, 30 * i), 28000 if i < 35 else 32000, {**OP, "molde": MOLDE}) for i in range(60)])
    tela.coletar(t(10))
    c = tela(t(10, 0, 20))["inj01"]
    assert (c["nome"], c["no_mes"], c["status"], c["contador"]) == ("Injetora 01", True, "produzindo", None)
    op = c["op"]
    assert (op["numero"], op["produto"], op["boas"], op["quantidade"], op["pct"], op["aqui"]) == \
        ("4711", "Tampa azul", 234, 1000, 23.4, {"boas": 234, "refugo": 6})
    assert t(13, 50) < op["previsao_ms"] < t(14, 10) and op["atrasada"]        # 766 peças a 192/h; era para a véspera
    assert c["producao_dia"] == [{"unidade": "PC", "sigla": "pç", "quantidade": 240}]
    assert c["operador"] == {"codigo": "1001", "nome": "Ana Souza", "desde_ms": t(7, 50)}
    assert c["ciclo"] == {"atual_s": 32.0, "ha_s": 50, "padrao_s": 30.0, "tipico_s": 28.0, "tendencia": "subindo"}
    assert c["molde"] == {"codigo": "89-0001", "descricao": "Tampa"}
    p.consultas.clear()
    tela(t(10, 0, 30))
    assert p.consultas == []                                                   # os ciclos dela já estão no banco


def test_no_conjunto_o_ciclo_padrao_e_o_do_molde_de_cada_maquina(tela):
    p = tela.plataforma
    ordem("4711", moldes=[
        {"molde_id": cadastros.salvar_molde({"codigo": codigo, "descricao": codigo, "ciclo_padrao_s": ciclo}),
         "maquina_id": cadastros.obter_maquina_por_codigo(maquina)["id"]}
        for codigo, ciclo, maquina in (("89-0001", 30, "inj01"), ("89-0002", 40, "inj02"))])
    for label in ("inj01", "inj02"):
        p.publicar(label, "op_rfid", (t(8), 1, OP))
        p.publicar(label, "ciclo", (t(8, 1), 35000, OP))
    tela.coletar(t(8, 2))
    assert {label: c["ciclo"]["padrao_s"] for label, c in tela(t(8, 2)).items()} == {"inj01": 30, "inj02": 40}
    p.publicar("inj02", "ciclo", (t(8, 3), 35000, {**OP, "molde": MOLDE}))      # o painel diz que o 89-0001 está nela
    tela.coletar(t(8, 4))
    assert tela(t(8, 4))["inj02"]["ciclo"]["padrao_s"] == 30


def test_o_que_chegou_depois_da_coleta_vai_por_cima(tela):
    p = tela.plataforma
    ordem("4711"), ordem("4712")
    p.publicar("inj01", "op_rfid", (t(8), 1, OP))
    p.publicar("inj01", "fun_rfid", (t(8), 1, {"fun_rfid": "1001"}))
    p.publicar("inj01", "injecao_hora", (t(8), 0, OP), (t(9), 120, OP))
    tela.coletar(t(10))
    p.publicar("inj01", "injecao_hora", (t(10, 0, 30), 130, OP))
    p.publicar("inj01", "op_rfid", (t(10, 0, 30), 1, {"op_rfid": "4712"}))
    p.publicar("inj01", "fun_rfid", (t(10, 0, 35), 1, {"fun_rfid": "1002"}))
    c = tela(t(10, 0, 40))["inj01"]
    assert (c["op"], c["contador"], c["operador"]["nome"]) == ({"numero": "4712"}, None, "Bia Lima")
    tela.coletar(t(10, 1))
    c = tela(t(10, 1, 10))["inj01"]
    assert (c["op"]["numero"], c["op"]["quantidade"], c["op"]["boas"]) == ("4712", 1000, 0)
    # O gestor pausa a OP na tela: o cartão dela, que a coleta já viu, não a traz de volta
    ordens.pausar(c["op"]["id"], "gest", fim_ms=t(10, 2))
    assert tela(t(10, 3))["inj01"]["op"] is None


def test_op_em_duas_maquinas_mostra_o_que_cada_uma_fez(tela):
    """O cartão é da máquina: as peças e o refugo que outra fez na mesma OP não são dela."""
    p = tela.plataforma
    ordem("4711")
    for d, feitas in (("inj01", 240), ("inj02", 60)):
        p.publicar(d, "op_rfid", (t(8), 1, OP))
        p.publicar(d, "injecao_hora", (t(8), 0, OP), (t(9), feitas, OP))
    p.publicar("inj01", "refugo", (t(8, 30), 6, {**OP, "unidade": "peca"}))
    tela.coletar(t(9, 1))
    cartoes = tela(t(9, 2))
    assert [cartoes[d]["op"]["aqui"] for d in ("inj01", "inj02")] == [{"boas": 234, "refugo": 6}, {"boas": 60, "refugo": 0}]
    assert [(cartoes[d]["op"]["boas"], cartoes[d]["op"]["pct"]) for d in ("inj01", "inj02")] == [(294, 29.4)] * 2
    (m,) = json.loads(asyncio.run(mes_tools.executar("mes_maquinas_agora", {"maquina": "inj02"}, OPERADOR)))["maquinas"]
    assert (m["op"]["boas_nesta_maquina"], m["op"]["boas_op_inteira"]) == (60, 294)


def test_maquina_do_mes_calada_ha_mais_de_um_dia_nao_mostra_a_op(tela):
    """O último cartão de OP dela pode ser de meses atrás, e a OP estar rodando em outra."""
    p = tela.plataforma
    p.publicar("inj01", "op_rfid", (t(8), 1, OP))
    p.publicar("inj01", "injecao_hora", (t(8), 0, OP), (t(9), 240, OP))
    tela.coletar(t(9, 1))
    c = tela(t(11))["inj01"]
    assert (c["status"], c["op"]["boas"], c["producao_dia"][0]["quantidade"]) == ("sem_dados", 240, 240)     # como ela ficou
    um_dia_depois = t(9, 1, dia=1)
    c = tela(um_dia_depois)["inj01"]
    assert (c["status"], c["op"], c["producao_dia"], c["ultima_ms"]) == ("sem_dados", None, None, t(9))
    p.fora_do_ar = SEM_REDE                                                    # ninguém sabe se ela calou: vale o MES
    assert tela(um_dia_depois)["inj01"]["op"]["boas"] == 240


def test_parada_do_mes_fica_com_o_inicio_e_o_motivo_dele(tela):
    p = tela.plataforma
    p.publicar("inj01", "alertaparada", (t(7), 300))
    p.publicar("inj01", "ciclo", (t(9), 20000))
    p.publicar("inj01", "parada", (t(8), 0), (t(9, 6), 1))
    p.publicar("inj01", "maq_rfid", (t(9, 7), 1, {"maq_rfid": "30"}))
    tela.coletar(t(9, 10))
    p.publicar("inj01", "maq_rfid", (t(9, 11), 1, {"maq_rfid": "99"}))
    c = tela(t(9, 12))["inj01"]
    assert (c["parada"]["inicio_ms"], c["parada"]["nome"], c["parada"]["duracao_s"]) == (t(9, 1), "Troca de molde", 11 * 60)
    p.publicar("inj01", "parada", (t(9, 13), 0))                               # voltou, e a coleta ainda não passou
    p.publicar("inj01", "ciclo", (t(9, 13, 20), 20000))
    c = tela(t(9, 13, 30))["inj01"]
    assert (c["status"], c["parada"]) == ("produzindo", None)


def test_extrusora_no_mes_e_fora_dele(tela):
    p = tela.plataforma
    extrusora("ext01")
    p.publicar("ext01", "rpm", *[(t(9, 0, 10 * i), 1250) for i in range(60)])
    p.publicar("ext02", "rpm", (t(9, 9), 1250))
    p.publicar("ext03", "rpm", (t(9, 9), 12))
    tela.coletar(t(9, 10))
    c = tela(t(9, 10, 20))
    assert c["ext01"]["status"] == "produzindo" and c["ext01"]["extrusora"]["kg_h"] == 125.0
    assert c["ext01"]["producao_dia"][0]["unidade"] == "KG"
    assert (c["ext02"]["status"], c["ext02"]["extrusora"]) == ("produzindo", {"rpm": 1250})
    assert c["ext03"]["status"] == "ociosa"                                    # abaixo da rotação mínima
    assert tela(t(9, 14))["ext02"]["status"] == "ociosa"                       # 5 min sem rotação nova


def test_extrusora_com_a_coleta_atrasada_vale_a_ultima_rotacao(tela):
    p = tela.plataforma
    extrusora("ext01")

    def ext(agora):
        c = tela(agora)["ext01"]
        return c["status"], c["extrusora"]["rpm"], c["extrusora"]["kg_h"], c["parada"] and c["parada"]["inicio_ms"]

    p.publicar("ext01", "rpm", (t(9), 1250))
    assert ext(t(9, 0, 5)) == ("produzindo", 1250, 125.0, None)                # acabou de entrar no MES: nada coletado
    p.publicar("ext01", "rpm", *[(t(9, 0, 10 * i), 0) for i in range(1, 61)])
    tela.coletar(t(9, 10, 5))
    p.publicar("ext01", "rpm", (t(9, 20), 12))                                 # segue parada, e a coleta não passou mais
    assert ext(t(9, 20, 5)) == ("parada", 12, 0, t(9, 0, 10))
    p.publicar("ext01", "rpm", (t(9, 21), 1300))                               # voltou
    assert ext(t(9, 21, 5)) == ("produzindo", 1300, 130.0, None)
    assert ext(t(9, 25))[0] == "parada"                                        # calou: volta a valer o que o MES tem


def test_op_em_kg_numa_maquina_so_nao_parece_dividida(tela):
    """O kg tem 6 casas e a tela, 3: num empate, a soma por lote e a da OP arredondariam para lados opostos."""
    p = tela.plataforma
    extrusora("ext01")
    p.publicar("ext01", "op_rfid", (t(9), 1, {"op_rfid": "8007"}))
    p.publicar("ext01", "rpm", *[(t(9, 0, 10 * i), 1250) for i in range(60)])
    tela.coletar(t(9, 10))
    with get_conn() as c:
        assert c.execute("UPDATE lotes SET pecas = 100.0005").rowcount == 1
        assert c.execute("UPDATE ordens SET qtd_produzida = 100.00049999999999").rowcount == 1
    op = tela(t(9, 10, 20))["ext01"]["op"]
    assert op["aqui"]["boas"] == op["boas"] == 100.0


def test_atualizar_a_tela_nao_le_todos_os_ciclos(tela, monkeypatch):
    """O banco de uma fábrica passa de um milhão de ciclos, e cada tela aberta pergunta a cada 10 s."""
    consultas = []

    @contextmanager
    def espiada():
        with get_conn() as c:
            c.set_trace_callback(consultas.append)
            yield c

    for m in (live, producao, ordens):
        monkeypatch.setattr(m, "get_conn", espiada)
    tela.plataforma.publicar("inj01", "ciclo", (t(9), 20000))
    tela.coletar(t(9, 1))
    consultas.clear()
    tela(t(9, 2))
    with get_conn() as c:
        plano = [r["detail"] for sql in consultas if "ciclos" in sql for r in c.execute("EXPLAIN QUERY PLAN " + sql)]
    assert any("ts_ms>?" in p for p in plano) and not [p for p in plano if p.startswith(("SCAN ciclos", "SCAN x"))]


# ------------------------------------------------------------- a plataforma
def test_plataforma_fora_do_ar_mostra_o_que_o_mes_coletou(tela):
    p = tela.plataforma
    p.publicar("inj01", "ciclo", (t(9), 20000))
    p.publicar("inj01", "parada", (t(8), 0), (t(9, 6), 1))
    p.publicar("painel", "ciclo", (t(9), 20000))
    tela.coletar(t(9, 10))
    p.fora_do_ar = SEM_REDE
    cartoes = tela(t(12))
    assert set(cartoes) == {"inj01", "inj02"}
    assert (cartoes["inj01"]["status"], cartoes["inj01"]["calada_s"]) == ("parada", None)    # não é "sem sinal"
    assert tela.resposta["aviso"].startswith("Sem resposta da plataforma.") and tela.resposta["coletado_ate_ms"] == t(9, 10)
    p.fora_do_ar = erro_http(401)
    tela(t(12))
    assert "recusou a chave de leitura" in tela.resposta["aviso"]
    config.set_("ativo", False)
    assert tela(t(12)) == {} and tela.resposta["aviso"]


def test_maquina_do_mes_apagada_da_plataforma(tela):
    del tela.plataforma.leituras["inj02"]
    c = tela(t(9))["inj02"]
    assert (c["nome"], c["status"], c["ultima_ms"], c["calada_s"]) == ("Injetora 02", "sem_dados", None, None)


def test_dez_telas_custam_uma_consulta(tela, monkeypatch):
    p, vezes, valores = tela.plataforma, [], tela.plataforma.valores

    async def contar():
        vezes.append(1)
        await asyncio.sleep(0.01)
        return await valores()

    async def dez_telas():
        return await asyncio.gather(*(live.ao_vivo("jkcontrol", []) for _ in range(10)))

    monkeypatch.setattr(p, "valores", contar)
    p.fora_do_ar = SEM_REDE                                                    # vale também para a falha
    respostas = asyncio.run(dez_telas())
    assert len(respostas) == 10 and all(r["aviso"] for r in respostas) and len(vezes) == 1


def test_plataforma_lenta_nao_prende_a_tela(tela, monkeypatch):
    """Passado o prazo, saem os cartões com o que houver: sem o histórico falta só o ciclo típico."""
    p = tela.plataforma

    async def nunca(*_):
        await asyncio.sleep(60)

    p.publicar("painel", "ciclo", (t(9), 20000))
    monkeypatch.setattr(live, "PRAZO_S", 0.05)
    monkeypatch.setattr(p, "get_values", nunca)
    c = tela(t(9, 1))["painel"]
    assert (c["status"], c["ciclo"]["atual_s"], c["ciclo"]["tipico_s"], tela.resposta["aviso"]) == ("produzindo", 20.0, None, "")
    monkeypatch.setattr(p, "valores", nunca)
    assert set(tela(t(9, 1))) == {"inj01", "inj02"} and "Sem resposta" in tela.resposta["aviso"]


def test_pagina_e_api(tela, cliente):
    p = tela.plataforma
    p.publicar("agua", "nivel_pct", (t(9), 83))
    tela.coletar.relogio[0] = t(9, 1)
    oper = como(cliente, "oper")                                               # todo usuário vê
    html = oper.get("/live").text
    assert '["ciclo", "injecao_hora", "parada", "maq_rfid", "fun_rfid", "op_rfid", "rpm"]' in html
    d = oper.get("/api/live?platform=jkcontrol&extras=nivel_pct,umidade").json()
    assert {c["label"] for c in d["cartoes"]} == {"inj01", "inj02", "agua"}
    assert oper.get("/api/live?platform=outra").json()["aviso"] == "Plataforma desconhecida: outra"
