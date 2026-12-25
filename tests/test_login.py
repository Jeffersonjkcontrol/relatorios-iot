"""Login: a volta para a página pedida (a TV da fábrica, por exemplo), por quanto tempo vale e o segredo que o assina."""
import importlib.util
import re
import time
from html import unescape

import pytest
from itsdangerous import URLSafeTimedSerializer

from test_fase1 import chave, cliente  # noqa: F401 (fixtures)

TV = "/mes/tv?porpagina=12&troca=20"
DIA = 24 * 3600
PUBLICOS = ("dev-only-secret-change-in-prod-32chars-min", "stringAleatoriaDe32CaracteresOuMais")


def entrar(cliente, pedido, senha="senha-de-teste-123"):
    r = cliente.post("/login", data={"username": "oper", "password": senha, "next": pedido}, follow_redirects=False)
    return r.headers["location"]


def test_a_tv_pede_login_e_a_pessoa_volta_para_ela(cliente):
    login = cliente.get(TV, follow_redirects=False).headers["location"]
    for _ in range(2):                                         # nem a senha errada faz perder a página
        pedido = unescape(re.search(r'name="next" value="([^"]*)"', cliente.get(login).text)[1])
        assert pedido == TV
        login = entrar(cliente, pedido, "errada")
    assert entrar(cliente, pedido) == TV
    assert "/api/live?platform=jkcontrol" in cliente.get(TV).text


@pytest.mark.parametrize("fora", ["https://exemplo.com", "//exemplo.com", "/\\exemplo.com", "exemplo.com", "javascript:alert(1)", ""])
def test_login_so_leva_a_uma_pagina_deste_app(cliente, fora):
    assert 'name="next" value="/"' in cliente.get("/login", params={"next": fora}).text
    assert entrar(cliente, fora) == "/"


# --------------------------------------------------------------- por quanto tempo vale
@pytest.fixture()
def daqui_a(monkeypatch):
    """Adianta o relógio do servidor: daqui_a(8 * DIA)."""
    agora = time.time()
    return lambda segundos: monkeypatch.setattr(time, "time", lambda: agora + segundos)


def login(cliente, usuario="oper"):
    """(o cookie, por quantos segundos o navegador o guarda)"""
    r = cliente.post("/login", data={"username": usuario, "password": "senha-de-teste-123"}, follow_redirects=False)
    cliente.cookies.clear()                 # como o navegador, o cliente de teste apagaria o vencido: vai no cabeçalho
    cookie, segundos = re.search(r"session=([^;]+);.*Max-Age=(\d+)", r.headers["set-cookie"]).groups()
    return cookie, int(segundos)


def vale(cliente, cookie):
    return cliente.get("/api/mes/resumo?periodo=hoje", headers={"Cookie": f"session={cookie}"}).status_code == 200


@pytest.mark.parametrize("dias", [1, 7, 90])
def test_o_login_vale_o_prazo_escolhido_no_admin(cliente, daqui_a, dias):
    from app.admin import set_session_max_age_days
    set_session_max_age_days(dias)
    cookie, no_navegador = login(cliente)
    assert no_navegador == dias * DIA
    daqui_a(dias * DIA - 60)
    assert vale(cliente, cookie)
    daqui_a(dias * DIA + 60)
    assert not vale(cliente, cookie)


def test_mudar_o_prazo_vale_para_os_proximos_logins(cliente, daqui_a):
    from app.admin import set_session_max_age_days
    set_session_max_age_days(30)
    antigo, _ = login(cliente)
    set_session_max_age_days(1)
    novo, _ = login(cliente)
    daqui_a(20 * DIA)
    assert vale(cliente, antigo) and not vale(cliente, novo)


def test_login_de_antes_da_atualizacao_vale_os_7_dias_que_valia(cliente, daqui_a):
    from app.auth import session
    antigo = session._serializer.dumps({"u": "oper"})
    daqui_a(6 * DIA)
    assert vale(cliente, antigo)
    daqui_a(8 * DIA)
    assert not vale(cliente, antigo)


def test_quem_tem_de_trocar_a_senha_tem_10_minutos(cliente, daqui_a):
    from app.auth.db import create_user
    create_user("novo", "senha-de-teste-123", "operador", must_change_password=True)
    cookie, no_navegador = login(cliente, "novo")
    assert no_navegador == 600

    def trocar():
        r = cliente.post("/change-password", data={"new_password": "outra-senha-456", "confirm": "outra-senha-456"},
                         headers={"Cookie": f"session={cookie}"}, follow_redirects=False)
        return r.headers["location"]

    daqui_a(700)
    assert "expirada" in trocar()
    daqui_a(500)
    assert trocar() == "/"


# --------------------------------------------------------------- o segredo que o assina
def ligar(monkeypatch, segredo=None):
    """O módulo do login como num servidor que acabou de ligar, com ou sem SESSION_SECRET."""
    from app.auth import session
    if segredo is None:
        monkeypatch.delenv("SESSION_SECRET", raising=False)
    else:
        monkeypatch.setenv("SESSION_SECRET", segredo)
    ficha = importlib.util.spec_from_file_location("login_recem_ligado", session.__file__)
    modulo = importlib.util.module_from_spec(ficha)
    ficha.loader.exec_module(modulo)
    return modulo


@pytest.mark.parametrize("no_env", [None, "", *PUBLICOS])
def test_cada_instalacao_cria_o_seu_segredo(banco, tmp_path, monkeypatch, no_env):
    import app.admin.settings as ajustes
    import app.ai.db as banco_geral
    aqui = ligar(monkeypatch, no_env)
    for publico in PUBLICOS:                                    # assinado por quem só leu o código
        forjado = URLSafeTimedSerializer(publico, salt="session-v1").dumps({"u": "admin"})
        assert aqui.decode_session_cookie(forjado) is None
    cookie = aqui.create_session_cookie("gest")
    assert ligar(monkeypatch, no_env).decode_session_cookie(cookie) == "gest"         # reiniciar não derruba ninguém
    monkeypatch.setattr(banco_geral, "DB_PATH", tmp_path / "outra_fabrica.db")
    ajustes._init()
    assert ligar(monkeypatch, no_env).decode_session_cookie(cookie) is None


def test_o_segredo_que_a_fabrica_definiu_continua_valendo(banco, monkeypatch):
    cookie = ligar(monkeypatch, "segredo-da-fabrica").create_session_cookie("gest")
    assert ligar(monkeypatch, "segredo-da-fabrica").decode_session_cookie(cookie) == "gest"
    assert ligar(monkeypatch).decode_session_cookie(cookie) is None
