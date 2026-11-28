"""Formato e assinatura da licença (sem banco: usado pelo app e pelo gerador).

Uma linha de texto, fácil de colar ou mandar por WhatsApp:

    JKLIC1.<payload em base64url>.<assinatura Ed25519 em base64url>

payload (JSON):
    {"v": 1, "instalacao": "JK-XXXX-XXXX-XXXX", "cliente": "Fábrica X",
     "emitida": "2026-11-28", "validade": "2027-11-30" | null,
     "maquinas": 45 | null, "modulos": {"moldes": "proprio", ...}}

Só a chave pública fica no app: conferir a assinatura não precisa de internet.
A chave privada fica com a JKControl (tools/licenca), fora do repositório.
"""
from __future__ import annotations

import base64
import json
from functools import lru_cache

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PREFIXO = "JKLIC1"

# Chave pública da JKControl (32 bytes, base64). Trocar invalida todas as
# licenças já emitidas.
CHAVE_PUBLICA_B64 = "x5pl8sGYGb01TbXhLVhuK9TwtkAajISWZvCYTvOa5o8="


class LicencaInvalida(ValueError):
    pass


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def codificar(payload: dict, chave_privada: Ed25519PrivateKey) -> str:
    corpo = _b64e(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode())
    assinatura = chave_privada.sign(f"{PREFIXO}.{corpo}".encode())
    return f"{PREFIXO}.{corpo}.{_b64e(assinatura)}"


@lru_cache(maxsize=8)
def _decodificar(texto: str, chave_b64: str) -> dict:
    partes = texto.split(".")
    if len(partes) != 3 or partes[0] != PREFIXO:
        raise LicencaInvalida("Isto não parece uma licença JKControl (deve começar com JKLIC1).")
    try:
        chave = Ed25519PublicKey.from_public_bytes(base64.b64decode(chave_b64))
        chave.verify(_b64d(partes[2]), f"{PREFIXO}.{partes[1]}".encode())
        payload = json.loads(_b64d(partes[1]))
    except InvalidSignature:
        raise LicencaInvalida("Assinatura inválida: a licença foi alterada ou não foi emitida pela JKControl.")
    except (ValueError, TypeError):
        raise LicencaInvalida("Licença corrompida: copie o texto completo, sem cortar.")
    if not isinstance(payload, dict) or payload.get("v") != 1 or not isinstance(payload.get("modulos"), dict):
        raise LicencaInvalida("Versão de licença não suportada por este sistema. Atualize o sistema.")
    return payload


def decodificar(texto: str) -> dict:
    """Confere a assinatura e devolve o payload. Levanta LicencaInvalida."""
    return dict(_decodificar((texto or "").strip(), CHAVE_PUBLICA_B64))
