"""Login: quem abriu uma página sem estar logado volta para ela depois de entrar (a TV da fábrica, por exemplo)."""
import re
from html import unescape

import pytest

from test_fase1 import chave, cliente  # noqa: F401 (fixtures)

TV = "/mes/tv?porpagina=12&troca=20"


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
