"""Completar a OP que nasceu do cartão. Gravar o cartão não cria a OP: a tela avisa e, para quem planeja, abre o
cadastro com o número do cartão. A OP que já nasceu, sem produto nem quantidade, tem o botão completar na
Programação do PCP e em Ordens."""
from apoio import C, ingerir, t
from app.auth import permissoes
from app.mes import ordens, pcp
from app.modulos import registro
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)
from test_nucleo import nova_op


def bater(banco, maq, numero):
    """O cartão da OP passa na máquina, que faz 40 peças com ele."""
    op = {"op_rfid": numero}
    ingerir(banco, maq, op=[C(t(8), 1, **op)], ciclo=[C(t(8, m), 30_000, **op) for m in range(1, 11)],
            contador=[C(t(8, 0, 5), 0, **op), C(t(8, 10, 5), 40, **op)])


def test_a_programacao_sabe_qual_op_falta_completar(banco, maq):
    bater(banco, maq, "4711")
    nova_op(banco, maq, numero="OP-B")
    fila = lambda: {b["numero"]: b["incompleta"] for m in pcp.programar(t(9))["maquinas"] for b in m["ops"]}  # noqa: E731
    assert fila() == {"4711": True, "OP-B": False}
    ordens.atualizar(ordens.obter_por_numero("4711")["id"], {"produto_codigo": "P-1", "quantidade": 500}, "ana")
    assert fila() == {"4711": False, "OP-B": False}


def test_o_cartao_diz_como_a_op_esta_no_nexus(cliente, banco, maq):
    como(cliente, "supe")
    gravar = lambda tipo, conteudo: cliente.post("/api/mes/cartoes/preparar", json={"tipo": tipo, "conteudo": conteudo}).json()  # noqa: E731
    ler = lambda numero: cliente.post("/api/mes/cartoes/interpretar", json={"blocos": {"1": "op_rfid", "2": numero}}).json()  # noqa: E731
    assert (gravar("op", "4711")["op"], ler("4711")["op"]) == ("nova", "nova")
    assert ordens.obter_por_numero("4711") is None                       # gravar não cria a OP
    bater(banco, maq, "4711")
    assert (gravar("op", "4711")["op"], ler("4711")["op"]) == ("incompleta", "incompleta")
    oid = ordens.obter_por_numero("4711")["id"]
    assert cliente.post(f"/api/mes/ordens/{oid}/editar", json={"produto_codigo": "P1", "quantidade": 100}).status_code == 200
    assert (gravar("op", "4711")["op"], ler("4711")["op"]) == ("completa", "completa")
    assert "op" not in gravar("parada", "30") and "op" not in gravar("qualidade", "aprovado")
    assert ler("")["tipo"] == "op" and "op" not in ler("")               # cartão de OP sem número


def test_a_op_cadastrada_com_o_numero_do_cartao_recebe_a_producao(cliente, banco, maq):
    """Os zeros à esquerda fazem parte do número: quando o cartão passa na máquina, não nasce uma segunda OP."""
    como(cliente, "supe")
    numero = cliente.post("/api/mes/cartoes/preparar", json={"tipo": "op", "conteudo": " 0112729 "}).json()["conteudo"]
    buscar = lambda: cliente.get("/api/mes/ordens/por-numero", params={"numero": numero}).json()  # noqa: E731
    assert numero == "0112729" and buscar() is None
    nova = cliente.post("/api/mes/ordens", json={"numero": numero, "produto_codigo": "P1", "quantidade": 100, "liberar": True}).json()
    bater(banco, maq, numero)
    o = buscar()
    assert (o["id"], o["origem"], o["status"], o["qtd_produzida"], o["restante"], o["cadastro_incompleto"]) == \
        (nova["id"], "manual", "em_producao", 40, 60, False)
    assert len(ordens.listar()) == 1
    cliente.cookies.clear()
    assert cliente.get("/api/mes/ordens/por-numero", params={"numero": numero}).status_code == 401


def test_o_cadastro_e_oferecido_so_a_quem_planeja(cliente, chave):
    permissoes.salvar({"supervisor": ["cartoes", "op_planejar"], "operador": ["cartoes"]})

    def oferta(quem):
        d = como(cliente, quem).get("/api/mes/cartoes/opcoes").json()
        return d["onde_planejar"], d["link_planejar"]
    assert (oferta("supe"), oferta("oper")) == (("Fábrica → Ordens", "/mes"), ("Fábrica → Ordens", ""))
    licenciar(chave, "pcp")
    assert (oferta("supe"), oferta("oper")) == (("PCP → Ordens", "/pcp"), ("PCP → Ordens", ""))
    registro.ocultar("pcp", True)
    assert oferta("supe") == ("Fábrica → Ordens", "/mes")


def test_o_endereco_com_o_numero_abre_a_janela_na_tela_em_que_se_planeja(cliente, chave):
    abre = lambda rota: "\nopPedida();" in cliente.get(rota).text  # noqa: E731
    como(cliente, "supe")
    assert abre("/mes")
    licenciar(chave, "pcp")
    assert (abre("/pcp"), abre("/mes")) == (True, False)
    assert "const PODE_COMPLETAR = true;" in cliente.get("/pcp").text
    registro.ocultar("pcp", True)
    assert (abre("/pcp"), abre("/mes")) == (False, True)
    assert "const PODE_COMPLETAR = false;" in cliente.get("/pcp").text     # sem a aba Ordens, a janela da OP não está nela
    como(cliente, "oper")
    assert not abre("/mes")
