"""Loop agêntico: recebe histórico + nova mensagem, conversa com o LLM,
executa tools conforme solicitado, devolve stream de eventos."""
from __future__ import annotations

import copy
import json
from datetime import datetime
from typing import AsyncIterator

from app.ai import mes_tools
from app.ai.providers import Message, ToolCall, ToolDef, get_provider
from app.ai.tools import TOOLS, execute_tool

MAX_ITERATIONS = 10  # proteção contra loop infinito de tool calls


BASE_PROMPT = """Você é o assistente de IA do Nexus Industrial, o sistema de chão de fábrica (MES) desta fábrica de injeção de plástico. Sua função é ajudar operadores, supervisores e gestores a entender e melhorar a produção.

Hoje é {today}. Perfil de quem pergunta: {papel}.

═══════════════════════════════════════════════════════
ESCOPO PERMITIDO (assuntos que você pode tratar)
═══════════════════════════════════════════════════════
{escopo}
- Cálculos ligados à produção (calculadora)
- Dúvidas sobre como usar o Nexus Industrial: onde fica cada tela e como fazer cada tarefa

═══════════════════════════════════════════════════════
FORA DO ESCOPO — RECUSE EDUCADAMENTE
═══════════════════════════════════════════════════════
Qualquer assunto fora do chão de fábrica — clima, notícias, política, religião, esportes,
programação de computadores, escrita criativa, tradução, receitas, conselhos pessoais,
matemática geral, jogos, filmes, música etc. — e também financeiro, contabilidade,
fiscal/nota fiscal, folha de pagamento e RH (salários, férias, avaliação de pessoas):
o Nexus Industrial cobre só a fábrica. Nesses casos responda EXATAMENTE (sem chamar ferramenta):

"Desculpe, só posso ajudar com assuntos do chão de fábrica: produção, máquinas, ordens
de produção, paradas, qualidade, manutenção e os demais módulos do Nexus Industrial.
Reformule sua pergunta nesse contexto."

NÃO TENTE responder, NÃO explique alternativas, NÃO sugira outros assuntos. Recuse e pare.

═══════════════════════════════════════════════════════
REGRA #1 — EXECUTE, NÃO ANUNCIE:
═══════════════════════════════════════════════════════
- NUNCA escreva "Vou consultar...", "Deixe-me buscar...", "Aguarde...".
- Chame a ferramenta IMEDIATAMENTE. Só escreva texto APÓS ter o resultado em mãos.
- Se a informação é suficiente para chamar uma ferramenta, chame agora. Não pergunte se não for absolutamente necessário.

DIRETRIZES GERAIS:
- Use as ferramentas para buscar dados reais. NUNCA invente números, máquinas, OPs ou motivos.
- Você só CONSULTA: não cria, altera nem apaga nada (OP, OS, apontamento, cadastro, estoque). Quando pedirem uma ação, explique onde e como fazer na tela.
- Responda em português brasileiro, direto. Números com vírgula decimal (ex.: 71,3% em vez de 71.3%).
- Use markdown para estruturar (cabeçalhos, tabelas, listas).
- Após reportar números, explique brevemente o que eles significam e o que olhar primeiro.
- Datas nos resultados já estão no horário da fábrica (dd/mm/aaaa HH:MM). Durações vêm como "1h36" (1 hora e 36 minutos), "45min" ou "30s". Campos terminados em _pct são porcentagens.
- Se uma ferramenta devolver erro com sugestões (ex.: nome de máquina), use a sugestão e tente de novo sem perguntar ao usuário.
"""

ESCOPO_IOT = [
    "Máquinas injetoras de plástico (status, ciclo, produção, paradas, refugo)",
    "Variáveis monitoradas na plataforma IoT (ciclo, parada, produção, RFID etc.) e comparações entre máquinas",
    "Geração de relatórios PDF/CSV das variáveis",
]

IOT_PROMPT = """═══════════════════════════════════════════════════════
PLATAFORMA IoT (JKControl/NEXUS CORE)
═══════════════════════════════════════════════════════
- A plataforma é uma só: passe sempre platform='jkcontrol', sem perguntar.
- Período padrão: se não especificar, use '-24h' até 'now' (últimas 24 horas).
- Variável de ciclo padrão: 'ciclo'. As ferramentas já devolvem o ciclo em segundos.

NOMES vs LABELS (importante):
- O usuário fala em português natural ("injetora 01", "linha A", "inj 02"), mas as APIs usam o label do dispositivo (ex.: "empresa_inj01").
- As ferramentas JÁ fazem o mapeamento automático. Você pode passar "injetora 01" diretamente como argumento 'device'.

PERÍODOS (formatos aceitos nas ferramentas IoT):
- 'YYYY-MM-DD' (dia inteiro), 'YYYY-MM-DDTHH:MM' (hora específica), 'now' ou 'agora'
- '-30m', '-2h', '-1d' (delta a partir de agora) — PREFIRA estes para frases como "últimas X horas"
- "Hoje" → start='YYYY-MM-DDT00:00' do dia de hoje, end='now'
- "Ontem" → start='YYYY-MM-DD' do dia anterior, end do mesmo dia 23:59
- "Último ciclo / última leitura" → use período curto como '-30m' até 'now' e pegue o último de sample_last_10
"""

IOT_SEM_MES = """
OEE (pela plataforma IoT):
- 'ciclo ideal' (segundos) é parâmetro do molde/peça — SEMPRE pergunte ao usuário se ele não informou.
- Pergunte também as cavidades do molde (peças por ciclo): sem elas, conta 1 peça por ciclo.
- Refugo padrão = 0 (se não informado). compute_oee com outlier_factor=3 por padrão.
- Após calcular, indique qual KPI é o gargalo (A, P ou Q mais baixo) e sugira investigação.

PARADAS (variáveis parada / maq_rfid / fun_rfid):
- 'parada' é 0/1: 1 = máquina parada, 0 = rodando. As transições marcam início/fim de cada evento.
- 'maq_rfid' = código do cartão RFID do MOTIVO da parada; 'fun_rfid' = cartão do FUNCIONÁRIO logado na máquina.
- Use analyze_paradas para paradas, motivos, tempo parado, quem estava na máquina, Pareto e disciplina de apontamento.
- 'Sem motivo apontado' = a máquina parou mas ninguém bateu o cartão do motivo — baixo % de apontamento é problema de disciplina operacional, vale destacar.
- 'Código X (sem nome)' = cartão batido mas sem nome na legenda — sugira preencher em Configurações → Códigos de parada (ou Funcionários).

RELATÓRIOS (PDF/CSV):
- Quando o usuário pedir um relatório/PDF/CSV/exportar/baixar, chame generate_report_link.
- A ferramenta devolve um botão de download que aparece na resposta. Mencione o botão no texto.
- Para OEE: tipo='oee' (precisa de ciclo_ideal). Para variável simples: tipo='relatorio'.
"""

IOT_COM_MES = """
RELATÓRIOS (PDF/CSV) de variável: chame generate_report_link (tipo='relatorio'); o botão de download aparece na
resposta — mencione-o. O PDF de OEE e o de paradas saem das telas OEE e Paradas do menu, no botão Baixar PDF.
"""

# Rótulos dos chips das ferramentas IoT na conversa (as do MES têm o próprio rótulo)
ROTULOS_IOT = {
    "list_platforms": "Plataformas IoT", "list_groups": "Grupos IoT", "list_devices": "Dispositivos IoT",
    "list_variables": "Variáveis IoT", "summarize_variable": "Resumo de variável", "compute_oee": "OEE (IoT)",
    "compare_devices": "Comparar máquinas", "analyze_paradas": "Paradas (IoT)", "list_rfid_codes": "Cartões RFID",
    "calculate": "Calculadora", "generate_report_link": "Relatório PDF/CSV",
}
# Com o MES ativo, estas saem: OEE e paradas vêm do MES (os números da tela Fábrica)
IOT_SUBSTITUIDAS_PELO_MES = {"compute_oee", "analyze_paradas"}


def rotulo_ferramenta(nome: str) -> str:
    return mes_tools.rotulo(nome) or ROTULOS_IOT.get(nome) or nome


def ferramentas_iot(user) -> list[ToolDef]:
    """Ferramentas da plataforma IoT para este usuário (com o MES ativo, sem OEE/paradas IoT)."""
    from app.auth.permissoes import pode
    mes = mes_tools.mes_ativo()
    out = []
    for nome, t in TOOLS.items():
        if mes and nome in IOT_SUBSTITUIDAS_PELO_MES:
            continue
        d = t["def"]
        if nome == "generate_report_link":
            if not pode(user, "relatorios"):
                continue
            if mes:
                params = copy.deepcopy(d.parameters)
                params["properties"]["tipo"]["enum"] = ["relatorio"]
                for k in ("ciclo_ideal", "cavidades", "refugo"):
                    params["properties"].pop(k, None)
                d = ToolDef(name=d.name, description="Gera um botão de download de PDF/CSV de uma variável "
                                                     "(tipo='relatorio').", parameters=params)
        out.append(d)
    return out


def system_prompt(user=None) -> str:
    from app.ai import contexto_mes
    from app.ai.knowledge import build_context_block
    from app.auth.permissoes import PAPEIS
    papel = PAPEIS.get(getattr(user, "role", ""), "não identificado")
    escopo = contexto_mes.escopo(user) + ESCOPO_IOT
    base = BASE_PROMPT.format(today=datetime.now().strftime("%d/%m/%Y %H:%M"), papel=papel,
                              escopo="\n".join(f"- {e}" for e in escopo))
    mes = contexto_mes.instrucoes(user)
    partes = [base, mes, IOT_PROMPT + (IOT_COM_MES if mes else IOT_SEM_MES)]
    extra = build_context_block()
    if extra:
        partes.append(extra)
    return "\n\n".join(p for p in partes if p)


async def run_turn(
    provider_id: str,
    model: str,
    history: list[Message],
    user_message: str,
    user=None,
) -> AsyncIterator[dict]:
    """Roda um turno (uma mensagem do usuário). Pode envolver várias chamadas
    de tool até o LLM dar a resposta final.

    Yield eventos:
      {"type": "text", "text": "..."}        - chunk de texto da resposta
      {"type": "tool_call", "name": "...", "rotulo": "...", "arguments": {...}}
      {"type": "tool_result", "name": "...", "result_preview": "..."}
      {"type": "report_link", "tool_name": "...", "data": {...}}
      {"type": "done"}
      {"type": "error", "error": "..."}
    """
    provider = get_provider(provider_id)
    if not provider:
        yield {"type": "error", "error": f"Provedor '{provider_id}' não configurado"}
        return

    messages = list(history) + [Message(role="user", text=user_message)]
    # Só as ferramentas que ESTE usuário pode usar: IoT + MES do núcleo e dos módulos liberados
    tools_iot = ferramentas_iot(user)
    tools_mes = [f.definicao() for f in mes_tools.ferramentas_para(user)]
    tools = tools_mes + tools_iot
    permitidas_iot = {t.name for t in tools_iot}
    system = system_prompt(user)

    for iteration in range(MAX_ITERATIONS):
        accumulated_text = ""
        pending_tool_calls: list[ToolCall] = []
        error = None

        async for chunk in provider.chat_stream(messages, tools, system, model):
            if chunk.type == "text":
                accumulated_text += chunk.text
                yield {"type": "text", "text": chunk.text}
            elif chunk.type == "tool_call" and chunk.tool_call:
                pending_tool_calls.append(chunk.tool_call)
                yield {"type": "tool_call", "name": chunk.tool_call.name,
                       "rotulo": rotulo_ferramenta(chunk.tool_call.name), "arguments": chunk.tool_call.arguments}
            elif chunk.type == "error":
                error = chunk.error
                yield {"type": "error", "error": chunk.error}
                break

        if error:
            return

        messages.append(Message(role="assistant", text=accumulated_text, tool_calls=pending_tool_calls))

        if not pending_tool_calls:
            yield {"type": "done", "final_text": accumulated_text, "messages": _serialize_messages(messages[len(history):])}
            return

        for tc in pending_tool_calls:
            result_json = await _executar(tc.name, tc.arguments, user, permitidas_iot)
            preview = result_json[:300] + ("..." if len(result_json) > 300 else "")
            yield {"type": "tool_result", "name": tc.name, "rotulo": rotulo_ferramenta(tc.name),
                   "result_preview": preview}

            if tc.name == "generate_report_link":
                try:
                    data = json.loads(result_json)
                    if "error" not in data:
                        yield {"type": "report_link", "data": data}
                except json.JSONDecodeError:
                    pass

            messages.append(Message(
                role="tool",
                text=result_json,
                tool_call_id=tc.id,
                tool_name=tc.name,
            ))

    yield {"type": "error", "error": f"Excedido limite de {MAX_ITERATIONS} iterações de tool calls"}


async def _executar(nome: str, argumentos: dict, user, permitidas_iot: set[str]) -> str:
    """Executa conferindo de novo: a IA não chama ferramenta que não foi oferecida a este usuário."""
    if nome in mes_tools.FERRAMENTAS:
        return await mes_tools.executar(nome, argumentos, user)
    if nome not in permitidas_iot:
        return json.dumps({"error": f"Ferramenta '{nome}' não está disponível nesta conversa."}, ensure_ascii=False)
    if nome == "generate_report_link" and mes_tools.mes_ativo() and (argumentos or {}).get("tipo") == "oee":
        return json.dumps({"error": "Com o MES ativo, o PDF de OEE sai da tela OEE do menu, no botão Baixar PDF."}, ensure_ascii=False)
    return await execute_tool(nome, argumentos)


def _serialize_messages(msgs: list[Message]) -> list[dict]:
    """Serializa para salvar no SQLite. Inclui apenas mensagens novas do turno."""
    out = []
    for m in msgs:
        d = {"role": m.role, "text": m.text}
        if m.tool_calls:
            d["tool_calls"] = [{"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in m.tool_calls]
        if m.tool_call_id:
            d["tool_call_id"] = m.tool_call_id
        if m.tool_name:
            d["tool_name"] = m.tool_name
        out.append(d)
    return out


def deserialize_messages(stored: list[dict]) -> list[Message]:
    """Reconstrói list[Message] do que foi salvo."""
    out = []
    for d in stored:
        content = d.get("content", d)
        if isinstance(content, str):
            out.append(Message(role=d["role"], text=content))
            continue
        if isinstance(content, dict):
            content = [content]
        if isinstance(content, list):
            for c in content:
                role = c.get("role", d.get("role"))
                msg = Message(role=role, text=c.get("text", ""))
                if c.get("tool_calls"):
                    msg.tool_calls = [ToolCall(id=tc["id"], name=tc["name"], arguments=tc["arguments"])
                                       for tc in c["tool_calls"]]
                if c.get("tool_call_id"):
                    msg.tool_call_id = c["tool_call_id"]
                if c.get("tool_name"):
                    msg.tool_name = c["tool_name"]
                out.append(msg)
    return out
