"""Nome no painel: o crachá lido no 43B volta com o nome do funcionário, por MQTT."""
import asyncio
import json
import ssl
import time

import pytest

from app import cadastros as legenda
from app.mes import cracha
from broker_mqtt import Broker

A, B = "jkcontrol_display_43b", "painel_outra_empresa"
TOKEN = "token-do-nexus-no-painel"


def fun_rfid(label=A):
    return f"v1.6/devices/{label}/fun_rfid"


def lido(matricula, **extra):
    """O que o painel publica: a matrícula vai no contexto e o value é sempre 1."""
    return json.dumps({"value": 1, "context": {"fun_rfid": matricula, "rssi": -50, "fw": "v2.4.9", **extra}}).encode()


def funcionario(codigo, nome, ativo=True):
    legenda.create_codigo("funcionario", codigo, nome)
    if not ativo:
        item = next(c for c in legenda.list_codigos("funcionario") if c.nome == nome)
        legenda.update_codigo(item.id, ativo=False)


@pytest.fixture()
def nexus(banco, monkeypatch):
    """Roda um cenário com o broker no ar e o Nexus conectado ao painel A."""
    monkeypatch.setenv("MES_COLETOR", "1")
    monkeypatch.setattr(cracha, "ESPERA_MIN_S", 0.05)
    monkeypatch.setattr(cracha, "ESPERA_MAX_S", 0.2)

    def rodar(cenario, conectado=True, **broker):
        async def tudo():
            async with Broker({A: TOKEN, B: "token-b"}, **broker) as b:
                cracha.salvar_servidor({"host": "127.0.0.1", "porta": b.porta, "tls": bool(b.tls)})
                cracha.salvar_painel({"label": A, "token": TOKEN}, "ana")
                r = cracha.Respondedor()
                await r.aplicar()
                try:
                    if conectado:
                        await ate(r, "conectado")
                    return await cenario(b, r)
                finally:
                    await r.parar()
        return asyncio.run(asyncio.wait_for(tudo(), 20))
    return rodar


async def ate(r, situacao, label=A, prazo=5.0):
    fim = time.monotonic() + prazo
    while (r.status().get(label) or {}).get("situacao") != situacao:
        assert time.monotonic() < fim, f"esperava '{situacao}': {r.status()}"
        await asyncio.sleep(0.005)
    return r.status()[label]


# ------------------------------------------------------------- contrato
def test_contrato_das_mensagens():
    ler = cracha.ler_cracha
    assert ler(lido("001234")) == "001234"                       # como veio, com os zeros
    assert ler(b'{"value": 1, "context": {"fun_rfid": 333333}}') == "333333"
    for ruim in (b"", b"1", b"[]", b"nao e json", b'{"value": 1}', b'{"value": 333333, "context": null}',
                 lido(""), lido("  "), lido(None), lido(True), lido("9" * 65), b"\xff\xfe"):
        assert ler(ruim) is None, ruim
    assert json.loads(cracha.montar_resposta("333333", "JOAO SILVA")) == \
        {"value": 1, "context": {"fun_rfid": "333333", "nome": "JOAO SILVA"}}
    assert json.loads(cracha.montar_resposta("001234", None)) == {"value": 0, "context": {"fun_rfid": "001234"}}
    # a fonte do painel só tem ASCII
    assert cracha.nome_para_tela("João  da Conceição Nº 2") == "Joao da Conceicao No 2"


# ------------------------------------------------------------- resposta
def test_responde_com_o_nome_na_hora(nexus):
    funcionario("333333", "JOÃO SILVA")

    async def cenario(b, r):
        t0 = time.monotonic()
        b.painel_publica(fun_rfid(), lido("333333"))
        ((quando, usuario, topico, corpo, qos, retida),) = await b.respostas(1)
        assert quando - t0 < 1
        assert (usuario, topico, qos, retida) == (A, f"v1.6/devices/{A}/fun_nome", 1, False)
        assert json.loads(corpo) == {"value": 1, "context": {"fun_rfid": "333333", "nome": "JOAO SILVA"}}
        client_id, _, sessao_limpa = b.logins_feitos[0]
        assert client_id.startswith("nexus-") and not sessao_limpa
        await asyncio.sleep(0.05)
        s = r.status()[A]
        assert (s["respondidos"], s["sem_cadastro"], s["ultimo"]["matricula"], s["ultimo"]["encontrado"]) == \
            (1, 0, "333333", True)
        assert TOKEN not in repr(r.status()) and TOKEN not in repr(cracha.acessos())
    nexus(cenario)


def test_sem_cadastro_responde_zero_e_repete_a_matricula_como_veio(nexus):
    funcionario("1234", "MARIA SOUZA")                           # na legenda, sem os zeros do cartão
    funcionario("777", "EX FUNCIONARIO", ativo=False)

    async def cenario(b, r):
        for m in ("999999", "001234", "777"):
            b.painel_publica(fun_rfid(), lido(m))
        assert [json.loads(p[3]) for p in await b.respostas(3)] == [
            {"value": 0, "context": {"fun_rfid": "999999"}},
            {"value": 1, "context": {"fun_rfid": "001234", "nome": "MARIA SOUZA"}},
            {"value": 0, "context": {"fun_rfid": "777"}}]
    nexus(cenario)


def test_matricula_de_outra_empresa_nunca_devolve_nome(nexus, banco, tmp_path):
    """Duas empresas, dois Nexus, a mesma matrícula. Cada instalação só enxerga o próprio cadastro."""
    import app.ai.db as banco_geral
    daqui = banco_geral.DB_PATH
    banco_geral.DB_PATH = tmp_path / "outra_empresa.db"          # o cadastro da outra empresa
    legenda._init()
    funcionario("1234", "FUNCIONARIO DA OUTRA EMPRESA")
    funcionario("5555", "SEGUNDO DA OUTRA EMPRESA")
    banco_geral.DB_PATH = daqui
    funcionario("1234", "JOAO DAQUI")

    async def cenario(b, r):
        consultadas, consultar = [], r._consultar
        r._consultar = lambda m: consultadas.append(m) or consultar(m)
        b.painel_publica(fun_rfid(), lido("1234"))               # existe nas duas
        b.painel_publica(fun_rfid(), lido("5555"))               # só existe na outra
        respostas = [json.loads(p[3]) for p in await b.respostas(2)]
        assert respostas == [{"value": 1, "context": {"fun_rfid": "1234", "nome": "JOAO DAQUI"}},
                             {"value": 0, "context": {"fun_rfid": "5555"}}]
        # crachá do painel da outra empresa, mesmo que o broker o entregasse: nem consulta
        (sessao,) = b.sessoes.values()
        assert sessao["assina"] == {f"v1.6/devices/{A}/{v}" for v in ("fun_rfid", "op_rfid", "status")}
        b.entregar(sessao, fun_rfid(B), lido("1234"))
        await asyncio.sleep(0.4)
        assert len(b.publicadas) == 2 and consultadas == ["1234", "5555"]
    nexus(cenario)


def test_login_de_outro_painel_nao_le_nem_responde(nexus):
    """O login do painel A apontado para o painel B: o broker derruba, e a tela diz por quê."""
    async def cenario(b, r):
        cracha.excluir_painel(cracha.listar_paineis()[0]["id"])
        cracha.salvar_painel({"label": B, "usuario": A, "token": TOKEN})
        await r.aplicar()
        s = await ate(r, "sem_permissao", B)
        assert "Confira se o token é dele" in s["detalhe"] and A not in r.status()
        assert b.publicadas == []
    nexus(cenario)


def test_painel_mal_cadastrado_nao_derruba_os_outros(nexus):
    """B cadastrado com o login de A: o broker derruba a conexão de B, e A segue respondendo."""
    funcionario("42", "ANA LIMA")

    async def cenario(b, r):
        cracha.salvar_painel({"label": B, "usuario": A, "token": TOKEN})
        await r.aplicar()
        await ate(r, "sem_permissao", B)
        b.painel_publica(fun_rfid(), lido("42"))
        assert json.loads((await b.respostas(1))[0][3])["context"]["nome"] == "ANA LIMA"
        assert r.status()[A]["situacao"] == "conectado"
        client_ids = [c for c, _, _ in b.logins_feitos]
        assert client_ids.count(client_ids[0]) == 1              # a conexão de A é a mesma desde o início
    nexus(cenario)


def test_rajada_de_crachas_atrasados_sai_na_ordem_e_com_respiro(nexus):
    """Painel que estava sem rede despeja a fila: responde todos, sem dois na mesma janela de 250 ms."""
    funcionario("1", "UM SOZINHO")

    async def cenario(b, r):
        for m in ("1", "2", "3", "1"):
            b.painel_publica(fun_rfid(), lido(m), qos=1)
        p = await b.respostas(4)
        assert [json.loads(x[3])["context"]["fun_rfid"] for x in p] == ["1", "2", "3", "1"]
        assert min(b_[0] - a_[0] for a_, b_ in zip(p, p[1:])) >= 0.28
    nexus(cenario)


def test_retida_e_ilegivel_nao_geram_resposta(nexus):
    async def cenario(b, r):
        b.painel_publica(fun_rfid(), lido("1234"), retida=True)  # o broker reenvia a guardada ao assinar
        b.painel_publica(fun_rfid(), b"333333")
        b.painel_publica(fun_rfid(), lido("8"))
        await b.respostas(2, prazo=0.6)
        assert [json.loads(p[3])["context"]["fun_rfid"] for p in b.publicadas] == ["8"]
    nexus(cenario)


# ------------------------------------------------------------- quedas e recusas
def test_cracha_lido_com_o_nexus_fora_e_respondido_na_volta(nexus):
    funcionario("42", "ANA LIMA")

    async def cenario(b, r):
        await r.parar()                                          # atualização do mini PC
        await asyncio.sleep(0.05)
        b.painel_publica(fun_rfid(), lido("42"))
        novo = cracha.Respondedor()                              # processo novo, mesma instalação
        await novo.aplicar()
        try:
            assert json.loads((await b.respostas(1))[0][3])["context"]["nome"] == "ANA LIMA"
            assert b.logins_feitos[0][0] == b.logins_feitos[1][0]
        finally:
            await novo.parar()
    nexus(cenario)


def test_broker_cai_e_o_nexus_reconecta_sozinho(nexus):
    async def cenario(b, r):
        b.derrubar_todos()
        assert "encerrou" in (await ate(r, "sem_conexao"))["detalhe"]
        await ate(r, "conectado")
        b.painel_publica(fun_rfid(), lido("7"))
        assert len(await b.respostas(1)) == 1
    nexus(cenario)


def test_resposta_negada_desiste_do_cracha_e_avisa(nexus):
    """O broker derruba quem publica sem permissão: não pode virar um laço sem fim."""
    async def cenario(b, r):
        b.negar_publicacao = True
        b.painel_publica(fun_rfid(), lido("7"))
        assert "ao receber o nome" in (await ate(r, "sem_resposta"))["detalhe"]
        await asyncio.sleep(0.5)                                 # reconectou e não insiste no mesmo crachá
        assert b.negadas == cracha.TENTATIVAS and b.publicadas == []
        b.negar_publicacao = False
        b.painel_publica(fun_rfid(), lido("8"))
        await b.respostas(1)
        await ate(r, "conectado")                                # voltou a responder: o aviso some
    nexus(cenario)


def test_cadastro_fora_do_ar_nao_vira_sem_cadastro(nexus):
    async def cenario(b, r):
        def falha(_):
            raise RuntimeError("banco ocupado")
        r._consultar = falha
        b.painel_publica(fun_rfid(), lido("7"))
        assert "cadastro" in (await ate(r, "sem_resposta"))["detalhe"]
        assert b.publicadas == []
    nexus(cenario)


def test_plataforma_reiniciando_recusa_o_token_certo_e_o_nexus_volta_sozinho(nexus):
    funcionario("42", "ANA LIMA")

    async def cenario(b, r):
        b.logins.clear()                                         # o servidor de login está fora
        b.derrubar_todos()
        await ate(r, "recusado")
        b.painel_publica(fun_rfid(), lido("42"))
        await asyncio.sleep(0.3)
        assert b.publicadas == []
        b.logins[A] = TOKEN                                      # voltou, e ninguém mexeu no Nexus
        await ate(r, "conectado")
        assert json.loads((await b.respostas(1))[0][3])["context"]["nome"] == "ANA LIMA"
    nexus(cenario)


def test_token_errado_avisa_e_volta_ao_salvar_o_certo(nexus):
    async def cenario(b, r):
        cracha.salvar_painel({"label": A, "token": "errado"})
        await r.aplicar()
        assert "não aceitou o token" in (await ate(r, "recusado"))["detalhe"]
        cracha.salvar_painel({"label": A, "token": TOKEN})
        await r.aplicar()
        await ate(r, "conectado")
        assert len(cracha.listar_paineis()) == 1                 # trocou o token, não duplicou o painel
    nexus(cenario)


def test_salvar_so_mexe_na_conexao_que_mudou(nexus):
    async def cenario(b, r):
        cracha.salvar_painel({"label": B, "token": "token-b"})
        await r.aplicar()
        await ate(r, "conectado", B)
        assert [u for _, u, _ in b.logins_feitos] == [A, B]      # a de A não caiu
        cracha.excluir_painel(next(p["id"] for p in cracha.listar_paineis() if p["label"] == B))
        await r.aplicar()
        assert list(r.status()) == [A]
        await asyncio.sleep(0.05)
        assert [s["usuario"] for s in b.sessoes.values() if s["escritor"]] == [A]
    nexus(cenario)


def test_cada_painel_tem_a_sua_conexao(banco):
    """Broker local da fábrica: o mesmo usuário e senha atende todos os painéis."""
    for label in ("inj01", "inj02"):
        cracha.salvar_painel({"label": label, "usuario": "nexus", "token": "s"})
    cracha.salvar_painel({"label": "inj03", "token": "s"})
    acessos = cracha.acessos()
    assert [(a.label, a.usuario) for a in acessos] == [("inj01", "nexus"), ("inj02", "nexus"), ("inj03", "inj03")]
    assert len({a.client_id for a in acessos}) == 3              # repetido, um derrubaria o outro
    assert acessos == cracha.acessos()                           # e fixo: é a sessão guardada no broker


# ------------------------------------------------------------- TLS
def _certificado(pasta):
    """Certificado autoassinado para 127.0.0.1."""
    import datetime
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as s
    from cryptography.hazmat.primitives.asymmetric import ec
    chave = ec.generate_private_key(ec.SECP256R1())
    nome = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "broker de teste")])
    agora = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(1).not_valid_before(agora - datetime.timedelta(days=1))
            .not_valid_after(agora + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(chave, hashes.SHA256()))
    pem = cert.public_bytes(s.Encoding.PEM)
    (pasta / "c.pem").write_bytes(pem + chave.private_bytes(
        s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pasta / "c.pem")
    return ctx, pem.decode()


def test_tls_confere_o_certificado_antes_do_login(nexus, monkeypatch, tmp_path):
    tls, pem = _certificado(tmp_path)

    async def desconhecido(b, r):
        assert "certificado" in (await ate(r, "sem_conexao"))["detalhe"]
        assert b.logins_feitos == []                             # o token não saiu daqui
    nexus(desconhecido, conectado=False, tls=tls)

    async def conhecido(b, r):
        b.painel_publica(fun_rfid(), lido("7"))
        assert len(await b.respostas(1)) == 1
    monkeypatch.setattr(cracha, "contexto_tls", lambda: ssl.create_default_context(cadata=pem))
    nexus(conhecido, tls=tls)


def test_sem_tls_so_na_rede_local(banco):
    salvar = cracha.salvar_servidor
    assert cracha.servidor() == {"host": "jkcontrol.online", "porta": 8883, "tls": True}
    for host in ("jkcontrol.online", "8.8.8.8"):
        with pytest.raises(ValueError, match="Sem TLS só na rede local"):
            salvar({"host": host, "porta": 1883, "tls": False})
    for host in ("192.168.0.10", "10.1.2.3", "100.88.1.2", "localhost", "mosquitto", "nexus-industrial.local"):
        assert salvar({"host": host, "porta": "1883", "tls": False})["host"] == host
    for ruim in ({"host": "mqtts://jkcontrol.online", "porta": 8883}, {"host": "", "porta": 8883},
                 {"host": "jkcontrol.online/x", "porta": 8883}, {"host": "jkcontrol.online", "porta": 0},
                 {"host": "jkcontrol.online", "porta": "x"}):
        with pytest.raises(ValueError):
            salvar({**ruim, "tls": True})
    # gravado por fora da tela, também não conecta
    acesso = cracha.Acesso("p", "jkcontrol.online", 1883, False, "nexus-x", "u", "s")
    with pytest.raises(cracha.ErroMqtt, match="rede local"):
        asyncio.run(cracha.Respondedor()._atender(acesso, cracha._Painel("p")))


def test_chave_de_api_nao_entra_no_lugar_do_token(banco):
    """A chave ADMIN abre a conta inteira, e o token de um painel fica guardado."""
    chave = "ag_" + "0a1b" * 16
    for campos in ({"token": f" {chave} "}, {"token": "x", "usuario": chave}, {"token": "x", "label": chave}):
        with pytest.raises(ValueError, match="lista Máquinas do MES"):
            cracha.salvar_painel({"label": A, **campos}, "ana")
    assert cracha.listar_paineis() == []
    cracha.salvar_painel({"label": "ag_plasticos_inj01", "token": "eyJhbGciOi.x.y"}, "ana")      # empresa com esse prefixo
    assert [p["label"] for p in cracha.listar_paineis()] == ["ag_plasticos_inj01"]


# ------------------------------------------------------------- telas
def test_rotas_so_para_o_gestor_e_o_token_nunca_volta(banco, maq):
    from fastapi.testclient import TestClient
    import app.main as principal
    from app.auth import COOKIE_NAME, create_session_cookie
    from app.auth.db import create_user, get_user_by_username
    for nome, papel in (("gestor_t", "gestor"), ("oper_t", "operador")):
        if not get_user_by_username(nome):
            create_user(nome, "senha-de-teste", papel)
    cli = TestClient(principal.app)
    g, o = ({COOKIE_NAME: create_session_cookie(u)} for u in ("gestor_t", "oper_t"))
    url = "/api/mes/cracha"

    assert cli.get(url, cookies=o).status_code == 403
    assert cli.post(url + "/paineis", json={"label": A, "token": TOKEN}, cookies=o).status_code == 403
    assert cli.post(url + "/paineis", json={"label": "a/+", "token": TOKEN}, cookies=g).status_code == 400
    assert cli.post(url + "/paineis", json={"label": A}, cookies=g).status_code == 400
    r = cli.post(url + "/paineis", json={"label": A, "token": TOKEN}, cookies=g)
    assert r.status_code == 200 and TOKEN not in r.text
    assert cli.post(url + "/servidor", json={"host": "10.0.0.5", "porta": 1883, "tls": False}, cookies=g).json() == \
        {"host": "10.0.0.5", "porta": 1883, "tls": False}
    # a rota geral da coleta não passa por cima da validação
    cli.post("/api/mes/config", json={"cracha_host": "exemplo.com"}, cookies=g)

    d = cli.get(url, cookies=g)
    assert TOKEN not in d.text
    d = d.json()
    assert d["servidor"]["host"] == "10.0.0.5" and d["permitido"] is False       # MES_COLETOR=0 nos testes
    (p,) = d["paineis"]
    assert (p["label"], p["situacao"], p["atualizado_por"]) == (A, "desligado", "gestor_t")
    assert TOKEN not in cli.get("/api/mes/config", cookies=g).text

    from app import auditoria
    linhas = auditoria.listar()["registros"] if isinstance(auditoria.listar(), dict) else auditoria.listar()
    assert TOKEN not in json.dumps(linhas, ensure_ascii=False, default=str)
    assert any("painel que recebe o nome" in x["acao"] and f"label={A}" in x["detalhe"] for x in linhas)
    assert cli.delete(f"{url}/paineis/{p['id']}", cookies=g).status_code == 200
    assert cli.get(url, cookies=g).json()["paineis"] == []
