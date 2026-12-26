"""PDF da tela OEE: os números que `app.oee.analisar` devolve."""
from __future__ import annotations

from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Table, TableStyle

from app.mes import unidades
from app.reports.comum import LETRA, NORMAL, SECAO, abertura, ficha, fmt_dur, fmt_pct, montar, tabela

# As mesmas faixas e cores dos cartões da tela: até 60% vermelho, até 85% amarelo, daí para cima verde.
# (fundo, borda, número): --kpi-*-bg, a borda do .kpi-* e --*-text do style.css
FAIXAS = [(0.85, ("#eafbf1", "#b3e1d0", "#015034")), (0.60, ("#fff6e4", "#f0d0a6", "#6f400c")), (0, ("#fff2f1", "#f2bfbf", "#8d1b19"))]
SEM_VALOR = ("#f8fbfd", "#dce4ea", "#354756")
_NOME = ParagraphStyle("kpiNome", parent=NORMAL, fontSize=9, leading=11, textColor=colors.HexColor("#354756"), alignment=1)
_VALOR = ParagraphStyle("kpiValor", parent=_NOME, fontName="Helvetica-Bold", fontSize=22, leading=26)
_NOTA = ParagraphStyle("kpiNota", parent=_NOME, fontSize=7, leading=9)
_LINHA = ParagraphStyle("Linha", parent=LETRA, spaceAfter=3)


def _pct(v: float | None) -> str:
    return fmt_pct(None if v is None else v * 100)


def _cartao(c: dict) -> Table:
    v = c["valor"]
    fundo, borda, tinta = SEM_VALOR if v is None else next(cores for piso, cores in FAIXAS if v >= piso)
    valor = Paragraph(f'<font color="{tinta}">{_pct(v)}</font>', _VALOR)
    t = Table([[Paragraph(c["nome"].upper(), _NOME)], [valor], [Paragraph(escape(c["nota"]) or "&nbsp;", _NOTA)]],
              colWidths=[43.5 * mm], rowHeights=[9 * mm, 12 * mm, 11 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(fundo)), ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor(borda)),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    return t


def _performance(m: dict) -> str:
    if m["performance"] is None:
        return "sem vazão" if m["sem_ritmo_nominal"] else "—"
    return _pct(m["performance"]) + (" *" if m["ciclo_estimado"] or m["vazao_estimada"] else "")


def build_pdf_oee(d: dict, platform_label: str) -> bytes:
    titulo = "Relatório de OEE"
    story = abertura(titulo, d["periodo"], d["maquina"], platform_label)
    if d["resumo"]:
        cartoes = Table([[_cartao(c) for c in d["cartoes"]]], colWidths=[45.5 * mm] * 4)
        cartoes.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 1), ("RIGHTPADDING", (0, 0), (-1, -1), 1)]))
        story += [cartoes, Paragraph("Produção e tempos", SECAO), ficha(d["resumo"])]
    else:
        story.append(Paragraph("Nenhuma produção no período.", NORMAL))
    if d["perdas"]:
        story += [Paragraph("Onde foi o tempo planejado", SECAO), tabela(
            ["Parte", "Tempo", "% do planejado"],
            [[x["nome"], fmt_dur(x["tempo_s"]), fmt_pct(x["pct"])] for x in d["perdas"]], [106, 38, 38], range(1, 3))]
    if d["por_maquina"]:
        story += [Paragraph("Por máquina", SECAO), tabela(
            ["Máquina", "OEE", "Disponib.", "Performance", "Qualidade", "Produção", "Refugo", "Planejado", "Parado"],
            [[m["nome"], _pct(m["oee"]), _pct(m["disponibilidade"]), _performance(m), _pct(m["qualidade"]),
              unidades.fmt(m["quantidade"], m["unidade"]), unidades.fmt(m["refugo"], m["unidade"]),
              fmt_dur(m["planejado_s"]), fmt_dur(m["parado_s"])] for m in d["por_maquina"]],
            [37, 14, 16, 21, 17, 21, 18, 19, 19], range(1, 9))]
    for secao, linhas in (("Memorial de cálculo", [f"<b>{nome}</b> = {escape(conta)} = <b>{valor}</b>" for nome, conta, valor in d["memorial"]]),
                          ("Observações", [escape(a) for a in d["avisos"]])):
        if linhas:              # inteira na mesma página
            story.append(KeepTogether([Paragraph(secao, SECAO), *(Paragraph(x, _LINHA) for x in linhas)]))
    return montar(titulo, story)
