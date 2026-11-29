"""Controle estatístico: características medidas, medições (na inspeção da OP e
avulsas), cartas X̄-R e I-AM, sinais, capacidade, limites fixados, alertas,
webhook, rastreabilidade do lote, telas e API."""
import json
import math

import pytest

from apoio import t, todas, um
from app.mes import cadastros, estatistica, integracao, ordens, processo, qualidade, rastreabilidade
from app.mes.db import agora_ms
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)


def _sub(*valores):
    return {"id": None, "n": len(valores), "valores": list(valores), "media": sum(valores) / len(valores),
            "amplitude": max(valores) - min(valores)}


def test_limites_da_carta_xr_com_subgrupo_variavel():
    car = {"subgrupo": 2, "lie": 0.0, "lse": 6.0}
    pts = [_sub(1, 3), _sub(2, 2), _sub(3, 5), _sub(2, 3, 4)]
    av = estatistica.avaliar(car, pts)
    sigma = (2 / 1.128 + 0 + 2 / 1.128 + 2 / 1.693) / 4
    centro = (2 * 2 + 2 * 2 + 4 * 2 + 3 * 3) / 9
    assert av["modo"] == "xr" and math.isclose(av["limites"]["sigma"], sigma)
    assert math.isclose(av["limites"]["centro"], centro) and av["limites"]["n"] == 2
    p2, p3 = av["pontos"][0], av["pontos"][3]
    assert math.isclose(p2["lsc"], centro + 3 * sigma / math.sqrt(2))
    assert math.isclose(p3["lsc"], centro + 3 * sigma / math.sqrt(3))                 # limite do próprio n
    assert math.isclose(p3["lsc_r"], 2.574 * 1.693 * sigma) and p3["lic_r"] == 0
    cap = av["capacidade"]
    assert math.isclose(cap["cp"], round(6 / (6 * sigma), 2)) and cap["preliminar"] and cap["valores"] == 9
    assert pts[0].get("regras") is None                                                 # não altera a entrada


def test_sinais_na_carta_de_individuais_com_limites_fixados():
    car = {"subgrupo": 1, "lie": 8.0, "lse": 12.0}
    serie = [10.1] * 7 + [10.0, 9.5, 9.6, 9.7, 9.8, 9.9, 10.0, 9.9, 11.1, 10.0, 11.2, 11.7, 12.3]
    av = estatistica.avaliar(car, [_sub(v) for v in serie], {"media": 10.0, "sigma": 0.5})
    regras = [set(p["regras"]) for p in av["pontos"]]
    esperado = {6: {"R2"}, 13: {"R3"}, 17: {"R4"}, 18: {"R1", "R4"}, 19: {"R1", "R4", "E"}}
    assert regras == [esperado.get(i, set()) for i in range(len(serie))]
    assert av["limites"]["fonte"] == "fixados" and math.isclose(av["limites"]["lsc"], 11.5)
    assert math.isclose(av["pontos"][1]["lsc_r"], 3.267 * 1.128 * 0.5) and av["pontos"][0]["r"] is None
    # sem referência: limites do próprio período; sem variação nenhuma, avisa
    sem = estatistica.avaliar(car, [_sub(10.0) for _ in range(5)])
    assert sem["limites"]["sigma"] is None and "2 pontos" not in (sem["aviso"] or "x") and sem["aviso"]


@pytest.fixture()
def cena(banco, maq, chave):
    licenciar(chave, "qualidade", "estatistica")
    pid = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28"})
    outro = cadastros.salvar_produto({"codigo": "PT-10", "descricao": "Pote 10"})
    oid = ordens.criar({"produto_id": pid, "quantidade": 1000}, "ana")
    ordens.iniciar(oid, "ana", maquina_id=maq["id"], inicio_ms=t(8))
    with banco.get_conn() as c:
        lote = c.execute("INSERT INTO lotes (codigo, ordem_id, maquina_id, dia, inicio_ms, fim_ms, criado_ms) "
                         "VALUES ('L-0001', ?, ?, '2026-11-03', ?, ?, 0)", (oid, maq["id"], t(8), t(9))).lastrowid
        c.execute("INSERT INTO webhooks (nome, url, eventos, criado_ms) VALUES ('erp', 'http://erp/h', "
                  "'medicao.fora_de_controle', 0)")
    peso = estatistica.salvar_caracteristica({"produto_id": pid, "nome": "Peso", "unidade": "g", "nominal": 10,
                                              "lie": "9,5", "lse": "10,5", "subgrupo": 3})
    return {"pid": pid, "outro": outro, "oid": oid, "maq": maq, "lote": lote, "peso": peso}


def _eventos(banco):
    return [json.loads(e["payload"])["dados"] for e in
            todas(banco, "SELECT payload FROM webhook_entregas WHERE evento = 'medicao.fora_de_controle' ORDER BY id")]


def test_cadastro_da_caracteristica(banco, cena):
    for dados, erro in (({"lie": 2, "lse": 1}, "menor que o LSE"), ({}, "ao menos um limite"),
                        ({"lie": 1, "lse": 2, "nominal": 3}, "dentro da especificação"),
                        ({"lie": 1, "subgrupo": 11}, "máximo é 10")):
        with pytest.raises(ValueError, match=erro):
            estatistica.salvar_caracteristica({"produto_id": cena["pid"], "nome": "Altura", **dados})
    # mesma chave produto + nome = atualiza (a API pode reenviar)
    assert estatistica.salvar_caracteristica({"produto_codigo": "tp-28", "nome": "peso", "lie": 9, "lse": 11,
                                              "subgrupo": 3}) == cena["peso"]
    alt = estatistica.salvar_caracteristica({"produto_id": cena["pid"], "nome": "Altura", "lse": 30})
    with pytest.raises(ValueError, match="já tem a característica"):
        estatistica.salvar_caracteristica({"id": alt, "produto_id": cena["pid"], "nome": "Peso", "lse": 1})
    estatistica.fixar_limites(cena["peso"], {"media": 10, "sigma": "0,1"}, "bia")
    peso = next(k for k in estatistica.listar_caracteristicas(cena["pid"]) if k["id"] == cena["peso"])
    assert peso["limites"][0]["usuario"] == "bia" and peso["limites"][0]["maquina"] is None
    estatistica.salvar_caracteristica({"id": cena["peso"], "produto_id": cena["pid"], "nome": "Peso", "lie": 9,
                                       "lse": 11, "subgrupo": 1})            # trocou o tipo de carta
    assert um(banco, "SELECT COUNT(*) FROM limites_controle") == 0
    estatistica.excluir_caracteristica(alt)
    estatistica.registrar_medicao({"caracteristica_id": cena["peso"], "valores": [10], "maquina_id": cena["maq"]["id"]})
    with pytest.raises(ValueError, match="desative"):
        estatistica.excluir_caracteristica(cena["peso"])


def test_inspecao_com_medidas_lote_e_webhook(banco, cena):
    base = {"ordem_id": cena["oid"], "amostra": 3}
    medidas = [{"caracteristica_id": cena["peso"], "valores": ["10,0", "10,6", ""]}]
    with pytest.raises(ValueError, match="1 peça\\(s\\) com medida fora"):
        qualidade.registrar_com_medidas({**base, "medicoes": medidas}, "ana")
    assert um(banco, "SELECT COUNT(*) FROM inspecoes") == 0                    # nada gravado pela metade
    with pytest.raises(ValueError, match="peça 4"):
        qualidade.registrar_com_medidas({**base, "reprovadas": 1, "observacao": "x",
                                         "medicoes": [{"caracteristica_id": cena["peso"], "valores": [10, 10, 10, 10]}]})
    alheia = estatistica.salvar_caracteristica({"produto_id": cena["outro"], "nome": "Peso", "lie": 1, "lse": 2})
    with pytest.raises(ValueError, match="não é do produto"):
        qualidade.registrar_com_medidas({**base, "medicoes": [{"caracteristica_id": alheia, "valores": [1.5]}]})

    r = qualidade.registrar_com_medidas({**base, "reprovadas": 1, "observacao": "peso alto", "medicoes": medidas}, "ana")
    m = r["medicoes"][0]
    assert (m["n"], m["fora_espec"], m["regras"]) == (2, 1, ["E"]) and math.isclose(m["media"], 10.3)
    linha = todas(banco, "SELECT * FROM medicoes")[0]
    assert (linha["inspecao_id"], linha["ordem_id"], linha["lote_id"]) == (r["id"], cena["oid"], cena["lote"])
    assert json.loads(linha["valores"]) == [10.0, 10.6] and linha["usuario"] == "ana"
    ev = _eventos(banco)
    assert len(ev) == 1 and ev[0]["lote"] == "L-0001" and ev[0]["produto"] == "TP-28" and ev[0]["regras"] == ["E"]
    g = rastreabilidade.genealogia("L-0001")
    assert [x["caracteristica"] for x in g["medicoes"]] == ["Peso"] and g["medicoes"][0]["valores"] == [10.0, 10.6]
    # inspeção sem medidas segue igual; com a grade vazia também
    assert qualidade.registrar({**base, "medicoes": [{"caracteristica_id": cena["peso"], "valores": ["", None]}]})
    assert um(banco, "SELECT COUNT(*) FROM medicoes") == 1


def test_medicao_avulsa_limites_fixados_e_alerta(banco, cena):
    maq = cena["maq"]
    with pytest.raises(ValueError, match="Informe a máquina ou a OP"):
        estatistica.registrar_medicao({"caracteristica_id": cena["peso"], "valores": [10]})
    with pytest.raises(ValueError, match="intervalo aceito"):
        estatistica.registrar_medicao({"caracteristica_id": cena["peso"], "valores": [10], "maquina_id": maq["id"],
                                       "ts_ms": agora_ms() + 3_600_000})
    alheia = estatistica.salvar_caracteristica({"produto_id": cena["outro"], "nome": "Peso", "lie": 1, "lse": 2})
    with pytest.raises(ValueError, match="produz outro produto"):
        estatistica.registrar_medicao({"caracteristica_id": alheia, "valores": [1.5], "maquina": maq["codigo"]})

    agora = agora_ms()
    padrao = [(9.9, 10.0, 10.1), (10.0, 10.1, 10.2), (9.8, 9.9, 10.0), (10.0, 10.0, 10.1)]
    for i in range(12):
        r = estatistica.registrar_medicao({"produto_codigo": "TP-28", "caracteristica": "peso",
                                           "valores": "; ".join(str(v).replace(".", ",") for v in padrao[i % 4]),
                                           "ordem": ordens.obter(cena["oid"])["numero"],
                                           "ts_ms": agora - (20 - i) * 60_000}, "joao")
        assert r["regras"] == []
    assert estatistica.alertas() == []
    with pytest.raises(ValueError, match="ao menos 10 subgrupos"):
        estatistica.fixar_limites(cena["peso"], {"ini_ms": agora - 10 * 60_000, "fim_ms": agora + 60_000})
    ref = estatistica.fixar_limites(cena["peso"], {"ini_ms": 0, "fim_ms": agora + 60_000, "maquina_id": maq["id"]}, "bia")
    assert ref["subgrupos"] == 12 and ref["excluidos"] == 0 and 9.9 < ref["media"] < 10.1
    lim = estatistica.listar_caracteristicas(cena["pid"])[0]["limites"]
    assert [(x["maquina"], x["usuario"]) for x in lim] == [(maq["nome"], "bia")] and math.isclose(lim[0]["sigma"], ref["sigma"])
    # a referência da máquina vale para ela; a carta de todas as máquinas só usa a geral
    assert estatistica.carta(cena["peso"], 0, agora + 60_000, maq["id"])["limites"]["fonte"] == "fixados"
    assert estatistica.carta(cena["peso"], 0, agora + 60_000)["limites"]["fonte"] == "periodo"
    estatistica.fixar_limites(cena["peso"], {"media": 50, "sigma": 1})                    # geral, bem diferente
    assert math.isclose(estatistica.carta(cena["peso"], 0, agora + 60_000, maq["id"])["limites"]["centro"], ref["media"])
    assert estatistica.carta(cena["peso"], 0, agora + 60_000)["limites"]["centro"] == 50
    estatistica.liberar_limites(cena["peso"])                                              # tira só a geral
    with pytest.raises(LookupError):
        estatistica.liberar_limites(cena["peso"])

    r = estatistica.registrar_medicao({"caracteristica_id": cena["peso"], "valores": [10.4, 10.45, 10.5],
                                       "maquina_id": maq["id"]}, "joao")
    assert r["regras"] == ["R1"] and r["fora_espec"] == 0                      # dentro da especificação, fora de controle
    al = estatistica.alertas()
    assert len(al) == 1 and al[0]["regras"] == ["R1"] and al[0]["lote"] == "L-0001"
    assert _eventos(banco)[-1]["sinais"] == ["Ponto além do limite de controle"]
    c = estatistica.carta(cena["peso"], 0, agora_ms() + 60_000, maq["id"])
    assert c["subgrupos"] == 13 and c["com_sinal"] == 1 and c["limites"]["ref_maquina"] == maq["nome"]
    rs = estatistica.resumo(0, agora_ms() + 60_000)
    assert rs["linhas"][0]["ultimo_sinal"] == ["R1"] and rs["geral"]["com_sinal"] == 1 and rs["linhas"][0]["fixado"]
    assert "10,4 | 10,45 | 10,5" in estatistica.csv_medicoes(0, agora_ms() + 60_000)
    estatistica.liberar_limites(cena["peso"], maq["id"])
    assert estatistica.carta(cena["peso"], 0, agora_ms() + 60_000, maq["id"])["limites"]["fonte"] == "periodo"
    estatistica.excluir_medicao(r["id"])
    assert estatistica.alertas() == []


def test_carta_de_parametro_de_processo(banco, cena, chave):
    licenciar(chave, "qualidade", "estatistica", "processo")
    pres = processo.salvar_parametro({"codigo": "pressao", "nome": "Pressão", "unidade": "bar", "origem": "manual"})
    processo.salvar_receita({"produto_id": cena["pid"], "itens": [{"parametro_id": pres, "minimo": 550, "maximo": 650}]})
    agora = agora_ms()
    serie = [600, 601, 599, 600, 601, 599, 600, 640]
    for i, v in enumerate(serie):
        processo.registrar_manual({"maquina_id": cena["maq"]["id"], "parametro_id": pres, "valor": v,
                                   "ts_ms": agora - (len(serie) - i) * 60_000}, "joao")
    c = estatistica.carta_processo(cena["maq"]["id"], pres, 0, agora + 60_000)
    assert c["modo"] == "imr" and c["subgrupos"] == 8
    assert (c["caracteristica"]["lie"], c["caracteristica"]["lse"]) == (550, 650)
    assert "R1" in c["pontos"][-1]["regras"]


def test_telas_permissoes_e_api(banco, cena, cliente, chave):
    gest = como(cliente, "gest")
    html = gest.get("/mes").text
    assert 'data-aba="estatistica"' in html and "Controle estatístico" in html and "CEP" not in html
    assert 'id="insp-medidas"' in html

    oper = como(cliente, "oper")
    assert oper.post("/api/mes/estatistica/caracteristicas", json={"produto_id": cena["pid"], "nome": "Altura",
                                                                    "lse": 30}).status_code == 403
    r = oper.post("/api/mes/estatistica/medicoes", json={"caracteristica_id": cena["peso"], "valores": [10.0, 10.2],
                                                          "maquina_id": cena["maq"]["id"]})
    assert r.status_code == 200 and r.json()["n"] == 2
    d = oper.get(f"/api/mes/qualidade/inspecoes?ordem_id={cena['oid']}").json()
    assert [k["nome"] for k in d["caracteristicas"]] == ["Peso"]
    r = oper.post("/api/mes/qualidade/inspecoes", json={"ordem_id": cena["oid"], "amostra": 3, "medicoes": [
        {"caracteristica_id": cena["peso"], "valores": [10.1, 10.0, 9.9]}]})
    assert r.status_code == 200 and r.json()["medicoes"][0]["n"] == 3
    assert oper.get(f"/api/mes/qualidade/inspecoes?ordem_id={cena['oid']}").json()["inspecoes"][0]["medicoes"][0]["n"] == 3
    assert oper.get("/api/mes/estatistica/resumo?periodo=hoje").json()["geral"]["subgrupos"] == 2
    assert oper.get(f"/api/mes/estatistica/carta?caracteristica_id={cena['peso']}&periodo=hoje").json()["subgrupos"] == 2

    supe = como(cliente, "supe")
    assert supe.post("/api/mes/estatistica/caracteristicas", json={"produto_id": cena["pid"], "nome": "Altura",
                                                                    "lse": 30}).status_code == 200
    assert supe.post(f"/api/mes/estatistica/caracteristicas/{cena['peso']}/fixar",
                     json={"media": "10", "sigma": "0,08"}).json()["sigma"] == 0.08
    assert "pecas_fora_espec" in supe.get("/api/mes/estatistica/medicoes.csv?periodo=hoje").text
    assert supe.get("/api/mes/estatistica/carta-processo?maquina_id=1&parametro_id=1").status_code == 403
    texto = como(cliente, "gest").get("/admin/auditoria.csv").text
    assert "Salvou característica medida" in texto and "Fixou os limites de controle" in texto

    rw = {"X-API-Key": integracao.criar_chave("lab", "rw")["chave"]}
    r = cliente.post("/api/v1/estatistica/caracteristicas", headers=rw, json=[
        {"produto_codigo": "TP-28", "nome": "Diâmetro", "unidade": "mm", "lie": 27.9, "lse": 28.1, "subgrupo": 5},
        {"produto_codigo": "XX", "nome": "Nada", "lse": 1}])
    assert r.json()["erros"] == 1
    r = cliente.post("/api/v1/estatistica/medicoes", headers=rw, json={
        "produto_codigo": "TP-28", "caracteristica": "Diâmetro", "valores": [28.0, 28.02, 27.99], "maquina": "inj01"})
    assert r.status_code == 200 and r.json()["itens"][0]["n"] == 3
    c = cliente.get("/api/v1/estatistica/carta?produto=TP-28&caracteristica=diâmetro&periodo=hoje", headers=rw).json()
    assert c["subgrupos"] == 1 and c["modo"] == "xr"
    assert cliente.get("/api/v1/estatistica/resumo?periodo=hoje", headers=rw).json()["geral"]["fluxos"] == 2
    assert len(cliente.get("/api/v1/estatistica/caracteristicas?produto=TP-28", headers=rw).json()) == 3

    licenciar(chave, "qualidade")                                         # licença sem o módulo
    gest = como(cliente, "gest")
    assert gest.get("/api/mes/estatistica/resumo").status_code == 403
    assert gest.get("/api/mes/estatistica/alertas").json() == []
    assert 'data-aba="estatistica"' not in gest.get("/mes").text
    assert gest.get(f"/api/mes/qualidade/inspecoes?ordem_id={cena['oid']}").json()["caracteristicas"] == []
    r = gest.post("/api/mes/qualidade/inspecoes", json={"ordem_id": cena["oid"], "amostra": 1, "medicoes": [
        {"caracteristica_id": cena["peso"], "valores": [10]}]})
    assert r.status_code == 400 and "não está liberado" in r.json()["detail"]
