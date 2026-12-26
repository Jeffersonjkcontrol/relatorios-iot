"""Rastreabilidade: genealogia do lote e etiqueta."""
from apoio import C, MOLDE, P, ingerir, t, todas, um
from app.cadastros import create_codigo
from app.mes import apontamentos, cadastros, ordens, rastreabilidade
from app.mes.ingestao import Opcoes

A = "112729"


def producao(banco, maq):
    create_codigo("funcionario", "38", "Maria Souza")
    create_codigo("motivo", "10", "Troca de molde", classe="setup")
    ordens.upsert_externo({"numero": A, "produto_codigo": "TP-01", "produto_descricao": "Tampa 20L",
                           "quantidade": 5000, "cliente": "ACME", "ciclo_padrao_s": 17}, "erp")
    ingerir(
        banco, maq, opcoes=Opcoes(codigos_liberacao=frozenset({"30"})),
        op=[C(t(8), 1, op_rfid=A)],
        ciclo=[C(t(8, m), 17000 + 100 * (m % 3), op_rfid=A) for m in range(1, 60, 2)],
        contador=[C(t(8, 0, 5), 0, op_rfid=A), C(t(8, 30), 90, op_rfid=A), C(t(9), 180, op_rfid=A)],
        funcionario=[C(t(6), 1, fun_rfid="38"), C(t(8, 40), 1, fun_rfid="77")],
        qualidade=[C(t(8, 5), 1, status="aprovado")],
        parada=[C(t(8, 2), 0), C(t(8, 25), 1), C(t(8, 28), 0)],
        motivo=[C(t(8, 21), 1, maq_rfid="10"), C(t(8, 29), 1, maq_rfid="30")],
    )
    return "112729.261103.T1.INJ01"


def test_genealogia_do_lote(banco, maq):
    codigo = producao(banco, maq)
    oid = ordens.obter_por_numero(A)["id"]
    apontamentos.apontar_refugo({"ordem_id": oid, "quantidade": 4, "motivo": "REBARBA", "ts": t(8, 50)}, "ana")
    mp = cadastros.salvar_mp({"codigo": "PP-H301", "descricao": "Polipropileno H301"})
    lote_mp = cadastros.salvar_lote_mp({"mp_id": mp, "codigo": "L-001", "fornecedor": "Braskem"})
    apontamentos.abastecer_mp({"lote_mp_id": lote_mp, "ordem_id": oid, "inicio": t(7, 50)}, "joao")

    g = rastreabilidade.genealogia(codigo)
    lt = g["lote"]
    assert (lt["ordem_numero"], lt["produto_descricao"], lt["cliente"], lt["maquina_nome"]) == \
        (A, "Tampa 20L", "ACME", "Injetora 01")
    assert (lt["pecas"], lt["refugo"], lt["boas"], lt["turno_sigla"]) == (180, 4, 176, "T1")
    assert (g["ciclo"]["leituras"], g["ciclo"]["min_s"], g["ciclo"]["max_s"], g["ciclo"]["padrao_s"]) == \
        (30, 17.0, 17.2, 17.0)
    # quem já estava na máquina + quem bateu cartão durante o lote
    assert [(p["nome"], p["codigo"], p["ja_estava"]) for p in g["operadores"]] == \
        [("Maria Souza", "38", True), (None, "77", False)]
    assert [q["codigo"] for q in g["qualidade"]] == ["aprovado"]
    assert g["paradas"]["total"] == 1 and g["paradas"]["eventos"][0]["motivo"]["nome"] == "Troca de molde"
    assert [r["motivo_codigo"] for r in g["refugos"]] == ["REBARBA"]
    assert [m["lote_codigo"] for m in g["materia_prima"]] == ["L-001"]
    assert rastreabilidade.genealogia("NAO-EXISTE") is None


def test_busca_de_lotes(banco, maq):
    codigo = producao(banco, maq)
    assert [l["codigo"] for l in rastreabilidade.buscar("1127")] == [codigo]
    assert [l["codigo"] for l in rastreabilidade.buscar("acme")] == [codigo]
    assert [l["codigo"] for l in rastreabilidade.buscar(dia="03/11/2026")] == [codigo]
    assert rastreabilidade.buscar("tampa", dia="2026-11-04") == []
    assert rastreabilidade.buscar(maquina_id=cadastros.obter_maquina_por_codigo("inj02")["id"]) == []


def test_etiqueta_em_pdf(banco, maq):
    codigo = producao(banco, maq)
    pdf = rastreabilidade.etiqueta_pdf(codigo, "http://relatorios.local/mes?lote=" + codigo)
    assert pdf[:5] == b"%PDF-" and len(pdf) > 1500
    assert rastreabilidade.etiqueta_pdf("NAO-EXISTE", "http://x") is None


def test_codigo_longo_sai_inteiro_na_etiqueta(banco, maq, monkeypatch):
    """O label do jkcontrol.online leva o prefixo da empresa, e o código do lote cresce junto."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen.canvas import Canvas
    from app.reports import marca
    codigo, longo = producao(banco, maq), "112729.261103.T1.EMPRESA_INJETORA_DE_TESTE_001.TAMPA-01"
    with banco.get_conn() as c:
        c.execute("UPDATE lotes SET codigo = ? WHERE codigo = ?", (longo, codigo))
    cabe, escrever = {}, Canvas.drawString

    def espiar(self, x, y, texto, *a, **k):
        cabe[texto] = x + stringWidth(texto, self._fontname, self._fontsize) <= self._pagesize[0]
        return escrever(self, x, y, texto, *a, **k)
    monkeypatch.setattr(Canvas, "drawString", espiar)
    assert rastreabilidade.etiqueta_pdf(longo, "http://x/mes?lote=" + longo) and cabe[longo]

    # vários lotes no mesmo volume: letra menor e, se não couber, os inteiros e quantos faltaram
    lotes = [f"OP-000001.26122{d}.A.EMPRESA_INJ01" for d in (3, 4, 5)]
    texto, tam = marca.linha_que_cabe(lotes[:2], "Helvetica-Bold", 8, 258)
    assert texto == ", ".join(lotes[:2]) and 6 <= tam < 8
    assert marca.linha_que_cabe(lotes, "Helvetica-Bold", 8, 258)[0] == ", ".join(lotes[:2]) + " e mais 1"
    assert marca.linha_que_cabe(["L1"], "Helvetica-Bold", 8, 258) == ("L1", 8)
    assert marca.linha_que_cabe([], "Helvetica-Bold", 8, 258) == ("—", 8)


# ------------------------------------------------------------ retenção dos ciclos
def test_retencao_apaga_ciclos_antigos_e_preserva_o_lote(banco, maq):
    from app.mes import config, retencao
    codigo = producao(banco, maq)
    antes = rastreabilidade.genealogia(codigo)
    assert um(banco, "SELECT COUNT(*) FROM ciclos") == 30

    config.set_("retencao_ciclos_dias", "0")                      # 0 = nunca apaga
    assert retencao.expurgar(agora=t(0, dia=1000)) == 0

    config.set_("retencao_ciclos_dias", "400")
    assert retencao.expurgar(agora=t(0, dia=300)) == 0             # ainda dentro dos 400 dias
    assert retencao.expurgar(agora=t(0, dia=401)) == 30
    assert um(banco, "SELECT COUNT(*) FROM ciclos") == 0

    depois = rastreabilidade.genealogia(codigo)
    assert depois["lote"]["pecas"] == 180 and depois["lote"]["ciclos"] == 30
    assert depois["ciclo"]["resumo"] is True
    for k in ("leituras", "medio_s", "min_s", "max_s", "desvio_s"):
        assert depois["ciclo"][k] == antes["ciclo"][k], k

    # um refugo novo no lote recalcula tudo e o resumo continua lá
    oid = ordens.obter_por_numero(A)["id"]
    apontamentos.apontar_refugo({"ordem_id": oid, "quantidade": 2, "motivo": "REBARBA", "ts": t(8, 50)}, "ana")
    g = rastreabilidade.genealogia(codigo)
    assert g["lote"]["ciclos"] == 30 and g["lote"]["refugo"] == 2 and g["ciclo"]["medio_s"] == antes["ciclo"]["medio_s"]


def test_retencao_tira_o_lote_inteiro_de_cada_vez(banco, maq, monkeypatch):
    """Cortado no meio, o resumo dele seria refeito só com os ciclos que sobraram."""
    from app.mes import config, retencao
    ingerir(banco, maq, ciclo=[P(t(9, 0, 30 * i), 30_000 + 100 * i, MOLDE) for i in range(30)],
            contador=[P(t(9), 0, MOLDE), P(t(9, 15), 60, MOLDE)])
    antes = todas(banco, "SELECT ciclos, ciclo_medio_ms, ciclo_tipico_ms, ciclo_min_ms, ciclo_max_ms FROM lotes")
    assert antes[0]["ciclos"] == 30 and antes[0]["ciclo_tipico_ms"] == 31_450
    config.set_("retencao_ciclos_dias", "400")
    monkeypatch.setattr(retencao, "BLOCO", 10)
    assert retencao.expurgar(agora=t(0, dia=401)) == 30 and um(banco, "SELECT COUNT(*) FROM ciclos") == 0
    assert todas(banco, "SELECT ciclos, ciclo_medio_ms, ciclo_tipico_ms, ciclo_min_ms, ciclo_max_ms FROM lotes") == antes


def test_retencao_nao_corta_lote_ainda_aberto(banco, maq):
    from app.mes import config, retencao
    producao(banco, maq)
    with banco.get_conn() as c:                                   # lote "termina" depois do corte
        c.execute("UPDATE lotes SET fim_ms = ?", (t(0, dia=500),))
    config.set_("retencao_ciclos_dias", "400")
    assert retencao.expurgar(agora=t(0, dia=401)) == 0
    assert um(banco, "SELECT COUNT(*) FROM ciclos") == 30
