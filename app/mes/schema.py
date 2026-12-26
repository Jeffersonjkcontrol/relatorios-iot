"""Schema do banco do MES, em migrações numeradas.

REGRA: nunca edite uma migração já publicada — acrescente uma nova ao fim da
lista. Cada item roda uma única vez, em ordem, controlado por PRAGMA user_version.

Convenções:
- Instantes em epoch **milissegundos** (colunas *_ms), sempre UTC.
- 'dia' é o dia fabril (YYYY-MM-DD no fuso da fábrica), definido pelos turnos.
- Totais desnormalizados (ordens.qtd_*, lotes.pecas...) são sempre RECALCULADOS
  a partir das tabelas de fatos (contagens/refugos), nunca incrementados.
- Códigos (produto, molde, OP, máquina...) são únicos SEM diferenciar maiúsculas:
  "P-1" e "p-1" são o mesmo item, como em qualquer ERP.
"""

V1 = """
-- ------------------------------------------------------------------ config
CREATE TABLE config (
    chave TEXT PRIMARY KEY,
    valor TEXT NOT NULL,
    atualizado_ms INTEGER NOT NULL
);

-- --------------------------------------------------------------- cadastros
CREATE TABLE maquinas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plataforma TEXT NOT NULL,                 -- 'ubidots' | 'jkcontrol'
    codigo TEXT NOT NULL COLLATE NOCASE,      -- label do dispositivo na plataforma (inj82)
    nome TEXT NOT NULL,
    setor TEXT NOT NULL DEFAULT '',
    ativo INTEGER NOT NULL DEFAULT 1,         -- 1 = coletar dados desta máquina
    fonte_contagem TEXT NOT NULL DEFAULT 'contador'
        CHECK (fonte_contagem IN ('contador', 'ciclo')),
    ciclos_por_leitura REAL NOT NULL DEFAULT 1,   -- só no modo 'ciclo'
    cavidades_padrao INTEGER NOT NULL DEFAULT 1,
    observacao TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL,
    UNIQUE (plataforma, codigo)
);

CREATE TABLE produtos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    descricao TEXT NOT NULL,
    unidade TEXT NOT NULL DEFAULT 'PC',
    peso_g REAL,                              -- peso da peça (g): consumo teórico de MP
    cliente TEXT NOT NULL DEFAULT '',
    ativo INTEGER NOT NULL DEFAULT 1,
    origem TEXT NOT NULL DEFAULT 'manual',    -- manual | erp | csv | auto
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL
);

CREATE TABLE moldes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    descricao TEXT NOT NULL,
    cavidades INTEGER NOT NULL DEFAULT 1,
    ciclo_padrao_s REAL,
    produto_id INTEGER REFERENCES produtos(id) ON DELETE SET NULL,
    manut_intervalo_ciclos INTEGER,           -- preventiva a cada N batidas
    ciclos_acumulados INTEGER NOT NULL DEFAULT 0,
    ciclos_ultima_manut INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    origem TEXT NOT NULL DEFAULT 'manual',    -- manual | auto (detectado nos ciclos) | erp
    ctx_raw TEXT NOT NULL DEFAULT '',         -- última string de contexto vista
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL
);

CREATE TABLE materias_primas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    descricao TEXT NOT NULL,
    unidade TEXT NOT NULL DEFAULT 'KG',
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_ms INTEGER NOT NULL
);

CREATE TABLE lotes_mp (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mp_id INTEGER NOT NULL REFERENCES materias_primas(id),
    codigo TEXT NOT NULL COLLATE NOCASE,      -- lote do fornecedor / interno
    fornecedor TEXT NOT NULL DEFAULT '',
    quantidade REAL,
    recebido_ms INTEGER,
    observacao TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL,
    UNIQUE (mp_id, codigo)
);

CREATE TABLE turnos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sigla TEXT NOT NULL UNIQUE COLLATE NOCASE, -- T1, T2, T3 (entra no código do lote)
    nome TEXT NOT NULL,
    inicio TEXT NOT NULL,                     -- 'HH:MM'
    fim TEXT NOT NULL,                        -- 'HH:MM' (pode cruzar a meia-noite)
    dias TEXT NOT NULL DEFAULT '0123456',     -- dias em que o turno COMEÇA (0 = segunda)
    ativo INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE motivos_refugo (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    descricao TEXT NOT NULL,
    ativo INTEGER NOT NULL DEFAULT 1
);

-- ------------------------------------------------------- ordens de produção
CREATE TABLE ordens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero TEXT NOT NULL UNIQUE COLLATE NOCASE,
    produto_id INTEGER REFERENCES produtos(id),      -- NULL: OP vista no cartão, ainda sem cadastro
    molde_id INTEGER REFERENCES moldes(id),
    maquina_id INTEGER REFERENCES maquinas(id),      -- máquina planejada
    quantidade INTEGER NOT NULL DEFAULT 0 CHECK (quantidade >= 0),   -- 0 = não informada
    cavidades INTEGER,                               -- cavidades ativas (sobrepõe o molde)
    ciclo_padrao_s REAL,                             -- sobrepõe o molde
    status TEXT NOT NULL DEFAULT 'planejada'
        CHECK (status IN ('planejada','liberada','em_producao','pausada','concluida','cancelada')),
    prioridade INTEGER NOT NULL DEFAULT 0,           -- posição na fila (menor = antes)
    data_inicio_prev TEXT,                           -- YYYY-MM-DD
    data_fim_prev TEXT,
    cliente TEXT NOT NULL DEFAULT '',
    pedido TEXT NOT NULL DEFAULT '',
    observacao TEXT NOT NULL DEFAULT '',
    origem TEXT NOT NULL DEFAULT 'manual',           -- manual | erp | csv | chao (cartão de OP)
    ref_externa TEXT NOT NULL DEFAULT '',
    liberada_ms INTEGER,                             -- quando o PCP liberou para o chão de fábrica
    iniciada_ms INTEGER,
    concluida_ms INTEGER,
    qtd_produzida INTEGER NOT NULL DEFAULT 0,        -- recalculado: SUM(contagens.pecas)
    qtd_refugo INTEGER NOT NULL DEFAULT 0,           -- recalculado: SUM(refugos.quantidade)
    meta_notificada INTEGER NOT NULL DEFAULT 0,
    criado_por TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL
);
CREATE INDEX ix_ordens_status ON ordens (status);
CREATE INDEX ix_ordens_fila ON ordens (maquina_id, status, prioridade);

-- Intervalos em que a OP esteve em execução numa máquina. É a espinha dorsal
-- da rastreabilidade: todo ciclo/contagem é atribuído à OP pelo instante.
CREATE TABLE ordem_execucoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ordem_id INTEGER NOT NULL REFERENCES ordens(id) ON DELETE CASCADE,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    inicio_ms INTEGER NOT NULL,
    fim_ms INTEGER,                                  -- NULL = em andamento
    iniciado_por TEXT NOT NULL DEFAULT '',
    encerrado_por TEXT NOT NULL DEFAULT '',
    motivo_fim TEXT NOT NULL DEFAULT '',             -- pausa | conclusao | cancelamento | troca
    origem TEXT NOT NULL DEFAULT 'manual'            -- manual | rfid (cartão de OP) | molde
);
CREATE INDEX ix_exec_maquina ON ordem_execucoes (maquina_id, inicio_ms);
CREATE INDEX ix_exec_ordem ON ordem_execucoes (ordem_id);
CREATE UNIQUE INDEX ux_exec_aberta_maquina ON ordem_execucoes (maquina_id) WHERE fim_ms IS NULL;

CREATE TABLE ordem_eventos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ordem_id INTEGER NOT NULL REFERENCES ordens(id) ON DELETE CASCADE,
    ts_ms INTEGER NOT NULL,
    tipo TEXT NOT NULL,
    detalhe TEXT NOT NULL DEFAULT '',
    usuario TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_ordem_eventos ON ordem_eventos (ordem_id, ts_ms);

-- --------------------------------------------------- lotes de produção
-- Lote = OP × máquina × dia fabril × turno × molde. Criado automaticamente
-- pela ingestão; é a unidade de rastreabilidade (etiqueta).
CREATE TABLE lotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    ordem_id INTEGER REFERENCES ordens(id) ON DELETE SET NULL,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    molde_id INTEGER REFERENCES moldes(id) ON DELETE SET NULL,
    dia TEXT NOT NULL,
    turno_sigla TEXT NOT NULL DEFAULT '',
    turno_nome TEXT NOT NULL DEFAULT '',
    inicio_ms INTEGER NOT NULL,
    fim_ms INTEGER NOT NULL,
    pecas INTEGER NOT NULL DEFAULT 0,
    refugo INTEGER NOT NULL DEFAULT 0,
    ciclos INTEGER NOT NULL DEFAULT 0,               -- leituras de ciclo no lote
    criado_ms INTEGER NOT NULL
);
CREATE INDEX ix_lotes_ordem ON lotes (ordem_id);
CREATE INDEX ix_lotes_maquina_dia ON lotes (maquina_id, dia);
CREATE INDEX ix_lotes_dia ON lotes (dia);

-- ------------------------------------------------ fatos do chão de fábrica
CREATE TABLE ciclos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    ts_ms INTEGER NOT NULL,
    duracao_ms INTEGER NOT NULL,
    op_ctx TEXT,                                     -- nº da OP vindo no contexto (cartão RFID)
    molde_id INTEGER,
    ordem_id INTEGER,
    lote_id INTEGER,
    UNIQUE (maquina_id, ts_ms)
);
CREATE INDEX ix_ciclos_ordem ON ciclos (ordem_id, ts_ms);
CREATE INDEX ix_ciclos_lote ON ciclos (lote_id);

-- Produção: cada linha é um intervalo com N peças. No modo 'contador' vem do
-- delta entre leituras do totalizador; no modo 'ciclo', de cada leitura de ciclo.
-- A leitura das 14:00 cobre o que foi feito das 13:45 às 14:00: por isso dia,
-- turno, hora e lote usam ref_ms (meio do intervalo), não o instante da leitura.
CREATE TABLE contagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    ts_ms INTEGER NOT NULL,                          -- instante da leitura
    ref_ms INTEGER NOT NULL,                         -- instante de ATRIBUIÇÃO (meio do intervalo coberto)
    contador REAL,                                   -- leitura bruta (NULL no modo 'ciclo')
    pecas INTEGER NOT NULL,
    anomalia INTEGER NOT NULL DEFAULT 0,             -- 1 = reinício do contador, 2 = salto descartado
    op_ctx TEXT,                                     -- nº da OP vindo no contexto
    molde_id INTEGER,
    ordem_id INTEGER,
    lote_id INTEGER,
    UNIQUE (maquina_id, ts_ms)
);
CREATE INDEX ix_contagens_ref ON contagens (ref_ms);
CREATE INDEX ix_contagens_maq_ref ON contagens (maquina_id, ref_ms);
CREATE INDEX ix_contagens_ordem ON contagens (ordem_id, ref_ms);
CREATE INDEX ix_contagens_lote ON contagens (lote_id);

-- Sinais de baixa frequência, guardados crus. 'variavel' é o PAPEL, não o label
-- da plataforma: parada, cavidade, alerta, motivo, funcionario, op, qualidade,
-- bloqueio, reinicio.
CREATE TABLE sinais (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    variavel TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    valor REAL,
    codigo TEXT,                                     -- código do cartão / status / nº da OP
    contexto TEXT,
    UNIQUE (maquina_id, variavel, ts_ms)
);
CREATE INDEX ix_sinais_papel ON sinais (variavel, ts_ms);

CREATE TABLE paradas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    inicio_ms INTEGER NOT NULL,                      -- início REAL (sinal menos o atraso do alerta)
    sinal_ms INTEGER,                                -- quando o dispositivo publicou parada = 1
    fim_ms INTEGER,                                  -- NULL = em andamento
    inicio_estimado INTEGER NOT NULL DEFAULT 0,      -- 1 = já estava parada quando a coleta começou
    motivo_codigo TEXT,
    motivo_origem TEXT,                              -- 'rfid' | 'manual'
    motivo_ts_ms INTEGER,
    funcionario_codigo TEXT,
    observacao TEXT NOT NULL DEFAULT '',
    apontado_por TEXT NOT NULL DEFAULT '',
    ordem_id INTEGER,
    UNIQUE (maquina_id, inicio_ms)
);
CREATE INDEX ix_paradas_inicio ON paradas (inicio_ms);
CREATE INDEX ix_paradas_abertas ON paradas (maquina_id) WHERE fim_ms IS NULL;

CREATE TABLE refugos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    ordem_id INTEGER REFERENCES ordens(id) ON DELETE SET NULL,
    lote_id INTEGER REFERENCES lotes(id) ON DELETE SET NULL,
    ts_ms INTEGER NOT NULL,
    quantidade INTEGER NOT NULL CHECK (quantidade > 0),
    motivo_id INTEGER REFERENCES motivos_refugo(id),
    observacao TEXT NOT NULL DEFAULT '',
    usuario TEXT NOT NULL DEFAULT '',
    origem TEXT NOT NULL DEFAULT 'manual'            -- manual | api
);
CREATE INDEX ix_refugos_ordem ON refugos (ordem_id);
CREATE INDEX ix_refugos_maquina ON refugos (maquina_id, ts_ms);
CREATE INDEX ix_refugos_lote ON refugos (lote_id);

-- Lote de matéria-prima abastecido numa máquina (para a genealogia)
CREATE TABLE consumo_mp (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lote_mp_id INTEGER NOT NULL REFERENCES lotes_mp(id),
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    ordem_id INTEGER REFERENCES ordens(id) ON DELETE SET NULL,
    inicio_ms INTEGER NOT NULL,
    fim_ms INTEGER,                                  -- NULL = ainda em uso
    quantidade REAL,
    usuario TEXT NOT NULL DEFAULT '',
    observacao TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_consumo_lote ON consumo_mp (lote_mp_id);
CREATE INDEX ix_consumo_maquina ON consumo_mp (maquina_id, inicio_ms);

-- -------------------------------------------------------------- integração
CREATE TABLE api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    prefixo TEXT NOT NULL,                           -- primeiros caracteres, só para identificar
    hash TEXT NOT NULL UNIQUE,                       -- sha256 da chave completa
    escopo TEXT NOT NULL DEFAULT 'rw' CHECK (escopo IN ('ro', 'rw')),
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_por TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL,
    ultimo_uso_ms INTEGER
);

CREATE TABLE webhooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    url TEXT NOT NULL,
    segredo TEXT NOT NULL DEFAULT '',
    eventos TEXT NOT NULL DEFAULT '*',               -- '*' ou lista separada por vírgula
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_ms INTEGER NOT NULL
);

CREATE TABLE webhook_entregas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    webhook_id INTEGER NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    evento TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pendente' CHECK (status IN ('pendente', 'ok', 'falha')),
    tentativas INTEGER NOT NULL DEFAULT 0,
    proxima_ms INTEGER NOT NULL,
    http_status INTEGER,
    ultimo_erro TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL,
    entregue_ms INTEGER
);
CREATE INDEX ix_entregas_pendentes ON webhook_entregas (status, proxima_ms);

CREATE TABLE integracao_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    direcao TEXT NOT NULL,                           -- entrada | saida
    canal TEXT NOT NULL,                             -- api | csv | webhook
    recurso TEXT NOT NULL DEFAULT '',
    resumo TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 1,
    autor TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_integracao_log_ts ON integracao_log (ts_ms);

-- ------------------------------------------------------- dados iniciais
-- Três turnos de 8 h (padrão comum em injeção); o gestor ajusta em Cadastros.
INSERT INTO turnos (sigla, nome, inicio, fim, dias) VALUES
    ('T1', '1º turno', '06:00', '14:00', '0123456'),
    ('T2', '2º turno', '14:00', '22:00', '0123456'),
    ('T3', '3º turno', '22:00', '06:00', '0123456');

-- Defeitos típicos de peça injetada
INSERT INTO motivos_refugo (codigo, descricao) VALUES
    ('FALHA',   'Falha de injeção (peça incompleta)'),
    ('REBARBA', 'Rebarba'),
    ('RECHUPE', 'Rechupe'),
    ('BOLHA',   'Bolha'),
    ('QUEIMA',  'Queima / mancha'),
    ('SOLDA',   'Linha de solda'),
    ('EMPENO',  'Empenamento'),
    ('CONTAM',  'Contaminação'),
    ('DIMENS',  'Dimensional fora do especificado'),
    ('REGUL',   'Peça de regulagem (start-up)'),
    ('OUTRO',   'Outro');
"""

# Ciclo padrão e cavidades no PRODUTO: a OP herda (o que estiver na OP ou no molde
# continua valendo mais). Sem isso, toda OP precisaria repetir o ciclo.
V2 = """
ALTER TABLE produtos ADD COLUMN ciclo_padrao_s REAL;
ALTER TABLE produtos ADD COLUMN cavidades INTEGER;
"""

# Histórico de cartões RFID gravados pelo app (para saber de quem é um cartão)
V3 = """
CREATE TABLE cartoes_gravados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    uid TEXT NOT NULL DEFAULT '',          -- número de série do cartão
    tipo TEXT NOT NULL,                    -- op | funcionario | parada | qualidade
    conteudo TEXT NOT NULL,
    nome TEXT NOT NULL DEFAULT '',         -- nome traduzido no momento da gravação
    usuario TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_cartoes_uid ON cartoes_gravados (uid);
CREATE INDEX ix_cartoes_ts ON cartoes_gravados (ts_ms);
"""

# Auditoria: quem fez o quê (app/auditoria.py)
V4 = """
CREATE TABLE auditoria (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    usuario TEXT NOT NULL DEFAULT '',      -- login, ou "api:<nome da chave>"
    papel TEXT NOT NULL DEFAULT '',        -- gestor | operador | api
    ip TEXT NOT NULL DEFAULT '',
    metodo TEXT NOT NULL,
    caminho TEXT NOT NULL,
    acao TEXT NOT NULL,                    -- descrição em português
    item TEXT NOT NULL DEFAULT '',         -- id do item afetado (quando há)
    detalhe TEXT NOT NULL DEFAULT '',      -- campos do formulário (nunca senhas)
    status INTEGER NOT NULL DEFAULT 0      -- resposta HTTP; >= 400 = não executou
);
CREATE INDEX ix_auditoria_ts ON auditoria (ts_ms);
CREATE INDEX ix_auditoria_usuario ON auditoria (usuario, ts_ms);
"""

# Qualidade (módulo Qualidade): plano de inspeção por produto e inspeções na OP
V5 = """
CREATE TABLE planos_inspecao (
    produto_id INTEGER PRIMARY KEY REFERENCES produtos(id) ON DELETE CASCADE,
    intervalo_min INTEGER NOT NULL,        -- inspecionar a cada N minutos de produção
    amostra INTEGER NOT NULL DEFAULT 1,    -- peças por inspeção
    instrucoes TEXT NOT NULL DEFAULT '',   -- o que conferir
    atualizado_ms INTEGER NOT NULL
);
CREATE TABLE inspecoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ordem_id INTEGER NOT NULL REFERENCES ordens(id) ON DELETE CASCADE,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id),
    lote_id INTEGER REFERENCES lotes(id) ON DELETE SET NULL,
    ts_ms INTEGER NOT NULL,
    amostra INTEGER NOT NULL CHECK (amostra > 0),
    reprovadas INTEGER NOT NULL DEFAULT 0,
    resultado TEXT NOT NULL CHECK (resultado IN ('aprovado', 'reprovado')),
    observacao TEXT NOT NULL DEFAULT '',
    usuario TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_inspecoes_ordem ON inspecoes (ordem_id, ts_ms);
CREATE INDEX ix_inspecoes_lote ON inspecoes (lote_id);
"""

# Resumo dos ciclos no lote: sobrevive à retenção dos ciclos brutos (retencao.py)
V6 = """
ALTER TABLE lotes ADD COLUMN ciclo_medio_ms REAL;
ALTER TABLE lotes ADD COLUMN ciclo_min_ms INTEGER;
ALTER TABLE lotes ADD COLUMN ciclo_max_ms INTEGER;
ALTER TABLE lotes ADD COLUMN ciclo_quad_ms REAL;      -- média dos quadrados (ms²), para o desvio
"""

# Fase 2 — gestão fabril: cadastros mestres, ficha técnica e estoque
V7 = """
CREATE TABLE clientes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nome TEXT NOT NULL,
    documento TEXT NOT NULL DEFAULT '',     -- CNPJ/CPF, só dígitos
    contato TEXT NOT NULL DEFAULT '',
    telefone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    cidade TEXT NOT NULL DEFAULT '',
    uf TEXT NOT NULL DEFAULT '',
    observacao TEXT NOT NULL DEFAULT '',
    ativo INTEGER NOT NULL DEFAULT 1,
    origem TEXT NOT NULL DEFAULT 'manual',  -- manual | erp
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL
);
CREATE TABLE fornecedores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nome TEXT NOT NULL,
    documento TEXT NOT NULL DEFAULT '',
    contato TEXT NOT NULL DEFAULT '',
    telefone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    cidade TEXT NOT NULL DEFAULT '',
    uf TEXT NOT NULL DEFAULT '',
    observacao TEXT NOT NULL DEFAULT '',
    ativo INTEGER NOT NULL DEFAULT 1,
    origem TEXT NOT NULL DEFAULT 'manual',
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL
);
ALTER TABLE produtos ADD COLUMN cliente_id INTEGER REFERENCES clientes(id) ON DELETE SET NULL;
ALTER TABLE produtos ADD COLUMN estoque_minimo REAL;
ALTER TABLE materias_primas ADD COLUMN tipo TEXT NOT NULL DEFAULT 'resina';
ALTER TABLE materias_primas ADD COLUMN fornecedor_id INTEGER REFERENCES fornecedores(id) ON DELETE SET NULL;
ALTER TABLE materias_primas ADD COLUMN estoque_minimo REAL;
ALTER TABLE lotes_mp ADD COLUMN fornecedor_id INTEGER REFERENCES fornecedores(id) ON DELETE SET NULL;

-- Ficha técnica: roteiro (molde, máquina preferida) + lista de materiais por peça
CREATE TABLE fichas (
    produto_id INTEGER PRIMARY KEY REFERENCES produtos(id) ON DELETE CASCADE,
    molde_id INTEGER REFERENCES moldes(id) ON DELETE SET NULL,
    maquina_id INTEGER REFERENCES maquinas(id) ON DELETE SET NULL,
    peso_galho_g REAL,                     -- canal/galho por injeção (entra no consumo de resina)
    observacao TEXT NOT NULL DEFAULT '',
    revisao INTEGER NOT NULL DEFAULT 1,
    atualizado_ms INTEGER NOT NULL,
    atualizado_por TEXT NOT NULL DEFAULT ''
);
CREATE TABLE ficha_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id INTEGER NOT NULL REFERENCES fichas(produto_id) ON DELETE CASCADE,
    mp_id INTEGER NOT NULL REFERENCES materias_primas(id),
    quantidade REAL NOT NULL CHECK (quantidade > 0),   -- por peça produzida, na unidade da MP
    perda_pct REAL NOT NULL DEFAULT 0,                 -- perda de processo (purga, setup)
    observacao TEXT NOT NULL DEFAULT '',
    UNIQUE (produto_id, mp_id)
);
-- Materiais da OP: cópia da ficha quando a OP começa a produzir. Mudar a ficha
-- depois não muda o consumo de uma OP que já estava rodando.
CREATE TABLE ordem_materiais (
    ordem_id INTEGER NOT NULL REFERENCES ordens(id) ON DELETE CASCADE,
    mp_id INTEGER NOT NULL REFERENCES materias_primas(id),
    quantidade REAL NOT NULL,
    perda_pct REAL NOT NULL DEFAULT 0,
    revisao INTEGER,
    PRIMARY KEY (ordem_id, mp_id)
);

-- Estoque: livro de movimentos. Saldo = soma dos movimentos (nunca um número solto).
CREATE TABLE estoque_movimentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    item_tipo TEXT NOT NULL CHECK (item_tipo IN ('mp', 'produto')),
    item_id INTEGER NOT NULL,
    lote_mp_id INTEGER REFERENCES lotes_mp(id),
    quantidade REAL NOT NULL,              -- positivo entra, negativo sai
    tipo TEXT NOT NULL CHECK (tipo IN ('entrada', 'saida', 'ajuste', 'consumo_op', 'producao_op', 'estorno')),
    ordem_id INTEGER REFERENCES ordens(id) ON DELETE SET NULL,
    documento TEXT NOT NULL DEFAULT '',    -- NF, pedido, OP
    observacao TEXT NOT NULL DEFAULT '',
    usuario TEXT NOT NULL DEFAULT '',
    origem TEXT NOT NULL DEFAULT 'manual', -- manual | auto (baixa pela produção) | api
    estornado_por INTEGER                  -- id do estorno, quando houver
);
CREATE INDEX ix_estmov_item ON estoque_movimentos (item_tipo, item_id, ts_ms);
CREATE INDEX ix_estmov_ordem ON estoque_movimentos (ordem_id);
CREATE INDEX ix_estmov_lote ON estoque_movimentos (lote_mp_id);
CREATE INDEX ix_estmov_ts ON estoque_movimentos (ts_ms);
"""

# Fase 3 — pedidos de venda (o PCP usa as tabelas que já existem)
V8 = """
CREATE TABLE pedidos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero TEXT NOT NULL UNIQUE COLLATE NOCASE,
    cliente_id INTEGER REFERENCES clientes(id) ON DELETE SET NULL,
    cliente_nome TEXT NOT NULL DEFAULT '',
    data_pedido TEXT NOT NULL,                 -- YYYY-MM-DD
    data_entrega TEXT,                         -- prazo prometido ao cliente
    cancelado INTEGER NOT NULL DEFAULT 0,
    observacao TEXT NOT NULL DEFAULT '',
    origem TEXT NOT NULL DEFAULT 'manual',     -- manual | erp
    ref_externa TEXT NOT NULL DEFAULT '',
    criado_por TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL
);
CREATE INDEX ix_pedidos_entrega ON pedidos (data_entrega);
CREATE TABLE pedido_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id INTEGER NOT NULL REFERENCES pedidos(id) ON DELETE CASCADE,
    produto_id INTEGER NOT NULL REFERENCES produtos(id),
    quantidade REAL NOT NULL CHECK (quantidade > 0),
    data_entrega TEXT,                         -- sobrepõe a do pedido (entrega parcelada)
    observacao TEXT NOT NULL DEFAULT '',
    UNIQUE (pedido_id, produto_id)
);
CREATE INDEX ix_pedido_itens_produto ON pedido_itens (produto_id);
CREATE TABLE pedido_entregas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES pedido_itens(id) ON DELETE CASCADE,
    ts_ms INTEGER NOT NULL,
    quantidade REAL NOT NULL CHECK (quantidade > 0),
    documento TEXT NOT NULL DEFAULT '',        -- NF / romaneio
    observacao TEXT NOT NULL DEFAULT '',
    usuario TEXT NOT NULL DEFAULT '',
    movimento_id INTEGER                       -- saída no estoque (módulo Estoque)
);
CREATE INDEX ix_pedido_entregas_item ON pedido_entregas (item_id);
ALTER TABLE ordens ADD COLUMN pedido_item_id INTEGER REFERENCES pedido_itens(id) ON DELETE SET NULL;
CREATE INDEX ix_ordens_pedido_item ON ordens (pedido_item_id);
"""

# Fase 4 — MRP, compras e custos de produção (sem contas a pagar: só o preço que
# vira custo da matéria-prima)
V9 = """
ALTER TABLE materias_primas ADD COLUMN custo_unitario REAL;     -- custo-padrão por unidade (R$)
ALTER TABLE materias_primas ADD COLUMN prazo_compra_dias INTEGER;  -- prazo de entrega do fornecedor
ALTER TABLE materias_primas ADD COLUMN lote_compra REAL;        -- compra mínima / múltiplo de compra
ALTER TABLE lotes_mp ADD COLUMN custo_unitario REAL;            -- preço do recebimento (custo real do lote)
ALTER TABLE maquinas ADD COLUMN custo_hora REAL;                -- hora-máquina (R$/h)
CREATE TABLE compras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero TEXT NOT NULL UNIQUE COLLATE NOCASE,
    fornecedor_id INTEGER REFERENCES fornecedores(id) ON DELETE SET NULL,
    fornecedor_nome TEXT NOT NULL DEFAULT '',
    data_pedido TEXT NOT NULL,                 -- YYYY-MM-DD
    data_prevista TEXT,                        -- entrega combinada com o fornecedor
    cancelado INTEGER NOT NULL DEFAULT 0,
    observacao TEXT NOT NULL DEFAULT '',
    origem TEXT NOT NULL DEFAULT 'manual',     -- manual | mrp | erp
    ref_externa TEXT NOT NULL DEFAULT '',
    criado_por TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL
);
CREATE INDEX ix_compras_prevista ON compras (data_prevista);
CREATE TABLE compra_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    compra_id INTEGER NOT NULL REFERENCES compras(id) ON DELETE CASCADE,
    mp_id INTEGER NOT NULL REFERENCES materias_primas(id),
    quantidade REAL NOT NULL CHECK (quantidade > 0),
    preco_unitario REAL,
    data_prevista TEXT,                        -- sobrepõe a da compra (entrega parcelada)
    observacao TEXT NOT NULL DEFAULT '',
    UNIQUE (compra_id, mp_id)
);
CREATE INDEX ix_compra_itens_mp ON compra_itens (mp_id);
CREATE TABLE compra_recebimentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES compra_itens(id) ON DELETE CASCADE,
    ts_ms INTEGER NOT NULL,
    quantidade REAL NOT NULL CHECK (quantidade > 0),
    preco_unitario REAL,
    lote_mp_id INTEGER REFERENCES lotes_mp(id) ON DELETE SET NULL,
    movimento_id INTEGER,                      -- entrada no estoque
    documento TEXT NOT NULL DEFAULT '',        -- NF do fornecedor
    usuario TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_compra_receb_item ON compra_recebimentos (item_id);
"""

# Fase 5 — expedição: romaneio de carga por cliente, ligado aos lotes de produção
# (rastreabilidade para a frente: lote → cliente). A nota fiscal segue no emissor
# externo; aqui só se anota o número.
V10 = """
ALTER TABLE produtos ADD COLUMN pecas_por_volume INTEGER;       -- peças por caixa/volume (embalagem)
CREATE TABLE romaneios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero TEXT NOT NULL UNIQUE COLLATE NOCASE,
    cliente_id INTEGER REFERENCES clientes(id) ON DELETE SET NULL,
    cliente_nome TEXT NOT NULL DEFAULT '',
    data_prevista TEXT,                        -- carregamento combinado (YYYY-MM-DD)
    transportadora TEXT NOT NULL DEFAULT '',
    placa TEXT NOT NULL DEFAULT '',
    motorista TEXT NOT NULL DEFAULT '',
    documento TEXT NOT NULL DEFAULT '',        -- NF emitida no emissor externo
    observacao TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'aberto' CHECK (status IN ('aberto', 'expedido', 'cancelado')),
    expedido_ms INTEGER,
    expedido_por TEXT NOT NULL DEFAULT '',
    criado_por TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL
);
CREATE INDEX ix_romaneios_status ON romaneios (status);
CREATE TABLE romaneio_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    romaneio_id INTEGER NOT NULL REFERENCES romaneios(id) ON DELETE CASCADE,
    pedido_item_id INTEGER NOT NULL REFERENCES pedido_itens(id),
    quantidade REAL NOT NULL CHECK (quantidade > 0),
    volumes INTEGER,
    peso_kg REAL,
    observacao TEXT NOT NULL DEFAULT '',
    conferido_ms INTEGER,                      -- separação conferida
    conferido_por TEXT NOT NULL DEFAULT '',
    UNIQUE (romaneio_id, pedido_item_id)
);
CREATE INDEX ix_romaneio_itens_pedido ON romaneio_itens (pedido_item_id);
CREATE TABLE romaneio_lotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    romaneio_item_id INTEGER NOT NULL REFERENCES romaneio_itens(id) ON DELETE CASCADE,
    lote_id INTEGER REFERENCES lotes(id) ON DELETE SET NULL,
    lote_codigo TEXT NOT NULL,                 -- fica mesmo se o lote for refeito
    quantidade REAL NOT NULL CHECK (quantidade > 0)
);
CREATE INDEX ix_romaneio_lotes_item ON romaneio_lotes (romaneio_item_id);
CREATE INDEX ix_romaneio_lotes_codigo ON romaneio_lotes (lote_codigo);
ALTER TABLE pedido_entregas ADD COLUMN romaneio_id INTEGER REFERENCES romaneios(id) ON DELETE SET NULL;
"""

# V11 — Produção por operador: em que máquinas cada operador está habilitado
# (treinado/autorizado). Só produção — nada de ponto, jornada ou folha.
V11 = """
CREATE TABLE operador_habilitacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    funcionario_codigo TEXT NOT NULL,          -- código do cartão (legenda 'funcionario')
    maquina_id INTEGER REFERENCES maquinas(id) ON DELETE CASCADE,   -- NULL = todas as máquinas
    valida_ate TEXT,                           -- YYYY-MM-DD; NULL = sem vencimento
    observacao TEXT NOT NULL DEFAULT '',
    criado_por TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL
);
CREATE UNIQUE INDEX ux_operador_hab ON operador_habilitacoes (funcionario_codigo, COALESCE(maquina_id, 0));
CREATE INDEX ix_sinais_maq_papel ON sinais (maquina_id, variavel, ts_ms);
"""

# V12 — OP de conjunto: produto completo feito de peças de moldes diferentes.
# Cada linha é um molde (uma peça) que roda na sua máquina; a OP conta conjuntos
# completos (a peça mais atrasada manda). Ver app/mes/conjunto.py.
V12 = """
CREATE TABLE ordem_moldes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ordem_id INTEGER NOT NULL REFERENCES ordens(id) ON DELETE CASCADE,
    molde_id INTEGER NOT NULL REFERENCES moldes(id),
    maquina_id INTEGER REFERENCES maquinas(id) ON DELETE SET NULL,   -- máquina planejada para a peça
    pecas_por_conjunto INTEGER NOT NULL DEFAULT 1 CHECK (pecas_por_conjunto > 0),
    seq INTEGER NOT NULL DEFAULT 0,
    UNIQUE (ordem_id, molde_id)
);
CREATE INDEX ix_ordem_moldes_molde ON ordem_moldes (molde_id);
CREATE INDEX ix_ordem_moldes_maquina ON ordem_moldes (maquina_id);
"""

# V13 — Processo e receitas: parâmetros de processo (ciclo, temperaturas,
# pressões...), a faixa-padrão de cada um por produto e/ou molde (receita, com
# revisões) e as leituras — automáticas (variável da máquina na plataforma IoT,
# ou o tempo de ciclo) ou lançadas à mão — com a faixa vigente gravada junto.
V13 = """
CREATE TABLE processo_parametros (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nome TEXT NOT NULL,
    unidade TEXT NOT NULL DEFAULT '',
    origem TEXT NOT NULL DEFAULT 'manual' CHECK (origem IN ('ciclo', 'variavel', 'manual')),
    variavel TEXT NOT NULL DEFAULT '',          -- label na plataforma IoT (origem 'variavel')
    casas INTEGER NOT NULL DEFAULT 1,           -- casas decimais na tela
    ativo INTEGER NOT NULL DEFAULT 1,
    seq INTEGER NOT NULL DEFAULT 0,
    criado_ms INTEGER NOT NULL
);
INSERT INTO processo_parametros (codigo, nome, unidade, origem, casas, seq, criado_ms)
VALUES ('ciclo', 'Tempo de ciclo', 's', 'ciclo', 1, 0, 0);

-- produto_id e/ou molde_id (ao menos um). Vale a mais específica:
-- produto + molde > só o molde > só o produto.
CREATE TABLE receitas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id INTEGER REFERENCES produtos(id) ON DELETE CASCADE,
    molde_id INTEGER REFERENCES moldes(id) ON DELETE CASCADE,
    revisao INTEGER NOT NULL DEFAULT 1,
    observacao TEXT NOT NULL DEFAULT '',
    ativo INTEGER NOT NULL DEFAULT 1,
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_ms INTEGER NOT NULL,
    CHECK (produto_id IS NOT NULL OR molde_id IS NOT NULL)
);
CREATE UNIQUE INDEX ux_receitas_chave ON receitas (COALESCE(produto_id, 0), COALESCE(molde_id, 0));

CREATE TABLE receita_itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receita_id INTEGER NOT NULL REFERENCES receitas(id) ON DELETE CASCADE,
    parametro_id INTEGER NOT NULL REFERENCES processo_parametros(id) ON DELETE CASCADE,
    nominal REAL,
    minimo REAL,
    maximo REAL,
    UNIQUE (receita_id, parametro_id)
);

-- Cada gravação da receita guarda o retrato dos itens (quem mudou o quê e quando)
CREATE TABLE receita_revisoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receita_id INTEGER NOT NULL REFERENCES receitas(id) ON DELETE CASCADE,
    revisao INTEGER NOT NULL,
    itens TEXT NOT NULL,                        -- JSON [{parametro, nominal, minimo, maximo}]
    motivo TEXT NOT NULL DEFAULT '',
    usuario TEXT NOT NULL DEFAULT '',
    ts_ms INTEGER NOT NULL
);
CREATE INDEX ix_receita_revisoes ON receita_revisoes (receita_id, revisao);

CREATE TABLE processo_leituras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id) ON DELETE CASCADE,
    parametro_id INTEGER NOT NULL REFERENCES processo_parametros(id) ON DELETE CASCADE,
    ts_ms INTEGER NOT NULL,
    valor REAL NOT NULL,
    origem TEXT NOT NULL DEFAULT 'auto' CHECK (origem IN ('auto', 'manual')),
    ordem_id INTEGER REFERENCES ordens(id) ON DELETE SET NULL,
    molde_id INTEGER,
    receita_id INTEGER REFERENCES receitas(id) ON DELETE SET NULL,
    revisao INTEGER,
    minimo REAL,                                -- faixa vigente no instante da leitura
    maximo REAL,
    fora INTEGER,                               -- 1 = fora da faixa, 0 = dentro, NULL = sem receita
    usuario TEXT NOT NULL DEFAULT '',
    observacao TEXT NOT NULL DEFAULT '',
    UNIQUE (maquina_id, parametro_id, ts_ms)
);
CREATE INDEX ix_processo_leituras_ts ON processo_leituras (ts_ms);
CREATE INDEX ix_processo_leituras_ordem ON processo_leituras (ordem_id);
"""

# V14 — Controle estatístico: características medidas da peça (peso, cotas) com a
# especificação, e cada medição como um SUBGRUPO (as n peças medidas juntas, na
# ordem das peças), ligado à inspeção, OP, máquina, molde e lote. Os limites de
# controle saem do período ou ficam fixados por máquina (limites_controle).
V14 = """
CREATE TABLE caracteristicas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    produto_id INTEGER NOT NULL REFERENCES produtos(id) ON DELETE CASCADE,
    nome TEXT NOT NULL,
    unidade TEXT NOT NULL DEFAULT '',
    nominal REAL,
    lie REAL,                                   -- limite inferior de especificação
    lse REAL,                                   -- limite superior de especificação
    casas INTEGER NOT NULL DEFAULT 2,
    subgrupo INTEGER NOT NULL DEFAULT 5 CHECK (subgrupo BETWEEN 1 AND 10),
    ativo INTEGER NOT NULL DEFAULT 1,
    seq INTEGER NOT NULL DEFAULT 0,
    criado_ms INTEGER NOT NULL,
    UNIQUE (produto_id, nome)
);

-- Limites de controle fixados (média e sigma de referência). Cada máquina é um
-- processo: a referência vale para a máquina dela; sem máquina, vale para as
-- máquinas que não têm referência própria.
CREATE TABLE limites_controle (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    caracteristica_id INTEGER NOT NULL REFERENCES caracteristicas(id) ON DELETE CASCADE,
    maquina_id INTEGER REFERENCES maquinas(id) ON DELETE CASCADE,
    media REAL NOT NULL,
    sigma REAL NOT NULL CHECK (sigma > 0),
    subgrupos INTEGER,
    excluidos INTEGER NOT NULL DEFAULT 0,
    ts_ms INTEGER NOT NULL,
    usuario TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX ux_limites_controle ON limites_controle (caracteristica_id, IFNULL(maquina_id, 0));

CREATE TABLE medicoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    caracteristica_id INTEGER NOT NULL REFERENCES caracteristicas(id) ON DELETE CASCADE,
    inspecao_id INTEGER REFERENCES inspecoes(id) ON DELETE CASCADE,
    ordem_id INTEGER REFERENCES ordens(id) ON DELETE SET NULL,
    maquina_id INTEGER REFERENCES maquinas(id),
    molde_id INTEGER,
    lote_id INTEGER REFERENCES lotes(id) ON DELETE SET NULL,
    ts_ms INTEGER NOT NULL,
    n INTEGER NOT NULL CHECK (n > 0),
    valores TEXT NOT NULL,                      -- JSON [v1, v2, ...] na ordem das peças
    media REAL NOT NULL,
    amplitude REAL NOT NULL,
    minimo REAL NOT NULL,
    maximo REAL NOT NULL,
    fora_espec INTEGER NOT NULL DEFAULT 0,      -- quantos valores fora da especificação
    usuario TEXT NOT NULL DEFAULT '',
    observacao TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_medicoes_car ON medicoes (caracteristica_id, ts_ms);
CREATE INDEX ix_medicoes_lote ON medicoes (lote_id);
CREATE INDEX ix_medicoes_inspecao ON medicoes (inspecao_id);
"""

# V15 — Manutenção de máquinas: planos de preventiva por máquina (a cada N dias,
# com checklist) e ordens de serviço (OS) de máquina ou molde — corretiva,
# preventiva ou melhoria —, ligadas à parada que motivou e ao plano que gerou.
# MTBF e MTTR saem das paradas com motivo de falha (não de tabela própria).
V15 = """
CREATE TABLE manut_planos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id) ON DELETE CASCADE,
    nome TEXT NOT NULL,
    intervalo_dias INTEGER NOT NULL CHECK (intervalo_dias BETWEEN 1 AND 3650),
    tarefas TEXT NOT NULL DEFAULT '',           -- checklist, uma tarefa por linha
    ultima_ms INTEGER,                          -- última feita (NULL = conta da criação)
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_ms INTEGER NOT NULL,
    atualizado_ms INTEGER NOT NULL,
    UNIQUE (maquina_id, nome)
);

CREATE TABLE manut_os (
    id INTEGER PRIMARY KEY AUTOINCREMENT,       -- é o número da OS
    tipo TEXT NOT NULL CHECK (tipo IN ('corretiva', 'preventiva', 'melhoria')),
    maquina_id INTEGER REFERENCES maquinas(id) ON DELETE SET NULL,
    molde_id INTEGER REFERENCES moldes(id) ON DELETE SET NULL,
    plano_id INTEGER REFERENCES manut_planos(id) ON DELETE SET NULL,
    parada_id INTEGER REFERENCES paradas(id) ON DELETE SET NULL,
    prioridade TEXT NOT NULL DEFAULT 'normal' CHECK (prioridade IN ('baixa', 'normal', 'alta', 'urgente')),
    situacao TEXT NOT NULL DEFAULT 'aberta'
        CHECK (situacao IN ('aberta', 'em_andamento', 'concluida', 'cancelada')),
    problema TEXT NOT NULL,                     -- o pedido / o sintoma
    solicitante TEXT NOT NULL DEFAULT '',
    aberta_ms INTEGER NOT NULL,
    responsavel TEXT NOT NULL DEFAULT '',       -- quem executou
    inicio_ms INTEGER,                          -- início do atendimento
    fim_ms INTEGER,                             -- fim do atendimento (ou cancelamento)
    causa TEXT NOT NULL DEFAULT '',
    servico TEXT NOT NULL DEFAULT '',           -- o que foi feito
    pecas TEXT NOT NULL DEFAULT '',             -- peças e materiais usados
    tarefas TEXT,                               -- JSON [{"tarefa", "feita"}] (preventiva com checklist)
    observacao TEXT NOT NULL DEFAULT '',
    atualizado_ms INTEGER NOT NULL
);
CREATE INDEX ix_manut_os_situacao ON manut_os (situacao, aberta_ms);
CREATE INDEX ix_manut_os_maquina ON manut_os (maquina_id, aberta_ms);
CREATE INDEX ix_manut_os_parada ON manut_os (parada_id);
"""

# Extrusoras (docs/PLANO_EXTRUSAO.md, Fase 2): kg pela rotação do motor.
# O tipo vira coluna nova porque `fonte_contagem` tem CHECK — mudar um CHECK no
# SQLite exige recriar `maquinas`, que quase todas as tabelas referenciam.
V16 = """
ALTER TABLE maquinas ADD COLUMN tipo TEXT NOT NULL DEFAULT 'injetora'
    CHECK (tipo IN ('injetora', 'extrusora'));
ALTER TABLE maquinas ADD COLUMN extr_fonte TEXT NOT NULL DEFAULT 'rpm'
    CHECK (extr_fonte IN ('rpm', 'rotacoes'));                    -- de onde sai o kg
ALTER TABLE maquinas ADD COLUMN extr_rpm_min REAL NOT NULL DEFAULT 50;      -- abaixo disso: parada
ALTER TABLE maquinas ADD COLUMN extr_parada_min_s INTEGER NOT NULL DEFAULT 120;
ALTER TABLE maquinas ADD COLUMN extr_rpm_max REAL;              -- teto do salto do totalizador
ALTER TABLE maquinas ADD COLUMN extr_carga_min REAL;            -- corrente/torque mínimo com material (Fase 3)
ALTER TABLE maquinas ADD COLUMN extr_reducao REAL;              -- rotação do motor ÷ rotação da rosca

-- Na extrusora, `pecas` é o kg; a linha guarda também de onde ele saiu
ALTER TABLE contagens ADD COLUMN rotacoes REAL;                 -- rotações do motor no intervalo
ALTER TABLE contagens ADD COLUMN rpm_media REAL;                -- rpm média enquanto produzia
ALTER TABLE contagens ADD COLUMN segundos REAL;                 -- segundos produzindo, com leitura
ALTER TABLE contagens ADD COLUMN fator REAL;                    -- k usado (kg/h por rpm)

-- OP sem produto (nasceu do cartão): 'KG' quando é de extrusora. Com produto, vale a dele.
ALTER TABLE ordens ADD COLUMN unidade TEXT;

-- Leituras cruas do inversor: a grade de 1 min e as paradas são recalculadas delas
CREATE TABLE extrusao_leituras (
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id) ON DELETE CASCADE,
    ts_ms INTEGER NOT NULL,
    rpm REAL,
    corrente REAL,                                  -- carga do motor (Fase 3)
    PRIMARY KEY (maquina_id, ts_ms)
) WITHOUT ROWID;

-- Vazão específica: k = kg/h por rpm do motor, por produto × extrusora
CREATE TABLE extrusao_vazoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id) ON DELETE CASCADE,
    produto_id INTEGER REFERENCES produtos(id) ON DELETE CASCADE,  -- NULL = padrão da extrusora
    k REAL NOT NULL CHECK (k > 0),
    rpm_nominal REAL,
    vazao_nominal_kg_h REAL,
    revisao INTEGER NOT NULL DEFAULT 1,
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_ms INTEGER NOT NULL
);
CREATE UNIQUE INDEX ux_extrusao_vazoes ON extrusao_vazoes (maquina_id, COALESCE(produto_id, 0));

-- Pesagens para calibrar o k (telas na Fase 3)
CREATE TABLE extrusao_calibracoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id) ON DELETE CASCADE,
    produto_id INTEGER REFERENCES produtos(id) ON DELETE SET NULL,
    ordem_id INTEGER REFERENCES ordens(id) ON DELETE SET NULL,
    ini_ms INTEGER NOT NULL,
    fim_ms INTEGER NOT NULL,
    kg_pesado REAL NOT NULL,
    rotacoes REAL,
    kg_estimado REAL,
    k_antes REAL,
    k_medido REAL,
    aplicada INTEGER NOT NULL DEFAULT 0,
    usuario TEXT NOT NULL DEFAULT '',
    observacao TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL
);
CREATE INDEX ix_extrusao_calibracoes ON extrusao_calibracoes (maquina_id, criado_ms);
"""

# Extrusão, Fase 3 (docs/PLANO_EXTRUSAO.md): pesagens que calibram o k, a amostra
# cronometrada em andamento e o histórico de cada k que uma vazão teve.
V17 = """
-- Amostra começada no tablet da máquina ("começar" / "terminar"); uma por extrusora
CREATE TABLE extrusao_amostras (
    maquina_id INTEGER PRIMARY KEY REFERENCES maquinas(id) ON DELETE CASCADE,
    ini_ms INTEGER NOT NULL,
    fim_ms INTEGER,                                 -- NULL = ainda correndo; preenchido = esperando o peso
    usuario TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL
);

ALTER TABLE extrusao_calibracoes ADD COLUMN rpm_media REAL;            -- rpm média produzindo no intervalo
ALTER TABLE extrusao_calibracoes ADD COLUMN cobertura REAL;            -- fração do intervalo com leitura
ALTER TABLE extrusao_calibracoes ADD COLUMN parado_s REAL;             -- abaixo da mínima ou em vazio
ALTER TABLE extrusao_calibracoes ADD COLUMN pendente INTEGER NOT NULL DEFAULT 0;   -- 1 = esperando a coleta
ALTER TABLE extrusao_calibracoes ADD COLUMN origem TEXT NOT NULL DEFAULT 'tela';  -- tela | amostra | api
ALTER TABLE extrusao_calibracoes ADD COLUMN aplicada_por TEXT NOT NULL DEFAULT '';
ALTER TABLE extrusao_calibracoes ADD COLUMN aplicada_ms INTEGER;
ALTER TABLE extrusao_calibracoes ADD COLUMN vazao_id INTEGER;          -- a vazão que recebeu o k
CREATE INDEX ix_extrusao_calibracoes_ordem ON extrusao_calibracoes (ordem_id);

-- Cada k que uma vazão teve: cadastro, calibração aplicada, API ou exclusão (k NULL)
CREATE TABLE extrusao_k_historico (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maquina_id INTEGER NOT NULL REFERENCES maquinas(id) ON DELETE CASCADE,
    produto_id INTEGER REFERENCES produtos(id) ON DELETE CASCADE,  -- NULL = padrão da extrusora
    k REAL,
    k_anterior REAL,
    origem TEXT NOT NULL,                           -- cadastro | calibracao | api | exclusao
    calibracao_id INTEGER REFERENCES extrusao_calibracoes(id) ON DELETE SET NULL,
    usuario TEXT NOT NULL DEFAULT '',
    criado_ms INTEGER NOT NULL
);
CREATE INDEX ix_extrusao_k_historico ON extrusao_k_historico (maquina_id, criado_ms);
INSERT INTO extrusao_k_historico (maquina_id, produto_id, k, origem, usuario, criado_ms)
    SELECT maquina_id, produto_id, k, 'cadastro', atualizado_por, atualizado_ms FROM extrusao_vazoes;
"""

# Extrusão, Fase 5 (docs/PLANO_EXTRUSAO.md): a cor do produto, para o PCP pôr a fila
# da extrusora do claro ao escuro, e a preventiva da máquina também por horas de
# rosca ou por kg extrudados (o que vencer primeiro, junto com os dias).
V18 = """
ALTER TABLE produtos ADD COLUMN cor TEXT NOT NULL DEFAULT '';            -- nome da cor (ex.: Azul 2045)
ALTER TABLE produtos ADD COLUMN cor_tom INTEGER CHECK (cor_tom BETWEEN 0 AND 9);  -- 0 = mais claro, 9 = mais escuro

ALTER TABLE manut_planos ADD COLUMN intervalo_horas REAL CHECK (intervalo_horas > 0);  -- horas de rosca
ALTER TABLE manut_planos ADD COLUMN intervalo_kg REAL CHECK (intervalo_kg > 0);        -- kg extrudados
"""

# Nome no painel (docs/MES.md, seção 4a): os painéis 43B que recebem o nome do
# funcionário quando o crachá é lido. A lista é a fronteira da empresa: painel fora
# dela não é nem consultado.
V19 = """
CREATE TABLE cracha_paineis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL UNIQUE,                     -- label do device, como está no tópico MQTT
    usuario TEXT NOT NULL DEFAULT '',               -- usuário MQTT; vazio = o próprio label
    senha TEXT NOT NULL,                            -- token do Nexus neste painel: não volta para a tela
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_ms INTEGER NOT NULL
);
"""

# Fim da coleta pela Ubidots (docs/MES.md, seção 2): os dados vêm só do jkcontrol.online
# ou da instalação local dele. Quem coletava de lá fica com a coleta desligada, até o
# gestor ativar na origem nova. O histórico não muda; na ativação as máquinas de lá saem
# dos painéis (conta.ativar).
V20 = """
UPDATE config SET valor = '0'
    WHERE chave = 'ativo' AND EXISTS (SELECT 1 FROM config WHERE chave = 'plataforma' AND valor <> 'jkcontrol');
UPDATE config SET valor = 'jkcontrol' WHERE chave = 'plataforma';
"""

# 1º cartão de OP de um painel que já contava: a contagem de antes dele vinha com a OP nova e
# entrava inteira na produção dela (hoje não entra: ingestao._ingerir_contador). As já gravadas
# ficam com a diferença desde a leitura anterior, e na OP, no lote e no molde dessa leitura.
# Se a seguinte não recomeçou do zero, a soma da OP já estava certa, e nada muda.
V21 = """
CREATE TEMP TABLE antes_do_cartao AS
    SELECT k.id, k.molde_id, k.ordem_id, k.lote_id, k.pecas, a.molde_id AS molde_certo, a.ordem_id AS ordem_certa,
           CASE WHEN ROUND(k.contador - a.contador) > 0 THEN a.lote_id END AS lote_certo,
           CAST(ROUND(k.contador - a.contador) AS INTEGER) AS certas
    FROM contagens k JOIN contagens a ON a.maquina_id = k.maquina_id AND a.ts_ms = (
        SELECT MAX(ts_ms) FROM contagens WHERE maquina_id = k.maquina_id AND ts_ms < k.ts_ms AND contador IS NOT NULL)
    WHERE k.op_ctx IS NOT NULL AND a.op_ctx IS NULL AND a.contador > 0 AND k.contador >= a.contador
      AND k.pecas = ROUND(k.contador)
      AND k.contador > COALESCE((SELECT contador FROM contagens WHERE maquina_id = k.maquina_id AND ts_ms > k.ts_ms
                                 AND contador IS NOT NULL ORDER BY ts_ms LIMIT 1), 0)
      AND EXISTS (SELECT 1 FROM sinais s WHERE s.maquina_id = k.maquina_id AND s.variavel = 'op'
                  AND s.codigo = k.op_ctx COLLATE NOCASE AND s.ts_ms BETWEEN k.ts_ms - 1000 AND k.ts_ms + 1000)
      AND NOT EXISTS (SELECT 1 FROM sinais s WHERE s.maquina_id = k.maquina_id AND s.variavel = 'op'
                      AND s.codigo IS NOT NULL AND s.ts_ms >= a.ts_ms - 1000 AND s.ts_ms < k.ts_ms - 1000);
UPDATE contagens SET contador = 0, pecas = x.certas, molde_id = x.molde_certo, ordem_id = x.ordem_certa,
                     lote_id = x.lote_certo
    FROM antes_do_cartao x WHERE x.id = contagens.id;
UPDATE lotes SET
    pecas = COALESCE((SELECT SUM(pecas) FROM contagens WHERE lote_id = lotes.id), 0),
    inicio_ms = COALESCE((SELECT MIN(t) FROM (SELECT MIN(ref_ms) AS t FROM contagens WHERE lote_id = lotes.id
                          UNION ALL SELECT MIN(ts_ms) FROM ciclos WHERE lote_id = lotes.id)), inicio_ms),
    fim_ms = COALESCE((SELECT MAX(t) FROM (SELECT MAX(ts_ms) AS t FROM contagens WHERE lote_id = lotes.id
                       UNION ALL SELECT MAX(ts_ms) FROM ciclos WHERE lote_id = lotes.id)), fim_ms)
    WHERE id IN (SELECT lote_id FROM antes_do_cartao UNION SELECT lote_certo FROM antes_do_cartao);
UPDATE ordens SET
    qtd_produzida = COALESCE((SELECT SUM(pecas) FROM contagens WHERE ordem_id = ordens.id), 0),
    atualizado_ms = 1000 * strftime('%s', 'now')
    WHERE id IN (SELECT ordem_id FROM antes_do_cartao UNION SELECT ordem_certa FROM antes_do_cartao)
      AND id NOT IN (SELECT ordem_id FROM ordem_moldes);
UPDATE moldes SET ciclos_acumulados = MAX(0, ciclos_acumulados + x.batidas)
    FROM (SELECT z.molde_id, CAST(ROUND(1.0 * SUM(z.pecas) / MAX(1, m.cavidades)) AS INTEGER) AS batidas
          FROM (SELECT molde_id, -pecas AS pecas FROM antes_do_cartao
                UNION ALL SELECT molde_certo, certas FROM antes_do_cartao) z JOIN moldes m ON m.id = z.molde_id
          GROUP BY z.molde_id) x WHERE x.molde_id = moldes.id;
INSERT INTO ordem_eventos (ordem_id, ts_ms, tipo, detalhe)
    SELECT ordem_id, 1000 * strftime('%s', 'now'), 'contagem_corrigida',
           pecas || ' peças que o painel já tinha contado antes do cartão saíram da produção'
    FROM antes_do_cartao WHERE ordem_id IS NOT NULL;
DROP TABLE antes_do_cartao;
"""

# Ciclo típico (mediana) do lote. O primeiro ciclo depois de uma parada vem com a parada dentro, e a
# média leva isso junto. Fica no lote, como a média, para não se perder com os ciclos brutos.
V22 = """
ALTER TABLE lotes ADD COLUMN ciclo_tipico_ms REAL;
UPDATE lotes SET ciclo_tipico_ms = (
    SELECT AVG(d) FROM (SELECT duracao_ms AS d, ROW_NUMBER() OVER (ORDER BY duracao_ms) AS n, COUNT(*) OVER () AS t
                        FROM ciclos WHERE lote_id = lotes.id)
    WHERE n IN ((t + 1) / 2, (t + 2) / 2));
"""

MIGRATIONS: list[str] = [V1, V2, V3, V4, V5, V6, V7, V8, V9, V10, V11, V12, V13, V14, V15, V16, V17, V18, V19,
                         V20, V21, V22]
