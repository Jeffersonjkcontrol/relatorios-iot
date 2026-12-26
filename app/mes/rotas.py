"""Rotas do MES: página do painel e a API que as telas consomem (/api/mes/*).

As funções são `def` comuns de propósito: o FastAPI as roda em thread, então
uma consulta mais pesada ao banco não trava o laço de eventos (nem o coletor).
"""
from __future__ import annotations

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app import cadastros as legenda
from app.auth import User, pode, require_gestor, require_perm, require_user
from app.mes import apontamentos, cadastros, cartoes, config, conjunto, conta, eventos, ingestao, integracao, lista_legenda, ordens, pcp, previsao, producao, qualidade, rastreabilidade
from app.mes.db import get_conn
from app.modulos import registro as modulos
from app.mes.coletor import coletor, descrever_falha

router = APIRouter()


def _erro(e: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


def _periodo(periodo: str, inicio: str = "", fim: str = "") -> dict:
    try:
        return producao.resolver_periodo(periodo, inicio, fim)
    except ValueError as e:
        raise _erro(e)


# ---------------------------------------------------------------------- página
def registrar_paginas(app, templates, tctx) -> None:
    @app.get("/mes", response_class=HTMLResponse)
    async def pagina_mes(request: Request):
        return templates.TemplateResponse("mes.html", tctx(request, current_page="mes", ordens_no_pcp=pcp.ordens_no_pcp()))

    @app.get("/mes/tv", response_class=HTMLResponse)
    async def pagina_tv(request: Request):
        return templates.TemplateResponse("mes_tv.html", tctx(request, current_page="mes"))

    @app.get("/mes/etiqueta.pdf")
    def etiqueta_do_lote(request: Request, lote: str):
        # o QR leva direto à genealogia do lote neste mesmo servidor
        url = str(request.base_url).rstrip("/") + "/mes?lote=" + lote + "#rastreabilidade"
        pdf = rastreabilidade.etiqueta_pdf(lote, url)
        if pdf is None:
            raise HTTPException(status_code=404, detail="Lote não encontrado.")
        return Response(content=pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="lote-{lote}.pdf"'})


# ---------------------------------------------------------------------- painel
@router.get("/api/mes/status")
def api_status(user: User = Depends(require_user)):
    return coletor.status()


@router.get("/api/mes/resumo")
def api_resumo(periodo: str = "hoje", inicio: str = "", fim: str = "", user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, **producao.resumo(p["ini_ms"], p["fim_ms"])}


@router.get("/api/mes/maquinas")
def api_maquinas(user: User = Depends(require_user)):
    return producao.estado_maquinas()


@router.get("/api/mes/producao")
def api_producao(periodo: str = "hoje", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                 user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p,
            "por_hora": producao.producao_por_hora(p["ini_ms"], p["fim_ms"], maquina_id),
            "por_maquina": producao.producao_por_maquina(p["ini_ms"], p["fim_ms"])}


@router.get("/api/mes/paradas")
def api_paradas(periodo: str = "hoje", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, **producao.paradas(p["ini_ms"], p["fim_ms"], maquina_id),
            "motivos": apontamentos.motivos_parada()}


@router.get("/api/mes/oee")
def api_oee(periodo: str = "hoje", inicio: str = "", fim: str = "", user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, **producao.oee(p["ini_ms"], p["fim_ms"])}


@router.get("/api/mes/saude")
def api_saude(periodo: str = "hoje", inicio: str = "", fim: str = "", user: User = Depends(require_user)):
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p, **producao.saude_contagem(p["ini_ms"], p["fim_ms"])}


@router.post("/api/mes/paradas/{parada_id}/motivo")
def api_apontar_motivo(parada_id: int, dados: dict = Body(...), user: User = Depends(require_perm("apontar"))):
    try:
        if dados.get("codigo"):
            apontamentos.apontar_motivo_parada(parada_id, dados["codigo"], user.username,
                                               dados.get("observacao", ""))
        else:
            apontamentos.limpar_motivo_parada(parada_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


# ------------------------------------------------------------- rastreabilidade
@router.get("/api/mes/lotes")
def api_lotes(busca: str = "", dia: str = "", maquina_id: int | None = None,
              user: User = Depends(require_user)):
    try:
        return rastreabilidade.buscar(busca, dia, maquina_id)
    except ValueError as e:
        raise _erro(e)


@router.get("/api/mes/lote")
def api_lote(codigo: str, user: User = Depends(require_user)):
    g = rastreabilidade.genealogia(codigo)
    if not g:
        raise HTTPException(status_code=404, detail="Lote não encontrado.")
    return g


# ---------------------------------------------------------------------- ordens
@router.get("/api/mes/ordens")
def api_ordens(status: str = "", busca: str = "", incompletas: bool = False,
               user: User = Depends(require_user)):
    lista = [s for s in status.split(",") if s] or None
    resultado = ordens.listar(status=lista, busca=busca, incompletas=incompletas)
    with get_conn() as c:
        previsao.prever(c, resultado)
        if modulos.liberado("extrusao"):         # OP numa extrusora: ação de pesagem e pesado × estimado
            from app.mes import extrusao_calibracao
            extrusao_calibracao.enriquecer_ordens(c, resultado)
    if modulos.liberado("qualidade"):
        insp = qualidade.situacao_ops()
        for o in resultado:
            if o["id"] in insp:
                o["inspecao"] = insp[o["id"]]
    return {"contagem": ordens.contagem_por_status(), "ordens": resultado}


@router.get("/api/mes/ordens/por-numero")
def api_ordem_por_numero(numero: str, user: User = Depends(require_user)):
    """A OP desse número, ou null: a janela de completar também abre de fora da lista (Programação e cartão gravado)."""
    return ordens.obter_por_numero(numero)


@router.post("/api/mes/ordens/{ordem_id}/completar")
def api_completar_ordem(ordem_id: int, dados: dict = Body(...), user: User = Depends(require_perm("op_planejar"))):
    """Preenche produto/quantidade/ciclo de uma OP que nasceu do cartão."""
    try:
        campos = {k: v for k, v in dados.items()
                  if k in ("produto_codigo", "produto_descricao", "quantidade", "ciclo_padrao_s",
                           "cavidades", "cliente", "pedido", "observacao") and str(v).strip() != ""}
        ordens.atualizar(ordem_id, campos, user.username, origem="csv")
    except ValueError as e:
        raise _erro(e)
    return ordens.obter(ordem_id)


@router.get("/api/mes/base")
def api_base(user: User = Depends(require_user)):
    """Listas para os formulários: máquinas, produtos e motivos de refugo."""
    return {"maquinas": [{"id": m["id"], "nome": m["nome"]} for m in cadastros.listar_maquinas(so_ativas=True)],
            "produtos": cadastros.listar_produtos(so_ativos=True, limite=2000),
            "moldes": [{k: m.get(k) for k in ("id", "codigo", "descricao", "produto_id", "cavidades", "ciclo_padrao_s")}
                       for m in cadastros.listar_moldes(so_ativos=True, limite=5000)],
            "motivos_refugo": cadastros.listar_motivos_refugo(so_ativos=True)}


@router.get("/api/mes/ordens/conjunto-sugerido")
def api_conjunto_sugerido(produto_codigo: str = "", user: User = Depends(require_user)):
    """Moldes da última OP de conjunto do produto (a tela de Nova OP sugere a mesma estrutura)."""
    p = cadastros.obter_produto_por_codigo(produto_codigo.strip()) if produto_codigo.strip() else None
    return (conjunto.ultimo_do_produto(p["id"]) if p else None) or {}


def _dados_da_op(dados: dict) -> dict:
    campos = ("numero", "produto_codigo", "produto_descricao", "quantidade", "maquina_id", "ciclo_padrao_s",
              "cavidades", "data_inicio_prev", "data_fim_prev", "cliente", "pedido", "observacao")
    out = {k: dados[k] for k in campos if k in dados and str(dados[k]).strip() != ""}
    if "molde_id" in dados:                     # vazio = tirar o molde da OP
        out["molde_id"] = dados["molde_id"] or None
    if isinstance(dados.get("moldes"), list):   # OP de conjunto (vários moldes)
        out["moldes"] = dados["moldes"]
    # produto digitado que ainda não existe é cadastrado junto com a OP
    codigo = str(out.get("produto_codigo") or "").strip()
    if codigo and not cadastros.obter_produto_por_codigo(codigo):
        cadastros.salvar_produto({"codigo": codigo, "descricao": out.get("produto_descricao") or codigo})
    return out


@router.post("/api/mes/ordens")
def api_criar_ordem(dados: dict = Body(...), user: User = Depends(require_perm("op_planejar"))):
    try:
        oid = ordens.criar(_dados_da_op(dados), user.username)
        if dados.get("liberar"):
            ordens.liberar(oid, user.username)
    except ValueError as e:
        raise _erro(e)
    return ordens.obter(oid)


@router.post("/api/mes/ordens/{ordem_id}/editar")
def api_editar_ordem(ordem_id: int, dados: dict = Body(...), user: User = Depends(require_perm("op_planejar"))):
    try:
        ordens.atualizar(ordem_id, _dados_da_op(dados), user.username)
    except ValueError as e:
        raise _erro(e)
    return ordens.obter(ordem_id)


@router.post("/api/mes/ordens/{ordem_id}/{acao}")
def api_acao_ordem(ordem_id: int, acao: str, dados: dict = Body(default={}), user: User = Depends(require_user)):
    """Iniciar/pausar/concluir exigem 'Executar OP'; liberar, recolher, cancelar,
    reabrir e excluir exigem 'Planejar OP'."""
    perm = "op_executar" if acao in ("iniciar", "pausar", "concluir") else "op_planejar"
    if not pode(user, perm):
        raise HTTPException(status_code=403, detail="Sem permissão para esta ação. Fale com o gestor.")
    try:
        if acao == "iniciar":
            ordens.iniciar(ordem_id, user.username, maquina_id=int(dados["maquina_id"]) if dados.get("maquina_id") else None,
                           substituir=dados.get("substituir") or None)
        elif acao == "excluir":
            ordens.excluir(ordem_id)
            return {"ok": True}
        elif acao in ("pausar", "concluir", "cancelar", "reabrir", "liberar", "recolher"):
            getattr(ordens, acao)(ordem_id, user.username)
        else:
            raise HTTPException(status_code=404, detail="Ação desconhecida.")
    except ValueError as e:
        raise _erro(e)
    return ordens.obter(ordem_id)


# --------------------------------------------------------------------- refugo
@router.get("/api/mes/refugos")
def api_refugos(ordem_id: int, user: User = Depends(require_user)):
    return apontamentos.listar_refugos(ordem_id=ordem_id, limite=100)


@router.post("/api/mes/refugos")
def api_apontar_refugo(dados: dict = Body(...), user: User = Depends(require_perm("apontar"))):
    try:
        rid = apontamentos.apontar_refugo(dados, user.username)
    except ValueError as e:
        raise _erro(e)
    return {"id": rid}


@router.delete("/api/mes/refugos/{refugo_id}")
def api_excluir_refugo(refugo_id: int, user: User = Depends(require_perm("refugo_excluir"))):
    try:
        apontamentos.excluir_refugo(refugo_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


# ------------------------------------------------ cadastros: turnos e produtos
@router.get("/api/mes/turnos")
def api_turnos(user: User = Depends(require_perm("cadastros"))):
    return cadastros.listar_turnos()


@router.post("/api/mes/turnos")
def api_salvar_turno(dados: dict = Body(...), user: User = Depends(require_perm("cadastros"))):
    try:
        return {"id": cadastros.salvar_turno(dados, int(dados["id"]) if dados.get("id") else None)}
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/turnos/{turno_id}")
def api_excluir_turno(turno_id: int, user: User = Depends(require_perm("cadastros"))):
    cadastros.excluir_turno(turno_id)
    return {"ok": True}


@router.get("/api/mes/produtos")
def api_produtos(busca: str = "", user: User = Depends(require_perm("cadastros", "pedidos"))):
    return cadastros.listar_produtos(busca)


@router.post("/api/mes/produtos")
def api_salvar_produto(dados: dict = Body(...), user: User = Depends(require_perm("cadastros"))):
    try:
        existente = cadastros.obter_produto_por_codigo(str(dados.get("codigo") or ""))
        return {"id": cadastros.salvar_produto(dados, existente["id"] if existente else None)}
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/produtos/{produto_id}")
def api_excluir_produto(produto_id: int, user: User = Depends(require_perm("cadastros"))):
    try:
        cadastros.excluir_produto(produto_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


# ------------------------------------------------------------------ moldes
def _com_preventiva(m: dict, mostrar: bool) -> dict:
    m = dict(m)
    if mostrar:
        m["preventiva"] = previsao.preventiva(m)
    return m


@router.get("/api/mes/moldes")
def api_moldes_cadastro(busca: str = "", user: User = Depends(require_perm("cadastros", "manutencao"))):
    mostrar = modulos.liberado("manutencao")
    return {"preventiva": mostrar, "pode_registrar": mostrar and modulos.liberado("manutencao", escrita=True),
            "moldes": [_com_preventiva(m, mostrar) for m in cadastros.listar_moldes(busca)]}


@router.get("/api/mes/moldes/alertas")
def api_moldes_alertas(user: User = Depends(require_user)):
    """Moldes com preventiva vencida ou perto (módulo Manutenção). Vazio se o módulo está desligado."""
    if not modulos.liberado("manutencao"):
        return []
    out = []
    for m in cadastros.listar_moldes(so_ativos=True):
        p = previsao.preventiva(m)
        if p["situacao"] in ("atencao", "vencida"):
            out.append({"id": m["id"], "codigo": m["codigo"], "descricao": m["descricao"], **p})
    return sorted(out, key=lambda x: -x["pct"])


@router.post("/api/mes/moldes")
def api_salvar_molde(dados: dict = Body(...), user: User = Depends(require_perm("cadastros"))):
    try:
        molde_id = int(dados["id"]) if dados.get("id") else None
        if molde_id is None:
            existente = cadastros.obter_molde_por_codigo(str(dados.get("codigo") or ""))
            molde_id = existente["id"] if existente else None
        return {"id": cadastros.salvar_molde(dados, molde_id)}
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/moldes/{molde_id}")
def api_excluir_molde(molde_id: int, user: User = Depends(require_perm("cadastros"))):
    try:
        cadastros.excluir_molde(molde_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.post("/api/mes/moldes/{molde_id}/manutencao",
             dependencies=[Depends(modulos.exigir("manutencao", escrita=True))])
def api_preventiva_feita(molde_id: int, user: User = Depends(require_perm("manutencao"))):
    """Zera as batidas e deixa a OS preventiva do molde no histórico da Manutenção."""
    from app.mes import manutencao
    try:
        os_ = manutencao.registrar_preventiva_molde(molde_id, user.username)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True, "os": os_["id"]}


# ------------------------------------------------------- qualidade (módulo)
_QUALIDADE = [Depends(modulos.exigir("qualidade"))]
_QUALIDADE_ESCRITA = [Depends(modulos.exigir("qualidade", escrita=True))]


@router.get("/api/mes/qualidade/planos", dependencies=_QUALIDADE)
def api_planos(user: User = Depends(require_perm("cadastros"))):
    return qualidade.listar_planos()


@router.post("/api/mes/qualidade/planos", dependencies=_QUALIDADE_ESCRITA)
def api_salvar_plano(dados: dict = Body(...), user: User = Depends(require_perm("cadastros"))):
    try:
        if not dados.get("produto_id") and dados.get("produto_codigo"):
            p = cadastros.obter_produto_por_codigo(str(dados["produto_codigo"]))
            if not p:
                raise ValueError(f"Produto '{dados['produto_codigo']}' não cadastrado.")
            dados = {**dados, "produto_id": p["id"]}
        qualidade.salvar_plano(dados)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.get("/api/mes/qualidade/inspecoes", dependencies=_QUALIDADE)
def api_inspecoes(ordem_id: int, user: User = Depends(require_user)):
    out = {"plano": qualidade.plano_da_ordem(ordem_id), "inspecoes": qualidade.listar(ordem_id),
           "caracteristicas": []}
    if modulos.liberado("estatistica"):        # medidas das peças (módulo Controle estatístico)
        from app.mes import estatistica
        o = ordens.obter(ordem_id)
        if o:
            out["caracteristicas"] = [estatistica._publico(k) for k in
                                      estatistica.listar_caracteristicas(o["produto_id"], so_ativas=True)]
        with get_conn() as c:
            por = estatistica.medicoes_da_inspecao(c, [i["id"] for i in out["inspecoes"]])
        for i in out["inspecoes"]:
            i["medicoes"] = por.get(i["id"], [])
    return out


@router.post("/api/mes/qualidade/inspecoes", dependencies=_QUALIDADE_ESCRITA)
def api_inspecionar(dados: dict = Body(...), user: User = Depends(require_perm("inspecionar"))):
    try:
        return qualidade.registrar_com_medidas(dados, user.username)
    except ValueError as e:
        raise _erro(e)


@router.get("/api/mes/qualidade/pendentes")
def api_inspecoes_pendentes(user: User = Depends(require_user)):
    """OPs com inspeção atrasada. Vazio se o módulo Qualidade está desligado."""
    if not modulos.liberado("qualidade"):
        return []
    return [{"ordem_id": oid, **s} for oid, s in qualidade.situacao_ops().items() if s["atrasada"]]


# --------------------------------------------- matérias-primas e seus lotes
@router.get("/api/mes/mps")
def api_mps(user: User = Depends(require_user)):
    return cadastros.listar_mps()


@router.post("/api/mes/mps")
def api_salvar_mp(dados: dict = Body(...), user: User = Depends(require_perm("cadastros"))):
    try:
        mp_id = int(dados["id"]) if dados.get("id") else None
        if mp_id is None:
            codigo = str(dados.get("codigo") or "").strip().lower()
            existente = next((m for m in cadastros.listar_mps() if m["codigo"].lower() == codigo), None)
            mp_id = existente["id"] if existente else None
        return {"id": cadastros.salvar_mp(dados, mp_id)}
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/mps/{mp_id}")
def api_excluir_mp(mp_id: int, user: User = Depends(require_perm("cadastros"))):
    try:
        cadastros.excluir_mp(mp_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.get("/api/mes/lotes-mp")
def api_lotes_mp(busca: str = "", mp_id: int | None = None, user: User = Depends(require_user)):
    return cadastros.listar_lotes_mp(busca, mp_id)


@router.post("/api/mes/lotes-mp")
def api_salvar_lote_mp(dados: dict = Body(...), user: User = Depends(require_perm("cadastros", "apontar"))):
    """Recebimento de lote. Quem aponta também cadastra o lote na hora de abastecer.
    Com o módulo Estoque, a quantidade recebida entra no estoque (e a correção dela também)."""
    try:
        lote_id = int(dados["id"]) if dados.get("id") else None
        antes = (cadastros.obter_lote_mp(lote_id) or {}).get("quantidade") if lote_id else None
        lote_id = cadastros.salvar_lote_mp(dados, lote_id)
    except ValueError as e:
        raise _erro(e)
    if modulos.liberado("estoque", escrita=True):
        from app.mes import estoque
        estoque.registrar_recebimento(lote_id, antes, user.username)
    return {"id": lote_id}


@router.delete("/api/mes/lotes-mp/{lote_id}")
def api_excluir_lote_mp(lote_id: int, user: User = Depends(require_perm("cadastros"))):
    try:
        cadastros.excluir_lote_mp(lote_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


# ------------------------------------------------- abastecimento de MP na máquina
@router.get("/api/mes/consumos")
def api_consumos(ordem_id: int | None = None, maquina_id: int | None = None,
                 user: User = Depends(require_user)):
    return apontamentos.listar_consumos(ordem_id=ordem_id, maquina_id=maquina_id)


@router.post("/api/mes/consumos")
def api_abastecer(dados: dict = Body(...), user: User = Depends(require_perm("apontar"))):
    try:
        return {"id": apontamentos.abastecer_mp(dados, user.username)}
    except ValueError as e:
        raise _erro(e)


@router.post("/api/mes/consumos/{consumo_id}/encerrar")
def api_encerrar_consumo(consumo_id: int, user: User = Depends(require_perm("apontar"))):
    try:
        apontamentos.encerrar_consumo(consumo_id)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.delete("/api/mes/consumos/{consumo_id}")
def api_excluir_consumo(consumo_id: int, user: User = Depends(require_perm("refugo_excluir"))):
    apontamentos.excluir_consumo(consumo_id)
    return {"ok": True}


# --------------------------------------------------- legenda dos cartões RFID
def _tipo_valido(tipo: str) -> str:
    if tipo not in ("motivo", "funcionario"):
        raise HTTPException(status_code=400, detail="Tipo inválido: use 'motivo' ou 'funcionario'.")
    return tipo


@router.get("/api/mes/legenda")
def api_legenda(tipo: str = "motivo", user: User = Depends(require_user)):
    """Códigos cadastrados + os que as máquinas publicaram e ainda estão sem nome."""
    _tipo_valido(tipo)
    cadastrados = legenda.list_codigos(tipo)
    conhecidos = {c.codigo for c in cadastrados}
    vistos = producao.codigos_vistos(tipo)
    uso = {v["codigo"]: v for v in vistos}
    return {
        "classes": legenda.CLASSES,
        "cadastrados": [
            {"id": c.id, "codigo": c.codigo, "nome": c.nome, "categoria": c.categoria, "classe": c.classe,
             "cor": c.cor_efetiva, "ativo": c.ativo, "vezes": (uso.get(c.codigo) or {}).get("vezes", 0)}
            for c in sorted(cadastrados, key=lambda c: (not c.codigo.isdigit(), c.codigo.zfill(12)))],
        "sem_nome": [v for v in vistos if v["codigo"] not in conhecidos],
    }


def _salvar_codigo(tipo: str, dados: dict) -> None:
    codigo = legenda._normalize_codigo(dados.get("codigo", ""))
    existente = next((c for c in legenda.list_codigos(tipo) if c.codigo == codigo), None)
    if existente:
        legenda.update_codigo(existente.id, nome=dados.get("nome"), categoria=dados.get("categoria"),
                              classe=dados.get("classe") if tipo == "motivo" else None,
                              cor=dados.get("cor"), ativo=True)
    else:
        legenda.create_codigo(tipo, codigo, dados.get("nome", ""), dados.get("categoria", "") or "",
                              dados.get("classe") or "parada", dados.get("cor") or "")


@router.post("/api/mes/legenda")
def api_salvar_legenda(dados: dict = Body(...), user: User = Depends(require_perm("legenda"))):
    """Cria ou atualiza um código. Mudar a legenda de paradas corrige o histórico."""
    tipo = _tipo_valido(dados.get("tipo", "motivo"))
    try:
        _salvar_codigo(tipo, dados)
    except ValueError as e:
        raise _erro(e)
    corrigidas = ingestao.reassociar_tudo() if tipo == "motivo" else 0
    return {"ok": True, "paradas_corrigidas": corrigidas}


@router.delete("/api/mes/legenda/{codigo_id}")
def api_excluir_legenda(codigo_id: int, user: User = Depends(require_perm("legenda"))):
    item = legenda.get_codigo(codigo_id)
    legenda.delete_codigo(codigo_id)
    if item and item.tipo == "motivo":
        ingestao.reassociar_tudo()
    return {"ok": True}


@router.post("/api/mes/legenda/conferir")
def api_conferir_lista(dados: dict = Body(...), user: User = Depends(require_perm("legenda"))):
    """O que a lista (CSV ou texto colado) mudaria no cadastro. Não grava."""
    try:
        return lista_legenda.conferir(_tipo_valido(dados.get("tipo", "funcionario")), str(dados.get("texto") or ""))
    except ValueError as e:
        raise _erro(e)


@router.post("/api/mes/legenda/importar")
def api_importar_legenda(dados: dict = Body(...), user: User = Depends(require_perm("legenda"))):
    """Grava a lista que a tela conferiu. Mudar a legenda de paradas corrige o histórico."""
    tipo = _tipo_valido(dados.get("tipo", "funcionario"))
    try:
        r = lista_legenda.gravar(tipo, str(dados.get("texto") or ""))
    except ValueError as e:
        raise _erro(e)
    if tipo == "motivo" and (r["novos"] or r["mudam"]):
        ingestao.reassociar_tudo()
    return r


# ------------------------------------------------------- cartões RFID (gestor)
URL_AGENTE = "https://github.com/Jeffersonjkcontrol/relatorios-iot/releases/download/agente-rfid/AgenteRFID.exe"


@router.get("/api/mes/cartoes/opcoes")
def api_cartoes_opcoes(user: User = Depends(require_perm("cartoes"))):
    """O que dá para gravar: OPs abertas e a legenda de funcionários e paradas."""
    def legenda_de(tipo):
        return [{"codigo": c.codigo, "nome": c.nome, "classe": c.classe}
                for c in legenda.list_codigos(tipo) if c.ativo]
    ops = ordens.listar(status=list(ordens.ABERTAS), limite=500)
    return {
        "tipos": {k: v["rotulo"] for k, v in cartoes.TIPOS.items()},
        "ops": [{"codigo": o["numero"], "nome": o["produto_descricao"] or ""} for o in ops],
        "funcionario": legenda_de("funcionario"), "parada": legenda_de("motivo"),
        "url_agente": URL_AGENTE,
        # o cartão de uma OP que o Nexus não tem: onde ela vai aparecer e, para quem planeja, onde cadastrar já
        "onde_planejar": pcp.onde_planejar(),
        "link_planejar": ("/pcp" if pcp.ordens_no_pcp() else "/mes") if pode(user, "op_planejar") else "",
    }


def _cadastro_da_op(o: dict | None) -> str:
    """Gravar o cartão não cria a OP: ela nasce quando ele passa na máquina. A tela avisa se falta cadastrar."""
    return "nova" if o is None else "incompleta" if o["cadastro_incompleto"] else "completa"


@router.post("/api/mes/cartoes/preparar")
def api_cartao_preparar(dados: dict = Body(...), user: User = Depends(require_perm("cartoes"))):
    """Valida e devolve os blocos a gravar. Nome novo de funcionário/parada já
    entra na legenda."""
    try:
        r = cartoes.montar(dados.get("tipo", ""), dados.get("conteudo", ""))
        nome = str(dados.get("nome") or "").strip()
        if nome and r["tipo"] in ("funcionario", "parada"):
            _salvar_codigo("funcionario" if r["tipo"] == "funcionario" else "motivo",
                           {"codigo": r["conteudo"], "nome": nome})
        if r["tipo"] == "op":
            r["op"] = _cadastro_da_op(ordens.obter_por_numero(r["conteudo"]))
    except ValueError as e:
        raise _erro(e)
    return r


@router.post("/api/mes/cartoes/interpretar")
def api_cartao_interpretar(dados: dict = Body(...), user: User = Depends(require_perm("cartoes"))):
    """Traduz o que foi lido do cartão: tipo, conteúdo, nome na legenda e
    quando/por quem foi gravado aqui."""
    r = cartoes.interpretar(dados.get("blocos") or {})
    mapa = {"funcionario": "funcionario", "parada": "motivo"}.get(r["tipo"])
    r["nome"] = legenda.resolve_map(mapa).get(r["conteudo"]) if mapa else None
    if r["tipo"] == "op":
        o = ordens.obter_por_numero(r["conteudo"])
        r["nome"] = (o["produto_descricao"] or f"sem produto cadastrado · {o['status_rotulo'].lower()}") if o else "OP ainda não vista no MES"
        if r["conteudo"]:                          # cartão de OP sem número: não há o que cadastrar
            r["op"] = _cadastro_da_op(o)
    r["gravacoes"] = cartoes.historico(uid=str(dados.get("uid") or ""), limite=5) if dados.get("uid") else []
    return r


@router.post("/api/mes/cartoes/historico")
def api_cartao_registrar(dados: dict = Body(...), user: User = Depends(require_perm("cartoes"))):
    try:
        cartoes.registrar(dados.get("tipo", ""), dados.get("conteudo", ""), dados.get("uid", ""),
                          dados.get("nome", ""), user.username)
    except ValueError as e:
        raise _erro(e)
    return {"ok": True}


@router.get("/api/mes/cartoes/historico")
def api_cartao_historico(uid: str = "", user: User = Depends(require_perm("cartoes"))):
    return cartoes.historico(uid)


# ------------------------------------------------------- integrações (gestor)
@router.get("/api/mes/integracao")
def api_integracao(user: User = Depends(require_gestor)):
    return {"chaves": integracao.listar_chaves(), "webhooks": integracao.listar_webhooks(),
            "eventos": eventos.EVENTOS, "historico": integracao.historico(30),
            "colunas_csv": integracao.COLUNAS_CSV, "modelo_csv": integracao.modelo_csv()}


@router.post("/api/mes/chaves")
def api_criar_chave(dados: dict = Body(...), user: User = Depends(require_gestor)):
    try:
        return integracao.criar_chave(dados.get("nome", ""), dados.get("escopo", "rw"), user.username)
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/chaves/{chave_id}")
def api_revogar_chave(chave_id: int, user: User = Depends(require_gestor)):
    integracao.revogar_chave(chave_id)
    return {"ok": True}


@router.post("/api/mes/webhooks")
def api_criar_webhook(dados: dict = Body(...), user: User = Depends(require_gestor)):
    try:
        return integracao.salvar_webhook(dados.get("nome", ""), dados.get("url", ""), dados.get("eventos", "*"))
    except ValueError as e:
        raise _erro(e)


@router.delete("/api/mes/webhooks/{webhook_id}")
def api_excluir_webhook(webhook_id: int, user: User = Depends(require_gestor)):
    integracao.excluir_webhook(webhook_id)
    return {"ok": True}


@router.post("/api/mes/ordens-csv")
def api_importar_ordens(dados: dict = Body(...), user: User = Depends(require_perm("op_planejar"))):
    try:
        return integracao.importar_ordens_csv(dados.get("texto", ""), user.username)
    except ValueError as e:
        raise _erro(e)


# ---------------------------------------------------------- coleta (gestor)
@router.get("/api/mes/config")
def api_config(user: User = Depends(require_gestor)):
    cfg = config.todas()
    return {"status": coletor.status(), "config": cfg, "descricoes": config.DESCRICOES}


@router.post("/api/mes/config")
def api_salvar_config(dados: dict = Body(...), user: User = Depends(require_gestor)):
    # o servidor do crachá tem rota própria, que valida (rotas_cracha)
    permitidas = {k for k in config.PADROES if k != "ativo" and not k.startswith("cracha_")}
    for chave, valor in dados.items():
        if chave in permitidas:
            config.set_(chave, str(valor).strip())
    return {"ok": True}


async def _na_plataforma(consulta):
    try:
        return await consulta
    except ValueError as e:
        raise _erro(e)
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Falha ao consultar a plataforma: {descrever_falha(e)}")


@router.get("/api/mes/conta")
async def api_conta(user: User = Depends(require_gestor)):
    return await conta.listar(config.get("plataforma"))


@router.post("/api/mes/conta/chave")
async def api_trocar_chave(dados: dict = Body(...), user: User = Depends(require_gestor)):
    """{chave: "ag_..."}: a de leitura. Fica guardada, mas não volta em resposta nenhuma nem vai
    para a auditoria."""
    return await _na_plataforma(conta.trocar_chave(config.get("plataforma"), str(dados.get("chave") or "").strip()))


@router.post("/api/mes/conta/maquinas")
async def api_escolher_maquinas(dados: dict = Body(...), user: User = Depends(require_gestor)):
    """{incluir: [labels], tirar: [labels], chave: "ag_..."}. A chave ADMIN cria os acessos do
    crachá e é descartada: não se grava, não vai para a auditoria nem volta na resposta."""
    listas = [dados.get(campo) or [] for campo in ("incluir", "tirar")]
    if not all(isinstance(lista, list) and all(isinstance(x, str) for x in lista) for lista in listas):
        raise HTTPException(status_code=400, detail="Lista de máquinas inválida.")
    incluir, tirar = (list(dict.fromkeys(lista)) for lista in listas)
    chave = str(dados.get("chave") or "").strip()
    return await _na_plataforma(conta.escolher(config.get("plataforma"), incluir, tirar, chave, user.username))


@router.post("/api/mes/ativar")
async def api_ativar(user: User = Depends(require_gestor)):
    return await _na_plataforma(conta.ativar(config.get("plataforma")))


@router.post("/api/mes/desativar")
def api_desativar(user: User = Depends(require_gestor)):
    conta.desativar()
    return {"ok": True}


@router.post("/api/mes/coletar-agora")
def api_coletar_agora(user: User = Depends(require_gestor)):
    coletor.iniciar()
    coletor.acordar()
    return {"ok": True}
