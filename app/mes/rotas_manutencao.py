"""Rotas da Manutenção (aba Manutenção da Fábrica). Ver é para todos os usuários (com o
módulo liberado); abrir OS exige `apontar` ou `manutencao` (o operador pede); iniciar,
concluir, cancelar, planos e motivos de falha exigem `manutencao`."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response

from app.auth import User, require_perm, require_user
from app.mes import manutencao, producao
from app.modulos import registro as modulos

router = APIRouter()

_MOD = [Depends(modulos.exigir("manutencao"))]
_MOD_ESCRITA = [Depends(modulos.exigir("manutencao", escrita=True))]


def _periodo(periodo: str, inicio: str, fim: str) -> dict:
    try:
        return producao.resolver_periodo(periodo, inicio, fim)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=404 if isinstance(e, LookupError) else 400, detail=str(e))


@router.get("/api/mes/manutencao/alertas")
def api_alertas(user: User = Depends(require_user)):
    """Preventivas de máquina vencidas e OS urgentes abertas. Vazio sem o módulo."""
    if not modulos.liberado("manutencao"):
        return {"preventivas_vencidas": [], "urgentes": []}
    return manutencao.alertas()


@router.get("/api/mes/manutencao/painel", dependencies=_MOD)
def api_painel(periodo: str = "30d", inicio: str = "", fim: str = "", maquina_id: int | None = None,
               user: User = Depends(require_user)):
    """Tudo o que a aba mostra de uma vez: indicadores, OS abertas, preventivas e falhas sem OS."""
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, "indicadores": manutencao.indicadores(p["ini_ms"], p["fim_ms"], maquina_id),
            "resumo": manutencao.resumo_abertas(),
            "abertas": manutencao.listar_os("abertas", maquina_id=maquina_id),
            "preventivas": manutencao.preventivas(),
            "falhas_sem_os": manutencao.falhas_sem_os(p["ini_ms"], p["fim_ms"])}


@router.get("/api/mes/manutencao/os", dependencies=_MOD)
def api_listar_os(situacao: str = "abertas", periodo: str = "30d", inicio: str = "", fim: str = "",
                  maquina_id: int | None = None, molde_id: int | None = None, user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    try:
        return manutencao.listar_os(situacao, p["ini_ms"], p["fim_ms"], maquina_id, molde_id)
    except ValueError as e:
        raise _erro(e)


@router.get("/api/mes/manutencao/os.csv", dependencies=_MOD)
def api_os_csv(periodo: str = "30d", inicio: str = "", fim: str = "", maquina_id: int | None = None,
               user: User = Depends(require_perm("relatorios", "manutencao"))):
    p = _periodo(periodo, inicio, fim)
    return Response(content="﻿" + manutencao.csv_os(p["ini_ms"], p["fim_ms"], maquina_id),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="ordens-de-servico.csv"'})


@router.get("/api/mes/manutencao/os/{oid}", dependencies=_MOD)
def api_obter_os(oid: int, user: User = Depends(require_user)):
    try:
        return manutencao.obter_os(oid)
    except LookupError as e:
        raise _erro(e)


@router.post("/api/mes/manutencao/os", dependencies=_MOD_ESCRITA)
def api_abrir_os(dados: dict = Body(...), user: User = Depends(require_perm("apontar", "manutencao"))):
    try:
        return manutencao.abrir_os(dados, user.username)
    except (ValueError, LookupError) as e:
        raise _erro(e)


def _acao(fn, oid: int, dados: dict, user: User):
    try:
        return fn(oid, dados, user.username)
    except (ValueError, LookupError) as e:
        raise _erro(e)


@router.post("/api/mes/manutencao/os/{oid}", dependencies=_MOD_ESCRITA)
def api_editar_os(oid: int, dados: dict = Body(...), user: User = Depends(require_perm("manutencao"))):
    return _acao(manutencao.atualizar_os, oid, dados, user)


@router.post("/api/mes/manutencao/os/{oid}/iniciar", dependencies=_MOD_ESCRITA)
def api_iniciar_os(oid: int, dados: dict = Body(default={}), user: User = Depends(require_perm("manutencao"))):
    return _acao(manutencao.iniciar_os, oid, dados, user)


@router.post("/api/mes/manutencao/os/{oid}/concluir", dependencies=_MOD_ESCRITA)
def api_concluir_os(oid: int, dados: dict = Body(...), user: User = Depends(require_perm("manutencao"))):
    return _acao(manutencao.concluir_os, oid, dados, user)


@router.post("/api/mes/manutencao/os/{oid}/cancelar", dependencies=_MOD_ESCRITA)
def api_cancelar_os(oid: int, dados: dict = Body(...), user: User = Depends(require_perm("manutencao"))):
    return _acao(manutencao.cancelar_os, oid, dados, user)


# ------------------------------------------------------------------ planos
@router.get("/api/mes/manutencao/planos", dependencies=_MOD)
def api_planos(maquina_id: int | None = None, user: User = Depends(require_user)):
    return manutencao.listar_planos(maquina_id)


@router.post("/api/mes/manutencao/planos", dependencies=_MOD_ESCRITA)
def api_salvar_plano(dados: dict = Body(...), user: User = Depends(require_perm("manutencao"))):
    try:
        return {"id": manutencao.salvar_plano(dados)}
    except (ValueError, LookupError) as e:
        raise _erro(e)


@router.delete("/api/mes/manutencao/planos/{pid}", dependencies=_MOD_ESCRITA)
def api_excluir_plano(pid: int, user: User = Depends(require_perm("manutencao"))):
    try:
        manutencao.excluir_plano(pid)
    except LookupError as e:
        raise _erro(e)
    return {"ok": True}


# ------------------------------------------------------------ motivos de falha
@router.get("/api/mes/manutencao/motivos-falha", dependencies=_MOD)
def api_motivos_falha(user: User = Depends(require_user)):
    return manutencao.listar_motivos_falha()


@router.post("/api/mes/manutencao/motivos-falha", dependencies=_MOD_ESCRITA)
def api_salvar_motivos_falha(dados: dict = Body(...), user: User = Depends(require_perm("manutencao"))):
    try:
        return {"codigos": manutencao.salvar_motivos_falha(dados.get("codigos"))}
    except ValueError as e:
        raise _erro(e)


@router.get("/api/mes/manutencao/opcoes", dependencies=_MOD)
def api_opcoes(user: User = Depends(require_user)):
    return manutencao.opcoes()
