"""Rotas da Gestão fabril (/gestao e /api/mes/...): cadastros mestres, ficha
técnica e estoque. Cada grupo exige o seu módulo liberado (checagem no servidor);
escrever exige o módulo ativo (licença não vencida há mais de 30 dias)."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import User, pode, require_gestor, require_perm
from app.mes import cadastros, estoque, eventos, ficha, parceiros, pedidos, tempo
from app.mes.db import get_conn
from app.modulos import registro as modulos

router = APIRouter()

_VER = ("cadastros", "estoque", "op_planejar", "pedidos", "compras", "custos", "expedicao")       # quem abre a Gestão


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


def registrar_paginas(app, templates, tctx) -> None:
    @app.get("/gestao", response_class=HTMLResponse)
    def pagina_gestao(request: Request):
        from app.auth.session import current_user
        user = current_user(request)
        if not modulos.liberado("cadastros_mestres") or not any(pode(user, p) for p in _VER):
            return RedirectResponse(url="/mes", status_code=303)
        mods = {i: modulos.situacao(i).estado for i in ("cadastros_mestres", "ficha_tecnica", "estoque", "pedidos",
                                                         "mrp_compras", "custos", "expedicao")}
        modo = {i: modulos.modo(i) for i in mods}
        return templates.TemplateResponse("gestao.html", tctx(
            request, current_page="cadastros_mestres", mods=mods, modo=modo, tipos_mp=cadastros.TIPOS_MP))


# ------------------------------------------------------ clientes e fornecedores
_CAD = [Depends(modulos.exigir("cadastros_mestres"))]
_CAD_ESCRITA = [Depends(modulos.exigir("cadastros_mestres", escrita=True))]


def _rotas_parceiro(tabela: str) -> None:
    @router.get(f"/api/mes/{tabela}", dependencies=_CAD, name=f"listar_{tabela}")
    def listar(busca: str = "", user: User = Depends(require_perm(*_VER))):
        return parceiros.listar(tabela, busca)

    @router.post(f"/api/mes/{tabela}", dependencies=_CAD_ESCRITA, name=f"salvar_{tabela}")
    def salvar(dados: dict = Body(...), user: User = Depends(require_perm("cadastros"))):
        try:
            return {"id": parceiros.salvar(tabela, dados)}
        except ValueError as e:
            raise _erro(e)

    @router.delete(f"/api/mes/{tabela}/{{item_id}}", dependencies=_CAD_ESCRITA, name=f"excluir_{tabela}")
    def excluir(item_id: int, user: User = Depends(require_perm("cadastros"))):
        try:
            parceiros.excluir(tabela, item_id)
        except ValueError as e:
            raise _erro(e)
        return {"ok": True}


_rotas_parceiro("clientes")
_rotas_parceiro("fornecedores")


# ------------------------------------------------------------- ficha técnica
_FICHA = [Depends(modulos.exigir("ficha_tecnica"))]
_FICHA_ESCRITA = [Depends(modulos.exigir("ficha_tecnica", escrita=True))]


@router.get("/api/mes/fichas", dependencies=_FICHA)
def api_fichas(user: User = Depends(require_perm(*_VER))):
    return ficha.listar()


@router.get("/api/mes/fichas/{produto_id}", dependencies=_FICHA)
def api_ficha(produto_id: int, user: User = Depends(require_perm(*_VER))):
    try:
        return {"ficha": ficha.obter(produto_id), "produto": cadastros.obter_produto(produto_id)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/mes/fichas/{produto_id}", dependencies=_FICHA_ESCRITA)
def api_salvar_ficha(produto_id: int, dados: dict = Body(...), user: User = Depends(require_perm("cadastros"))):
    try:
        return {"revisao": ficha.salvar(produto_id, dados, user.username)}
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/fichas/{produto_id}", dependencies=_FICHA_ESCRITA)
def api_excluir_ficha(produto_id: int, user: User = Depends(require_perm("cadastros"))):
    ficha.excluir(produto_id)
    return {"ok": True}


# -------------------------------------------------------------------- estoque
_EST = [Depends(modulos.exigir("estoque"))]
_EST_ESCRITA = [Depends(modulos.exigir("estoque", escrita=True))]


def _publicar(mov_id: int | None) -> None:
    if not mov_id:
        return
    with get_conn() as c:
        row =c.execute("SELECT * FROM estoque_movimentos WHERE id = ?", (mov_id,)).fetchone()
        if row:
            eventos.publicar(c, "estoque.movimentado", dict(row))


@router.get("/api/mes/estoque/saldos", dependencies=_EST)
def api_saldos(tipo: str = "", busca: str = "", user: User = Depends(require_perm(*_VER))):
    return estoque.saldos(tipo, busca)


@router.get("/api/mes/estoque/alertas")
def api_alertas_estoque(user: User = Depends(require_perm(*_VER))):
    """Para o aviso da visão geral. Vazio se o módulo Estoque está desligado."""
    if not modulos.liberado("estoque"):
        return []
    return estoque.alertas()


@router.get("/api/mes/estoque/lotes", dependencies=_EST)
def api_lotes_estoque(mp_id: int, user: User = Depends(require_perm(*_VER))):
    return estoque.lotes(mp_id)


@router.get("/api/mes/estoque/movimentos", dependencies=_EST)
def api_movimentos(item_tipo: str = "", item_id: int | None = None, ordem_id: int | None = None, tipo: str = "",
                   inicio: str = "", fim: str = "", limite: int = 500, user: User = Depends(require_perm(*_VER))):
    try:
        ini = tempo.parse_local(inicio) if inicio else None
        fim_ms = tempo.parse_local(fim) + 86_400_000 if fim and len(fim) == 10 else (tempo.parse_local(fim) if fim else None)
    except ValueError as e:
        raise _erro(e)
    return estoque.movimentos(item_tipo, item_id, ordem_id, tipo, ini, fim_ms, limite)


@router.post("/api/mes/estoque/movimentos", dependencies=_EST_ESCRITA)
def api_movimentar(dados: dict = Body(...), user: User = Depends(require_perm("estoque"))):
    try:
        mov = estoque.movimentar(dados, user.username)
    except ValueError as e:
        raise _erro(e)
    _publicar(mov)
    return {"id": mov}


@router.post("/api/mes/estoque/movimentos/{movimento_id}/estornar", dependencies=_EST_ESCRITA)
def api_estornar(movimento_id: int, user: User = Depends(require_perm("estoque"))):
    try:
        mov = estoque.estornar(movimento_id, user.username)
    except ValueError as e:
        raise _erro(e)
    _publicar(mov)
    return {"id": mov}


@router.post("/api/mes/estoque/inventario", dependencies=_EST_ESCRITA)
def api_inventario(dados: dict = Body(...), user: User = Depends(require_perm("estoque"))):
    try:
        r = estoque.inventariar(dados, user.username)
    except ValueError as e:
        raise _erro(e)
    _publicar(r["movimento_id"])
    return r


@router.post("/api/mes/estoque/minimo", dependencies=_EST_ESCRITA)
def api_minimo(dados: dict = Body(...), user: User = Depends(require_perm("estoque", "cadastros"))):
    try:
        estoque.definir_minimo(str(dados.get("item_tipo") or ""), int(dados.get("item_id") or 0), dados.get("minimo"))
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.get("/api/mes/estoque/op/{ordem_id}", dependencies=_EST)
def api_materiais_op(ordem_id: int, user: User = Depends(require_perm(*_VER))):
    try:
        return estoque.materiais_da_op(ordem_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/mes/estoque/sincronizar", dependencies=_EST_ESCRITA)
def api_sincronizar(user: User = Depends(require_gestor)):
    """Recalcula agora a baixa pela produção (o coletor faz sozinho a cada passada)."""
    return {"movimentos": estoque.sincronizar()}


# ------------------------------------------------------------ pedidos de venda
_PED = [Depends(modulos.exigir("pedidos"))]
_PED_ESCRITA = [Depends(modulos.exigir("pedidos", escrita=True))]


@router.get("/api/mes/pedidos", dependencies=_PED)
def api_pedidos(filtro: str = "abertos", busca: str = "", user: User = Depends(require_perm(*_VER))):
    return pedidos.listar(filtro, busca)


@router.get("/api/mes/pedidos/carteira", dependencies=_PED)
def api_carteira(user: User = Depends(require_perm(*_VER))):
    return pedidos.carteira()


@router.get("/api/mes/pedidos/{pedido_id}", dependencies=_PED)
def api_pedido(pedido_id: int, user: User = Depends(require_perm(*_VER))):
    p = pedidos.obter(pedido_id)
    if not p:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    return p


@router.post("/api/mes/pedidos", dependencies=_PED_ESCRITA)
def api_salvar_pedido(dados: dict = Body(...), user: User = Depends(require_perm("pedidos"))):
    try:
        return {"id": pedidos.salvar(dados, user.username)}
    except ValueError as e:
        raise _erro(e)


@router.post("/api/mes/pedidos/{pedido_id}/{acao}", dependencies=_PED_ESCRITA)
def api_acao_pedido(pedido_id: int, acao: str, user: User = Depends(require_perm("pedidos"))):
    if acao not in ("cancelar", "reabrir"):
        raise HTTPException(status_code=404, detail="Ação desconhecida.")
    try:
        pedidos.cancelar(pedido_id, acao == "cancelar")
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.delete("/api/mes/pedidos/{pedido_id}", dependencies=_PED_ESCRITA)
def api_excluir_pedido(pedido_id: int, user: User = Depends(require_perm("pedidos"))):
    try:
        pedidos.excluir(pedido_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.post("/api/mes/pedidos/itens/{item_id}/op", dependencies=_PED_ESCRITA)
def api_gerar_op(item_id: int, dados: dict = Body(default={}), user: User = Depends(require_perm("op_planejar"))):
    try:
        return {"ordem_id": pedidos.gerar_op(item_id, dados, user.username)}
    except ValueError as e:
        raise _erro(e)


@router.post("/api/mes/pedidos/itens/{item_id}/entregas", dependencies=_PED_ESCRITA)
def api_entregar(item_id: int, dados: dict = Body(...), user: User = Depends(require_perm("pedidos"))):
    try:
        return {"id": pedidos.registrar_entrega(item_id, dados, user.username,
                                                baixar_estoque=modulos.liberado("estoque", escrita=True))}
    except ValueError as e:
        raise _erro(e)


@router.post("/api/mes/pedidos/entregas/{entrega_id}/estornar", dependencies=_PED_ESCRITA)
def api_estornar_entrega(entrega_id: int, user: User = Depends(require_perm("pedidos"))):
    try:
        pedidos.estornar_entrega(entrega_id, user.username)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}
