"""O PCP com a situação de cada máquina agora, a mesma da Fábrica e da TV: a OP pode estar na máquina com ela
parada, e isso não é "rodando"."""
import pytest

from apoio import C, P, ingerir, t
from app.ai import mes_tools
from app.mes import cadastros, ordens, pcp, producao
from test_conjunto import cena  # noqa: F401 (fixture)
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)
from test_nucleo import nova_op


@pytest.fixture()
def ver(monkeypatch):
    """{máquina: (situação, minutos parada, [(OP, está na máquina, onde produz)], OP que está na fila de outra)}"""
    def olhar(agora):
        monkeypatch.setattr(producao, "agora_ms", lambda: agora)
        return {m["codigo"]: (m["situacao"], m["parada"] and m["parada"]["duracao_s"] // 60,
                              [(b["numero"], b["rodando"], b["produzindo_em"]) for b in m["ops"]], m["op_de_outra_fila"])
                for m in pcp.com_situacao(pcp.programar(agora))["maquinas"]}
    return olhar


def ciclos(minutos, **contexto):
    return [C(t(8, m), 30_000, **contexto) for m in minutos]


def test_op_na_maquina_parada_nao_esta_rodando(banco, maq, ver):
    cod, nome = maq["codigo"], maq["nome"]
    oid = nova_op(banco, maq, quantidade=50, numero="OP-A")
    nova_op(banco, maq, quantidade=80, numero="OP-B")
    ordens.iniciar(oid, inicio_ms=t(8))
    fila = lambda onde: [("OP-A", True, onde), ("OP-B", False, [])]  # noqa: E731
    assert ver(t(8, 1))[cod] == ("sem_dados", None, fila([]), None)
    ingerir(banco, maq, contador=[P(t(8, 1), 0), P(t(8, 10), 20)], ciclo=ciclos(range(1, 11)))
    assert ver(t(8, 11))[cod] == ("produzindo", None, fila([nome]), None)
    assert ver(t(8, 20))[cod] == ("ociosa", None, fila([]), None)
    ingerir(banco, maq, parada=[C(t(8, 12), 1)])
    assert ver(t(11, 4))[cod] == ("parada", 172, fila([]), None)                  # 2h52, sem motivo apontado
    (m, *_) = pcp.com_situacao(pcp.programar(t(11, 4)))["maquinas"]
    assert m["parada"]["motivo"] == producao.SEM_MOTIVO
    ingerir(banco, maq, parada=[C(t(11, 5), 0)], ciclo=[C(t(11, 6), 30_000)])
    assert ver(t(11, 7))[cod] == ("produzindo", None, fila([nome]), None)


def test_op_em_duas_maquinas_roda_na_que_esta_produzindo(banco, maq, ver):
    inj2, op = cadastros.obter_maquina_por_codigo("inj02"), {"op_rfid": "4711"}
    ingerir(banco, maq, op=[C(t(8), 1, **op)], ciclo=ciclos(range(1, 6), **op))
    ingerir(banco, inj2, op=[C(t(8, 2), 1, **op)], ciclo=ciclos(range(3, 30), **op))
    ingerir(banco, maq, parada=[C(t(8, 6), 1)])
    v = ver(t(8, 30))
    assert v[maq["codigo"]] == ("parada", 24, [("4711", True, [inj2["nome"]])], None)
    assert v["inj02"] == ("produzindo", None, [], {"numero": "4711", "fila": maq["nome"]})       # não é máquina livre


def test_no_conjunto_cada_peca_olha_a_sua_maquina(banco, cena, ver):
    ordens.iniciar(cena["oid"], inicio_ms=t(8))
    for m in (cena["inj1"], cena["inj2"]):
        ingerir(banco, m, ciclo=ciclos(range(1, 30)))
    ingerir(banco, cena["inj1"], parada=[C(t(8, 29, 30), 1)])
    v = ver(t(8, 30))
    assert [(v[c][0], v[c][2][0][2]) for c in ("inj01", "inj02")] == [("parada", []), ("produzindo", [cena["inj2"]["nome"]])]
    ordens.atualizar(cena["oid"], {"data_fim_prev": "2026-11-02"})
    p = pcp.programar(t(8, 30))
    assert [b["atrasada"] for m in p["maquinas"] for b in m["ops"]] == [True, True]
    assert (p["resumo"]["ops"], p["resumo"]["atrasadas"]) == (1, 1)                               # duas filas, uma OP


def test_op_aberta_numa_maquina_que_saiu_do_mes(banco, maq, ver):
    """A OP vai para "sem máquina" ainda aberta, e a tela precisa saber onde ela sai."""
    inj2, op = cadastros.obter_maquina_por_codigo("inj02"), {"op_rfid": "4711"}
    ingerir(banco, maq, op=[C(t(8), 1, **op)], ciclo=ciclos(range(1, 6), **op))
    ingerir(banco, inj2, op=[C(t(8, 2), 1, **op)], ciclo=ciclos(range(3, 30), **op))
    with banco.get_conn() as c:
        c.execute("UPDATE maquinas SET ativo = 0 WHERE id = ?", (maq["id"],))
    for agora, onde in ((t(8, 30), [inj2["nome"]]), (t(9), [])):
        assert ver(agora)["inj02"][3] == {"numero": "4711", "fila": None}
        (b,) = pcp.com_situacao(pcp.programar(agora))["sem_maquina"]
        assert (b["numero"], b["rodando"], b["produzindo_em"]) == ("4711", True, onde)


def test_a_tela_e_a_ia_recebem_a_situacao(cliente, chave, maq):
    licenciar(chave, "pcp")
    como(cliente, "supe")
    assert {(m["situacao"], m["parada"]) for m in cliente.get("/api/mes/pcp").json()["maquinas"]} == {("sem_dados", None)}
    pagina = cliente.get("/pcp").text
    assert "na máquina, sem produzir" in pagina and "OP que está rodando" not in pagina
    assert {m["situacao"] for m in mes_tools.t_pcp(None)["maquinas"]} == {"sem_dados"}
