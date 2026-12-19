"""Gestão fabril em kg (Fase 4 da extrusão, docs/PLANO_EXTRUSAO.md 5.9): ficha por kg com a formulação
em %, previsão, PCP e custos pela vazão nominal da extrusora, e um pedido em kg que vai do PCP à expedição
com a baixa de matéria-prima pela formulação."""
from datetime import timedelta

import pytest

from apoio import ingerir
from app.mes import (apontamentos, cadastros, config, custos, estoque, expedicao, extrusao, ficha, mrp, ordens,
                     parceiros, pcp, pedidos, previsao, tempo)
from app.mes.db import agora_ms
from test_extrusao import extrusora, rpm
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

MIN = 60_000
HORA = 60 * MIN
# padrão por kg do TB50: formulação × custo, com a perda de 2% (o tubete não tem perda) + R$ 120/h ÷ 150 kg/h
MP_KG = 0.96 * 1.02 * 9.5 + 0.03 * 1.02 * 30 + 0.01 * 1.02 * 50 + 0.04 * 2       # 10,8104


@pytest.fixture()
def tubo(banco):
    """Extrusora com vazão padrão de 130 kg/h, onde o TB50 faz 150 kg/h; o TB50 é em kg, com a formulação
    PEAD 96% + master 3% + aditivo 1% (perda de 2%) e 1 tubete a cada 25 kg; o TB32 não tem vazão própria."""
    parceiros.salvar("clientes", {"codigo": "C1", "nome": "Cliente Um"})
    mp = {cod: cadastros.salvar_mp({"codigo": cod, "descricao": desc, "unidade": un, "tipo": tipo})
          for cod, desc, un, tipo in (("PEAD", "Polietileno AD", "KG", "resina"),
                                      ("MB-PR", "Master preto", "KG", "masterbatch"),
                                      ("UV", "Aditivo UV", "KG", "aditivo"),
                                      ("TUBETE", "Tubete de papelão", "UN", "embalagem"))}
    tb50 = cadastros.salvar_produto({"codigo": "TB50", "descricao": "Tubo PEAD 50 mm", "unidade": "kg"})
    tb32 = cadastros.salvar_produto({"codigo": "TB32", "descricao": "Tubo PEAD 32 mm", "unidade": "kg"})
    ficha.salvar(tb50, {"itens": [{"mp_id": mp["PEAD"], "quantidade": 0.96, "perda_pct": 2},
                                  {"mp_id": mp["MB-PR"], "quantidade": 0.03, "perda_pct": 2},
                                  {"mp_id": mp["UV"], "quantidade": 0.01, "perda_pct": 2},
                                  {"mp_id": mp["TUBETE"], "quantidade": 0.04}]}, "ana")
    ext = extrusora()
    extrusao.salvar_vazao({"maquina_id": ext["id"], "produto_id": tb50, "rpm_nominal": 1200,
                           "vazao_nominal_kg_h": 150}, "ana")                                  # k = 0,125
    custos.salvar_parametros({"mps": [{"id": mp["PEAD"], "custo_unitario": 9.5},
                                      {"id": mp["MB-PR"], "custo_unitario": 30},
                                      {"id": mp["UV"], "custo_unitario": 50},
                                      {"id": mp["TUBETE"], "custo_unitario": 2}],
                              "maquinas": [{"id": ext["id"], "custo_hora": 120}]})
    return {"mp": mp, "tb50": tb50, "tb32": tb32, "ext": ext}


def test_ficha_por_kg_com_a_formulacao(tubo):
    f = ficha.obter(tubo["tb50"])
    assert (f["unidade"], f["formulacao_pct"]) == ("KG", 100)
    # o % é a quantidade por kg × 100; o tubete (UN) não entra na formulação
    assert {i["mp_codigo"]: i["pct"] for i in f["itens"]} == {"PEAD": 96, "MB-PR": 3, "UV": 1, "TUBETE": None}
    # 1.500 kg: quanto sai de cada matéria-prima, com a perda
    nec = {i["mp_codigo"]: i["necessario"] for i in ficha.necessidade(tubo["tb50"], 1500)}
    assert nec == {"PEAD": 1468.8, "MB-PR": 45.9, "UV": 15.3, "TUBETE": 60}
    with pytest.raises(ValueError, match="Quantidade por kg"):
        ficha.salvar(tubo["tb32"], {"itens": [{"mp_id": tubo["mp"]["PEAD"], "quantidade": "0"}]})
    # produto em peças continua igual: por peça, sem formulação
    tp = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28"})
    with pytest.raises(ValueError, match="Quantidade por peça"):
        ficha.salvar(tp, {"itens": [{"mp_id": tubo["mp"]["PEAD"], "quantidade": "0"}]})
    ficha.salvar(tp, {"itens": [{"mp_id": tubo["mp"]["PEAD"], "quantidade": 0.004}]})
    f = ficha.obter(tp)
    assert f["unidade"] == "PC" and "formulacao_pct" not in f and "pct" not in f["itens"][0]


def test_pcp_previsao_e_custos_pela_vazao_da_extrusora(tubo, banco, maq):
    config.set_("pcp_setup_min", "60")
    ext, tb50, tb32 = tubo["ext"], tubo["tb50"], tubo["tb32"]
    mz = cadastros.salvar_molde({"codigo": "MZ50", "descricao": "Matriz 50 mm"})

    def op(numero, pid, qtd, mid=ext["id"], **extra):
        return ordens.criar({"produto_id": pid, "quantidade": qtd, "maquina_id": mid, "numero": numero, **extra},
                            "pcp")

    a = op("OP-A", tb50, 1500)                  # vazão do TB50 nesta extrusora (150 kg/h) → 10 h
    b = op("OP-B", tb32, 260)                   # sem vazão própria, a padrão (130 kg/h) → 2 h, depois da troca
    op("OP-C", tb50, 150, molde_id=mz)          # troca de produto (e entra a matriz) → 1 h
    d = op("OP-D", tb50, "75", molde_id=mz)     # mesmo produto e mesma matriz: sem troca → 30 min
    e = op("OP-E", tb50, 100, maq["id"])        # kg numa injetora: não tem vazão
    agora = agora_ms()
    p = pcp.programar(agora)
    m_ext = next(m for m in p["maquinas"] if m["id"] == ext["id"])
    fila = {x["numero"]: x for x in m_ext["ops"]}
    assert list(fila) == ["OP-A", "OP-B", "OP-C", "OP-D"]
    assert (fila["OP-A"]["setup_ini_ms"], fila["OP-A"]["inicio_ms"], fila["OP-A"]["fim_ms"]) == \
        (None, agora, agora + 10 * HORA)
    assert (fila["OP-A"]["unidade"], fila["OP-A"]["base"], fila["OP-A"]["ritmo_h"], fila["OP-A"]["horas"]) == \
        ("KG", "teorico", 150.0, 10.0)
    assert (fila["OP-B"]["setup_ini_ms"], fila["OP-B"]["setup_fim_ms"], fila["OP-B"]["fim_ms"], fila["OP-B"]["ritmo_h"]) \
        == (agora + 10 * HORA, agora + 11 * HORA, agora + 13 * HORA, 130.0)
    assert (fila["OP-C"]["setup_ini_ms"], fila["OP-C"]["fim_ms"]) == (agora + 13 * HORA, agora + 15 * HORA)
    assert (fila["OP-D"]["setup_ini_ms"], fila["OP-D"]["fim_ms"]) == (None, agora + 15 * HORA + 30 * MIN)
    assert m_ext["carga_semana_h"] == 15.5
    m_inj = next(m for m in p["maquinas"] if m["id"] == maq["id"])
    assert [(x["numero"], x["aviso"]) for x in m_inj["ops"]] == [("OP-E", "sem vazão nominal")]
    assert (p["resumo"]["sem_vazao"], p["resumo"]["sem_ciclo"]) == (1, 0)

    # previsão da OP que começou e ainda não produziu: a vazão nominal (antes ficava sem previsão)
    ordens.iniciar(a, "joao", inicio_ms=agora)
    lista = ordens.listar(status="em_producao")
    with banco.get_conn() as c:
        previsao.prever(c, lista, agora)
    o = next(x for x in lista if x["id"] == a)
    assert (o["previsao_base"], o["ritmo_h"], o["previsao_ms"]) == ("teorico", 150.0, agora + 10 * HORA)
    barra = next(x for m in pcp.programar(agora)["maquinas"] for x in m["ops"] if x["ordem_id"] == a)
    assert barra["rodando"] and (barra["base"], barra["ritmo_h"], barra["fim_ms"]) == \
        ("teorico", 150.0, agora + 10 * HORA)

    # custo-padrão por kg: formulação × custo + hora-máquina ÷ vazão (a do produto, senão a padrão)
    ca, cb, ce = (custos.da_ordem(x, agora=agora) for x in (a, b, e))
    assert (ca["unidade"], ca["ritmo_h"], ca["custo_hora_padrao"], ca["padrao_maquina_peca"]) == ("KG", 150.0, 120, 0.8)
    assert ca["padrao_mp_peca"] == pytest.approx(MP_KG) and ca["padrao_peca"] == pytest.approx(MP_KG + 0.8)
    assert ca["completo"]
    assert (cb["ritmo_h"], cb["padrao_maquina_peca"]) == (130.0, round(120 / 130, 6))
    assert ce["ritmo_h"] is None and "vazão nominal" in ce["faltando"]

    # a extrusora só programa kg: pela tela, OP em peças não entra na fila dela
    tp = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28", "ciclo_padrao_s": 30})
    with pytest.raises(ValueError, match="extrusora e produz em kg"):
        op("OP-X", tp, 100)
    pc = op("OP-P", tp, 100, maq["id"])
    with pytest.raises(ValueError, match="extrusora e produz em kg"):
        pcp.sequenciar(ext["id"], [pc], "pcp")
    with pytest.raises(ValueError, match="extrusora e produz em kg"):
        ordens.atualizar(pc, {"maquina_id": ext["id"]}, "pcp")
    with pytest.raises(ValueError, match="extrusora e produz em kg"):
        ordens.atualizar(d, {"produto_id": tp}, "pcp")
    pcp.sequenciar(maq["id"], [pc, d], "pcp")            # kg numa injetora continua podendo (sem vazão)
    # a que vem do ERP entra, mas fica marcada e fora do gráfico (e não conta como "sem ciclo")
    ordens.criar({"produto_id": tp, "quantidade": 100, "maquina_id": ext["id"], "numero": "OP-ERP"}, "erp",
                 origem="erp")
    p = pcp.programar(agora)
    barras = {x["numero"]: x for m in p["maquinas"] for x in m["ops"]}
    assert (barras["OP-ERP"]["aviso"], barras["OP-ERP"]["fim_ms"]) == ("produto em peças numa extrusora", None)
    assert barras["OP-D"]["aviso"] == "sem vazão nominal" and barras["OP-P"]["fim_ms"] is not None
    assert (p["resumo"]["sem_vazao"], p["resumo"]["sem_ciclo"]) == (2, 0)


def test_pedido_em_kg_do_pcp_a_expedicao(tubo, banco, chave):
    """O "pronto quando" da Fase 4: pedido em kg → OP na extrusora → PCP pela vazão → produção pela rotação
    → baixa de MP pela formulação (com o lote abastecido) → custos → romaneio em kg com a saída do estoque."""
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque", "pedidos", "mrp_compras", "pcp", "custos",
              "expedicao", "extrusao")
    ext, tb50, mp = tubo["ext"], tubo["tb50"], tubo["mp"]
    agora = agora_ms() // MIN * MIN
    prazo = (tempo.ms_para_dt(agora).date() + timedelta(days=3)).isoformat()
    ped = pedidos.salvar({"cliente": "C1", "data_entrega": prazo, "itens": [{"produto_id": tb50, "quantidade": 1500}]})
    item = pedidos.obter(ped)["itens"][0]
    assert (item["unidade"], item["sugestao_op"]) == ("KG", 1500)
    oid = pedidos.gerar_op(item["id"], {"maquina_id": ext["id"]}, "pcp")

    # PCP: 1.500 kg ÷ 150 kg/h = 10 h na extrusora; com 3 dias de prazo o pedido não está em risco
    (barra,) = next(m for m in pcp.programar(agora)["maquinas"] if m["id"] == ext["id"])["ops"]
    assert (barra["ordem_id"], barra["base"], barra["ritmo_h"], barra["fim_ms"], barra["atrasada"]) == \
        (oid, "teorico", 150.0, agora + 10 * HORA, False)
    p = pedidos.obter(ped)
    assert not p["em_risco"] and abs(p["itens"][0]["previsao_ms"] - (agora + 10 * HORA)) < 3 * MIN

    # produção: a OP começa na extrusora, com o lote de PEAD abastecido, e roda 1 h a 1.200 rpm
    ini = agora - 3 * HORA
    ordens.iniciar(oid, "joao", inicio_ms=ini)
    lote_pead = cadastros.salvar_lote_mp({"mp_id": mp["PEAD"], "codigo": "PEAD-L1"})
    apontamentos.abastecer_mp({"ordem_id": oid, "lote_mp_id": lote_pead, "inicio": ini})
    ingerir(banco, ext, agora=agora, rpm=rpm(ini, ini + HORA, 1200))   # 72.000 rotações × 0,125 ÷ 60 = 150 kg
    apontamentos.apontar_refugo({"ordem_id": oid, "quantidade": "3", "ts": ini + 30 * MIN}, "joao", origem="api")
    o = ordens.obter(oid)
    assert (o["unidade"], o["qtd_produzida"], o["qtd_boas"], o["restante"]) == ("KG", 150.0, 147.0, 1353.0)

    # previsão: sem produção nas últimas 2 h, o ritmo volta a ser a vazão nominal
    lista = ordens.listar(status="em_producao")
    with banco.get_conn() as c:
        previsao.prever(c, lista, agora)
    o = next(x for x in lista if x["id"] == oid)
    assert (o["previsao_base"], o["ritmo_h"], o["previsao_ms"]) == ("teorico", 150.0, int(agora + 1353 / 150 * HORA))

    # estoque: entra o bom em kg e sai a matéria-prima pela formulação (o PEAD do lote abastecido)
    assert estoque.sincronizar([oid], agora=agora) > 0
    with banco.get_conn() as c:
        assert estoque.saldo(c, "produto", tb50) == 147
        assert estoque.saldo(c, "mp", mp["PEAD"], lote_pead) == pytest.approx(-150 * 0.96 * 1.02)     # 146,88
        assert [estoque.saldo(c, "mp", mp[x]) for x in ("MB-PR", "UV", "TUBETE")] == \
            [pytest.approx(-4.59), pytest.approx(-1.53), pytest.approx(-6)]
    assert estoque.sincronizar([oid], agora=agora) == 0                                 # idempotente
    d = estoque.materiais_da_op(oid)
    assert d["ordem"]["unidade"] == "KG" and d["ficha_congelada"] and d["acabado_lancado"] == 147
    pead = next(i for i in d["itens"] if i["mp_codigo"] == "PEAD")
    assert (pead["por_peca"], pead["previsto"], pead["consumido"]) == (0.96, 1468.8, pytest.approx(146.88))

    # MRP: o que falta produzir (1.353 kg) × formulação; o pedido já tem OP, não soma de novo
    m = {i["codigo"]: i for i in mrp.calcular(agora)["itens"]}
    assert (m["PEAD"]["necessidade_ops"], m["PEAD"]["necessidade_pedidos"]) == (pytest.approx(1353 * 0.96 * 1.02), 0)

    # custos: padrão por kg com a vazão do TB50 na extrusora
    cu = custos.da_ordem(oid, agora=agora)
    assert (cu["unidade"], cu["boas"], cu["ritmo_h"], cu["padrao_maquina_peca"]) == ("KG", 147.0, 150.0, 0.8)
    assert cu["padrao_peca"] == pytest.approx(MP_KG + 0.8) and "vazão nominal" not in cu["faltando"]

    # expedição: 120 kg em volumes de 25 kg (5 volumes), com os lotes da OP, e a saída do acabado
    rid = expedicao.salvar({"cliente": "C1", "itens": [{"pedido_item_id": item["id"], "quantidade": "120",
                                                        "pecas_por_volume": "25"}]}, "exp")
    rom = expedicao.obter(rid)
    it = rom["itens"][0]
    assert (it["quantidade"], it["volumes"], rom["peso_kg"], it["sem_lote"]) == (120, 5, 120, 0)
    assert round(sum(x["quantidade"] for x in it["lotes"]), 4) == 120
    expedicao.conferir(it["id"], True, "exp")
    expedicao.expedir(rid, {"documento": "NF 77"}, "exp", baixar_estoque=True)
    with banco.get_conn() as c:
        assert estoque.saldo(c, "produto", tb50) == 27
    i = pedidos.obter(ped)["itens"][0]
    assert (i["entregue"], i["a_entregar"]) == (120, 1380)
    assert expedicao.romaneio_pdf(rid)[:4] == b"%PDF"
