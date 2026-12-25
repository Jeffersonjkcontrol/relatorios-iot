"""Tela Paradas do menu e o PDF dela: com o MES ativo, as mesmas paradas da Fábrica; sem ele, as da plataforma.

O firmware manda valor 1 em todo cartão e o código no contexto ({"maq_rfid": "10"}): quem lê o valor
transforma qualquer motivo e qualquer funcionário em "código 1".
"""
import asyncio
import io

import pytest
from fastapi.testclient import TestClient

from apoio import C, ingerir, t
from app import main as principal
from app import paradas as analise
from app.ai import tools
from app.auth import COOKIE_NAME, create_session_cookie, permissoes
from app.auth.db import create_user
from app.cadastros import create_codigo
from app.clients.base import ValuePoint
from app.mes import cadastros, config, producao
from app.mes.ingestao import Opcoes

AGORA = t(18)


@pytest.fixture()
def tela(banco, maq, monkeypatch):
    """Um dia na inj01: troca de molde (25 min), parada sem motivo (15) e outra aberta (35), com dois crachás."""
    monkeypatch.setattr(producao, "agora_ms", lambda: AGORA)
    monkeypatch.setattr(analise.settings, "jkcontrol_token", "ag_teste")
    create_codigo("motivo", "10", "Troca de molde", "Setup", classe="setup")
    create_codigo("funcionario", "38", "Pessoa Um")
    config.set_("ativo", "1")
    ingerir(banco, maq, agora=AGORA, opcoes=Opcoes.da_config(),
            op=[C(t(8), 1, op_rfid="112729")],
            funcionario=[C(t(7, 50), 1, fun_rfid="0038"), C(t(17), 1, fun_rfid="666")],
            motivo=[C(t(9, 31), 1, maq_rfid="10"), C(t(17, 31), 1, maq_rfid="24")],
            parada=[C(t(9), 0), C(t(9, 30), 1), C(t(9, 50), 0), C(t(11), 1), C(t(11, 10), 0), C(t(17, 30), 1)])
    return entrar("gestor")


def entrar(papel):
    create_user(f"usuario_{papel}", "senha-de-teste", papel)
    cli = TestClient(principal.app)
    cli.cookies.set(COOKIE_NAME, create_session_cookie(f"usuario_{papel}"))
    return cli


def ver(cli, **filtros):
    r = cli.get("/api/paradas", params={"periodo": "hoje", **filtros})
    assert r.status_code == 200, r.text
    return r.json()


def texto_do_pdf(r):
    from pypdf import PdfReader
    assert (r.status_code, r.headers["content-type"]) == (200, "application/pdf"), r.text[:300]
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(r.content)).pages).split())


# ------------------------------------------------------------- com o MES ativo
def test_mostra_o_motivo_o_funcionario_e_a_op_de_cada_parada(tela):
    d = ver(tela)
    assert (d["fonte"], d["total"], d["tempo_s"], d["em_andamento"], d["pct_apontadas"]) == ("mes", 3, 4500, 1, 66.7)
    assert [(e["maquina"], e["motivo"]["nome"], e["funcionario"], e["ordem"], e["duracao_s"]) for e in d["eventos"]] == [
        ("Injetora 01", "Código 24 (sem nome)", "666", "112729", 2100),
        ("Injetora 01", "Sem motivo apontado", "Pessoa Um", "112729", 900),
        ("Injetora 01", "Troca de molde", "Pessoa Um", "112729", 1500)]
    assert [(m["nome"], m["classe"], m["ocorrencias"], m["tempo_s"], m["pct"]) for m in d["pareto"]] == [
        ("Código 24 (sem nome)", "parada", 1, 2100, 46.7), ("Troca de molde", "setup", 1, 1500, 33.3),
        ("Sem motivo apontado", "parada", 1, 900, 20.0)]
    assert [(m["maquina"], m["ocorrencias"], m["tempo_s"], m["maior_s"]) for m in d["por_maquina"]] == [("Injetora 01", 3, 4500, 2100)]
    assert [(f["codigo"], f["nome"], f["ocorrencias"], f["tempo_s"]) for f in d["por_funcionario"]] == [
        ("38", "Pessoa Um", 2, 2400), ("666", "Código 666 (sem nome)", 1, 2100)]


def test_sao_os_mesmos_numeros_da_fabrica(tela):
    for periodo in ("hoje", "turno", "ontem", "7d", "30d"):
        aqui, fabrica = ver(tela, periodo=periodo), tela.get("/api/mes/paradas", params={"periodo": periodo}).json()
        for chave in ("total", "tempo_s", "pct_apontadas", "por_classe", "pareto", "eventos"):
            assert aqui[chave] == fabrica[chave], (periodo, chave)
    assert ver(tela, periodo="90d")["total"] == 3 and ver(tela, periodo="ontem")["total"] == 0


def test_o_motivo_apontado_na_fabrica_vale_aqui(tela):
    sem = next(e for e in ver(tela)["eventos"] if not e["motivo"]["codigo"])
    assert tela.post(f"/api/mes/paradas/{sem['id']}/motivo", json={"codigo": "10"}).status_code == 200
    d = ver(tela)
    assert d["pct_apontadas"] == 100 and d["pareto"][0]["nome"] == "Troca de molde" and d["pareto"][0]["ocorrencias"] == 2


def test_filtra_por_maquina_e_so_lista_as_do_mes(tela):
    um, dois = (cadastros.obter_maquina_por_codigo(c)["id"] for c in ("inj01", "inj02"))
    assert [m["nome"] for m in ver(tela)["maquinas"]] == ["Injetora 01", "Injetora 02"]
    assert ver(tela, maquina=um)["total"] == 3 and ver(tela, maquina=dois)["total"] == 0
    for desconhecida in ("999", "inj01"):
        assert tela.get("/api/paradas", params={"maquina": desconhecida}).status_code == 404
    cadastros.atualizar_maquina(um, {"ativo": False})
    d = ver(tela)
    assert (d["total"], [m["nome"] for m in d["maquinas"]]) == (0, ["Injetora 02"])


def test_muitos_eventos_a_tela_recebe_os_ultimos_e_os_totais_inteiros(tela, banco, maq):
    with banco.get_conn() as c:
        c.executemany("INSERT INTO paradas (maquina_id, inicio_ms, fim_ms) VALUES (?, ?, ?)",
                      [(maq["id"], t(0, dia=-3) + i * 120_000, t(0, dia=-3) + i * 120_000 + 60_000) for i in range(400)])
    d = ver(tela, periodo="7d")
    assert (d["total"], len(d["eventos"]), d["tempo_s"]) == (403, 300, 4500 + 400 * 60)


# --------------------------------------------------------------- PDF e página
def test_pdf_traz_a_op_o_funcionario_e_o_motivo(tela):
    create_codigo("funcionario", "666", "Ana <& Cia>")
    texto = texto_do_pdf(tela.post("/relatorio_paradas", data={"periodo": "hoje"}))
    for trecho in ("Relatório de Paradas", "Troca de molde", "Pessoa Um", "Ana <& Cia>", "112729", "1h 15m", "66,7%", "Injetora 01"):
        assert trecho in texto, trecho
    assert "não cadastrado" not in texto and "Injetoras" not in texto            # a extrusora também para
    assert "Setup · Setup" not in texto and "Começou antes" not in texto          # a categoria igual ao tipo não repete
    dois = cadastros.obter_maquina_por_codigo("inj02")["id"]
    texto = texto_do_pdf(tela.post("/relatorio_paradas", data={"periodo": "hoje", "maquina": dois}))
    assert "Injetora 02" in texto and "Nenhuma parada no período" in texto


def test_parada_que_vem_de_antes_do_periodo_conta_so_a_parte_de_dentro(tela, banco, maq):
    with banco.get_conn() as c:
        c.execute("INSERT INTO paradas (maquina_id, inicio_ms, fim_ms) VALUES (?, ?, ?)", (maq["id"], t(20, dia=-1), t(7, 30)))
    d = ver(tela)
    antiga = d["eventos"][-1]
    assert antiga["inicio_ms"] == t(20, dia=-1) < d["periodo"]["ini_ms"]
    assert antiga["duracao_s"] * 1000 == t(7, 30) - d["periodo"]["ini_ms"]
    texto = texto_do_pdf(tela.post("/relatorio_paradas", data={"periodo": "hoje"}))
    assert "02/11 20:00 *" in texto and "* Começou antes do período" in texto


def test_pdf_so_para_quem_pode_gerar_relatorio(tela, monkeypatch):
    assert 'id="p-pdf"' in tela.get("/paradas").text
    monkeypatch.setattr(permissoes, "pode", lambda u, p: p != "relatorios")
    monkeypatch.setattr(permissoes, "do_usuario", lambda u: {p: p != "relatorios" for p in permissoes.PERMISSOES})
    operador = entrar("operador")
    pagina = operador.get("/paradas")
    assert pagina.status_code == 200 and 'id="p-pdf"' not in pagina.text
    assert operador.post("/relatorio_paradas", data={"periodo": "hoje"}).status_code == 403


# ----------------------------------------------------------- sem o MES (plataforma)
class Conta:
    """A plataforma com uma injetora; `contexto` diz se o código do cartão vem nele (43B) ou no valor (firmware antigo)."""

    def __init__(self, contexto=True):
        self.contexto, self.pedidos = contexto, []

    async def list_devices(self):
        return [{"label": "empresa_inj01", "name": "Injetora 01"}, {"label": "empresa_medidor", "name": "Medidor"}]

    async def get_values(self, label, variavel, ini, fim, page_size=0):
        self.pedidos.append((label, variavel, ini, fim))
        if label != "empresa_inj01":
            raise RuntimeError("404: variável não existe")

        def cartao(ts, codigo):
            return ValuePoint(ts, 1, {variavel: codigo}) if self.contexto else ValuePoint(ts, float(codigo))
        return {"parada": [ValuePoint(t(9), 0), ValuePoint(t(9, 30), 1), ValuePoint(t(9, 50), 0), ValuePoint(t(17, 30), 1)],
                "maq_rfid": [cartao(t(9, 31), "10"), cartao(t(17, 31), "24")],
                "fun_rfid": [cartao(t(7, 50), "0038")]}[variavel]


@pytest.mark.parametrize("contexto", [True, False])
def test_sem_o_mes_le_o_codigo_do_contexto_ou_do_valor(tela, monkeypatch, contexto):
    config.set_("ativo", "0")
    conta = Conta(contexto)
    monkeypatch.setattr(analise, "make_client", lambda *_: conta)
    d = ver(tela)
    assert (d["fonte"], d["total"], d["tempo_s"], d["em_andamento"]) == ("plataforma", 2, 3000, 1)
    assert [(e["maquina"], e["motivo"]["nome"], e["funcionario"], e["duracao_s"], e["em_andamento"]) for e in d["eventos"]] == [
        ("Injetora 01", "Código 24 (sem nome)", "Pessoa Um", 1800, True),
        ("Injetora 01", "Troca de molde", "Pessoa Um", 1200, False)]
    assert [m["id"] for m in d["maquinas"]] == ["empresa_inj01", "empresa_medidor"]
    assert ver(tela, maquina="empresa_medidor")["total"] == 0
    assert {p[0] for p in conta.pedidos[-3:]} == {"empresa_medidor"}
    assert tela.get("/api/paradas", params={"maquina": "outra"}).status_code == 404
    assert "Troca de molde" in texto_do_pdf(tela.post("/relatorio_paradas", data={"periodo": "hoje"}))


def test_a_ia_sem_o_mes_ve_os_mesmos_codigos(tela, monkeypatch):
    monkeypatch.setattr(analise, "make_client", lambda *_: Conta())
    monkeypatch.setattr(tools, "_parse_when", {"-7d": t(0), "now": AGORA}.get)
    d = asyncio.run(tools.t_analyze_paradas("jkcontrol"))
    assert (d["total"], [m["motivo"] for m in d["top_motivos"]]) == (2, ["Código 24 (sem nome)", "Troca de molde"])
    assert {e["funcionario"] for e in d["eventos_recentes"]} == {"Pessoa Um"}


def test_plataforma_fora_do_ar_vira_aviso(tela, monkeypatch):
    class Fora:
        async def list_devices(self):
            raise RuntimeError("sem resposta")
    config.set_("ativo", "0")
    monkeypatch.setattr(analise, "make_client", lambda *_: Fora())
    r = tela.get("/api/paradas")
    assert (r.status_code, r.json()["detail"]) == (502, "sem resposta")
