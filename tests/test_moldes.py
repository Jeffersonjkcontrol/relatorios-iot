"""Tela Moldes: o ciclo projetado contra o real de cada molde em cada injetora, e em qual delas ele rende mais."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from apoio import C, MOLDE, P, ingerir, t, todas
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401
from test_paradas import texto_do_pdf
from app.ai import mes_tools
from app.cadastros import create_codigo
from app.fonte import MaquinaDesconhecida
from app.mes import apontamentos, cadastros, config, db, moldes, ordens, producao

MIN, H = 60_000, 3_600_000
AGORA = t(12, dia=20)


@pytest.fixture()
def fabrica(banco, maq, monkeypatch):
    """Duas injetoras, o molde M-030 (30 s, 2 cavidades) e os motivos de parada. Devolve as injetoras."""
    for modulo in (producao, moldes):
        monkeypatch.setattr(modulo, "agora_ms", lambda: AGORA)
    for codigo, nome, classe in (("10", "Falta de material", "parada"), ("20", "Troca de molde", "setup"), ("30", "Refeição", "planejada")):
        create_codigo("motivo", codigo, nome, classe=classe)
    pid = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28"})
    cadastros.salvar_molde({"codigo": "M-030", "descricao": "Tampa 28", "ciclo_padrao_s": 30, "cavidades": 2, "produto_id": pid})
    return maq, cadastros.obter_maquina_por_codigo("inj02")


def nova_op(numero, **dados):
    return ordens.upsert_externo({"numero": numero, "produto_codigo": "TP-28", "molde_codigo": "M-030", "quantidade": 9000,
                                  "liberar": True, **dados}, "erp")


def produzir(maquina, numero, inicio, ciclos=120, seg=30, parou=None, espera=0, refugo=0, contexto=None):
    """Uma OP rodando com 2 peças por ciclo. `espera`: minutos parada entre o cartão e o primeiro ciclo;
    `parou`: (minutos, motivo) no meio dela — o ciclo seguinte vem com a parada dentro, como na máquina."""
    ctx = {"op_rfid": numero, **(contexto or {})} if numero else contexto
    x, serie = inicio + espera * MIN, {"ciclo": [], "contador": [C(inicio, 0, **ctx)], "motivo": []}
    serie["parada"] = [C(inicio, 1), C(x, 0)] if espera else [C(inicio, 0)]
    serie["op"] = [C(inicio, 1, op_rfid=numero)] if numero else []
    for i in range(1, ciclos + 1):
        dur = seg * 1000
        if parou and i == ciclos // 2:
            serie["parada"] += [C(x + 5 * MIN, 1), C(x + parou[0] * MIN, 0)]       # o painel avisa 5 min depois do último ciclo
            serie["motivo"] += [C(x + 6 * MIN, 1, maq_rfid=parou[1])] if parou[1] else []
            dur += parou[0] * MIN
        x += dur
        serie["ciclo"].append(C(x, dur, **ctx))
        serie["contador"].append(C(x, 2 * i, **ctx))
    serie["parada"].append(C(x + 5 * MIN, 1))
    ingerir(db, maquina, agora=x + 10 * MIN, **serie)
    if refugo:
        apontamentos.apontar_refugo({"ordem_id": ordens.obter_por_numero(numero)["id"], "quantidade": refugo, "ts": x}, "ana", origem="api")


def unica(**filtros):
    """A única linha da tabela."""
    [m] = moldes.analisar(**filtros)["moldes"]
    [x] = m["linhas"]
    return x


# ------------------------------------------------------- a conta de uma produção
def test_ciclo_real_sem_a_parada_e_boas_por_hora_com_ela(fabrica):
    nova_op("100")
    produzir(fabrica[0], "100", t(8), seg=33, parou=(40, "10"), refugo=6)
    x = unica()
    assert (x["ciclo_real_s"], x["dif_s"], x["dif_pct"]) == (33.0, 3.0, 10.0)     # a média daria 53 s
    assert (x["producoes"], x["ordens"], x["pecas"], x["refugo"], x["boas"]) == (1, ["100"], 240, 6, 234)
    assert (x["horas"], x["horas_paradas"], x["parado_pct"], x["refugo_pct"]) == (1.8, 0.7, 37.7, 2.5)       # 66 min rodando + 40 parada
    assert x["boas_h"] == round(234 / (106 / 60), 1)


@pytest.mark.parametrize("parou, horas, paradas", [
    ((40, "10"), 1.7, 0.7), ((40, None), 1.7, 0.7), ((300, "10"), 6.0, 5.0),
    ((40, "20"), 1.0, 0.0), ((40, "30"), 1.0, 0.0), ((300, None), 1.0, 0.0)])
def test_o_que_sai_do_tempo_da_producao(fabrica, parou, horas, paradas):
    """Setup, parada planejada e a noite sem motivo não são culpa do molde nem da injetora."""
    nova_op("100")
    produzir(fabrica[0], "100", t(8), parou=parou)
    assert (unica()["horas"], unica()["horas_paradas"]) == (horas, paradas)


def test_a_producao_comeca_quando_a_maquina_volta_a_rodar(fabrica):
    """O cartão da OP passa antes de a injetora arrancar: o ajuste sem motivo apontado não entra."""
    nova_op("100")
    produzir(fabrica[0], "100", t(8), espera=25)
    assert (unica()["horas"], unica()["horas_paradas"], unica()["boas_h"]) == (1.0, 0.0, 240.0)


def test_o_tempo_de_outra_op_no_meio_nao_conta(fabrica):
    nova_op("100"), nova_op("200", molde_codigo="")
    for numero, hora in (("100", 8), ("200", 9), ("100", 10)):
        produzir(fabrica[0], numero, t(hora), ciclos=100)               # 50 min; a OP fica na máquina até o próximo cartão
    x = unica()
    assert (x["producoes"], x["pecas"], x["horas"], x["horas_paradas"]) == (1, 400, 1.8, 0.2)


@pytest.mark.parametrize("no_molde, na_op, no_produto, projetado", [(30, 31, 32, 30), (None, 31, 32, 31), (None, None, 32, 32), (None, None, None, None)])
def test_de_onde_vem_o_ciclo_projetado(fabrica, no_molde, na_op, no_produto, projetado):
    m = cadastros.listar_moldes()[0]
    cadastros.salvar_molde({**m, "ciclo_padrao_s": no_molde}, m["id"])
    cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28", "ciclo_padrao_s": no_produto}, m["produto_id"])
    nova_op("100", ciclo_padrao_s=na_op)
    produzir(fabrica[0], "100", t(8), ciclos=10)
    d = moldes.analisar()["moldes"][0]
    assert d["ciclo_projetado_s"] == projetado and (d["linhas"][0]["dif_s"] is None) == (projetado is None)


# ------------------------------------------------------------ de qual molde é a peça
def test_completar_a_op_leva_junto_o_que_ela_ja_produziu(fabrica):
    produzir(fabrica[0], "4711", t(8), ciclos=20)                       # nasceu do cartão, sem cadastro
    produzir(fabrica[1], "4712", t(8), ciclos=20)
    ordens.concluir(ordens.obter_por_numero("4712")["id"], "ana")
    d = moldes.analisar()
    assert d["moldes"] == [] and d["sem_molde"] == {"ordens": ["4711", "4712"], "encerradas": True, "sem_op": 0}
    ordens.atualizar(ordens.obter_por_numero("4711")["id"], {"molde_id": cadastros.listar_moldes()[0]["id"]}, "ana")
    d = moldes.analisar()
    assert d["moldes"][0]["linhas"][0]["pecas"] == 40 and d["sem_molde"]["ordens"] == ["4712"]
    assert moldes.analisar(maquina=str(fabrica[0]["id"]))["sem_molde"]["ordens"] == []


@pytest.mark.parametrize("cadastrada", ["antes", "depois"])
def test_conjunto_cada_injetora_com_o_seu_molde(fabrica, cadastrada):
    a, b = fabrica
    ids = [cadastros.salvar_molde({"codigo": c, "descricao": c, "ciclo_padrao_s": s, "cavidades": 2}) for c, s in (("M-CORPO", 30), ("M-ALCA", 10))]
    conjunto = {"numero": "77", "produto_codigo": "TP-28", "quantidade": 500, "moldes": [
        {"molde_id": ids[0], "maquina_id": a["id"], "pecas_por_conjunto": 1}, {"molde_id": ids[1], "maquina_id": b["id"], "pecas_por_conjunto": 1}]}
    if cadastrada == "antes":
        ordens.criar(conjunto, "ana")
    produzir(a, "77", t(8), ciclos=20)
    produzir(b, "77", t(8), ciclos=60, seg=11)
    if cadastrada == "depois":
        ordens.atualizar(ordens.obter_por_numero("77")["id"], conjunto, "ana")
    assert [(m["codigo"], m["ciclo_projetado_s"], [(x["maquina"], x["ciclo_real_s"]) for x in m["linhas"]]) for m in moldes.analisar()["moldes"]] == [
        ("M-ALCA", 10, [("Injetora 02", 11.0)]), ("M-CORPO", 30, [("Injetora 01", 30.0)])]


def test_vale_o_molde_que_a_maquina_informou(fabrica):
    """Outro molde no contexto do ciclo, com a OP do M-030; e, sem OP, cada dia é uma produção."""
    nova_op("100")
    produzir(fabrica[0], "100", t(8), ciclos=20, contexto={"molde": MOLDE})
    for dia in (1, 2):
        produzir(fabrica[1], "", t(8, dia=dia), ciclos=20, contexto={"molde": MOLDE})
    [m] = moldes.analisar()["moldes"]
    assert m["codigo"] != "M-030" and {x["maquina"]: (x["producoes"], x["ordens"]) for x in m["linhas"]} == {
        "Injetora 01": (1, ["100"]), "Injetora 02": (2, [])}


@pytest.mark.parametrize("mudanca", ["ativo = 0", "tipo = 'extrusora'"])
def test_maquina_fora_do_mes_e_extrusora_nao_entram(fabrica, banco, mudanca):
    nova_op("100")
    produzir(fabrica[0], "100", t(8), ciclos=20)
    with banco.get_conn() as c:
        c.execute(f"UPDATE maquinas SET {mudanca} WHERE id = ?", (fabrica[0]["id"],))
    d = moldes.analisar()
    assert d["moldes"] == [] and [m["nome"] for m in d["filtros"]["maquinas"]] == ["Injetora 02"]
    with pytest.raises(MaquinaDesconhecida):
        moldes.analisar(maquina=str(fabrica[0]["id"]))


def test_op_em_kg_nao_entra_na_conta_das_pecas(fabrica):
    cadastros.salvar_produto({"codigo": "MOIDO", "descricao": "Material moído", "unidade": "KG"})
    nova_op("100")
    nova_op("300", produto_codigo="MOIDO", quantidade=50)
    nova_op("400", produto_codigo="MOIDO", quantidade=50, molde_codigo="")
    for numero, hora in (("100", 8), ("300", 9), ("400", 10)):
        produzir(fabrica[0], numero, t(hora), ciclos=20)
    assert unica()["ordens"] == ["100"] and moldes.analisar()["sem_molde"]["ordens"] == []


# ------------------------------------------------------ em qual injetora rende mais
def linha(mid, boas_h, ciclo=30.0, parado=5.0, refugo=1.0, horas=10):
    """O molde numa injetora, com uma produção para cada valor de `boas_h`."""
    producoes = [{"ordem": str(i), "ciclo_s": ciclo, "pecas": 1000 * b, "refugo": 10 * b * refugo, "tempo": horas * H,
                  "parado": horas * H * parado / 100, "boas_h": b} for i, b in enumerate(boas_h)]
    lotes = [{"ciclo_s": ciclo, "ciclos": 100, "dia": "2026-11-03", "fim_ms": 1, "pecas": p["pecas"], "cavidades": 2} for p in producoes]
    x = moldes._linha({"id": mid, "nome": f"Injetora 0{mid}"}, 30, producoes, lotes, True)
    return {**x, "boas_h": sum(boas_h) / len(boas_h)}


def test_aponta_a_melhor_e_diz_por_que(fabrica):
    c = moldes._comparar([linha(1, [190, 189, 191, 188, 192, 190], ciclo=33.6, parado=9, refugo=2.1),
                          linha(3, [221, 220, 222, 219, 223], ciclo=30.4, parado=6, refugo=1.2), linha(4, [250])])
    assert (c["situacao"], c["melhor_id"], c["titulo"]) == ("melhor", 3, "Injetora 03")
    assert c["texto"] == ("Faz 16% mais peças boas por hora do que na Injetora 01: ciclo 3,2 s mais curto, menos paradas "
                          "(6,0% contra 9,0%) e menos refugo (1,2% contra 2,1%).")
    assert c["confianca"] == "Confiança alta: 11 produções comparadas."
    assert [(b["maquina"], b["pouco_historico"]) for b in c["barras"]] == [("Injetora 01", ""), ("Injetora 03", ""), ("Injetora 04", "1 produção")]


def test_com_tres_producoes_de_cada_a_confianca_e_media(fabrica):
    c = moldes._comparar([linha(1, [190, 189, 191]), linha(3, [221, 220, 222])])
    assert (c["situacao"], c["confianca"]) == ("melhor", "Confiança média: 6 produções comparadas.")
    assert c["texto"] == "Faz 16% mais peças boas por hora do que na Injetora 01: menos ciclos demorados."      # o resto é igual


def test_nao_elege_ninguem_quando_pode_ser_acaso(fabrica):
    c = moldes._comparar([linha(1, [190, 230, 205]), linha(2, [215, 188, 235])])
    assert (c["situacao"], c["titulo"], "melhor_id" in c) == ("igual", "Sem diferença clara", False)
    assert c["texto"].startswith("Injetora 02 e Injetora 01 rendem parecido: a diferença ainda pode ser acaso")
    c = moldes._comparar([linha(1, [200, 200.1, 200.2]), linha(2, [202, 202.1, 202.2])])       # sempre à frente, mas por 1%
    assert c["situacao"] == "igual" and "menos de 2% de diferença" in c["texto"]


def test_empate_no_total_mostra_a_diferenca_que_ja_existe_no_ciclo(fabrica):
    c = moldes._comparar([linha(1, [190, 230, 205], ciclo=33.0), linha(2, [215, 188, 235], ciclo=30.0)])
    assert c["situacao"] == "igual"
    assert c["texto"].endswith("O ciclo já mostra diferença: na Injetora 02 ele é 3,0 s mais curto do que na Injetora 01.")


@pytest.mark.parametrize("linhas, situacao, titulo", [
    ([[200, 201, 202]], "uma", "Uma injetora só"),
    ([[200, 201, 202], [150, 151]], "pouco", "Ainda não dá para comparar"),
    ([[200, 201, 202], [0, 0, 0]], "pouco", "Ainda não dá para comparar")])
def test_sem_historico_nao_compara(fabrica, linhas, situacao, titulo):
    c = moldes._comparar([linha(i + 1, x) for i, x in enumerate(linhas)])
    assert (c["situacao"], c["titulo"]) == (situacao, titulo)


def test_a_chance_de_ser_acaso():
    """A mesma conta exata do teste de Mann-Whitney: em quantas das divisões possíveis daria tão à frente."""
    assert moldes._acaso([4, 5, 6], [1, 2, 3]) == 1 / 20
    assert moldes._acaso([1, 2, 3], [4, 5, 6]) == 1.0
    assert moldes._acaso([5, 6, 7, 8, 9], [1, 2, 3, 4, 0, -1]) == 1 / 462
    assert moldes._acaso([2, 2, 2], [2, 2, 2]) == 1.0                                       # tudo igual
    muitas = moldes._acaso(list(range(10, 30)), list(range(20)))                            # aproximada pela curva normal
    assert 0 < muitas < 0.001


# ------------------------------------------------------------ da coleta à resposta
@pytest.fixture()
def historico(fabrica):
    """O M-030 três vezes em cada injetora: na 02 com ciclo menor e sem parada."""
    for i in range(3):
        nova_op(f"10{i}"), nova_op(f"20{i}")
        produzir(fabrica[0], f"10{i}", t(8, dia=7 * i), ciclos=90, seg=120 + i, parou=(20 + i, "10"), refugo=4)
        produzir(fabrica[1], f"20{i}", t(8, dia=7 * i), ciclos=90, seg=110)
    return fabrica


def test_da_coleta_a_comparacao(historico):
    [m] = moldes.analisar()["moldes"]
    assert m["nome"] == "M-030 — Tampa 28" and [x["maquina"] for x in m["linhas"]] == ["Injetora 02", "Injetora 01"]      # a que rende mais primeiro
    c = m["comparacao"]
    assert (c["situacao"], c["titulo"], c["confianca"]) == ("melhor", "Injetora 02", "Confiança média: 6 produções comparadas.")
    assert "ciclo 11,0 s mais curto, menos paradas (0,0% contra " in c["texto"] and "menos refugo" in c["texto"]


def test_periodo_e_filtros(historico, monkeypatch):
    um, dois = (str(m["id"]) for m in historico)
    d = moldes.analisar()
    assert d["por_semana"] and [x["evolucao"] for x in d["moldes"][0]["linhas"]][1] == [
        ["2026-11-02", 120.0], ["2026-11-09", 121.0], ["2026-11-16", 122.0]]                # a segunda-feira de cada semana
    d = moldes.analisar("7d", maquina=um)
    assert not d["por_semana"] and (d["periodo"]["rotulo"], d["maquina"]) == ("Últimos 7 dias", "Injetora 01")
    assert [x["evolucao"] for x in d["moldes"][0]["linhas"]] == [[["2026-11-17", 122.0]]]
    assert len(d["moldes"][0]["comparacao"]["barras"]) == 2                                 # compara com todas, mesmo filtrada
    mid = str(d["moldes"][0]["id"])
    assert moldes.analisar("365d", mid, dois)["periodo"]["rotulo"] == "Últimos 12 meses"
    outro = cadastros.salvar_molde({"codigo": "M-099", "descricao": "Parado", "cavidades": 1})
    d = moldes.analisar(molde=str(outro))
    assert d["moldes"] == [] and "M-099 — Parado" in [x["nome"] for x in d["filtros"]["moldes"]]
    with pytest.raises(ValueError, match="Molde não encontrado"):
        moldes.analisar(molde="999")


def test_csv_no_formato_do_excel_brasileiro(historico):
    linhas = moldes.para_csv(moldes.analisar()).splitlines()
    assert linhas[0].startswith("molde;descricao;injetora;ciclo_projetado_s;ciclo_real_s;diferenca_s;diferenca_pct;producoes")
    assert linhas[1].startswith("M-030;Tampa 28;Injetora 02;30,0;110,0;80,0;266,7;3;") and linhas[1].endswith("200, 201, 202")


# ------------------------------------------------------------------- tela, PDF e IA
@pytest.fixture()
def tela(historico, chave, cliente):  # noqa: F811
    config.set_("ativo", "1")
    licenciar(chave, "moldes")
    return como(cliente, "gest")


def test_tela_pdf_e_csv(tela, historico):
    pagina = tela.get("/moldes").text
    assert "Ciclo projetado contra o ciclo real" in pagina and moldes.COMO_LER[1][1] in pagina
    d = tela.get("/api/moldes", params={"periodo": "90d"}).json()
    assert d["moldes"][0]["comparacao"]["titulo"] == "Injetora 02"
    texto = texto_do_pdf(tela.post("/relatorio_moldes", data={"periodo": "90d"}))
    assert "Relatório de Moldes Gerado" in texto and "M-030 — Tampa 28: Injetora 02. Faz " in texto and "+80,0 s (+267%)" in texto
    texto = texto_do_pdf(tela.post("/relatorio_moldes", data={"periodo": "90d", "molde": str(d["moldes"][0]["id"])}))
    assert "Relatório de Moldes: M-030 — Tampa 28" in texto and "Semana de Injetora 02 Injetora 01 02/11/2026 110,0 s 120,0 s" in texto
    r = tela.post("/relatorio_moldes", data={"periodo": "90d", "formato": "csv"})
    assert r.content.startswith(b"\xef\xbb\xbfmolde;") and "attachment" in r.headers["content-disposition"]
    assert "Nenhuma produção com molde" in texto_do_pdf(tela.post("/relatorio_moldes", data={"periodo": "hoje"}))
    assert tela.get("/api/moldes", params={"molde": "999"}).status_code == 400
    assert tela.get("/api/moldes", params={"maquina": "999"}).status_code == 404


def test_pdf_diz_o_que_ficou_fora(tela, historico):
    produzir(historico[0], "4711", t(8, dia=19), ciclos=20)
    assert "Fora da tabela, sem molde: OP 4711." in texto_do_pdf(tela.post("/relatorio_moldes", data={"periodo": "90d"}))


def test_sem_licenca_sem_permissao_e_sem_mes(cliente, chave, fabrica):  # noqa: F811
    config.set_("ativo", "1")
    como(cliente, "gest")
    assert cliente.get("/api/moldes").status_code == cliente.post("/relatorio_moldes", data={}).status_code == 403
    licenciar(chave, "moldes")
    config.set_("ativo", "0")
    assert "produções do MES, que está desligado" in cliente.get("/moldes").text
    config.set_("ativo", "1")
    from app.auth import permissoes
    permissoes.salvar({**{p: sorted(v) for p, v in permissoes.matriz().items()}, "operador": ["apontar"]})
    como(cliente, "oper")
    assert cliente.get("/api/moldes").status_code == 200 and "Baixar PDF" not in cliente.get("/moldes").text
    assert cliente.post("/relatorio_moldes", data={}).status_code == 403


def test_a_ia_responde_com_a_conta_da_tela(tela, historico, monkeypatch):
    monkeypatch.setattr(db, "agora_ms", lambda: AGORA)
    quem = SimpleNamespace(role="operador", username="oper")

    def perguntar(**args):
        return json.loads(asyncio.run(mes_tools.executar("moldes_por_injetora", args, quem)))
    r = perguntar(molde="tampa")
    [m] = r["moldes"]
    c = moldes.analisar()["moldes"][0]["comparacao"]
    assert m["rende_mais"] == f"Injetora 02. {c['texto']} {c['confianca']}" and m["ciclo_projetado_s"] == 30.0
    assert [(x["injetora"], x["ciclo_real_s"], x["diferenca_do_ciclo_s"]) for x in m["injetoras"]] == [("Injetora 02", 110.0, 80.0), ("Injetora 01", 121.0, 91.0)]
    r = perguntar(molde="M-030", maquina="inj01", inicio="2026-11-03", fim="2026-11-03")       # um dia só, inteiro
    assert r["moldes"][0]["injetoras"][0]["producoes"] == 1 and r["moldes"][0]["rende_mais"].startswith("Ainda não dá para comparar.")
    assert "Moldes com produção: M-030 — Tampa 28." in perguntar(molde="M-999")["error"]


# ------------------------------------------------------------------- o ciclo típico no lote
def test_v22_preenche_o_ciclo_tipico_dos_lotes(tmp_path):
    from app.mes.schema import MIGRATIONS
    c = sqlite3.connect(tmp_path / "v21.db")
    c.executescript("\n".join(MIGRATIONS[:21]) + "\nPRAGMA user_version = 21;")
    c.execute("INSERT INTO maquinas (plataforma, codigo, nome, criado_ms, atualizado_ms) VALUES ('jkcontrol', 'inj01', 'Injetora 01', 1, 1)")
    c.executemany("INSERT INTO lotes (codigo, maquina_id, dia, inicio_ms, fim_ms, criado_ms) VALUES (?, 1, '2026-11-03', 1, 1, 1)", [("a",), ("b",), ("vazio",)])
    c.executemany("INSERT INTO ciclos (maquina_id, ts_ms, duracao_ms, lote_id) VALUES (1, ?, ?, ?)",
                  [(i, d, 1 if i < 5 else 2) for i, d in enumerate([30_000, 32_000, 31_000, 2_400_000, 30_500, 29_000, 900_000, 31_000, 30_000])])
    c.commit(), c.close()
    original = db.DB_PATH
    try:
        db.usar_banco(tmp_path / "v21.db")
        assert [r["ciclo_tipico_ms"] for r in todas(db, "SELECT ciclo_tipico_ms FROM lotes ORDER BY id")] == [31_000, 30_500, None]
    finally:
        db.usar_banco(original)
