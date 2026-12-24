"""Extrusora no MES (Fase 2 da extrusão, docs/PLANO_EXTRUSAO.md): kg pela rotação do motor,
paradas e status pela rotação, OEE pela vazão nominal. As contas conferem com as feitas à mão
(aqui e no plano) e com o gabarito do simulador (tools/simular_extrusora.py)."""
import importlib.util
import sys
from datetime import datetime
from pathlib import Path

import pytest

from apoio import C, ingerir, t, todas, um
from app.mes import apontamentos, cadastros, coletor, config, conta, extrusao, ordens, producao, rastreabilidade
from app.mes.db import agora_ms
from app.mes.ingestao import Opcoes, Ponto, processar_maquina
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

MIN = 60_000
HORA = 60 * MIN
A, B = "80001", "80002"


def maquinas(*codigos):
    conta.incluir_maquinas("jkcontrol", [{"label": c, "name": c.upper()} for c in codigos])
    return [cadastros.obter_maquina_por_codigo(c) for c in codigos]


def extrusora(codigo="ext01", fonte="rpm", **parametros):
    """Extrusora com o k padrão do plano: a 1.300 rpm faz 130 kg/h → k = 0,1 (1.200 rpm = 2 kg/min)."""
    (m,) = maquinas(codigo)
    extrusao.configurar_maquina(m["id"], {"tipo": "extrusora", "extr_fonte": fonte, **parametros})
    extrusao.salvar_vazao({"maquina_id": m["id"], "rpm_nominal": 1300, "vazao_nominal_kg_h": 130}, "ana")
    return cadastros.obter_maquina(m["id"])


def rpm(ini, fim, valor, passo_s=10):
    """Leituras de rpm de `ini` a `fim` (inclusive), a cada `passo_s` segundos."""
    return [Ponto(ts, valor) for ts in range(ini, fim + 1, passo_s * 1000)]


def cenario(op1=A, op2=B):
    """13h–15h de uma extrusora, com o que complica a conta:

    13:00–13:29:50  1.200 rpm                          cartão da OP1 às 13:00
    13:30–13:39:50  rosca parada (0 rpm)               parada de 10 min; motivo 41 às 13:32
    13:40–14:19:50  1.200 rpm                          a troca de turno (14h) no meio
    14:19:50–14:23  nenhuma leitura (rede, 190 s)      sem kg — e não é parada
    14:23–15:00     1.200 rpm, mas 0 rpm de 14:30 a 14:30:50 (60 s: não é parada)
                                                       cartão da OP2 às 14:45
    """
    return {
        "rpm": (rpm(t(13), t(13, 29, 50), 1200) + rpm(t(13, 30), t(13, 39, 50), 0)
                + rpm(t(13, 40), t(14, 19, 50), 1200) + rpm(t(14, 23), t(14, 29, 50), 1200)
                + rpm(t(14, 30), t(14, 30, 50), 0) + rpm(t(14, 31), t(15), 1200)),
        "op": [C(t(13), 1, op_rfid=op1), C(t(14, 45), 1, op_rfid=op2)],
        "motivo": [C(t(13, 32), 1, maq_rfid="41")],
    }


def fatia(series, ini, fim):
    return {papel: [p for p in pontos if ini <= p.ts_ms <= fim] for papel, pontos in series.items()}


def retrato(banco, mid):
    """O que a ingestão gravou para a máquina, sem ids nem números de OP (para comparar)."""
    ids = [r["id"] for r in todas(banco, "SELECT DISTINCT o.id, o.numero FROM ordens o JOIN ordem_execucoes e "
                                         "ON e.ordem_id = o.id WHERE e.maquina_id = ? ORDER BY o.numero", mid)]
    op = {None: None, **{oid: i for i, oid in enumerate(ids)}}
    return {
        "minutos": [(r["ts_ms"], r["ref_ms"], r["rotacoes"], r["segundos"], r["rpm_media"], r["fator"], r["pecas"],
                     r["contador"], op[r["ordem_id"]], r["lote_id"] is not None)
                    for r in todas(banco, "SELECT * FROM contagens WHERE maquina_id = ? ORDER BY ts_ms", mid)],
        "lotes": [(lt["codigo"].split(".")[-2], op[lt["ordem_id"]], lt["inicio_ms"], lt["fim_ms"],
                   round(lt["pecas"], 6))
                  for lt in todas(banco, "SELECT * FROM lotes WHERE maquina_id = ? ORDER BY inicio_ms", mid)],
        "paradas": [(p["inicio_ms"], p["sinal_ms"], p["fim_ms"], p["inicio_estimado"], p["motivo_codigo"],
                     p["motivo_ts_ms"])
                    for p in todas(banco, "SELECT * FROM paradas WHERE maquina_id = ? ORDER BY inicio_ms", mid)],
        "sinais": [(s["ts_ms"], s["valor"]) for s in todas(
            banco, "SELECT ts_ms, valor FROM sinais WHERE maquina_id = ? AND variavel = 'parada' ORDER BY ts_ms",
            mid)],
        "execucoes": [(e["inicio_ms"], e["fim_ms"]) for e in todas(
            banco, "SELECT * FROM ordem_execucoes WHERE maquina_id = ? ORDER BY inicio_ms", mid)],
        "ops": [round(ordens.obter(oid)["qtd_produzida"], 6) for oid in ids],
    }


# ---------------------------------------------------------------- contas puras
def test_integra_a_rpm_minuto_a_minuto():
    m0 = t(8)
    assert extrusao.integrar([(m0 + s * 1000, 1200) for s in range(0, 121, 10)], 50) == \
        {m0: (1200.0, 60.0), m0 + MIN: (1200.0, 60.0)}
    assert extrusao.integrar([(m0, 600), (m0 + MIN, 1800)], 50) == {m0: (1200.0, 60.0)}     # rampa: vale a média
    # o trecho que cruza a virada do minuto é repartido pela integral de cada pedaço:
    # 1.000 → 2.000 rpm entre 0:50 e 1:10 = 1.000→1.500 (média 1.250) + 1.500→2.000 (média 1.750)
    assert extrusao.integrar([(m0 + 50_000, 1000), (m0 + 70_000, 2000)], 50) == \
        {m0: (round(1250 / 6, 6), 10.0), m0 + MIN: (round(1750 / 6, 6), 10.0)}
    # uma ponta abaixo da mínima, ou mais de 90 s sem leitura: o trecho não soma
    assert extrusao.integrar([(m0, 1200), (m0 + 10_000, 40), (m0 + 20_000, 1200)], 50) == {}
    assert extrusao.integrar([(m0, 1200), (m0 + 91_000, 1200)], 50) == {}
    assert extrusao.integrar([(m0, 1200), (m0 + 90_000, 1200)], 50) == \
        {m0: (1200.0, 60.0), m0 + MIN: (600.0, 30.0)}
    assert (extrusao.kg_de(0.1, 1200), extrusao.kg_de(None, 1200), extrusao.kg_de(0.1, 0)) == (2.0, 0, 0)


def test_histerese_das_paradas():
    s = lambda seg: t(8) + seg * 1000  # noqa: E731
    acima = [(s(i), 1200) for i in range(0, 60, 10)]
    assert extrusao.transicoes(acima, 50, 120_000, None) == [(s(0), 0)]       # sem histórico: produzia
    assert extrusao.transicoes(acima, 50, 120_000, False) == []
    # abaixo da mínima por 2 min: parou na 1ª leitura abaixo; 110 s abaixo não é parada
    caiu = acima + [(s(60 + i), 30) for i in range(0, 130, 10)]
    assert extrusao.transicoes(caiu, 50, 120_000, False) == [(s(60), 1)]
    assert extrusao.transicoes(caiu[:-1], 50, 120_000, False) == []
    # voltou: só conta depois de 30 s acima (20 s e caiu de novo = continua parada)
    volta = [(s(i), 0) for i in range(0, 60, 10)] + [(s(60), 1200), (s(70), 1200), (s(80), 0)]
    assert extrusao.transicoes(volta, 50, 120_000, True) == []
    assert extrusao.transicoes(volta[:-1] + [(s(90), 1200)], 50, 120_000, True) == [(s(60), 0)]
    # sem leitura depois de cair: vale a última (parada), mesmo que a rede só volte com a rosca girando
    lacuna = [(s(0), 1200), (s(10), 0), (s(300), 1200), (s(310), 1200), (s(330), 1200)]
    assert extrusao.transicoes(lacuna, 50, 120_000, False) == [(s(10), 1), (s(300), 0)]


# ------------------------------------------------------- o cenário feito à mão
def test_kg_pela_rpm_confere_com_a_conta_a_mao(banco):
    ext = extrusora()
    r = ingerir(banco, ext, **cenario())
    # girando (trechos entre leituras ≥ 50 rpm a até 90 s): 13:00–13:29:50 (1.790 s), 13:40–14:19:50 (2.390 s),
    # 14:23–14:29:50 (410 s) e 14:31–15:00 (1.740 s) = 6.330 s × 1.200 rpm = 126.600 rotações × 0,1 ÷ 60 = 211 kg
    assert r.kg == pytest.approx(211.0, abs=1e-4)
    assert r.contagens == 106                                   # minutos com produção: 30 + 40 + 7 + 29
    assert um(banco, "SELECT SUM(rotacoes) FROM contagens WHERE maquina_id = ?", ext["id"]) == pytest.approx(126_600)
    a, b = ordens.obter_por_numero(A), ordens.obter_por_numero(B)
    # OP1 até 14:45 (5.430 s = 181 kg), OP2 depois (900 s = 30 kg); a OP do cartão numa extrusora é em kg
    assert (a["unidade"], b["unidade"], a["origem"]) == ("KG", "KG", "chao")
    assert (a["qtd_produzida"], b["qtd_produzida"]) == (pytest.approx(181.0, abs=1e-4), pytest.approx(30.0, abs=1e-4))
    # lote por OP e turno: a virada das 14h cai na borda do minuto (T1: 2.990 s; T2: 2.440 s)
    lts = {lt["codigo"]: round(lt["pecas"], 4) for lt in todas(banco, "SELECT codigo, pecas FROM lotes")}
    assert lts == {f"{A}.261103.T1.EXT01": 99.6667, f"{A}.261103.T2.EXT01": 81.3333, f"{B}.261103.T2.EXT01": 30.0}
    # uma parada só, no instante real: a lacuna (vale a última leitura) e a queda de 60 s não são parada
    (p,) = todas(banco, "SELECT * FROM paradas WHERE maquina_id = ?", ext["id"])
    assert (p["inicio_ms"], p["fim_ms"], p["inicio_estimado"], p["motivo_codigo"]) == (t(13, 30), t(13, 40), 0, "41")
    # cada minuto guarda as rotações, os segundos girando, a rpm média e o k que usou
    (m,) = todas(banco, "SELECT * FROM contagens WHERE ts_ms = ?", t(13, 1))
    assert (m["ref_ms"], m["rotacoes"], m["segundos"], m["rpm_media"], m["fator"], m["pecas"]) == \
        (t(13, 0, 30), 1200, 60, 1200, 0.1, 2.0)
    (m,) = todas(banco, "SELECT * FROM contagens WHERE ts_ms = ?", t(14, 20))
    assert (m["rotacoes"], m["segundos"], m["pecas"]) == (1000, 50, pytest.approx(1000 * 0.1 / 60))


def test_reprocessar_e_fatiar_nao_mudam_nada(banco):
    e1, e2 = extrusora("ext01"), extrusora("ext02")
    ingerir(banco, e1, **cenario(A, B))
    antes = retrato(banco, e1["id"])
    r = ingerir(banco, e1, **cenario(A, B))
    assert (r.contagens, r.kg, r.paradas_abertas, r.paradas_fechadas, r.ops_criadas) == (0, 0, 0, 0, 0)
    assert retrato(banco, e1["id"]) == antes
    # a outra extrusora recebe a mesma janela em fatias que se sobrepõem (o coletor relê 10 min), cortadas
    # no meio de um minuto, da parada, da lacuna e da queda de 60 s — e no fim ainda tudo de novo
    tudo = cenario("90001", "90002")
    for ini, fim in [(t(13), t(13, 12, 35)), (t(13, 2, 35), t(13, 35)), (t(13, 25), t(14, 21)),
                     (t(14, 11), t(14, 30, 20)), (t(14, 20, 20), t(15)), (t(13), t(15))]:
        ingerir(banco, e2, **fatia(tudo, ini, fim))
    assert retrato(banco, e2["id"]) == antes


def test_oee_do_cenario(banco):
    ext = extrusora()
    ingerir(banco, ext, **cenario())
    rid = apontamentos.apontar_refugo({"maquina_id": ext["id"], "quantidade": "4,22", "motivo": "REBARBA",
                                       "ts": t(14, 50)}, "ana")
    assert um(banco, "SELECT quantidade FROM refugos WHERE id = ?", rid) == 4.22        # kg: com as casas
    (m,) = producao.oee(t(13), t(15), ext["id"])["maquinas"]
    assert (m["tipo"], m["unidade"], m["kg"], m["refugo"]) == ("extrusora", "KG", 211.0, 4.22)
    # disponível: 2 h − 10 min parada; performance: 211 kg ÷ 130 kg/h = 1,623 h ideais em 1 h 50 produzindo
    # (a lacuna e a queda de 60 s não são parada: pesam na performance); qualidade: 206,78 ÷ 211
    assert m["disponibilidade"] == pytest.approx(6600 / 7200)
    assert m["performance"] == pytest.approx(211 / 130 * 3600 / 6600)
    assert m["qualidade"] == pytest.approx(0.98)
    assert m["oee"] == pytest.approx(6600 / 7200 * (211 / 130 * 3600 / 6600) * 0.98)
    assert not m["vazao_estimada"] and not m["sem_ritmo_nominal"]


def test_oee_do_exemplo_do_plano_e_consolidado_com_injetora(banco, maq):
    """O exemplo do plano: turno de 8 h, 1 h parada, 800 kg com 130 kg/h nominais e 24 kg de refugo
    → disponibilidade 87,5%, performance 87,9%, qualidade 97%, OEE 74,6%."""
    ext = extrusora()
    tp = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28", "ciclo_padrao_s": 30, "cavidades": 2})
    oid = ordens.criar({"produto_id": tp, "quantidade": 5000, "maquina_id": maq["id"]}, "ana")
    with banco.get_conn() as c:
        c.execute("INSERT INTO paradas (maquina_id, inicio_ms, fim_ms) VALUES (?, ?, ?)", (ext["id"], t(9), t(10)))
        for m in [m for m in range(480) if not 180 <= m < 240]:             # extrusora: 800 kg em 7 h
            c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, rotacoes, segundos, fator) "
                      "VALUES (?, ?, ?, ?, ?, 60, 0.1)",
                      (ext["id"], t(6) + (m + 1) * MIN, t(6) + m * MIN + 30_000, 800 / 420, 800 / 420 * 600))
        for i in range(60):                                                  # injetora: 1.800 peças em 8 h
            c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, contador, pecas, ordem_id) "
                      "VALUES (?, ?, ?, ?, 30, ?)",
                      (maq["id"], t(6) + (i + 1) * 8 * MIN, t(6) + i * 8 * MIN + 4 * MIN, 30 * (i + 1), oid))
        c.execute("INSERT INTO refugos (maquina_id, ts_ms, quantidade) VALUES (?, ?, 24)", (ext["id"], t(12)))
        c.execute("INSERT INTO refugos (maquina_id, ordem_id, ts_ms, quantidade) VALUES (?, ?, ?, 18)",
                  (maq["id"], oid, t(12)))
    o = producao.oee(t(6), t(14))
    m = {x["codigo"]: x for x in o["maquinas"]}
    e, i = m["ext01"], m["inj01"]
    assert (e["unidade"], e["kg"], e["refugo"]) == ("KG", 800.0, 24)
    assert (e["disponibilidade"], round(e["performance"], 3), e["qualidade"], round(e["oee"], 3)) == \
        (0.875, 0.879, 0.97, 0.746)
    assert (i["unidade"], i["disponibilidade"], i["performance"], i["qualidade"]) == ("PC", 1.0, 0.9375, 0.99)
    # consolidado: tempos somados; a qualidade de cada unidade pesa pelo tempo produzindo das suas máquinas
    g = o["geral"]
    assert g["disponibilidade"] == pytest.approx(54_000 / 57_600)
    assert g["performance"] == pytest.approx((27_000 + 800 / 130 * 3600) / 54_000)
    assert g["qualidade"] == pytest.approx((0.99 * 28_800 + 0.97 * 25_200) / 54_000)
    assert (g["pecas"], g["refugo"], g["kg"], g["refugo_kg"], g["maquinas_com_producao"]) == (1800, 18, 800.0, 24, 2)


def test_sem_vazao_nominal_a_performance_e_estimada(banco):
    (m,) = maquinas("ext01")
    extrusao.configurar_maquina(m["id"], {"tipo": "extrusora"})
    with banco.get_conn() as c:      # minutos já gravados com o k de antes, sem vazão nominal cadastrada
        for i in range(60):
            kg = 2.0 if i % 4 else 1.0                                  # 3/4 dos minutos a 120 kg/h
            c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, rotacoes, segundos, fator) "
                      "VALUES (?, ?, ?, ?, ?, 60, 0.1)", (m["id"], t(8) + (i + 1) * MIN, t(8) + i * MIN + 30_000,
                                                           kg, kg * 600))
    (x,) = producao.oee(t(8), t(9), m["id"])["maquinas"]
    # referência = percentil 80 do kg/h dos minutos (120): 105 kg ÷ 120 kg/h = 52,5 min ideais em 60
    assert x["vazao_estimada"] and x["performance"] == pytest.approx(52.5 / 60)


# ---------------------------------------------------------- totalizador, sem OP
def test_totalizador_de_rotacoes(banco):
    assert extrusao.delta_rotacoes(None, 500, 0, 2000) == (0.0, 0)          # 1ª leitura: só a base
    assert extrusao.delta_rotacoes(1000, 2200, 60, 2000) == (1200.0, 0)
    assert extrusao.delta_rotacoes(5000, 800, 60, 2000) == (800.0, 1)       # o gateway religou e recomeçou do zero
    assert extrusao.delta_rotacoes(5000, 4000, 60, 2000) == (0.0, 2)        # voltou, mas não para perto do zero
    assert extrusao.delta_rotacoes(1000, 4000, 60, 2000) == (0.0, 2)        # mais que 1 min a 2.000 rpm: impossível
    ext = extrusora(fonte="rotacoes", extr_rpm_max=2000)
    valores = [10_000 + 1200 * i for i in range(11)] + [1200, 2400, 90_000, 91_200]      # 8:00 … 8:14
    series = {"rotacoes": [Ponto(t(8, i), v) for i, v in enumerate(valores)], "rpm": rpm(t(8), t(8, 14), 1200),
              "op": [C(t(8), 1, op_rfid=A), C(t(8, 5), 1, op_rfid=B)]}
    r = ingerir(banco, ext, **series)
    assert (r.contagens, r.reinicios_contador, r.saltos_descartados) == (15, 1, 1)
    # cada leitura vai para a OP do meio do intervalo: A até 8:05 (5 × 1.200), B depois (5 × 1.200, + 1.200 do
    # reinício, + 1.200, + 0 do salto, + 1.200) = 6.000 e 9.600 rotações × 0,1 ÷ 60
    assert ordens.obter_por_numero(A)["qtd_produzida"] == pytest.approx(10.0)
    assert ordens.obter_por_numero(B)["qtd_produzida"] == pytest.approx(16.0)
    assert um(banco, "SELECT COUNT(*) FROM contagens WHERE contador IS NULL") == 0      # sem a grade da rpm
    assert ingerir(banco, ext, **series).contagens == 0                              # só-acréscimo
    assert um(banco, "SELECT COUNT(*) FROM paradas") == 0                            # a rpm não parou


def test_producao_sem_op_e_refugo_tambem_sao_kg(banco):
    ext = extrusora()
    ingerir(banco, ext, rpm=rpm(t(8), t(8, 30), 1200))          # 30 min a 1.200 rpm = 36.000 rotações = 60 kg
    (lt,) = todas(banco, "SELECT * FROM lotes WHERE maquina_id = ?", ext["id"])
    assert lt["ordem_id"] is None and lt["pecas"] == pytest.approx(60)
    assert rastreabilidade.genealogia(lt["codigo"])["lote"]["unidade"] == "KG"
    rid = apontamentos.apontar_refugo({"maquina_id": ext["id"], "quantidade": "1,5", "motivo": "REBARBA",
                                       "ts": t(8, 20)}, "ana")
    assert um(banco, "SELECT quantidade FROM refugos WHERE id = ?", rid) == 1.5      # numa injetora: 1 peça
    (m,) = producao.oee(t(8), t(8, 30), ext["id"])["maquinas"]
    assert (m["unidade"], m["kg"], m["refugo"], m["pecas"]) == ("KG", 60.0, 1.5, 0)


# ------------------------------------------------------------------ vazões (k)
def test_k_novo_vale_dali_em_diante_ou_desde_quando_mandar(banco):
    ext = extrusora()
    ingerir(banco, ext, **cenario())
    antes = retrato(banco, ext["id"])
    v = extrusao.salvar_vazao({"maquina_id": ext["id"], "k": "0,12", "rpm_nominal": 1300}, "bia")
    assert (v["k"], v["vazao_nominal_kg_h"], v["revisao"], v["recalculo"]) == (0.12, 156.0, 2, None)
    ingerir(banco, ext, **cenario())                       # reprocessar não refaz o que já foi feito
    assert retrato(banco, ext["id"]) == antes
    ingerir(banco, ext, rpm=rpm(t(15), t(15, 10), 1200))   # o que vem depois usa o k novo
    assert todas(banco, "SELECT fator, pecas FROM contagens WHERE ts_ms = ?", t(15, 5)) == \
        [{"fator": 0.12, "pecas": 2.4}]
    assert ordens.obter_por_numero(B)["qtd_produzida"] == pytest.approx(30 + 24)
    # "aplicar desde 14h": refaz com o k novo o kg gravado desde então (o 1º turno fica como estava)
    r = extrusao.salvar_vazao({"maquina_id": ext["id"], "k": "0,12", "rpm_nominal": 1300, "aplicar_desde": t(14)},
                              "bia")
    assert (r["revisao"], r["recalculo"]) == (2, {"linhas": 56})
    lts = {lt["codigo"]: round(lt["pecas"], 4) for lt in todas(banco, "SELECT codigo, pecas FROM lotes")}
    assert lts == {f"{A}.261103.T1.EXT01": 99.6667, f"{A}.261103.T2.EXT01": 97.6, f"{B}.261103.T2.EXT01": 60.0}
    assert ordens.obter_por_numero(A)["qtd_produzida"] == 197.267                    # kg: 3 casas

    tp = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28"})
    with pytest.raises(ValueError, match="em peças"):
        extrusao.salvar_vazao({"maquina_id": ext["id"], "produto_id": tp, "k": 0.1}, "bia")
    (inj,) = maquinas("inj09")
    with pytest.raises(ValueError, match="não está cadastrada como extrusora"):
        extrusao.salvar_vazao({"maquina_id": inj["id"], "k": 0.1}, "bia")
    with pytest.raises(ValueError, match="ponto de referência"):
        extrusao.salvar_vazao({"maquina_id": ext["id"], "rpm_nominal": 1300}, "bia")


def test_op_iniciada_pela_tela_retroativa_usa_o_k_do_produto(banco):
    ext = extrusora()
    pid = cadastros.salvar_produto({"codigo": "TB50", "descricao": "Tubo PEAD 50 mm", "unidade": "kg"})
    extrusao.salvar_vazao({"maquina_id": ext["id"], "produto_id": pid, "rpm_nominal": 1100,
                           "vazao_nominal_kg_h": 154}, "ana")                     # k = 0,14
    ingerir(banco, ext, rpm=rpm(t(8), t(8, 30), 1200))          # sem OP: k padrão (0,1) → 60 kg
    assert um(banco, "SELECT SUM(pecas) FROM contagens") == pytest.approx(60)
    oid = ordens.criar({"produto_id": pid, "quantidade": 500, "maquina_id": ext["id"]}, "ana")
    ordens.iniciar(oid, "ana", ext["id"], inicio_ms=t(8))
    # as linhas passam para a OP e o kg usa o k do TB50: 36.000 rotações × 0,14 ÷ 60 = 84 kg
    assert ordens.obter(oid)["qtd_produzida"] == pytest.approx(84.0)
    assert um(banco, "SELECT SUM(pecas) FROM lotes") == pytest.approx(84.0)
    assert um(banco, "SELECT COUNT(*) FROM contagens WHERE ordem_id IS NULL AND pecas > 0") == 0
    # OP de produto em peças não roda numa extrusora pela tela
    tp = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28", "ciclo_padrao_s": 30})
    op_pc = ordens.criar({"produto_id": tp, "quantidade": 100}, "ana")
    with pytest.raises(ValueError, match="extrusora"):
        ordens.iniciar(op_pc, "ana", ext["id"], inicio_ms=t(9), substituir="pausar")


# --------------------------------------------------------------- status e coleta
def test_status_da_extrusora_pela_rpm(banco):
    e1, e2, e3, e4 = (extrusora(f"ext0{i}") for i in range(1, 5))
    agora = agora_ms()
    ingerir(banco, e1, agora=agora, rpm=rpm(agora - 5 * MIN, agora - 20_000, 1250))
    ingerir(banco, e2, agora=agora, rpm=rpm(agora - 5 * MIN, agora - 40_000, 1250) + rpm(agora - 30_000, agora, 0))
    ingerir(banco, e3, agora=agora, rpm=rpm(agora - 9 * MIN, agora - 5 * MIN, 1250) + rpm(agora - 290_000, agora, 0))
    ingerir(banco, e4, agora=agora, rpm=rpm(agora - 30 * MIN, agora - 10 * MIN, 1250))
    st = {m["codigo"]: m for m in producao.estado_maquinas()}
    assert [st[f"ext0{i}"]["status"] for i in range(1, 5)] == ["produzindo", "ociosa", "parada", "sem_dados"]
    x = st["ext01"]["extrusora"]
    assert (st["ext01"]["tipo"], x["rpm"], x["kg_h"], x["k"], x["recente"]) == ("extrusora", 1250, 125.0, 0.1, True)
    assert st["ext02"]["extrusora"]["kg_h"] == 0                  # abaixo da mínima: não está saindo nada


def test_parada_que_ja_vinha_de_antes_da_coleta(banco):
    ext = extrusora(extr_rpm_min=80, extr_parada_min_s=300)
    # a coleta começa com a rosca parada (início real desconhecido); gira 10 s e para de novo; volta às 8:15.
    # 40 rpm (abaixo da mínima de 80) é parada; uma queda de 4 min às 8:30 não chega aos 5 min configurados
    ingerir(banco, ext, rpm=rpm(t(8), t(8, 9, 50), 40) + rpm(t(8, 10), t(8, 10, 10), 1200)
            + rpm(t(8, 10, 20), t(8, 14, 50), 0) + rpm(t(8, 15), t(8, 29, 50), 1200)
            + rpm(t(8, 30), t(8, 33, 50), 0) + rpm(t(8, 34), t(8, 40), 1200))
    (p,) = todas(banco, "SELECT * FROM paradas")
    assert (p["inicio_ms"], p["fim_ms"], p["inicio_estimado"]) == (t(8), t(8, 15), 1)


def test_coleta_pede_a_cada_tipo_so_o_que_ele_usa(banco, maq):
    variaveis = Opcoes().variaveis
    injetoras = [cadastros.obter_maquina_por_codigo(c) for c in ("inj01", "inj02")]
    # sem extrusora, a consulta à plataforma é a de antes (as variáveis da extrusora ficam de fora)
    assert coletor.variaveis_da_passada(injetoras, variaveis) == \
        {p: lb for p, lb in variaveis.items() if p not in ("rpm", "rotacoes", "corrente")}
    ext = extrusora()
    # o refugo digitado na tela da máquina vale para os dois tipos
    assert coletor.papeis_da_maquina(ext) == {"rpm", "op", "motivo", "funcionario", "qualidade", "refugo"}
    assert set(coletor.variaveis_da_passada([ext], variaveis)) == {"rpm", "op", "motivo", "funcionario",
                                                                  "qualidade", "refugo"}
    extrusao.configurar_maquina(ext["id"], {"extr_fonte": "rotacoes"})
    ext = cadastros.obter_maquina(ext["id"])
    assert "rotacoes" in coletor.papeis_da_maquina(ext)
    assert coletor.variaveis_da_passada(injetoras + [ext], variaveis) == \
        {p: lb for p, lb in variaveis.items() if p != "corrente"}
    # a corrente do motor só com carga mínima (Fase 3: rosca em vazio)
    extrusao.configurar_maquina(ext["id"], {"extr_carga_min": 8})
    assert coletor.variaveis_da_passada(injetoras + [cadastros.obter_maquina(ext["id"])], variaveis) == variaveis


def test_dispositivo_com_rotacao_entra_como_extrusora_com_o_modulo(banco, chave):
    agora = agora_ms()
    dispositivos = [{"label": d, "name": d, "leituras": leituras} for d, leituras in {
        "ext01": {"rpm": agora}, "ext02": {"rpm": agora, "rotacoes": agora}, "inj01": {"ciclo": agora, "rpm": agora},
        "antiga": {"rpm": agora}, "editada": {"rpm": agora}, "porta": {"aberta": agora}}.items()]

    def tipos():
        return [conta._reconhecer(d["leituras"], conta._sinais(config.todas()))[0] for d in dispositivos]
    licenciar(chave)                                           # sem o módulo, rotação não diz nada
    assert tipos() == ["", "", "injetora", "", "", ""]
    licenciar(chave, "extrusao")
    assert tipos() == ["rpm", "rotacoes", "injetora", "rpm", "rpm", ""]

    with banco.get_conn() as c:      # guardadas inativas; uma o gestor já tinha marcado como injetora
        c.executemany("INSERT INTO maquinas (plataforma, codigo, nome, ativo, criado_ms, atualizado_ms) "
                      "VALUES ('jkcontrol', ?, ?, 0, 5, ?)", [("antiga", "antiga", 5), ("editada", "editada", 9)])
    assert len(conta.incluir_maquinas("jkcontrol", dispositivos[:5])) == 5
    assert {m["codigo"]: (m["tipo"], m["extr_fonte"], m["ativo"]) for m in cadastros.listar_maquinas()} == {
        "ext01": ("extrusora", "rpm", 1), "ext02": ("extrusora", "rotacoes", 1), "inj01": ("injetora", "rpm", 1),
        "antiga": ("extrusora", "rpm", 1), "editada": ("injetora", "rpm", 1)}


def test_o_que_a_extrusora_girou_fora_do_mes_nao_vira_kg(banco):
    """A última leitura de antes do histórico só diz de onde o totalizador parte."""
    ext = extrusora(fonte="rotacoes")

    def passar(*pontos, **opcoes):
        with banco.get_conn() as c:
            return processar_maquina(c, ext, {"rotacoes": [Ponto(*p) for p in pontos]}, Opcoes(), [], t(12, dia=21), **opcoes).kg
    assert passar((t(8), 1000), (t(8, 1), 2200)) == pytest.approx(2)
    assert passar((t(7, dia=20), 900_000), so_base=True) == 0
    assert passar((t(8, dia=20), 900_600)) == pytest.approx(1)


def test_api_e_licenca(cliente, banco, chave):
    (m,) = maquinas("ext01")
    gest = como(cliente, "gest")
    licenciar(chave)                                           # licença sem o módulo
    assert gest.get("/api/mes/extrusao/maquinas").status_code == 403
    licenciar(chave, "extrusao")
    r = gest.post(f"/api/mes/extrusao/maquinas/{m['id']}", json={"tipo": "extrusora", "extr_rpm_min": "80"})
    assert r.status_code == 200 and (r.json()["tipo"], r.json()["extr_rpm_min"]) == ("extrusora", 80)
    assert gest.post(f"/api/mes/extrusao/maquinas/{m['id']}", json={"tipo": "torno"}).status_code == 400
    assert gest.post("/api/mes/extrusao/maquinas/9999", json={"tipo": "injetora"}).status_code == 404
    v = gest.post("/api/mes/extrusao/vazoes", json={"maquina_id": m["id"], "rpm_nominal": 1300,
                                                    "vazao_nominal_kg_h": "130"})
    assert v.status_code == 200 and v.json()["k"] == 0.1
    dados = gest.get("/api/mes/extrusao/maquinas").json()
    assert [x["k"] for x in dados["vazoes"]] == [0.1] and dados["padroes"]["extr_rpm_min"] == 50
    assert como(cliente, "oper").get("/api/mes/extrusao/maquinas").status_code == 403    # sem a permissão
    assert como(cliente, "supe").get("/api/mes/extrusao/maquinas").status_code == 200    # supervisor: tem
    gest = como(cliente, "gest")
    assert gest.delete(f"/api/mes/extrusao/vazoes/{v.json()['id']}").status_code == 200
    assert gest.delete(f"/api/mes/extrusao/vazoes/{v.json()['id']}").status_code == 404


# ------------------------------------------------------------- simulador
def _simulador():
    caminho = Path(__file__).resolve().parent.parent / "tools" / "simular_extrusora.py"
    spec = importlib.util.spec_from_file_location("simular_extrusora_teste", caminho)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod                     # as dataclasses do simulador procuram o módulo aqui
    spec.loader.exec_module(mod)
    return mod


def test_confere_com_o_gabarito_do_simulador(banco):
    """16 h da extrusora fictícia (02/12, 6h–22h, longe da queda de rede do dia), ingeridas em fatias de
    6 h que se sobrepõem 10 min, como faz o coletor. As paradas saem no instante exato e o kg de cada OP
    bate com k nominal × rotações reais do gabarito; a diferença é só o trecho entre a última leitura
    girando e a primeira parada (e vice-versa), que não soma — ~150 rotações por parada."""
    sim = _simulador()
    origem = int(datetime(2026, 12, 1, tzinfo=sim.FUSO).timestamp() * 1000)
    desde, ate = origem + 30 * HORA, origem + 46 * HORA
    ext = extrusora()
    pids = {cod: cadastros.salvar_produto({"codigo": cod, "descricao": p.nome, "unidade": "kg"})
            for cod, p in sim.PRODUTOS.items()}
    for cod, p in sim.PRODUTOS.items():
        extrusao.salvar_vazao({"maquina_id": ext["id"], "produto_id": pids[cod], "k": p.k, "rpm_nominal": p.rpm}, "a")

    x = sim.Extrusora(origem, sim.SEMENTE)
    x.janela_ms = desde
    while x.t + sim.PASSO_MS <= desde:
        x.avancar()
    contexto = x.cartoes_vigentes()                     # os cartões de antes da janela que ainda valem
    pacotes = []
    while x.t < ate:
        pacotes += [p for p in x.avancar() if desde < p.ts <= ate]
    g = sim.montar_gabarito(x, "ext01", origem, desde, ate, pacotes)
    assert not g["quedas_de_rede"] and len(g["ops"]) >= 3 and len(g["paradas"]) >= 5
    for op in g["ops"]:                                 # as OPs vêm do PCP com o produto; o cartão dá a partida
        ordens.criar({"numero": op["op"], "produto_id": pids[op["produto"]], "quantidade": op["meta_kg"],
                      "maquina_id": ext["id"]}, "pcp")

    papel = {"rpm": "rpm", "op_rfid": "op", "maq_rfid": "motivo", "fun_rfid": "funcionario", "quali_rfid": "qualidade"}
    series = {p: [] for p in papel.values()}
    for pac in contexto + pacotes:
        for var, (valor, ctx) in pac.variaveis.items():
            if var in papel:
                series[papel[var]].append(Ponto(pac.ts, valor, ctx or None))
    inicio = min([desde] + [p.ts for p in contexto])

    def ingerir_em_fatias():
        for ini, fim in [(inicio, desde + 6 * HORA), (desde + 6 * HORA - 10 * MIN, desde + 12 * HORA),
                         (desde + 12 * HORA - 10 * MIN, ate)]:
            ingerir(banco, ext, agora=ate + 15 * MIN, **fatia(series, ini, fim))

    ingerir_em_fatias()
    ms = lambda s: int(datetime.fromisoformat(s).timestamp() * 1000) if s else None  # noqa: E731
    # paradas que começaram e acabaram na janela: da rosca parada à rosca girando de novo, com o motivo do cartão
    esperadas = {(ms(p["rosca_parou"]), ms(p["fim"])): (p["codigo"] if p["cartao"] else None) for p in g["paradas"]
                 if ms(p["rosca_parou"]) > desde and p["fim"] and ms(p["fim"]) <= ate - MIN}
    nossas = {(p["inicio_ms"], p["fim_ms"]): p["motivo_codigo"] for p in todas(banco, "SELECT * FROM paradas")}
    assert {k: nossas.get(k, "faltou") for k in esperadas} == esperadas
    sobras = [k for k in nossas if k not in esperadas]
    assert all(fim is None or fim > ate - MIN or ini <= desde + 3 * MIN for ini, fim in sobras), sobras
    # kg de cada OP × gabarito (k nominal × rotações reais na janela)
    for op in g["ops"]:
        nosso = ordens.obter_por_numero(op["op"])["qtd_produzida"]
        esperado = op["kg_pelo_k_nominal"]
        assert nosso <= esperado + 0.2 and nosso == pytest.approx(esperado, rel=0.005, abs=1.0), op["op"]
    total = sum(ordens.obter_por_numero(op["op"])["qtd_produzida"] for op in g["ops"])
    assert total == pytest.approx(g["totais"]["kg_pelo_k_nominal"], rel=0.003)
    # e reprocessar a janela inteira não muda nada
    antes = retrato(banco, ext["id"])
    ingerir_em_fatias()
    assert retrato(banco, ext["id"]) == antes


def test_cliente_jkcontrol_nao_perde_o_comeco_da_janela_cortada():
    """A rota de histórico do NEXUS CORE devolve só as `limit` leituras mais recentes da janela
    (limites inclusivos, ao segundo) e avisa com `truncated` se pedirem `withMeta`. O coletor pede a
    janela inteira: o cliente divide ao meio até caber e junta as metades sem repetir a fronteira.
    As outras telas (/live, relatórios) continuam com uma requisição e as mais recentes."""
    import asyncio

    from app.clients.nexus import NexusCoreClient, _parse_ts

    ini = t(0, 13)
    leituras = [ini + i * 10_000 for i in range(720)]          # 2 h de rpm a cada 10 s
    pedidos = []

    async def api(url, params=None):
        a, b = _parse_ts(params["startDate"]), _parse_ts(params["endDate"])
        janela = [ts for ts in leituras if a <= ts <= b]
        pedidos.append(params)
        dados = [{"timestamp": ts, "value": 1200, "context": {}} for ts in janela[-params["limit"]:]]
        if not params.get("withMeta"):
            return dados
        return {"data": dados, "truncated": len(janela) > params["limit"], "limit": params["limit"]}

    cli = NexusCoreClient("https://nexus.exemplo", "ag_teste")
    cli._get = api
    pontos = asyncio.run(cli.get_values_completos("ext01", "rpm", ini, ini + 2 * HORA, page_size=100))
    assert [p.timestamp_ms for p in pontos] == leituras
    assert 1 < len(pedidos) <= 15                               # 720 → 2 × 361 → 4 × 181 → 8 × 91
    pedidos.clear()
    pontos = asyncio.run(cli.get_values("ext01", "rpm", ini, ini + 2 * HORA, page_size=100))
    assert [p.timestamp_ms for p in pontos] == leituras[-100:] and len(pedidos) == 1
    assert "withMeta" not in pedidos[0]                         # o pedido de sempre

    # a plataforma local de antes da v3.10 não conhece `withMeta`: devolve a lista cortada e não avisa
    async def versao_antiga(url, params=None):
        return await api(url, {k: v for k, v in params.items() if k != "withMeta"})

    cli._get = versao_antiga
    pontos = asyncio.run(cli.get_values_completos("ext01", "rpm", ini, ini + 2 * HORA, page_size=100))
    assert [p.timestamp_ms for p in pontos] == leituras
