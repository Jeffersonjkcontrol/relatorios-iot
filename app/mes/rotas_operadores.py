"""Rotas da Produção por operador (aba Operadores da Fábrica). Exige o módulo
Produção por operador; cadastrar habilitação exige o módulo ativo."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response

from app.auth import User, require_perm
from app.mes import operadores, producao
from app.modulos import registro as modulos

router = APIRouter()

_MOD = [Depends(modulos.exigir("mao_obra"))]
_MOD_ESCRITA = [Depends(modulos.exigir("mao_obra", escrita=True))]


def _periodo(periodo: str, inicio: str, fim: str) -> dict:
    try:
        return producao.resolver_periodo(periodo, inicio, fim)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/mes/operadores", dependencies=_MOD)
def api_operadores(periodo: str = "hoje", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                   funcionario: str = "", user: User = Depends(require_perm("operadores"))):
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, **operadores.relatorio(p["ini_ms"], p["fim_ms"], maquina_id, funcionario or None)}


@router.get("/api/mes/operadores.csv", dependencies=_MOD)
def api_operadores_csv(periodo: str = "hoje", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                       user: User = Depends(require_perm("operadores"))):
    p = _periodo(periodo, inicio, fim)
    texto = operadores.csv_relatorio(operadores.relatorio(p["ini_ms"], p["fim_ms"], maquina_id))
    return Response(content="﻿" + texto, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="producao-por-operador.csv"'})


@router.get("/api/mes/operadores/agora", dependencies=_MOD)
def api_operadores_agora(user: User = Depends(require_perm("operadores"))):
    return operadores.agora_nas_maquinas()


@router.get("/api/mes/operadores/habilitacoes", dependencies=_MOD)
def api_habilitacoes(user: User = Depends(require_perm("operadores"))):
    return operadores.listar_habilitacoes()


@router.post("/api/mes/operadores/habilitacoes", dependencies=_MOD_ESCRITA)
def api_salvar_habilitacao(dados: dict = Body(...), user: User = Depends(require_perm("operadores"))):
    try:
        return operadores.salvar_habilitacao(dados, user.username)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/api/mes/operadores/habilitacoes/{hid}", dependencies=_MOD_ESCRITA)
def api_excluir_habilitacao(hid: int, user: User = Depends(require_perm("operadores"))):
    try:
        operadores.excluir_habilitacao(hid)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"ok": True}
