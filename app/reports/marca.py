"""Logo e azul da marca nos PDFs (relatórios A4, romaneio e etiquetas).

O arquivo é app/static/logo-jkcontrol.png (símbolo + CONTROL, fundo
transparente). Sem o arquivo, os PDFs saem normalmente, só sem o logo.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.units import mm

LOGO = Path(__file__).resolve().parents[1] / "static" / "logo-jkcontrol.png"
AZUL = colors.HexColor("#0862b8")  # o --primary da tela: cabeçalho das tabelas
ALTURA_TOPO = 8.5 * mm          # nos relatórios A4: cabe na margem de cima (todas têm 12 mm ou mais)
TOPO_DISTANCIA = 3 * mm         # do alto da folha até o alto do logo


@lru_cache(maxsize=1)
def _imagem():
    if not LOGO.exists():
        return None
    from reportlab.lib.utils import ImageReader
    img = ImageReader(str(LOGO))
    w, h = img.getSize()
    return img, w / h


def largura(altura: float) -> float:
    i = _imagem()
    return altura * i[1] if i else 0.0


def desenhar(canvas, x: float, y: float, altura: float) -> float:
    """Desenha o logo com o canto inferior esquerdo em (x, y). Devolve a largura usada."""
    i = _imagem()
    if not i:
        return 0.0
    w = altura * i[1]
    canvas.drawImage(i[0], x, y, width=w, height=altura, mask="auto")
    return w


def no_topo(canvas, doc) -> None:
    """Callback de página (onFirstPage/onLaterPages): logo no canto superior direito."""
    larg, alt = doc.pagesize
    canvas.saveState()
    desenhar(canvas, larg - doc.rightMargin - largura(ALTURA_TOPO),
             alt - TOPO_DISTANCIA - ALTURA_TOPO, ALTURA_TOPO)
    canvas.restoreState()


def linha_que_cabe(itens: list[str], fonte: str, tam: float, largura_max: float, minimo: float = 6) -> tuple[str, float]:
    """Texto e tamanho de letra para pôr os itens numa linha de etiqueta sem cortar nenhum.
    A letra diminui até `minimo`; se ainda não couber, vão os primeiros, inteiros, e quantos
    faltaram ("A, B e mais 2")."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    for n in range(len(itens), 0, -1):
        faltam = len(itens) - n
        texto = ", ".join(itens[:n]) + (f" e mais {faltam}" if faltam else "")
        cabe = min(tam, tam * largura_max / stringWidth(texto, fonte, tam))
        if cabe >= minimo or n == 1:
            return texto, cabe
    return "—", tam


def em_etiqueta(canvas, larg: float, y: float = 3 * mm, altura: float = 8 * mm) -> None:
    """Logo pequeno no canto direito de uma etiqueta 100 × 70 mm."""
    desenhar(canvas, larg - 4 * mm - largura(altura), y, altura)
