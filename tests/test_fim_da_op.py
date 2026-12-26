"""Fim da OP nas telas: o aviso de quantidade atingida, o dia e a situação das encerradas e o concluir
no PCP. As regras de quando a OP termina estão em test_cartao_op.py e test_nucleo.py."""
import pytest

from apoio import C, P, ingerir, t
from app.auth import permissoes
from app.mes import apontamentos, ordens, pcp, producao, unidades
from test_ao_vivo import OP, ordem, tela  # noqa: F401 (fixture)
from test_coletor import coleta  # noqa: F401 (fixture)
from test_conjunto import cena  # noqa: F401 (fixture)
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)
from test_nucleo import nova_op


def nos_cartoes(*maquinas):
    """`atingida` no cartão de cada máquina, em Fábrica → Visão geral."""
    ops = {m["id"]: m["op"] for m in producao.estado_maquinas()}
    return [ops[m["id"]]["atingida"] for m in maquinas]


# ------------------------------------------------------- quantidade atingida
@pytest.mark.parametrize("boas, quantidade, esperado", [
    (0, 0, (None, False)), (50, 0, (None, False)), (50, None, (None, False)),     # OP do cartão, sem quantidade
    (0, 100, (0.0, False)), (234, 1000, (23.4, False)),
    (4999, 5000, (99.9, False)), (99_999, 100_000, (99.9, False)),                # arredondar não completa a OP
    (5000, 5000, (100.0, True)), (5120, 5000, (100.0, True)),
    (12.345, 12.346, (99.9, False)), (12.346, 12.346, (100.0, True)),             # kg
])
def test_so_e_100_por_cento_com_a_quantidade_feita(boas, quantidade, esperado):
    assert unidades.progresso(boas, quantidade) == esperado


def test_quantidade_atingida_avisa_mas_nao_encerra(banco, maq):
    oid = nova_op(banco, maq, quantidade=30)
    ordens.iniciar(oid, inicio_ms=t(8))

    def aviso():
        o = ordens.obter(oid)
        assert o["status"] == "em_producao" and o["encerrada_ms"] is None and o["atingida"] == (o["restante"] == 0)
        return [o["atingida"], *nos_cartoes(maq)]

    ingerir(banco, maq, contador=[P(t(8, 1), 0), P(t(8, 6), 29)])
    assert aviso() == [False, False]
    ingerir(banco, maq, contador=[P(t(8, 11), 30)])
    assert aviso() == [True, True]
    apontamentos.apontar_refugo({"ordem_id": oid, "quantidade": 1, "motivo": "rebarba"}, "ana")      # só peça boa conta: falta 1 de novo
    assert aviso() == [False, False]
    ingerir(banco, maq, contador=[P(t(8, 16), 40)])
    assert aviso() == [True, True]


def test_op_do_cartao_sem_quantidade_nunca_avisa(banco, maq):
    ingerir(banco, maq, op=[C(t(8), 1, op_rfid="4711")],
            contador=[C(t(8, 1), 0, op_rfid="4711"), C(t(8, 30), 900, op_rfid="4711")])
    o = ordens.obter_por_numero("4711")
    assert (o["qtd_boas"], o["pct"], o["restante"], o["atingida"], *nos_cartoes(maq)) == (900, None, None, False, False)
    ordens.atualizar(o["id"], {"quantidade": 900}, "ana")                        # completaram o cadastro
    assert (ordens.obter(o["id"])["atingida"], *nos_cartoes(maq)) == (True, True)


def test_conjunto_so_atinge_com_a_peca_mais_atrasada(banco, cena):
    oid, inj1, inj2 = cena["oid"], cena["inj1"], cena["inj2"]                    # 100 baldes = 100 tampas + 200 alças
    ordens.iniciar(oid, inicio_ms=t(8))
    ingerir(banco, inj1, contador=[P(t(8, 1), 0), P(t(8, 30), 100)])
    ingerir(banco, inj2, contador=[P(t(8, 1), 0), P(t(8, 30), 199)])
    assert (ordens.obter(oid)["restante"], ordens.obter(oid)["atingida"], *nos_cartoes(inj1, inj2)) == (1, False, False, False)
    # no PCP, cada peça na fila da sua máquina: a tampa terminou, a alça não
    filas = {m["id"]: m["ops"][0]["aviso"] for m in pcp.programar(t(9))["maquinas"]}
    assert (filas[inj1["id"]], filas[inj2["id"]]) == ("quantidade atingida", "")
    ingerir(banco, inj2, contador=[P(t(8, 40), 200)])
    assert (ordens.obter(oid)["restante"], ordens.obter(oid)["atingida"], *nos_cartoes(inj1, inj2)) == (0, True, True, True)


def test_ao_vivo_avisa_em_todas_as_maquinas_da_op(tela):
    """A quantidade é da OP inteira: as 240 de uma máquina e as 60 da outra completam as 300."""
    p = tela.plataforma
    ordem("4711", 300)
    for d, leituras in (("inj01", (0, 240)), ("inj02", (0, 59))):
        p.publicar(d, "op_rfid", (t(8), 1, OP))
        p.publicar(d, "injecao_hora", *[(t(8 + i), v, OP) for i, v in enumerate(leituras)])
    tela.coletar(t(9, 1))
    ver = lambda agora: [(c["op"]["pct"], c["op"]["atingida"]) for _, c in sorted(tela(agora).items())]  # noqa: E731
    assert ver(t(9, 2)) == [(99.7, False)] * 2
    p.publicar("inj02", "injecao_hora", (t(9, 15), 60, OP))
    tela.coletar(t(9, 16))
    assert ver(t(9, 17)) == [(100.0, True)] * 2


def test_o_aviso_tem_o_mesmo_nome_em_todas_as_telas(cliente, chave):
    licenciar(chave, "pcp")
    como(cliente, "gest")
    for rota in ("/mes", "/live", "/mes/tv"):
        assert "quantidade atingida" in cliente.get(rota).text.lower(), rota
    assert "meta atingida" not in cliente.get("/pcp").text.lower()


# --------------------------------------------------------------- encerradas
def test_encerradas_dizem_quando_e_como_a_op_terminou(banco, maq, monkeypatch):
    rodou, cancelada, aberta = (nova_op(banco, maq, quantidade=10) for _ in range(3))
    ordens.iniciar(rodou, inicio_ms=t(8))
    ingerir(banco, maq, contador=[P(t(8, 1), 0), P(t(8, 6), 10)])
    ordens.concluir(rodou, "ana", fim_ms=t(9))
    monkeypatch.setattr(ordens, "agora_ms", lambda: t(10))
    ordens.cancelar(cancelada, "ana", "pedido cancelado")
    encerradas = lambda: [(o["id"], o["status_rotulo"], o["encerrada_ms"])  # noqa: E731
                          for o in ordens.listar(status=["concluida", "cancelada"])]
    esperado = [(cancelada, "Cancelada", t(10)), (rodou, "Concluída", t(9))]     # a última a encerrar vem primeiro
    assert encerradas() == esperado and ordens.obter(aberta)["encerrada_ms"] is None

    # refugo lançado depois do fim não muda nem o dia nem o lugar na lista
    apontamentos.apontar_refugo({"ordem_id": rodou, "quantidade": 1, "motivo": "rebarba"}, "ana")
    assert encerradas() == esperado

    # reaberta deixa de ter fim; cancelada outra vez, vale a última
    ordens.reabrir(cancelada, "ana")
    assert encerradas() == [(rodou, "Concluída", t(9))] and ordens.obter(cancelada)["encerrada_ms"] is None
    monkeypatch.setattr(ordens, "agora_ms", lambda: t(12))
    ordens.cancelar(cancelada, "ana")
    assert encerradas()[0] == (cancelada, "Cancelada", t(12))


# ------------------------------------------------------------ concluir no PCP
def test_concluir_a_op_que_roda_pelo_pcp(cliente, banco, chave, maq):
    licenciar(chave, "pcp")
    oid = nova_op(banco, maq, quantidade=30, numero="OP-A")
    nova_op(banco, maq, quantidade=50, numero="OP-B")
    ordens.iniciar(oid, inicio_ms=t(8))
    ingerir(banco, maq, contador=[P(t(8, 1), 0), P(t(8, 6), 30)])
    como(cliente, "supe")
    fila = lambda: [(b["numero"], b["rodando"], b["restante"], b["aviso"], b["maquinas"])  # noqa: E731
                    for b in cliente.get("/api/mes/pcp").json()["maquinas"][0]["ops"]]
    assert fila() == [("OP-A", True, 0, "quantidade atingida", "Injetora 01"), ("OP-B", False, 50, "sem ciclo padrão", None)]
    pagina = cliente.get("/pcp").text
    assert "const PODE_CONCLUIR = true;" in pagina and "<em>concluir</em>" in pagina
    r = cliente.post(f"/api/mes/ordens/{oid}/concluir", json={})
    assert r.status_code == 200 and r.json()["status"] == "concluida"
    assert [b[0] for b in fila()] == ["OP-B"]
    (o,) = cliente.get("/api/mes/ordens?status=concluida,cancelada").json()["ordens"]
    assert (o["numero"], o["status_rotulo"]) == ("OP-A", "Concluída") and o["encerrada_ms"] == o["concluida_ms"] > t(8)


def test_pcp_sem_permissao_de_executar_op_nao_mostra_o_concluir(cliente, banco, chave, maq):
    """Quem só planeja muda a fila, mas não conclui: nem pela tela, nem pela API."""
    licenciar(chave, "pcp")
    oid = nova_op(banco, maq)
    ordens.iniciar(oid, inicio_ms=t(8))
    permissoes.salvar({"supervisor": ["op_planejar"], "operador": ["op_executar"]})
    como(cliente, "supe")
    pagina = cliente.get("/pcp").text
    assert "const PODE_CONCLUIR = false;" in pagina and "const PODE_MUDAR = true;" in pagina
    assert "<em>concluir</em>" not in pagina
    assert cliente.post(f"/api/mes/ordens/{oid}/concluir", json={}).status_code == 403
    assert ordens.obter(oid)["status"] == "em_producao"
