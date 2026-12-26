"""As cores: dá para ler nos dois temas, e a TV e os PDFs usam os mesmos tons da tela."""
import re
from pathlib import Path

import pytest

from app.reports import marca, pdf_oee

APP = Path(__file__).resolve().parents[1] / "app"
CSS = (APP / "static/style.css").read_text(encoding="utf-8")
TV = (APP / "templates/mes_tv.html").read_text(encoding="utf-8")


def variaveis(css, seletor):
    bloco = css.split(seletor + " {", 1)[1].split("}", 1)[0]
    return {nome: valor.strip() for nome, valor in re.findall(r"--([\w-]+):([^;]+);", bloco)}


CLARO = variaveis(CSS, ":root")
TEMAS = {"claro": CLARO, "escuro": CLARO | variaveis(CSS, ':root[data-theme="dark"]')}


def rgb(cor):
    return [int(cor[i:i + 2], 16) for i in (1, 3, 5)]


def contraste(a, b):
    """Razão de contraste da WCAG entre duas cores #rrggbb."""
    def luz(cor):
        r, g, b = ((c / 255 / 12.92) if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in rgb(cor))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    clara, escura = sorted((luz(a), luz(b)), reverse=True)
    return (clara + 0.05) / (escura + 0.05)


TEXTO = """text/bg text/surface text-muted/bg text-muted/surface text-muted/surface-2 text-subtle/bg text-subtle/surface text-subtle/surface-2
    primary/bg primary/surface primary/primary-soft danger/surface
    success-text/surface success-text/success-soft warning-text/surface warning-text/warning-soft danger-text/danger-soft
    primary-on/primary-fill primary-on/primary-fill-hover primary-on/success-fill primary-on/danger-fill warning-on/warning
    success-text/kpi-good-bg warning-text/kpi-warn-bg danger-text/kpi-bad-bg text-muted/kpi-good-bg text-muted/kpi-warn-bg text-muted/kpi-bad-bg
    topbar-link/topbar-bg""".split()
MARCA = "success/surface warning/surface danger/surface accent/surface primary/track topbar-mark/topbar-bg topbar-ok/topbar-bg".split()


@pytest.mark.parametrize("tema", TEMAS)
def test_contraste_dos_textos_e_das_marcas(tema):
    v = TEMAS[tema]
    medidas = [(par, minimo, contraste(*(v[n] for n in par.split("/")))) for pares, minimo in ((TEXTO, 4.5), (MARCA, 3)) for par in pares]
    assert [f"{par}: {r:.2f}" for par, minimo, r in medidas if r < minimo] == []


def test_a_tv_usa_os_tons_do_tema_escuro():
    v, tv = TEMAS["escuro"], variaveis(TV, ":root")
    iguais = {"fundo": "bg", "cartao": "surface", "borda": "border", "texto": "text", "suave": "text-subtle", "ok": "success", "parada": "danger", "ociosa": "warning"}
    assert tv == {na_tv: v[na_tela] for na_tv, na_tela in iguais.items()}


def test_os_pdfs_usam_as_cores_da_tela_clara():
    def mistura(cor, parte):            # o color-mix das bordas do .kpi-*, sobre o cartão branco
        return "#" + "".join(f"{int(c * parte + 255 * (1 - parte) + 0.5):02x}" for c in rgb(CLARO[cor]))
    assert "#" + marca.AZUL.hexval()[2:] == CLARO["primary"]
    assert [cores for _, cores in pdf_oee.FAIXAS] == [
        (CLARO["kpi-good-bg"], mistura("success", 0.30), CLARO["success-text"]),
        (CLARO["kpi-warn-bg"], mistura("warning", 0.35), CLARO["warning-text"]),
        (CLARO["kpi-bad-bg"], mistura("danger", 0.30), CLARO["danger-text"])]


def test_toda_cor_usada_na_tela_existe():
    """var(--nome) sem valor reserva e sem definição pinta com a cor errada, e ninguém avisa."""
    faltam = set()
    for tela in [APP / "static/style.css", APP / "static/app.js", *(APP / "templates").glob("*.html")]:
        texto = tela.read_text(encoding="utf-8")
        definidas = set(variaveis(TV, ":root")) if tela.name == "mes_tv.html" else set(re.findall(r"--([\w-]+)\s*:", CSS + texto))
        faltam |= {(tela.name, nome) for nome in re.findall(r"var\(--([\w-]+)\)", texto) if nome not in definidas}
    assert faltam == set()
