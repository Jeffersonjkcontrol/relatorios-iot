"""Catálogo de módulos do produto.

O núcleo MES (coleta, OPs, OEE, paradas, TV, rastreabilidade básica, usuários e
auditoria) é sempre ligado e NÃO aparece aqui. Aqui ficam só os módulos que a
licença libera.

Escopo é só o setor fabril: nada de financeiro, fiscal/NF-e, contabilidade ou RH.

`disponivel=False` = módulo do plano ainda não construído. Aparece na página de
licença como "em breve" e nunca é liberado, mesmo que uma licença o cite.
"""
from __future__ import annotations

from dataclasses import dataclass

PROPRIO = "proprio"        # a fábrica não tem ERP: o app é o dono dos dados
INTEGRADO = "integrado"    # o ERP do cliente é o dono; o app recebe e devolve


@dataclass(frozen=True)
class Modulo:
    id: str
    nome: str
    descricao: str
    grupo: str                          # "mes" | "fabril"
    depende: tuple[str, ...] = ()
    modos: tuple[str, ...] = (PROPRIO,)
    disponivel: bool = False
    menu: tuple[tuple[str, str], ...] = ()   # (rótulo, endereço) no menu do topo
    perms: tuple[str, ...] = ()              # o item do menu só aparece para quem tem uma destas


GRUPOS = {"mes": "MES avançado", "fabril": "Gestão fabril (para fábricas sem ERP)"}

CATALOGO: tuple[Modulo, ...] = (
    # ---- MES avançado
    Modulo("moldes", "Moldes", "O ciclo projetado contra o ciclo real de cada molde em cada injetora, com paradas, refugo e "
           "peças boas por hora, e em qual injetora ele rende mais.", "mes", disponivel=True, menu=(("Moldes", "/moldes"),)),
    Modulo("qualidade", "Qualidade", "Plano de inspeção por produto, inspeção por amostragem na OP e alerta de "
           "inspeção atrasada. Em breve: não-conformidades e bloqueio de lote.", "mes", disponivel=True),
    Modulo("manutencao", "Manutenção", "Ordens de serviço de máquinas e moldes (corretiva, preventiva, "
           "melhoria) ligadas à parada; planos de preventiva por máquina (a cada N dias, com checklist) e de "
           "molde (por batidas); MTBF, MTTR e tempo parado por falha a partir das paradas com motivo.", "mes",
           disponivel=True),
    Modulo("pcp", "PCP / Programação", "Sequência de OPs por máquina (arrastar e soltar), Gantt que respeita "
           "os turnos e a troca de molde, carga das máquinas e atraso previsto contra o prazo. As OPs se criam e "
           "se editam nele; sem o PCP, em Fábrica → Ordens.", "mes",
           disponivel=True, menu=(("PCP", "/pcp"),), perms=("op_planejar",)),
    Modulo("mao_obra", "Produção por operador", "Quem esteve em cada máquina (cartão RFID), com peças, refugo, "
           "paradas e desempenho por operador, máquina e dia; habilitação do operador por máquina com alerta. "
           "Só produção: não é ponto nem folha.", "mes", disponivel=True, perms=("operadores",)),
    Modulo("processo", "Processo e receitas", "Receita por produto e/ou molde com a faixa de cada parâmetro "
           "(ciclo, temperaturas, pressões...), com revisões; leitura automática pela máquina ou lançada à mão, "
           "alerta e webhook quando sai da faixa.", "mes", disponivel=True),
    Modulo("estatistica", "Controle estatístico", "Características medidas da peça (peso, cotas) com a "
           "especificação; medidas lançadas na inspeção da OP; cartas de média e amplitude ou de valores "
           "individuais, sinais de fora de controle com alerta e webhook, e capacidade (Cp, Cpk, Pp, Ppk).",
           "mes", depende=("qualidade",), disponivel=True),
    Modulo("extrusao", "Extrusão", "Extrusoras no MES: produção em kg pela rotação do motor (rpm do inversor "
           "ou totalizador de rotações) × vazão específica do produto; paradas e status pela rotação, OEE pela "
           "vazão nominal, previsão, PCP e custos pela vazão, ficha técnica por kg com a formulação em % e OP do "
           "cartão em kg. A coleta continua mesmo com a licença vencida.", "mes",
           disponivel=True, perms=("extrusao",)),
    Modulo("energia", "Energia", "kWh por máquina, por peça e por OP (requer medidor).", "mes"),
    # ---- Gestão fabril
    Modulo("cadastros_mestres", "Cadastros mestres", "Clientes e fornecedores, ligados a produtos, "
           "matérias-primas e lotes recebidos.", "fabril", modos=(PROPRIO, INTEGRADO), disponivel=True,
           menu=(("Gestão", "/gestao"),), perms=("cadastros", "estoque", "op_planejar", "pedidos", "compras", "custos", "expedicao")),
    Modulo("ficha_tecnica", "Ficha técnica", "Lista de materiais por peça (com galho e perda) — ou por kg, com "
           "a formulação em %, no produto em kg — e roteiro: molde e máquina preferida, que a OP nova já traz.",
           "fabril", depende=("cadastros_mestres",),
           modos=(PROPRIO, INTEGRADO), disponivel=True),
    Modulo("estoque", "Estoque", "Matéria-prima e acabado por lote; baixa automática pela produção da OP; "
           "entrada, saída, inventário, mínimo e empenho das OPs abertas.", "fabril", depende=("ficha_tecnica",),
           modos=(PROPRIO, INTEGRADO), disponivel=True),
    Modulo("pedidos", "Pedidos de venda", "Pedido do cliente gera a OP; prazo prometido x previsão do PCP, "
           "carteira por produto e entregas (com baixa no estoque).", "fabril", depende=("cadastros_mestres",),
           modos=(PROPRIO, INTEGRADO), disponivel=True),
    Modulo("mrp_compras", "MRP e compras", "Necessidade de matéria-prima pelas OPs e pedidos, data de ruptura, "
           "sugestão e pedido de compra, recebimento que já cria o lote.",
           "fabril", depende=("estoque",), modos=(PROPRIO, INTEGRADO), disponivel=True),
    Modulo("custos", "Custos de produção", "Custo-padrão x real por OP (matéria-prima pelo lote consumido, "
           "hora-máquina, refugo) e por produto.", "fabril", depende=("ficha_tecnica",), disponivel=True),
    Modulo("expedicao", "Expedição", "Romaneio de carga com os lotes de produção, conferência da separação, "
           "etiqueta de volume, saída com baixa no estoque e rastreio lote → cliente; dados para o emissor de nota.",
           "fabril", depende=("estoque", "pedidos"), modos=(PROPRIO, INTEGRADO), disponivel=True),
)

POR_ID: dict[str, Modulo] = {m.id: m for m in CATALOGO}
