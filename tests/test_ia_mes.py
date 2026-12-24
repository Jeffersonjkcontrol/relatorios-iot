"""IA ligada ao MES: ferramentas por licença e permissão, limpeza do resultado,
instruções por módulo, conversas separadas por usuário e o loop do agente."""
import asyncio
import base64
import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.ai import contexto_mes, mes_tools
from app.ai.providers import StreamChunk, ToolCall
from app.mes import cadastros, ordens
from app.mes.db import agora_ms
from app.modulos import assinatura, licenca

GESTOR = SimpleNamespace(role="gestor", username="gest")
SUPERVISOR = SimpleNamespace(role="supervisor", username="supe")
OPERADOR = SimpleNamespace(role="operador", username="oper")

NUCLEO = {n for n, f in mes_tools.FERRAMENTAS.items() if f.modulo is None}


@pytest.fixture(autouse=True)
def bancos_da_ia(banco):
    """O banco de teste é novo a cada teste: cria as tabelas da IA (conversas e conhecimento)."""
    from app.ai import db as ai_db, knowledge
    ai_db.init_db()
    knowledge._init()


@pytest.fixture()
def chave(banco, monkeypatch):
    k = Ed25519PrivateKey.generate()
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(assinatura, "CHAVE_PUBLICA_B64", base64.b64encode(pub).decode())
    return k


def licenciar(chave, *modulos):
    licenca.instalar(assinatura.codificar({
        "v": 1, "instalacao": licenca.instalacao_id(), "cliente": "T", "emitida": "2026-11-01",
        "validade": None, "maquinas": None, "modulos": {m: "proprio" for m in modulos}}, chave))


@pytest.fixture()
def mes(banco, maq):
    from app.mes import config
    config.set_("ativo", True)
    return maq


def nomes(user):
    return {f.nome for f in mes_tools.ferramentas_para(user)}


def nova_op(maq, numero_qtd=1000):
    pid = cadastros.salvar_produto({"codigo": "P-1", "descricao": "Tampa", "ciclo_padrao_s": 30, "cavidades": 2})
    return ordens.criar({"produto_id": pid, "maquina_id": maq["id"], "quantidade": numero_qtd}, "ana")


# ------------------------------------------------------------ o que é oferecido
def test_sem_mes_a_ia_fica_so_com_a_plataforma_iot(banco, maq):
    from app.ai import agent
    assert mes_tools.ferramentas_para(GESTOR) == []
    iot = {t.name for t in agent.ferramentas_iot(GESTOR)}
    assert {"compute_oee", "analyze_paradas", "generate_report_link"} <= iot
    prompt = agent.system_prompt(GESTOR)
    assert "DADOS DO MES" not in prompt and "analyze_paradas" in prompt
    assert contexto_mes.exemplos(GESTOR) == contexto_mes.EXEMPLOS_IOT


def test_mes_ativo_sem_licenca_da_so_o_nucleo(mes):
    from app.ai import agent
    assert nomes(GESTOR) == NUCLEO == nomes(OPERADOR)
    iot = {t.name: t for t in agent.ferramentas_iot(GESTOR)}
    assert "compute_oee" not in iot and "analyze_paradas" not in iot      # OEE/paradas vêm do MES
    assert iot["generate_report_link"].parameters["properties"]["tipo"]["enum"] == ["relatorio"]
    prompt = agent.system_prompt(GESTOR)
    assert "DADOS DO MES" in prompt and "MTBF" not in prompt
    assert "Não liberados na licença:" in prompt and "Manutenção" in prompt


def test_modulo_liberado_aparece_e_respeita_a_permissao(mes, chave):
    licenciar(chave, "manutencao", "cadastros_mestres", "ficha_tecnica", "custos", "pcp", "estoque")
    g, s, o = nomes(GESTOR), nomes(SUPERVISOR), nomes(OPERADOR)
    manut = {"manutencao_os", "manutencao_indicadores", "manutencao_preventivas"}
    assert manut <= g and manut <= s and manut <= o                      # aba aberta a todos
    assert {"custos_producao", "pcp_programacao", "estoque_saldos", "ficha_tecnica"} <= g
    assert "custos_producao" not in s and {"pcp_programacao", "estoque_saldos"} <= s
    assert not {"custos_producao", "pcp_programacao", "estoque_saldos", "ficha_tecnica"} & o
    assert "qualidade_inspecoes" not in g                                 # não licenciado
    sit = contexto_mes.situacao_modulos(OPERADOR)
    assert "Custos de produção" in sit["sem_permissao"] and "Manutenção" in sit["disponiveis"]
    assert "Qualidade" in sit["nao_liberados"]


def test_operador_sem_produto_de_permissao_e_avisado_no_prompt(mes, chave):
    from app.ai import agent
    licenciar(chave, "manutencao", "cadastros_mestres", "ficha_tecnica", "custos")
    p_oper, p_gest = agent.system_prompt(OPERADOR), agent.system_prompt(GESTOR)
    assert "MTBF" in p_oper                                               # conceito do módulo liberado
    assert "não tem permissão: " in p_oper and "Custos de produção" in p_oper
    assert "variação % positiva" in p_gest and "variação % positiva" not in p_oper
    assert "Operador" in p_oper and "financeiro" in p_oper                # perfil e recusa do que não é fábrica


def test_ferramenta_nao_oferecida_e_recusada_na_execucao(mes, chave):
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "custos")
    r = json.loads(asyncio.run(mes_tools.executar("custos_producao", {}, OPERADOR)))
    assert "não disponível" in r["error"]
    assert "error" in json.loads(asyncio.run(mes_tools.executar("nao_existe", {}, GESTOR)))
    assert json.loads(asyncio.run(mes_tools.executar("custos_producao", {}, GESTOR)))["ordens"] == []


def test_ordens_com_previsao_pelos_mesmos_dados_da_tela(mes):
    oid = nova_op(mes, 240)
    ordens.iniciar(oid, "joao")
    r = json.loads(asyncio.run(mes_tools.executar("mes_ordens", {"situacao": "em_producao"}, OPERADOR)))
    op = r["ordens"][0]
    assert op["numero"] == ordens.obter(oid)["numero"] and op["situacao"] == "Em produção"
    assert op["ritmo_pecas_h"] == 240 and op["base_da_previsao"].startswith("ciclo padrão")
    assert "previsao_termino" in op and "/" in op["previsao_termino"]     # data local, não epoch
    d = json.loads(asyncio.run(mes_tools.executar("mes_ordem", {"numero": op["numero"]}, OPERADOR)))
    assert d["execucoes"] and "custo" not in d and "materiais" not in d   # módulos desligados
    erro = json.loads(asyncio.run(mes_tools.executar("mes_ordem", {"numero": "OP-NAO-EXISTE"}, OPERADOR)))
    assert "não encontrada" in erro["error"]


def test_situacao_agora_oee_paradas_e_alertas_rodam_em_banco_vazio(mes):
    for nome, args in (("mes_maquinas_agora", {}), ("mes_oee", {"periodo": "7d"}),
                       ("mes_paradas", {"inicio": "2026-11-01", "fim": "2026-11-02"}), ("mes_alertas", {}),
                       ("mes_saude_contagem", {}), ("mes_lotes", {"busca": "x"}), ("mes_produtos_moldes", {})):
        r = json.loads(asyncio.run(mes_tools.executar(nome, args, OPERADOR)))
        assert "error" not in r, (nome, r)
    r = json.loads(asyncio.run(mes_tools.executar("mes_oee", {"inicio": "2026-11-02", "fim": "2026-11-01"}, GESTOR)))
    assert "depois do início" in r["error"]


# ------------------------------------------------------------ apoio
def test_maquina_por_codigo_nome_ou_numero(mes):
    assert mes_tools._maquina("INJ01")["codigo"] == "inj01"
    assert mes_tools._maquina("injetora 02")["codigo"] == "inj02"
    assert mes_tools._maquina("2")["codigo"] == "inj02"
    assert mes_tools._maquina("") is None
    with pytest.raises(ValueError, match="Cadastradas"):
        mes_tools._maquina("prensa 9")


def test_limpeza_do_resultado():
    agora = agora_ms()
    r = mes_tools._limpar({"id": 7, "maquina_id": 1, "cor": "#f00", "vazio": None, "nada": "",
                           "inicio_ms": agora, "duracao_ms": 90_000, "tempo_s": 3600, "ciclo_padrao_s": 45.123,
                           "oee": 0.5, "pct": 51.256, "itens": list(range(50))}, 10)
    assert set(r) == {"inicio", "duracao", "tempo", "ciclo_padrao_s", "oee_pct", "pct", "itens"}
    assert "/" in r["inicio"] and r["duracao"] == "1min" and r["tempo"] == "1h00"
    assert r["ciclo_padrao_s"] == 45.12 and r["oee_pct"] == 50.0 and r["pct"] == 51.26
    assert len(r["itens"]) == 11 and "+40 itens" in r["itens"][-1]


def test_compactar_respeita_o_teto():
    grande = [{"descricao": "x" * 500, "n": i} for i in range(200)]
    texto = mes_tools.compactar(grande)
    assert len(texto) <= mes_tools.LIMITE_CHARS + 120


# ------------------------------------------------------------ conversas por usuário
def test_cada_um_ve_so_as_proprias_conversas(banco):
    from app.ai import db as ai_db
    ai_db.init_db()
    a = ai_db.create_conversation("da ana", "p", "m", "ana")
    b = ai_db.create_conversation("do beto", "p", "m", "beto")
    antiga = ai_db.create_conversation("antiga", "p", "m")
    assert [c["id"] for c in ai_db.list_conversations(usuario="ana")] == [a]
    assert ai_db.get_conversation(b, usuario="ana") is None
    assert ai_db.delete_conversation(b, usuario="ana") is False and ai_db.get_conversation(b)
    assert {c["id"] for c in ai_db.list_conversations(usuario="gest", gestor=True)} == {antiga}
    assert ai_db.delete_conversation(a, usuario="ana") is True and ai_db.get_conversation(a) is None


def test_rotas_de_conversa_isolam_o_usuario(banco, maq):
    from fastapi.testclient import TestClient
    import app.main as principal
    from app.ai import db as ai_db
    from app.auth.db import create_user
    ai_db.init_db()
    for nome, papel in (("gest", "gestor"), ("oper", "operador")):
        create_user(nome, "senha-de-teste-123", papel)
    cid = ai_db.create_conversation("segredo do gestor", "p", "m", "gest")
    cli = TestClient(principal.app)
    assert cli.post("/login", data={"username": "oper", "password": "senha-de-teste-123", "next": "/"},
                    follow_redirects=False).status_code == 303
    assert cli.get("/api/ai/conversations").json() == []
    assert cli.get(f"/api/ai/conversations/{cid}").status_code == 404
    assert cli.delete(f"/api/ai/conversations/{cid}").status_code == 404
    r = cli.post("/api/ai/chat", json={"provider": "x", "model": "y", "message": "oi", "conversation_id": cid})
    assert r.status_code == 404 and len(ai_db.get_conversation(cid)["messages"]) == 0


# ------------------------------------------------------------ loop do agente
class ProvedorFalso:
    id, label, models, default_model = "falso", "Falso", ["m"], "m"

    def __init__(self, chamadas):
        self.chamadas = chamadas          # lista de nomes de ferramenta a pedir, uma por rodada
        self.vistos = []

    async def chat_stream(self, messages, tools, system, model):
        self.vistos.append({"tools": {t.name for t in tools}, "system": system, "messages": list(messages)})
        if self.chamadas:
            nome = self.chamadas.pop(0)
            yield StreamChunk(type="tool_call", tool_call=ToolCall(id=f"c{len(self.vistos)}", name=nome, arguments={}))
        else:
            yield StreamChunk(type="text", text="pronto")


def _rodar(provedor, user):
    from app.ai import agent
    from app.ai.providers import register

    async def coletar():
        return [e async for e in agent.run_turn(provedor.id, "m", [], "como está a fábrica?", user=user)]
    register(provedor)
    return asyncio.run(coletar())


def test_agente_oferece_e_executa_as_ferramentas_do_usuario(mes, chave):
    licenciar(chave, "cadastros_mestres", "ficha_tecnica", "custos")
    prov = ProvedorFalso(["mes_maquinas_agora", "custos_producao"])
    eventos = _rodar(prov, OPERADOR)
    chamadas = [e for e in eventos if e["type"] == "tool_call"]
    assert chamadas[0]["rotulo"] == "Máquinas agora"
    assert eventos[-1]["type"] == "done" and eventos[-1]["final_text"] == "pronto"
    oferecidas = prov.vistos[0]["tools"]
    assert "mes_maquinas_agora" in oferecidas and "custos_producao" not in oferecidas
    assert "compute_oee" not in oferecidas and "generate_report_link" in oferecidas
    respostas = [m for m in prov.vistos[-1]["messages"] if m.role == "tool"]
    assert '"contagem"' in respostas[0].text                              # dados reais do MES
    assert "não disponível" in respostas[1].text                         # pedido fora da permissão recusado
    assert "Perfil de quem pergunta: Operador" in prov.vistos[0]["system"]


def test_agente_recusa_ferramenta_iot_que_nao_foi_oferecida(mes):
    prov = ProvedorFalso(["compute_oee"])
    _rodar(prov, GESTOR)
    resp = [m for m in prov.vistos[-1]["messages"] if m.role == "tool"][0]
    assert "não está disponível" in resp.text


def test_dispositivo_sem_o_prefixo_da_empresa(monkeypatch):
    """O jkcontrol.online grava empresa_inj01; quem pergunta escreve "inj01" ou "injetora 01"."""
    from app.ai import tools

    async def devices(_plataforma):
        return [{"label": "empresa_inj01", "name": "INJETORA 01"}, {"label": "empresa_inj02", "name": "INJETORA 02"},
                {"label": "empresa_gateway", "name": None}]
    monkeypatch.setattr(tools, "_get_devices_cached", devices)

    def achar(texto):
        return asyncio.run(tools._resolve_device("jkcontrol", texto))
    assert {achar(x) for x in ("empresa_inj01", "inj01", "INJ 01", "inj-01", "Injetora 01", "01")} == {"empresa_inj01"}
    for texto, erro in (("inj0", "ambíguo"), ("inj90", "não encontrado"), ("-", "não informado")):
        with pytest.raises(ValueError, match=erro):
            achar(texto)
