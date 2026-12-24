"""Módulos licenciados: assinatura, vencimento/carência, transição, menu e rotas."""
import base64
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.responses import HTMLResponse

from app.modulos import assinatura, licenca, registro
from app.modulos.catalogo import CATALOGO, Modulo

HOJE = date(2026, 11, 28)
RAIZ = Path(__file__).resolve().parent.parent


def _pub(chave) -> str:
    return base64.b64encode(chave.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


@pytest.fixture()
def chave(banco, monkeypatch):
    """Par de chaves só do teste: o app passa a confiar nele."""
    k = Ed25519PrivateKey.generate()
    monkeypatch.setattr(assinatura, "CHAVE_PUBLICA_B64", _pub(k))
    monkeypatch.setattr(licenca, "_hoje", lambda: HOJE)
    return k


def emitir(chave, validade=None, modulos=None, instalacao=None, maquinas=None) -> str:
    return assinatura.codificar({
        "v": 1, "instalacao": instalacao or licenca.instalacao_id(), "cliente": "Fábrica Teste",
        "emitida": "2026-11-01", "validade": validade, "maquinas": maquinas,
        "modulos": modulos if modulos is not None else {"moldes": "proprio"}}, chave)


# ------------------------------------------------------------ assinatura

def test_assinatura_confere_e_recusa_adulteracao(chave):
    texto = emitir(chave)
    assert assinatura.decodificar(texto)["cliente"] == "Fábrica Teste"
    pre, corpo, sig = texto.split(".")
    outro = assinatura._b64e(assinatura._b64d(corpo).replace(b"moldes", b"qualid"))
    for ruim in (f"{pre}.{outro}.{sig}", texto[:-4] + "AAAA", "lixo", "JKLIC1.a.b",
                 emitir(Ed25519PrivateKey.generate())):
        with pytest.raises(assinatura.LicencaInvalida):
            assinatura.decodificar(ruim)


def test_codigo_da_instalacao_e_estavel(banco):
    a = licenca.instalacao_id()
    assert a == licenca.instalacao_id() and a.startswith("JK-") and len(a) == 17


# ------------------------------------------------------------ vencimento

def test_sem_licenca_libera_so_o_nucleo(chave):
    assert licenca.estado().situacao == "sem_licenca"
    assert registro.situacao("moldes").estado == "desligado"
    assert registro.resumo()["menu"] == []


def test_licenca_de_outra_instalacao_nao_instala(chave):
    with pytest.raises(licenca.LicencaInvalida, match="outra|instalação"):
        licenca.instalar(emitir(chave, instalacao="JK-AAAA-BBBB-CCCC"))
    assert licenca.estado().situacao == "sem_licenca"


@pytest.mark.parametrize("dias,situacao,modulo", [
    (10, "valida", "ativo"),            # vence daqui a 10 dias
    (0, "valida", "ativo"),             # vence hoje: ainda vale
    (-10, "carencia", "ativo"),         # venceu há 10 dias: carência de 30
    (-30, "carencia", "ativo"),
    (-31, "vencida", "leitura"),        # passou a carência: só consulta, nada some
])
def test_validade_carencia_e_modo_leitura(chave, dias, situacao, modulo):
    licenca.instalar(emitir(chave, validade=(HOJE + timedelta(days=dias)).isoformat()))
    est = licenca.estado()
    assert est.situacao == situacao
    assert registro.situacao("moldes").estado == modulo
    assert registro.liberado("moldes") is True
    assert registro.liberado("moldes", escrita=True) is (modulo == "ativo")


def test_licenca_sem_vencimento(chave):
    est = licenca.instalar(emitir(chave, validade=None))
    assert est.situacao == "valida" and est.dias is None
    assert registro.situacao("moldes").motivo == "licenca"


def test_modulo_ainda_nao_construido_nunca_liga(chave):
    licenca.instalar(emitir(chave, modulos={"moldes": "proprio", "energia": "proprio"}))
    assert registro.situacao("energia").estado == "desligado"
    assert registro.situacao("energia").motivo == "indisponivel"


def test_dependencia_rebaixa_o_modulo(chave, monkeypatch):
    falsos = {"base": Modulo("base", "Base", "", "fabril", disponivel=True),
              "filho": Modulo("filho", "Filho", "", "fabril", depende=("base",), disponivel=True)}
    monkeypatch.setattr(registro, "POR_ID", {**registro.POR_ID, **falsos})
    licenca.instalar(emitir(chave, modulos={"filho": "proprio"}))
    s = registro.situacao("filho")
    assert (s.estado, s.motivo) == ("desligado", "dependencia")
    licenca.instalar(emitir(chave, modulos={"filho": "proprio", "base": "proprio"}))
    assert registro.situacao("filho").estado == "ativo"


def test_licenca_corrompida_no_banco_vira_invalida(chave):
    from app.admin.settings import _set
    _set("licenca", "JKLIC1.xx.yy")
    assert licenca.estado().situacao == "invalida"
    assert registro.situacao("moldes").estado == "desligado"


# ------------------------------------------------------------ transição

def test_quem_ja_usava_moldes_ganha_30_dias(chave):
    from app.admin.settings import _set
    _set("modulo_moldes", "1")                      # liga/desliga antigo, antes da licença
    s = registro.situacao("moldes", hoje=HOJE)
    assert (s.estado, s.motivo, s.ate) == ("ativo", "transicao", "2026-12-28")
    assert registro.situacao("moldes", hoje=date(2026, 12, 28)).estado == "ativo"
    assert registro.situacao("moldes", hoje=date(2026, 12, 29)).estado == "desligado"
    licenca.instalar(emitir(chave))                 # instalou a licença: acabou a transição
    assert registro.situacao("moldes", hoje=date(2027, 3, 1)).motivo == "licenca"


def test_esconder_do_menu_nao_desliga(chave):
    licenca.instalar(emitir(chave))
    assert [m[2] for m in registro.resumo()["menu"]] == ["moldes"]
    registro.ocultar("moldes", True)
    assert registro.resumo()["menu"] == [] and registro.liberado("moldes")
    with pytest.raises(ValueError):
        registro.ocultar("financeiro", True)


# ------------------------------------------------------------ telas e rotas

@pytest.fixture()
def cliente(chave, maq):
    from fastapi.testclient import TestClient
    import app.main as principal
    from app.auth.db import create_user, get_user_by_username
    for nome, papel in (("gest", "gestor"), ("oper", "operador")):
        if not get_user_by_username(nome):
            create_user(nome, "senha-de-teste-123", papel)
    return TestClient(principal.app)


def como(cliente, usuario):
    cliente.cookies.clear()
    r = cliente.post("/login", data={"username": usuario, "password": "senha-de-teste-123", "next": "/"},
                     follow_redirects=False)
    assert r.status_code == 303
    return cliente


def test_nenhuma_tela_repete_um_id(cliente, chave):
    """Com um id repetido, o clique de um formulário vai parar no outro."""
    import app.main as principal
    licenca.instalar(emitir(chave, modulos={m.id: "proprio" for m in CATALOGO}))
    como(cliente, "gest")
    telas = [r.path for r in principal.app.routes
             if "GET" in getattr(r, "methods", ()) and getattr(r, "response_class", None) is HTMLResponse and "{" not in r.path]
    assert {"/config", "/mes", "/gestao"} <= set(telas)
    for tela in telas:
        html = re.sub(r"<script.*?</script>", "", cliente.get(tela).text, flags=re.S)
        ids = re.findall(r'\bid="([^"]+)"', html)
        assert len(ids) == len(set(ids)), (tela, sorted({i for i in ids if ids.count(i) > 1}))


def test_moldes_bloqueado_sem_licenca_no_servidor(cliente):
    como(cliente, "gest")
    assert cliente.get("/moldes", follow_redirects=False).status_code == 303
    assert cliente.get("/api/moldes?platform=jkcontrol").status_code == 403
    assert 'href="/moldes"' not in cliente.get("/mes").text


def test_gestor_instala_licenca_pela_tela(cliente):
    como(cliente, "gest")
    pagina = cliente.get("/admin/licenca")
    assert pagina.status_code == 200 and licenca.instalacao_id() in pagina.text
    texto = emitir(cliente_chave(cliente), maquinas=1)
    r = cliente.post("/admin/licenca", data={"texto": texto}, follow_redirects=False)
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    assert cliente.get("/moldes").status_code == 200
    assert 'href="/moldes"' in cliente.get("/mes").text
    pagina = cliente.get("/admin/licenca").text
    assert "Fábrica Teste" in pagina and "a licença cobre 1" in pagina     # 2 máquinas ativas, limite 1

    cliente.post("/config/modulos", data={"modulo": "moldes", "visivel": "0"})
    assert 'href="/moldes"' not in cliente.get("/mes").text and cliente.get("/moldes").status_code == 200

    ruim = cliente.post("/admin/licenca", data={"texto": "qualquer coisa"}, follow_redirects=False)
    assert "error=" in ruim.headers["location"]

    from app import auditoria
    acoes = [a["acao"] for a in auditoria.listar()]
    assert "Instalou licença" in acoes and "Mostrou/escondeu um módulo no menu" in acoes
    corpo_lic = texto.split(".")[1][:20]
    assert not any(corpo_lic in str(a) for a in auditoria.listar())        # a licença não vai para o log


def test_operador_nao_mexe_na_licenca(cliente):
    como(cliente, "oper")
    assert cliente.get("/admin/licenca").status_code in (302, 303, 403)
    assert cliente.post("/admin/licenca", data={"texto": "x"}, follow_redirects=False).status_code in (302, 303, 403)


def test_faixa_de_aviso_so_para_o_gestor(cliente):
    licenca.instalar(emitir(cliente_chave(cliente), validade=(HOJE - timedelta(days=5)).isoformat()))
    assert "Ver licença" in como(cliente, "gest").get("/mes").text
    assert "Ver licença" not in como(cliente, "oper").get("/mes").text


def cliente_chave(cliente):
    """A chave do teste está no fixture `chave`; recupera pela pública configurada."""
    return _CHAVES[assinatura.CHAVE_PUBLICA_B64]


_CHAVES: dict = {}


@pytest.fixture(autouse=True)
def _guardar_chave(request):
    if "chave" in request.fixturenames:
        k = request.getfixturevalue("chave")
        _CHAVES[assinatura.CHAVE_PUBLICA_B64] = k


# ------------------------------------------------------------ gerador

def test_gerador_emite_licenca_que_o_app_aceita(tmp_path):
    chave_arq = tmp_path / "privada.pem"
    rodar = lambda *a: subprocess.run([sys.executable, str(RAIZ / "tools/licenca/gerar_licenca.py"),
                                       "--chave", str(chave_arq), *a],
                                      capture_output=True, text=True, encoding="utf-8", cwd=tmp_path)
    r = rodar("chaves")
    assert r.returncode == 0, r.stderr
    pub = r.stdout.strip().splitlines()[-1]
    assert rodar("chaves").returncode != 0                       # não sobrescreve sem --forcar
    r = rodar("emitir", "--instalacao", "JK-ABCD-EFGH-JKLM", "--cliente", "X", "--modulos", "moldes",
              "--validade", "2027-12-31", "--saida", "x.lic")
    assert r.returncode == 0, r.stderr
    payload = assinatura._decodificar((tmp_path / "x.lic").read_text(encoding="utf-8").strip(), pub)
    assert payload["modulos"] == {"moldes": "proprio"} and payload["instalacao"] == "JK-ABCD-EFGH-JKLM"
    assert rodar("emitir", "--instalacao", "JK-ABCD-EFGH-JKLM", "--cliente", "X",
                 "--modulos", "estoque").returncode != 0         # falta a dependência
    assert rodar("emitir", "--instalacao", "errado", "--cliente", "X", "--modulos", "moldes").returncode != 0
    assert not (tmp_path / "ai_history.db").exists()             # gerador não abre banco do app
