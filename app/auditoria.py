"""Auditoria: quem fez o quê no sistema.

Toda requisição que ALTERA algo (POST/PUT/PATCH/DELETE) é registrada por um
middleware — não depende de cada rota lembrar de registrar. Consultas (GET) não
entram: encheriam o log sem dizer quem mudou o quê.

Grava: quando, quem (usuário e papel, ou a chave de API), IP, a ação em
português, o item afetado (ids do caminho + campos do formulário) e o resultado.
Senhas, chaves e segredos NUNCA são gravados.
"""
from __future__ import annotations

import csv
import io
import json
import re
from urllib.parse import parse_qs

from app.mes.db import agora_ms, get_conn

RETENCAO_DIAS = 365
METODOS = {"POST", "PUT", "PATCH", "DELETE"}

# POSTs que só leem ou validam (não mudam nada)
IGNORAR = {"/api/mes/cartoes/preparar", "/api/mes/cartoes/interpretar", "/api/mes/legenda/conferir",
           "/login", "/logout"}

# Campos que podem aparecer no detalhe. Qualquer outro fica de fora — inclusive
# senhas, tokens e chaves, que nunca estão nesta lista.
CAMPOS = (
    "numero", "codigo", "nome", "tipo", "conteudo", "quantidade", "produto_codigo", "produto_descricao",
    "maquina_id", "maquina", "motivo_id", "motivo", "ordem_id", "ordem", "sigla", "inicio", "fim", "descricao",
    "ciclo_padrao_s", "cavidades", "username", "role", "active", "days", "plataforma", "escopo", "url",
    "eventos", "uid", "observacao", "substituir", "platform", "device", "variable", "formato", "start", "end",
    "classe", "categoria", "liberar", "status", "cliente", "pedido", "provider", "model",
    "modulo", "visivel", "amostra", "reprovadas", "resultado", "lote_mp_id", "mp_id",
    "intervalo_min", "produto_id", "manut_intervalo_ciclos", "documento", "item_tipo", "item_id",
    "lote_codigo", "contado", "minimo", "estoque_minimo", "fornecedor", "molde_codigo", "molde_id", "moldes", "peso_galho_g", "uf",
    "cidade", "data_entrega", "data_pedido", "ordem_ids", "data_prevista", "preco_unitario", "prazo_compra_dias",
    "lote_compra", "custo_hora_padrao", "placa", "motorista", "transportadora", "sim", "automatico",
    "funcionario_codigo", "maquinas", "valida_ate", "itens", "parametro_id", "valor", "origem",
    "variavel", "unidade", "nominal", "lie", "lse", "subgrupo", "casas", "caracteristica_id", "caracteristica",
    "valores", "medicoes", "media", "sigma", "periodo",
    "prioridade", "problema", "responsavel", "causa", "servico", "pecas", "intervalo_dias", "tarefas",
    "intervalo_horas", "intervalo_kg", "cor", "cor_tom",
    "codigos", "parada_id", "plano_id", "inicio_ms", "fim_ms", "ultima",
    "label", "host", "porta", "tls", "tirar", "incluir",
)

# (método, padrão do caminho, descrição). A primeira que casar vale.
ACOES: list[tuple[str, str, str]] = [
    ("POST", r"/change-password", "Trocou a própria senha (1º acesso)"),
    ("POST", r"/perfil/info", "Editou o próprio perfil"),
    ("POST", r"/perfil/senha", "Trocou a própria senha"),
    ("POST", r"/users", "Criou usuário"),
    ("POST", r"/users/(?P<id>\d+)/delete", "Excluiu usuário"),
    ("POST", r"/users/permissoes", "Alterou as permissões dos papéis"),
    ("POST", r"/users/(?P<id>\d+)/role", "Alterou o papel de um usuário"),
    ("POST", r"/users/(?P<id>\d+)/reset-password", "Redefiniu a senha de outro usuário"),
    ("POST", r"/admin/maintenance", "Alterou o modo manutenção"),
    ("POST", r"/admin/session-expiry", "Alterou a duração da sessão"),
    ("POST", r"/admin/restart", "Reiniciou o sistema"),
    ("POST", r"/admin/backup", "Executou backup"),
    ("POST", r"/admin/ia", "Editou o conhecimento da IA"),
    ("POST", r"/config/modulos", "Mostrou/escondeu um módulo no menu"),
    ("POST", r"/admin/licenca/remover", "Removeu a licença"),
    ("POST", r"/admin/licenca", "Instalou licença"),
    ("POST", r"/cadastros", "Cadastrou código RFID"),
    ("POST", r"/cadastros/(?P<id>\d+)/delete", "Excluiu código RFID"),
    ("POST", r"/relatorio", "Gerou relatório de variável"),
    ("POST", r"/relatorio_oee", "Gerou relatório de OEE"),
    ("POST", r"/relatorio_paradas", "Gerou relatório de paradas"),
    ("POST", r"/relatorio_moldes", "Gerou relatório de moldes"),
    ("POST", r"/api/ai/chat", "Perguntou à IA"),
    ("DELETE", r"/api/ai/conversations/(?P<id>\w+)", "Excluiu conversa da IA"),
    ("POST", r"/api/mes/paradas/(?P<id>\d+)/motivo", "Apontou motivo de parada"),
    ("POST", r"/api/mes/ordens", "Criou ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/editar", "Editou ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/completar", "Completou cadastro de ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/liberar", "Liberou ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/recolher", "Recolheu ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/iniciar", "Iniciou ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/pausar", "Pausou ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/concluir", "Concluiu ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/cancelar", "Cancelou ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/reabrir", "Reabriu ordem de produção"),
    ("POST", r"/api/mes/ordens/(?P<id>\d+)/excluir", "Excluiu ordem de produção"),
    ("POST", r"/api/mes/refugos", "Apontou refugo"),
    ("POST", r"/api/mes/qualidade/inspecoes", "Registrou inspeção de qualidade"),
    ("POST", r"/api/mes/pcp/sequencia", "Alterou a sequência de OPs (PCP)"),
    ("POST", r"/api/mes/pcp/ordenar-cor", "Ordenou a fila da extrusora por cor (PCP)"),
    ("POST", r"/api/mes/pedidos/itens/(?P<id>\d+)/op", "Gerou OP do pedido"),
    ("POST", r"/api/mes/pedidos/itens/(?P<id>\d+)/entregas", "Registrou entrega de pedido"),
    ("POST", r"/api/mes/pedidos/entregas/(?P<id>\d+)/estornar", "Estornou entrega de pedido"),
    ("POST", r"/api/mes/pedidos/(?P<id>\d+)/cancelar", "Cancelou pedido"),
    ("POST", r"/api/mes/pedidos/(?P<id>\d+)/reabrir", "Reabriu pedido"),
    ("DELETE", r"/api/mes/pedidos/(?P<id>\d+)", "Excluiu pedido"),
    ("POST", r"/api/mes/pedidos", "Salvou pedido"),
    ("POST", r"/api/mes/mrp/gerar", "Gerou pedidos de compra pelo MRP"),
    ("POST", r"/api/mes/mrp/parametros/(?P<id>\d+)", "Alterou prazo/múltiplo de compra da matéria-prima"),
    ("POST", r"/api/mes/compras/itens/(?P<id>\d+)/recebimentos", "Registrou recebimento de compra"),
    ("POST", r"/api/mes/compras/recebimentos/(?P<id>\d+)/estornar", "Estornou recebimento de compra"),
    ("POST", r"/api/mes/compras/(?P<id>\d+)/cancelar", "Cancelou pedido de compra"),
    ("POST", r"/api/mes/compras/(?P<id>\d+)/reabrir", "Reabriu pedido de compra"),
    ("DELETE", r"/api/mes/compras/(?P<id>\d+)", "Excluiu pedido de compra"),
    ("POST", r"/api/mes/compras", "Salvou pedido de compra"),
    ("POST", r"/api/mes/custos/parametros", "Alterou custos de matéria-prima/hora-máquina"),
    ("POST", r"/api/mes/romaneios/itens/(?P<id>\d+)/lotes", "Alterou os lotes de um item do romaneio"),
    ("POST", r"/api/mes/romaneios/itens/(?P<id>\d+)/conferir", "Conferiu item do romaneio"),
    ("POST", r"/api/mes/romaneios/(?P<id>\d+)/expedir", "Confirmou a saída do romaneio"),
    ("POST", r"/api/mes/romaneios/(?P<id>\d+)/estornar", "Estornou a saída do romaneio"),
    ("POST", r"/api/mes/romaneios/(?P<id>\d+)/documento", "Anotou a NF do romaneio"),
    ("POST", r"/api/mes/romaneios/(?P<id>\d+)/cancelar", "Cancelou romaneio"),
    ("POST", r"/api/mes/romaneios/(?P<id>\d+)/reabrir", "Reabriu romaneio"),
    ("DELETE", r"/api/mes/romaneios/(?P<id>\d+)", "Excluiu romaneio"),
    ("POST", r"/api/mes/romaneios", "Salvou romaneio"),
    ("POST", r"/api/mes/processo/parametros", "Salvou parâmetro de processo"),
    ("DELETE", r"/api/mes/processo/parametros/(?P<id>\d+)", "Excluiu parâmetro de processo"),
    ("POST", r"/api/mes/processo/receitas", "Salvou receita de processo"),
    ("DELETE", r"/api/mes/processo/receitas/(?P<id>\d+)", "Excluiu receita de processo"),
    ("POST", r"/api/mes/processo/leituras", "Lançou leitura de processo"),
    ("DELETE", r"/api/mes/processo/leituras/(?P<id>\d+)", "Excluiu leitura de processo"),
    ("POST", r"/api/mes/estatistica/caracteristicas/(?P<id>\d+)/fixar", "Fixou os limites de controle"),
    ("POST", r"/api/mes/estatistica/caracteristicas/(?P<id>\d+)/liberar", "Voltou os limites de controle ao período"),
    ("POST", r"/api/mes/estatistica/caracteristicas", "Salvou característica medida"),
    ("DELETE", r"/api/mes/estatistica/caracteristicas/(?P<id>\d+)", "Excluiu característica medida"),
    ("POST", r"/api/mes/estatistica/medicoes", "Lançou medição"),
    ("DELETE", r"/api/mes/estatistica/medicoes/(?P<id>\d+)", "Excluiu medição"),
    ("POST", r"/api/mes/manutencao/os/(?P<id>\d+)/iniciar", "Iniciou ordem de serviço"),
    ("POST", r"/api/mes/manutencao/os/(?P<id>\d+)/concluir", "Concluiu ordem de serviço"),
    ("POST", r"/api/mes/manutencao/os/(?P<id>\d+)/cancelar", "Cancelou ordem de serviço"),
    ("POST", r"/api/mes/manutencao/os/(?P<id>\d+)", "Editou ordem de serviço"),
    ("POST", r"/api/mes/manutencao/os", "Abriu ordem de serviço"),
    ("POST", r"/api/mes/manutencao/planos", "Salvou plano de preventiva"),
    ("DELETE", r"/api/mes/manutencao/planos/(?P<id>\d+)", "Excluiu plano de preventiva"),
    ("POST", r"/api/mes/manutencao/motivos-falha", "Escolheu os motivos de parada que contam como falha"),
    ("POST", r"/api/v1/manutencao/os", "Sistema externo abriu ordem de serviço"),
    ("POST", r"/api/mes/operadores/habilitacoes", "Salvou habilitação de operador"),
    ("DELETE", r"/api/mes/operadores/habilitacoes/(?P<id>\d+)", "Excluiu habilitação de operador"),
    ("POST", r"/api/mes/clientes", "Salvou cliente"),
    ("DELETE", r"/api/mes/clientes/(?P<id>\d+)", "Excluiu cliente"),
    ("POST", r"/api/mes/fornecedores", "Salvou fornecedor"),
    ("DELETE", r"/api/mes/fornecedores/(?P<id>\d+)", "Excluiu fornecedor"),
    ("POST", r"/api/mes/fichas/(?P<id>\d+)", "Salvou ficha técnica"),
    ("DELETE", r"/api/mes/fichas/(?P<id>\d+)", "Excluiu ficha técnica"),
    ("POST", r"/api/mes/estoque/movimentos/(?P<id>\d+)/estornar", "Estornou movimento de estoque"),
    ("POST", r"/api/mes/estoque/movimentos", "Lançou movimento de estoque"),
    ("POST", r"/api/mes/estoque/inventario", "Lançou inventário de estoque"),
    ("POST", r"/api/mes/estoque/minimo", "Alterou estoque mínimo"),
    ("POST", r"/api/mes/qualidade/planos", "Alterou plano de inspeção"),
    ("POST", r"/api/mes/moldes/(?P<id>\d+)/manutencao", "Registrou preventiva de molde"),
    ("POST", r"/api/mes/moldes", "Salvou molde"),
    ("DELETE", r"/api/mes/moldes/(?P<id>\d+)", "Excluiu molde"),
    ("POST", r"/api/mes/mps", "Salvou matéria-prima"),
    ("DELETE", r"/api/mes/mps/(?P<id>\d+)", "Excluiu matéria-prima"),
    ("POST", r"/api/mes/lotes-mp", "Registrou lote de matéria-prima"),
    ("DELETE", r"/api/mes/lotes-mp/(?P<id>\d+)", "Excluiu lote de matéria-prima"),
    ("POST", r"/api/mes/consumos/(?P<id>\d+)/encerrar", "Encerrou uso de lote de matéria-prima"),
    ("POST", r"/api/mes/consumos", "Abasteceu matéria-prima na máquina"),
    ("DELETE", r"/api/mes/consumos/(?P<id>\d+)", "Excluiu abastecimento de matéria-prima"),
    ("DELETE", r"/api/mes/refugos/(?P<id>\d+)", "Excluiu apontamento de refugo"),
    ("POST", r"/api/mes/turnos", "Salvou turno"),
    ("DELETE", r"/api/mes/turnos/(?P<id>\d+)", "Excluiu turno"),
    ("POST", r"/api/mes/produtos", "Salvou produto"),
    ("DELETE", r"/api/mes/produtos/(?P<id>\d+)", "Excluiu produto"),
    ("POST", r"/api/mes/legenda", "Salvou código na legenda"),
    ("DELETE", r"/api/mes/legenda/(?P<id>\d+)", "Excluiu código da legenda"),
    ("POST", r"/api/mes/legenda/importar", "Importou lista na legenda"),
    ("POST", r"/api/mes/cartoes/historico", "Gravou cartão RFID"),
    ("POST", r"/api/mes/chaves", "Criou chave de API"),
    ("DELETE", r"/api/mes/chaves/(?P<id>\d+)", "Revogou chave de API"),
    ("POST", r"/api/mes/webhooks", "Criou webhook"),
    ("DELETE", r"/api/mes/webhooks/(?P<id>\d+)", "Excluiu webhook"),
    ("POST", r"/api/mes/ordens-csv", "Importou ordens por CSV"),
    ("POST", r"/api/mes/config", "Alterou a configuração da coleta"),
    ("POST", r"/api/mes/conta/maquinas", "Escolheu as máquinas do MES"),
    ("POST", r"/api/mes/conta/chave", "Trocou a chave de leitura da plataforma"),
    ("POST", r"/api/mes/cracha/servidor", "Alterou o servidor do nome no painel"),
    ("POST", r"/api/mes/cracha/paineis", "Cadastrou painel que recebe o nome do crachá"),
    ("DELETE", r"/api/mes/cracha/paineis/(?P<id>\d+)", "Removeu painel que recebia o nome do crachá"),
    ("POST", r"/api/mes/ativar", "Ativou a coleta do MES"),
    ("POST", r"/api/mes/desativar", "Pausou a coleta do MES"),
    ("POST", r"/api/mes/coletar-agora", "Forçou uma coleta"),
    ("POST", r"/api/v1/ordens", "ERP enviou ordens de produção"),
    ("POST", r"/api/v1/funcionarios", "ERP enviou funcionários"),
]
_ACOES = [(m, re.compile(p + r"$"), d) for m, p, d in ACOES]


def descrever(metodo: str, caminho: str) -> tuple[str, str]:
    """(descrição da ação, id do item) para o método e caminho."""
    for m, padrao, desc in _ACOES:
        achou = padrao.match(caminho)
        if m == metodo and achou:
            return desc, (achou.groupdict().get("id") or "")
    return f"{metodo} {caminho}", ""


def _valor(v) -> str:
    """Lista de nomes sai por extenso (que máquinas entraram?); o resto, só o começo."""
    if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
        nomes = ", ".join(v)
        return nomes if len(nomes) <= 240 else f"{nomes[:220]}… ({len(v)} no total)"
    return str(v)[:60]


def resumir(corpo: bytes, tipo_conteudo: str) -> str:
    """Campos permitidos do corpo da requisição, em texto curto."""
    if not corpo:
        return ""
    dados = None
    try:
        if "json" in tipo_conteudo:
            dados = json.loads(corpo)
        elif "x-www-form-urlencoded" in tipo_conteudo:
            dados = {k: v[0] for k, v in parse_qs(corpo.decode("utf-8", "replace")).items()}
    except (ValueError, UnicodeDecodeError):
        return ""
    if isinstance(dados, list):
        return f"{len(dados)} item(ns)"
    if not isinstance(dados, dict):
        return ""
    partes = [f"{k}={_valor(dados[k])}" for k in CAMPOS if k in dados and dados[k] != [] and str(dados[k]).strip() != ""]
    if "texto" in dados:                                   # importações: só o tamanho
        partes.append(f"{len(str(dados['texto']).strip().splitlines())} linha(s)")
    return "; ".join(partes)[:500]


def registrar(usuario: str, papel: str, ip: str, metodo: str, caminho: str, acao: str,
              item: str = "", detalhe: str = "", status: int = 0) -> None:
    with get_conn() as c:
        c.execute(
            "INSERT INTO auditoria (ts_ms, usuario, papel, ip, metodo, caminho, acao, item, detalhe, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (agora_ms(), usuario[:60], papel[:20], ip[:45], metodo, caminho[:200], acao[:120],
             str(item)[:40], detalhe[:500], int(status)))


def listar(usuario: str = "", busca: str = "", ini_ms: int | None = None, fim_ms: int | None = None,
           so_falhas: bool = False, limite: int = 500) -> list[dict]:
    sql, args = "SELECT * FROM auditoria WHERE 1 = 1", []
    if usuario:
        sql += " AND usuario = ?"; args.append(usuario)
    if busca:
        like = f"%{busca.strip()}%"
        sql += " AND (acao LIKE ? OR detalhe LIKE ? OR item LIKE ? OR caminho LIKE ?)"; args += [like] * 4
    if ini_ms is not None:
        sql += " AND ts_ms >= ?"; args.append(ini_ms)
    if fim_ms is not None:
        sql += " AND ts_ms < ?"; args.append(fim_ms)
    if so_falhas:
        sql += " AND status >= 400"
    with get_conn() as c:
        return [dict(r) for r in c.execute(sql + " ORDER BY id DESC LIMIT ?", [*args, limite])]


def usuarios() -> list[str]:
    with get_conn() as c:
        return [r[0] for r in c.execute("SELECT DISTINCT usuario FROM auditoria ORDER BY usuario COLLATE NOCASE")]


def para_csv(linhas: list[dict]) -> str:
    from app.mes import tempo
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["data_hora", "usuario", "papel", "ip", "acao", "item", "detalhe", "resultado"])
    for r in linhas:
        w.writerow([tempo.fmt(r["ts_ms"], "%d/%m/%Y %H:%M:%S"), r["usuario"], r["papel"], r["ip"], r["acao"],
                    r["item"], r["detalhe"], "ok" if r["status"] < 400 else f"erro {r['status']}"])
    return "﻿" + buf.getvalue()


def limpar_antigos(dias: int = RETENCAO_DIAS) -> int:
    with get_conn() as c:
        return c.execute("DELETE FROM auditoria WHERE ts_ms < ?", (agora_ms() - dias * 86400 * 1000,)).rowcount
