"""Permissões por papel, configuráveis pelo gestor (página Usuários).

- gestor: acesso total, sempre. Não é configurável.
- supervisor, líder de produção, técnico e operador: o gestor marca o que cada um
  pode fazer (os papéis vêm de app.auth.db.PAPEIS, que também trava o banco).

Algumas áreas ficam SEMPRE só com o gestor (Admin, usuários e permissões, coleta
do MES, integrações, conhecimento da IA): se fossem delegáveis, quem as tivesse
poderia se dar acesso total.

A verificação é no servidor (dependência `require_perm`), não só no menu: abrir
um endereço sem permissão devolve 403 — e a tentativa vai para a auditoria.
"""
from __future__ import annotations

import json

from fastapi import HTTPException, Request

from app.admin.settings import _get, _set

from app.auth.db import PAPEIS  # noqa: E402 - {id: nome}, na ordem das telas

CONFIGURAVEIS = tuple(p for p in PAPEIS if p != "gestor")

# chave: (rótulo, descrição)
PERMISSOES: dict[str, tuple[str, str]] = {
    "op_executar": ("Executar OP", "Iniciar, pausar e concluir ordens de produção"),
    "apontar": ("Apontar", "Apontar refugo e motivo de parada"),
    "op_planejar": ("Planejar OP", "Criar, editar, liberar, cancelar e reabrir OPs; importar OPs por CSV"),
    "refugo_excluir": ("Excluir refugo", "Excluir um apontamento de refugo"),
    "legenda": ("Legenda", "Editar códigos de parada e funcionários"),
    "cadastros": ("Cadastros", "Editar produtos, moldes, matérias-primas e lotes, e turnos"),
    "manutencao": ("Manutenção", "Atender ordens de serviço (iniciar, concluir, cancelar), cadastrar planos de preventiva, "
                   "escolher os motivos de falha e registrar a preventiva de molde (módulo Manutenção). Abrir OS usa Apontar"),
    "inspecionar": ("Inspecionar", "Registrar inspeção de qualidade na OP (módulo Qualidade)"),
    "estoque": ("Estoque", "Lançar entrada, saída, inventário e estorno de estoque (módulo Estoque)"),
    "pedidos": ("Pedidos", "Criar e editar pedidos de venda e registrar entregas (módulo Pedidos)"),
    "compras": ("Compras", "Criar pedidos de compra e registrar o recebimento da matéria-prima (módulo MRP e compras)"),
    "custos": ("Custos", "Ver os custos de produção e editar o custo da matéria-prima e da hora-máquina (módulo Custos)"),
    "expedicao": ("Expedição", "Montar romaneio, conferir a separação e confirmar a saída da carga (módulo Expedição)"),
    "processo": ("Processo e receitas", "Cadastrar parâmetros de processo e receitas (faixas por produto e molde) (módulo Processo e receitas)"),
    "estatistica": ("Controle estatístico", "Cadastrar as características medidas da peça e fixar os limites de controle (módulo Controle estatístico)"),
    "operadores": ("Produção por operador", "Ver a produção por operador e cadastrar a habilitação do operador por máquina (módulo Produção por operador)"),
    "extrusao": ("Extrusão", "Cadastrar as vazões (k) das extrusoras e os parâmetros de cada extrusora (módulo Extrusão)"),
    "cartoes": ("Cartões RFID", "Gravar e ler cartões RFID"),
    "relatorios": ("Relatórios", "Gerar relatórios em PDF e CSV"),
    "ia": ("IA", "Usar o assistente de IA"),
    "auditoria": ("Auditoria", "Ver o registro de quem fez o quê"),
}

PADRAO: dict[str, list[str]] = {
    "operador": ["op_executar", "apontar", "relatorios", "ia", "inspecionar"],
    "supervisor": ["op_executar", "apontar", "op_planejar", "refugo_excluir", "legenda", "cadastros",
                   "cartoes", "relatorios", "ia", "manutencao", "inspecionar", "estoque", "pedidos", "compras",
                   "expedicao", "operadores", "processo", "estatistica", "extrusao"],
    # Conduz o turno na linha: o do operador + excluir refugo e ver a produção por operador
    "lider": ["op_executar", "apontar", "refugo_excluir", "inspecionar", "operadores", "relatorios", "ia"],
    # Manutenção e qualidade: atende OS, inspeciona, cuida de processo e controle estatístico
    "tecnico": ["apontar", "manutencao", "inspecionar", "processo", "estatistica", "extrusao", "relatorios", "ia"],
}

# Abas de Configurações e a permissão que cada uma exige (None = só gestor)
ABAS_CONFIG = {
    "geral": None, "paradas": "legenda", "funcionarios": "legenda", "cartoes": "cartoes",
    "produtos": "cadastros", "moldes": "cadastros", "mps": "cadastros", "turnos": "cadastros",
    "extrusoras": "extrusao", "coleta": None, "integracoes": None,
}


def matriz() -> dict[str, set[str]]:
    """{papel: permissões}. O que não estiver gravado usa o padrão."""
    try:
        gravado = json.loads(_get("permissoes", "") or "{}")
    except ValueError:
        gravado = {}
    return {p: set(gravado.get(p, PADRAO[p])) & set(PERMISSOES) for p in CONFIGURAVEIS}


def salvar(novo: dict[str, list[str]]) -> None:
    limpo = {p: sorted(set(novo.get(p, [])) & set(PERMISSOES)) for p in CONFIGURAVEIS}
    _set("permissoes", json.dumps(limpo))


def pode(user, permissao: str) -> bool:
    if user is None:
        return False
    if user.role == "gestor":
        return True
    return permissao in matriz().get(user.role, set())


def do_usuario(user) -> dict[str, bool]:
    """Todas as permissões do usuário — vai para as telas decidirem o que mostrar."""
    return {p: pode(user, p) for p in PERMISSOES}


def abas_config(user) -> list[str]:
    return [aba for aba, perm in ABAS_CONFIG.items()
            if (user and user.role == "gestor") or (perm and pode(user, perm))]


def require_perm(*permissoes: str):
    """Dependência FastAPI: exige ao menos uma das permissões (gestor sempre passa)."""
    from app.auth.session import require_user

    def dependencia(request: Request):
        user = require_user(request)
        if not any(pode(user, p) for p in permissoes):
            nomes = " ou ".join(PERMISSOES[p][0] for p in permissoes)
            raise HTTPException(status_code=403, detail=f"Sem permissão ({nomes}). Fale com o gestor.")
        return user
    return dependencia
