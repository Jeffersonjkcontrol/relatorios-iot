"""Manutenção: motivos de falha, MTBF/MTTR a partir das paradas, ordens de serviço
(abrir ligada à parada, atender, concluir, cancelar), planos de preventiva por máquina,
preventiva de molde com histórico, telas, permissões e API."""
import json

import pytest

from apoio import t, todas, um
from app import cadastros as legenda
from app.mes import cadastros, integracao, manutencao
from app.mes.db import agora_ms
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

DIA = 86_400_000


@pytest.fixture()
def cena(banco, maq, chave):
    licenciar(chave, "manutencao")
    legenda.create_codigo("motivo", "11", "Quebra do cilindro", categoria="mecânica", classe="parada")
    legenda.create_codigo("motivo", "12", "Falta de material", categoria="material", classe="parada")
    legenda.create_codigo("motivo", "13", "Resistência queimada", categoria="Elétrica", classe="parada")
    legenda.create_codigo("motivo", "20", "Troca de molde", classe="setup")
    with banco.get_conn() as c:
        c.execute("INSERT INTO webhooks (nome, url, eventos, criado_ms) VALUES ('erp', 'http://erp/h', "
                  "'manutencao.os_aberta,manutencao.os_concluida', 0)")
    return {"maq": maq, "maq2": cadastros.obter_maquina_por_codigo("inj02")}


def _parada(banco, maquina_id, ini, fim, motivo):
    with banco.get_conn() as c:
        return c.execute("INSERT INTO paradas (maquina_id, inicio_ms, fim_ms, motivo_codigo) VALUES (?, ?, ?, ?)",
                         (maquina_id, ini, fim, motivo)).lastrowid


def _eventos(banco):
    return [(e["evento"], json.loads(e["payload"])["dados"]) for e in
            todas(banco, "SELECT evento, payload FROM webhook_entregas ORDER BY id")]


def test_motivos_de_falha_sugeridos_e_definidos(banco, cena):
    m = manutencao.listar_motivos_falha()
    assert m["definido"] is False
    assert {x["codigo"]: x["falha"] for x in m["motivos"]} == {"11": True, "12": False, "13": True}   # setup fica de fora
    assert manutencao.salvar_motivos_falha(["11", "12"]) == ["11", "12"]
    falha, definido = manutencao.motivos_falha()
    assert (falha, definido) == ({"11", "12"}, True)
    with pytest.raises(ValueError, match="não são parada"):
        manutencao.salvar_motivos_falha(["20"])                 # setup não é falha
    with pytest.raises(ValueError, match="não são parada"):
        manutencao.salvar_motivos_falha(["99"])
    assert manutencao.salvar_motivos_falha([]) == []              # lista vazia é uma escolha (nenhum)
    assert manutencao.motivos_falha() == (set(), True)


def test_mtbf_mttr_e_tempo_parado_por_falha(banco, cena):
    mid = cena["maq"]["id"]
    with banco.get_conn() as c:                                 # o MES acompanha a máquina desde o começo do dia
        c.execute("INSERT INTO sinais (maquina_id, variavel, ts_ms, valor) VALUES (?, 'parada', ?, 0)", (mid, t(0)))
    _parada(banco, mid, t(8), t(8, 30), "11")                   # falha 30 min
    _parada(banco, mid, t(14), t(15), "13")                     # falha 60 min
    _parada(banco, mid, t(10), t(10, 20), "20")                 # setup: não é falha, mas sai do tempo em operação
    _parada(banco, mid, t(16), t(16, 5), None)                  # sem motivo: avisada à parte
    _parada(banco, mid, t(18), t(18, 10), "12")                 # falta de material: não é falha
    d = manutencao.indicadores(t(0), t(24))
    linha = next(x for x in d["maquinas"] if x["maquina_id"] == mid)
    parado = (30 + 60 + 20 + 5 + 10) * 60
    assert linha["falhas"] == 2 and linha["parado_falha_s"] == 5400
    assert linha["mttr_s"] == 2700
    assert linha["mtbf_s"] == (86400 - parado) // 2
    assert linha["pct_falha"] == round(5400 / 86400 * 100, 1)
    assert d["geral"]["paradas_sem_motivo"] == 1 and d["geral"]["motivos_definidos"] is False
    assert [x["codigo"] for x in d["motivos"]] == ["13", "11"]
    assert all(x["maquina_id"] != cena["maq2"]["id"] for x in d["maquinas"])     # sem produção nem falha: fora

    # falha que começou antes do período: o tempo conta, a falha não
    d = manutencao.indicadores(t(8, 15), t(24))
    linha = next(x for x in d["maquinas"] if x["maquina_id"] == mid)
    assert linha["falhas"] == 1 and linha["parado_falha_s"] == 15 * 60 + 3600
    # parada em andamento: é falha, mas fica fora do MTTR
    _parada(banco, cena["maq2"]["id"], t(20), None, "11")
    d = manutencao.indicadores(t(0), t(24))
    l2 = next(x for x in d["maquinas"] if x["maquina_id"] == cena["maq2"]["id"])
    assert l2["falhas"] == 1 and l2["mttr_s"] is None and l2["parado_falha_s"] == 4 * 3600
    assert len(manutencao.falhas_sem_os(t(0), t(24))) == 3


def test_os_corretiva_ligada_a_parada(banco, cena):
    mid = cena["maq"]["id"]
    agora = agora_ms()
    pid = _parada(banco, mid, agora - 10 * 60_000, None, "11")     # parada agora
    with pytest.raises(ValueError, match="problema"):
        manutencao.abrir_os({"maquina_id": mid, "problema": "  "}, "joao")
    with pytest.raises(ValueError, match="máquina ou o molde"):
        manutencao.abrir_os({"problema": "barulho"}, "joao")
    o = manutencao.abrir_os({"maquina_id": mid, "problema": "Vazamento de óleo no cilindro", "prioridade": "urgente"}, "joao")
    assert (o["parada_id"], o["situacao"], o["solicitante"], o["tipo"]) == (pid, "aberta", "joao", "corretiva")
    assert o["parada_motivo_nome"] == "Quebra do cilindro"
    assert manutencao.falhas_sem_os(agora - DIA, agora + 60_000) == []        # a parada já tem OS
    with pytest.raises(ValueError, match="já tem a OS"):
        manutencao.abrir_os({"parada_id": pid, "problema": "outra"}, "ana")
    # outra OS com a máquina parada: abre, mas sem ligar (a parada já tem OS)
    o2 = manutencao.abrir_os({"maquina_id": mid, "problema": "Lâmpada do painel"}, "ana")
    assert o2["parada_id"] is None
    assert manutencao.alertas()["urgentes"][0]["id"] == o["id"]
    assert [x["id"] for x in manutencao.listar_os("abertas")] == [o["id"], o2["id"]]   # urgente primeiro

    o = manutencao.iniciar_os(o["id"], {}, "carlos")
    assert o["situacao"] == "em_andamento" and o["responsavel"] == "carlos" and o["inicio_ms"]
    with pytest.raises(ValueError, match="Só OS aberta"):
        manutencao.iniciar_os(o["id"], {}, "carlos")
    with pytest.raises(ValueError, match="serviço feito"):
        manutencao.concluir_os(o["id"], {"servico": ""}, "carlos")
    o = manutencao.concluir_os(o["id"], {"servico": "Trocados os anéis de vedação", "causa": "hidráulica",
                                         "pecas": "2 anéis 40 mm"}, "carlos")
    assert o["situacao"] == "concluida" and o["fim_ms"] >= o["inicio_ms"] and o["atendimento_s"] is not None
    with pytest.raises(ValueError, match="já está concluída"):
        manutencao.cancelar_os(o["id"], {"motivo": "engano"}, "ana")
    o = manutencao.atualizar_os(o["id"], {"pecas": "2 anéis 40 mm, 1 L de óleo"}, "carlos")
    assert o["pecas"].endswith("óleo")
    with pytest.raises(ValueError, match="precisa do serviço"):
        manutencao.atualizar_os(o["id"], {"servico": ""}, "carlos")

    with pytest.raises(ValueError, match="motivo do cancelamento"):
        manutencao.cancelar_os(o2["id"], {}, "ana")
    o2 = manutencao.cancelar_os(o2["id"], {"motivo": "aberta em duplicidade"}, "ana")
    assert o2["situacao"] == "cancelada" and "duplicidade" in o2["observacao"]
    with pytest.raises(ValueError, match="cancelada não pode"):
        manutencao.atualizar_os(o2["id"], {"pecas": "x"}, "ana")
    ev = _eventos(banco)
    assert [e for e, _ in ev] == ["manutencao.os_aberta", "manutencao.os_aberta", "manutencao.os_concluida"]
    assert ev[2][1]["maquina"] == "inj01" and ev[2][1]["causa"] == "hidráulica" and ev[2][1]["parada_id"] == pid
    assert manutencao.listar_os("encerradas", agora - DIA, agora + DIA)[0]["situacao"] in ("concluida", "cancelada")
    csv = manutencao.csv_os(agora - DIA, agora + DIA)
    assert "Vazamento de óleo" in csv and "Cancelada" in csv


def test_plano_de_preventiva_da_maquina(banco, cena):
    mid = cena["maq"]["id"]
    agora = agora_ms()
    with pytest.raises(ValueError, match="intervalo"):
        manutencao.salvar_plano({"maquina_id": mid, "nome": "Lubrificação", "intervalo_dias": 0})
    pid = manutencao.salvar_plano({"maquina_id": mid, "nome": "Lubrificação geral", "intervalo_dias": 30,
                                   "tarefas": "- Conferir nível do óleo\nLubrificar colunas\n\n",
                                   "ultima_ms": agora - 40 * DIA})
    assert manutencao.salvar_plano({"maquina": "inj01", "nome": "lubrificação geral", "intervalo_dias": 30}) == pid
    manutencao.salvar_plano({"id": pid, "maquina_id": mid, "nome": "Lubrificação geral", "intervalo_dias": 30})
    p = manutencao.obter_plano(pid)
    assert p["situacao"] == "vencida" and p["lista_tarefas"] == ["Conferir nível do óleo", "Lubrificar colunas"]
    assert p["ultima_ms"] == agora - 40 * DIA                     # salvar de novo sem a data não apaga a última
    assert [a["id"] for a in manutencao.alertas()["preventivas_vencidas"]] == [pid]
    perto = manutencao.salvar_plano({"maquina_id": mid, "nome": "Filtro", "intervalo_dias": 30, "ultima_ms": agora - 28 * DIA})
    assert manutencao.obter_plano(perto)["situacao"] == "atencao"
    assert manutencao.preventivas()[0]["id"] == pid             # vencida primeiro

    o = manutencao.abrir_os({"plano_id": pid}, "ana")
    assert (o["tipo"], o["plano"], o["problema"]) == ("preventiva", "Lubrificação geral", "Preventiva: Lubrificação geral")
    assert [x["feita"] for x in o["tarefas"]] == [False, False]
    with pytest.raises(ValueError, match="já tem a OS"):
        manutencao.abrir_os({"plano_id": pid}, "ana")
    assert manutencao.obter_plano(pid)["os_aberta"] == o["id"]
    o = manutencao.atualizar_os(o["id"], {"tarefas": [0]}, "carlos")
    assert [x["feita"] for x in o["tarefas"]] == [True, False]
    o = manutencao.concluir_os(o["id"], {"servico": "Feito", "tarefas": [0, 1]}, "carlos")
    assert all(x["feita"] for x in o["tarefas"])
    p = manutencao.obter_plano(pid)
    assert p["situacao"] == "ok" and p["ultima_ms"] == o["fim_ms"] and p["feitas"] == 1 and p["os_aberta"] is None
    manutencao.excluir_plano(pid)
    assert manutencao.obter_os(o["id"])["plano_id"] is None       # a OS fica no histórico


def test_preventiva_de_molde_deixa_historico(banco, cena, cliente):
    mid = cadastros.salvar_molde({"codigo": "M-1", "descricao": "Tampa", "cavidades": 4, "manut_intervalo_ciclos": 1000})
    with banco.get_conn() as c:
        c.execute("UPDATE moldes SET ciclos_acumulados = 1200 WHERE id = ?", (mid,))
    prev = next(p for p in manutencao.preventivas() if p["origem"] == "molde")
    assert prev["situacao"] == "vencida" and prev["batidas_desde"] == 1200
    o = manutencao.abrir_os({"tipo": "preventiva", "molde_id": mid}, "ana")
    assert o["problema"].startswith("Preventiva do molde M-1") and o["maquina_id"] is None
    with pytest.raises(ValueError, match="já tem a OS preventiva"):
        manutencao.abrir_os({"tipo": "preventiva", "molde_id": mid}, "ana")
    manutencao.concluir_os(o["id"], {"servico": "Limpeza e polimento"}, "carlos")
    assert cadastros.obter_molde(mid)["ciclos_ultima_manut"] == 1200

    # pela tela antiga (Configurações → Moldes): zera e deixa a OS concluída
    with banco.get_conn() as c:
        c.execute("UPDATE moldes SET ciclos_acumulados = 2300 WHERE id = ?", (mid,))
    como(cliente, "supe")
    r = cliente.post(f"/api/mes/moldes/{mid}/manutencao")
    assert r.status_code == 200
    h = manutencao.obter_os(r.json()["os"])
    assert h["situacao"] == "concluida" and "1100 batidas" in h["problema"] and h["responsavel"] == "supe"
    assert cadastros.obter_molde(mid)["ciclos_ultima_manut"] == 2300
    assert len(manutencao.listar_os("todas", 0, agora_ms() + DIA, molde_id=mid)) == 2


def test_telas_permissoes_e_api(banco, cena, cliente, chave):
    mid = cena["maq"]["id"]
    gest = como(cliente, "gest")
    assert 'data-aba="manutencao"' in gest.get("/mes").text
    _parada(banco, mid, t(8), t(9), "11")
    d = gest.get("/api/mes/manutencao/painel?inicio=2026-11-03&fim=2026-11-04").json()
    assert d["indicadores"]["geral"]["falhas"] == 1 and d["falhas_sem_os"][0]["motivo"] == "Quebra do cilindro"

    oper = como(cliente, "oper")
    r = oper.post("/api/mes/manutencao/os", json={"maquina_id": mid, "problema": "Ruído no motor"})
    assert r.status_code == 200
    oid = r.json()["id"]
    assert oper.post(f"/api/mes/manutencao/os/{oid}/concluir", json={"servico": "x"}).status_code == 403
    assert oper.post("/api/mes/manutencao/planos", json={"maquina_id": mid, "nome": "X", "intervalo_dias": 7}).status_code == 403
    assert oper.post("/api/mes/manutencao/motivos-falha", json={"codigos": ["11"]}).status_code == 403
    assert oper.get("/api/mes/manutencao/os?situacao=abertas").json()[0]["id"] == oid

    supe = como(cliente, "supe")
    assert supe.post(f"/api/mes/manutencao/os/{oid}/iniciar", json={}).status_code == 200
    r = supe.post(f"/api/mes/manutencao/os/{oid}/concluir", json={"servico": "Rolamento trocado", "causa": "desgaste"})
    assert r.status_code == 200 and r.json()["situacao"] == "concluida"
    assert supe.post("/api/mes/manutencao/planos", json={"maquina_id": mid, "nome": "Óleo", "intervalo_dias": 90}).status_code == 200
    assert supe.post("/api/mes/manutencao/motivos-falha", json={"codigos": ["11", "13"]}).status_code == 200
    assert supe.get("/api/mes/manutencao/motivos-falha").json()["definido"] is True
    assert "Ruído no motor" in supe.get("/api/mes/manutencao/os.csv?periodo=30d").text
    assert supe.get("/api/mes/manutencao/opcoes").json()["responsaveis"] == ["supe"]
    aud = como(cliente, "gest").get("/admin/auditoria.csv").text
    assert "Abriu ordem de serviço" in aud and "Concluiu ordem de serviço" in aud

    rw = {"X-API-Key": integracao.criar_chave("cmms", "rw")["chave"]}
    r = cliente.post("/api/v1/manutencao/os", headers=rw, json=[
        {"maquina": "inj02", "problema": "Alarme de temperatura", "prioridade": "alta"}, {"maquina": "nada", "problema": "x"}])
    assert r.json()["erros"] == 1 and r.json()["itens"][0]["os"]
    abertas = cliente.get("/api/v1/manutencao/os", headers=rw).json()
    assert [o["problema"] for o in abertas] == ["Alarme de temperatura"]
    assert "maquinas" in cliente.get("/api/v1/manutencao/indicadores?periodo=30d", headers=rw).json()

    licenciar(chave)                                              # licença sem o módulo
    gest = como(cliente, "gest")
    assert gest.get("/api/mes/manutencao/painel").status_code == 403
    assert gest.get("/api/mes/manutencao/alertas").json() == {"preventivas_vencidas": [], "urgentes": []}
    assert 'data-aba="manutencao"' not in gest.get("/mes").text
    assert cliente.get("/api/v1/manutencao/os", headers=rw).status_code == 403
    assert um(banco, "SELECT COUNT(*) FROM manut_os") == 2        # os dados ficam
