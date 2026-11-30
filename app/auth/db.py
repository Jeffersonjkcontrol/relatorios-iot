"""Tabela de usuários no mesmo SQLite do AI (ai_history.db)."""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

import bcrypt

from app.ai.db import get_conn  # mesmo banco

# Papéis: id -> nome nas telas. O gestor tem tudo; os outros o gestor configura
# (app.auth.permissoes). Papel novo: acrescente aqui e o padrão em permissoes.PADRAO.
PAPEIS = {"gestor": "Gestor", "supervisor": "Supervisor", "lider": "Líder de produção",
          "tecnico": "Técnico", "operador": "Operador"}
VALID_ROLES = set(PAPEIS)
_CHECK_PAPEIS = "CHECK(role IN (" + ",".join(f"'{p}'" for p in PAPEIS) + "))"


@dataclass
class User:
    id: int
    username: str
    role: str  # um id de PAPEIS
    must_change_password: bool
    created_at: float


def _init():
    with get_conn() as c:
        c.execute(f"""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL {_CHECK_PAPEIS},
            must_change_password INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        )
        """)
        # Bancos antigos: o CHECK não aceita os papéis novos. O SQLite não altera
        # CHECK, então a tabela é recriada com o mesmo SQL (preserva colunas extras).
        sql = c.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'").fetchone()[0]
        if any(f"'{p}'" not in sql for p in PAPEIS):
            novo = re.sub(r"CHECK\s*\(\s*role\s+IN\s*\([^)]*\)\s*\)", _CHECK_PAPEIS, sql, flags=re.I)
            novo = re.sub(r"^CREATE TABLE\s+\"?users\"?", "CREATE TABLE users_novo", novo, flags=re.I)
            colunas = ", ".join(r["name"] for r in c.execute("PRAGMA table_info(users)"))
            c.execute("BEGIN")
            c.execute(novo)
            c.execute(f"INSERT INTO users_novo ({colunas}) SELECT {colunas} FROM users")
            c.execute("DROP TABLE users")
            c.execute("ALTER TABLE users_novo RENAME TO users")
            c.execute("COMMIT")


def _row_to_user(row) -> User:
    return User(
        id=row["id"],
        username=row["username"],
        role=row["role"],
        must_change_password=bool(row["must_change_password"]),
        created_at=row["created_at"],
    )


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def get_user_by_username(username: str) -> tuple[User, str] | None:
    """Devolve (User, password_hash) ou None."""
    with get_conn() as c:
        row = c.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not row:
        return None
    return _row_to_user(row), row["password_hash"]


def list_users() -> list[User]:
    with get_conn() as c:
        rows = c.execute("SELECT * FROM users ORDER BY username").fetchall()
    return [_row_to_user(r) for r in rows]


def count_users() -> int:
    with get_conn() as c:
        row = c.execute("SELECT COUNT(*) AS n FROM users").fetchone()
    return row["n"]


def create_user(username: str, password: str, role: str, must_change_password: bool = False) -> User:
    if role not in VALID_ROLES:
        raise ValueError(f"Papel inválido: {role}. Use {', '.join(PAPEIS)}")
    username = username.strip().lower()
    if not username or len(username) < 3:
        raise ValueError("Nome de usuário deve ter pelo menos 3 caracteres")
    if not password or len(password) < 4:
        raise ValueError("Senha deve ter pelo menos 4 caracteres")
    with get_conn() as c:
        existing = c.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if existing:
            raise ValueError(f"Usuário '{username}' já existe")
        c.execute(
            "INSERT INTO users (username, password_hash, role, must_change_password, created_at) VALUES (?, ?, ?, ?, ?)",
            (username, hash_password(password), role, int(must_change_password), time.time()),
        )
    out = get_user_by_username(username)
    if not out:
        raise RuntimeError("Falha ao criar usuário")
    return out[0]


def delete_user(user_id: int):
    with get_conn() as c:
        c.execute("DELETE FROM users WHERE id = ?", (user_id,))


def change_password(user_id: int, new_password: str, force_change_next: bool = False):
    if not new_password or len(new_password) < 4:
        raise ValueError("Senha deve ter pelo menos 4 caracteres")
    with get_conn() as c:
        c.execute(
            "UPDATE users SET password_hash = ?, must_change_password = ? WHERE id = ?",
            (hash_password(new_password), 1 if force_change_next else 0, user_id),
        )


def reset_password(user_id: int, new_password: str):
    """Reset feito por gestor — força user a trocar no próximo login."""
    change_password(user_id, new_password, force_change_next=True)


def update_profile(user_id: int, full_name: str | None = None, email: str | None = None):
    """Atualiza nome completo / e-mail."""
    if full_name is None and email is None:
        return
    fields = []
    values = []
    if full_name is not None:
        if len(full_name) > 100:
            raise ValueError("Nome completo muito longo (máx 100 chars)")
        fields.append("full_name = ?")
        values.append(full_name.strip())
    if email is not None:
        email = email.strip().lower()
        if email and "@" not in email:
            raise ValueError("E-mail inválido")
        if len(email) > 120:
            raise ValueError("E-mail muito longo")
        fields.append("email = ?")
        values.append(email)
    values.append(user_id)
    with get_conn() as c:
        c.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values)


def set_role(user_id: int, role: str):
    if role not in VALID_ROLES:
        raise ValueError(f"Papel inválido: {role}")
    with get_conn() as c:
        c.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))


def init_default_admin():
    """Cria admin/admin se nenhum usuário existir ainda. Força troca de senha no 1o login."""
    _init()
    if count_users() == 0:
        create_user("admin", "admin", role="gestor", must_change_password=True)


# Inicializa na importação
init_default_admin()
