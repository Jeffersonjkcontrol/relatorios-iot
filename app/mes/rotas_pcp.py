"""Rotas do PCP (/pcp e /api/mes/pcp). Exigem o módulo PCP e a permissão Planejar OP."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import User, pode, require_perm
from app.mes import pcp
from app.modulos import registro as modulos

router = APIRouter()


def registrar_paginas(app, templates, tctx) -> None:
    @app.get("/pcp", response_class=HTMLResponse)
    def pagina_pcp(request: Request):
        from app.auth.session import current_user
        if not modulos.liberado("pcp") or not pode(current_user(request), "op_planejar"):
            return RedirectResponse(url="/mes", status_code=303)
        return templates.TemplateResponse("pcp.html", tctx(request, current_page="pcp",
                                                            pcp_estado=modulos.situacao("pcp").estado,
                                                            ordens_no_pcp=pcp.ordens_no_pcp()))


@router.get("/api/mes/pcp", dependencies=[Depends(modulos.exigir("pcp"))])
def api_programacao(dias: int = 14, user: User = Depends(require_perm("op_planejar"))):
    return pcp.com_situacao(pcp.programar(dias_vista=dias))


@router.post("/api/mes/pcp/ordenar-cor", dependencies=[Depends(modulos.exigir("pcp", escrita=True))])
def api_ordenar_cor(dados: dict = Body(...), user: User = Depends(require_perm("op_planejar"))):
    try:
        return pcp.ordenar_por_cor(dados.get("maquina_id"), user.username)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/mes/pcp/sequencia", dependencies=[Depends(modulos.exigir("pcp", escrita=True))])
def api_sequencia(dados: dict = Body(...), user: User = Depends(require_perm("op_planejar"))):
    try:
        pcp.sequenciar(dados.get("maquina_id") or None, dados.get("ordem_ids") or [], user.username)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}
