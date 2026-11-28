"""OP de conjunto: produto completo montado com peças de moldes diferentes, cada
molde na sua máquina. A OP conta conjuntos completos (a peça mais atrasada manda)."""
import pytest

from apoio import MOLDE, MOLDE_B, P, ingerir, t, um
from app.mes import apontamentos, cadastros, conjunto, expedicao, ordens, pcp, previsao
from test_fase1 import chave, cliente, como  # noqa: F401 (fixtures)


@pytest.fixture()
def cena(banco, maq):
    """Balde: 1 tampa (89-0001, INJ01, 2 cav, 30 s) + 2 alças (89-0002, INJ02, 1 cav, 40 s)."""
    inj2 = cadastros.obter_maquina_por_codigo("inj02")
    tampa = cadastros.salvar_molde({"codigo": "89-0001", "descricao": "Tampa", "cavidades": 2, "ciclo_padrao_s": 30})
    alca = cadastros.salvar_molde({"codigo": "89-0002", "descricao": "Alça", "cavidades": 1, "ciclo_padrao_s": 40})
    pid = cadastros.salvar_produto({"codigo": "BALDE", "descricao": "Balde completo"})
    oid = ordens.criar({"produto_id": pid, "quantidade": 100, "moldes": [
        {"molde_id": tampa, "maquina_id": maq["id"], "pecas_por_conjunto": 1},
        {"molde_id": alca, "maquina_id": inj2["id"], "pecas_por_conjunto": 2}]}, "ana")
    return {"oid": oid, "pid": pid, "tampa": tampa, "alca": alca, "inj1": maq, "inj2": inj2}


def test_conta_conjuntos_completos_pela_peca_mais_atrasada(banco, cena):
    oid, inj1, inj2 = cena["oid"], cena["inj1"], cena["inj2"]
    o = ordens.obter(oid)
    assert o["conjunto"] and [l["molde_codigo"] for l in o["linhas"]] == ["89-0001", "89-0002"]
    # a OP guarda a 1ª peça como molde/máquina "principal"
    assert (o["molde_id"], o["maquina_id"], o["ciclo_padrao_s"], o["cavidades"]) == (cena["tampa"], inj1["id"], None, None)
    assert "conjunto: 1× 89-0001, 2× 89-0002" in ordens.historico(oid)[0]["detalhe"]

    ordens.iniciar(oid, "ana", inicio_ms=t(8))                       # sem máquina: as duas do conjunto
    assert sorted(e["maquina_id"] for e in ordens.execucoes(oid)) == sorted([inj1["id"], inj2["id"]])
    o = ordens.obter(oid)
    assert o["maquina_id"] == inj1["id"] and all(l["rodando"] for l in o["linhas"])
    with pytest.raises(ValueError, match="todas as máquinas"):
        ordens.iniciar(oid, "ana")

    # firmware sem molde no contexto: o molde vem da peça da máquina
    ingerir(banco, inj1, contador=[P(t(8, 1), 1000), P(t(8, 30), 1080)])     # 80 tampas
    ingerir(banco, inj2, contador=[P(t(8, 1), 500), P(t(8, 30), 600)])       # 100 alças = 50 conjuntos
    assert um(banco, "SELECT DISTINCT molde_id FROM contagens WHERE maquina_id = ? AND pecas > 0",
              inj2["id"]) == cena["alca"]
    o = ordens.obter(oid)
    assert (o["qtd_produzida"], o["qtd_refugo"], o["qtd_boas"], o["restante"]) == (50, 0, 50, 50)
    tampa_l, alca_l = o["linhas"]
    assert (tampa_l["pecas"], tampa_l["conjuntos"], tampa_l["gargalo"]) == (80, 80, False)
    assert (alca_l["pecas"], alca_l["conjuntos"], alca_l["gargalo"], alca_l["restante_pecas"]) == (100, 50, True, 100)
    # lote da peça que não é a principal leva o molde no código
    assert um(banco, "SELECT COUNT(*) FROM lotes WHERE codigo LIKE '%.INJ02.89-0002'") == 1

    # refugo de 10 alças: 45 conjuntos bons
    apontamentos.apontar_refugo({"ordem_id": oid, "maquina_id": inj2["id"], "quantidade": 10}, "ana", origem="api")
    o = ordens.obter(oid)
    assert (o["qtd_produzida"], o["qtd_refugo"], o["qtd_boas"]) == (50, 5, 45)
    assert [(l["boas"], l["conjuntos_boas"]) for l in o["linhas"]] == [(80, 80), (90, 45)]
    with banco.get_conn() as c:
        p = ordens.payload(c, oid)
    assert p["qtd_boas"] == 45 and [m["molde_codigo"] for m in p["moldes"]] == ["89-0001", "89-0002"]

    # previsão: termina quando a peça mais lenta terminar
    with banco.get_conn() as c:
        lista = [ordens.obter(oid)]
        previsao.prever(c, lista, agora=t(8, 31))
    o = lista[0]
    assert o["previsao_ms"] == max(l["previsao_ms"] for l in o["linhas"] if l.get("previsao_ms"))
    assert o["previsao_ms"] == o["linhas"][1]["previsao_ms"]            # a alça é o gargalo

    # pausar uma máquina: a OP segue em produção na outra
    ordens.pausar(oid, "ana", fim_ms=t(9), maquina_id=inj1["id"])
    assert ordens.obter(oid)["status"] == "em_producao"


def test_cada_peca_inicia_sozinha_quando_o_seu_molde_cicla(banco, cena):
    oid, inj1, inj2 = cena["oid"], cena["inj1"], cena["inj2"]
    ordens.liberar(oid, "ana")
    with banco.get_conn() as c:
        c.execute("UPDATE ordens SET liberada_ms = ? WHERE id = ?", (t(7), oid))
    r = ingerir(banco, inj1, agora=t(8, 5), ciclo=[P(t(8, 3), 30000, MOLDE)])
    assert r.ops_iniciadas == 1 and ordens.obter(oid)["status"] == "em_producao"
    # a alça começa depois, com a OP já em produção na INJ01
    r = ingerir(banco, inj2, agora=t(8, 20), ciclo=[P(t(8, 18), 40000, MOLDE_B)])
    assert r.ops_iniciadas == 1
    ex = {e["maquina_id"]: e for e in ordens.execucoes(oid)}
    assert (ex[inj1["id"]]["inicio_ms"], ex[inj2["id"]]["inicio_ms"]) == (t(8, 3), t(8, 18))
    assert ordens.obter(oid)["maquina_id"] == inj1["id"]                # a principal não muda
    # molde da tampa ciclando na INJ02 não abre outra execução
    with banco.get_conn() as c:
        assert ordens.candidata_auto_inicio(c, inj2["id"], cena["tampa"], t(9)) is None


def test_editar_validar_e_voltar_a_um_molde(banco, cena):
    oid, inj1, inj2 = cena["oid"], cena["inj1"], cena["inj2"]
    with pytest.raises(ValueError, match="duas vezes"):
        conjunto.normalizar([{"molde_id": cena["tampa"]}, {"molde_id": cena["tampa"]}])
    with pytest.raises(ValueError, match="mesma máquina"):
        conjunto.normalizar([{"molde_id": cena["tampa"], "maquina_id": inj1["id"]},
                             {"molde_id": cena["alca"], "maquina_id": inj1["id"]}])
    with pytest.raises(ValueError, match="não cadastrado"):
        conjunto.normalizar([{"molde_codigo": "X-9"}])
    # ERP: códigos, e o molde desconhecido é cadastrado
    assert [l["molde_codigo"] for l in conjunto.normalizar(
        [{"molde_codigo": "X-9", "maquina": "inj02", "pecas_por_conjunto": 4}], "erp")] == ["X-9"]

    # trocar peças por conjunto
    ordens.atualizar(oid, {"moldes": [
        {"molde_id": cena["tampa"], "maquina_id": inj1["id"], "pecas_por_conjunto": 1},
        {"molde_id": cena["alca"], "maquina_id": inj2["id"], "pecas_por_conjunto": 3}]}, "ana")
    assert [l["pecas_por_conjunto"] for l in ordens.obter(oid)["linhas"]] == [1, 3]
    assert "3× 89-0002" in ordens.historico(oid)[0]["detalhe"]
    # sugestão para a próxima OP do mesmo produto
    sug = conjunto.ultimo_do_produto(cena["pid"])
    assert [(m["molde_codigo"], m["pecas_por_conjunto"]) for m in sug["moldes"]] == [("89-0001", 1), ("89-0002", 3)]

    # voltar a OP normal de um molde só
    ordens.atualizar(oid, {"moldes": [], "molde_id": cena["alca"]}, "ana")
    o = ordens.obter(oid)
    assert (o["conjunto"], o["linhas"], o["molde_id"]) == (False, [], cena["alca"])
    assert "virou OP de um molde só" in ordens.historico(oid)[0]["detalhe"]
    # e uma OP normal com uma linha só fica com aquele molde
    ordens.atualizar(oid, {"moldes": [{"molde_id": cena["tampa"], "maquina_id": inj2["id"]}]}, "ana")
    o = ordens.obter(oid)
    assert (o["conjunto"], o["molde_id"], o["maquina_id"]) == (False, cena["tampa"], inj2["id"])


def test_pcp_poe_cada_peca_na_fila_da_sua_maquina(banco, cena):
    oid, inj1, inj2 = cena["oid"], cena["inj1"], cena["inj2"]
    simples = ordens.criar({"produto_codigo": "BALDE", "quantidade": 10, "maquina_id": inj2["id"],
                            "molde_id": cena["alca"]}, "ana")
    agora = t(8, dia=30)
    p = pcp.programar(agora)
    filas = {m["id"]: m["ops"] for m in p["maquinas"]}
    b1 = next(b for b in filas[inj1["id"]] if b["ordem_id"] == oid)
    b2 = next(b for b in filas[inj2["id"]] if b["ordem_id"] == oid)
    assert (b1["peca"], b1["quantidade"], b1["restante"]) == ("89-0001", 100, 100)
    assert (b2["peca"], b2["quantidade"], b2["restante"]) == ("89-0002 ×2", 200, 200)
    assert b2["horas"] == round(200 / 90, 2)                            # 3600/40 × 1 cav = 90 peças/h
    assert pcp.fim_por_ordem(agora)[oid] == max(b1["fim_ms"], b2["fim_ms"])
    # arrastar no PCP muda só a prioridade do conjunto (as máquinas ficam nas peças)
    pcp.sequenciar(inj2["id"], [simples, oid], "ana")
    o = ordens.obter(oid)
    assert o["maquina_id"] == inj1["id"] and o["prioridade"] == 20
    assert oid in [x["id"] for x in ordens.listar(maquina_id=inj2["id"])]


def test_expedicao_usa_o_lote_da_peca_principal_em_conjuntos(banco, cena):
    oid, inj1, inj2 = cena["oid"], cena["inj1"], cena["inj2"]
    ordens.atualizar(oid, {"moldes": [
        {"molde_id": cena["alca"], "maquina_id": inj2["id"], "pecas_por_conjunto": 2},
        {"molde_id": cena["tampa"], "maquina_id": inj1["id"], "pecas_por_conjunto": 1}]}, "ana")
    ordens.iniciar(oid, "ana", inicio_ms=t(8))
    ingerir(banco, inj1, contador=[P(t(8, 1), 1000), P(t(8, 30), 1080)])
    ingerir(banco, inj2, contador=[P(t(8, 1), 500), P(t(8, 30), 600)])
    with banco.get_conn() as c:
        lts = expedicao._lotes_disponiveis(c, cena["pid"], 0)
    assert [(x["maquina_nome"], x["boas"]) for x in lts] == [("Injetora 02", 50)]


def test_tela_e_api(cliente, cena, chave):
    c = como(cliente, "gest")
    base = c.get("/api/mes/base").json()
    assert {m["codigo"] for m in base["moldes"]} >= {"89-0001", "89-0002"}
    r = c.post("/api/mes/ordens", json={"produto_codigo": "BALDE", "quantidade": 7, "moldes": [
        {"molde_id": cena["tampa"], "maquina_id": cena["inj1"]["id"], "pecas_por_conjunto": 1},
        {"molde_id": cena["alca"], "maquina_id": cena["inj2"]["id"], "pecas_por_conjunto": 2}]})
    assert r.status_code == 200 and r.json()["conjunto"] and len(r.json()["linhas"]) == 2
    sug = c.get("/api/mes/ordens/conjunto-sugerido?produto_codigo=BALDE").json()
    assert [m["molde_codigo"] for m in sug["moldes"]] == ["89-0001", "89-0002"]
    assert c.get("/api/mes/ordens/conjunto-sugerido?produto_codigo=NADA").json() == {}
    # OP simples: escolher o molde
    r = c.post("/api/mes/ordens", json={"produto_codigo": "BALDE", "quantidade": 5, "molde_id": cena["tampa"]})
    assert r.json()["molde_codigo"] == "89-0001" and not r.json()["conjunto"]
    oid = r.json()["id"]
    r = c.post(f"/api/mes/ordens/{oid}/editar", json={"molde_id": "", "moldes": []})
    assert r.json()["molde_id"] is None
    lista = c.get("/api/mes/ordens").json()["ordens"]
    assert any(o["conjunto"] and o["linhas"] for o in lista)
