"""Refugo digitado na tela da própria máquina (firmware Display 43B, jkcontrol.online).

A máquina publica `refugo` com o valor e o contexto "unidade" ("peca" ou "kilo"); o
Nexus lança o refugo na OP que estava na máquina naquele instante, na unidade dela.
"""
from apoio import C, ingerir, t, todas, um
from app.mes import apontamentos, cadastros, ordens
from app.mes.ingestao import Opcoes, refugo_na_unidade
from app.mes.unidades import KG, PC

A = "4321"


def test_refugo_em_pecas_vai_para_a_op_do_cartao(banco, maq):
    r = ingerir(banco, maq, op=[C(t(8), 1, op_rfid=A)], refugo=[C(t(10), 12, unidade="peca")])
    o = ordens.obter_por_numero(A)
    linha = todas(banco, "SELECT * FROM refugos")[0]
    assert (linha["ordem_id"], linha["quantidade"], linha["motivo_id"]) == (o["id"], 12, None)
    assert (linha["origem"], linha["usuario"], linha["observacao"]) == ("dispositivo", "máquina",
                                                                       "Apontado na máquina")
    assert ordens.obter(o["id"])["qtd_refugo"] == 12
    assert r.refugos == 1


def test_refugo_nao_duplica_nem_volta_depois_de_excluido(banco, maq):
    pontos = {"op": [C(t(8), 1, op_rfid=A)], "refugo": [C(t(10), 3, unidade="peca")]}
    ingerir(banco, maq, **pontos)
    ingerir(banco, maq, **pontos)                         # a coleta reprocessa a mesma janela
    assert um(banco, "SELECT COUNT(*) FROM refugos") == 1
    apontamentos.excluir_refugo(um(banco, "SELECT id FROM refugos"))
    ingerir(banco, maq, **pontos)                         # o que o gestor excluiu não volta
    assert um(banco, "SELECT COUNT(*) FROM refugos") == 0


def test_refugo_em_kg_vira_pecas_pelo_peso_da_peca(banco, maq):
    pid = cadastros.salvar_produto({"codigo": "TP-28", "descricao": "Tampa 28mm", "peso_g": 2.5})
    o = ordens.obter(ordens.criar({"produto_id": pid, "quantidade": 5000}, "ana"))
    ingerir(banco, maq, op=[C(t(8), 1, op_rfid=o["numero"])], refugo=[C(t(10), 1.5, unidade="kilo")])
    linha = todas(banco, "SELECT * FROM refugos")[0]
    assert (linha["ordem_id"], linha["quantidade"]) == (o["id"], 600)          # 1,5 kg ÷ 2,5 g
    assert linha["observacao"] == "Apontado na máquina: 1,5 kg (peça de 2,5 g)"


def test_refugo_em_kg_sem_peso_da_peca_nao_e_lancado(banco, maq):
    r = ingerir(banco, maq, op=[C(t(8), 1, op_rfid=A)], refugo=[C(t(10), 1.5, unidade="kilo")])
    assert um(banco, "SELECT COUNT(*) FROM refugos") == 0
    assert len(r.erros) == 1 and "refugo de 1,5 kg" in r.erros[0] and "peso da peça" in r.erros[0]
    assert um(banco, "SELECT valor FROM sinais WHERE variavel = 'refugo'") == 1.5   # o bruto fica guardado


def test_refugo_sem_op_e_sem_unidade_fica_na_maquina(banco, maq):
    ingerir(banco, maq, refugo=[C(t(10), 7)])
    linha = todas(banco, "SELECT * FROM refugos")[0]
    assert (linha["maquina_id"], linha["ordem_id"], linha["quantidade"]) == (maq["id"], None, 7)


def test_refugo_da_extrusora_em_kg(banco):
    from test_extrusao import extrusora
    ext = extrusora()
    ingerir(banco, ext, op=[C(t(8), 1, op_rfid="9001")], refugo=[C(t(10), 2.75, unidade="kilo")])
    linha = todas(banco, "SELECT * FROM refugos")[0]
    assert (linha["quantidade"], linha["ordem_id"]) == (2.75, ordens.obter_por_numero("9001")["id"])


def test_refugo_na_unidade():
    assert refugo_na_unidade(12.9, PC, PC) == 12                   # peça inteira, como na tela
    assert refugo_na_unidade(2.75, KG, KG) == 2.75
    assert refugo_na_unidade(1.5, KG, PC, 2.5) == 600
    assert refugo_na_unidade(48, PC, KG, 250) == 12.0
    assert refugo_na_unidade(1.5, KG, PC) is None                  # sem o peso da peça
    assert refugo_na_unidade(0.001, KG, PC, 50) is None            # menos de meia peça
    assert refugo_na_unidade(0.4, PC, PC) is None


def test_variavel_do_refugo_vem_da_configuracao(banco):
    from app.mes import config
    assert Opcoes().variaveis["refugo"] == "refugo"
    config.set_("var_refugo", "sucata")
    assert Opcoes.da_config().variaveis["refugo"] == "sucata"
