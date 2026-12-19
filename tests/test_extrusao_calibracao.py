"""Extrusão, Fase 3 (docs/PLANO_EXTRUSAO.md): pesagem → k medido, aplicar o k, histórico e
tendência, rosca em vazio pela corrente do motor, saúde da coleta, gráfico e genealogia.
As contas usam o cenário feito à mão de test_extrusao.py (k = 0,1: 1.200 rpm = 2 kg/min)."""
import json

import pytest

from apoio import C, ingerir, t, todas, um
from app.mes import cadastros, config, extrusao, extrusao_painel, ordens, rastreabilidade
from app.mes import extrusao_calibracao as calib
from app.mes.db import agora_ms
from app.mes.ingestao import Ponto
from test_extrusao import A, B, MIN, cenario, extrusora, maquinas, rpm
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

DIA = 86_400_000


@pytest.fixture()
def sem_expurgo(banco):
    """O dia-base dos testes (03/11) já passou dos 35 dias de leituras cruas."""
    config.set_("retencao_leituras_dias", "0")


def pesar(ext, ini, fim, kg, **extra):
    return calib.registrar_pesagem({"maquina_id": ext["id"], "ini": ini, "fim": fim, "kg": kg, **extra}, "ana")


# ------------------------------------------------------------------ k medido
def test_k_medido_de_um_rolo_digitado(banco, sem_expurgo, maq):
    ext = extrusora()
    ingerir(banco, ext, **cenario())
    # 13:05–13:25: 20 min a 1.200 rpm = 24.000 rotações; com k = 0,1 o MES conta 40 kg e a balança deu 42
    p = pesar(ext, "2026-11-03T13:05", "2026-11-03T13:25", "42,0")
    assert (p["rotacoes"], p["k_antes"], p["kg_estimado"], p["k_medido"], p["diferenca_pct"]) == \
        (24_000, 0.1, 40.0, 0.105, 5.0)
    assert (p["cobertura"], p["rpm_media"], p["parado_s"], p["pendente"], p["situacao"], p["confiavel"]) == \
        (1.0, 1200, 0, 0, "medida", True)
    assert (p["ordem_numero"], p["origem"], p["usuario"], p["duracao_s"]) == (A, "tela", "ana", 1200)
    # pegando a parada de 13:30–13:40: girou 13:20–13:29:50 e 13:40–13:50 (1.190 s), 610 s parada
    p2 = pesar(ext, t(13, 20), t(13, 50), 40)
    assert (p2["rotacoes"], p2["parado_s"], p2["rpm_media"], p2["cobertura"]) == (23_800, 610, 1200, 1.0)
    # pegando a lacuna de rede (14:19:50–14:23): 710 s com leitura em 900 — o k sai, marcado pouco confiável
    p3 = pesar(ext, t(14, 15), t(14, 30), 25)
    assert (p3["rotacoes"], p3["cobertura"], p3["confiavel"]) == (14_000, 0.7889, False)
    assert [x["id"] for x in calib.listar_pesagens(t(13), t(15))] == [p3["id"], p2["id"], p["id"]]
    for ini, fim, erro in [(t(13, 5), t(13, 7), "3 minutos"), (t(13, 31), t(13, 38), "não girou"),
                           (t(13, 25), t(13, 5), "depois do início"), (t(13), t(13, 1) + DIA, "24 h")]:
        with pytest.raises(ValueError, match=erro):
            pesar(ext, ini, fim, 10)
    with pytest.raises(ValueError, match="não é extrusora"):
        calib.registrar_pesagem({"maquina_id": maq["id"], "ini": t(13), "fim": t(13, 10), "kg": 5}, "ana")
    with pytest.raises(ValueError, match="Peso"):
        pesar(ext, t(13, 5), t(13, 25), "0")
    assert um(banco, "SELECT COUNT(*) FROM extrusao_calibracoes") == 3      # as recusadas não ficam


def test_leituras_expurgadas_nao_se_medem(banco):
    ext = extrusora()
    ingerir(banco, ext, **cenario())
    with pytest.raises(ValueError, match="35 dias"):            # 03/11 já passou da retenção padrão
        pesar(ext, t(13, 5), t(13, 25), 42)


def test_amostra_no_tablet_espera_a_coleta(banco, monkeypatch):
    ext = extrusora()
    relogio = [agora_ms() - 30 * MIN]
    monkeypatch.setattr(calib, "agora_ms", lambda: relogio[0])
    t0 = relogio[0]
    assert calib.comecar_amostra(ext["id"], "ana")["ini_ms"] == t0            # o servidor marca o instante
    with pytest.raises(ValueError, match="correndo desde"):
        calib.comecar_amostra(ext["id"], "bia")
    relogio[0] = t0 + 2 * MIN
    with pytest.raises(ValueError, match="3 minutos"):
        calib.terminar_amostra(ext["id"])
    with pytest.raises(ValueError, match="Termine a amostra"):
        calib.registrar_pesagem({"maquina_id": ext["id"], "amostra": True, "kg": 10}, "ana")
    relogio[0] = t0 + 5 * MIN
    assert calib.terminar_amostra(ext["id"])["fim_ms"] == t0 + 5 * MIN
    with pytest.raises(ValueError, match="esperando o peso"):
        calib.comecar_amostra(ext["id"], "bia")
    # a coleta só trouxe até o 4º minuto: a pesagem fica aguardando
    ingerir(banco, ext, agora=relogio[0], rpm=rpm(t0 - MIN, t0 + 4 * MIN, 1200))
    p = calib.registrar_pesagem({"maquina_id": ext["id"], "amostra": True, "kg": "10,5"}, "ana")
    assert (p["origem"], p["pendente"], p["situacao"], p["ini_ms"], p["fim_ms"]) == \
        ("amostra", 1, "aguardando", t0, t0 + 5 * MIN)
    assert calib.amostras() == {}                                              # a amostra virou pesagem
    with pytest.raises(ValueError, match="Aguardando a coleta"):
        calib.aplicar(p["id"], {}, "supe")
    # a passada seguinte traz o resto e a pesagem fecha sozinha: 5 min a 1.200 rpm = 6.000 rotações
    ingerir(banco, ext, agora=t0 + 7 * MIN, rpm=rpm(t0 + 4 * MIN, t0 + 6 * MIN, 1200))
    p = calib.obter_pesagem(p["id"])
    assert (p["pendente"], p["rotacoes"], p["kg_estimado"], p["k_medido"]) == (0, 6000, 10.0, 0.105)
    # amostra cancelada some; cancelar de novo não acha
    calib.comecar_amostra(ext["id"], "ana")
    calib.cancelar_amostra(ext["id"])
    with pytest.raises(LookupError):
        calib.cancelar_amostra(ext["id"])


def test_sem_dado_a_pesagem_fecha_depois_da_espera(banco, monkeypatch):
    ext = extrusora()
    agora = agora_ms()
    ingerir(banco, ext, agora=agora, rpm=rpm(agora - 20 * MIN, agora - 12 * MIN, 1200))
    monkeypatch.setattr(calib, "agora_ms", lambda: agora)
    p = pesar(ext, agora - 15 * MIN, agora - 5 * MIN, 10)
    assert p["pendente"] == 1                                    # a rede caiu: ainda pode chegar
    monkeypatch.setattr(calib, "agora_ms", lambda: agora + 31 * MIN)
    (p,) = calib.listar_pesagens(ordem_id=None, maquina_id=ext["id"])
    # 30 min depois do fim, fecha com o que houve: 3 min girando de 10 → cobertura 0,3
    assert (p["pendente"], p["rotacoes"], p["cobertura"], p["confiavel"]) == (0, 3600, 0.3, False)


# ------------------------------------------------------------------ aplicar
def test_aplicar_o_k_medido(banco, sem_expurgo):
    ext = extrusora()                                            # padrão: 1.300 rpm fazem 130 kg/h → k 0,1
    with banco.get_conn() as c:
        c.execute("INSERT INTO webhooks (nome, url, eventos, criado_ms) "
                  "VALUES ('erp', 'http://erp.test/k', 'extrusao.fator_aplicado', 0)")
    ingerir(banco, ext, **cenario())
    p = pesar(ext, t(13, 5), t(13, 25), 42)
    with pytest.raises(ValueError, match="não tem produto"):
        calib.aplicar(p["id"], {"destino": "produto"}, "supe")
    r = calib.aplicar(p["id"], {}, "supe")                      # OP sem produto: vai para o padrão da extrusora
    v = r["vazao"]
    assert (v["produto_id"], v["k"], v["rpm_nominal"], v["vazao_nominal_kg_h"], v["revisao"], v["atualizado_por"]) == \
        (None, 0.105, 1300, 136.5, 2, "supe")
    assert (r["pesagem"]["situacao"], r["pesagem"]["aplicada_por"], r["pesagem"]["vazao_id"]) == ("aplicada", "supe", v["id"])
    assert ordens.obter_por_numero(A)["qtd_produzida"] == pytest.approx(181.0, abs=1e-4)   # vale dali em diante
    for fn in (lambda: calib.aplicar(p["id"], {}, "supe"), lambda: calib.excluir_pesagem(p["id"])):
        with pytest.raises(ValueError, match="já foi aplicada"):
            fn()
    (ev,) = todas(banco, "SELECT payload FROM webhook_entregas")
    corpo = json.loads(ev["payload"])
    assert corpo["evento"] == "extrusao.fator_aplicado"
    assert {k: corpo["dados"][k] for k in ("maquina", "k", "k_anterior", "origem", "calibracao_id", "usuario")} == \
        {"maquina": "ext01", "k": 0.105, "k_anterior": 0.1, "origem": "calibracao", "calibracao_id": p["id"],
         "usuario": "supe"}
    # na OP em andamento, "desde o início da OP" refaz o kg dela: B (14:45–15:00, 18.000 rotações)
    assert ordens.obter_por_numero(B)["status"] == "em_producao"
    p2 = pesar(ext, t(14, 46), t(14, 58), "26,4")               # 14.400 rotações: estimado 25,2 kg com 0,105
    assert (p2["ordem_numero"], p2["k_antes"], p2["kg_estimado"], p2["k_medido"]) == (B, 0.105, 25.2, 0.11)
    r2 = calib.aplicar(p2["id"], {"desde_inicio_op": True}, "supe")
    assert r2["vazao"]["recalculo"] == {"linhas": 15}
    assert ordens.obter_por_numero(B)["qtd_produzida"] == pytest.approx(33.0, abs=1e-4)
    assert ordens.obter_por_numero(A)["qtd_produzida"] == pytest.approx(181.0, abs=1e-4)   # a OP de antes não
    # OP encerrada não muda pela pesagem
    a = ordens.obter_por_numero(A)
    if a["status"] != "concluida":
        ordens.concluir(a["id"], "ana")
    p3 = pesar(ext, t(13, 45), t(14, 5), 44)
    with pytest.raises(ValueError, match="não está em andamento"):
        calib.aplicar(p3["id"], {"desde_inicio_op": True}, "supe")
    calib.excluir_pesagem(p3["id"])                             # a que não foi aplicada pode sair
    h = calib.historico_k(ext["id"])
    assert [(x["k"], x["k_anterior"], x["origem"], x["usuario"]) for x in h["vigente"]] == \
        [(0.1, None, "cadastro", "ana"), (0.105, 0.1, "calibracao", "supe"), (0.11, 0.105, "calibracao", "supe")]
    assert h["k_atual"] == 0.11 and [m["id"] for m in h["medidos"]] == [p["id"], p2["id"]]


def test_produto_da_op_e_intervalo_com_dois_produtos(banco, sem_expurgo):
    ext = extrusora()
    p1 = cadastros.salvar_produto({"codigo": "FILME-A", "descricao": "Filme A", "unidade": "KG"})
    p2 = cadastros.salvar_produto({"codigo": "FILME-B", "descricao": "Filme B", "unidade": "KG"})
    o1 = ordens.criar({"produto_id": p1, "quantidade": 500, "maquina_id": ext["id"]}, "ana")
    o2 = ordens.criar({"produto_id": p2, "quantidade": 500, "maquina_id": ext["id"]}, "ana")
    ingerir(banco, ext, rpm=rpm(t(8), t(10), 1200))
    ordens.iniciar(o1, "ana", ext["id"], inicio_ms=t(8))
    ordens.iniciar(o2, "ana", ext["id"], inicio_ms=t(9), substituir="pausar")
    with pytest.raises(ValueError, match="produtos diferentes"):
        pesar(ext, t(8, 50), t(9, 10), 40)
    with pytest.raises(ValueError, match="não estava"):
        pesar(ext, t(9, 10), t(9, 30), 42, ordem_id=o1)
    p = pesar(ext, t(9, 10), t(9, 30), 42)
    assert (p["ordem_id"], p["produto_codigo"], p["k_antes"]) == (o2, "FILME-B", 0.1)    # sem vazão própria: o padrão
    r = calib.aplicar(p["id"], {}, "supe")                       # com produto: cria a vazão do produto
    assert (r["vazao"]["produto_id"], r["vazao"]["k"], r["vazao"]["rpm_nominal"]) == (p2, 0.105, 1300)
    with banco.get_conn() as c:
        assert (extrusao.vazao(c, ext["id"], None)["k"], extrusao.vazao(c, ext["id"], p2)["k"]) == (0.1, 0.105)
    assert [(x["maquina_id"], x["produto_id"]) for x in calib.pares_k()] == [(ext["id"], None), (ext["id"], p2)]
    h = calib.historico_k(ext["id"], p2)
    assert (h["produto"]["codigo"], [x["k"] for x in h["vigente"]], h["k_atual"]) == ("FILME-B", [0.105], 0.105)


def test_tendencia_do_k_medido():
    agora = t(12, dia=60)
    caindo = [(agora - 40 * DIA, 0.100), (agora - 25 * DIA, 0.098), (agora - 10 * DIA, 0.095), (agora - DIA, 0.093)]
    tnd = calib.tendencia(caindo, agora)
    assert (tnd["alerta"], tnd["pesagens"], tnd["dias"]) == (True, 4, 39.0)
    assert tnd["variacao_pct"] == pytest.approx(-7.0, abs=0.05)
    assert calib.tendencia(caindo[:2], agora) is None                                     # 2 pesagens não bastam
    mesmo_dia = [(agora - DIA + i * 3_600_000, k) for i, k in enumerate((0.1, 0.097, 0.094))]
    assert calib.tendencia(mesmo_dia, agora)["alerta"] is False                          # desgaste não é em 2 h
    subindo = [(agora - (40 - 10 * i) * DIA, 0.1 + 0.001 * i) for i in range(4)]
    assert calib.tendencia(subindo, agora)["alerta"] is False
    assert calib.tendencia([(agora - 120 * DIA, 0.12)] + caindo[1:], agora)["pesagens"] == 3   # só 90 dias


def test_alertas_de_k(banco, sem_expurgo, monkeypatch):
    ext = extrusora()
    ingerir(banco, ext, **cenario())
    monkeypatch.setattr(calib, "agora_ms", lambda: t(12, dia=10))
    pesar(ext, t(13, 5), t(13, 25), 42)                         # +5% sobre o estimado: sugere aplicar
    (a,) = calib.alertas(t(12, dia=10))
    assert (a["tipo"], a["maquina"]) == ("aplicar", "EXT01") and "+5,0%" in a["texto"]
    with banco.get_conn() as c:                                  # sem vazão nenhuma: a pesagem é o começo
        c.execute("DELETE FROM extrusao_vazoes")
    ext2 = maquinas("ext02")[0]
    extrusao.configurar_maquina(ext2["id"], {"tipo": "extrusora"})
    ingerir(banco, cadastros.obter_maquina(ext2["id"]), rpm=rpm(t(8), t(9), 1200))
    pesar(cadastros.obter_maquina(ext2["id"]), t(8, 10), t(8, 30), 40)
    tipos = {x["maquina"]: x["tipo"] for x in calib.alertas(t(12, dia=10))}
    assert tipos == {"EXT01": "aplicar", "EXT02": "sem_k"}


# ------------------------------------------------------------------ rosca em vazio
def test_rosca_em_vazio_nao_conta_kg_e_vira_parada(banco):
    ext = extrusora(extr_carga_min=10)
    assert "corrente" in extrusao.papeis(ext) and "corrente" not in extrusao.papeis(extrusora("ext02"))
    corrente = [Ponto(ts, 3.0 if t(8, 30) <= ts < t(8, 40) else 30.0) for ts in range(t(8), t(9) + 1, 10_000)]
    ingerir(banco, ext, rpm=rpm(t(8), t(8, 35), 1200), corrente=[p for p in corrente if p.ts_ms <= t(8, 35)])
    with banco.get_conn() as c:
        s = extrusao.situacao(c, [cadastros.obter_maquina(ext["id"])], t(8, 35))[ext["id"]]
    assert (s["rpm"], s["corrente"], s["vazio"], s["acima_minima"], s["kg_h"]) == (1200, 3.0, True, False, 0)
    ingerir(banco, ext, rpm=rpm(t(8, 30), t(9), 1200), corrente=[p for p in corrente if p.ts_ms >= t(8, 30)])
    # com carga: 8:00–8:29:50 e 8:40–9:00 = 2.990 s × 1.200 rpm = 59.800 rotações × 0,1 ÷ 60
    assert um(banco, "SELECT SUM(pecas) FROM contagens WHERE maquina_id = ?", ext["id"]) == \
        pytest.approx(59_800 * 0.1 / 60)
    (p,) = todas(banco, "SELECT * FROM paradas WHERE maquina_id = ?", ext["id"])
    assert (p["inicio_ms"], p["fim_ms"]) == (t(8, 30), t(8, 40))
    (sd,) = extrusao_painel.saude(t(8), t(9), ext["id"])
    assert (sd["vazio_s"], sd["carga_min"]) == (600, 10)


def test_totalizador_desconta_a_rosca_em_vazio(banco):
    ext = extrusora(fonte="rotacoes", extr_carga_min=10)
    corrente = [Ponto(ts, 3.0 if t(8, 10) <= ts < t(8, 15) else 30.0) for ts in range(t(8), t(8, 30) + 1, 10_000)]
    ingerir(banco, ext, rotacoes=[Ponto(t(8, i), 1200 * i) for i in range(31)], rpm=rpm(t(8), t(8, 30), 1200),
            corrente=corrente, op=[C(t(8), 1, op_rfid=A)])
    # 30 min a 1.200 rpm, 5 deles em vazio (8:10–8:15): 25 × 1.200 = 30.000 rotações = 50 kg
    assert um(banco, "SELECT SUM(rotacoes) FROM contagens WHERE maquina_id = ?", ext["id"]) == pytest.approx(30_000)
    assert ordens.obter_por_numero(A)["qtd_produzida"] == pytest.approx(50.0)
    (s,) = extrusao_painel.saude(t(8), t(8, 30))
    assert (s["reinicios"], s["saltos"], s["rot_totalizador"]) == (0, 0, 30_000)
    assert abs(s["diferenca_rpm_pct"]) < 1 and s["avisos"] == []


# ------------------------------------------------------------------ telas
def test_saude_grafico_e_genealogia(banco, sem_expurgo):
    ext = extrusora()
    ingerir(banco, ext, **cenario())
    (s,) = extrusao_painel.saude(t(13), t(15))
    # uma lacuna de 190 s (14:19:50–14:23) em 2 h: 97,4% do tempo com leitura, a cada 10 s
    assert (s["lacunas"], s["tempo_lacunas_s"], s["pct_dado"], s["intervalo_s"], s["avisos"]) == \
        (1, 190, 97.4, 10.0, [])
    assert s["maiores_lacunas"][0]["ini_ms"] == t(14, 19, 50)
    (vazia,) = extrusao_painel.saude(t(16), t(17))
    assert (vazia["pct_dado"], vazia["lacunas"]) == (0, 1) and "Nenhuma leitura" in vazia["avisos"][0]
    g = extrusao_painel.grafico(ext["id"], t(13), t(15))
    assert (g["passo_ms"], len(g["paradas"]), [o["numero"] for o in g["ops"]]) == (MIN, 1, [A, B])
    assert dict(map(tuple, g["kg_h"]))[t(13, 1)] == 120.0                  # 2 kg no minuto = 120 kg/h
    assert g["rpm"][0] == [t(13), 1200, 1200, 1200] and (g["rpm_nominal"], g["k"]) == (1300, 0.1)
    assert extrusao_painel.grafico(ext["id"], t(0), t(0, dia=7))["passo_ms"] == 14 * MIN   # 7 dias em ~720 pontos
    p = pesar(ext, t(13, 5), t(13, 25), 42)
    e = rastreabilidade.genealogia(f"{A}.261103.T1.EXT01")["extrusao"]
    assert (e["rpm_media"], e["kg_h"], e["k_medio"], e["k_min"], e["k_max"]) == (1200, 120, 0.1, 0.1, 0.1)
    assert [x["id"] for x in e["pesagens"]] == [p["id"]]
    painel = extrusao_painel.painel(t(13), t(15))
    (m,) = painel["maquinas"]
    assert (m["kg_periodo"], m["kg_h_periodo"], painel["kpis"]["pesagens"], painel["kpis"]["erro_medio_pct"]) == \
        (211.0, 120.0, 1, 5.0)
    assert {k: painel["saude"][0]["pesagens"][k] for k in ("n", "total", "diferenca_pct")} == \
        {"n": 1, "total": 1, "diferenca_pct": 5.0}


def test_cadastro_e_exclusao_vao_para_o_historico(banco):
    ext = extrusora()
    v = extrusao.salvar_vazao({"maquina_id": ext["id"], "k": "0,12", "rpm_nominal": 1300}, "bia")
    extrusao.salvar_vazao({"maquina_id": ext["id"], "k": "0,12", "rpm_nominal": 1400}, "bia")   # k igual: não entra
    extrusao.excluir_vazao(v["id"], "gil")
    assert [(h["k"], h["k_anterior"], h["origem"], h["usuario"]) for h in calib.historico_k(ext["id"])["vigente"]] == \
        [(0.1, None, "cadastro", "ana"), (0.12, 0.1, "cadastro", "bia"), (None, 0.12, "exclusao", "gil")]


# ------------------------------------------------------------------ rotas
def test_rotas_da_aba_e_permissoes(cliente, banco, chave, sem_expurgo):
    licenciar(chave, "extrusao")
    ext = extrusora()
    ingerir(banco, ext, **cenario())
    oper = como(cliente, "oper")
    assert oper.get("/api/mes/extrusao/painel?periodo=30d").status_code == 200
    r = oper.post("/api/mes/extrusao/pesagens", json={"maquina_id": ext["id"], "ini": t(13, 5), "fim": t(13, 25),
                                                     "kg": "42,0"})
    assert r.status_code == 200 and r.json()["k_medido"] == 0.105
    pid = r.json()["id"]
    assert oper.post(f"/api/mes/extrusao/pesagens/{pid}/aplicar", json={}).status_code == 403    # operador não aplica
    assert oper.post("/api/mes/extrusao/pesagens", json={"maquina_id": ext["id"], "ini": t(13, 5), "fim": t(13, 6),
                                                         "kg": 1}).status_code == 400
    o = next(x for x in oper.get("/api/mes/ordens").json()["ordens"] if x["numero"] == A)
    assert o["extrusora_id"] == ext["id"] and o["pesagens"]["diferenca_pct"] == 5.0
    assert oper.post(f"/api/mes/extrusao/amostras/{ext['id']}/comecar").status_code == 200
    assert oper.post(f"/api/mes/extrusao/amostras/{ext['id']}/terminar").status_code == 400      # menos de 3 min
    assert oper.delete(f"/api/mes/extrusao/amostras/{ext['id']}").status_code == 200
    supe = como(cliente, "supe")
    assert supe.post(f"/api/mes/extrusao/pesagens/{pid}/aplicar", json={}).json()["vazao"]["k"] == 0.105
    h = supe.get(f"/api/mes/extrusao/historico-k?maquina_id={ext['id']}").json()
    assert [x["origem"] for x in h["vigente"]] == ["cadastro", "calibracao"]
    g = supe.get("/api/mes/extrusao/grafico", params={"maquina_id": ext["id"], "inicio": "2026-11-03 13:00",
                                                       "fim": "2026-11-03 15:00"})
    assert g.status_code == 200 and len(g.json()["paradas"]) == 1
    assert len(supe.get(f"/api/mes/extrusao/pesagens?ordem_id={o['id']}").json()) == 1
    with banco.get_conn() as c:                                          # um cartão "3" já publicado, sem nome
        c.execute("INSERT INTO sinais (maquina_id, variavel, ts_ms, codigo) VALUES (?, 'motivo', ?, '3')",
                  (ext["id"], agora_ms() - DIA))
    sug = supe.get("/api/mes/extrusao/motivos-sugeridos").json()
    assert (sug[0]["nome"], sug[0]["classe"]) == ("Troca de tela (filtro)", "setup")
    codigos = [int(s["codigo"]) for s in sug]                           # os próximos códigos livres, em ordem,
    assert codigos == [1, 2] + list(range(4, 17))                      # pulando o 3 que a máquina já publica
    pagina = supe.get("/mes").text                                      # a aba, a pesagem das OPs e o alerta
    assert 'data-aba="extrusao"' in pagina and "function abrirPesagem" in pagina and 'id="alerta-extrusao"' in pagina
    # Configurações → Extrusoras editável com o módulo ativo (o script não via a variável do bloco content)
    assert "EXTR_ESCRITA = 'ativo' === 'ativo'" in como(cliente, "gest").get("/config").text
    licenciar(chave)                                                     # sem o módulo: nada
    assert 'data-aba="extrusao"' not in supe.get("/mes").text
    assert supe.get("/api/mes/extrusao/painel").status_code == 403
    assert "extrusora_id" not in next(x for x in supe.get("/api/mes/ordens").json()["ordens"] if x["numero"] == A)


# ------------------------------------------------------------------ API v1 e IA
def test_api_v1_e_ia_da_extrusao(cliente, banco, chave, sem_expurgo):
    import asyncio
    from types import SimpleNamespace

    from app.ai import mes_tools
    from app.mes import integracao
    licenciar(chave, "extrusao")
    config.set_("ativo", True)
    ext = extrusora()
    ingerir(banco, ext, **cenario())
    rw = {"X-API-Key": integracao.criar_chave("balanca", "rw")["chave"]}
    ro = {"X-API-Key": integracao.criar_chave("bi", "ro")["chave"]}
    r = cliente.post("/api/v1/extrusao/pesagens", headers=rw, json=[
        {"maquina": "ext01", "inicio": "2026-11-03 13:05", "fim": "2026-11-03 13:25", "kg": "42,0", "observacao": "balança 2"},
        {"maquina": "ext01", "inicio": "2026-11-03 13:05", "fim": "2026-11-03 13:06", "kg": 5},
        {"maquina": "nada", "inicio": "2026-11-03 13:05", "fim": "2026-11-03 13:25", "kg": 5}]).json()
    assert (r["recebidos"], r["erros"]) == (3, 2) and "nada" in r["itens"][2]["erro"]
    assert {k: r["itens"][0][k] for k in ("maquina", "ordem", "k_usado", "k_medido", "diferenca_pct", "situacao")} == \
        {"maquina": "ext01", "ordem": A, "k_usado": 0.1, "k_medido": 0.105, "diferenca_pct": 5.0, "situacao": "medida"}
    assert cliente.post("/api/v1/extrusao/pesagens", headers=ro, json={"maquina": "ext01"}).status_code == 403
    (p,) = cliente.get("/api/v1/extrusao/pesagens", headers=ro,
                       params={"inicio": "2026-11-03 00:00", "fim": "2026-11-04 00:00"}).json()["pesagens"]
    assert (p["kg_pesado"], p["origem"], p["usuario"], p["inicio"]) == (42.0, "api", "api:balanca", "2026-11-03T13:05:00-03:00")
    assert len(cliente.get(f"/api/v1/extrusao/pesagens?ordem={A}", headers=ro).json()) == 1
    # a vazão pelo k direto, refazendo o kg desde 13:00 (as duas OPs do cenário)
    v = cliente.post("/api/v1/extrusao/vazoes", headers=rw, json={
        "maquina": "ext01", "k": "0,11", "rpm_nominal": 1300, "aplicar_desde": "2026-11-03 13:00"}).json()["itens"][0]
    assert (v["k"], v["revisao"], v["produto"]) == (0.11, 2, None) and v["linhas_recalculadas"] > 0
    assert ordens.obter_por_numero(A)["qtd_produzida"] == pytest.approx(181 * 1.1, abs=1e-3)
    assert [(x["maquina"], x["produto"], x["k"], x["vazao_nominal_kg_h"]) for x in
            cliente.get("/api/v1/extrusao/vazoes", headers=ro).json()] == [("ext01", None, 0.11, 143.0)]
    h = cliente.get("/api/v1/extrusao/historico-k?maquina=ext01", headers=ro).json()
    assert ([x["origem"] for x in h["vigente"]], h["k_atual"], len(h["medidos"])) == (["cadastro", "api"], 0.11, 1)
    (s,) = cliente.get("/api/v1/extrusao/situacao", headers=ro).json()
    assert (s["maquina"], s["k"], s["fonte"]) == ("ext01", 0.11, "rpm")
    # IA: as quatro consultas leem o mesmo que a tela
    oper = SimpleNamespace(role="operador", username="oper")
    ia = lambda nome, **args: json.loads(asyncio.run(mes_tools.executar(nome, args, oper)))   # noqa: E731
    r = ia("extrusao_pesagens", inicio="2026-11-03", fim="2026-11-03")
    assert (r["resumo"]["pesagens"], r["pesagens"][0]["k_medido"], r["pesagens"][0]["cobertura_pct"]) == (1, 0.105, 100.0)
    assert ia("extrusao_historico_k", maquina="ext01")["k_atual"] == 0.11
    assert ia("extrusao_saude", inicio="2026-11-03 13:00", fim="2026-11-03 15:00")["extrusoras"][0]["lacunas"] == 1
    r = ia("extrusao_agora")
    assert (r["extrusoras"][0]["codigo"], r["vazoes"][0]["k"]) == ("ext01", 0.11)
    licenciar(chave)                                                     # sem o módulo: nem API nem IA
    assert cliente.get("/api/v1/extrusao/situacao", headers=ro).status_code == 403
    assert "error" in ia("extrusao_agora")
