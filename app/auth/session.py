"""Sessão via cookie HTTPOnly assinado (itsdangerous).

O login vale o prazo que o gestor escolhe em Admin → Sessão dos usuários. O prazo vai assinado
dentro do cookie: mudar no Admin vale para os próximos logins, e quem já entrou fica até o seu."""
from __future__ import annotations

import os
import time
from typing import Optional

from fastapi import HTTPException, Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.admin.settings import get_session_max_age_days, segredo_do_login
from app.auth.db import User, get_user_by_username

COOKIE_NAME = "session"
DIA_S = 24 * 3600
SEM_PRAZO_S = 7 * DIA_S          # o cookie de antes de o prazo ir dentro dele

# Já saíram no código e na documentação: com eles qualquer um assinaria um login
_PUBLICADOS = ("dev-only-secret-change-in-prod-32chars-min", "stringAleatoriaDe32CaracteresOuMais")


def _segredo() -> str:
    """SESSION_SECRET, se quem instalou definiu um; senão, o que o Nexus criou nesta instalação."""
    definido = os.environ.get("SESSION_SECRET", "").strip()
    return definido if definido and definido not in _PUBLICADOS else segredo_do_login()


_serializer = URLSafeTimedSerializer(_segredo(), salt="session-v1")


def create_session_cookie(username: str, segundos: int | None = None) -> str:
    """O login assinado. Sem `segundos`, vale o prazo do Admin."""
    return _serializer.dumps({"u": username, "s": segundos or get_session_max_age_days() * DIA_S})


def set_session_cookie(response: Response, username: str, segundos: int | None = None) -> None:
    """Grava o login na resposta. O navegador e o servidor contam o mesmo prazo."""
    segundos = segundos or get_session_max_age_days() * DIA_S
    response.set_cookie(COOKIE_NAME, create_session_cookie(username, segundos),
                        httponly=True, samesite="lax", max_age=segundos)


def decode_session_cookie(token: str) -> Optional[str]:
    """Retorna o username da sessão, ou None se inválido/expirado."""
    if not token:
        return None
    try:
        data, assinado = _serializer.loads(token, return_timestamp=True)
    except BadSignature:
        return None
    if time.time() - assinado.timestamp() > data.get("s", SEM_PRAZO_S):
        return None
    return data.get("u")


def current_user(request: Request) -> Optional[User]:
    """FastAPI dependency: devolve User logado ou None."""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    username = decode_session_cookie(token)
    if not username:
        return None
    res = get_user_by_username(username)
    return res[0] if res else None


def require_user(request: Request) -> User:
    """Dependency: 401 se não autenticado."""
    u = current_user(request)
    if not u:
        raise HTTPException(status_code=401, detail="Login necessário")
    return u


def require_gestor(request: Request) -> User:
    """Dependency: 403 se não for gestor."""
    u = require_user(request)
    if u.role != "gestor":
        raise HTTPException(status_code=403, detail="Permissão de gestor necessária")
    return u
