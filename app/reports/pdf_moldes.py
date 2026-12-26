"""PDF da tela Moldes: a tabela e a comparação que `app.mes.moldes.analisar` devolve."""
from __future__ import annotations

from datetime import date
from xml.sax.saxutils import escape

from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import KeepTogether, Paragraph

from app.mes.moldes import COMO_LER
from app.reports.comum import LETRA, NORMAL, SECAO, abertura, fmt_pct, montar, tabela

MAX_INJETORAS = 6       # colunas que cabem na tabela do ciclo ao longo do tempo
MAX_FORA = 20           # OPs sem molde citadas uma a uma
_LINHA = ParagraphStyle("Linha", parent=LETRA, spaceAfter=3)
_FORA = ParagraphStyle("Fora", parent=LETRA, spaceBefore=4)


def _seg(v: float | None) -> str:
    """30.0 -> "30,0 s"; 30.25 -> "30,25 s"."""
    return "—" if v is None else (f"{v:.2f}"[:-1] if round(v, 1) == round(v, 2) else f"{v:.2f}").replace(".", ",") + " s"


def _diferenca(x: dict) -> str:
    if x["dif_s"] is None:
        return "—"
    sinal = "+" if x["dif_s"] > 0 else "-" if x["dif_s"] < 0 else ""
    return f"{sinal}{_seg(abs(x['dif_s']))} ({sinal}{abs(round(x['dif_pct']))}%)"


def _cabe(texto: str, largura: float) -> str:
    """O título da coluna não quebra em duas linhas."""
    n = int(largura / 1.8)
    return texto if len(texto) <= n else texto[:n - 1] + "…"


def _por_hora(v: float | None) -> str:
    return "—" if v is None else f"{v:,.0f}".replace(",", ".") if v >= 10 else f"{v:.1f}".replace(".", ",")


def build_pdf_moldes(d: dict, platform_label: str) -> bytes:
    titulo = "Relatório de Moldes"
    story = abertura(f"{titulo}: {escape(d['molde'])}" if d["molde"] else titulo, d["periodo"], d["maquina"], platform_label)
    if not d["moldes"]:
        return montar(titulo, [*story, Paragraph("Nenhuma produção com molde no período.", NORMAL)])
    story.append(tabela(
        ["Molde", "Injetora", "Projetado", "Real", "Diferença", "Produções", "Paradas", "Refugo", "Boas/h"],
        [[m["nome"], x["maquina"], _seg(m["ciclo_projetado_s"]), _seg(x["ciclo_real_s"]), _diferenca(x), str(x["producoes"]),
          fmt_pct(x["parado_pct"]), fmt_pct(x["refugo_pct"]), _por_hora(x["boas_h"])] for m in d["moldes"] for x in m["linhas"]],
        [36, 25, 17, 15, 26, 20, 15, 14, 14], range(2, 9)))
    fora = d["sem_molde"]
    if fora["ordens"]:
        mais = len(fora["ordens"]) - MAX_FORA
        story.append(Paragraph(escape(f"Fora da tabela, sem molde: OP {', '.join(fora['ordens'][:MAX_FORA])}"
                                      f"{f' e mais {mais}' if mais > 0 else ''}."), _FORA))

    # na lista de todos, os que ainda não têm o que comparar vão numa linha só
    um = len(d["moldes"]) == 1
    comparados = [m for m in d["moldes"] if um or m["comparacao"]["situacao"] in ("melhor", "igual")]
    sem = [m["codigo"] for m in d["moldes"] if m not in comparados]
    story.append(Paragraph("Em qual injetora rende mais", SECAO))
    for m in comparados:
        c = m["comparacao"]
        story.append(Paragraph(f"<b>{escape(m['nome'])}: {escape(c['titulo'])}.</b> {escape(c['texto'])} {c['confianca']}", _LINHA))
    if sem:
        story.append(Paragraph(escape(f"Ainda sem comparação: {', '.join(sem)}."), _LINHA))

    if um:
        colunas = d["moldes"][0]["linhas"][:MAX_INJETORAS]
        series = [dict(x["evolucao"]) for x in colunas]
        dias = sorted({dia for s in series for dia in s})
        if dias:
            larg = 150 / len(colunas)
            story += [Paragraph(f"Ciclo real por {'semana' if d['por_semana'] else 'dia'}", SECAO), tabela(
                ["Semana de" if d["por_semana"] else "Dia", *(_cabe(x["maquina"], larg) for x in colunas)],
                [[f"{date.fromisoformat(dia):%d/%m/%Y}", *(_seg(s.get(dia)) for s in series)] for dia in dias],
                [32, *[larg] * len(colunas)], range(1, len(colunas) + 1))]
    story.append(KeepTogether([Paragraph("Como a conta é feita", SECAO),
                               *(Paragraph(f"<b>{escape(n)}:</b> {escape(t)}", _LINHA) for n, t in COMO_LER)]))
    return montar(titulo, story)
