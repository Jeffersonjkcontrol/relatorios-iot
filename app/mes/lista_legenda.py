"""Lista de funcionários ou de códigos de parada, de um arquivo CSV ou colada na tela.

Conferir e gravar são passos separados: a tela mostra o que entra, o que muda de nome e
as linhas com erro, e só então alguém grava. O cadastro em si fica em app/cadastros.py.

As colunas saem dos títulos, em qualquer ordem e com outras no meio, como vêm do sistema
de RH. Sem títulos, a 1ª coluna é o código e a 2ª é o nome.
"""
from __future__ import annotations

import csv
import re
import unicodedata

from app import cadastros as legenda
from app.mes.cartoes import _PERMITIDOS

SEPARADORES = ";\t,"            # em ordem de preferência: o nome pode ter vírgula
LINHAS_ATE_O_TITULO = 10        # relatório de RH costuma ter cabeçalho antes dos títulos

# Palavras dos títulos. As de CODIGO bastam sozinhas. As de NUMERO, só se o resto do título
# falar do dono ('Cód. funcionário'): 'Código do cargo' e 'Registro geral' são outra coisa.
CODIGO = ("matricula", "mat", "cracha", "cartao", "rfid", "chapa")
NUMERO = ("codigo", "cod", "registro", "numero", "num", "nro", "no", "n", "id")
DONO = {
    "funcionario": {"funcionario", "colaborador", "empregado", "operador"},
    "motivo": {"motivo", "parada", "evento", "descricao"},
}
TITULO = {"funcionario": {"codigo": "Matrícula", "nome": "Nome"}, "motivo": {"codigo": "Código", "nome": "Evento"}}
O_CODIGO = {"funcionario": "a matrícula", "motivo": "o código"}


def _palavras(titulo: str) -> list[str]:
    """'Nº da Matrícula' -> ['no', 'matricula']."""
    s = unicodedata.normalize("NFKD", titulo).encode("ascii", "ignore").decode().lower()
    return [p for p in re.findall(r"[a-z0-9]+", s) if p not in ("de", "do", "da", "dos", "das")]


CLASSES = {" ".join(_palavras(x)): k for k, v in legenda.CLASSES.items() for x in (k, v)}


def _papel(tipo: str, titulo: str) -> tuple[str, int] | None:
    """O que a coluna é, pelo título, e a preferência entre as parecidas (menor ganha)."""
    p = _palavras(titulo)
    if "nome" in p:                                         # 'Nome' antes de 'Nome da mãe'
        return "nome", 0 if len(p) == 1 else 1 if DONO[tipo] & set(p) or "completo" in p else 3
    if tipo == "motivo" and p[:1] in (["tipo"], ["classe"]):
        return "classe", 0
    for i, palavra in enumerate(CODIGO):
        if palavra in p:
            return "codigo", i
    if p and set(p) <= {*NUMERO, *DONO[tipo]}:
        numeros = [NUMERO.index(x) for x in p if x in NUMERO]
        return ("codigo", len(CODIGO) + min(numeros)) if numeros else ("nome", 2)
    return None


def _titulos(tipo: str, campos: list[str]) -> dict[str, int]:
    """{'codigo': coluna, 'nome': coluna, 'classe': coluna}, só os que deu para reconhecer."""
    achou: dict[str, tuple[int, int]] = {}
    for i, titulo in enumerate(campos):
        papel = _papel(tipo, titulo)
        if papel and (papel[0] not in achou or papel[1] < achou[papel[0]][0]):
            achou[papel[0]] = (papel[1], i)
    return {papel: i for papel, (_, i) in achou.items()}


def _linhas(texto: str) -> list[tuple[int, list[str]]]:
    """(número da linha, campos) de cada linha que tem algo escrito."""
    linhas = texto.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    sep = max(SEPARADORES, key=lambda s: sum(s in linha for linha in linhas))
    saida = []
    for n, linha in enumerate(linhas, start=1):
        # uma linha por vez: aspas que não fecham estragam só a linha delas
        campos = [" ".join(c.split()) for c in next(csv.reader([linha], delimiter=sep), [])]
        if any(campos):
            saida.append((n, campos))
    return saida


def _colunas(tipo: str, linhas: list[tuple[int, list[str]]]) -> tuple[dict[str, int], int, str]:
    """(coluna de cada papel, onde começam os dados, como a lista foi entendida)."""
    def tem_numero(textos):
        return any(ch.isdigit() for ch in "".join(textos))

    def falta(campos, papeis):
        certos = " e ".join(f"“{TITULO[tipo][p]}”" for p in papeis)
        um = len(papeis) == 1
        return ValueError(f"{'Falta a coluna' if um else 'Faltam as colunas'} {certos}. Os títulos da lista são: "
                          f"{', '.join(c for c in campos if c)[:200]}. Mude para {certos} "
                          f"{'o título certo' if um else 'os títulos certos'} e confira de novo.")

    for i, (_, campos) in enumerate(linhas[:LINHAS_ATE_O_TITULO]):
        achou = _titulos(tipo, campos)
        if "codigo" in achou and "nome" in achou:
            return achou, i + 1, f"Colunas usadas: “{campos[achou['codigo']]}” e “{campos[achou['nome']]}”."
    for _, campos in linhas[:LINHAS_ATE_O_TITULO]:
        achou = _titulos(tipo, campos)
        if achou and sum(map(bool, campos)) > 1 and not tem_numero(campos):
            raise falta(campos, [p for p in ("codigo", "nome") if p not in achou])

    # sem títulos conhecidos: valem a 1ª e a 2ª colunas, na ordem em que o número aparece
    pares = [campos for _, campos in linhas if len(campos) > 1]
    trocada = sum(b.isdigit() - a.isdigit() for a, b, *_ in pares) > 0
    codigos = [campos[trocada] for campos in pares]
    if not tem_numero(codigos):
        raise ValueError(f"Não achei {O_CODIGO[tipo]}: a 1ª coluna não tem número. Ponha os títulos "
                         f"“{TITULO[tipo]['codigo']}” e “{TITULO[tipo]['nome']}” nas colunas e confira de novo.")
    primeira = linhas[0][1]
    if sum(map(bool, primeira)) > 1 and not tem_numero(primeira):
        raise falta(primeira, ["codigo", "nome"])
    return ({"codigo": int(trocada), "nome": int(not trocada), "classe": 2}, 0,
            f"Lista sem títulos, com {O_CODIGO[tipo]} na 2ª coluna." if trocada else "")


def ler(tipo: str, texto: str) -> dict:
    """{"itens": [{codigo, nome, classe}], "erros": ["linha 5: ..."], "colunas": texto}."""
    if "\x00" in texto:
        raise ValueError("Isto não é um arquivo de texto. Escolha um CSV.")
    try:
        linhas = _linhas(texto)
    except csv.Error:
        raise ValueError("Isto não parece uma lista em CSV.") from None
    if not linhas:
        raise ValueError("A lista está vazia.")
    o_codigo = O_CODIGO[tipo]
    rotulo = o_codigo[2:]                                   # sem o artigo
    if max(len(campos) for _, campos in linhas) < 2:
        raise ValueError(f"A lista precisa de duas colunas, com {o_codigo} e o nome, separadas por ponto e vírgula. "
                         "Exemplo: 38;Maria Souza")
    colunas, inicio, entendida = _colunas(tipo, linhas)
    itens, erros, vistos = [], [], {}
    for n, campos in linhas[inicio:]:
        valor = {papel: campos[i] if i < len(campos) else "" for papel, i in colunas.items()}
        codigo, nome = legenda._normalize_codigo(valor["codigo"]), valor["nome"]
        tipo_do_evento = valor.get("classe", "") if tipo == "motivo" else ""
        classe = CLASSES.get(" ".join(_palavras(tipo_do_evento)))
        erro = ""
        if not codigo:
            erro = f"falta {o_codigo} ({nome or 'sem nome'})"
        elif not nome:
            erro = f"falta o nome ({rotulo} {codigo})"
        elif not _PERMITIDOS.match(codigo):
            erro = f"“{codigo}” não serve de {rotulo}: use letras, números, ponto, hífen ou barra, sem espaço"
        elif not 2 <= len(nome) <= 100 or not any(ch.isalpha() for ch in nome):
            erro = f"“{nome[:40]}” não parece um nome (de 2 a 100 letras)"
        elif tipo_do_evento and not classe:
            erro = f"o tipo “{tipo_do_evento}” não existe: use {', '.join(legenda.CLASSES)}"
        elif codigo in vistos:
            linha, outro = vistos[codigo]
            if outro == nome:
                continue                                    # a mesma pessoa duas vezes
            erro = f"{o_codigo} {codigo} já está na linha {linha}, com outro nome ({outro})"
        if erro:
            erros.append(f"linha {n}: {erro}")
            continue
        vistos[codigo] = (n, nome)
        itens.append({"codigo": codigo, "nome": nome, "classe": classe})
    return {"itens": itens, "erros": erros, "colunas": entendida}


def conferir(tipo: str, texto: str) -> dict:
    """O que a lista muda no cadastro, sem gravar nada."""
    lida = ler(tipo, texto)
    atuais = {c.codigo: c for c in legenda.list_codigos(tipo) if c.ativo}
    novos, mudam, iguais = [], [], 0
    for item in lida["itens"]:
        atual = atuais.get(item["codigo"])
        if atual is None:
            novos.append({**item, "classe": item["classe"] or "parada"})
        elif atual.nome != item["nome"] or item["classe"] not in (None, atual.classe):
            mudam.append({**item, "classe": item["classe"] or atual.classe,
                          "era": atual.nome, "era_classe": atual.classe})
        else:
            iguais += 1
    return {"novos": novos, "mudam": mudam, "iguais": iguais, "erros": lida["erros"], "colunas": lida["colunas"]}


def gravar(tipo: str, texto: str) -> dict:
    """Grava o que `conferir` mostrou. Linha com erro fica de fora, e ninguém é apagado."""
    r = conferir(tipo, texto)
    legenda.gravar_lista(tipo, r["novos"] + r["mudam"])
    return {"novos": len(r["novos"]), "mudam": len(r["mudam"]), "iguais": r["iguais"], "erros": len(r["erros"])}
