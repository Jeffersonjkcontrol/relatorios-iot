"""Rotas do Processo e receitas (aba Processo da Fábrica). Ver é para todos os
usuários (com o módulo liberado); parâmetros e receitas exigem a permissão
`processo`; lançar leitura à mão exige `apontar`."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response

from app.auth import User, require_perm, require_user
from app.mes import processo, producao
from app.mes.db import get_conn
from app.modulos import registro as modulos

router = APIRouter()

_MOD = [Depends(modulos.exigir("processo"))]
_MOD_ESCRITA = [Depends(modulos.exigir("processo", escrita=True))]


def _periodo(periodo: str, inicio: str, fim: str) -> dict:
    try:
        return producao.resolver_periodo(periodo, inicio, fim)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=404 if isinstance(e, LookupError) else 400, detail=str(e))


@router.get("/api/mes/processo/situacao", dependencies=_MOD)
def api_situacao(user: User = Depends(require_user)):
    return processo.situacao()


@router.get("/api/mes/processo/relatorio", dependencies=_MOD)
def api_relatorio(periodo: str = "hoje", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                  user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, **processo.relatorio(p["ini_ms"], p["fim_ms"], maquina_id)}


@router.get("/api/mes/processo/leituras.csv", dependencies=_MOD)
def api_leituras_csv(periodo: str = "hoje", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                     user: User = Depends(require_perm("relatorios", "processo"))):
    p = _periodo(periodo, inicio, fim)
    return Response(content="﻿" + processo.csv_leituras(p["ini_ms"], p["fim_ms"], maquina_id),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="leituras-de-processo.csv"'})


@router.get("/api/mes/processo/historico", dependencies=_MOD)
def api_historico(maquina_id: int, parametro_id: int, horas: int = 12, user: User = Depends(require_user)):
    from app.mes.db import agora_ms
    fim = agora_ms() + processo.JANELA_CICLO_MS
    try:
        return processo.historico(maquina_id, parametro_id, fim - max(1, min(horas, 24 * 31)) * 3_600_000, fim)
    except LookupError as e:
        raise _erro(e)


@router.post("/api/mes/processo/leituras", dependencies=_MOD_ESCRITA)
def api_lancar(dados: dict = Body(...), user: User = Depends(require_perm("apontar"))):
    try:
        return processo.registrar_manual(dados, user.username)
    except (ValueError, LookupError) as e:
        raise _erro(e)


@router.delete("/api/mes/processo/leituras/{lid}", dependencies=_MOD_ESCRITA)
def api_excluir_leitura(lid: int, user: User = Depends(require_perm("processo"))):
    try:
        processo.excluir_leitura(lid)
    except (ValueError, LookupError) as e:
        raise _erro(e)
    return {"ok": True}


# ------------------------------------------------------------ parâmetros e receitas
@router.get("/api/mes/processo/parametros", dependencies=_MOD)
def api_parametros(user: User = Depends(require_user)):
    return processo.listar_parametros()


@router.post("/api/mes/processo/parametros", dependencies=_MOD_ESCRITA)
def api_salvar_parametro(dados: dict = Body(...), user: User = Depends(require_perm("processo"))):
    try:
        return {"id": processo.salvar_parametro(dados)}
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/processo/parametros/{pid}", dependencies=_MOD_ESCRITA)
def api_excluir_parametro(pid: int, user: User = Depends(require_perm("processo"))):
    try:
        processo.excluir_parametro(pid)
    except (ValueError, LookupError) as e:
        raise _erro(e)
    return {"ok": True}


@router.get("/api/mes/processo/receitas", dependencies=_MOD)
def api_receitas(busca: str = "", user: User = Depends(require_user)):
    return processo.listar_receitas(busca)


@router.get("/api/mes/processo/receitas/{rid}", dependencies=_MOD)
def api_receita(rid: int, user: User = Depends(require_user)):
    try:
        return processo.obter_receita(rid)
    except LookupError as e:
        raise _erro(e)


@router.post("/api/mes/processo/receitas", dependencies=_MOD_ESCRITA)
def api_salvar_receita(dados: dict = Body(...), user: User = Depends(require_perm("processo"))):
    try:
        return {"id": processo.salvar_receita(dados, user.username)}
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/processo/receitas/{rid}", dependencies=_MOD_ESCRITA)
def api_excluir_receita(rid: int, user: User = Depends(require_perm("processo"))):
    try:
        processo.excluir_receita(rid)
    except LookupError as e:
        raise _erro(e)
    return {"ok": True}


@router.get("/api/mes/processo/opcoes", dependencies=_MOD)
def api_opcoes(user: User = Depends(require_perm("processo"))):
    """Produtos e moldes ativos para o formulário da receita."""
    with get_conn() as c:
        return {
            "produtos": [dict(r) for r in c.execute(
                "SELECT id, codigo, descricao FROM produtos WHERE ativo = 1 ORDER BY codigo")],
            "moldes": [dict(r) for r in c.execute(
                "SELECT id, codigo, descricao FROM moldes WHERE ativo = 1 ORDER BY codigo")],
        }
