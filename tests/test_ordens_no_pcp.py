"""Onde se planeja a OP (nova, completar, liberar, editar, cancelar e reabrir): na aba Ordens do PCP quando ele
está em uso; senão, em Fábrica → Ordens. Executar fica sempre na Fábrica. A regra é pcp.ordens_no_pcp e as duas
telas usam o mesmo app/templates/_mes_ordens.html."""
import collections
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.ai import contexto_mes
from app.auth import permissoes
from app.mes import config, pcp
from app.modulos import assinatura, licenca, registro
from app.modulos.catalogo import CATALOGO
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

PLANEJAR = ('id="btn-nova-op"', 'id="dlg-op"', "async function abrirOp(", "const PLANEJA_OP = true;")
EXECUTAR = ('id="tab-ordens"', 'id="dlg-ini"', 'id="dlg-ref"', 'id="dlg-mp"', 'id="dlg-insp"', "async function acaoOp(")


def tela(cliente, rota):
    """(planeja, executa, tem o link para o PCP): o planejamento e a execução aparecem inteiros ou não aparecem."""
    r = cliente.get(rota, follow_redirects=False)
    assert r.status_code == 200, (rota, r.status_code)
    def inteiro(partes):
        achou = {p in r.text for p in partes}
        assert len(achou) == 1, (rota, [p for p in partes if p not in r.text])
        return achou.pop()
    return inteiro(PLANEJAR), inteiro(EXECUTAR), 'href="/pcp#ordens"' in r.text


def vencer(chave, *modulos):
    licenca.instalar(assinatura.codificar({
        "v": 1, "instalacao": licenca.instalacao_id(), "cliente": "T", "emitida": "2025-01-01", "maquinas": None,
        "validade": (licenca._hoje() - timedelta(days=40)).isoformat(), "modulos": {m: "proprio" for m in modulos}}, chave))


def test_com_o_pcp_em_uso_planejar_fica_nele(cliente, chave):
    licenciar(chave, "pcp")
    assert pcp.ordens_no_pcp()
    for quem in ("gest", "supe"):
        como(cliente, quem)
        assert tela(cliente, "/mes") == (False, True, True), quem
        assert tela(cliente, "/pcp") == (True, True, False), quem
    pagina = cliente.get("/pcp").text
    assert 'data-aba="programacao"' in pagina and 'data-aba="ordens"' in pagina and 'id="gantt"' in pagina
    assert "está na aba Ordens, em Encerradas" in pagina


def test_quem_so_executa_continua_na_fabrica(cliente, chave):
    licenciar(chave, "pcp")
    como(cliente, "oper")
    assert tela(cliente, "/mes") == (False, True, False)
    assert cliente.get("/pcp", follow_redirects=False).headers["location"] == "/mes"


@pytest.mark.parametrize("motivo", ["sem licença", "escondido do menu", "licença vencida"])
def test_sem_o_pcp_em_uso_tudo_fica_na_fabrica(cliente, chave, motivo):
    """Criar OP é do MES: não pode parar porque o PCP saiu da licença, venceu ou não é usado."""
    if motivo == "sem licença":
        licenciar(chave, "qualidade")
    elif motivo == "escondido do menu":
        licenciar(chave, "pcp")
        registro.ocultar("pcp", True)
    else:
        vencer(chave, "pcp")
    assert not pcp.ordens_no_pcp()
    como(cliente, "supe")
    assert tela(cliente, "/mes") == (True, True, False)
    r = cliente.post("/api/mes/ordens", json={"produto_codigo": "P1", "quantidade": 10, "maquina_id": 1, "liberar": True})
    assert r.status_code == 200 and r.json()["status"] == "liberada"

    r = cliente.get("/pcp", follow_redirects=False)
    if motivo == "sem licença":
        assert r.headers["location"] == "/mes"
    else:                                              # a programação abre, sem a aba Ordens
        assert tela(cliente, "/pcp") == (False, False, False)
        assert 'class="tabs"' not in r.text and 'id="gantt"' in r.text and "está em Fábrica → Ordens" in r.text
        assert ("As ordens de produção continuam em" in r.text) == (motivo == "licença vencida")
    como(cliente, "oper")
    assert tela(cliente, "/mes") == (False, True, False)


def test_quem_so_planeja_nao_executa_pelo_pcp(cliente, chave):
    licenciar(chave, "pcp")
    permissoes.salvar({"supervisor": ["op_planejar"], "operador": ["op_executar"]})
    como(cliente, "supe")
    pagina = cliente.get("/pcp").text
    assert tela(cliente, "/pcp")[0] and '"op_planejar": true' in pagina and '"op_executar": false' in pagina
    oid = cliente.post("/api/mes/ordens", json={"produto_codigo": "P1", "quantidade": 10, "maquina_id": 1}).json()["id"]
    assert cliente.post(f"/api/mes/ordens/{oid}/liberar").status_code == 200
    assert cliente.post(f"/api/mes/ordens/{oid}/iniciar").status_code == 403


def test_pesagem_e_medidas_da_inspecao_tambem_no_pcp(cliente, chave):
    """A lista de ordens do PCP tem todas as ações: a pesagem da extrusora e a grade de medidas vêm dos módulos."""
    partes = ('id="dlg-ext-pesagem"', 'id="dlg-ext-aplicar"', "async function abrirPesagem(", "function estGradeInspecao(")
    licenciar(chave, "pcp", "qualidade")
    como(cliente, "supe")
    pagina = cliente.get("/pcp").text
    assert not [p for p in partes if p in pagina] and "const QUALIDADE = 'ativo';" in pagina
    licenciar(chave, "pcp", "qualidade", "estatistica", "extrusao")
    for rota in ("/pcp", "/mes"):
        pagina = cliente.get(rota).text
        assert [pagina.count(p) for p in partes] == [1, 1, 1, 1], rota
    assert 'id="aba-extrusao"' not in cliente.get("/pcp").text


def test_nenhuma_tela_declara_o_mesmo_nome_duas_vezes(cliente, chave):
    """As telas juntam scripts de vários arquivos: um const repetido e a página inteira para de funcionar."""
    licenciar(chave, *(m.id for m in CATALOGO))
    como(cliente, "gest")
    for escondido in (False, True):
        registro.ocultar("pcp", escondido)
        for rota in ("/mes", "/pcp"):
            script = "\n".join(re.findall(r"<script>(.*?)</script>", cliente.get(rota).text, re.S))
            nomes = collections.Counter(re.findall(r"^(?:async )?(?:function|const|let|class) ([\w$]+)", script, re.M))
            assert len(nomes) > 25 and not [n for n, vezes in nomes.items() if vezes > 1], (rota, escondido)


def test_a_ia_diz_onde_planejar_a_op(banco, maq, chave):
    config.set_("ativo", True)
    gestor = SimpleNamespace(role="gestor", username="gest")
    onde = lambda: re.search(r"cancelar e reabrir OP: (.*?) \(permissão Planejar OP\)", contexto_mes.instrucoes(gestor)).group(1)  # noqa: E731
    assert onde() == "Fábrica → Ordens"
    licenciar(chave, "pcp")
    assert onde() == "PCP → Ordens"
    registro.ocultar("pcp", True)
    assert onde() == "Fábrica → Ordens"


def test_no_pcp_planejar_vem_antes_de_executar(cliente, chave):
    """Na fila de botões da OP: no PCP os de planejar na frente; na Fábrica, a ordem de sempre."""
    ordem = lambda rota: re.search(r"const st = o\.status, a = \[\], p = (\S+);", cliente.get(rota).text).group(1)  # noqa: E731
    licenciar(chave, "pcp")
    como(cliente, "supe")
    assert (ordem("/pcp"), ordem("/mes")) == ("[]", "a")
    registro.ocultar("pcp", True)
    assert ordem("/mes") == "a"
