"""Lista de funcionários e de códigos de parada: de um arquivo CSV ou colada na tela."""
import sqlite3
from pathlib import Path

import pytest

from app import auditoria
from app import cadastros as legenda
from app.mes import ingestao, lista_legenda

EXEMPLO = Path(__file__).resolve().parent.parent / "docs" / "exemplos" / "funcionarios_teste.csv"


def lidos(texto, tipo="funcionario"):
    r = lista_legenda.ler(tipo, texto)
    assert r["erros"] == []
    return [(i["codigo"], i["nome"]) for i in r["itens"]]


@pytest.mark.parametrize("texto", [
    "Matrícula;Nome\n38;Maria Souza",
    "Nome;Matrícula\nMaria Souza;38",
    "\ufeffcodigo;nome\r\n0038;Maria  Souza \r\n",                    # CSV UTF-8 do Excel
    "Matrícula\tNome\n38\tMaria Souza",                               # copiado da planilha
    "Nome;Setor;Cód. Funcionário;Admissão\nMaria Souza;Produção;38;01/02/2020",
    "CHAPA,NOME,FUNÇÃO\n38,Maria Souza,Operador",
    "RA_FILIAL;RA_MAT;RA_NOME\n01;000038;Maria Souza",
    "Código da empresa;Nome da mãe;Nome completo;Nº do crachá\n1;Ana Souza;Maria Souza;38",
    "Código do cargo;Cód.;Funcionário\n7;38;Maria Souza",
    "sep=;\nNº;Nome\n38;Maria Souza",
    "Relação de funcionários;;\n\nMatrícula;Nome;Setor\n38;Maria Souza;Produção\n",
    "38;Maria Souza",                                                 # sem títulos
    "Maria Souza;38",
    '38,"Maria Souza"',
    "38;Maria Souza;Produção;1º turno",
    "38;Maria Souza\n0038;Maria Souza",                               # a mesma pessoa duas vezes
])
def test_acha_a_matricula_e_o_nome(texto):
    assert lidos(texto) == [("38", "Maria Souza")]


def test_o_nome_pode_ter_a_virgula_e_as_aspas():
    assert lidos("38;SOUZA, MARIA, JR\n39;LIMA, ANA, JR") == [("38", "SOUZA, MARIA, JR"), ("39", "LIMA, ANA, JR")]
    assert lidos('38,"SOUZA, MARIA"\n39,"Ana ""Nina"" Lima"') == [("38", "SOUZA, MARIA"), ("39", 'Ana "Nina" Lima')]
    # aspas que não fecham não engolem as linhas seguintes
    assert lidos('38;"Maria Souza\n39;Ana Lima') == [("38", "Maria Souza"), ("39", "Ana Lima")]


@pytest.mark.parametrize("texto,motivo", [
    ("", "está vazia"),
    (" \n;;\n", "está vazia"),
    ("Maria Souza\nAna Lima", "precisa de duas colunas"),
    ("Nome;Setor\nMaria;Produção", "Falta a coluna “Matrícula”. Os títulos da lista são: Nome, Setor."),
    ("Matrícula;Setor\n38;Produção", "Falta a coluna “Nome”"),
    ("Func;Descr\n38;Maria\n39;Ana", "Faltam as colunas “Matrícula” e “Nome”. Os títulos da lista são: Func, Descr."),
    ("Maria;Produção;38\nAna;Expedição;39", "a 1ª coluna não tem número"),
    ("%PDF-1.7\x00\x01;x", "não é um arquivo de texto"),
    ('"' + "x" * 200_000 + ";38", "não parece uma lista"),
])
def test_lista_que_nao_da_para_entender_e_recusada_inteira(texto, motivo):
    with pytest.raises(ValueError, match=motivo.replace(".", r"\.")):
        lista_legenda.ler("funcionario", texto)


def test_linha_com_erro_fica_de_fora_e_diz_por_que():
    r = lista_legenda.ler("funcionario", "Matrícula;Nome\n38;Maria Souza\n\n;Sem Crachá\n39;\nA B;Ana\n40;12\n0038;Ana Lima\n41;Rui\n")
    assert [(i["codigo"], i["nome"]) for i in r["itens"]] == [("38", "Maria Souza"), ("41", "Rui")]
    assert r["erros"] == [                                            # o número é o da linha no arquivo
        "linha 4: falta a matrícula (Sem Crachá)",
        "linha 5: falta o nome (matrícula 39)",
        "linha 6: “A B” não serve de matrícula: use letras, números, ponto, hífen ou barra, sem espaço",
        "linha 7: “12” não parece um nome (de 2 a 100 letras)",
        "linha 8: a matrícula 38 já está na linha 2, com outro nome (Maria Souza)",
    ]


def test_confere_sem_gravar_e_depois_grava_o_que_mostrou(banco):
    legenda.create_codigo("funcionario", "38", "Maria Souza")
    legenda.create_codigo("funcionario", "39", "Ana Lima")
    legenda.create_codigo("funcionario", "50", "Fora da Lista")
    inativo = legenda.create_codigo("funcionario", "40", "Rui Costa")
    legenda.update_codigo(inativo.id, ativo=False)
    lista = "Nome;Matrícula\nMaria S. Lima;0038\nAna Lima;39\nRui Costa;40\nJosé Reis;41\nsem matrícula;"
    antes = legenda.resolve_map("funcionario")

    r = lista_legenda.conferir("funcionario", lista)
    assert [(i["codigo"], i["era"], i["nome"]) for i in r["mudam"]] == [("38", "Maria Souza", "Maria S. Lima")]
    assert [(i["codigo"], i["nome"]) for i in r["novos"]] == [("40", "Rui Costa"), ("41", "José Reis")]
    assert (r["iguais"], len(r["erros"]), r["colunas"]) == (1, 1, "Colunas usadas: “Matrícula” e “Nome”.")
    assert legenda.resolve_map("funcionario") == antes                # conferir não grava

    assert lista_legenda.gravar("funcionario", lista) == {"novos": 2, "mudam": 1, "iguais": 1, "erros": 1}
    assert legenda.resolve_map("funcionario") == {
        "38": "Maria S. Lima", "39": "Ana Lima", "40": "Rui Costa", "41": "José Reis", "50": "Fora da Lista"}
    assert lista_legenda.gravar("funcionario", lista) == {"novos": 0, "mudam": 0, "iguais": 4, "erros": 1}


def test_lista_grande_entra_toda_ou_nada(banco):
    lista = "\n".join(f"{n};Pessoa Número {n}" for n in range(1, 1501))
    assert lista_legenda.gravar("funcionario", lista)["novos"] == 1500
    assert len(legenda.resolve_map("funcionario")) == 1500
    with pytest.raises(sqlite3.IntegrityError):
        legenda.gravar_lista("funcionario", [{"codigo": "9001", "nome": "Ana Lima", "classe": "parada"},
                                             {"codigo": "9002", "nome": None, "classe": "parada"}])
    assert "9001" not in legenda.resolve_map("funcionario")


def test_paradas_com_o_tipo_e_sem_ele(banco):
    legenda.create_codigo("motivo", "10", "Troca de molde", classe="setup", cor="#123456")
    legenda.create_codigo("motivo", "11", "Falta de material")
    lista = "10;Troca de molde\n11;Falta de material;Setup / troca de molde\n12;Refeição;Parada planejada\n13;Liberação;Produção\n14;Quebra;xyz"
    r = lista_legenda.conferir("motivo", lista)
    assert r["iguais"] == 1                                           # sem o tipo na lista, o do cadastro fica
    assert [(i["codigo"], i["era_classe"], i["classe"]) for i in r["mudam"]] == [("11", "parada", "setup")]
    assert [(i["codigo"], i["classe"]) for i in r["novos"]] == [("12", "planejada"), ("13", "producao")]
    assert r["erros"] == ["linha 5: o tipo “xyz” não existe: use parada, setup, planejada, producao"]
    lista_legenda.gravar("motivo", lista)
    info = legenda.motivos_info()
    assert {k: v["classe"] for k, v in info.items()} == {"10": "setup", "11": "setup", "12": "planejada", "13": "producao"}
    assert info["10"]["cor"] == "#123456"
    # colunas pelo título: o código da parada não se confunde com o motivo nem com o tipo dela
    assert lidos("Tipo de parada;Motivo da parada;Código da parada\nsetup;Regulagem;015", "motivo") == [("15", "Regulagem")]


def test_o_csv_de_exemplo_entra_sem_erro(banco):
    r = lista_legenda.conferir("funcionario", EXEMPLO.read_text(encoding="utf-8"))
    assert (len(r["novos"]), r["mudam"], r["erros"]) == (30, [], [])
    assert {"codigo": "333333", "nome": "Clint Eastwood", "classe": "parada"} in r["novos"]


@pytest.fixture()
def como(banco, maq):
    """Entra com um papel e devolve o navegador dele."""
    from fastapi.testclient import TestClient
    import app.main as principal
    from app.auth.db import create_user, get_user_by_username

    def entrar(papel):
        if not get_user_by_username("lista_" + papel):
            create_user("lista_" + papel, "senha-de-teste-123", papel)
        cli = TestClient(principal.app)
        cli.post("/login", data={"username": "lista_" + papel, "password": "senha-de-teste-123", "next": "/"},
                 follow_redirects=False)
        return cli
    return entrar


def test_pela_tela_so_quem_edita_a_legenda_e_so_a_gravacao_vai_para_a_auditoria(como, monkeypatch):
    lista = {"tipo": "funcionario", "texto": "Matrícula;Nome\n38;Maria Souza"}
    operador = como("operador")
    assert [operador.post(f"/api/mes/legenda/{r}", json=lista).status_code for r in ("conferir", "importar")] == [403, 403]

    gestor = como("gestor")
    pagina = gestor.get("/config").text
    assert pagina.count("Escolher arquivo CSV") == 2 and 'data-arquivo="funcionario"' in pagina
    assert 'href="/config#funcionarios"' in gestor.get("/cadastros").text
    r = gestor.post("/api/mes/legenda/conferir", json=lista)
    assert r.status_code == 200 and [i["nome"] for i in r.json()["novos"]] == ["Maria Souza"]
    assert legenda.resolve_map("funcionario") == {}
    for rota in ("conferir", "importar"):
        r = gestor.post(f"/api/mes/legenda/{rota}", json={**lista, "texto": "Nome;Setor\nMaria;Produção"})
        assert r.status_code == 400 and r.json()["detail"].startswith("Falta a coluna “Matrícula”")
        assert gestor.post(f"/api/mes/legenda/{rota}", json={**lista, "tipo": "cod_fun"}).status_code == 400
    assert gestor.post("/api/mes/legenda/importar", json=lista).json()["novos"] == 1
    assert legenda.resolve_map("funcionario") == {"38": "Maria Souza"}

    linhas = [(l["acao"], l["detalhe"], l["status"]) for l in auditoria.listar() if "/legenda/" in l["caminho"] and l["usuario"] == "lista_gestor"]
    assert linhas[0] == ("Importou lista na legenda", "tipo=funcionario; 2 linha(s)", 200)
    assert {l[0] for l in linhas} == {"Importou lista na legenda"}    # conferir não muda nada: não entra

    # mudar paradas corrige o histórico, uma vez por lista; conferir e repetir a mesma, não
    vezes = []
    monkeypatch.setattr(ingestao, "reassociar_tudo", lambda: vezes.append(1))
    paradas = {"tipo": "motivo", "texto": "10;Troca de molde;setup\n11;Falta de material"}
    for rota in ("conferir", "importar", "importar"):
        assert gestor.post(f"/api/mes/legenda/{rota}", json=paradas).status_code == 200
    assert vezes == [1]
