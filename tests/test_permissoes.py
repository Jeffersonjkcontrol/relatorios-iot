"""Papéis e permissões configuráveis pelo gestor."""
import sqlite3

import pytest

from app.auth import permissoes


@pytest.fixture()
def cliente(banco, maq):
    from fastapi.testclient import TestClient
    import app.main as principal
    from app.auth.db import create_user, get_user_by_username
    for nome, papel in (("gest", "gestor"), ("supe", "supervisor"), ("oper", "operador")):
        if not get_user_by_username(nome):
            create_user(nome, "senha-de-teste-123", papel)
    return TestClient(principal.app)


def como(cliente, usuario):
    cliente.cookies.clear()
    r = cliente.post("/login", data={"username": usuario, "password": "senha-de-teste-123", "next": "/"},
                     follow_redirects=False)
    assert r.status_code == 303
    return cliente


def test_padrao_e_gestor_sempre_pode(banco):
    from app.auth.db import User
    g, s, o = (User(1, n, p, False, 0) for n, p in (("g", "gestor"), ("s", "supervisor"), ("o", "operador")))
    assert all(permissoes.pode(g, p) for p in permissoes.PERMISSOES)
    assert permissoes.pode(s, "op_planejar") and not permissoes.pode(s, "auditoria")
    assert permissoes.pode(o, "op_executar") and not permissoes.pode(o, "op_planejar")
    assert permissoes.abas_config(o) == [] and "coleta" not in permissoes.abas_config(s)
    assert permissoes.abas_config(g) == list(permissoes.ABAS_CONFIG)
    permissoes.salvar({"operador": ["legenda", "inexistente"], "supervisor": []})
    assert permissoes.matriz() == {"operador": {"legenda"}, "supervisor": set(), "lider": set(), "tecnico": set()}
    assert permissoes.abas_config(o) == ["paradas", "funcionarios"]
    assert not permissoes.pode(None, "ia")


def test_banco_antigo_ganha_o_papel_supervisor(banco, tmp_path):
    import app.ai.db as geral
    from app.auth import db as usuarios
    caminho = tmp_path / "antigo.db"
    c = sqlite3.connect(caminho)
    c.execute("""CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('gestor','operador')),
        must_change_password INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL)""")
    c.execute("ALTER TABLE users ADD COLUMN full_name TEXT")
    c.execute("INSERT INTO users (username, password_hash, role, created_at, full_name) VALUES ('ana','x','gestor',0,'Ana')")
    c.commit(); c.close()
    original = geral.DB_PATH
    geral.DB_PATH = caminho
    try:
        usuarios._init()
        usuarios.create_user("sup", "senha-1234", "supervisor")
        with geral.get_conn() as c2:
            assert [tuple(r) for r in c2.execute("SELECT username, role, full_name FROM users ORDER BY id")] == \
                [("ana", "gestor", "Ana"), ("sup", "supervisor", None)]
        usuarios._init()                                       # segunda vez: não refaz nada
    finally:
        geral.DB_PATH = original


def test_regras_valem_no_servidor(cliente, banco):
    # --- operador (padrão): executa OP e aponta, não planeja nem edita cadastros
    como(cliente, "gest")
    oid = cliente.post("/api/mes/ordens", json={"produto_codigo": "P1", "produto_descricao": "Peça",
                                                "quantidade": 10, "maquina_id": 1}).json()["id"]
    como(cliente, "oper")
    assert cliente.post("/api/mes/ordens", json={"produto_codigo": "P1", "quantidade": 1}).status_code == 403
    assert cliente.post(f"/api/mes/ordens/{oid}/liberar").status_code == 403
    assert cliente.post(f"/api/mes/ordens/{oid}/iniciar").status_code == 200
    assert cliente.post("/api/mes/produtos", json={"codigo": "X", "descricao": "Xis"}).status_code == 403
    assert cliente.get("/config", follow_redirects=False).status_code == 403
    assert cliente.get("/admin/auditoria").status_code == 403
    assert cliente.get("/ai").status_code == 200
    menu = cliente.get("/mes").text
    assert 'href="/users"' not in menu and 'href="/config"' not in menu and 'id="btn-nova-op"' not in menu

    # --- supervisor (padrão): planeja e cadastra, mas nada de Admin/usuários/coleta/integração
    como(cliente, "supe")
    assert cliente.post(f"/api/mes/ordens/{oid}/pausar").status_code == 200
    assert cliente.post("/api/mes/produtos", json={"codigo": "X", "descricao": "Xis"}).status_code == 200
    assert cliente.get("/config").status_code == 200
    for rota in ("/admin", "/users", "/api/mes/config", "/api/mes/integracao"):
        assert cliente.get(rota).status_code == 403, rota
    assert cliente.post("/users/permissoes", data={"supervisor": "auditoria"}).status_code == 403
    pagina = cliente.get("/config").text
    assert 'data-aba="produtos"' in pagina and 'data-aba="coleta"' not in pagina and 'data-aba="geral"' not in pagina

    # --- gestor muda as permissões: operador ganha a legenda e perde a IA
    como(cliente, "gest")
    r = cliente.post("/users/permissoes", data={"operador": ["op_executar", "legenda"], "supervisor": ["auditoria"]},
                     follow_redirects=False)
    assert r.status_code == 303
    como(cliente, "oper")
    assert cliente.post("/api/mes/legenda", json={"tipo": "motivo", "codigo": "7", "nome": "Manutenção"}).status_code == 200
    assert cliente.get("/ai").status_code == 403
    assert cliente.post("/api/mes/refugos", json={"ordem_id": oid, "quantidade": 1, "motivo_id": 1}).status_code == 403
    como(cliente, "supe")
    assert cliente.get("/admin/auditoria").status_code == 200
    assert cliente.post("/api/mes/produtos", json={"codigo": "Y", "descricao": "Ypsilon"}).status_code == 403

    # --- troca de papel pela tela e recusas na auditoria
    como(cliente, "gest")
    from app.auth.db import get_user_by_username
    oid1 = get_user_by_username("oper")[0].id
    assert cliente.post(f"/users/{oid1}/role", data={"role": "supervisor"}, follow_redirects=False).status_code == 303
    assert get_user_by_username("oper")[0].role == "supervisor"
    from app import auditoria
    recusas = [a["acao"] for a in auditoria.listar(so_falhas=True)]
    assert "Criou ordem de produção" in recusas and "Alterou as permissões dos papéis" in recusas


def test_moldes_sem_licenca_nao_liga_pela_configuracao(cliente, banco):
    """Antes era um liga/desliga livre; agora depende da licença (ver test_modulos)."""
    como(cliente, "gest")
    assert 'href="/moldes"' not in cliente.get("/mes").text                      # sem licença
    assert cliente.get("/moldes", follow_redirects=False).headers["location"] == "/mes"
    cliente.post("/config/modulos", data={"modulo": "moldes", "visivel": "1"}, follow_redirects=False)
    assert 'href="/moldes"' not in cliente.get("/mes").text                      # mostrar ≠ liberar
    assert cliente.get("/moldes", follow_redirects=False).status_code == 303
    como(cliente, "supe")
    assert cliente.post("/config/modulos", data={"modulo": "moldes", "visivel": "0"}).status_code == 403


def test_papeis_lider_de_producao_e_tecnico(banco):
    from app.auth.db import PAPEIS, User, create_user, set_role
    assert list(PAPEIS) == ["gestor", "supervisor", "lider", "tecnico", "operador"]
    assert permissoes.CONFIGURAVEIS == ("supervisor", "lider", "tecnico", "operador")
    lid, tec = User(1, "l", "lider", False, 0), User(2, "t", "tecnico", False, 0)
    # padrões pensados para o nome (o gestor muda na página Usuários)
    assert permissoes.pode(lid, "refugo_excluir") and permissoes.pode(lid, "operadores")
    assert not permissoes.pode(lid, "op_planejar") and not permissoes.pode(lid, "manutencao")
    assert permissoes.pode(tec, "manutencao") and permissoes.pode(tec, "estatistica")
    assert not permissoes.pode(tec, "op_executar") and not permissoes.pode(tec, "custos")
    u = create_user("lucas", "senha-1234", "lider")
    set_role(u.id, "tecnico")
    with pytest.raises(ValueError, match="Papel inválido"):
        create_user("xis", "senha-1234", "chefe")
    # instalação que já tinha salvo a matriz antiga (sem os papéis novos) usa o padrão deles
    from app.admin.settings import _set
    _set("permissoes", '{"operador": ["ia"], "supervisor": ["ia"]}')
    assert permissoes.matriz()["tecnico"] == set(permissoes.PADRAO["tecnico"])


def test_banco_com_tres_papeis_ganha_os_novos(banco, tmp_path):
    import app.ai.db as geral
    from app.auth import db as usuarios
    caminho = tmp_path / "tres.db"
    c = sqlite3.connect(caminho)
    c.execute("""CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('gestor','supervisor','operador')),
        must_change_password INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL)""")
    c.execute("INSERT INTO users (username, password_hash, role, created_at) VALUES ('ana','x','supervisor',0)")
    c.commit(); c.close()
    original = geral.DB_PATH
    geral.DB_PATH = caminho
    try:
        usuarios._init()
        usuarios.create_user("tito", "senha-1234", "tecnico")
        usuarios.create_user("lia", "senha-1234", "lider")
        with geral.get_conn() as c2:
            assert [tuple(r) for r in c2.execute("SELECT username, role FROM users ORDER BY id")] ==                 [("ana", "supervisor"), ("tito", "tecnico"), ("lia", "lider")]
            with pytest.raises(sqlite3.IntegrityError):              # o banco continua travando papel errado
                c2.execute("INSERT INTO users (username, password_hash, role, created_at) VALUES ('z','x','chefe',0)")
    finally:
        geral.DB_PATH = original


def test_tela_de_usuarios_com_os_papeis_novos(cliente, banco):
    como(cliente, "gest")
    pagina = cliente.get("/users").text
    assert 'value="lider">Líder de produção' in pagina and 'value="tecnico">Técnico' in pagina
    assert "Supervisor, Líder de produção, Técnico, Operador" in pagina
    r = cliente.post("/users/permissoes", data={"tecnico": ["manutencao", "custos"], "lider": ["apontar"]},
                     follow_redirects=False)
    assert r.status_code == 303
    assert permissoes.matriz()["tecnico"] == {"manutencao", "custos"} and permissoes.matriz()["lider"] == {"apontar"}
