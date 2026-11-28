"""Assistente para emitir licença a partir de um MODELO — uso INTERNO da JKControl.

Dois cliques em "tools\\licenca\\Nova licença.bat" (ou rode este arquivo) e responda:
  1. código da instalação (o cliente copia em Admin → Licença e módulos)
  2. nome do cliente
  3. modelo (Completo, MES avançado, Gestão fabril, Teste 30 dias...) — dá para tirar
     ou incluir módulos em cima do modelo
  4. limite de máquinas e validade (Enter = o que o modelo diz)

A licença vai para a pasta "Licenças JKControl" na Área de Trabalho, o texto já fica
copiado (é só colar na tela do cliente) e cada emissão entra no registro
licencas_emitidas.csv da mesma pasta. Instalação que já recebeu licença: o assistente
lembra o cliente e o modelo da última vez (reemitir fica em 3 Enter).

Os modelos ficam em tools\\licenca\\modelos.json — dá para criar os seus.

Sem perguntas (para script):
  python_runtime\\python.exe tools\\licenca\\nova_licenca.py --instalacao JK-ABCD-EFGH-JKLM \\
      --cliente "Fábrica X" --modelo completo --sim
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

import gerar_licenca as gl  # noqa: E402

MODELOS = AQUI / "modelos.json"
PASTA_PADRAO = Path.home() / "Desktop" / "Licenças JKControl"
REGISTRO = "licencas_emitidas.csv"
CAMPOS = ["emitida_em", "cliente", "instalacao", "modelo", "modulos", "maquinas", "validade", "arquivo"]


# ------------------------------------------------------------------ modelos
def carregar_modelos(caminho: Path = MODELOS) -> list[dict]:
    return json.loads(caminho.read_text(encoding="utf-8"))["modelos"]


def modulos_do_modelo(modelo: dict) -> dict:
    """{id: modo} do modelo. 'todos' = todos os módulos prontos; modo integrado só
    onde o módulo aceita."""
    catalogo, por_id, proprio = gl._catalogo()
    ids = [m.id for m in catalogo if m.disponivel] if modelo["modulos"] == "todos" else list(modelo["modulos"])
    modo = modelo.get("modo") or proprio
    return {mid: (modo if mid in por_id and modo in por_id[mid].modos else proprio) for mid in ids}


def completar_dependencias(modulos: dict) -> tuple[dict, list[str]]:
    """Inclui o que falta para as dependências fecharem (ex.: expedição puxa estoque e pedidos)."""
    _, por_id, proprio = gl._catalogo()
    incluidos, mudou = [], True
    while mudou:
        mudou = False
        for mid in list(modulos):
            for dep in por_id[mid].depende if mid in por_id else ():
                if dep not in modulos:
                    modo = modulos[mid] if modulos[mid] in por_id[dep].modos else proprio
                    modulos[dep] = modo
                    incluidos.append(f"{dep} (exigido por {mid})")
                    mudou = True
    ordem = [m.id for m in gl._catalogo()[0]]
    modulos = dict(sorted(modulos.items(), key=lambda kv: ordem.index(kv[0]) if kv[0] in ordem else 99))
    return modulos, incluidos


def ler_validade(texto: str, hoje: date | None = None) -> str | None:
    """'' ou 'sem' → None; '+30d', '+12m', '+1a'; 'DD/MM/AAAA'; 'AAAA-MM-DD'."""
    hoje = hoje or date.today()
    s = (texto or "").strip().lower()
    if s in ("", "sem", "0", "nenhuma", "-"):
        return None
    m = re.fullmatch(r"\+?(\d+)\s*([dma])", s)
    if m:
        n, un = int(m.group(1)), m.group(2)
        if un == "d":
            return (hoje + timedelta(days=n)).isoformat()
        meses = n if un == "m" else n * 12
        ano, mes = hoje.year + (hoje.month - 1 + meses) // 12, (hoje.month - 1 + meses) % 12 + 1
        dia = min(hoje.day, [31, 29 if ano % 4 == 0 and (ano % 100 or ano % 400 == 0) else 28,
                             31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mes - 1])
        return date(ano, mes, dia).isoformat()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            d = datetime.strptime(s, fmt).date()
        except ValueError:
            continue
        if d <= hoje:
            raise ValueError("A validade precisa ser uma data futura.")
        return d.isoformat()
    raise ValueError("Validade inválida. Use DD/MM/AAAA, +30d, +12m, +1a ou 'sem'.")


def _ler_cliente(texto: str) -> str:
    if not texto.strip():
        raise ValueError("Informe o nome do cliente.")
    return texto.strip()


def ler_maquinas(texto: str) -> int | None:
    s = (texto or "").strip().lower()
    if s in ("", "sem", "0", "ilimitado", "ilimitadas", "-"):
        return None
    if not s.isdigit():
        raise ValueError("Digite um número de máquinas ou 'sem'.")
    return int(s)


# ------------------------------------------------------------------ registro
def ultimo_registro(pasta: Path, instalacao: str) -> dict | None:
    arq = pasta / REGISTRO
    if not arq.exists():
        return None
    with arq.open(encoding="utf-8-sig", newline="") as f:
        linhas = [r for r in csv.DictReader(f, delimiter=";") if r.get("instalacao") == instalacao]
    return linhas[-1] if linhas else None


def registrar(pasta: Path, linha: dict) -> None:
    arq = pasta / REGISTRO
    novo = not arq.exists()
    with arq.open("a", encoding="utf-8-sig" if novo else "utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS, delimiter=";")
        if novo:
            w.writeheader()
        w.writerow(linha)


def _slug(texto: str) -> str:
    s = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:40] or "cliente"


def copiar(texto: str) -> bool:
    try:
        subprocess.run("clip", input=texto.encode("ascii"), check=True, shell=True)
        return True
    except (OSError, subprocess.CalledProcessError, UnicodeEncodeError):
        return False


# ------------------------------------------------------------------ emissão
def gerar(instalacao: str, cliente: str, modelo: dict, modulos: dict, maquinas: int | None,
          validade: str | None, pasta: Path = PASTA_PADRAO, chave: str | Path = gl.PADRAO_CHAVE) -> dict:
    """Assina, salva o .lic, registra no CSV. Devolve {arquivo, texto, payload}."""
    mods, _ = gl.montar_modulos([f"{m}:{modo}" for m, modo in modulos.items()])
    texto, payload = gl.emitir(instalacao, cliente, mods, maquinas, validade, chave)
    pasta.mkdir(parents=True, exist_ok=True)
    arquivo = pasta / f"{_slug(payload['cliente'])}_{payload['instalacao']}_{payload['emitida']}.lic"
    n = 2
    while arquivo.exists():
        arquivo = arquivo.with_name(f"{_slug(payload['cliente'])}_{payload['instalacao']}_{payload['emitida']}_{n}.lic")
        n += 1
    arquivo.write_text(texto + "\n", encoding="utf-8")
    registrar(pasta, {"emitida_em": datetime.now().strftime("%Y-%m-%d %H:%M"), "cliente": payload["cliente"],
                      "instalacao": payload["instalacao"], "modelo": modelo["id"],
                      "modulos": ",".join(f"{m}:{v}" if v != "proprio" else m for m, v in mods.items()),
                      "maquinas": payload["maquinas"] or "", "validade": payload["validade"] or "",
                      "arquivo": arquivo.name})
    return {"arquivo": arquivo, "texto": texto, "payload": payload}


# ------------------------------------------------------------------ conversa
def _perguntar(rotulo: str, padrao: str = "", ler=lambda s: s):
    while True:
        dica = f" [{padrao}]" if padrao else ""
        resp = input(f"{rotulo}{dica}: ").strip()
        try:
            return ler(resp if resp else padrao)
        except ValueError as e:
            print(f"  ! {e}")


def _nomes() -> dict:
    catalogo, _, _ = gl._catalogo()
    return {m.id: m.nome for m in catalogo}


def _ajustar_modulos(modulos: dict) -> dict:
    """Mostra os módulos marcados e deixa tirar/incluir pelo número."""
    catalogo, por_id, proprio = gl._catalogo()
    lista = [m for m in catalogo if m.disponivel] + [m for m in catalogo if not m.disponivel]
    while True:
        print()
        for i, m in enumerate(lista, 1):
            marca = "x" if m.id in modulos else " "
            modo = " (integrado)" if modulos.get(m.id) == "integrado" else ""
            breve = " — em breve" if not m.disponivel else ""
            print(f"  [{marca}] {i:>2}. {m.nome}{modo}{breve}")
        resp = input("Enter para seguir, ou números para marcar/desmarcar (ex.: 3,5): ").strip()
        if not resp:
            modulos, incluidos = completar_dependencias(modulos)
            if incluidos:
                print("  Incluído automaticamente: " + ", ".join(incluidos))
            if not modulos:
                print("  ! Marque ao menos um módulo.")
                continue
            return modulos
        for parte in re.split(r"[,\s]+", resp):
            if parte.isdigit() and 1 <= int(parte) <= len(lista):
                mid = lista[int(parte) - 1].id
                if mid in modulos:
                    modulos.pop(mid)
                else:
                    modulos[mid] = proprio
            elif parte:
                print(f"  ! '{parte}' não é um número da lista.")


def assistente(pasta: Path, chave: str) -> None:
    print("=" * 62)
    print("  Nova licença — Nexus Industrial (JKControl, uso interno)")
    print("=" * 62)
    if not Path(chave).exists():
        sys.exit(f"Chave privada não encontrada em {chave}. Sem ela não dá para emitir licença.")
    modelos = carregar_modelos()
    instalacao = _perguntar("1) Código da instalação (Admin → Licença e módulos)", ler=gl.validar_instalacao)
    anterior = ultimo_registro(pasta, instalacao)
    if anterior:
        print(f"   Já emitida em {anterior['emitida_em']} para {anterior['cliente']} (modelo {anterior['modelo']}).")
    cliente = _perguntar("2) Cliente", anterior["cliente"] if anterior else "", ler=_ler_cliente)
    print("3) Modelo:")
    for i, m in enumerate(modelos, 1):
        print(f"   {i}. {m['nome']} — {m['descricao']}")
    ids = [m["id"] for m in modelos]
    padrao = str(ids.index(anterior["modelo"]) + 1) if anterior and anterior["modelo"] in ids else "1"

    def ler_modelo(s):
        if s.isdigit() and 1 <= int(s) <= len(modelos):
            return modelos[int(s) - 1]
        raise ValueError(f"Escolha de 1 a {len(modelos)}.")
    modelo = _perguntar("   Número do modelo", padrao, ler_modelo)
    maq_padrao = str(modelo["maquinas"]) if modelo.get("maquinas") else "sem"
    val_padrao = f"+{modelo['validade_dias']}d" if modelo.get("validade_dias") else "sem"
    repete = anterior is not None and anterior["modelo"] == modelo["id"]
    if repete:
        # reemissão no mesmo modelo: parte exatamente do que foi emitido da última vez
        base = {}
        for item in filter(None, anterior["modulos"].split(",")):
            mid, _, modo = item.partition(":")
            base[mid] = modo or "proprio"
        novos = [m for m in modulos_do_modelo(modelo) if m not in base]
        print("   Partindo dos módulos da última licença.")
        if novos:
            nomes = _nomes()
            print("   No modelo e fora da última licença: " + ", ".join(nomes.get(m, m) for m in novos)
                  + " — marque pelo número para incluir.")
        modulos = _ajustar_modulos(base)
        maq_padrao = anterior["maquinas"] or "sem"
        if anterior["validade"] and anterior["validade"] > date.today().isoformat():
            val_padrao = date.fromisoformat(anterior["validade"]).strftime("%d/%m/%Y")
    else:
        modulos = _ajustar_modulos(modulos_do_modelo(modelo))
    maquinas = _perguntar("4) Limite de máquinas (número ou 'sem')", maq_padrao, ler_maquinas)
    validade = _perguntar("5) Validade (DD/MM/AAAA, +12m, +30d ou 'sem')", val_padrao, ler_validade)

    nomes = _nomes()
    print("\n--- Conferir " + "-" * 49)
    print(f"Instalação : {instalacao}")
    print(f"Cliente    : {cliente}")
    print(f"Modelo     : {modelo['nome']}")
    print(f"Máquinas   : {maquinas or 'sem limite'}")
    print(f"Validade   : {date.fromisoformat(validade).strftime('%d/%m/%Y') if validade else 'sem vencimento'}")
    print("Módulos    : " + ", ".join(nomes.get(m, m) + (" (integrado)" if v == "integrado" else "")
                                     for m, v in modulos.items()))
    if input("Emitir? [S/n]: ").strip().lower() not in ("", "s", "sim", "y"):
        print("Cancelado. Nada foi emitido.")
        return
    try:
        r = gerar(instalacao, cliente, modelo, modulos, maquinas, validade, pasta, chave)
    except ValueError as e:
        sys.exit(f"Erro: {e}")
    _final(r)


def _final(r: dict) -> None:
    print(f"\nLicença salva em: {r['arquivo']}")
    print("Assinatura conferida.")
    if copiar(r["texto"]):
        print("O texto da licença já está copiado: no cliente, Admin → Licença e módulos → cole → Instalar licença.")
    else:
        print("No cliente: Admin → Licença e módulos → escolha o arquivo .lic → Instalar licença.")
    print(f"Registro: {r['arquivo'].parent / REGISTRO}")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    p = argparse.ArgumentParser(description="Assistente de licenças com modelos (uso interno JKControl)")
    p.add_argument("--chave", default=str(gl.PADRAO_CHAVE))
    p.add_argument("--pasta", default=str(PASTA_PADRAO), help="onde salvar as licenças e o registro")
    p.add_argument("--instalacao")
    p.add_argument("--cliente")
    p.add_argument("--modelo", help="id do modelo (veja --listar)")
    p.add_argument("--mais", default="", help="módulos a incluir além do modelo, ex.: mao_obra")
    p.add_argument("--menos", default="", help="módulos a tirar do modelo")
    p.add_argument("--maquinas", default=None, help="número ou 'sem' (padrão: o do modelo)")
    p.add_argument("--validade", default=None, help="DD/MM/AAAA, +12m, +30d ou 'sem' (padrão: o do modelo)")
    p.add_argument("--sim", action="store_true", help="não pergunta nada (exige --instalacao, --cliente, --modelo)")
    p.add_argument("--listar", action="store_true", help="lista os modelos e sai")
    a = p.parse_args()
    pasta = Path(a.pasta)
    if a.listar:
        nomes = _nomes()
        for m in carregar_modelos():
            mods = modulos_do_modelo(m)
            print(f"{m['id']:<20} {m['nome']}\n{'':<20} {', '.join(nomes.get(x, x) for x in mods)}")
        return
    if not a.sim:
        try:
            assistente(pasta, a.chave)
        except (KeyboardInterrupt, EOFError):
            print("\nCancelado. Nada foi emitido.")
        return
    if not (a.instalacao and a.cliente and a.modelo):
        sys.exit("Com --sim, informe --instalacao, --cliente e --modelo.")
    modelos = {m["id"]: m for m in carregar_modelos()}
    if a.modelo not in modelos:
        sys.exit(f"Modelo desconhecido: {a.modelo}. Disponíveis: {', '.join(modelos)}")
    modelo = modelos[a.modelo]
    try:
        modulos = modulos_do_modelo(modelo)
        for mid in filter(None, (x.strip() for x in a.menos.split(","))):
            modulos.pop(mid, None)
        for item in filter(None, (x.strip() for x in a.mais.split(","))):
            mid, _, modo = item.partition(":")
            modulos[mid] = modo or "proprio"
        modulos, incluidos = completar_dependencias(modulos)
        maquinas = ler_maquinas(a.maquinas) if a.maquinas is not None else modelo.get("maquinas")
        validade = (ler_validade(a.validade) if a.validade is not None
                    else ler_validade(f"+{modelo['validade_dias']}d") if modelo.get("validade_dias") else None)
        r = gerar(a.instalacao, a.cliente, modelo, modulos, maquinas, validade, pasta, a.chave)
    except ValueError as e:
        sys.exit(f"Erro: {e}")
    for inc in incluidos:
        print("Incluído automaticamente:", inc)
    print(json.dumps(r["payload"], ensure_ascii=False, indent=2))
    _final(r)


if __name__ == "__main__":
    main()
