"""PDF da tela Paradas: os totais e os eventos que `app.paradas.analisar` devolve."""
from __future__ import annotations

import io
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
)

from app.mes.tempo import TZ
from app.reports import marca

MAX_EVENTOS_PDF = 200
TIPO = {"parada": "Parada", "setup": "Setup", "planejada": "Planejada"}


def _fmt_dur(s: float) -> str:
    if s < 60:
        return f"{s:.0f} s"
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    if h > 0:
        return f"{h}h {m:02d}m"
    sec = int(s % 60)
    return f"{m}m {sec:02d}s"


def _fmt_dt(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, TZ).strftime("%d/%m %H:%M")


def _fmt_pct(v: float) -> str:
    return f"{v:.1f}%".replace(".", ",")


def _tabela(titulos: list[str], linhas: list[list], larguras: list[float], numeros: range, letra: ParagraphStyle) -> Table:
    """Larguras em mm. Os textos quebram dentro da célula; as colunas `numeros` ficam à direita."""
    corpo = [[v if i in numeros else Paragraph(escape(v or "—"), letra) for i, v in enumerate(linha)] for linha in linhas]
    t = Table([titulos, *corpo], colWidths=[w * mm for w in larguras], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4f46e5")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), letra.fontSize),
        ("LEADING", (0, 0), (-1, -1), letra.leading),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f2f2")]),
        ("ALIGN", (numeros[0], 0), (numeros[-1], -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return t


def build_pdf_paradas(d: dict, platform_label: str) -> bytes:
    """Gera o PDF do relatório de paradas a partir do dict de `app.paradas.analisar`."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=14 * mm, rightMargin=14 * mm,
        topMargin=14 * mm, bottomMargin=14 * mm,
        title="Relatório de Paradas", author="JKControl",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("Tit", parent=styles["Title"], fontSize=17, spaceAfter=4)
    sub_style = ParagraphStyle("Sub", parent=styles["Normal"], fontSize=10, textColor=colors.grey)
    h3 = ParagraphStyle("H3", parent=styles["Heading3"], fontSize=12, spaceBefore=10, spaceAfter=6)
    letra = ParagraphStyle("Letra", parent=styles["Normal"], fontSize=8, leading=10)
    miuda = ParagraphStyle("Miuda", parent=styles["Normal"], fontSize=7, leading=9)

    p = d["periodo"]
    gerado = datetime.now(TZ).strftime("%d/%m/%Y %H:%M:%S")
    story = [
        Paragraph("Relatório de Paradas", title_style),
        Paragraph(escape(
            f"Gerado em {gerado} — {platform_label} — {p['rotulo']}, de {_fmt_dt(p['ini_ms'])} a {_fmt_dt(p['ate_ms'])} — "
            f"{d['maquina'] or 'todas as máquinas'}"), sub_style),
        Spacer(1, 6 * mm),
    ]
    if not d["total"]:
        story.append(Paragraph("Nenhuma parada no período.", styles["Normal"]))
        doc.build(story, onFirstPage=marca.no_topo, onLaterPages=marca.no_topo)
        return buf.getvalue()

    # ---- Resumo ----
    resumo = [
        ["Paradas", str(d["total"])],
        ["Tempo parado", _fmt_dur(d["tempo_s"])],
        ["Tempo médio por parada", _fmt_dur(d["tempo_s"] / d["total"])],
        ["Com motivo apontado", _fmt_pct(d["pct_apontadas"])],
        ["Em andamento", str(d["em_andamento"])],
        ["Em setup", _fmt_dur(d["por_classe"].get("setup", 0))],
        ["Paradas planejadas", _fmt_dur(d["por_classe"].get("planejada", 0))],
    ]
    if not d["maquina"]:
        resumo.append(["Máquinas com parada", f"{len(d['por_maquina'])} de {len(d['maquinas'])}"])
    tbl = Table(resumo, colWidths=[85 * mm, 90 * mm])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.lightgrey),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(tbl)

    # ---- Totais ----
    def tipo(m: dict) -> str:
        nome = TIPO[m["classe"]]
        return nome if m["categoria"] in ("", nome) else f"{nome} · {m['categoria']}"

    story += [Paragraph("Tempo parado por motivo", h3), _tabela(
        ["Motivo", "Tipo", "Paradas", "Tempo total", "Tempo médio", "% do tempo"],
        [[m["nome"], tipo(m), str(m["ocorrencias"]), _fmt_dur(m["tempo_s"]), _fmt_dur(m["tempo_s"] / m["ocorrencias"]),
          _fmt_pct(m["pct"])] for m in d["pareto"]],
        [62, 34, 16, 23, 24, 22], range(2, 6), letra)]
    story += [Paragraph("Por máquina", h3), _tabela(
        ["Máquina", "Paradas", "Tempo total", "Maior parada"],
        [[m["maquina"], str(m["ocorrencias"]), _fmt_dur(m["tempo_s"]), _fmt_dur(m["maior_s"])] for m in d["por_maquina"]],
        [91, 24, 33, 33], range(1, 4), letra)]
    story += [Paragraph("Por funcionário", h3), _tabela(
        ["Funcionário na máquina", "Paradas", "Tempo total", "Tempo médio"],
        [[f["nome"], str(f["ocorrencias"]), _fmt_dur(f["tempo_s"]), _fmt_dur(f["tempo_s"] / f["ocorrencias"])]
         for f in d["por_funcionario"]],
        [91, 24, 33, 33], range(1, 4), letra)]

    # ---- Eventos ----
    eventos = d["eventos"]
    titulo = f"Eventos (os {len(eventos)} mais recentes de {d['total']})" if len(eventos) < d["total"] else "Eventos"
    story.append(Paragraph(titulo, h3))
    if any(e["inicio_ms"] <= p["ini_ms"] for e in eventos):
        story += [Paragraph("* Começou antes do período: a duração conta só a parte de dentro dele.", miuda), Spacer(1, 2 * mm)]
    story.append(_tabela(
        ["Máquina", "Início", "Fim", "Duração", "Motivo", "OP", "Funcionário"],
        [[e["maquina"], _fmt_dt(e["inicio_ms"]) + (" *" if e["inicio_ms"] <= p["ini_ms"] else ""),
          "em andamento" if e["em_andamento"] else _fmt_dt(e["fim_ms"]), _fmt_dur(e["duracao_s"]),
          e["motivo"]["nome"], e["ordem"], e["funcionario"]] for e in eventos],
        [30, 21, 21, 18, 41, 20, 30], range(1, 4), miuda))

    doc.build(story, onFirstPage=marca.no_topo, onLaterPages=marca.no_topo)
    return buf.getvalue()
