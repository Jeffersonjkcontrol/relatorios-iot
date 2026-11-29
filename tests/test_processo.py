"""Processo e receitas: parâmetros, receita por produto/molde com revisões,
leituras automáticas (variável da máquina e tempo de ciclo) e manuais, alerta e
webhook fora da faixa, telas e API."""
import json

import pytest

from apoio import MOLDE, P, ingerir, t, todas, um
from app.mes import cadastros, integracao, ordens, processo
from app.mes.ingestao import Opcoes
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)


def _ciclo_id():
    return next(p["id"] for p in processo.listar_parametros() if p["origem"] == "ciclo")


@pytest.fixture()
def cena(banco, maq, chave):
    licenciar(chave, "processo")
    pid = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28"})
    molde = cadastros.salvar_molde({"codigo": "89-0001", "descricao": "Tampa", "cavidades": 1})
    temp = processo.salvar_parametro({"codigo": "temp_bico", "nome": "Temperatura do bico", "unidade": "°C",
                                      "origem": "variavel", "variavel": "temp_bico"})
    pressao = processo.salvar_parametro({"codigo": "pressao", "nome": "Pressão de recalque", "unidade": "bar",
                                         "origem": "manual"})
    oid = ordens.criar({"produto_id": pid, "molde_id": molde, "quantidade": 1000}, "ana")
    ordens.iniciar(oid, "ana", maquina_id=maq["id"], inicio_ms=t(8))
    with banco.get_conn() as c:
        c.execute("INSERT INTO webhooks (nome, url, eventos, criado_ms) VALUES ('erp', 'http://erp/h', "
                  "'processo.fora_da_faixa,processo.normalizado', 0)")
    return {"pid": pid, "molde": molde, "temp": temp, "pressao": pressao, "oid": oid, "maq": maq}


def _eventos(banco):
    return [(e["evento"], json.loads(e["payload"])["dados"]) for e in
            todas(banco, "SELECT evento, payload FROM webhook_entregas ORDER BY id")]


def test_receita_mais_especifica_e_revisoes(banco, cena):
    so_produto = processo.salvar_receita({"produto_id": cena["pid"], "itens": [
        {"parametro_id": cena["temp"], "nominal": 220, "minimo": 210, "maximo": 230}]}, "ana")
    so_molde = processo.salvar_receita({"molde_codigo": "89-0001", "itens": [
        {"parametro": "temp_bico", "minimo": 200, "maximo": 240}]}, "ana")
    with banco.get_conn() as c:
        assert processo.receita_para(c, cena["pid"], cena["molde"])["id"] == so_molde     # molde > produto
        assert processo.receita_para(c, cena["pid"], None)["id"] == so_produto
        exata = processo.salvar_receita({"produto_id": cena["pid"], "molde_id": cena["molde"], "itens": [
            {"parametro_id": cena["temp"], "minimo": 215, "maximo": 225}]}, "ana")
        assert processo.receita_para(c, cena["pid"], cena["molde"])["id"] == exata         # produto + molde vence

    # mesma chave = mesma receita; itens iguais não abrem revisão, itens novos abrem
    assert processo.salvar_receita({"produto_id": cena["pid"], "molde_id": cena["molde"], "itens": [
        {"parametro_id": cena["temp"], "minimo": 215, "maximo": 225}]}, "bia") == exata
    assert processo.obter_receita(exata)["revisao"] == 1
    processo.salvar_receita({"id": exata, "produto_id": cena["pid"], "molde_id": cena["molde"], "motivo": "molde novo",
                             "itens": [{"parametro_id": cena["temp"], "minimo": 212, "maximo": 228},
                                       {"parametro_id": cena["pressao"], "nominal": 600, "minimo": 550, "maximo": 650}]},
                            "bia")
    r = processo.obter_receita(exata)
    assert r["revisao"] == 2 and [x["revisao"] for x in r["revisoes"]] == [2, 1]
    assert r["revisoes"][0]["motivo"] == "molde novo" and r["revisoes"][0]["usuario"] == "bia"
    assert len(r["revisoes"][1]["itens"]) == 1 and {i["codigo"] for i in r["itens"]} == {"temp_bico", "pressao"}

    for itens, erro in (([], "ao menos um"), ([{"parametro_id": cena["temp"]}], "mínimo e/ou o máximo"),
                        ([{"parametro_id": cena["temp"], "minimo": 9, "maximo": 1}], "maior que o máximo"),
                        ([{"parametro_id": cena["temp"], "nominal": 50, "minimo": 1, "maximo": 9}], "fora da própria"),
                        ([{"parametro_id": cena["temp"], "minimo": 1}, {"parametro": "temp_bico", "maximo": 3}], "duas vezes")):
        with pytest.raises(ValueError, match=erro):
            processo.salvar_receita({"produto_id": cena["pid"], "itens": itens})
    with pytest.raises(ValueError, match="produto, o molde"):
        processo.salvar_receita({"itens": [{"parametro_id": cena["temp"], "minimo": 1}]})


def test_parametros_validacao(banco, cena):
    with pytest.raises(ValueError, match="já é usada pela coleta"):
        processo.salvar_parametro({"codigo": "x", "nome": "X", "origem": "variavel", "variavel": "injecao_hora"})
    with pytest.raises(ValueError, match="Já existe o parâmetro de tempo de ciclo"):
        processo.salvar_parametro({"codigo": "c2", "nome": "C2", "origem": "ciclo"})
    with pytest.raises(ValueError, match="não pode ser excluído"):
        processo.excluir_parametro(_ciclo_id())
    processo.salvar_parametro({"id": _ciclo_id(), "codigo": "outro", "nome": "Ciclo total", "origem": "manual"})
    ciclo = next(p for p in processo.listar_parametros() if p["id"] == _ciclo_id())
    assert (ciclo["codigo"], ciclo["origem"], ciclo["nome"]) == ("ciclo", "ciclo", "Ciclo total")
    # o coletor só busca as variáveis com o módulo liberado
    assert processo.papeis_de_coleta() == {f"proc:{cena['temp']}": "temp_bico"}
    assert Opcoes.da_config().variaveis[f"proc:{cena['temp']}"] == "temp_bico"


def test_leituras_automaticas_alerta_e_webhook(banco, cena):
    maq = cena["maq"]
    processo.salvar_receita({"produto_id": cena["pid"], "molde_id": cena["molde"], "itens": [
        {"parametro_id": cena["temp"], "nominal": 220, "minimo": 210, "maximo": 230},
        {"parametro_id": _ciclo_id(), "nominal": 30, "minimo": 28, "maximo": 33}]}, "ana")
    op = Opcoes(processo=True)
    papel = f"proc:{cena['temp']}"
    # ciclos de 30 s das 9:00 às 9:10 e de 40 s das 9:10 às 9:20 (cada leitura = 1 ciclo)
    ciclos = [P(t(9, 0, s), 30_000, MOLDE) for s in range(0, 600, 30)] + \
             [P(t(9, 10, s), 40_000, MOLDE) for s in range(0, 600, 40)]
    ingerir(banco, maq, agora=t(9, 25), opcoes=op, ciclo=ciclos,
            **{papel: [P(t(9, 0), 221), P(t(9, 5), 236), P(t(9, 8), 238), P(t(9, 12), 224)]})
    lt = todas(banco, "SELECT parametro_id, ts_ms, valor, fora, ordem_id, revisao, minimo FROM processo_leituras "
                      "ORDER BY parametro_id, ts_ms")
    temps = [(x["valor"], x["fora"]) for x in lt if x["parametro_id"] == cena["temp"]]
    assert temps == [(221, 0), (236, 1), (238, 1), (224, 0)]
    assert all(x["ordem_id"] == cena["oid"] and x["revisao"] == 1 for x in lt)
    janelas = [(x["ts_ms"], x["valor"], x["fora"]) for x in lt if x["parametro_id"] == _ciclo_id()]
    assert janelas == [(t(9, 10), 30.0, 0), (t(9, 20), 40.0, 1)]
    # um evento por mudança (não um por leitura)
    ev = _eventos(banco)
    assert [(e, d["parametro"], d["valor"]) for e, d in ev] == [
        ("processo.fora_da_faixa", "temp_bico", 236), ("processo.normalizado", "temp_bico", 224),
        ("processo.fora_da_faixa", "ciclo", 40.0)]
    assert ev[0][1]["ordem"] == ordens.obter(cena["oid"])["numero"] and ev[0][1]["maximo"] == 230

    # reprocessar a mesma janela não duplica nada
    ingerir(banco, maq, agora=t(9, 26), opcoes=op, ciclo=ciclos, **{papel: [P(t(9, 12), 224)]})
    assert um(banco, "SELECT COUNT(*) FROM processo_leituras") == len(lt) and len(_eventos(banco)) == 3

    # sem o módulo (Opcoes padrão) nada é gravado
    ingerir(banco, maq, agora=t(9, 40), ciclo=[P(t(9, 30), 30_000, MOLDE)], **{papel: [P(t(9, 30), 300)]})
    assert um(banco, "SELECT COUNT(*) FROM processo_leituras") == len(lt)

    s = processo.situacao(agora=t(9, 21))
    (m,) = s["maquinas"]
    assert m["receita"]["por"] == "produto e molde" and m["molde"]["codigo"] == "89-0001"
    por = {x["codigo"]: x for x in m["parametros"]}
    assert (por["temp_bico"]["valor"], por["temp_bico"]["situacao"]) == (224, "ok")
    assert (por["ciclo"]["valor"], por["ciclo"]["situacao"]) == (40.0, "fora")
    assert [a["codigo"] for a in s["alertas"]] == ["ciclo"]
    # leitura velha não vale como "agora"
    assert {x["situacao"] for x in processo.situacao(agora=t(11))["maquinas"][0]["parametros"]} == {"sem_leitura"}

    rel = processo.relatorio(t(0), t(23))
    assert rel["geral"]["fora"] == 3 and rel["geral"]["maquinas_com_desvio"] == 1
    assert len(rel["desvios"]) == 3 and "temp_bico" in processo.csv_leituras(t(0), t(23))


def test_leitura_manual_e_receita_nova_nao_muda_historico(banco, cena):
    maq = cena["maq"]
    processo.salvar_receita({"molde_id": cena["molde"], "itens": [
        {"parametro_id": cena["pressao"], "nominal": 600, "minimo": 550, "maximo": 650}]}, "ana")
    r = processo.registrar_manual({"maquina_id": maq["id"], "parametro_id": cena["pressao"], "valor": "680,5",
                                   "observacao": "após troca de material"}, "joao")
    assert (r["fora"], r["maximo"], r["valor"]) == (1, 650, 680.5)
    s = processo.situacao()
    assert s["alertas"][0]["usuario"] == "joao" and s["alertas"][0]["situacao"] == "fora"
    assert [e for e, _ in _eventos(banco)] == ["processo.fora_da_faixa"]
    # faixa alargada depois: a leitura antiga guarda a faixa da época
    processo.salvar_receita({"molde_id": cena["molde"], "itens": [
        {"parametro_id": cena["pressao"], "minimo": 550, "maximo": 700}]}, "ana")
    assert um(banco, "SELECT maximo FROM processo_leituras") == 650
    assert processo.situacao()["alertas"] == []
    with pytest.raises(ValueError, match="não é lançado à mão"):
        processo.registrar_manual({"maquina_id": maq["id"], "parametro_id": _ciclo_id(), "valor": 30}, "joao")
    with pytest.raises(ValueError, match="já tem leituras"):
        processo.excluir_parametro(cena["pressao"])
    lid = um(banco, "SELECT id FROM processo_leituras")
    processo.excluir_leitura(lid)
    assert um(banco, "SELECT COUNT(*) FROM processo_leituras") == 0


def test_telas_permissoes_e_api(banco, cena, cliente, chave):
    gest = como(cliente, "gest")
    html = gest.get("/mes").text
    assert 'data-aba="processo"' in html
    rid = gest.post("/api/mes/processo/receitas", json={"produto_id": cena["pid"], "itens": [
        {"parametro_id": cena["pressao"], "minimo": 550, "maximo": 650}]}).json()["id"]
    assert gest.get(f"/api/mes/processo/receitas/{rid}").json()["revisao"] == 1
    assert gest.get("/api/mes/processo/opcoes").json()["moldes"][0]["codigo"] == "89-0001"

    oper = como(cliente, "oper")
    assert oper.get("/api/mes/processo/situacao").status_code == 200
    assert oper.post("/api/mes/processo/receitas", json={"produto_id": cena["pid"], "itens": []}).status_code == 403
    r = oper.post("/api/mes/processo/leituras", json={"maquina_id": cena["maq"]["id"], "parametro_id": cena["pressao"],
                                                       "valor": 700})
    assert r.status_code == 200 and r.json()["fora"] == 1
    assert oper.get("/api/mes/processo/relatorio?periodo=hoje").json()["geral"]["fora"] == 1
    assert "Lançou leitura de processo" in como(cliente, "gest").get("/admin/auditoria.csv").text
    oper = como(cliente, "oper")

    rw = {"X-API-Key": integracao.criar_chave("sup", "rw")["chave"]}
    r = cliente.post("/api/v1/processo/leituras", headers=rw, json=[
        {"maquina": "inj01", "parametro": "pressao", "valor": 600}, {"maquina": "inj01", "parametro": "nada", "valor": 1}])
    assert r.json()["erros"] == 1 and r.json()["itens"][0]["fora"] == 0
    assert cliente.post("/api/v1/processo/receitas", headers=rw, json={"molde_codigo": "89-0001", "itens": [
        {"parametro": "temp_bico", "minimo": 200, "maximo": 240}]}).status_code == 200
    assert len(cliente.get("/api/v1/processo/receitas", headers=rw).json()) == 2

    licenciar(chave)                                          # licença sem o módulo
    assert gest.get("/api/mes/processo/situacao").status_code == 403
    assert 'data-aba="processo"' not in como(cliente, "gest").get("/mes").text
