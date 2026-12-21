"""Quantidade com unidade (Fase 1 da extrusão): produto em kg de ponta a ponta, peças
e kg nunca somados, e o ritmo nominal numa função só, com as mesmas contas de antes."""
import random

import pytest

from app.mes import (apontamentos, cadastros, custos, estoque, expedicao, ficha, integracao, lotes, operadores,
                     ordens, parceiros, pcp, pedidos, previsao, producao, rastreabilidade, ritmo, tempo, unidades)
from app.mes.db import agora_ms
from test_fase1 import chave, cliente, como  # noqa: F401 (fixtures)

MIN = 60_000
HORA = 3_600_000


def _lote(banco, maquina_id, oid, qtd, ts, codigo):
    """Lote com `qtd` (peças ou kg) contada no instante `ts` — como a ingestão da Fase 2 fará com o kg."""
    dia = tempo.ms_para_dt(ts).date().isoformat()
    with banco.get_conn() as c:
        lid = c.execute("INSERT INTO lotes (codigo, ordem_id, maquina_id, dia, inicio_ms, fim_ms, criado_ms) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)", (codigo, oid, maquina_id, dia, ts - 30 * MIN, ts, ts)).lastrowid
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, ordem_id, lote_id) VALUES (?, ?, ?, ?, ?, ?)",
                  (maquina_id, ts, ts - 30 * MIN, qtd, oid, lid))
        lotes.recalcular_lotes(c, [lid])
        lotes.recalcular_ordens(c, [oid])
    return lid


def test_unidade_da_quantidade():
    assert (unidades.tipo("kg"), unidades.tipo("UN"), unidades.tipo(None)) == ("KG", "PC", "PC")
    assert unidades.quantidade("10,7", "PC") == 10                  # peça: como sempre (descarta a fração)
    assert unidades.quantidade("1250,5", "KG") == 1250.5
    assert unidades.quantidade(1.0004, "KG") == 1.0                 # kg: 3 casas
    with pytest.raises(ValueError, match="maior que zero"):
        unidades.quantidade("0,0001", "KG")
    with pytest.raises(ValueError, match="mínimo é 1"):
        unidades.quantidade("0,5", "PC")
    assert unidades.quantidade("", "KG", obrigatorio=False) is None
    assert (unidades.fmt(1234.5, "KG"), unidades.fmt(1234, "KG"), unidades.fmt(12340, "PC")) == \
        ("1.234,5 kg", "1.234 kg", "12.340 pç")
    assert unidades.totais({"KG": 3.5, "PC": 0}) == [{"unidade": "KG", "sigla": "kg", "quantidade": 3.5}]
    assert unidades.texto_totais(unidades.totais({"KG": 3420.5, "PC": 12340})) == "12.340 pç · 3.420,5 kg"
    assert unidades.texto_totais([]) == "0 pç"


def test_ritmo_nominal_igual_as_contas_de_antes():
    """As contas que estavam repetidas em previsão, PCP, custos e OEE, bit a bit."""
    rnd = random.Random(7)
    for _ in range(3000):
        ciclo = round(rnd.uniform(2, 120), rnd.choice([0, 1, 2, 3]))
        cav = rnd.choice([None, 0, 1, 2, 3, 4, 6, 8, 16, 32])
        q = rnd.choice([rnd.randint(1, 100_000), rnd.uniform(1, 1000)])
        assert ritmo.por_hora(ciclo, cav) == 3600 / ciclo * (cav or 1)
        assert ritmo.tempo_ideal_s(q, ciclo, cav or 1) == q / max(1, cav or 1) * ciclo
    assert ritmo.por_hora(None, 2) is None
    assert ritmo.por_hora(30, 2, "KG") is None                       # kg: sem vazão nominal até a Fase 2
    assert ritmo.por_hora(None, None, "KG", vazao_h=120.5) == 120.5
    assert ritmo.tempo_ideal_s(241, None, None, "KG", vazao_h=120.5) == 241 / 120.5 * 3600
    assert ritmo.tempo_ideal_s(241, None, None, "KG") is None
    assert (ritmo.falta("PC"), ritmo.falta("KG")) == ("ciclo padrão", "vazão nominal")
    assert (ritmo.arredondar_h(123.456), ritmo.arredondar_h(123.456, "KG"), ritmo.arredondar_h(None)) == \
        (123, 123.5, None)


@pytest.fixture()
def kg(banco, maq):
    """Tubo em kg (TB32, ficha 1,02 kg de PEAD por kg) com pedido de 1.250,5 kg; tampa em peças na inj02."""
    parceiros.salvar("clientes", {"codigo": "C1", "nome": "Cliente Um"})
    pead = cadastros.salvar_mp({"codigo": "PEAD", "descricao": "Polietileno", "unidade": "KG"})
    pid = cadastros.salvar_produto({"codigo": "TB32", "descricao": "Tubo PEAD 32 mm", "unidade": "kg"})
    ficha.salvar(pid, {"itens": [{"mp_id": pead, "quantidade": 1.02, "perda_pct": 0}]}, "ana")
    custos.salvar_parametros({"mps": [{"id": pead, "custo_unitario": 9.5}],
                              "maquinas": [{"id": maq["id"], "custo_hora": 80}]})
    ped = pedidos.salvar({"cliente": "C1", "data_pedido": "2026-12-01", "data_entrega": "2026-12-20",
                          "itens": [{"produto_id": pid, "quantidade": 1250.5}]})
    inj2 = cadastros.obter_maquina_por_codigo("inj02")
    tp = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28", "ciclo_padrao_s": 30, "cavidades": 2})
    return {"pid": pid, "ped": ped, "item": pedidos.obter(ped)["itens"][0], "inj1": maq, "inj2": inj2, "tp": tp}


def test_produto_em_kg_de_ponta_a_ponta(banco, kg, monkeypatch):
    monkeypatch.setattr(operadores.cadastros, "turnos_ativos", lambda: [])
    agora = agora_ms()
    inj1, inj2, item = kg["inj1"], kg["inj2"], kg["item"]

    # pedido → OP: a sugestão em kg não é arredondada para cima como a de peças
    assert (item["unidade"], item["sugestao_op"]) == ("KG", 1250.5)
    oid = pedidos.gerar_op(item["id"], {"maquina_id": inj1["id"]}, "ana")
    o = ordens.obter(oid)
    assert (o["quantidade"], o["unidade"], o["sigla"]) == (1250.5, "KG", "kg")

    # produção em kg (decimais) e refugo em kg
    ordens.iniciar(oid, "ana", inicio_ms=agora - 3 * HORA)
    _lote(banco, inj1["id"], oid, 100.125, agora - 2 * HORA, "TB32.L1")
    _lote(banco, inj1["id"], oid, 150.375, agora - 30 * MIN, "TB32.L2")
    apontamentos.apontar_refugo({"ordem_id": oid, "quantidade": "2,25", "ts": agora - 10 * MIN}, "ana", origem="api")
    with pytest.raises(ValueError, match="maior que zero"):
        apontamentos.apontar_refugo({"ordem_id": oid, "quantidade": "0,0001"}, "ana", origem="api")
    o = ordens.obter(oid)
    assert (o["qtd_produzida"], o["qtd_refugo"], o["qtd_boas"], o["restante"]) == (250.5, 2.25, 248.25, 1002.25)
    with banco.get_conn() as c:
        p = ordens.payload(c, oid)
    assert (p["unidade"], p["qtd_boas"]) == ("KG", 248.25)

    # lote: genealogia, etiqueta e apontamento para o ERP em kg
    g = rastreabilidade.genealogia("TB32.L2")
    assert (g["lote"]["unidade"], g["lote"]["boas"]) == ("KG", 148.125)
    assert rastreabilidade.etiqueta_pdf("TB32.L2", "http://x/").startswith(b"%PDF")
    linhas = {x["lote"]: x for x in integracao.apontamentos(agora - 4 * HORA, agora + MIN)}
    assert (linhas["TB32.L2"]["unidade"], linhas["TB32.L2"]["boas"]) == ("KG", 148.125)

    # previsão pelo ritmo real em kg/h; sem produção recente não há teórico (falta a vazão nominal)
    lista = ordens.listar(status="em_producao")
    with banco.get_conn() as c:
        previsao.prever(c, lista, agora)
    o = next(x for x in lista if x["id"] == oid)
    assert o["previsao_base"] == "real" and o["ritmo_h"] == 150.4 and o["previsao_ms"] > agora
    lista = ordens.listar(status="em_producao")
    with banco.get_conn() as c:
        previsao.prever(c, lista, agora + 5 * HORA)
    assert "previsao_ms" not in next(x for x in lista if x["id"] == oid)

    # PCP: a que roda segue o ritmo real; a da fila fica "sem vazão nominal"
    oid2 = ordens.criar({"produto_id": kg["pid"], "quantidade": "300,5", "maquina_id": inj1["id"]}, "ana")
    assert ordens.obter(oid2)["quantidade"] == 300.5
    plano = pcp.programar(agora)
    barras = {b["ordem_id"]: b for m in plano["maquinas"] for b in m["ops"]}
    assert barras[oid]["rodando"] and (barras[oid]["unidade"], barras[oid]["base"]) == ("KG", "real")
    assert barras[oid2]["aviso"] == "sem vazão nominal"
    assert (plano["resumo"]["sem_vazao"], plano["resumo"]["sem_ciclo"]) == (1, 0)

    # custos por kg: ficha × custo-padrão; hora-máquina espera a vazão nominal
    d = custos.da_ordem(oid, agora=agora)
    assert (d["unidade"], d["boas"], d["padrao_mp_peca"], d["ritmo_h"]) == ("KG", 248.25, 9.69, None)
    assert "vazão nominal" in d["faltando"]

    # peças ao lado: o refugo de peça continua inteiro
    op_pc = ordens.criar({"produto_id": kg["tp"], "quantidade": 1000, "maquina_id": inj2["id"]}, "ana")
    ordens.iniciar(op_pc, "ana", inicio_ms=agora - 3 * HORA)
    _lote(banco, inj2["id"], op_pc, 400, agora - HORA, "TP28.L1")
    apontamentos.apontar_refugo({"ordem_id": op_pc, "quantidade": "10,9", "ts": agora - 10 * MIN}, "ana", origem="api")
    assert ordens.obter(op_pc)["qtd_refugo"] == 10

    # OEE e totais: peças e kg separados, nunca somados
    r = producao.oee(agora - 3 * HORA, agora)
    m1 = next(m for m in r["maquinas"] if m["id"] == inj1["id"])
    m2 = next(m for m in r["maquinas"] if m["id"] == inj2["id"])
    assert (m1["unidade"], m1["kg"], m1["pecas"], m1["refugo"]) == ("KG", 250.5, 0, 2.25)
    assert m1["performance"] is None and m1["sem_ritmo_nominal"] and m1["qualidade"] == 248.25 / 250.5
    assert (m2["unidade"], m2["pecas"], m2["kg"], m2["refugo"], m2["sem_ritmo_nominal"]) == ("PC", 400, 0, 10, False)
    geral = r["geral"]
    assert (geral["pecas"], geral["kg"], geral["refugo"], geral["refugo_kg"]) == (400, 250.5, 10, 2.25)
    assert [(t["unidade"], t["quantidade"]) for t in geral["totais"]] == [("PC", 400), ("KG", 250.5)]
    assert geral["maquinas_com_producao"] == 2
    assert min(m1["qualidade"], m2["qualidade"]) < geral["qualidade"] < max(m1["qualidade"], m2["qualidade"])
    # a máquina sem vazão nominal fica fora da performance da fábrica (não conta como 0%)
    so_pc = producao.oee(agora - 3 * HORA, agora, inj2["id"])["geral"]
    assert geral["performance"] == pytest.approx(so_pc["performance"]) and geral["performance"] > 0
    pm = {m["id"]: m for m in producao.producao_por_maquina(agora - 3 * HORA, agora)}
    assert (pm[inj1["id"]]["pecas"], pm[inj1["id"]]["kg"], pm[inj2["id"]]["pecas"], pm[inj2["id"]]["kg"]) == \
        (0, 250.5, 400, 0)
    ph = producao.producao_por_hora(agora - 3 * HORA, agora)
    assert (sum(h["pecas"] for h in ph), round(sum(h["kg"] for h in ph), 3)) == (400, 250.5)
    estado = {m["id"]: m for m in producao.estado_maquinas()}
    assert (estado[inj1["id"]]["op"]["unidade"], estado[inj1["id"]]["op"]["boas"]) == ("KG", 248.25)

    # produção por operador: kg à parte das peças (e fora do desempenho até a vazão nominal)
    with banco.get_conn() as c:
        for m in (inj1, inj2):
            c.execute("INSERT INTO sinais (maquina_id, variavel, ts_ms, codigo) VALUES (?, 'funcionario', ?, '101')",
                      (m["id"], agora - 3 * HORA))
    rel = operadores.relatorio(agora - 4 * HORA, agora)
    o101 = next(x for x in rel["operadores"] if x["codigo"] == "101")
    assert (o101["pecas"], o101["refugo"], o101["kg"], o101["refugo_kg"], o101["boas_kg"]) == (400, 10, 250.5, 2.25, 248.25)
    assert (rel["geral"]["pecas_total"], rel["geral"]["kg_total"]) == (400, 250.5)
    # o posto só em kg não dilui peças/h nem o desempenho do operador
    so_inj2 = next(x for x in operadores.relatorio(agora - 4 * HORA, agora, inj2["id"])["operadores"]
                   if x["codigo"] == "101")
    assert o101["desempenho"] is not None and o101["desempenho"] == pytest.approx(so_inj2["desempenho"])
    assert o101["pecas_hora"] == so_inj2["pecas_hora"]
    csv = operadores.csv_relatorio(rel)
    assert csv.splitlines()[0].endswith(";kg;refugo_kg") and csv.splitlines()[1].endswith(";250,5;2,25")

    # estoque em kg (boas) e baixa da MP pela ficha
    estoque.sincronizar([oid], agora=agora)
    with banco.get_conn() as c:
        assert estoque.saldo(c, "produto", kg["pid"]) == 248.25

    # expedição: kg por volume, totais por unidade e impressos
    rid = expedicao.salvar({"cliente": "C1", "itens": [{"pedido_item_id": item["id"], "quantidade": "200,5",
                                                        "pecas_por_volume": "50,25"}]}, "exp")
    rom = expedicao.obter(rid)
    assert (rom["itens"][0]["quantidade"], rom["itens"][0]["volumes"], rom["peso_kg"]) == (200.5, 4, 200.5)
    assert rom["totais"] == [{"unidade": "KG", "sigla": "kg", "quantidade": 200.5}]
    assert expedicao.romaneio_pdf(rid).startswith(b"%PDF") and expedicao.etiquetas_pdf(rid).startswith(b"%PDF")


def test_unidade_travada_e_regras(banco, kg):
    agora = agora_ms()
    oid = ordens.criar({"produto_id": kg["pid"], "quantidade": 10}, "ana")
    with pytest.raises(ValueError, match="unidade não pode mudar"):
        cadastros.salvar_produto({"codigo": "TB32", "descricao": "Tubo PEAD 32 mm", "unidade": "PC"}, kg["pid"])
    cadastros.salvar_produto({"codigo": "TB32", "descricao": "Tubo PEAD 32 mm novo"}, kg["pid"])   # sem a unidade
    assert cadastros.obter_produto(kg["pid"])["unidade"] == "KG"
    # outro nome para peça (ERP) não é troca de unidade; produto sem uso troca livre
    ordens.criar({"produto_id": kg["tp"], "quantidade": 5}, "ana")
    cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28", "unidade": "UN"}, kg["tp"])
    novo = cadastros.salvar_produto({"codigo": "NV", "descricao": "Novo"})
    cadastros.salvar_produto({"codigo": "NV", "descricao": "Novo", "unidade": "KG"}, novo)
    assert cadastros.obter_produto(novo)["unidade"] == "KG"
    # peça continua inteira; kg com 3 casas na edição também
    assert ordens.obter(ordens.criar({"produto_id": kg["tp"], "quantidade": "10,7"}, "ana"))["quantidade"] == 10
    ordens.atualizar(oid, {"quantidade": "12,3456"}, "ana")
    assert ordens.obter(oid)["quantidade"] == 12.346
    # conjunto conta peças
    m1 = cadastros.salvar_molde({"codigo": "M1", "descricao": "Molde 1", "cavidades": 1})
    m2 = cadastros.salvar_molde({"codigo": "M2", "descricao": "Molde 2", "cavidades": 1})
    with pytest.raises(ValueError, match="conjunto conta peças"):
        ordens.criar({"produto_id": kg["pid"], "quantidade": 10, "moldes": [
            {"molde_id": m1, "maquina_id": kg["inj1"]["id"]}, {"molde_id": m2, "maquina_id": kg["inj2"]["id"]}]}, "ana")
    # meta atingida em kg mesmo com o ruído da soma de decimais
    ordens.iniciar(oid, "ana", maquina_id=kg["inj1"]["id"], inicio_ms=agora - HORA)
    for i, q in enumerate((0.1, 0.2, 12.046)):
        _lote(banco, kg["inj1"]["id"], oid, q, agora - (30 - i) * MIN, f"TB32.M{i}")
    with banco.get_conn() as c:
        assert ordens.notificar_meta(c, [oid]) == 1


def test_api_e_csv_em_kg(cliente, banco, maq):
    rw = {"X-API-Key": integracao.criar_chave("ERP", "rw")["chave"]}
    op = {"numero": "EX-1", "produto_codigo": "TB50", "produto_descricao": "Tubo 50", "produto_unidade": "KG",
          "quantidade": 12.345, "maquina": "inj01"}
    assert cliente.post("/api/v1/ordens", json=op, headers=rw).status_code == 200
    r = cliente.get("/api/v1/ordens/EX-1", headers=rw).json()
    assert (r["quantidade"], r["unidade"]) == (12.345, "KG")
    assert cliente.post("/api/v1/ordens", json={"numero": "EX-2", "produto_codigo": "TP-01", "quantidade": 7.9},
                        headers=rw).status_code == 200
    r = cliente.get("/api/v1/ordens/EX-2", headers=rw).json()
    assert (r["quantidade"], r["unidade"]) == (7, "PC")                  # peça: inteiro, como sempre
    res = integracao.importar_ordens_csv("numero;produto_codigo;quantidade;unidade\nCSV-1;TB63;1500,75;KG\n", "ana")
    assert res["criadas"] == 1 and ordens.obter_por_numero("CSV-1")["quantidade"] == 1500.75
    assert integracao.modelo_csv().splitlines()[0].endswith(";produto_unidade")
    # as telas montam com os campos novos
    como(cliente, "gest")
    assert cliente.get("/mes").status_code == 200 and cliente.get("/config").status_code == 200
