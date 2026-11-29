"""Rotas do Controle estatístico (aba Controle estatístico da Fábrica). Ver é para todos
os usuários (com o módulo liberado); características e limites exigem a permissão
`estatistica`; lançar medição exige `inspecionar` (a mesma da inspeção da OP)."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response

from app.auth import User, require_perm, require_user
from app.mes import estatistica, producao
from app.mes.db import get_conn
from app.modulos import registro as modulos

router = APIRouter()

_MOD = [Depends(modulos.exigir("estatistica"))]
_MOD_ESCRITA = [Depends(modulos.exigir("estatistica", escrita=True))]


def _periodo(periodo: str, inicio: str, fim: str) -> dict:
    try:
        return producao.resolver_periodo(periodo, inicio, fim)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=404 if isinstance(e, LookupError) else 400, detail=str(e))


@router.get("/api/mes/estatistica/alertas")
def api_alertas(user: User = Depends(require_user)):
    """Último ponto com sinal, por característica e máquina. Vazio sem o módulo."""
    if not modulos.liberado("estatistica"):
        return []
    return estatistica.alertas()


@router.get("/api/mes/estatistica/resumo", dependencies=_MOD)
def api_resumo(periodo: str = "7d", inicio: str = "", fim: str = "", maquina_id: int | None = None,
               user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, **estatistica.resumo(p["ini_ms"], p["fim_ms"], maquina_id)}


@router.get("/api/mes/estatistica/carta", dependencies=_MOD)
def api_carta(caracteristica_id: int, periodo: str = "7d", inicio: str = "", fim: str = "",
              maquina_id: int | None = None, user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    try:
        return {"periodo": p, **estatistica.carta(caracteristica_id, p["ini_ms"], p["fim_ms"], maquina_id)}
    except LookupError as e:
        raise _erro(e)


@router.get("/api/mes/estatistica/carta-processo", dependencies=_MOD)
def api_carta_processo(maquina_id: int, parametro_id: int, periodo: str = "hoje", inicio: str = "", fim: str = "",
                       user: User = Depends(require_user)):
    if not modulos.liberado("processo"):
        raise HTTPException(status_code=403, detail="A carta de parâmetro precisa do módulo Processo e receitas.")
    p = _periodo(periodo, inicio, fim)
    try:
        return {"periodo": p, **estatistica.carta_processo(maquina_id, parametro_id, p["ini_ms"], p["fim_ms"])}
    except LookupError as e:
        raise _erro(e)


@router.get("/api/mes/estatistica/medicoes.csv", dependencies=_MOD)
def api_medicoes_csv(periodo: str = "7d", inicio: str = "", fim: str = "", caracteristica_id: int | None = None,
                     maquina_id: int | None = None, user: User = Depends(require_perm("relatorios", "estatistica"))):
    p = _periodo(periodo, inicio, fim)
    return Response(content="﻿" + estatistica.csv_medicoes(p["ini_ms"], p["fim_ms"], caracteristica_id, maquina_id),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="medicoes.csv"'})


@router.post("/api/mes/estatistica/medicoes", dependencies=_MOD_ESCRITA)
def api_lancar(dados: dict = Body(...), user: User = Depends(require_perm("inspecionar"))):
    try:
        return estatistica.registrar_medicao(dados, user.username)
    except (ValueError, LookupError) as e:
        raise _erro(e)


@router.delete("/api/mes/estatistica/medicoes/{mid}", dependencies=_MOD_ESCRITA)
def api_excluir_medicao(mid: int, user: User = Depends(require_perm("estatistica"))):
    try:
        estatistica.excluir_medicao(mid)
    except LookupError as e:
        raise _erro(e)
    return {"ok": True}


# ------------------------------------------------------------ características
@router.get("/api/mes/estatistica/caracteristicas", dependencies=_MOD)
def api_caracteristicas(produto_id: int | None = None, user: User = Depends(require_user)):
    return estatistica.listar_caracteristicas(produto_id)


@router.post("/api/mes/estatistica/caracteristicas", dependencies=_MOD_ESCRITA)
def api_salvar_caracteristica(dados: dict = Body(...), user: User = Depends(require_perm("estatistica"))):
    try:
        return {"id": estatistica.salvar_caracteristica(dados)}
    except (ValueError, LookupError) as e:
        raise _erro(e)


@router.delete("/api/mes/estatistica/caracteristicas/{cid}", dependencies=_MOD_ESCRITA)
def api_excluir_caracteristica(cid: int, user: User = Depends(require_perm("estatistica"))):
    try:
        estatistica.excluir_caracteristica(cid)
    except (ValueError, LookupError) as e:
        raise _erro(e)
    return {"ok": True}


@router.post("/api/mes/estatistica/caracteristicas/{cid}/fixar", dependencies=_MOD_ESCRITA)
def api_fixar(cid: int, dados: dict = Body(default={}), user: User = Depends(require_perm("estatistica"))):
    """{media, sigma, maquina_id?} informados, ou {periodo, inicio, fim, maquina_id?} para calcular dos
    subgrupos. Com máquina, a referência vale só para ela; sem máquina, para as que não têm a própria."""
    if dados.get("media") in (None, "") and dados.get("sigma") in (None, ""):
        p = _periodo(str(dados.get("periodo") or "30d"), str(dados.get("inicio") or ""), str(dados.get("fim") or ""))
        dados = {**dados, "ini_ms": p["ini_ms"], "fim_ms": p["fim_ms"]}
    try:
        return estatistica.fixar_limites(cid, dados, user.username)
    except (ValueError, LookupError) as e:
        raise _erro(e)


@router.post("/api/mes/estatistica/caracteristicas/{cid}/liberar", dependencies=_MOD_ESCRITA)
def api_liberar(cid: int, maquina_id: int | None = None, user: User = Depends(require_perm("estatistica"))):
    try:
        estatistica.liberar_limites(cid, maquina_id)
    except LookupError as e:
        raise _erro(e)
    return {"ok": True}


@router.get("/api/mes/estatistica/opcoes", dependencies=_MOD)
def api_opcoes(user: User = Depends(require_user)):
    """Produtos e máquinas ativos (e parâmetros de processo, se o módulo estiver liberado)."""
    with get_conn() as c:
        out = {
            "produtos": [dict(r) for r in c.execute(
                "SELECT id, codigo, descricao FROM produtos WHERE ativo = 1 ORDER BY codigo")],
            "maquinas": [dict(r) for r in c.execute(
                "SELECT id, codigo, nome FROM maquinas WHERE ativo = 1 ORDER BY nome")],
            "parametros": [],
        }
        if modulos.liberado("processo"):
            out["parametros"] = [dict(r) for r in c.execute(
                "SELECT id, codigo, nome, unidade FROM processo_parametros WHERE ativo = 1 ORDER BY seq, nome")]
    return out
