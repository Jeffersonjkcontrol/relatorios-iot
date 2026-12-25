"""Autenticação e autorização do app.

Papéis (app.auth.db.PAPEIS):
- gestor: acesso total (config, criação de usuários, todas as páginas)
- supervisor, líder de produção, técnico e operador: o gestor marca as permissões
  de cada um na página Usuários (app.auth.permissoes).
"""
from app.auth.db import User, get_user_by_username, list_users, create_user, delete_user, change_password, count_users, init_default_admin
from app.auth.session import (
    create_session_cookie, decode_session_cookie, set_session_cookie, COOKIE_NAME,
    current_user, require_user, require_gestor,
)

__all__ = [
    "User", "get_user_by_username", "list_users", "create_user", "delete_user",
    "change_password", "count_users", "init_default_admin",
    "create_session_cookie", "decode_session_cookie", "set_session_cookie", "COOKIE_NAME",
    "current_user", "require_user", "require_gestor",
]

from app.auth.permissoes import pode, require_perm, PAPEIS  # noqa: E402
__all__ += ["pode", "require_perm", "PAPEIS"]
