"""Rotas de MRP, compras e custos (abas da Gestão). Cada grupo exige o seu módulo;
escrever exige o módulo ativo (licença não vencida há mais de 30 dias)."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException

from app.auth import User, require_perm
from app.mes import compras, custos, mrp
from app.modulos import registro as modulos

router = APIRouter()

_VER_MRP = ("compras", "estoque", "op_planejar", "cadastros")
_MRP = [Depends(modulos.exigir("mrp_compras"))]
_MRP_ESCRITA = [Depends(modulos.exigir("mrp_compras", escrita=True))]
_CUS = [Depends(modulos.exigir("custos"))]
_CUS_ESCRITA = [Depends(modulos.exigir("custos", escrita=True))]


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


# ------------------------------------------------------------------ MRP
@router.get("/api/mes/mrp", dependencies=_MRP)
def api_mrp(user: User = Depends(require_perm(*_VER_MRP))):
    return mrp.calcular()


@router.post("/api/mes/mrp/gerar", dependencies=_MRP_ESCRITA)
def api_mrp_gerar(dados: dict = Body(...), user: User = Depends(require_perm("compras"))):
    try:
        return {"ids": mrp.gerar_compras(dados.get("itens"), user.username)}
    except ValueError as e:
        raise _erro(e)


@router.post("/api/mes/mrp/parametros/{mp_id}", dependencies=_MRP_ESCRITA)
def api_mrp_parametros(mp_id: int, dados: dict = Body(...), user: User = Depends(require_perm("compras", "cadastros"))):
    try:
        mrp.definir_parametros(mp_id, dados)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


# -------------------------------------------------------------- compras
@router.get("/api/mes/compras", dependencies=_MRP)
def api_compras(filtro: str = "abertos", busca: str = "", user: User = Depends(require_perm(*_VER_MRP))):
    return compras.listar(filtro, busca)


@router.get("/api/mes/compras/{compra_id}", dependencies=_MRP)
def api_compra(compra_id: int, user: User = Depends(require_perm(*_VER_MRP))):
    p = compras.obter(compra_id)
    if not p:
        raise HTTPException(status_code=404, detail="Compra não encontrada.")
    return p


@router.post("/api/mes/compras", dependencies=_MRP_ESCRITA)
def api_salvar_compra(dados: dict = Body(...), user: User = Depends(require_perm("compras"))):
    try:
        return {"id": compras.salvar(dados, user.username)}
    except ValueError as e:
        raise _erro(e)


@router.post("/api/mes/compras/itens/{item_id}/recebimentos", dependencies=_MRP_ESCRITA)
def api_receber(item_id: int, dados: dict = Body(...), user: User = Depends(require_perm("compras", "estoque"))):
    try:
        return {"id": compras.receber(item_id, dados, user.username)}
    except ValueError as e:
        raise _erro(e)


@router.post("/api/mes/compras/recebimentos/{recebimento_id}/estornar", dependencies=_MRP_ESCRITA)
def api_estornar_recebimento(recebimento_id: int, user: User = Depends(require_perm("compras", "estoque"))):
    try:
        compras.estornar_recebimento(recebimento_id, user.username)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.post("/api/mes/compras/{compra_id}/{acao}", dependencies=_MRP_ESCRITA)
def api_acao_compra(compra_id: int, acao: str, user: User = Depends(require_perm("compras"))):
    if acao not in ("cancelar", "reabrir"):
        raise HTTPException(status_code=404, detail="Ação desconhecida.")
    try:
        compras.cancelar(compra_id, acao == "cancelar")
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.delete("/api/mes/compras/{compra_id}", dependencies=_MRP_ESCRITA)
def api_excluir_compra(compra_id: int, user: User = Depends(require_perm("compras"))):
    try:
        compras.excluir(compra_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


# --------------------------------------------------------------- custos
@router.get("/api/mes/custos/ordens", dependencies=_CUS)
def api_custos(dias: int = 30, busca: str = "", user: User = Depends(require_perm("custos"))):
    return custos.listar(dias, busca)


@router.get("/api/mes/custos/ordens/{ordem_id}", dependencies=_CUS)
def api_custo_ordem(ordem_id: int, user: User = Depends(require_perm("custos"))):
    try:
        return custos.da_ordem(ordem_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/api/mes/custos/parametros", dependencies=_CUS)
def api_custos_parametros(user: User = Depends(require_perm("custos"))):
    return custos.parametros()


@router.post("/api/mes/custos/parametros", dependencies=_CUS_ESCRITA)
def api_salvar_custos_parametros(dados: dict = Body(...), user: User = Depends(require_perm("custos"))):
    try:
        custos.salvar_parametros(dados)
    except (ValueError, KeyError, TypeError) as e:
        raise _erro(e)
    return {"ok": True}
