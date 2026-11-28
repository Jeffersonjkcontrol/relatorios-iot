"""Produção por operador: períodos no posto pelo cartão RFID, indicadores por
operador/máquina/dia, habilitação com alerta, tela, permissões e API."""
from datetime import date, timedelta

import pytest

from app import cadastros as legenda
from app.mes import cadastros, operadores, ordens, tempo
from app.mes.cadastros import salvar_produto
from app.mes.db import agora_ms
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

MIN = 60_000
HORA = 3_600_000


def _cartao(c, maquina_id, ts, codigo):
    c.execute("INSERT INTO sinais (maquina_id, variavel, ts_ms, codigo) VALUES (?, 'funcionario', ?, ?)",
              (maquina_id, ts, codigo))


def _pecas(c, maquina_id, ts, pecas, oid=None):
    c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, ordem_id) VALUES (?, ?, ?, ?, ?)",
              (maquina_id, ts, ts, pecas, oid))


@pytest.fixture()
def cena(banco, maq, monkeypatch):
    """inj01: Ana (101) bate às t0 e de novo às t0+2h, Bruno (202) assume às t0+4h.
    inj02: Ana bate às t0+1h (cuida das duas). Sem turnos: teto de 12 h."""
    monkeypatch.setattr(operadores.cadastros, "turnos_ativos", lambda: [])
    legenda.create_codigo("funcionario", "101", "Ana")
    inj2 = cadastros.obter_maquina_por_codigo("inj02")
    pid = salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28"})
    oid = ordens.criar({"produto_id": pid, "quantidade": 1000}, "ana")
    agora = agora_ms()
    t0 = agora - 10 * HORA
    with banco.get_conn() as c:
        c.execute("UPDATE ordens SET ciclo_padrao_s = 10, cavidades = 2 WHERE id = ?", (oid,))
        _cartao(c, maq["id"], t0, "101")
        _cartao(c, maq["id"], t0 + 2 * HORA, "101")
        _cartao(c, maq["id"], t0 + 4 * HORA, "202")
        _cartao(c, inj2["id"], t0 + HORA, "101")
        _pecas(c, maq["id"], t0 + 30 * MIN, 100, oid)
        _pecas(c, maq["id"], t0 + 3 * HORA, 200, oid)
        _pecas(c, maq["id"], t0 + 5 * HORA, 300, oid)
        _pecas(c, maq["id"], t0 - 30 * MIN, 50)                       # antes de qualquer cartão
        c.execute("INSERT INTO refugos (maquina_id, ordem_id, ts_ms, quantidade) VALUES (?, ?, ?, ?)",
                  (maq["id"], oid, t0 + 5 * HORA, 10))
        c.execute("INSERT INTO paradas (maquina_id, inicio_ms, fim_ms) VALUES (?, ?, ?)",
                  (maq["id"], t0 + HORA, t0 + HORA + 30 * MIN))
    return {"t0": t0, "agora": agora, "inj1": maq["id"], "inj2": inj2["id"]}


def test_periodos_e_indicadores(cena):
    t0 = cena["t0"]
    rel = operadores.relatorio(t0 - HORA, cena["agora"] + HORA)
    per = sorted((p["maquina_id"], p["codigo"], p["inicio"] - t0, p["aberto"]) for p in rel["periodos"])
    # a 2ª batida da Ana emenda; a do Bruno encerra a dela; batida na inj02 não encerra a da inj01
    assert per == sorted([(cena["inj1"], "101", 0, False), (cena["inj1"], "202", 4 * HORA, True),
                          (cena["inj2"], "101", HORA, True)])
    ops = {o["codigo"]: o for o in rel["operadores"]}
    ana, bruno = ops["101"], ops["202"]
    assert (ana["nome"], ana["maquinas"], ana["pecas"], ana["refugo"]) == ("Ana", 2, 300, 0)
    assert abs(ana["posto_s"] - 13 * 3600) <= 2 and ana["parado_s"] == 1800 and ana["paradas"] == 1
    inj1 = next(m for m in ana["por_maquina"] if m["maquina_id"] == cena["inj1"])
    # tempo-padrão 300 × 10 s ÷ 2 cav = 1500 s; tempo útil 4 h − 30 min
    assert inj1["desempenho"] == round(1500 / (4 * 3600 - 1800), 4)
    assert (bruno["nome"], bruno["cadastrado"], bruno["pecas"], bruno["refugo"], bruno["refugo_pct"]) == \
        ("", False, 300, 10, 3.33)
    g = rel["geral"]
    assert (g["pecas_total"], g["pecas"], g["pecas_sem_operador"]) == (650, 600, 50)
    assert g["cobertura_pct"] == 92.3 and g["checa_habilitacao"] is False
    assert all(p["habilitado"] is None for p in rel["periodos"])
    # filtros: máquina e operador
    assert {o["codigo"] for o in operadores.relatorio(t0 - HORA, cena["agora"], cena["inj2"])["operadores"]} == {"101"}
    assert [o["codigo"] for o in operadores.relatorio(t0 - HORA, cena["agora"], funcionario="202")["operadores"]] == ["202"]
    csv = operadores.csv_relatorio(rel)
    assert csv.splitlines()[0].startswith("codigo;operador;maquinas") and "202;;1" in csv


def test_habilitacao_e_alertas(cena):
    agora = operadores.agora_nas_maquinas()
    assert {(p["maquina_id"], p["codigo"]) for p in agora["postos"]} == {(cena["inj1"], "202"), (cena["inj2"], "101")}
    assert agora["alertas"] == [] and agora["checa_habilitacao"] is False      # nada cadastrado = checagem desligada

    operadores.salvar_habilitacao({"funcionario_codigo": "101", "maquinas": [cena["inj1"]]}, "sup")
    agora = operadores.agora_nas_maquinas()
    assert {(a["maquina_id"], a["codigo"]) for a in agora["alertas"]} == {(cena["inj1"], "202"), (cena["inj2"], "101")}
    rel = operadores.relatorio(cena["t0"] - HORA, cena["agora"])
    assert {(p["maquina_id"], p["codigo"]): p["habilitado"] for p in rel["periodos"]} == {
        (cena["inj1"], "101"): True, (cena["inj1"], "202"): False, (cena["inj2"], "101"): False}
    assert {o["codigo"]: o["sem_habilitacao"] for o in rel["operadores"]} == {"101": 1, "202": 1}

    ontem = (date.today() - timedelta(days=1)).isoformat()
    operadores.salvar_habilitacao({"funcionario_codigo": "202", "maquina_id": None, "valida_ate": ontem})
    habs = {h["funcionario_codigo"]: h for h in operadores.listar_habilitacoes()}
    assert habs["202"]["situacao"] == "vencida" and habs["202"]["maquina_nome"] is None
    assert (cena["inj1"], "202") in {(a["maquina_id"], a["codigo"]) for a in operadores.agora_nas_maquinas()["alertas"]}
    # salvar de novo a mesma regra atualiza em vez de duplicar
    futuro = (date.today() + timedelta(days=10)).isoformat()
    operadores.salvar_habilitacao({"funcionario_codigo": "202", "maquinas": [None], "valida_ate": futuro})
    habs = [h for h in operadores.listar_habilitacoes() if h["funcionario_codigo"] == "202"]
    assert len(habs) == 1 and habs[0]["situacao"] == "vencendo"
    agora = operadores.agora_nas_maquinas()
    assert {a["codigo"] for a in agora["alertas"]} == {"101"}
    assert [h["funcionario_codigo"] for h in agora["habilitacoes_vencendo"]] == ["202"]

    operadores.excluir_habilitacao(habs[0]["id"])
    with pytest.raises(ValueError):
        operadores.excluir_habilitacao(habs[0]["id"])
    with pytest.raises(ValueError, match="cartão"):
        operadores.salvar_habilitacao({"funcionario_codigo": " ", "maquinas": [None]})
    with pytest.raises(ValueError, match="Máquina"):
        operadores.salvar_habilitacao({"funcionario_codigo": "101", "maquinas": [9999]})


def test_periodo_termina_no_fim_do_turno():
    t1 = tempo.Turno("T1", "Turno 1", 6 * 60, 14 * 60, frozenset(range(7)))
    t3 = tempo.Turno("T3", "Turno 3", 22 * 60, 6 * 60, frozenset(range(7)))
    assert operadores._limite_turno(tempo.parse_local("2026-11-20T13:00"), [t1, t3]) == tempo.parse_local("2026-11-20T14:00")
    # batida até 1 h antes conta para o turno que vai começar
    assert operadores._limite_turno(tempo.parse_local("2026-11-20T05:30"), [t1]) == tempo.parse_local("2026-11-20T14:00")
    # turno que cruza a meia-noite
    assert operadores._limite_turno(tempo.parse_local("2026-11-20T23:00"), [t1, t3]) == tempo.parse_local("2026-11-21T06:00")
    # fora de turno: teto de 12 h
    ts = tempo.parse_local("2026-11-20T16:00")
    assert operadores._limite_turno(ts, [t1]) == ts + 12 * HORA
    assert operadores._limite_turno(ts, []) == ts + 12 * HORA


def test_tela_permissoes_e_api(cliente, cena, chave):
    from app.mes import integracao
    c = como(cliente, "gest")
    assert c.get("/api/mes/operadores").status_code == 403                 # módulo não contratado
    assert 'data-aba="operadores"' not in c.get("/mes").text
    licenciar(chave, "mao_obra")
    assert 'data-aba="operadores"' in c.get("/mes").text
    r = c.get("/api/mes/operadores?periodo=hoje").json()
    assert "operadores" in r and r["periodo"]["rotulo"]
    assert c.get("/api/mes/operadores.csv?periodo=7d").text.lstrip("﻿").startswith("codigo;")
    assert c.post("/api/mes/operadores/habilitacoes",
                  json={"funcionario_codigo": "101", "maquinas": [None]}).status_code == 200
    habs = c.get("/api/mes/operadores/habilitacoes").json()
    assert habs[0]["funcionario"] == "Ana"
    assert c.get("/api/mes/operadores/agora").json()["checa_habilitacao"] is True

    o = como(cliente, "oper")                                           # operador não vê por padrão
    assert o.get("/api/mes/operadores").status_code == 403
    assert 'data-aba="operadores"' not in o.get("/mes").text
    s = como(cliente, "supe")
    assert s.get("/api/mes/operadores").status_code == 200
    assert s.delete(f"/api/mes/operadores/habilitacoes/{habs[0]['id']}").status_code == 200

    k = integracao.criar_chave("erp", "ro")["chave"]
    cliente.cookies.clear()
    v1 = cliente.get("/api/v1/operadores?periodo=7d", headers={"X-API-Key": k})
    assert v1.status_code == 200 and {o["codigo"] for o in v1.json()["operadores"]} == {"101", "202"}
