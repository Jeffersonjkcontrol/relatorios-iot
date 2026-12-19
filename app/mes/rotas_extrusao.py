"""Rotas do módulo Extrusão: tipo e parâmetros de cada máquina, vazões (k), a aba
Extrusão da Fábrica, amostras e pesagens.

Cadastro (máquinas e vazões) e aplicar o k medido exigem a permissão `extrusao` (o
gestor sempre pode); amostra e pesagem, a permissão Apontar; a aba, só o login.
Gravar exige o módulo liberado para escrita: com a licença vencida há mais de 30 dias
cadastro e calibração travam, mas a coleta das extrusoras continua — produção nunca
deixa de ser registrada. Sem o módulo, não dá para marcar uma máquina como extrusora."""
from __future__ import annotations

import re

from fastapi import APIRouter, Body, Depends, HTTPException

from app import cadastros as legenda
from app.auth import User, require_perm, require_user
from app.mes import extrusao, extrusao_calibracao, extrusao_painel, producao
from app.modulos import registro as modulos

router = APIRouter()

_MOD = [Depends(modulos.exigir("extrusao"))]
_MOD_ESCRITA = [Depends(modulos.exigir("extrusao", escrita=True))]


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=404 if isinstance(e, LookupError) else 400, detail=str(e))


def _periodo(periodo: str, inicio: str, fim: str) -> dict:
    try:
        return producao.resolver_periodo(periodo or "hoje", inicio, fim)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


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
        extrusao.excluir_vazao(vazao_id, user.username)
    except LookupError as e:
        raise _erro(e)
    return {"ok": True}


# ------------------------------------------------------------------ aba Extrusão
@router.get("/api/mes/extrusao/painel", dependencies=_MOD)
def api_painel(periodo: str = "hoje", inicio: str = "", fim: str = "", user: User = Depends(require_user)):
    """Extrusoras agora, pesagens do período, saúde da coleta, vazões e alertas."""
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, **extrusao_painel.painel(p["ini_ms"], p["fim_ms"])}


@router.get("/api/mes/extrusao/alertas", dependencies=_MOD)
def api_alertas(user: User = Depends(require_user)):
    """k medido caindo, pesagem longe do k vigente, extrusora sem k (Visão geral)."""
    return extrusao_calibracao.alertas()


@router.get("/api/mes/extrusao/grafico", dependencies=_MOD)
def api_grafico(maquina_id: int, periodo: str = "hoje", inicio: str = "", fim: str = "",
                user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    try:
        return extrusao_painel.grafico(maquina_id, p["ini_ms"], p["fim_ms"])
    except (LookupError, ValueError) as e:
        raise _erro(e)


@router.get("/api/mes/extrusao/historico-k", dependencies=_MOD)
def api_historico_k(maquina_id: int, produto_id: int | None = None, user: User = Depends(require_user)):
    try:
        return extrusao_calibracao.historico_k(maquina_id, produto_id)
    except (LookupError, ValueError) as e:
        raise _erro(e)


@router.get("/api/mes/extrusao/pesagens", dependencies=_MOD)
def api_pesagens(periodo: str = "30d", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                 ordem_id: int | None = None, user: User = Depends(require_user)):
    """Com `ordem_id`, todas as pesagens da OP (o período é ignorado)."""
    if ordem_id:
        return extrusao_calibracao.listar_pesagens(ordem_id=ordem_id)
    p = _periodo(periodo, inicio, fim)
    return extrusao_calibracao.listar_pesagens(p["ini_ms"], p["fim_ms"], maquina_id)


@router.get("/api/mes/extrusao/pesagens/{pesagem_id}", dependencies=_MOD)
def api_pesagem(pesagem_id: int, user: User = Depends(require_user)):
    try:
        return extrusao_calibracao.obter_pesagem(pesagem_id)
    except LookupError as e:
        raise _erro(e)


@router.post("/api/mes/extrusao/pesagens", dependencies=_MOD_ESCRITA)
def api_registrar_pesagem(dados: dict = Body(...), user: User = Depends(require_perm("apontar"))):
    try:
        return extrusao_calibracao.registrar_pesagem(dados, user.username)
    except (LookupError, ValueError) as e:
        raise _erro(e)


@router.delete("/api/mes/extrusao/pesagens/{pesagem_id}", dependencies=_MOD_ESCRITA)
def api_excluir_pesagem(pesagem_id: int, user: User = Depends(require_perm("extrusao"))):
    try:
        extrusao_calibracao.excluir_pesagem(pesagem_id)
    except (LookupError, ValueError) as e:
        raise _erro(e)
    return {"ok": True}


@router.post("/api/mes/extrusao/pesagens/{pesagem_id}/aplicar", dependencies=_MOD_ESCRITA)
def api_aplicar(pesagem_id: int, dados: dict = Body(default={}), user: User = Depends(require_perm("extrusao"))):
    try:
        return extrusao_calibracao.aplicar(pesagem_id, dados, user.username)
    except (LookupError, ValueError) as e:
        raise _erro(e)


@router.post("/api/mes/extrusao/amostras/{maquina_id}/{acao}", dependencies=_MOD_ESCRITA)
def api_amostra(maquina_id: int, acao: str, user: User = Depends(require_perm("apontar"))):
    """Amostra cronometrada no tablet: `comecar` e `terminar` (o servidor marca os instantes)."""
    try:
        if acao == "comecar":
            return extrusao_calibracao.comecar_amostra(maquina_id, user.username)
        if acao == "terminar":
            return extrusao_calibracao.terminar_amostra(maquina_id)
    except (LookupError, ValueError) as e:
        raise _erro(e)
    raise HTTPException(status_code=404, detail="Use comecar ou terminar.")


@router.delete("/api/mes/extrusao/amostras/{maquina_id}", dependencies=_MOD_ESCRITA)
def api_cancelar_amostra(maquina_id: int, user: User = Depends(require_perm("apontar"))):
    try:
        extrusao_calibracao.cancelar_amostra(maquina_id)
    except LookupError as e:
        raise _erro(e)
    return {"ok": True}


@router.get("/api/mes/extrusao/motivos-sugeridos", dependencies=_MOD)
def api_motivos_sugeridos(user: User = Depends(require_perm("legenda"))):
    """Lista de paradas típicas da extrusão para importar em Códigos de parada: só os nomes que
    ainda não existem, com os próximos códigos numéricos livres — pulando também os que as
    máquinas já publicam sem nome (confira com os cartões impressos)."""
    existentes = legenda.list_codigos("motivo")
    nomes = {c.nome.strip().lower() for c in existentes}
    usados = {c.codigo for c in existentes} | {v["codigo"] for v in producao.codigos_vistos("motivo")}
    numeros = [int(c.codigo) for c in existentes if re.fullmatch(r"\d{1,6}", c.codigo or "")]
    proximo = max(numeros, default=0) + 1
    out = []
    for nome, classe in extrusao.MOTIVOS_SUGERIDOS:
        if nome.lower() in nomes:
            continue
        while str(proximo) in usados:
            proximo += 1
        out.append({"codigo": str(proximo), "nome": nome, "classe": classe})
        proximo += 1
    return out
