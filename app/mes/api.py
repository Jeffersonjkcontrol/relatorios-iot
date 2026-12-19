"""API para sistemas externos (ERP/PCP): /api/v1.

Autenticação por chave, criada em Configurações > Integrações:
    X-API-Key: mes_...      (ou  Authorization: Bearer mes_...)
Chaves 'ro' só leem; 'rw' também enviam OPs e cadastros.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Header, HTTPException

from app import cadastros as legenda
from app.mes import cadastros, compras, custos, estatistica, estoque, expedicao, extrusao, extrusao_calibracao, \
    ficha, integracao, manutencao, mrp, operadores, ordens, parceiros, pedidos, processo, producao, rastreabilidade, tempo
from app.modulos import registro as modulos
from app.mes.coletor import coletor
from app.mes.db import agora_ms

router = APIRouter(prefix="/api/v1", tags=["Integração"])


def chave(x_api_key: str = Header(default=""), authorization: str = Header(default="")) -> dict:
    valor = x_api_key or (authorization[7:] if authorization.lower().startswith("bearer ") else "")
    info = integracao.validar_chave(valor.strip())
    if not info:
        raise HTTPException(status_code=401, detail="Chave de API ausente ou inválida.")
    return info


def chave_escrita(info: dict = Depends(chave)) -> dict:
    if info["escopo"] != "rw":
        raise HTTPException(status_code=403, detail="Esta chave é só de leitura.")
    return info


def _janela(desde: str, ate: str) -> tuple[int, int]:
    try:
        fim = tempo.parse_local(ate) if ate else agora_ms()
        ini = tempo.parse_local(desde) if desde else fim - 24 * 3600 * 1000
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ini, fim


@router.get("/status", summary="Situação do MES e da coleta")
def status(info: dict = Depends(chave)):
    s = coletor.status()
    return {"ok": True, "chave": info["nome"], "coleta_ativa": s["ativo"], "fase": s["fase"],
            "dados_ate": tempo.ms_para_dt(s["cursor_ms"]).isoformat(timespec="seconds") if s["cursor_ms"] else None}


@router.get("/ordens", summary="Lista ordens de produção")
def listar_ordens(status: str = "", busca: str = "", info: dict = Depends(chave)):
    lista = [s for s in status.split(",") if s] or None
    with ordens.get_conn() as c:
        ids = [o["id"] for o in ordens.listar(status=lista, busca=busca, limite=1000)]
        return [ordens.payload(c, i) for i in ids]


@router.get("/ordens/{numero}", summary="Uma ordem, com a produção contada")
def obter_ordem(numero: str, info: dict = Depends(chave)):
    o = ordens.obter_por_numero(numero)
    if not o:
        raise HTTPException(status_code=404, detail="Ordem não encontrada.")
    with ordens.get_conn() as c:
        return ordens.payload(c, o["id"])


@router.post("/ordens", summary="Cria ou atualiza ordens pelo número")
def enviar_ordens(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Aceita uma ordem ou uma lista. Campos: numero*, produto_codigo*, quantidade*,
    produto_descricao, maquina, molde_codigo, ciclo_padrao_s, cavidades,
    data_inicio_prev, data_fim_prev, cliente, pedido, observacao, ref_externa, liberar,
    produto_unidade (PC ou KG, só para produto novo). A quantidade está na unidade do
    produto: peças inteiras ou kg com até 3 casas.
    Produto montado com peças de vários moldes: moldes = [{molde_codigo, maquina,
    pecas_por_conjunto}, ...] (2 ou mais) — a OP passa a contar conjuntos completos."""
    itens = corpo if isinstance(corpo, list) else [corpo]
    resultado, erros = [], 0
    for item in itens:
        try:
            if not isinstance(item, dict):
                raise ValueError("Cada ordem deve ser um objeto JSON.")
            oid, criada = ordens.upsert_externo(item, "erp", "api:" + info["nome"])
            resultado.append({"numero": item.get("numero"), "ok": True, "criada": criada, "id": oid})
        except ValueError as e:
            erros += 1
            resultado.append({"numero": item.get("numero") if isinstance(item, dict) else None,
                              "ok": False, "erro": str(e)})
    integracao.registrar("entrada", "api", "ordens", f"{len(itens) - erros} ok, {erros} erro(s)",
                         erros == 0, info["nome"])
    if erros and len(itens) == 1:
        raise HTTPException(status_code=400, detail=resultado[0]["erro"])
    return {"recebidas": len(itens), "erros": erros, "ordens": resultado}


@router.get("/apontamentos", summary="Produção por lote no período")
def apontamentos(desde: str = "", ate: str = "", ordem: str = "", info: dict = Depends(chave)):
    """Sem datas, devolve as últimas 24 h. Datas em AAAA-MM-DD ou AAAA-MM-DDTHH:MM."""
    ini, fim = _janela(desde, ate)
    return integracao.apontamentos(ini, fim, ordem)


@router.get("/paradas", summary="Paradas no período")
def paradas(desde: str = "", ate: str = "", info: dict = Depends(chave)):
    ini, fim = _janela(desde, ate)
    d = producao.paradas(ini, fim, limite=2000)
    return [{"maquina": e["maquina"], "ordem": e["ordem"],
             "inicio": tempo.ms_para_dt(e["inicio_ms"]).isoformat(timespec="seconds"),
             "fim": tempo.ms_para_dt(e["fim_ms"]).isoformat(timespec="seconds") if e["fim_ms"] else None,
             "duracao_s": e["duracao_s"], "codigo": e["motivo"]["codigo"], "motivo": e["motivo"]["nome"],
             "tipo": e["motivo"]["classe"], "funcionario": e["funcionario"]} for e in d["eventos"]]


@router.get("/lotes/{codigo}", summary="Genealogia de um lote")
def lote(codigo: str, info: dict = Depends(chave)):
    g = rastreabilidade.genealogia(codigo)
    if not g:
        raise HTTPException(status_code=404, detail="Lote não encontrado.")
    return g


@router.post("/funcionarios", summary="Sincroniza o cadastro de funcionários")
def enviar_funcionarios(corpo: list = Body(...), info: dict = Depends(chave_escrita)):
    """Lista de {codigo, nome}: cria os novos e atualiza o nome dos existentes."""
    existentes = {c.codigo: c for c in legenda.list_codigos("funcionario")}
    ok, erros = 0, []
    for item in corpo:
        try:
            codigo = legenda._normalize_codigo((item or {}).get("codigo", ""))
            nome = str((item or {}).get("nome", ""))
            if codigo in existentes:
                legenda.update_codigo(existentes[codigo].id, nome=nome, ativo=True)
            else:
                existentes[codigo] = legenda.create_codigo("funcionario", codigo, nome)
            ok += 1
        except (ValueError, AttributeError) as e:
            erros.append(f"{item}: {e}"[:160])
    integracao.registrar("entrada", "api", "funcionarios", f"{ok} ok, {len(erros)} erro(s)", not erros, info["nome"])
    return {"recebidos": len(corpo), "gravados": ok, "erros": erros[:30]}


# ------------------------------------------------------------ gestão fabril
def _lote_de_itens(corpo, fn, rotulo: str, info: dict) -> dict:
    """Aplica `fn` a cada item (um objeto ou lista) e devolve o resultado item a item."""
    itens = corpo if isinstance(corpo, list) else [corpo]
    resultado, erros = [], 0
    for item in itens:
        try:
            if not isinstance(item, dict):
                raise ValueError("Cada item deve ser um objeto JSON.")
            resultado.append({"ok": True, **(fn(item) or {})})
        except ValueError as e:
            erros += 1
            resultado.append({"ok": False, "erro": str(e), "item": item if isinstance(item, dict) else None})
    integracao.registrar("entrada", "api", rotulo, f"{len(itens) - erros} ok, {erros} erro(s)", erros == 0, info["nome"])
    if erros and len(itens) == 1:
        raise HTTPException(status_code=400, detail=resultado[0]["erro"])
    return {"recebidos": len(itens), "erros": erros, "itens": resultado}


def _exigir(modulo: str, escrita: bool = False) -> None:
    modulos.exigir(modulo, escrita)()          # 403 se o módulo não está liberado


@router.get("/clientes", summary="Clientes (módulo Cadastros mestres)")
def listar_clientes(busca: str = "", info: dict = Depends(chave)):
    _exigir("cadastros_mestres")
    return parceiros.listar("clientes", busca)


@router.post("/clientes", summary="Cria ou atualiza clientes pelo código")
def enviar_clientes(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Um objeto ou lista. Campos: codigo*, nome*, documento (CNPJ/CPF), contato,
    telefone, email, cidade, uf, observacao, ativo."""
    _exigir("cadastros_mestres", True)
    return _lote_de_itens(corpo, lambda i: {"id": parceiros.salvar("clientes", {**i, "id": None}, "erp")},
                          "clientes", info)


@router.get("/fornecedores", summary="Fornecedores (módulo Cadastros mestres)")
def listar_fornecedores(busca: str = "", info: dict = Depends(chave)):
    _exigir("cadastros_mestres")
    return parceiros.listar("fornecedores", busca)


@router.post("/fornecedores", summary="Cria ou atualiza fornecedores pelo código")
def enviar_fornecedores(corpo=Body(...), info: dict = Depends(chave_escrita)):
    _exigir("cadastros_mestres", True)
    return _lote_de_itens(corpo, lambda i: {"id": parceiros.salvar("fornecedores", {**i, "id": None}, "erp")},
                          "fornecedores", info)


@router.post("/fichas", summary="Grava a ficha técnica de produtos (substitui os itens)")
def enviar_fichas(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Um objeto ou lista: produto_codigo*, molde_codigo, maquina, peso_galho_g, observacao,
    itens: [{mp_codigo*, quantidade* (por peça, na unidade da MP), perda_pct}]."""
    _exigir("ficha_tecnica", True)

    def gravar(item: dict) -> dict:
        p = cadastros.obter_produto_por_codigo(str(item.get("produto_codigo") or ""))
        if not p:
            raise ValueError(f"Produto '{item.get('produto_codigo')}' não cadastrado.")
        return {"produto_codigo": p["codigo"], "revisao": ficha.salvar(p["id"], item, "api:" + info["nome"])}
    return _lote_de_itens(corpo, gravar, "fichas", info)


@router.get("/estoque/saldos", summary="Saldo de matérias-primas e acabados (módulo Estoque)")
def saldos_estoque(tipo: str = "", info: dict = Depends(chave)):
    _exigir("estoque")
    return estoque.saldos(tipo)


@router.get("/estoque/movimentos", summary="Movimentos de estoque no período")
def movimentos_estoque(desde: str = "", ate: str = "", tipo: str = "", info: dict = Depends(chave)):
    """Inclui a baixa automática pela produção (consumo_op, producao_op) — é o que o
    ERP importa no modo integrado."""
    _exigir("estoque")
    ini, fim = _janela(desde, ate)
    return estoque.movimentos(tipo=tipo, ini_ms=ini, fim_ms=fim, limite=5000)


@router.post("/estoque/movimentos", summary="Lança entrada, saída ou ajuste")
def enviar_movimentos(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Um objeto ou lista: tipo* (entrada|saida|ajuste), item_tipo* (mp|produto), codigo*,
    quantidade*, lote_codigo, fornecedor, documento, observacao."""
    _exigir("estoque", True)
    return _lote_de_itens(corpo, lambda i: {"id": estoque.movimentar(i, "api:" + info["nome"], "api")},
                          "estoque", info)


@router.post("/estoque/inventario", summary="Informa o saldo contado (o MES lança o ajuste)")
def enviar_inventario(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Um objeto ou lista: item_tipo* (mp|produto), codigo*, contado*, lote_codigo."""
    _exigir("estoque", True)
    return _lote_de_itens(corpo, lambda i: estoque.inventariar(i, "api:" + info["nome"], "api"),
                          "inventario", info)


@router.get("/pedidos", summary="Pedidos de venda com a situação calculada (módulo Pedidos)")
def listar_pedidos(filtro: str = "abertos", busca: str = "", info: dict = Depends(chave)):
    """filtro: abertos | atrasados | todos. Cada item traz entregue, em OP, produzido e previsão."""
    _exigir("pedidos")
    return pedidos.listar(filtro, busca)


@router.get("/pedidos/{numero}", summary="Um pedido, com OPs e entregas")
def obter_pedido(numero: str, info: dict = Depends(chave)):
    _exigir("pedidos")
    p = pedidos.obter_por_numero(numero)
    if not p:
        raise HTTPException(status_code=404, detail="Pedido não encontrado.")
    return p


@router.post("/pedidos", summary="Cria ou atualiza pedidos pelo número")
def enviar_pedidos(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Um objeto ou lista: numero*, cliente* (código ou nome), data_pedido, data_entrega,
    observacao, ref_externa, itens*: [{produto_codigo*, quantidade*, data_entrega, produto_descricao}].
    Produto que o MES não conhece é criado (como nas OPs)."""
    _exigir("pedidos", True)
    return _lote_de_itens(corpo, lambda i: {"numero": i.get("numero"),
                                            "id": pedidos.salvar({**i, "id": None}, "api:" + info["nome"], "erp")},
                          "pedidos", info)


@router.get("/mrp", summary="Necessidade de matéria-prima e sugestão de compra (módulo MRP e compras)")
def necessidade_mrp(info: dict = Depends(chave)):
    """Por matéria-prima: saldo, necessidade das OPs e dos pedidos, em compra, projetado,
    data de ruptura, 'pedir até' e sugestão de compra."""
    _exigir("mrp_compras")
    return mrp.calcular()


@router.get("/compras", summary="Pedidos de compra com o recebido calculado")
def listar_compras(filtro: str = "abertos", busca: str = "", info: dict = Depends(chave)):
    """filtro: abertos | atrasados | todos."""
    _exigir("mrp_compras")
    return compras.listar(filtro, busca)


@router.get("/compras/{numero}", summary="Um pedido de compra, com os recebimentos")
def obter_compra(numero: str, info: dict = Depends(chave)):
    _exigir("mrp_compras")
    p = compras.obter_por_numero(numero)
    if not p:
        raise HTTPException(status_code=404, detail="Compra não encontrada.")
    return p


@router.post("/compras", summary="Cria ou atualiza pedidos de compra pelo número")
def enviar_compras(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Um objeto ou lista: numero*, fornecedor* (código ou nome), data_pedido, data_prevista,
    observacao, ref_externa, itens*: [{mp_codigo*, quantidade*, preco_unitario, data_prevista}]."""
    _exigir("mrp_compras", True)
    return _lote_de_itens(corpo, lambda i: {"numero": i.get("numero"),
                                            "id": compras.salvar({**i, "id": None}, "api:" + info["nome"], "erp")},
                          "compras", info)


@router.post("/compras/{numero}/recebimentos", summary="Registra o recebimento (cria o lote e dá entrada)")
def receber_compra(numero: str, corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Um objeto ou lista: mp_codigo*, quantidade*, lote_codigo, documento, preco_unitario."""
    _exigir("mrp_compras", True)
    p = compras.obter_por_numero(numero)
    if not p:
        raise HTTPException(status_code=404, detail="Compra não encontrada.")

    def um(i):
        cod = str(i.get("mp_codigo") or "").strip().lower()
        item = next((x for x in p["itens"] if x["mp_codigo"].lower() == cod), None)
        if not item:
            raise ValueError(f"A compra {p['numero']} não tem a matéria-prima '{i.get('mp_codigo')}'.")
        return {"mp_codigo": item["mp_codigo"], "id": compras.receber(item["id"], i, "api:" + info["nome"])}
    return _lote_de_itens(corpo, um, "recebimentos", info)


@router.get("/custos/ordens", summary="Custo padrão x real das OPs (módulo Custos)")
def custos_ordens(dias: int = 30, info: dict = Depends(chave)):
    """OPs em andamento e concluídas nos últimos `dias`, com o resumo por produto."""
    _exigir("custos")
    return custos.listar(dias)


@router.get("/romaneios", summary="Romaneios de carga (módulo Expedição)")
def listar_romaneios(filtro: str = "expedidos", busca: str = "", info: dict = Depends(chave)):
    """filtro: abertos (em separação) | expedidos | todos. Cada um com itens, volumes, peso e lotes."""
    _exigir("expedicao")
    return expedicao.listar(filtro, busca)


@router.get("/romaneios/{numero}", summary="Um romaneio: cliente, itens, volumes, peso e lotes de produção")
def obter_romaneio(numero: str, info: dict = Depends(chave)):
    _exigir("expedicao")
    r = expedicao.obter_por_numero(numero)
    if not r:
        raise HTTPException(status_code=404, detail="Romaneio não encontrado.")
    return r


@router.post("/romaneios/{numero}/documento", summary="Devolve ao MES o nº da nota emitida para o romaneio")
def documento_romaneio(numero: str, corpo: dict = Body(...), info: dict = Depends(chave_escrita)):
    """{"documento": "NF 12345"} — o emissor/ERP informa a nota depois de emitir."""
    _exigir("expedicao", True)
    r = expedicao.obter_por_numero(numero)
    if not r:
        raise HTTPException(status_code=404, detail="Romaneio não encontrado.")
    try:
        expedicao.definir_documento(r["id"], corpo.get("documento"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    integracao.registrar("entrada", "api", "romaneios", f"NF do romaneio {r['numero']}", True, info["nome"])
    return {"ok": True}


@router.get("/rastrear/{codigo}", summary="Para a frente: de um lote (MP ou produção) ou OP até os clientes")
def rastrear(codigo: str, info: dict = Depends(chave)):
    _exigir("expedicao")
    try:
        return expedicao.rastrear(codigo)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/operadores", summary="Produção por operador no período (peças, refugo, tempo no posto, desempenho)")
def producao_por_operador(periodo: str = "hoje", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                          info: dict = Depends(chave)):
    _exigir("mao_obra")
    try:
        p = producao.resolver_periodo(periodo, inicio, fim)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    rel = operadores.relatorio(p["ini_ms"], p["fim_ms"], maquina_id)
    return {"periodo": p, "geral": rel["geral"], "operadores": rel["operadores"]}


# ------------------------------------------------------------ processo e receitas
@router.get("/processo/receitas", summary="Receitas de processo: faixa de cada parâmetro por produto e/ou molde")
def listar_receitas(info: dict = Depends(chave)):
    _exigir("processo")
    return processo.listar_receitas()


@router.post("/processo/receitas", summary="Cria ou atualiza receitas pela chave produto + molde (substitui os itens)")
def enviar_receitas(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Cada item: {produto_codigo?, molde_codigo?, observacao?, motivo?, itens: [{parametro (código),
    nominal?, minimo?, maximo?}]}. Ao menos produto ou molde; ao menos mínimo ou máximo por parâmetro."""
    _exigir("processo", escrita=True)
    return _lote_de_itens(corpo, lambda it: {"id": processo.salvar_receita(
        {k: v for k, v in it.items() if k != "id"}, f"api:{info['nome']}")}, "receitas de processo", info)


@router.get("/processo/situacao", summary="Agora: receita vigente e último valor de cada parâmetro por máquina")
def situacao_processo(info: dict = Depends(chave)):
    _exigir("processo")
    return processo.situacao()


@router.post("/processo/leituras", summary="Envia leituras de processo (ex.: de um supervisório)")
def enviar_leituras(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Cada item: {maquina (código), parametro (código), valor, ts_ms?, observacao?}. Sem ts_ms = agora.
    A faixa vigente é gravada junto; fora da faixa gera o evento processo.fora_da_faixa."""
    _exigir("processo", escrita=True)
    return _lote_de_itens(corpo, lambda it: processo.registrar_manual(it, f"api:{info['nome']}"),
                          "leituras de processo", info)


@router.get("/processo/leituras", summary="Leituras de processo no período, por máquina e parâmetro (com os desvios)")
def relatorio_processo(periodo: str = "hoje", inicio: str = "", fim: str = "", maquina_id: int | None = None,
                       info: dict = Depends(chave)):
    _exigir("processo")
    try:
        p = producao.resolver_periodo(periodo, inicio, fim)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"periodo": p, **processo.relatorio(p["ini_ms"], p["fim_ms"], maquina_id)}


# ------------------------------------------------------------ controle estatístico
def _periodo_v1(periodo: str, inicio: str, fim: str) -> dict:
    try:
        return producao.resolver_periodo(periodo, inicio, fim)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/estatistica/caracteristicas", summary="Características medidas da peça, com especificação e limites")
def listar_caracteristicas(produto: str = "", info: dict = Depends(chave)):
    _exigir("estatistica")
    pid = None
    if produto:
        p = cadastros.obter_produto_por_codigo(produto)
        if not p:
            raise HTTPException(status_code=404, detail=f"Produto '{produto}' não cadastrado.")
        pid = p["id"]
    return [estatistica._publico(k) | {"medicoes": k["medicoes"], "ultima_ms": k["ultima_ms"], "limites": [
        {c: lim[c] for c in ("maquina", "media", "sigma", "subgrupos", "ts_ms", "usuario")} for lim in k["limites"]]}
            for k in estatistica.listar_caracteristicas(pid)]


@router.post("/estatistica/caracteristicas", summary="Cria ou atualiza características pela chave produto + nome")
def enviar_caracteristicas(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Cada item: {produto_codigo*, nome*, unidade?, nominal?, lie?, lse? (ao menos um), casas?, subgrupo? (1-10),
    seq?, ativo?}."""
    _exigir("estatistica", escrita=True)
    return _lote_de_itens(corpo, lambda it: {"id": estatistica.salvar_caracteristica(
        {k: v for k, v in it.items() if k not in ("id", "produto_id")})}, "características medidas", info)


@router.post("/estatistica/medicoes", summary="Envia medições (ex.: de uma balança ou equipamento de medição)")
def enviar_medicoes(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Cada item é um subgrupo: {produto_codigo*, caracteristica* (nome), valores* [v1, v2...] na ordem das peças,
    maquina (código) ou ordem (número)*, ts_ms?, observacao?}. Sinal de fora de controle gera o evento
    medicao.fora_de_controle."""
    _exigir("estatistica", escrita=True)

    def um(it: dict) -> dict:
        try:
            return estatistica.registrar_medicao({k: v for k, v in it.items() if k != "caracteristica_id"},
                                                 f"api:{info['nome']}")
        except LookupError as e:
            raise ValueError(str(e))
    return _lote_de_itens(corpo, um, "medições", info)


@router.get("/estatistica/carta", summary="Carta de controle de uma característica: pontos, limites, sinais e capacidade")
def carta_estatistica(produto: str, caracteristica: str, periodo: str = "7d", inicio: str = "", fim: str = "",
                      maquina: str = "", info: dict = Depends(chave)):
    _exigir("estatistica")
    p_ = cadastros.obter_produto_por_codigo(produto)
    alvo = next((k for k in estatistica.listar_caracteristicas(p_["id"]) if k["nome"].lower() == caracteristica.lower()),
                None) if p_ else None
    if not alvo:
        raise HTTPException(status_code=404, detail="Característica não encontrada neste produto.")
    maquina_id = None
    if maquina:
        m = next((x for x in cadastros.listar_maquinas() if x["codigo"].lower() == maquina.lower()), None)
        if not m:
            raise HTTPException(status_code=404, detail=f"Máquina '{maquina}' não encontrada.")
        maquina_id = m["id"]
    p = _periodo_v1(periodo, inicio, fim)
    return {"periodo": p, **estatistica.carta(alvo["id"], p["ini_ms"], p["fim_ms"], maquina_id)}


@router.get("/estatistica/resumo", summary="Capacidade e sinais por característica e máquina no período")
def resumo_estatistica(periodo: str = "7d", inicio: str = "", fim: str = "", info: dict = Depends(chave)):
    _exigir("estatistica")
    p = _periodo_v1(periodo, inicio, fim)
    return {"periodo": p, **estatistica.resumo(p["ini_ms"], p["fim_ms"])}


# ------------------------------------------------------------------ manutenção
@router.get("/manutencao/os", summary="Ordens de serviço de manutenção (módulo Manutenção)")
def listar_os_manutencao(situacao: str = "abertas", periodo: str = "30d", inicio: str = "", fim: str = "",
                         maquina: str = "", info: dict = Depends(chave)):
    """situacao: abertas (todas as abertas e em andamento) | encerradas (concluídas e canceladas no período) |
    todas. maquina = código da máquina (opcional)."""
    _exigir("manutencao")
    maquina_id = None
    if maquina:
        m = cadastros.obter_maquina_por_codigo(maquina)
        if not m:
            raise HTTPException(status_code=404, detail=f"Máquina '{maquina}' não encontrada.")
        maquina_id = m["id"]
    p = _periodo_v1(periodo, inicio, fim)
    try:
        return manutencao.listar_os(situacao, p["ini_ms"], p["fim_ms"], maquina_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/manutencao/os", summary="Abre ordens de serviço (ex.: de um sistema de manutenção ou supervisório)")
def abrir_os_manutencao(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Cada item: {maquina (código) ou molde (código)*, problema*, tipo? (corretiva | preventiva | melhoria),
    prioridade? (urgente | alta | normal | baixa), solicitante?, observacao?}. Corretiva aberta com a máquina
    parada fica ligada à parada. Gera o evento manutencao.os_aberta."""
    _exigir("manutencao", escrita=True)
    campos = ("maquina", "molde", "problema", "tipo", "prioridade", "solicitante", "observacao")

    def um(it: dict) -> dict:
        o = manutencao.abrir_os({k: it.get(k) for k in campos if k in it}, f"api:{info['nome']}")
        return {"os": o["id"], "parada_id": o["parada_id"]}
    return _lote_de_itens(corpo, um, "ordens de serviço", info)


@router.get("/manutencao/indicadores", summary="Falhas, tempo parado por falha, MTTR e MTBF por máquina no período")
def indicadores_manutencao(periodo: str = "30d", inicio: str = "", fim: str = "", info: dict = Depends(chave)):
    _exigir("manutencao")
    p = _periodo_v1(periodo, inicio, fim)
    return {"periodo": p, **manutencao.indicadores(p["ini_ms"], p["fim_ms"])}


# ------------------------------------------------------------------ extrusão
def _extrusora_v1(codigo) -> dict:
    """Máquina pelo código (a extrusora em si é conferida por quem usa)."""
    codigo = str(codigo or "").strip()
    if not codigo:
        raise ValueError("Informe a máquina (código).")
    m = cadastros.obter_maquina_por_codigo(codigo)
    if not m:
        raise ValueError(f"Máquina '{codigo}' não encontrada.")
    return m


def _iso(ms):
    return tempo.ms_para_dt(ms).isoformat(timespec="seconds") if ms else None


def _pesagem_v1(p: dict) -> dict:
    return {"id": p["id"], "maquina": p["maquina_codigo"], "inicio": _iso(p["ini_ms"]), "fim": _iso(p["fim_ms"]),
            "kg_pesado": p["kg_pesado"], "ordem": p["ordem_numero"], "produto": p["produto_codigo"],
            "rotacoes": p["rotacoes"], "rpm_media": p["rpm_media"], "k_usado": p["k_antes"],
            "kg_estimado": p["kg_estimado"], "k_medido": p["k_medido"], "diferenca_pct": p["diferenca_pct"],
            "cobertura": p["cobertura"], "confiavel": p["confiavel"], "situacao": p["situacao"],
            "aplicada_por": p["aplicada_por"] or None, "aplicada_em": _iso(p["aplicada_ms"]),
            "origem": p["origem"], "usuario": p["usuario"], "observacao": p["observacao"]}


@router.get("/extrusao/situacao", summary="Extrusoras agora: rpm, kg/h, kg no turno, k vigente e rosca em vazio")
def situacao_extrusao(info: dict = Depends(chave)):
    _exigir("extrusao")
    out = []
    for m in producao.estado_maquinas():
        if m.get("tipo") != "extrusora":
            continue
        ex = m.get("extrusora") or {}
        out.append({"maquina": m["codigo"], "nome": m["nome"], "status": m["status"], "rpm": ex.get("rpm"),
                    "rpm_rosca": ex.get("rpm_rosca"), "kg_h": ex.get("kg_h"), "k": ex.get("k"),
                    "kg_turno": ex.get("kg_turno"), "turno": ex.get("turno"), "kg_dia": m["kg_dia"],
                    "rosca_em_vazio": bool(ex.get("vazio")), "corrente": ex.get("corrente"),
                    "fonte": ex.get("fonte"), "ordem": (m.get("op") or {}).get("numero"),
                    "parada": (m.get("parada") or {}).get("nome"), "leitura_em": _iso(ex.get("rpm_ms"))})
    return out


@router.get("/extrusao/vazoes", summary="Vazão específica (k) de cada extrusora e produto (sem produto = padrão)")
def listar_vazoes_extrusao(maquina: str = "", info: dict = Depends(chave)):
    _exigir("extrusao")
    try:
        mid = _extrusora_v1(maquina)["id"] if maquina else None
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return [{"maquina": v["maquina_codigo"], "produto": v["produto_codigo"], "k": v["k"],
             "rpm_nominal": v["rpm_nominal"], "vazao_nominal_kg_h": v["vazao_nominal_kg_h"], "revisao": v["revisao"],
             "atualizado_por": v["atualizado_por"], "atualizado_em": _iso(v["atualizado_ms"])}
            for v in extrusao.listar_vazoes(mid)]


@router.post("/extrusao/vazoes", summary="Grava a vazão (k) de extrusoras: pelo k ou pelo ponto 'a ___ rpm faz ___ kg/h'")
def enviar_vazoes_extrusao(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Cada item: {maquina (código)*, produto? (código; vazio = padrão da extrusora), k? ou rpm_nominal +
    vazao_nominal_kg_h, aplicar_desde? (data/hora: refaz o kg desde então; sem ela, vale daqui em diante)}.
    Cada k novo entra no histórico e gera o evento extrusao.fator_aplicado."""
    _exigir("extrusao", escrita=True)

    def um(it: dict) -> dict:
        m = _extrusora_v1(it.get("maquina"))
        try:
            v = extrusao.salvar_vazao({"maquina_id": m["id"], "produto_codigo": it.get("produto") or "",
                                       **{k: it.get(k) for k in ("k", "rpm_nominal", "vazao_nominal_kg_h", "aplicar_desde")}},
                                      f"api:{info['nome']}", origem="api")
        except LookupError as e:
            raise ValueError(str(e))
        return {"maquina": m["codigo"], "produto": it.get("produto") or None, "k": v["k"], "revisao": v["revisao"],
                "linhas_recalculadas": (v.get("recalculo") or {}).get("linhas", 0)}
    return _lote_de_itens(corpo, um, "vazões de extrusora", info)


@router.get("/extrusao/pesagens", summary="Pesagens de calibração: pesado × estimado e o k medido")
def listar_pesagens_extrusao(periodo: str = "30d", inicio: str = "", fim: str = "", maquina: str = "",
                             ordem: str = "", info: dict = Depends(chave)):
    """Com `ordem` (número), todas as pesagens da OP (o período é ignorado)."""
    _exigir("extrusao")
    try:
        mid = _extrusora_v1(maquina)["id"] if maquina else None
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if ordem:
        o = ordens.obter_por_numero(ordem)
        if not o:
            raise HTTPException(status_code=404, detail=f"OP '{ordem}' não encontrada.")
        return [_pesagem_v1(p) for p in extrusao_calibracao.listar_pesagens(maquina_id=mid, ordem_id=o["id"])]
    p = _periodo_v1(periodo, inicio, fim)
    return {"periodo": p, "pesagens": [_pesagem_v1(x) for x in
                                        extrusao_calibracao.listar_pesagens(p["ini_ms"], p["fim_ms"], mid, limite=2000)]}


@router.post("/extrusao/pesagens", summary="Envia pesagens de rolos (ex.: da balança): o MES mede as rotações e o k")
def enviar_pesagens_extrusao(corpo=Body(...), info: dict = Depends(chave_escrita)):
    """Cada item: {maquina (código)*, inicio*, fim* (data/hora dos cortes), kg*, ordem? (número, quando houver
    mais de uma OP no intervalo), observacao?}. A pesagem não muda o k: quem tem a permissão Extrusão
    confere e aplica na aba Extrusão. Sem a leitura do intervalo ainda, volta com situacao 'aguardando'."""
    _exigir("extrusao", escrita=True)

    def um(it: dict) -> dict:
        m = _extrusora_v1(it.get("maquina"))
        ordem_id = None
        if it.get("ordem"):
            o = ordens.obter_por_numero(str(it["ordem"]))
            if not o:
                raise ValueError(f"OP '{it['ordem']}' não encontrada.")
            ordem_id = o["id"]
        try:
            p = extrusao_calibracao.registrar_pesagem(
                {"maquina_id": m["id"], "ini": it.get("inicio"), "fim": it.get("fim"), "kg": it.get("kg"),
                 "ordem_id": ordem_id, "observacao": it.get("observacao") or ""}, f"api:{info['nome']}", origem="api")
        except LookupError as e:
            raise ValueError(str(e))
        return {k: v for k, v in _pesagem_v1(p).items() if k in (
            "id", "maquina", "ordem", "kg_estimado", "k_usado", "k_medido", "diferenca_pct", "confiavel", "situacao")}
    return _lote_de_itens(corpo, um, "pesagens de extrusora", info)


@router.get("/extrusao/historico-k", summary="Cada k que a vazão teve e os k medidos nas pesagens, com a tendência")
def historico_k_extrusao(maquina: str, produto: str = "", info: dict = Depends(chave)):
    _exigir("extrusao")
    try:
        m = _extrusora_v1(maquina)
        pid = None
        if produto:
            p = cadastros.obter_produto_por_codigo(produto)
            if not p:
                raise ValueError(f"Produto '{produto}' não encontrado.")
            pid = p["id"]
        h = extrusao_calibracao.historico_k(m["id"], pid)
    except (LookupError, ValueError) as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"maquina": m["codigo"], "produto": produto or None, "k_atual": h["k_atual"],
            "k_atual_do_padrao": h["k_atual_do_padrao"], "tendencia": h["tendencia"],
            "vigente": [{"k": v["k"], "k_anterior": v["k_anterior"], "origem": v["origem"], "usuario": v["usuario"],
                         "em": _iso(v["criado_ms"])} for v in h["vigente"]],
            "medidos": [_pesagem_v1(x) for x in h["medidos"]]}
