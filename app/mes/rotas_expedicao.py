"""Rotas da Expedição (aba da Gestão): romaneios, lotes, conferência, saída,
impressão e rastreio para a frente. Exige o módulo Expedição; escrever exige o
módulo ativo (licença não vencida há mais de 30 dias)."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import Response

from app.auth import User, require_perm
from app.mes import expedicao
from app.modulos import registro as modulos

router = APIRouter()

_VER = ("expedicao", "pedidos", "estoque")
_EXP = [Depends(modulos.exigir("expedicao"))]
_EXP_ESCRITA = [Depends(modulos.exigir("expedicao", escrita=True))]


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


@router.get("/api/mes/expedicao/pendentes", dependencies=_EXP)
def api_pendentes(user: User = Depends(require_perm(*_VER))):
    return expedicao.pendentes()


@router.get("/api/mes/expedicao/rastrear", dependencies=_EXP)
def api_rastrear(codigo: str, user: User = Depends(require_perm(*_VER))):
    try:
        return expedicao.rastrear(codigo)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/api/mes/romaneios", dependencies=_EXP)
def api_romaneios(filtro: str = "abertos", busca: str = "", user: User = Depends(require_perm(*_VER))):
    return expedicao.listar(filtro, busca)


@router.get("/api/mes/romaneios/{romaneio_id}", dependencies=_EXP)
def api_romaneio(romaneio_id: int, user: User = Depends(require_perm(*_VER))):
    r = expedicao.obter(romaneio_id)
    if not r:
        raise HTTPException(status_code=404, detail="Romaneio não encontrado.")
    return r


@router.get("/api/mes/romaneios/{romaneio_id}/romaneio.pdf", dependencies=_EXP)
def api_romaneio_pdf(romaneio_id: int, user: User = Depends(require_perm(*_VER))):
    pdf = expedicao.romaneio_pdf(romaneio_id)
    if pdf is None:
        raise HTTPException(status_code=404, detail="Romaneio não encontrado.")
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="romaneio-{romaneio_id}.pdf"'})


@router.get("/api/mes/romaneios/{romaneio_id}/etiquetas.pdf", dependencies=_EXP)
def api_etiquetas_pdf(romaneio_id: int, request: Request, user: User = Depends(require_perm(*_VER))):
    url = str(request.base_url).rstrip("/") + "/mes?lote="          # o QR abre a genealogia do lote
    pdf = expedicao.etiquetas_pdf(romaneio_id, url)
    if pdf is None:
        raise HTTPException(status_code=404, detail="Romaneio não encontrado.")
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="etiquetas-{romaneio_id}.pdf"'})


@router.post("/api/mes/romaneios", dependencies=_EXP_ESCRITA)
def api_salvar_romaneio(dados: dict = Body(...), user: User = Depends(require_perm("expedicao"))):
    try:
        return {"id": expedicao.salvar(dados, user.username)}
    except ValueError as e:
        raise _erro(e)


@router.get("/api/mes/romaneios/itens/{item_id}/lotes", dependencies=_EXP)
def api_lotes_item(item_id: int, user: User = Depends(require_perm(*_VER))):
    try:
        return expedicao.lotes_do_item(item_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/mes/romaneios/itens/{item_id}/lotes", dependencies=_EXP_ESCRITA)
def api_definir_lotes(item_id: int, dados: dict = Body(...), user: User = Depends(require_perm("expedicao"))):
    try:
        expedicao.definir_lotes(item_id, dados.get("lotes"), bool(dados.get("automatico")))
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.post("/api/mes/romaneios/itens/{item_id}/conferir", dependencies=_EXP_ESCRITA)
def api_conferir(item_id: int, dados: dict = Body(default={}), user: User = Depends(require_perm("expedicao"))):
    try:
        expedicao.conferir(item_id, dados.get("sim", True) is not False, user.username)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.post("/api/mes/romaneios/{romaneio_id}/{acao}", dependencies=_EXP_ESCRITA)
def api_acao_romaneio(romaneio_id: int, acao: str, dados: dict = Body(default={}),
                      user: User = Depends(require_perm("expedicao"))):
    try:
        if acao == "expedir":
            return expedicao.expedir(romaneio_id, dados, user.username,
                                     baixar_estoque=modulos.liberado("estoque", escrita=True))
        if acao == "estornar":
            expedicao.estornar_expedicao(romaneio_id, user.username)
        elif acao == "documento":
            expedicao.definir_documento(romaneio_id, dados.get("documento"))
        elif acao in ("cancelar", "reabrir"):
            expedicao.cancelar(romaneio_id, acao == "cancelar")
        else:
            raise HTTPException(status_code=404, detail="Ação desconhecida.")
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.delete("/api/mes/romaneios/{romaneio_id}", dependencies=_EXP_ESCRITA)
def api_excluir_romaneio(romaneio_id: int, user: User = Depends(require_perm("expedicao"))):
    try:
        expedicao.excluir(romaneio_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}
