"""O que a IA precisa saber do MES, montado conforme os módulos liberados e o usuário.

Cada módulo traz três textos:
- ESCOPO: uma linha do que a IA pode tratar;
- CONCEITOS: o significado dos termos e números (OP, lote, MTBF, Cpk...);
- COMO_FAZER: onde fica cada coisa na tela, para a IA orientar ("como faço...").

E EXEMPLOS de perguntas para a página da IA. Só entra o que está liberado na licença
E que o usuário pode ver — liberou um módulo, a IA passa a conhecê-lo.
"""
from __future__ import annotations

from app.ai import mes_tools
from app.mes import moldes, pcp
from app.modulos import registro as modulos
from app.modulos.catalogo import CATALOGO

NUCLEO = None   # chave do núcleo do MES nos dicionários abaixo

ESCOPO = {
    NUCLEO: "Máquinas agora, produção, OEE, paradas e motivos, ordens de produção (OP) e previsão de término, "
            "lotes e rastreabilidade, produtos e moldes, saúde da contagem e alertas da fábrica",
    "moldes": "Moldes: ciclo projetado x real em cada injetora e em qual injetora cada molde rende mais",
    "qualidade": "Plano de inspeção e inspeções de qualidade nas OPs",
    "manutencao": "Ordens de serviço de manutenção, preventivas, MTBF e MTTR",
    "processo": "Parâmetros de processo e receitas (faixas por produto e molde)",
    "estatistica": "Controle estatístico das medidas da peça (cartas, Cp/Cpk, sinais)",
    "mao_obra": "Produção por operador (cartão RFID) e habilitação por máquina",
    "pcp": "Programação da produção (PCP): fila de OPs por máquina e datas previstas",
    "ficha_tecnica": "Ficha técnica: materiais por peça (ou por kg) e necessidade para uma quantidade",
    "estoque": "Saldos de estoque de matéria-prima e produto acabado",
    "pedidos": "Pedidos de venda, prazos, carteira e pedidos em risco",
    "mrp_compras": "MRP da matéria-prima e pedidos de compra",
    "custos": "Custo de produção padrão x real por OP e produto",
    "expedicao": "Expedição: romaneios, pendências e recall de lotes",
    "extrusao": "Extrusoras: kg pela rotação do motor (k), pesagens de calibração, histórico do k e saúde da coleta",
}

CONCEITOS = {
    NUCLEO: """- OP (ordem de produção): produto, quantidade e máquina. Situações: planejada → liberada → em produção ⇄ pausada → concluída (ou cancelada). Boas = produzidas − refugo. A quantidade está na unidade do produto: peças (inteiras) ou kg (até 3 casas, campo unidade = kg); peças e kg nunca se somam — os totais vêm separados (pecas, kg). OP de conjunto: vários moldes/máquinas fazem as peças de um mesmo produto.
- Previsão de término: pelo ritmo real da última hora; sem produção recente, pelo ciclo padrão e cavidades (teórico). "Termina depois da entrega" = vai atrasar; "entrega vencida" = a data já passou.
- OEE = Disponibilidade × Performance × Qualidade. Tempo programado = período − paradas planejadas. Disponibilidade = (programado − paradas − setup) ÷ programado. Performance = tempo teórico das peças feitas (peças ÷ cavidades × ciclo padrão) ÷ tempo rodando (máx. 100%). Qualidade = boas ÷ total. Máquina sem produção no período fica fora do consolidado; a que entrou no MES no meio do período conta a partir dali. Ao analisar, aponte o componente mais baixo (o gargalo).
- Paradas: o MES detecta pela máquina; o motivo vem do cartão RFID do motivo batido na máquina ou é apontado na tela. Classes: parada, setup (troca de molde/ajuste) e planejada (não conta na disponibilidade). "Sem motivo apontado" com % baixo de apontamento é problema de disciplina — vale destacar.
- Lote de produção: um por OP + máquina + turno + dia, código OP.AAMMDD.TURNO.MÁQUINA (ex.: OP-1001.261128.T2.INJ01), com etiqueta e QR code. A genealogia liga o lote à OP, à matéria-prima e (com Expedição) ao cliente.
- Dia fabril: começa no primeiro turno cadastrado (ex.: 06:00), não à meia-noite.
- Saúde da contagem: compara as peças contadas com os ciclos × cavidades; "subcontando" indica contador perdendo peças.""",
    "moldes": "- Moldes por injetora. " + " ".join(f"{nome}: {texto}" for nome, texto in moldes.COMO_LER),
    "qualidade": "- Qualidade: cada produto pode ter um plano de inspeção (a cada N minutos, amostra de X peças). A inspeção fica atrasada quando passa do intervalo desde a última (ou desde o início da OP). O refugo apontado na tela exige motivo.",
    "manutencao": "- Manutenção: OS (ordem de serviço) corretiva, preventiva ou melhoria, com prioridade; a corretiva aberta com a máquina parada fica ligada à parada. Falha = parada cujo motivo é um motivo de falha. MTBF = tempo operando ÷ nº de falhas (quanto maior, melhor); MTTR = tempo parado por falha ÷ nº de falhas (quanto menor, melhor). Preventiva de máquina por dias (com checklist; na extrusora também por horas de rosca ou kg extrudados, o que vencer primeiro) e de molde por batidas.",
    "processo": "- Processo e receitas: a receita (por produto e/ou molde, com revisões) define a faixa mín./máx. de cada parâmetro (temperaturas, pressões, tempo de ciclo...). Cada leitura é comparada com a faixa vigente; fora da faixa gera alerta.",
    "estatistica": "- Controle estatístico: características medidas da peça (peso, cotas) com LIE/LSE (limites de especificação). Cartas X̄-R (subgrupos) ou I-AM (individuais), limites de controle fixados POR MÁQUINA. Sinais: R1 ponto além do limite de controle; R2 7 pontos seguidos do mesmo lado da média; R3 6 pontos seguidos subindo ou descendo; R4 2 de 3 pontos além de 2 sigma. Cp/Cpk (curto prazo) e Pp/Ppk (longo prazo): ≥ 1,33 capaz; 1,00 a 1,33 atenção; < 1,00 incapaz.",
    "mao_obra": "- Produção por operador: o operador é identificado pelo cartão RFID de funcionário batido na máquina; fica no posto até a próxima batida, o fim do turno ou 12 h. Desempenho = peças feitas ÷ peças esperadas pelo ciclo padrão no tempo rodando. Alerta quando o operador não é habilitado para a máquina. Não é RH: não trata salário, ponto nem avaliação de pessoas.",
    "pcp": "- PCP: fila de OPs por máquina na ordem de prioridade; o Gantt respeita turnos e o tempo de troca de molde (setup). Na extrusora, duração = kg ÷ vazão nominal do produto, a troca é de produto ou de matriz e voltar para uma cor mais clara (tom menor, 0 claro a 9 escuro) soma a purga; 'ordenar por cor' põe a fila do claro ao escuro. Folga = horas entre o fim previsto e a entrega; negativa = atraso.",
    "ficha_tecnica": "- Ficha técnica: materiais por peça produzida (resina pelo peso da peça + galho, master, embalagem), com % de perda, e o roteiro (molde e máquina) aplicado nas OPs novas. Produto em kg (extrusão): materiais por kg produzido; a formulação em % (pct, soma em formulacao_pct) é a quantidade por kg × 100.",
    "estoque": "- Estoque: livro de movimentos por lote; a produção da OP dá baixa automática na matéria-prima e entrada no acabado. Empenhado = reservado para as OPs abertas; disponível = saldo − empenhado.",
    "pedidos": "- Pedidos de venda: o item do pedido gera a OP; situação pela produção e entregas. Em risco = a previsão do PCP termina depois do prazo prometido.",
    "mrp_compras": "- MRP: necessidade de matéria-prima das OPs e pedidos contra saldo + compras em aberto; ruptura = quando o projetado fica negativo; 'pedir até' desconta o prazo do fornecedor; sugestão arredondada no lote de compra.",
    "custos": "- Custos: padrão (ficha técnica + hora-máquina × ciclo; em kg, hora-máquina ÷ vazão nominal da extrusora) x real (matéria-prima pelo lote consumido + horas de máquina) por OP e produto; variação % positiva = custou mais que o padrão.",
    "expedicao": "- Expedição: romaneio por cliente com os lotes de produção (FIFO), conferência da separação e saída da carga (dá a entrega no pedido e a baixa no estoque). Recall: de um lote de MP, lote de produção ou OP até os clientes que receberam.",
    "extrusao": "- Extrusão: a produção sai em kg pela rotação do motor: kg = k × rotações ÷ 60, com k = vazão específica (kg/h por rpm do motor) por extrusora e produto (sem produto = o padrão da extrusora). Abaixo da rotação mínima por mais que o tempo de parada, é parada; rosca em vazio (girando com a corrente do motor abaixo da carga mínima, ex.: purga) também não conta kg e vira parada; lacuna de leitura (mais de 90 s) não soma kg. Pesagem: pesa-se o que saiu num intervalo (rolo ou amostra cronometrada); o MES mede as rotações do intervalo e calcula o k medido = kg pesado × 60 ÷ rotações; diferença = pesado ÷ estimado − 1. A pesagem não muda o k sozinha: quem tem a permissão Extrusão aplica (vale dali em diante; na OP em andamento, pode refazer o kg desde o início dela). Com menos de 95% do intervalo com leitura de rpm, o k medido é pouco confiável. k medido caindo 5% ou mais em 7+ dias com a mesma receita costuma ser desgaste de rosca e cilindro ou tela (filtro) entupindo — vale abrir OS de inspeção.",
}

COMO_FAZER = {
    NUCLEO: """- Menu Fábrica: abas Visão geral, Produção, Paradas, OEE, Ordens, Rastreabilidade e Saúde da contagem (mais as abas dos módulos liberados).
- Apontar motivo de parada: Fábrica → Paradas, no campo "apontar…" da linha (permissão Apontar) — ou bater o cartão do motivo na máquina.
- Criar (Nova OP), completar, liberar, editar, cancelar e reabrir OP: {onde_planejar} (permissão Planejar OP). Iniciar, pausar e concluir: Fábrica → Ordens, na própria OP (permissão Executar OP), ou pelo cartão da OP na máquina.
- OP "sem cadastro": nasceu quando o cartão dela passou na máquina (gravar o cartão, em Configurações → Cartões RFID, não cria a OP). O produto e a quantidade entram no botão completar, ao lado do aviso "sem cadastro", em {onde_planejar}; o que a máquina já produziu continua na OP.
- Apontar refugo: Fábrica → Ordens, abra a OP → Refugo, com o motivo (permissão Apontar).
- Etiqueta do lote: Fábrica → Rastreabilidade, abra o lote → etiqueta em PDF com QR code.
- Cadastros (produtos, moldes, matérias-primas, turnos, códigos de parada, funcionários, cartões): menu Configurações. Funcionários e códigos de parada também entram por arquivo CSV ou lista colada: Importar lista, na aba de cada um (permissão Legenda).
- O que está em cada máquina agora (OP, operador, produção, ciclo e parada), também nas que estão fora do MES: menu Ao vivo, onde fica o endereço da TV da fábrica.
- PDF do OEE e das paradas, com o período e a máquina: menus OEE e Paradas, botão Baixar PDF (permissão Relatórios).
- Relatórios em PDF/CSV das variáveis: menu Relatórios.""",
    "moldes": "- Moldes: menu Moldes (ciclo projetado x real por injetora, em qual rende mais, ciclo ao longo do tempo, PDF e "
              "CSV). O ciclo padrão do molde: Configurações → Moldes (permissão Cadastros). O molde de uma OP: {onde_planejar}, "
              "em completar ou editar; o que ela já produziu entra junto.",
    "qualidade": "- Inspeção: Fábrica → Ordens, abra a OP em produção → Registrar inspeção (permissão Inspecionar). Plano de inspeção do produto: Configurações → Produtos.",
    "manutencao": "- Manutenção: Fábrica → Manutenção. Abrir OS (permissão Apontar ou Manutenção); atender, concluir, planos de preventiva e motivos de falha (permissão Manutenção). Preventiva de molde: menu Moldes.",
    "processo": "- Processo: Fábrica → Processo (situação agora, relatório, CSV). Parâmetros e receitas: na mesma aba (permissão Processo e receitas).",
    "estatistica": "- Controle estatístico: Fábrica → Controle estatístico (cartas, capacidade, CSV). Medidas: na grade da inspeção da OP ou em medição avulsa. Características e fixar limites por máquina: permissão Controle estatístico.",
    "mao_obra": "- Operadores: Fábrica → Operadores (permissão Produção por operador), com a habilitação por máquina e CSV.",
    "pcp": "- PCP: menu PCP — arraste as OPs entre as filas das máquinas; o Gantt mostra início, fim, trocas de molde e atrasos (permissão Planejar OP).",
    "ficha_tecnica": "- Ficha técnica: menu Gestão → Fichas técnicas.",
    "estoque": "- Estoque: menu Gestão → Estoque (saldos, entrada, saída, inventário) e Movimentações (permissão Estoque para lançar).",
    "pedidos": "- Pedidos: menu Gestão → Pedidos (novo pedido, gerar OP do item, registrar entrega; permissão Pedidos).",
    "mrp_compras": "- Compras: menu Gestão → Compras (MRP, gerar pedido de compra pela sugestão, receber; permissão Compras).",
    "custos": "- Custos: menu Gestão → Custos (permissão Custos), com custo da matéria-prima e da hora-máquina.",
    "expedicao": "- Expedição: menu Gestão → Expedição (romaneio, conferência, saída, PDF do romaneio e etiquetas de volume; permissão Expedição).",
    "extrusao": "- Extrusão: Fábrica → Extrusão (extrusoras agora, gráfico, pesagens, histórico do k, saúde da coleta). Pesagem (permissão Apontar): na linha da extrusora, 'começar amostra' → 'terminar' → 'informar o peso', ou 'rolo já pesado' com o horário dos dois cortes; também pela ação 'pesagem' da OP. Aplicar o k medido: 'aplicar' na pesagem (permissão Extrusão). Tipo da máquina, rotação mínima, carga mínima e vazões: Configurações → Extrusoras. Motivos de parada típicos da extrusão: Configurações → Códigos de parada → Sugestões para extrusão.",
}

EXEMPLOS = {
    NUCLEO: ["Como está a fábrica agora?", "Qual o OEE de hoje por máquina e onde está o gargalo?",
             "Quais os principais motivos de parada nos últimos 7 dias?", "Quais OPs vão atrasar?",
             "O que precisa da minha atenção agora?"],
    "moldes": ["Em qual injetora cada molde rende mais?"],
    "qualidade": ["Tem inspeção atrasada?"],
    "manutencao": ["Qual o MTBF e o MTTR das máquinas no mês?", "Quais OS de manutenção estão abertas?"],
    "processo": ["Algum parâmetro de processo está fora da faixa?"],
    "estatistica": ["Como está o Cpk das características esta semana?"],
    "mao_obra": ["Qual o desempenho dos operadores hoje?"],
    "pcp": ["Como está a programação da inj01?"],
    "estoque": ["Quais materiais estão abaixo do mínimo?"],
    "pedidos": ["Quais pedidos estão em risco de atraso?"],
    "mrp_compras": ["O que preciso comprar já?"],
    "custos": ["Quais OPs custaram mais que o padrão?"],
    "expedicao": ["O que está pronto para expedir?"],
    "extrusao": ["As pesagens da extrusão batem com o kg contado?", "O k das extrusoras está caindo?"],
}

EXEMPLOS_IOT = ["Liste as injetoras do grupo injetoras", "Resumo do ciclo da inj01 nas últimas 24h",
                "Calcule o OEE da inj01 hoje, ciclo ideal 45s, sem refugo",
                "Compare o ciclo médio das inj01 e inj02 nesta semana", "Gere PDF do ciclo da inj01 ontem"]


def situacao_modulos(user) -> dict[str, list[str]]:
    """Separa os módulos para a IA saber responder 'por que não sei disso'."""
    disp = {f.modulo for f in mes_tools.ferramentas_para(user)}
    com_ferramenta = {f.modulo for f in mes_tools.FERRAMENTAS.values() if f.modulo}
    out = {"disponiveis": [], "sem_permissao": [], "nao_liberados": []}
    for m in CATALOGO:
        if not m.disponivel:
            continue
        if not modulos.liberado(m.id):
            out["nao_liberados"].append(m.nome)
        elif m.id in disp or m.id not in com_ferramenta:
            out["disponiveis"].append(m.nome)
        else:
            out["sem_permissao"].append(m.nome)
    return out


def _chaves(user) -> list:
    """Núcleo + módulos com ao menos uma ferramenta disponível para o usuário (na ordem do catálogo)."""
    disp = {f.modulo for f in mes_tools.ferramentas_para(user)}
    return [NUCLEO] + [m.id for m in CATALOGO if m.id in disp]


def instrucoes(user) -> str:
    """Bloco do MES para as instruções da IA (vazio se o MES não está ativo)."""
    if not mes_tools.mes_ativo():
        return ""
    chaves = _chaves(user)
    sit = situacao_modulos(user)
    linhas = [
        "═══════════════════════════════════════════════════════",
        "DADOS DO MES (fonte principal)",
        "═══════════════════════════════════════════════════════",
        "O MES está ativo nesta fábrica. Para máquinas, produção, OEE, paradas, OPs, lotes e os módulos, use "
        "SEMPRE as ferramentas do MES (mes_* e as dos módulos): são os mesmos números das telas do sistema.",
        "Período padrão: hoje (dia fabril). 'Esta semana' = 7d; 'este mês' = 30d ou inicio/fim; 'agora' = "
        "ferramentas de situação atual.",
        "As ferramentas da plataforma IoT (list_devices, summarize_variable, compare_devices...) servem só para "
        "variáveis brutas que o MES não guarda. Não calcule OEE nem paradas pela plataforma IoT.",
        "",
        "MÓDULOS NESTA INSTALAÇÃO",
        "- Disponíveis para este usuário: " + (", ".join(sit["disponiveis"]) or "só o núcleo do MES"),
    ]
    if sit["sem_permissao"]:
        linhas.append("- Liberados, mas este usuário não tem permissão: " + ", ".join(sit["sem_permissao"])
                      + ". Pergunta sobre eles É assunto da fábrica (não use a frase de recusa de fora do "
                        "escopo): responda só \"Essa informação é do módulo <nome>, que o seu usuário não tem "
                        "permissão para ver. Peça acesso ao gestor.\" Não dê números deles.")
    if sit["nao_liberados"]:
        linhas.append("- Não liberados na licença: " + ", ".join(sit["nao_liberados"])
                      + ". Pergunta sobre eles É assunto da fábrica (não use a frase de recusa de fora do "
                        "escopo): responda que o módulo <nome> não está contratado nesta instalação e que a "
                        "JKControl pode liberá-lo. Não invente dados deles.")
    linhas += ["", "CONCEITOS"] + [CONCEITOS[k] for k in chaves if k in CONCEITOS]
    linhas += ["", "ONDE FICA / COMO FAZER (a IA só consulta; quem altera é a pessoa, na tela)"]
    linhas += [COMO_FAZER[k].replace("{onde_planejar}", pcp.onde_planejar()) for k in chaves if k in COMO_FAZER]
    return "\n".join(linhas)


def escopo(user) -> list[str]:
    if not mes_tools.mes_ativo():
        return []
    return [ESCOPO[k] for k in _chaves(user) if k in ESCOPO]


def exemplos(user) -> list[str]:
    """Perguntas de exemplo para a página da IA, conforme o que o usuário tem."""
    if not mes_tools.mes_ativo():
        return EXEMPLOS_IOT
    out: list[str] = []
    for k in _chaves(user):
        out += EXEMPLOS.get(k, [])
    return out[:9]
