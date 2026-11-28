"""Fase 3: PCP (sequência e Gantt) e pedidos de venda."""
from datetime import datetime

import pytest

from app.mes import cadastros, config, estoque, lotes, ordens, parceiros, pcp, pedidos, tempo
from app.mes.db import agora_ms
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

HORA = 3_600_000


def _ms(texto):
    return tempo.dt_para_ms(datetime.fromisoformat(texto))


def _contar(banco, maq, oid, pecas):
    ts = agora_ms() - 60_000
    with banco.get_conn() as c:
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, ordem_id) VALUES (?, ?, ?, ?, ?)",
                  (maq["id"], ts, ts - 60_000, pecas, oid))
        lotes.recalcular_ordens(c, [oid])


# ------------------------------------------------------------ calendário
def test_calendario_so_conta_tempo_dentro_do_turno():
    t = tempo.Turno("T1", "Comercial", 8 * 60, 17 * 60, frozenset({0, 1, 2, 3, 4}))     # seg a sex, 8h-17h
    ini = _ms("2026-11-27T16:00")                       # sexta 16h
    cal = pcp.Calendario(ini, [t])
    a, b = cal.avancar(ini, 3 * HORA)                   # 1 h na sexta + 2 h na segunda
    assert a == ini and b == _ms("2026-11-30T10:00")
    a, b = cal.avancar(_ms("2026-11-28T09:00"), HORA)   # sábado: começa na segunda
    assert a == _ms("2026-11-30T08:00") and b == _ms("2026-11-30T09:00")
    assert cal.disponivel(_ms("2026-11-27T00:00"), _ms("2026-12-01T00:00")) == 10 * HORA   # a partir das 16h de sexta


def test_calendario_turno_que_cruza_meia_noite():
    t = tempo.Turno("T3", "Noite", 22 * 60, 6 * 60, frozenset(range(7)))
    ini = _ms("2026-11-27T23:00")
    a, b = pcp.Calendario(ini, [t]).avancar(ini, 9 * HORA)      # 7 h nesta noite + 2 h na próxima
    assert b == _ms("2026-11-29T00:00")


# ------------------------------------------------------------ programação
def _op(maq, numero, molde=None, qtd=480, **extra):
    pid = cadastros.salvar_produto({"codigo": "P-" + numero, "descricao": "Peça " + numero,
                                    "ciclo_padrao_s": 30, "cavidades": 2})       # 240 peças/h
    dados = {"produto_id": pid, "quantidade": qtd, "numero": numero, **extra}
    if maq:
        dados["maquina_id"] = maq["id"]
    if molde:
        dados["molde_id"] = molde
    return ordens.criar(dados, "ana")


def test_programacao_com_troca_de_molde_e_atraso(banco, maq):
    config.set_("pcp_setup_min", "60")
    m1 = cadastros.salvar_molde({"codigo": "MA", "descricao": "Molde A", "cavidades": 2})
    m2 = cadastros.salvar_molde({"codigo": "MB", "descricao": "Molde B", "cavidades": 2})
    ontem = tempo.ms_para_dt(agora_ms() - 24 * HORA).date().isoformat()
    a = _op(maq, "OP-A", m1)
    b = _op(maq, "OP-B", m2, data_fim_prev=ontem)
    c = _op(maq, "OP-C", m2)                            # mesmo molde da anterior: sem troca
    _op(None, "OP-X")                                   # sem máquina
    agora = agora_ms()
    p = pcp.programar(agora)
    fila = {b_["numero"]: b_ for b_ in p["maquinas"][0]["ops"]}
    assert fila["OP-A"]["inicio_ms"] == agora and fila["OP-A"]["fim_ms"] == agora + 2 * HORA
    assert fila["OP-B"]["setup_fim_ms"] - fila["OP-B"]["setup_ini_ms"] == HORA
    assert fila["OP-B"]["fim_ms"] == agora + 5 * HORA and fila["OP-B"]["atrasada"]
    assert fila["OP-C"]["setup_ini_ms"] is None and fila["OP-C"]["fim_ms"] == agora + 7 * HORA
    assert [x["numero"] for x in p["sem_maquina"]] == ["OP-X"]
    assert p["resumo"]["atrasadas"] == 1 and p["maquinas"][0]["carga_semana_h"] == 7.0

    # PCP muda a sequência: C primeiro, depois A, e B vai para a outra máquina
    inj2 = cadastros.obter_maquina_por_codigo("inj02")
    pcp.sequenciar(maq["id"], [c, a], "pcp")
    pcp.sequenciar(inj2["id"], [b], "pcp")
    p = pcp.programar(agora)
    assert [x["numero"] for x in p["maquinas"][0]["ops"] if x["restante"]] == ["OP-C", "OP-A"]
    outra = next(m for m in p["maquinas"] if m["id"] == inj2["id"])
    assert [x["numero"] for x in outra["ops"]] == ["OP-B"] and outra["ops"][0]["fim_ms"] == agora + 2 * HORA
    assert any(e["tipo"] == "replanejada" for e in ordens.historico(b))


def test_op_rodando_fica_primeiro_e_nao_muda_de_maquina(banco, maq):
    a = _op(maq, "OP-1")
    b = _op(maq, "OP-2")
    ordens.iniciar(b, "joao")
    p = pcp.programar()
    assert [x["numero"] for x in p["maquinas"][0]["ops"]][:1] == ["OP-2"]
    inj2 = cadastros.obter_maquina_por_codigo("inj02")
    with pytest.raises(ValueError, match="rodando em outra máquina"):
        pcp.sequenciar(inj2["id"], [b])
    pcp.sequenciar(maq["id"], [a, b])                   # a que roda é ignorada na regravação
    assert pcp.programar()["maquinas"][0]["ops"][0]["numero"] == "OP-2"


# ------------------------------------------------------------ pedidos
@pytest.fixture()
def base(banco, maq):
    parceiros.salvar("clientes", {"codigo": "BEB", "nome": "Bebidas Sul"})
    pid = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa", "ciclo_padrao_s": 10, "cavidades": 4})
    return pid


def test_pedido_exige_cliente_cadastrado_e_numera_sozinho(base):
    with pytest.raises(ValueError, match="não cadastrado"):
        pedidos.salvar({"cliente": "Desconhecido", "itens": [{"produto_codigo": "TP-28", "quantidade": 10}]})
    with pytest.raises(ValueError, match="ao menos um item"):
        pedidos.salvar({"cliente": "BEB", "itens": []})
    pid = pedidos.salvar({"cliente": "BEB", "data_entrega": "2030-01-10",
                          "itens": [{"produto_codigo": "tp-28", "quantidade": 1000}]}, "ana")
    p = pedidos.obter(pid)
    assert p["numero"] == "PV-00001" and p["cliente_nome"] == "Bebidas Sul" and p["situacao"] == "aberto"
    assert p["itens"][0]["sugestao_op"] == 1000


def test_pedido_gera_op_produz_e_entrega_com_baixa(base, banco, maq, chave):
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque", "pedidos")
    pid = pedidos.salvar({"cliente": "BEB", "data_entrega": "2030-01-10",
                          "itens": [{"produto_codigo": "TP-28", "quantidade": 1000}]})
    item = pedidos.obter(pid)["itens"][0]
    oid = pedidos.gerar_op(item["id"], {"quantidade": 600, "maquina_id": maq["id"]}, "pcp")
    o = ordens.obter(oid)
    assert (o["pedido"], o["cliente"], o["data_fim_prev"], o["pedido_item_id"]) == \
        ("PV-00001", "Bebidas Sul", "2030-01-10", item["id"])
    item = pedidos.obter(pid)["itens"][0]
    assert item["em_ops"] == 600 and item["sugestao_op"] == 400 and pedidos.obter(pid)["situacao"] == "em_producao"

    ordens.iniciar(oid, "joao")
    _contar(banco, maq, oid, 1000)
    estoque.sincronizar([oid])
    assert pedidos.obter(pid)["situacao"] == "pronto"
    with pytest.raises(ValueError, match="maior que o que falta"):
        pedidos.registrar_entrega(item["id"], {"quantidade": 1001})
    e = pedidos.registrar_entrega(item["id"], {"quantidade": 400, "documento": "NF 77"}, "ana", baixar_estoque=True)
    with estoque.get_conn() as c:
        assert estoque.saldo(c, "produto", base) == 600
    p = pedidos.obter(pid)
    assert p["situacao"] == "pronto" and p["itens"][0]["entregue"] == 400   # o resto já está produzido
    with pytest.raises(ValueError, match="não pode ficar menor"):
        pedidos.salvar({"id": pid, "cliente": "BEB", "itens": [{"produto_id": base, "quantidade": 300}]})
    with pytest.raises(ValueError, match="já tem OP ou entrega"):
        outro = cadastros.salvar_produto({"codigo": "TP-38", "descricao": "Outra"})
        pedidos.salvar({"id": pid, "cliente": "BEB", "itens": [{"produto_id": outro, "quantidade": 5}]})
    pedidos.registrar_entrega(item["id"], {"quantidade": 600}, "ana", baixar_estoque=True)
    assert pedidos.obter(pid)["situacao"] == "entregue"
    assert pedidos.listar("abertos") == []
    pedidos.estornar_entrega(e, "ana")                      # devolve 400 ao estoque
    with estoque.get_conn() as c:
        assert estoque.saldo(c, "produto", base) == 400
    assert pedidos.obter(pid)["situacao"] == "pronto"
    with pytest.raises(ValueError, match="cancele"):
        pedidos.excluir(pid)


def test_atraso_e_carteira(base, maq):
    ontem = tempo.ms_para_dt(agora_ms() - 24 * 3_600_000).date().isoformat()
    pedidos.salvar({"cliente": "BEB", "data_pedido": ontem, "data_entrega": ontem,
                    "itens": [{"produto_codigo": "TP-28", "quantidade": 500}]})
    pedidos.salvar({"cliente": "BEB", "data_entrega": "2030-01-01", "itens": [{"produto_codigo": "TP-28", "quantidade": 300}]})
    assert len(pedidos.listar("atrasados")) == 1
    ordens.criar({"produto_id": base, "quantidade": 200}, "ana")          # OP avulsa do mesmo produto
    cart = pedidos.carteira()
    assert len(cart) == 1
    c = cart[0]
    assert (c["a_entregar"], c["em_ops"], c["estoque"], c["falta"], c["pedidos"]) == (800, 200, 0, 600, 2)
    assert c["atrasado"] and c["prazo"] == ontem


def test_pedido_em_risco_pela_previsao_do_pcp(base, maq, chave):
    licenciar(chave, "cadastros_mestres", "pedidos", "pcp")
    hoje = tempo.ms_para_dt(agora_ms()).date().isoformat()
    pid = pedidos.salvar({"cliente": "BEB", "data_entrega": hoje,
                          "itens": [{"produto_codigo": "TP-28", "quantidade": 2_000_000}]})   # ~139 h de máquina
    item = pedidos.obter(pid)["itens"][0]
    pedidos.gerar_op(item["id"], {"maquina_id": maq["id"]})
    p = pedidos.obter(pid)
    assert p["em_risco"] and p["itens"][0]["previsao_ms"] > agora_ms() + 100 * 3_600_000


# ------------------------------------------------------------ telas e API
def test_pcp_tela_e_permissoes(cliente, banco, chave, maq):
    a = _op(maq, "OP-A")
    como(cliente, "gest")
    assert cliente.get("/pcp", follow_redirects=False).status_code == 303
    assert cliente.get("/api/mes/pcp").status_code == 403
    licenciar(chave, "pcp")
    assert 'id="gantt"' in cliente.get("/pcp").text and 'href="/pcp"' in cliente.get("/mes").text
    assert cliente.get("/api/mes/pcp?dias=7").json()["maquinas"][0]["ops"][0]["numero"] == "OP-A"
    como(cliente, "oper")
    assert 'href="/pcp"' not in cliente.get("/mes").text
    assert cliente.post("/api/mes/pcp/sequencia", json={"maquina_id": maq["id"], "ordem_ids": [a]}).status_code == 403
    como(cliente, "supe")
    assert cliente.post("/api/mes/pcp/sequencia", json={"maquina_id": None, "ordem_ids": [a]}).status_code == 200
    assert ordens.obter(a)["maquina_id"] is None


def test_pedidos_na_gestao_e_api_externa(cliente, base, chave, maq):
    from app.mes import integracao
    licenciar(chave, "cadastros_mestres", "pedidos")
    como(cliente, "gest")
    assert 'data-aba="pedidos"' in cliente.get("/gestao").text
    r = cliente.post("/api/mes/pedidos", json={"cliente": "BEB", "itens": [{"produto_codigo": "TP-28", "quantidade": 50}]})
    assert r.status_code == 200
    item = cliente.get(f"/api/mes/pedidos/{r.json()['id']}").json()["itens"][0]
    assert cliente.post(f"/api/mes/pedidos/itens/{item['id']}/op", json={}).status_code == 200
    assert cliente.get("/api/mes/pedidos/carteira").json()[0]["em_ops"] == 50
    como(cliente, "oper")
    assert cliente.post("/api/mes/pedidos", json={}).status_code == 403
    k = integracao.criar_chave("erp", "rw")["chave"]
    cliente.cookies.clear()
    r = cliente.post("/api/v1/pedidos", headers={"X-API-Key": k}, json={
        "numero": "ERP-9", "cliente": "Cliente Novo SA", "data_entrega": "2030-02-01",
        "itens": [{"produto_codigo": "NOVO-1", "produto_descricao": "Peça nova", "quantidade": 10}]})
    assert r.status_code == 200 and r.json()["erros"] == 0
    p = cliente.get("/api/v1/pedidos/ERP-9", headers={"X-API-Key": k}).json()
    assert p["origem"] == "erp" and p["itens"][0]["produto_codigo"] == "NOVO-1"
