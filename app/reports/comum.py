"""O que os PDFs das telas OEE e Paradas têm em comum: formatos, abertura, tabelas e a montagem da folha."""
from __future__ import annotations

import io
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.mes.tempo import TZ
from app.reports import marca

_BASE = getSampleStyleSheet()
TITULO = ParagraphStyle("Tit", parent=_BASE["Title"], fontSize=17, spaceAfter=4)
SUBTITULO = ParagraphStyle("Sub", parent=_BASE["Normal"], fontSize=10, textColor=colors.grey)
SECAO = ParagraphStyle("H3", parent=_BASE["Heading3"], fontSize=12, spaceBefore=10, spaceAfter=6)
NORMAL = _BASE["Normal"]
LETRA = ParagraphStyle("Letra", parent=NORMAL, fontSize=8, leading=10)
MIUDA = ParagraphStyle("Miuda", parent=NORMAL, fontSize=7, leading=9)


def fmt_dur(s: float) -> str:
    if s < 60:
        return f"{s:.0f} s"
    h, m = int(s // 3600), int((s % 3600) // 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {int(s % 60):02d}s"


def fmt_dt(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, TZ).strftime("%d/%m %H:%M")


def fmt_pct(v: float | None) -> str:
    """66.7 → "66,7%"."""
    return "—" if v is None else f"{v:.1f}%".replace(".", ",")


def abertura(titulo: str, p: dict, maquina: str, platform_label: str) -> list:
    """Título, quando foi gerado, o período de `producao.resolver_periodo` e a máquina ("" = todas)."""
    periodo = p["rotulo"] if p["nome"] == "datas" else f"{p['rotulo']}, de {fmt_dt(p['ini_ms'])} a {fmt_dt(p['ate_ms'])}"
    return [Paragraph(titulo, TITULO),
            Paragraph(escape(f"Gerado em {datetime.now(TZ):%d/%m/%Y %H:%M:%S} — {platform_label} — {periodo} — "
                             f"{maquina or 'todas as máquinas'}"), SUBTITULO),
            Spacer(1, 6 * mm)]


def ficha(linhas: list[list[str]]) -> Table:
    """Rótulo e valor, um por linha."""
    t = Table(linhas, colWidths=[85 * mm, 90 * mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.lightgrey),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return t


def tabela(titulos: list[str], linhas: list[list], larguras: list[float], numeros: range, letra: ParagraphStyle = LETRA) -> Table:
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


def montar(titulo: str, story: list) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=titulo, author="JKControl")
    doc.build(story, onFirstPage=marca.no_topo, onLaterPages=marca.no_topo)
    return buf.getvalue()
