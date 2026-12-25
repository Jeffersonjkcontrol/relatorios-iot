"""PDF da tela Paradas: os totais e os eventos que `app.paradas.analisar` devolve."""
from __future__ import annotations

from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer

from app.reports.comum import MIUDA, NORMAL, SECAO, abertura, ficha, fmt_dt, fmt_dur, fmt_pct, montar, tabela

MAX_EVENTOS_PDF = 200
TIPO = {"parada": "Parada", "setup": "Setup", "planejada": "Planejada"}


def build_pdf_paradas(d: dict, platform_label: str) -> bytes:
    """Gera o PDF do relatório de paradas a partir do dict de `app.paradas.analisar`."""
    titulo, p = "Relatório de Paradas", d["periodo"]
    story = abertura(titulo, p, d["maquina"], platform_label)
    if not d["total"]:
        return montar(titulo, [*story, Paragraph("Nenhuma parada no período.", NORMAL)])

    # ---- Resumo ----
    resumo = [
        ["Paradas", str(d["total"])],
        ["Tempo parado", fmt_dur(d["tempo_s"])],
        ["Tempo médio por parada", fmt_dur(d["tempo_s"] / d["total"])],
        ["Com motivo apontado", fmt_pct(d["pct_apontadas"])],
        ["Em andamento", str(d["em_andamento"])],
        ["Em setup", fmt_dur(d["por_classe"].get("setup", 0))],
        ["Paradas planejadas", fmt_dur(d["por_classe"].get("planejada", 0))],
    ]
    if not d["maquina"]:
        resumo.append(["Máquinas com parada", f"{len(d['por_maquina'])} de {len(d['maquinas'])}"])
    story.append(ficha(resumo))

    # ---- Totais ----
    def tipo(m: dict) -> str:
        nome = TIPO[m["classe"]]
        return nome if m["categoria"] in ("", nome) else f"{nome} · {m['categoria']}"

    story += [Paragraph("Tempo parado por motivo", SECAO), tabela(
        ["Motivo", "Tipo", "Paradas", "Tempo total", "Tempo médio", "% do tempo"],
        [[m["nome"], tipo(m), str(m["ocorrencias"]), fmt_dur(m["tempo_s"]), fmt_dur(m["tempo_s"] / m["ocorrencias"]),
          fmt_pct(m["pct"])] for m in d["pareto"]],
        [62, 34, 16, 23, 24, 22], range(2, 6))]
    story += [Paragraph("Por máquina", SECAO), tabela(
        ["Máquina", "Paradas", "Tempo total", "Maior parada"],
        [[m["maquina"], str(m["ocorrencias"]), fmt_dur(m["tempo_s"]), fmt_dur(m["maior_s"])] for m in d["por_maquina"]],
        [91, 24, 33, 33], range(1, 4))]
    story += [Paragraph("Por funcionário", SECAO), tabela(
        ["Funcionário na máquina", "Paradas", "Tempo total", "Tempo médio"],
        [[f["nome"], str(f["ocorrencias"]), fmt_dur(f["tempo_s"]), fmt_dur(f["tempo_s"] / f["ocorrencias"])]
         for f in d["por_funcionario"]],
        [91, 24, 33, 33], range(1, 4))]

    # ---- Eventos ----
    eventos = d["eventos"]
    story.append(Paragraph(f"Eventos (os {len(eventos)} mais recentes de {d['total']})" if len(eventos) < d["total"]
                           else "Eventos", SECAO))
    if any(e["inicio_ms"] <= p["ini_ms"] for e in eventos):
        story += [Paragraph("* Começou antes do período: a duração conta só a parte de dentro dele.", MIUDA), Spacer(1, 2 * mm)]
    story.append(tabela(
        ["Máquina", "Início", "Fim", "Duração", "Motivo", "OP", "Funcionário"],
        [[e["maquina"], fmt_dt(e["inicio_ms"]) + (" *" if e["inicio_ms"] <= p["ini_ms"] else ""),
          "em andamento" if e["em_andamento"] else fmt_dt(e["fim_ms"]), fmt_dur(e["duracao_s"]),
          e["motivo"]["nome"], e["ordem"], e["funcionario"]] for e in eventos],
        [30, 21, 21, 18, 41, 20, 30], range(1, 4), MIUDA))
    return montar(titulo, story)
