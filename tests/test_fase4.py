"""Fase 4: MRP, pedidos de compra com recebimento e custos de produção."""
from datetime import timedelta

import pytest

from app.mes import apontamentos, cadastros, compras, config, custos, estoque, ficha, lotes, mrp, ordens, parceiros, \
    pedidos, tempo
from app.mes.db import agora_ms
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

MIN = 60_000
HORA = 3_600_000


def _dia(n):
    return (tempo.ms_para_dt(agora_ms()).date() + timedelta(days=n)).isoformat()


def _saldo(mp_id, lote=None):
    with estoque.get_conn() as c:
        return estoque.saldo(c, "mp", mp_id, lote)


@pytest.fixture()
def base(banco, maq):
    parceiros.salvar("fornecedores", {"codigo": "BRK", "nome": "Braskem"})
    pp = cadastros.salvar_mp({"codigo": "PP", "descricao": "Polipropileno", "unidade": "KG", "fornecedor": "BRK"})
    pid = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28", "ciclo_padrao_s": 30, "cavidades": 2})
    ficha.salvar(pid, {"itens": [{"mp_id": pp, "quantidade": 0.01, "perda_pct": 0}]}, "ana")   # 10 g por peça
    return {"pp": pp, "pid": pid}


# ------------------------------------------------------------ compras
def test_compra_e_recebimento_criam_lote_com_custo(base):
    pp = base["pp"]
    with pytest.raises(ValueError, match="não cadastrado"):
        compras.salvar({"fornecedor": "Ninguém", "itens": [{"mp_codigo": "PP", "quantidade": 10}]})
    cid = compras.salvar({"fornecedor": "BRK", "data_pedido": _dia(-10), "data_prevista": _dia(-1),
                          "itens": [{"mp_codigo": "pp", "quantidade": 1000, "preco_unitario": "8,50"}]}, "ana")
    c = compras.obter(cid)
    assert c["numero"] == "OC-00001" and c["fornecedor_nome"] == "Braskem" and c["valor"] == 8500
    assert c["situacao"] == "aberto" and c["atrasado"] and compras.listar("atrasados")[0]["id"] == cid
    item = c["itens"][0]
    with pytest.raises(ValueError, match="muito maior"):
        compras.receber(item["id"], {"quantidade": 1200})
    r1 = compras.receber(item["id"], {"quantidade": 600, "lote_codigo": "L-77", "documento": "NF 10"}, "ana")
    lote = cadastros.listar_lotes_mp(mp_id=pp)[0]
    assert (lote["codigo"], lote["quantidade"], lote["fornecedor"]) == ("L-77", 600, "Braskem")
    assert _saldo(pp) == 600
    with compras.get_conn() as db:
        assert db.execute("SELECT custo_unitario FROM lotes_mp WHERE id = ?", (lote["id"],)).fetchone()[0] == 8.5
        assert db.execute("SELECT custo_unitario FROM materias_primas WHERE id = ?", (pp,)).fetchone()[0] == 8.5
    # o mesmo lote chega de novo, mais caro: custo do lote vira a média ponderada
    compras.receber(item["id"], {"quantidade": 400, "lote_codigo": "L-77", "preco_unitario": 11}, "ana")
    with compras.get_conn() as db:
        assert db.execute("SELECT custo_unitario FROM lotes_mp WHERE id = ?", (lote["id"],)).fetchone()[0] == \
            pytest.approx((600 * 8.5 + 400 * 11) / 1000)
        assert db.execute("SELECT custo_unitario FROM materias_primas WHERE id = ?", (pp,)).fetchone()[0] == 8.5
    c = compras.obter(cid)
    assert c["situacao"] == "recebido" and not c["atrasado"] and len(c["itens"][0]["recebimentos"]) == 2
    with pytest.raises(ValueError, match="não pode ficar menor"):
        compras.salvar({"id": cid, "fornecedor": "BRK", "itens": [{"mp_id": pp, "quantidade": 500}]})
    with pytest.raises(ValueError, match="cancele"):
        compras.excluir(cid)
    compras.estornar_recebimento(r1, "ana")
    assert _saldo(pp) == 400 and compras.obter(cid)["situacao"] == "parcial"
    assert compras.listar("abertos")[0]["id"] == cid


# ------------------------------------------------------------ MRP
def test_mrp_linha_do_tempo_sugestao_e_geracao(base, chave):
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque", "pedidos", "mrp_compras")
    pp, pid = base["pp"], base["pid"]
    estoque.movimentar({"tipo": "entrada", "item_tipo": "mp", "item_id": pp, "quantidade": 100}, "ana")
    estoque.definir_minimo("mp", pp, 20)
    mrp.definir_parametros(pp, {"prazo_compra_dias": 5, "lote_compra": 25})
    ordens.criar({"produto_id": pid, "quantidade": 15000}, "ana")                     # 150 kg
    parceiros.salvar("clientes", {"codigo": "C1", "nome": "Cliente 1"})
    pedidos.salvar({"cliente": "C1", "data_entrega": _dia(20), "itens": [{"produto_id": pid, "quantidade": 5000}]})
    compras.salvar({"fornecedor": "BRK", "data_prevista": _dia(3), "itens": [{"mp_id": pp, "quantidade": 30}]})
    outra = cadastros.salvar_mp({"codigo": "MB", "descricao": "Master", "unidade": "KG"})
    r = {i["mp_id"]: i for i in mrp.calcular()["itens"]}
    i = r[pp]
    assert (i["saldo"], i["necessidade_ops"], i["necessidade_pedidos"], i["em_compra"]) == (100, 150, 50, 30)
    assert i["projetado"] == -70 and i["sugestao"] == 100                  # faltam 90 → múltiplo de 25
    assert i["situacao"] == "comprar_ja" and i["ruptura_ms"] is not None
    assert i["pedir_ate"] < _dia(1)
    assert r[outra]["situacao"] == "ok" and r[outra]["sugestao"] == 0
    with pytest.raises(ValueError, match="não tem fornecedor"):
        mrp.gerar_compras([{"mp_id": outra, "quantidade": 5}])
    ids = mrp.gerar_compras([{"mp_id": pp, "quantidade": i["sugestao"]}], "pcp")
    nova = compras.obter(ids[0])
    assert nova["origem"] == "mrp" and nova["data_prevista"] == _dia(5) and nova["itens"][0]["quantidade"] == 100
    i = {x["mp_id"]: x for x in mrp.calcular()["itens"]}[pp]
    assert i["sugestao"] == 0 and i["situacao"] == "compra_tarde"         # coberto, mas chega depois da OP


def test_mrp_necessidade_futura_fica_para_planejar(base, chave):
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque", "pedidos", "mrp_compras")
    parceiros.salvar("clientes", {"codigo": "C1", "nome": "Cliente 1"})
    mrp.definir_parametros(base["pp"], {"prazo_compra_dias": 7})
    pedidos.salvar({"cliente": "C1", "data_entrega": _dia(30), "itens": [{"produto_id": base["pid"], "quantidade": 1000}]})
    i = {x["mp_id"]: x for x in mrp.calcular()["itens"]}[base["pp"]]
    assert i["necessidade_pedidos"] == 10 and i["sugestao"] == 10
    assert i["situacao"] == "planejar" and i["pedir_ate"] == _dia(23)


# ------------------------------------------------------------ custos
def test_custo_padrao_e_real_da_op(base, banco, maq, chave):
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque", "custos")
    pp, pid = base["pp"], base["pid"]
    custos.salvar_parametros({"mps": [{"id": pp, "custo_unitario": "10"}]})
    oid = ordens.criar({"produto_id": pid, "quantidade": 1000, "maquina_id": maq["id"]}, "ana")
    agora = agora_ms()
    ini = agora - 2 * HORA
    ordens.iniciar(oid, "joao", inicio_ms=ini)
    sem = custos.da_ordem(oid, agora)
    assert "custo da hora-máquina" in sem["faltando"] and not sem["completo"]
    custos.salvar_parametros({"maquinas": [{"id": maq["id"], "custo_hora": 120}]})
    # lote recebido por compra a R$ 12/kg e abastecido na máquina
    cid = compras.salvar({"fornecedor": "BRK", "itens": [{"mp_id": pp, "quantidade": 100, "preco_unitario": 12}]})
    compras.receber(compras.obter(cid)["itens"][0]["id"], {"quantidade": 100, "lote_codigo": "L-1"})
    lote = cadastros.listar_lotes_mp(mp_id=pp)[0]["id"]
    apontamentos.abastecer_mp({"ordem_id": oid, "lote_mp_id": lote, "inicio": ini + MIN})
    with banco.get_conn() as c:
        ts = ini + 30 * MIN
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, ordem_id) VALUES (?, ?, ?, ?, ?)",
                  (maq["id"], ts, ts - MIN, 500, oid))
        lotes.recalcular_ordens(c, [oid])
    apontamentos.apontar_refugo({"ordem_id": oid, "quantidade": 20, "motivo_id": None}, "joao", origem="api")
    estoque.sincronizar([oid])
    d = custos.da_ordem(oid, agora)
    assert d["padrao_mp_peca"] == pytest.approx(0.1) and d["padrao_maquina_peca"] == pytest.approx(0.5)
    assert d["padrao_peca"] == pytest.approx(0.6)
    assert d["materiais"][0]["fonte"] == "lote" and d["mp_real"] == pytest.approx(60)    # 5 kg × R$ 12
    assert d["horas"] == pytest.approx(2) and d["maquina_real"] == pytest.approx(240)
    assert d["total_real"] == pytest.approx(300) and d["boas"] == 480
    assert d["real_peca"] == pytest.approx(300 / 480) and d["refugo_valor"] == pytest.approx(12)
    assert d["variacao_pct"] == pytest.approx(4.2) and d["completo"]
    ordens.concluir(oid, "joao", fim_ms=agora)
    lista = custos.listar(30, agora=agora)
    assert lista["ordens"][0]["numero"] == d["numero"] and lista["ordens"][0]["status"] == "concluida"
    p = lista["produtos"][0]
    assert (p["produto_codigo"], p["ops"], p["boas"]) == ("TP-28", 1, 480)
    assert p["real_peca"] == pytest.approx(300 / 480) and p["variacao_pct"] == pytest.approx(4.2)


def test_hora_padrao_e_mp_teorica_sem_estoque(base, maq):
    config.set_("custo_hora_padrao", "60")
    custos.salvar_parametros({"mps": [{"id": base["pp"], "custo_unitario": 10}]})
    oid = ordens.criar({"produto_id": base["pid"], "quantidade": 100, "maquina_id": maq["id"]}, "ana")
    agora = agora_ms()
    ordens.iniciar(oid, "joao", inicio_ms=agora - HORA)
    with cadastros.get_conn() as c:
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, ordem_id) VALUES (?, ?, ?, ?, ?)",
                  (maq["id"], agora - MIN, agora - 2 * MIN, 100, oid))
        lotes.recalcular_ordens(c, [oid])
    d = custos.da_ordem(oid, agora)
    assert d["mp_teorico"] and d["mp_real"] == pytest.approx(10)          # 100 × 10 g × R$ 10/kg
    assert d["maquina_real"] == pytest.approx(60) and d["padrao_maquina_peca"] == pytest.approx(0.25)


# ------------------------------------------------------------ telas e API
def test_abas_permissoes_e_api(cliente, base, chave, maq):
    from app.mes import integracao
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque", "mrp_compras", "custos")
    como(cliente, "gest")
    html = cliente.get("/gestao").text
    assert 'data-aba="compras"' in html and 'data-aba="custos"' in html
    assert cliente.get("/api/mes/mrp").status_code == 200
    r = cliente.post("/api/mes/compras", json={"fornecedor": "BRK", "itens": [{"mp_codigo": "PP", "quantidade": 50}]})
    assert r.status_code == 200
    item = cliente.get(f"/api/mes/compras/{r.json()['id']}").json()["itens"][0]
    assert cliente.post(f"/api/mes/compras/itens/{item['id']}/recebimentos",
                        json={"quantidade": 50, "preco_unitario": 9}).status_code == 200
    assert cliente.post("/api/mes/custos/parametros", json={"maquinas": [{"id": maq["id"], "custo_hora": "95,5"}]}
                        ).status_code == 200
    assert cliente.get("/api/mes/custos/parametros").json()["maquinas"][0]["custo_hora"] == 95.5
    como(cliente, "supe")                                  # supervisor: compras sim, custos não
    html = cliente.get("/gestao").text
    assert 'data-aba="compras"' in html and 'data-aba="custos"' not in html
    assert cliente.get("/api/mes/custos/ordens").status_code == 403
    assert cliente.post("/api/mes/mrp/gerar", json={"itens": []}).status_code == 400
    como(cliente, "oper")
    assert cliente.post("/api/mes/compras", json={}).status_code == 403
    k = integracao.criar_chave("erp", "rw")["chave"]
    cliente.cookies.clear()
    h = {"X-API-Key": k}
    r = cliente.post("/api/v1/compras", headers=h, json={"numero": "ERP-55", "fornecedor": "Fornecedor Novo",
                                                         "itens": [{"mp_codigo": "PP", "quantidade": 20}]})
    assert r.status_code == 200 and r.json()["erros"] == 0
    r = cliente.post("/api/v1/compras/ERP-55/recebimentos", headers=h,
                     json={"mp_codigo": "PP", "quantidade": 20, "lote_codigo": "ERP-L1", "documento": "NF 9"})
    assert r.status_code == 200
    assert cliente.get("/api/v1/compras/ERP-55", headers=h).json()["situacao"] == "recebido"
    assert any(x["codigo"] == "PP" for x in cliente.get("/api/v1/mrp", headers=h).json()["itens"])
    assert "ordens" in cliente.get("/api/v1/custos/ordens", headers=h).json()
