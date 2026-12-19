"""Rotas do módulo Extrusão: tipo e parâmetros de cada máquina e as vazões (k).

Ver e alterar exigem a permissão `extrusao` (o gestor sempre pode). Alterar exige o
módulo liberado para escrita: com a licença vencida há mais de 30 dias o cadastro
trava, mas a coleta das extrusoras continua — produção nunca deixa de ser registrada.
Sem o módulo, não dá para marcar uma máquina como extrusora."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException

from app.auth import User, require_perm
from app.mes import extrusao
from app.modulos import registro as modulos

router = APIRouter()

_MOD = [Depends(modulos.exigir("extrusao"))]
_MOD_ESCRITA = [Depends(modulos.exigir("extrusao", escrita=True))]


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=404 if isinstance(e, LookupError) else 400, detail=str(e))


@router.get("/api/mes/extrusao/maquinas", dependencies=_MOD)
def api_maquinas(user: User = Depends(require_perm("extrusao"))):
    return {"maquinas": extrusao.listar_maquinas(), "vazoes": extrusao.listar_vazoes(),
            "produtos_kg": extrusao.produtos_kg(),
            "padroes": {"extr_rpm_min": extrusao.RPM_MIN_PADRAO, "extr_parada_min_s": extrusao.PARADA_MIN_S_PADRAO,
                        "extr_rpm_max": extrusao.RPM_MAX_PADRAO}}


@router.post("/api/mes/extrusao/maquinas/{maquina_id}", dependencies=_MOD_ESCRITA)
def api_configurar(maquina_id: int, dados: dict = Body(...), user: User = Depends(require_perm("extrusao"))):
    try:
        return extrusao.configurar_maquina(maquina_id, dados)
    except (LookupError, ValueError) as e:
        raise _erro(e)


@router.post("/api/mes/extrusao/vazoes", dependencies=_MOD_ESCRITA)
def api_salvar_vazao(dados: dict = Body(...), user: User = Depends(require_perm("extrusao"))):
    try:
        return extrusao.salvar_vazao(dados, user.username)
    except (LookupError, ValueError) as e:
        raise _erro(e)


@router.delete("/api/mes/extrusao/vazoes/{vazao_id}", dependencies=_MOD_ESCRITA)
def api_excluir_vazao(vazao_id: int, user: User = Depends(require_perm("extrusao"))):
    try:
        extrusao.excluir_vazao(vazao_id)
    except LookupError as e:
        raise _erro(e)
    return {"ok": True}
