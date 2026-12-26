"""Rotas do nome no painel (Configurações → Coleta MES): servidor MQTT e painéis.

Só o gestor. O token do painel entra e nunca volta: nem na resposta, nem na auditoria.
As rotas são `async` porque ligam e desligam conexões, que vivem no laço do app.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, Depends, HTTPException

from app.auth import User, require_gestor
from app.mes import config, cracha

router = APIRouter()

_DESLIGADO = {"situacao": "desligado", "detalhe": "", "desde_ms": None, "respondidos": 0, "sem_cadastro": 0,
              "ultimo": None, "aviso": None}


async def _salvar(funcao, *args):
    try:
        resultado = await asyncio.to_thread(funcao, *args)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await cracha.respondedor.aplicar()
    return resultado


@router.get("/api/mes/cracha")
async def api_cracha(user: User = Depends(require_gestor)):
    no_ar, permitido = cracha.respondedor.status(), config.coletor_permitido()
    paineis = await asyncio.to_thread(cracha.listar_paineis)
    fora = {**_DESLIGADO, "detalhe": "A máquina está fora do MES." if permitido else ""}
    return {"servidor": await asyncio.to_thread(cracha.servidor), "permitido": permitido,
            "paineis": [{**p, **no_ar.get(p["label"], fora)} for p in paineis]}


@router.post("/api/mes/cracha/servidor")
async def api_servidor(dados: dict = Body(...), user: User = Depends(require_gestor)):
    return await _salvar(cracha.salvar_servidor, dados)


@router.post("/api/mes/cracha/paineis")
async def api_salvar_painel(dados: dict = Body(...), user: User = Depends(require_gestor)):
    return {"id": await _salvar(cracha.salvar_painel, dados, user.username)}


@router.delete("/api/mes/cracha/paineis/{painel_id}")
async def api_excluir_painel(painel_id: int, user: User = Depends(require_gestor)):
    await _salvar(cracha.excluir_painel, painel_id)
    return {"ok": True}
