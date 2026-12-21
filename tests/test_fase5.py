"""Fase 5: expedição — romaneio com lotes de produção, conferência, saída, estorno,
impressão e rastreio para a frente (lote → cliente)."""
import pytest

from app.mes import cadastros, estoque, expedicao, lotes, ordens, parceiros, pedidos, rastreabilidade, tempo
from app.mes.cadastros import salvar_produto
from app.mes.db import agora_ms
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

MIN = 60_000
HORA = 3_600_000


def _lote(banco, maq, oid, pecas, ts, codigo):
    """Lote de produção com `pecas` contadas no instante `ts`."""
    dia = tempo.ms_para_dt(ts).date().isoformat()
    with banco.get_conn() as c:
        lid = c.execute("INSERT INTO lotes (codigo, ordem_id, maquina_id, dia, inicio_ms, fim_ms, criado_ms) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)", (codigo, oid, maq["id"], dia, ts - MIN, ts, ts)).lastrowid
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, ordem_id, lote_id) VALUES (?, ?, ?, ?, ?, ?)",
                  (maq["id"], ts, ts - MIN, pecas, oid, lid))
        lotes.recalcular_lotes(c, [lid])
        lotes.recalcular_ordens(c, [oid])
    return lid


def _saldo(pid):
    with estoque.get_conn() as c:
        return estoque.saldo(c, "produto", pid)


@pytest.fixture()
def base(banco, maq):
    parceiros.salvar("clientes", {"codigo": "C1", "nome": "Cliente Um", "cidade": "Jundiaí", "uf": "SP"})
    parceiros.salvar("clientes", {"codigo": "C2", "nome": "Cliente Dois"})
    pid = salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28", "peso_g": 2.5})
    ped = pedidos.salvar({"cliente": "C1", "data_pedido": "2026-12-01", "data_entrega": "2026-12-20", "itens": [{"produto_id": pid, "quantidade": 1000}]})
    ped2 = pedidos.salvar({"cliente": "C2", "data_pedido": "2026-12-01", "data_entrega": "2026-12-20", "itens": [{"produto_id": pid, "quantidade": 50}]})
    item = pedidos.obter(ped)["itens"][0]
    op = pedidos.gerar_op(item["id"], {"quantidade": 1000})
    avulsa = ordens.criar({"produto_id": pid, "quantidade": 300}, "ana")        # OP de estoque, sem pedido
    agora = agora_ms()
    l0 = _lote(banco, maq, avulsa, 300, agora - 5 * HORA, "OP-AVULSA.L0")
    l1 = _lote(banco, maq, op, 600, agora - 3 * HORA, "OP-PED.L1")
    l2 = _lote(banco, maq, op, 480, agora - HORA, "OP-PED.L2")
    estoque.sincronizar([op, avulsa])
    return {"pid": pid, "ped": ped, "item": item["id"], "item2": pedidos.obter(ped2)["itens"][0]["id"],
            "l0": l0, "l1": l1, "l2": l2, "op": op}


def test_romaneio_lotes_saida_e_estorno(base, banco, maq):
    pid = base["pid"]
    assert _saldo(pid) == 1380
    pend = {p["pedido_item_id"]: p for p in expedicao.pendentes()}
    assert pend[base["item"]]["livre"] == 1000 and pend[base["item"]]["pronto"]
    rid = expedicao.salvar({"cliente": "C1", "placa": "abc1d23", "transportadora": "Própria",
                            "itens": [{"pedido_item_id": base["item"], "quantidade": 900, "pecas_por_volume": 100}]}, "exp")
    r = expedicao.obter(rid)
    assert r["numero"] == "RM-00001" and r["placa"] == "ABC1D23" and r["situacao"] == "aberto"
    it = r["itens"][0]
    assert (it["volumes"], it["peso_kg"], it["sem_lote"]) == (9, 2.25, 0)
    # lotes da OP do próprio pedido primeiro, o mais antigo antes (a OP avulsa fica de fora)
    assert [(x["lote_codigo"], x["quantidade"]) for x in it["lotes"]] == [("OP-PED.L1", 600), ("OP-PED.L2", 300)]
    with expedicao.get_conn() as c:
        assert c.execute("SELECT pecas_por_volume FROM produtos WHERE id = ?", (pid,)).fetchone()[0] == 100
    # o que já está em romaneio não pode ir em outro; pedido de outro cliente não entra
    with pytest.raises(ValueError, match="só falta entregar 100"):
        expedicao.salvar({"cliente": "C1", "itens": [{"pedido_item_id": base["item"], "quantidade": 200}]})
    with pytest.raises(ValueError, match="outro cliente"):
        expedicao.salvar({"id": rid, "cliente": "C1", "itens": [{"pedido_item_id": base["item2"], "quantidade": 10}]})
    assert {p["pedido_item_id"]: p for p in expedicao.pendentes()}[base["item"]]["livre"] == 100
    expedicao.conferir(it["id"], True, "exp")
    assert expedicao.obter(rid)["situacao"] == "conferido"

    pacote = expedicao.expedir(rid, {"documento": "NF 123"}, "exp", baixar_estoque=True)
    assert pacote["volumes"] == 9 and pacote["cliente_codigo"] == "C1" and pacote["documento"] == "NF 123"
    assert pacote["itens"][0]["lotes"][0] == {"codigo": "OP-PED.L1", "quantidade": 600}
    assert expedicao.obter(rid)["status"] == "expedido" and _saldo(pid) == 480
    ped_item = pedidos.obter(base["ped"])["itens"][0]
    assert ped_item["entregue"] == 900 and ped_item["entregas"][0]["documento"] == "NF 123"
    with pytest.raises(ValueError, match="romaneio RM-00001"):
        pedidos.estornar_entrega(ped_item["entregas"][0]["id"])
    with pytest.raises(ValueError, match="estorne a saída"):
        expedicao.salvar({"id": rid, "cliente": "C1", "itens": [{"pedido_item_id": base["item"], "quantidade": 1}]})

    # rastreio para a frente: pelo lote de produção, pelo lote de MP e na genealogia
    t = expedicao.rastrear("op-ped.l1")
    assert t["origem"]["tipo"] == "lote" and t["clientes"] == [{"cliente": "Cliente Um", "quantidade": 600}]
    assert t["lotes"][0]["na_fabrica"] == 0
    mp = cadastros.salvar_mp({"codigo": "PP", "descricao": "Polipropileno", "unidade": "KG"})
    with banco.get_conn() as c:
        lmp = c.execute("INSERT INTO lotes_mp (mp_id, codigo, quantidade, criado_ms) VALUES (?, 'BRK-9', 100, 0)",
                        (mp,)).lastrowid
        ini = agora_ms() - 4 * HORA
        c.execute("INSERT INTO consumo_mp (lote_mp_id, maquina_id, inicio_ms, fim_ms) VALUES (?, ?, ?, ?)",
                  (lmp, maq["id"], ini, ini + 2 * HORA))          # cobre só o lote L1
    t = expedicao.rastrear("BRK-9")
    assert t["origem"]["tipo"] == "lote_mp" and [x["codigo"] for x in t["lotes"]] == ["OP-PED.L1"]
    assert t["expedido"] == 600
    g = rastreabilidade.genealogia("OP-PED.L2")
    assert g["expedicoes"][0]["romaneio"] == "RM-00001" and g["expedicoes"][0]["quantidade"] == 300
    with pytest.raises(ValueError, match="Nenhum lote"):
        expedicao.rastrear("XYZ")

    assert expedicao.romaneio_pdf(rid)[:4] == b"%PDF"
    etiquetas = expedicao.etiquetas_pdf(rid, "http://x/mes?lote=")
    assert etiquetas[:4] == b"%PDF" and b"/Count 9" in etiquetas

    expedicao.definir_documento(rid, "NF 124")
    assert pedidos.obter(base["ped"])["itens"][0]["entregas"][0]["documento"] == "NF 124"
    expedicao.estornar_expedicao(rid, "exp")
    assert expedicao.obter(rid)["status"] == "aberto" and _saldo(pid) == 1380
    assert pedidos.obter(base["ped"])["itens"][0]["entregue"] == 0
    assert len(expedicao.obter(rid)["itens"][0]["lotes"]) == 2       # os lotes continuam escolhidos


def test_lotes_a_mao_cancelamento_e_exclusao(base):
    rid = expedicao.salvar({"cliente": "C1", "itens": [{"pedido_item_id": base["item"], "quantidade": 100}]})
    item = expedicao.obter(rid)["itens"][0]
    escolha = {x["codigo"]: x for x in expedicao.lotes_do_item(item["id"])["lotes"]}
    assert set(escolha) == {"OP-AVULSA.L0", "OP-PED.L1", "OP-PED.L2"} and escolha["OP-PED.L1"]["escolhido"] == 100
    expedicao.definir_lotes(item["id"], [{"lote_codigo": "OP-AVULSA.L0", "quantidade": 60}])
    item = expedicao.obter(rid)["itens"][0]
    assert item["lotes"][0]["lote_codigo"] == "OP-AVULSA.L0" and item["sem_lote"] == 40
    with pytest.raises(ValueError, match="só tem 300"):
        expedicao.definir_lotes(item["id"], [{"lote_codigo": "OP-AVULSA.L0", "quantidade": 400}])
    with pytest.raises(ValueError, match="mais que a quantidade"):
        expedicao.definir_lotes(item["id"], [{"lote_codigo": "OP-AVULSA.L0", "quantidade": 80},
                                             {"lote_codigo": "OP-PED.L1", "quantidade": 80}])
    expedicao.definir_lotes(item["id"], None, automatico=True)
    assert expedicao.obter(rid)["itens"][0]["lotes"][0]["lote_codigo"] == "OP-PED.L1"
    # o lote comprometido aqui não aparece inteiro para outro romaneio
    outro = expedicao.salvar({"cliente": "C2", "itens": [{"pedido_item_id": base["item2"], "quantidade": 50}]})
    disp = {x["codigo"]: x["disponivel"] for x in expedicao.lotes_do_item(expedicao.obter(outro)["itens"][0]["id"])["lotes"]}
    assert disp["OP-PED.L1"] == 500
    expedicao.cancelar(rid)
    with pytest.raises(ValueError, match="cancelado"):
        expedicao.conferir(item["id"])
    disp = {x["codigo"]: x["disponivel"] for x in expedicao.lotes_do_item(expedicao.obter(outro)["itens"][0]["id"])["lotes"]}
    assert disp["OP-PED.L1"] == 600
    assert {p["pedido_item_id"] for p in expedicao.pendentes()} == {base["item"]}
    expedicao.cancelar(rid, False)
    assert expedicao.obter(rid)["status"] == "aberto"
    assert expedicao.listar("abertos", "OP-PED")[0]["id"] in (rid, outro)
    expedicao.excluir(rid)
    assert expedicao.obter(rid) is None


def test_tela_permissoes_e_api(cliente, base, chave):
    from app.mes import integracao
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque", "pedidos")
    como(cliente, "gest")
    assert 'data-aba="expedicao"' not in cliente.get("/gestao").text
    assert cliente.get("/api/mes/romaneios").status_code == 403
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque", "pedidos", "expedicao")
    html = cliente.get("/gestao").text
    assert 'data-aba="expedicao"' in html and 'id="dlg-romaneio"' in html
    r = cliente.post("/api/mes/romaneios", json={"cliente": "C1", "itens": [{"pedido_item_id": base["item"],
                                                                            "quantidade": 500}]})
    assert r.status_code == 200
    rid = r.json()["id"]
    assert cliente.get(f"/api/mes/romaneios/{rid}/romaneio.pdf").headers["content-type"] == "application/pdf"
    assert cliente.get(f"/api/mes/romaneios/{rid}/etiquetas.pdf").status_code == 200
    pend = {p["pedido_item_id"]: p for p in cliente.get("/api/mes/expedicao/pendentes").json()}
    assert pend[base["item"]]["livre"] == 500
    como(cliente, "supe")                                   # supervisor expede por padrão
    assert cliente.post(f"/api/mes/romaneios/{rid}/expedir", json={"documento": "NF 9"}).status_code == 200
    assert _saldo(base["pid"]) == 880
    como(cliente, "oper")
    assert cliente.post(f"/api/mes/romaneios/{rid}/estornar").status_code == 403
    k = integracao.criar_chave("erp", "rw")["chave"]
    cliente.cookies.clear()
    h = {"X-API-Key": k}
    numero = cliente.get("/api/v1/romaneios", headers=h).json()[0]["numero"]
    assert cliente.post(f"/api/v1/romaneios/{numero}/documento", headers=h, json={"documento": "NF 10"}).status_code == 200
    assert cliente.get(f"/api/v1/romaneios/{numero}", headers=h).json()["documento"] == "NF 10"
    assert cliente.get("/api/v1/rastrear/OP-PED.L1", headers=h).json()["clientes"][0]["quantidade"] == 500
