"""Fase 2: cadastros mestres (clientes/fornecedores), ficha técnica e estoque."""
import pytest

from app.mes import apontamentos, cadastros, estoque, ficha, lotes, ordens, parceiros
from app.mes.db import agora_ms
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

MIN = 60_000


def _produto_com_ficha(galho=None):
    pid = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28mm", "peso_g": 3.0,
                                    "ciclo_padrao_s": 10, "cavidades": 4})
    pp = cadastros.salvar_mp({"codigo": "PP", "descricao": "Polipropileno", "unidade": "KG"})
    mb = cadastros.salvar_mp({"codigo": "MB-AZ", "descricao": "Master azul", "unidade": "KG", "tipo": "masterbatch"})
    ficha.salvar(pid, {"peso_galho_g": galho, "itens": [
        {"mp_id": pp, "quantidade": 0.004, "perda_pct": 0},           # 4 g por peça
        {"mp_codigo": "MB-AZ", "quantidade": 0.00008, "perda_pct": 25}]}, "ana")
    return pid, pp, mb


def _contar(banco, maq, oid, pecas, ts):
    with banco.get_conn() as c:
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, ordem_id) VALUES (?, ?, ?, ?, ?)",
                  (maq["id"], ts, ts - MIN, pecas, oid))
        lotes.recalcular_ordens(c, [oid])


def _saldo(item_tipo, item_id, lote=None):
    with estoque.get_conn() as c:
        return estoque.saldo(c, item_tipo, item_id, lote)


# ------------------------------------------------------------ cadastros mestres
def test_documento_valida_cnpj_e_cpf():
    assert parceiros.documento("11.222.333/0001-81") == "11222333000181"
    assert parceiros.documento("529.982.247-25") == "52998224725"
    assert parceiros.documento("") == ""
    for ruim in ("11.222.333/0001-80", "111.111.111-11", "123"):
        with pytest.raises(ValueError):
            parceiros.documento(ruim)


def test_cliente_upsert_por_codigo_e_exclusao_protegida(banco):
    cid = parceiros.salvar("clientes", {"codigo": "C1", "nome": "Bebidas Sul", "uf": "rs"})
    assert parceiros.salvar("clientes", {"codigo": "c1", "nome": "Bebidas Sul Ltda"}) == cid
    assert parceiros.obter("clientes", cid)["nome"] == "Bebidas Sul Ltda"
    with pytest.raises(ValueError):
        parceiros.salvar("clientes", {"codigo": "C2", "nome": "X", "uf": "ZZ"})
    pid = cadastros.salvar_produto({"codigo": "P1", "descricao": "Tampa", "cliente": "Bebidas Sul Ltda"})
    assert cadastros.obter_produto(pid)["cliente_id"] == cid       # liga pelo nome
    with pytest.raises(ValueError, match="desative"):
        parceiros.excluir("clientes", cid)


def test_fornecedor_na_mp_e_no_lote(banco):
    fid = parceiros.salvar("fornecedores", {"codigo": "BRK", "nome": "Braskem"})
    mp = cadastros.salvar_mp({"codigo": "PP", "descricao": "PP H503", "fornecedor": "BRK", "tipo": "resina"})
    assert cadastros.listar_mps()[0]["fornecedor_nome"] == "Braskem"
    with pytest.raises(ValueError, match="não cadastrado"):
        cadastros.salvar_mp({"codigo": "PP", "descricao": "PP H503", "fornecedor": "Ninguém"}, mp)
    lid = cadastros.salvar_lote_mp({"mp_id": mp, "codigo": "L1", "fornecedor": "Braskem"})
    assert cadastros.obter_lote_mp(lid)["fornecedor_id"] == fid
    cadastros.salvar_mp({"codigo": "PP", "descricao": "PP H503 novo"}, mp)   # sem o campo: mantém
    assert cadastros.listar_mps()[0]["fornecedor_id"] == fid


# ------------------------------------------------------------ ficha técnica
def test_ficha_revisao_e_validacao(banco):
    pid, pp, _ = _produto_com_ficha()
    f = ficha.obter(pid)
    assert f["revisao"] == 1 and [i["mp_codigo"] for i in f["itens"]] == ["MB-AZ", "PP"]
    assert ficha.salvar(pid, {"itens": [{"mp_id": pp, "quantidade": 0.0045}]}) == 2
    assert len(ficha.obter(pid)["itens"]) == 1
    with pytest.raises(ValueError, match="duas vezes"):
        ficha.salvar(pid, {"itens": [{"mp_id": pp, "quantidade": 1}, {"mp_codigo": "pp", "quantidade": 2}]})
    with pytest.raises(ValueError, match="maior que zero"):
        ficha.salvar(pid, {"itens": [{"mp_id": pp, "quantidade": 0}]})
    with pytest.raises(ValueError, match="tire-a da ficha"):
        cadastros.excluir_mp(pp)
    n = ficha.necessidade(pid, 1000)
    assert n[0]["necessario"] == pytest.approx(4.5)


def test_op_nova_traz_o_roteiro_da_ficha(cliente, banco, chave, maq):
    pid, _, _ = _produto_com_ficha()
    mid = cadastros.salvar_molde({"codigo": "M-28", "descricao": "Molde 28", "cavidades": 4})
    ficha.salvar(pid, {"molde_id": mid, "maquina": "inj02", "itens": []})
    sem = ordens.obter(ordens.criar({"produto_id": pid, "quantidade": 10}, "ana"))
    assert sem["molde_id"] is None                      # módulo desligado: não aplica
    licenciar(chave, "cadastros_mestres", "ficha_tecnica")
    o = ordens.obter(ordens.criar({"produto_id": pid, "quantidade": 10}, "ana"))
    assert o["molde_id"] == mid and o["maquina_id"] == cadastros.obter_maquina_por_codigo("inj02")["id"]
    o = ordens.obter(ordens.criar({"produto_id": pid, "quantidade": 10, "maquina_id": maq["id"]}, "ana"))
    assert o["maquina_id"] == maq["id"] and o["molde_id"] == mid   # o que veio informado prevalece


# ------------------------------------------------------------ estoque
def test_entrada_saida_inventario_e_estorno(banco):
    _, pp, _ = _produto_com_ficha()
    e = estoque.movimentar({"tipo": "entrada", "item_tipo": "mp", "item_id": pp, "quantidade": 1000,
                            "lote_codigo": "L-1", "documento": "NF 123"}, "ana")
    lote = cadastros.listar_lotes_mp(mp_id=pp)[0]
    assert lote["codigo"] == "L-1" and lote["quantidade"] == 1000          # a entrada criou o lote
    estoque.movimentar({"tipo": "saida", "item_tipo": "mp", "codigo": "PP", "quantidade": 150,
                        "lote_mp_id": lote["id"]}, "ana")
    assert _saldo("mp", pp) == 850 and _saldo("mp", pp, lote["id"]) == 850
    r = estoque.inventariar({"item_tipo": "mp", "item_id": pp, "lote_codigo": "L-1", "contado": 800}, "ana")
    assert r["ajuste"] == -50 and _saldo("mp", pp) == 800
    assert estoque.inventariar({"item_tipo": "mp", "item_id": pp, "contado": 800})["movimento_id"] is None
    estoque.estornar(e, "ana")
    assert _saldo("mp", pp) == -200                                        # negativo é permitido
    assert cadastros.obter_lote_mp(lote["id"])["quantidade"] == 0
    with pytest.raises(ValueError, match="já estornado"):
        estoque.estornar(e)
    with pytest.raises(ValueError):
        estoque.movimentar({"tipo": "saida", "item_tipo": "mp", "item_id": pp, "quantidade": -5})
    with pytest.raises(ValueError, match="não encontrado"):
        estoque.movimentar({"tipo": "saida", "item_tipo": "mp", "item_id": pp, "quantidade": 5, "lote_codigo": "X"})
    with pytest.raises(ValueError, match="movimentos de estoque"):
        cadastros.excluir_lote_mp(lote["id"])


def test_baixa_automatica_pela_producao_por_lote(banco, maq):
    pid, pp, mb = _produto_com_ficha()
    oid = ordens.criar({"produto_id": pid, "maquina_id": maq["id"], "quantidade": 5000}, "ana")
    ini = agora_ms() - 120 * MIN
    ordens.iniciar(oid, "joao", inicio_ms=ini)
    l1 = cadastros.salvar_lote_mp({"mp_id": pp, "codigo": "L-1"})
    l2 = cadastros.salvar_lote_mp({"mp_id": pp, "codigo": "L-2"})
    apontamentos.abastecer_mp({"ordem_id": oid, "lote_mp_id": l1, "inicio": ini + MIN})
    _contar(banco, maq, oid, 1000, ini + 30 * MIN)
    apontamentos.abastecer_mp({"ordem_id": oid, "lote_mp_id": l2, "inicio": ini + 40 * MIN})   # troca de lote
    _contar(banco, maq, oid, 500, ini + 60 * MIN)
    apontamentos.apontar_refugo({"ordem_id": oid, "quantidade": 100, "motivo_id": None}, "joao", origem="api")

    assert estoque.sincronizar([oid]) > 0
    assert _saldo("produto", pid) == 1400                                   # 1500 produzidas − 100 refugo
    assert _saldo("mp", pp, l1) == pytest.approx(-4.0)                      # 1000 × 4 g
    assert _saldo("mp", pp, l2) == pytest.approx(-2.0)
    assert _saldo("mp", mb) == pytest.approx(-1500 * 0.00008 * 1.25)        # sem lote abastecido
    assert estoque.sincronizar([oid]) == 0                                  # idempotente

    # ficha muda depois: a OP em andamento continua com a cópia que congelou
    ficha.salvar(pid, {"itens": [{"mp_id": pp, "quantidade": 0.010}]})
    _contar(banco, maq, oid, 500, ini + 90 * MIN)
    estoque.sincronizar([oid])
    assert _saldo("mp", pp, l2) == pytest.approx(-4.0)                      # +500 × 4 g, não 10 g
    d = estoque.materiais_da_op(oid)
    assert d["ficha_congelada"] and {i["mp_codigo"] for i in d["itens"]} == {"PP", "MB-AZ"}
    assert next(i for i in d["itens"] if i["mp_codigo"] == "PP")["consumido"] == pytest.approx(8.0)

    # refugo apagado: o acabado volta a subir sozinho
    with banco.get_conn() as c:
        rid = c.execute("SELECT id FROM refugos WHERE ordem_id = ?", (oid,)).fetchone()[0]
    apontamentos.excluir_refugo(rid)
    estoque.sincronizar([oid])
    assert _saldo("produto", pid) == 2000
    with banco.get_conn() as c:
        auto = c.execute("SELECT id FROM estoque_movimentos WHERE origem = 'auto' LIMIT 1").fetchone()[0]
    with pytest.raises(ValueError, match="automático"):
        estoque.estornar(auto)


def test_empenho_e_alertas(banco, maq):
    pid, pp, _ = _produto_com_ficha()
    estoque.movimentar({"tipo": "entrada", "item_tipo": "mp", "item_id": pp, "quantidade": 3})
    ordens.criar({"produto_id": pid, "quantidade": 1000}, "ana")           # vai precisar de 4 kg
    s = next(x for x in estoque.saldos("mp") if x["codigo"] == "PP")
    assert s["empenhado"] == pytest.approx(4.0) and s["disponivel"] == pytest.approx(-1.0)
    assert s["situacao"] == "falta"
    estoque.definir_minimo("produto", pid, 500)
    p = next(x for x in estoque.saldos("produto") if x["codigo"] == "TP-28")
    assert p["situacao"] == "abaixo" and p["a_produzir"] == 1000
    assert {a["codigo"] for a in estoque.alertas()} >= {"PP", "TP-28"}


# ------------------------------------------------------------ telas e API
def test_gestao_exige_modulo_e_permissao(cliente, banco, chave, maq):
    como(cliente, "gest")
    assert cliente.get("/gestao", follow_redirects=False).status_code == 303
    assert cliente.get("/api/mes/clientes").status_code == 403
    assert 'href="/gestao"' not in cliente.get("/mes").text
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque")
    pagina = cliente.get("/gestao").text
    assert 'data-aba="clientes"' in pagina and 'data-aba="estoque"' in pagina
    assert 'href="/gestao"' in cliente.get("/mes").text
    assert cliente.post("/api/mes/clientes", json={"codigo": "C1", "nome": "Bebidas Sul"}).status_code == 200
    como(cliente, "oper")                                                  # operador: não vê nem lança
    assert 'href="/gestao"' not in cliente.get("/mes").text
    assert cliente.get("/gestao", follow_redirects=False).status_code == 303
    assert cliente.post("/api/mes/estoque/movimentos", json={}).status_code == 403
    como(cliente, "supe")
    pp = cadastros.salvar_mp({"codigo": "PP", "descricao": "PP"})
    r = cliente.post("/api/mes/estoque/movimentos", json={"tipo": "entrada", "item_tipo": "mp", "item_id": pp,
                                                          "quantidade": 25, "lote_codigo": "L9"})
    assert r.status_code == 200
    assert cliente.get("/api/mes/estoque/saldos?tipo=mp").json()[0]["saldo"] == 25
    assert cliente.post("/api/mes/estoque/inventario",
                        json={"item_tipo": "mp", "item_id": pp, "contado": 20}).json()["ajuste"] == -5
    assert len(cliente.get("/api/mes/estoque/movimentos").json()) == 2


def test_recebimento_de_lote_entra_no_estoque(cliente, banco, chave, maq):
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque")
    pp = cadastros.salvar_mp({"codigo": "PP", "descricao": "PP"})
    como(cliente, "gest")
    lid = cliente.post("/api/mes/lotes-mp", json={"mp_id": pp, "codigo": "L1", "quantidade": 500}).json()["id"]
    assert _saldo("mp", pp, lid) == 500
    cliente.post("/api/mes/lotes-mp", json={"id": lid, "mp_id": pp, "codigo": "L1", "quantidade": 520})
    assert _saldo("mp", pp, lid) == 520                                    # correção lança só a diferença


def test_api_externa_de_gestao(banco, chave, maq):
    from fastapi.testclient import TestClient
    import app.main as principal
    from app.mes import integracao
    k = integracao.criar_chave("erp", "rw")["chave"]
    api = TestClient(principal.app)
    h = {"X-API-Key": k}
    assert api.post("/api/v1/clientes", json={"codigo": "C1", "nome": "Cliente"}, headers=h).status_code == 403
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "estoque")
    r = api.post("/api/v1/clientes", json=[{"codigo": "C1", "nome": "Cliente"}, {"codigo": "", "nome": "x"}], headers=h)
    assert r.json()["erros"] == 1 and parceiros.listar("clientes")[0]["origem"] == "erp"
    cadastros.salvar_produto({"codigo": "P1", "descricao": "Peça"})
    cadastros.salvar_mp({"codigo": "PP", "descricao": "PP"})
    assert api.post("/api/v1/fichas", json={"produto_codigo": "P1", "itens": [
        {"mp_codigo": "PP", "quantidade": 0.01}]}, headers=h).json()["itens"][0]["revisao"] == 1
    assert api.post("/api/v1/estoque/inventario", json={"item_tipo": "mp", "codigo": "PP", "contado": 70},
                    headers=h).status_code == 200
    assert api.get("/api/v1/estoque/saldos?tipo=mp", headers=h).json()[0]["saldo"] == 70
    assert api.get("/api/v1/estoque/movimentos", headers=h).json()[0]["origem"] == "api"
