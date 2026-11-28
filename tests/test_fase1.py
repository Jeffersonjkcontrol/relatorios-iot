"""Fase 1: moldes e preventiva, matérias-primas e abastecimento, previsão de término."""
import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.mes import cadastros, ordens, previsao
from app.mes.db import agora_ms
from app.modulos import assinatura, licenca

HORA = 3600 * 1000


def nova_op(maq, quantidade=1000, ciclo=30, cav=2, **extra):
    pid = cadastros.salvar_produto({"codigo": "P-1", "descricao": "Tampa", "ciclo_padrao_s": ciclo, "cavidades": cav})
    return ordens.criar({"produto_id": pid, "maquina_id": maq["id"], "quantidade": quantidade, **extra}, "ana")


def contar(banco, maq, oid, pecas, ha_min):
    """Produção já atribuída à OP, terminando `ha_min` minutos atrás."""
    ts = agora_ms() - ha_min * 60000
    with banco.get_conn() as c:
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, ordem_id) VALUES (?, ?, ?, ?, ?)",
                  (maq["id"], ts, ts - 7 * 60000, pecas, oid))
        from app.mes import lotes
        lotes.recalcular_ordens(c, [oid])


def _prever(banco, oid):
    o = ordens.obter(oid)
    with banco.get_conn() as c:
        previsao.prever(c, [o])
    return o


# ------------------------------------------------------------ previsão
def test_previsao_pelo_ritmo_real(banco, maq):
    oid = nova_op(maq, quantidade=1000)
    ordens.iniciar(oid, "joao", inicio_ms=agora_ms() - 2 * HORA)
    for m in (100, 70, 40, 10):              # 4 blocos de 50 peças nas últimas ~1h45
        contar(banco, maq, oid, 50, m)
    o = _prever(banco, oid)
    assert o["previsao_base"] == "real" and o["restante"] == 800
    assert 90 <= o["ritmo_h"] <= 130          # ~200 peças em ~1h47
    horas = (o["previsao_ms"] - agora_ms()) / HORA
    assert 6 < horas < 9


def test_previsao_teorica_sem_producao_recente(banco, maq):
    oid = nova_op(maq, quantidade=240, ciclo=30, cav=2)   # 240 peças/h no teórico
    ordens.iniciar(oid, "joao")
    o = _prever(banco, oid)
    assert o["previsao_base"] == "teorico" and o["ritmo_h"] == 240
    assert abs((o["previsao_ms"] - agora_ms()) / HORA - 1) < 0.01


def test_previsao_depois_da_entrega_e_pausada_sem_previsao(banco, maq):
    from app.mes import tempo
    ontem = tempo.ms_para_dt(agora_ms() - 24 * HORA).date().isoformat()
    oid = nova_op(maq, quantidade=100000, data_fim_prev=ontem)
    ordens.iniciar(oid, "joao")
    assert _prever(banco, oid)["atrasada"] is True
    ordens.pausar(oid, "joao")
    assert "previsao_ms" not in _prever(banco, oid)


# ------------------------------------------------------------ preventiva
@pytest.mark.parametrize("acumulado,ultima,intervalo,situacao", [
    (500, 0, 1000, "ok"), (950, 0, 1000, "atencao"), (1200, 100, 1000, "vencida"), (10, 0, None, "sem_plano")])
def test_situacao_da_preventiva(acumulado, ultima, intervalo, situacao):
    p = previsao.preventiva({"ciclos_acumulados": acumulado, "ciclos_ultima_manut": ultima,
                             "manut_intervalo_ciclos": intervalo})
    assert p["situacao"] == situacao and p["batidas_desde"] == acumulado - ultima


# ------------------------------------------------------------ telas e API
@pytest.fixture()
def chave(banco, monkeypatch):
    k = Ed25519PrivateKey.generate()
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(assinatura, "CHAVE_PUBLICA_B64", base64.b64encode(pub).decode())
    return k


def licenciar(chave, *modulos):
    licenca.instalar(assinatura.codificar({
        "v": 1, "instalacao": licenca.instalacao_id(), "cliente": "T", "emitida": "2026-11-01",
        "validade": None, "maquinas": None, "modulos": {m: "proprio" for m in modulos}}, chave))


@pytest.fixture()
def cliente(chave, maq):
    from fastapi.testclient import TestClient
    import app.main as principal
    from app.auth.db import create_user, get_user_by_username
    for nome, papel in (("gest", "gestor"), ("oper", "operador"), ("supe", "supervisor")):
        if not get_user_by_username(nome):
            create_user(nome, "senha-de-teste-123", papel)
    return TestClient(principal.app)


def como(cliente, usuario):
    cliente.cookies.clear()
    assert cliente.post("/login", data={"username": usuario, "password": "senha-de-teste-123", "next": "/"},
                        follow_redirects=False).status_code == 303
    return cliente


def _molde_batido(banco, batidas, intervalo=1000):
    mid = cadastros.salvar_molde({"codigo": "M-1", "descricao": "Tampa 4 cav", "cavidades": 4,
                                  "manut_intervalo_ciclos": intervalo})
    with banco.get_conn() as c:
        c.execute("UPDATE moldes SET ciclos_acumulados = ? WHERE id = ?", (batidas, mid))
    return mid


def test_preventiva_so_com_o_modulo_manutencao(cliente, banco, chave):
    mid = _molde_batido(banco, 1100)
    como(cliente, "gest")
    d = cliente.get("/api/mes/moldes").json()
    assert d["preventiva"] is False and "preventiva" not in d["moldes"][0]
    assert cliente.get("/api/mes/moldes/alertas").json() == []
    assert cliente.post(f"/api/mes/moldes/{mid}/manutencao").status_code == 403

    licenciar(chave, "manutencao")
    d = cliente.get("/api/mes/moldes").json()
    assert d["moldes"][0]["preventiva"]["situacao"] == "vencida"
    assert [a["codigo"] for a in cliente.get("/api/mes/moldes/alertas").json()] == ["M-1"]
    como(cliente, "oper")                                        # operador não tem a permissão
    assert cliente.post(f"/api/mes/moldes/{mid}/manutencao").status_code == 403
    como(cliente, "supe")
    assert cliente.post(f"/api/mes/moldes/{mid}/manutencao").status_code == 200
    assert cliente.get("/api/mes/moldes/alertas").json() == []
    assert cadastros.obter_molde(mid)["ciclos_ultima_manut"] == 1100


def test_cadastro_de_molde_pela_api(cliente):
    como(cliente, "gest")
    assert cliente.post("/api/mes/moldes", json={"codigo": "M-9", "descricao": "Base", "cavidades": 2}).status_code == 200
    r = cliente.post("/api/mes/moldes", json={"codigo": "m-9", "descricao": "Base nova", "cavidades": 3})
    assert r.status_code == 200                                  # mesmo código: atualiza
    m = cadastros.obter_molde_por_codigo("M-9")
    assert (m["descricao"], m["cavidades"]) == ("Base nova", 3)
    assert cliente.post("/api/mes/moldes", json={"codigo": "", "descricao": "x"}).status_code == 400
    como(cliente, "oper")
    assert cliente.post("/api/mes/moldes", json={"codigo": "M-8", "descricao": "Nada"}).status_code == 403


def test_operador_abastece_mp_com_lote_novo(cliente, banco, maq):
    oid = nova_op(maq)
    ordens.iniciar(oid, "joao")
    como(cliente, "gest")
    mp = cliente.post("/api/mes/mps", json={"codigo": "PP-H503", "descricao": "PP Homopolímero"}).json()["id"]
    como(cliente, "oper")
    lote = cliente.post("/api/mes/lotes-mp", json={"mp_id": mp, "codigo": "L-77", "fornecedor": "Braskem"})
    assert lote.status_code == 200
    r = cliente.post("/api/mes/consumos", json={"ordem_id": oid, "lote_mp_id": lote.json()["id"]})
    assert r.status_code == 200
    lote2 = cliente.post("/api/mes/lotes-mp", json={"mp_id": mp, "codigo": "L-78"}).json()["id"]
    cliente.post("/api/mes/consumos", json={"ordem_id": oid, "lote_mp_id": lote2})
    consumos = cliente.get(f"/api/mes/consumos?ordem_id={oid}").json()
    assert [k["lote_codigo"] for k in consumos] == ["L-78", "L-77"]
    assert consumos[0]["fim_ms"] is None and consumos[1]["fim_ms"] is not None   # o novo encerra o anterior
    assert cliente.post(f"/api/mes/consumos/{consumos[0]['id']}/encerrar").status_code == 200
    assert cliente.delete(f"/api/mes/lotes-mp/{lote2}").status_code == 403           # operador não exclui
    como(cliente, "gest")
    assert cliente.delete(f"/api/mes/lotes-mp/{lote2}").status_code == 400           # já faz parte da rastreabilidade


def test_lista_de_ops_traz_a_previsao(cliente, maq):
    oid = nova_op(maq, quantidade=240)
    ordens.iniciar(oid, "joao")
    como(cliente, "oper")
    o = cliente.get("/api/mes/ordens?status=em_producao").json()["ordens"][0]
    assert o["id"] == oid and o["previsao_base"] == "teorico"


def test_telas_novas_abrem(cliente):
    como(cliente, "gest")
    pagina = cliente.get("/config").text
    assert 'data-aba="moldes"' in pagina and 'data-aba="mps"' in pagina
    assert 'id="dlg-mp"' in cliente.get("/mes").text
    como(cliente, "oper")
    assert 'data-aba="moldes"' not in cliente.get("/config").text


# ------------------------------------------------------------ qualidade (módulo)
def test_qualidade_bloqueada_sem_licenca(cliente, maq):
    oid = nova_op(maq)
    como(cliente, "gest")
    assert cliente.get(f"/api/mes/qualidade/inspecoes?ordem_id={oid}").status_code == 403
    assert cliente.post("/api/mes/qualidade/inspecoes", json={"ordem_id": oid, "amostra": 5}).status_code == 403
    assert cliente.get("/api/mes/qualidade/pendentes").json() == []
    assert 'id="card-planos"' not in cliente.get("/config").text


def test_plano_inspecao_atrasada_e_registro(cliente, banco, chave, maq):
    licenciar(chave, "qualidade")
    oid = nova_op(maq)
    ordens.iniciar(oid, "joao", inicio_ms=agora_ms() - 2 * HORA)
    como(cliente, "gest")
    assert 'id="card-planos"' in cliente.get("/config").text
    assert cliente.post("/api/mes/qualidade/planos", json={"produto_codigo": "P-1", "intervalo_min": 60,
                                                           "amostra": 5, "instrucoes": "rebarba"}).status_code == 200
    pend = cliente.get("/api/mes/qualidade/pendentes").json()
    assert [p["ordem_id"] for p in pend] == [oid]                    # entrou há 2 h, plano de 60 min
    op = cliente.get("/api/mes/ordens?status=em_producao").json()["ordens"][0]
    assert op["inspecao"]["atrasada"] is True

    como(cliente, "oper")
    r = cliente.post("/api/mes/qualidade/inspecoes", json={"ordem_id": oid, "amostra": 5, "reprovadas": 2})
    assert r.status_code == 400 and "observação" in r.json()["detail"]      # reprovar exige descrever
    r = cliente.post("/api/mes/qualidade/inspecoes", json={"ordem_id": oid, "amostra": 5, "reprovadas": 2,
                                                           "observacao": "rebarba no encaixe"})
    assert r.status_code == 200
    assert cliente.get("/api/mes/qualidade/pendentes").json() == []           # inspecionou: zera o relógio
    d = cliente.get(f"/api/mes/qualidade/inspecoes?ordem_id={oid}").json()
    assert d["plano"]["amostra"] == 5 and d["inspecoes"][0]["resultado"] == "reprovado"

    from app import auditoria
    assert "Registrou inspeção de qualidade" in [a["acao"] for a in auditoria.listar()]


def test_plano_vazio_remove(banco, maq):
    from app.mes import qualidade
    pid = cadastros.salvar_produto({"codigo": "P-2", "descricao": "Base"})
    qualidade.salvar_plano({"produto_id": pid, "intervalo_min": 30, "amostra": 3})
    assert len(qualidade.listar_planos()) == 1
    qualidade.salvar_plano({"produto_id": pid, "intervalo_min": ""})
    assert qualidade.listar_planos() == []
    with pytest.raises(ValueError):
        qualidade.salvar_plano({"produto_id": pid, "intervalo_min": 2})       # mínimo 5 min
