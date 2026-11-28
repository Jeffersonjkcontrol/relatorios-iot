"""Gerador de licenças JKControl — uso INTERNO, nunca vai para o cliente.

A chave privada fica FORA do repositório (padrão: ~/.jkcontrol/licenca_privada.pem).
Quem tem a chave privada emite licença para qualquer cliente: guarde uma cópia em
local seguro (gerenciador de senhas ou pendrive guardado). Se perder, não dá para
emitir licenças novas sem trocar a chave pública do app (o que invalida as antigas).

Uso (na pasta do projeto):
  python_runtime\\python.exe tools\\licenca\\gerar_licenca.py chaves
  python_runtime\\python.exe tools\\licenca\\gerar_licenca.py modulos
  python_runtime\\python.exe tools\\licenca\\gerar_licenca.py emitir --instalacao JK-ABCD-EFGH-JKLM \\
        --cliente "Fábrica X" --modulos moldes --maquinas 45 --validade 2027-12-31
  python_runtime\\python.exe tools\\licenca\\gerar_licenca.py ver arquivo.lic
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

PADRAO_CHAVE = Path.home() / ".jkcontrol" / "licenca_privada.pem"


def _catalogo():
    from app.modulos.catalogo import CATALOGO, POR_ID, PROPRIO
    return CATALOGO, POR_ID, PROPRIO


def _formato():
    from app.modulos import assinatura
    return assinatura


def cmd_chaves(a):
    destino = Path(a.chave)
    if destino.exists() and not a.forcar:
        sys.exit(f"Já existe uma chave em {destino}. Trocar invalida TODAS as licenças emitidas. "
                 f"Use --forcar só se for isso mesmo.")
    chave = Ed25519PrivateKey.generate()
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
    publica = chave.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    print(f"Chave privada salva em: {destino}  (GUARDE UMA CÓPIA EM LOCAL SEGURO)")
    print(f"Chave pública (colar em app/modulos/assinatura.py, CHAVE_PUBLICA_B64):")
    print(base64.b64encode(publica).decode())


def cmd_modulos(a):
    catalogo, _, _ = _catalogo()
    for m in catalogo:
        print(f"{m.id:<18} {'pronto' if m.disponivel else 'em breve':<9} {m.nome}")


def cmd_emitir(a):
    catalogo, por_id, proprio = _catalogo()
    if not re.fullmatch(r"JK-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}", a.instalacao):
        sys.exit("Código de instalação inválido (formato JK-XXXX-XXXX-XXXX, veja em Admin → Licença).")
    modulos = {}
    for item in [x.strip() for x in a.modulos.split(",") if x.strip()]:
        mid, _, modo = item.partition(":")
        if mid not in por_id:
            sys.exit(f"Módulo desconhecido: {mid}. Rode o comando 'modulos' para ver a lista.")
        modo = modo or proprio
        if modo not in por_id[mid].modos:
            sys.exit(f"Módulo {mid} não aceita o modo '{modo}' (aceita: {', '.join(por_id[mid].modos)}).")
        if not por_id[mid].disponivel:
            print(f"Aviso: {mid} ainda não está pronto; fica na licença e liga sozinho quando sair.")
        modulos[mid] = modo
    for mid in list(modulos):
        for dep in por_id[mid].depende:
            if dep not in modulos:
                sys.exit(f"{mid} depende de {dep}: inclua os dois.")
    if a.validade:
        date.fromisoformat(a.validade)
    payload = {"v": 1, "instalacao": a.instalacao, "cliente": a.cliente, "emitida": date.today().isoformat(),
               "validade": a.validade or None, "maquinas": a.maquinas, "modulos": modulos}
    chave = serialization.load_pem_private_key(Path(a.chave).read_bytes(), password=None)
    texto = _formato().codificar(payload, chave)
    saida = Path(a.saida or f"licenca_{a.instalacao}.lic")
    saida.write_text(texto + "\n", encoding="utf-8")
    print(f"Licença salva em {saida.resolve()}")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_ver(a):
    texto = Path(a.arquivo).read_text(encoding="utf-8").strip()
    print(json.dumps(_formato().decodificar(texto), ensure_ascii=False, indent=2))
    print("Assinatura OK (confere com a chave pública do app).")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    p = argparse.ArgumentParser(description="Gerador de licenças JKControl (uso interno)")
    p.add_argument("--chave", default=str(PADRAO_CHAVE), help="arquivo da chave privada")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chaves", help="cria o par de chaves (uma vez só)")
    c.add_argument("--forcar", action="store_true")
    c.set_defaults(f=cmd_chaves)
    sub.add_parser("modulos", help="lista os módulos").set_defaults(f=cmd_modulos)
    e = sub.add_parser("emitir", help="emite uma licença")
    e.add_argument("--instalacao", required=True)
    e.add_argument("--cliente", required=True)
    e.add_argument("--modulos", required=True, help="ex.: moldes,qualidade  ou  estoque:integrado")
    e.add_argument("--maquinas", type=int, default=None, help="limite de máquinas (vazio = sem limite)")
    e.add_argument("--validade", default=None, help="AAAA-MM-DD (vazio = sem vencimento)")
    e.add_argument("--saida", default=None)
    e.set_defaults(f=cmd_emitir)
    v = sub.add_parser("ver", help="confere e mostra uma licença")
    v.add_argument("arquivo")
    v.set_defaults(f=cmd_ver)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
