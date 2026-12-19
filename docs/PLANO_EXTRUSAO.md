# Módulo Extrusão — plano do projeto

Proposta de 18/12/2026. **Fase 1 (quantidade com unidade) feita em 18/12/2026**: o MES
já aceita produto em kg (seções 5.2 e 5.3). **Fase 2 (extrusora no MES) feita em
19/12/2026**: kg pela rotação, paradas, situação, vazões, OEE, descoberta e coleta por
tipo — o que ficou está em "Como ficou (Fase 2)" nas seções 5.4 a 5.10, e o uso em
`docs/MES.md` (seção 6h5). **Fase 3 (calibração e telas) feita em 19/12/2026**: aba
Extrusão, pesagem, aplicar o k, histórico e tendência do k, saúde da coleta, rosca em
vazio pela corrente, API v1, IA — em "Como ficou (Fase 3)" nas seções 5.4, 5.6, 5.8 e
5.10. **Fase 4 (gestão fabril em kg) feita em 19/12/2026**: ficha por kg com a
formulação em %, previsão, PCP e custos pela vazão nominal — em "Como ficou (Fase 4)"
na seção 5.9. **Fase 5 (opcionais), primeira rodada feita em 19/12/2026**: ordem de
cores no PCP (com a purga) e preventiva por horas de rosca/kg — em "Como ficou
(Fase 5)" na seção 5.11; os outros opcionais seguem sob demanda. Base: o MES atual
(`docs/MES.md`), o código em `app/mes/` e a API do jkcontrol.online (NEXUS CORE).

---

## 1. A ideia

Levar o Nexus Industrial para extrusoras de plástico (tubo, perfil, filme, chapa,
mangueira). Tudo o que as injetoras já usam continua igual — cartão da OP, cartão
de máquina com o motivo da parada, cartão do operador e da qualidade, legenda,
OPs, lotes, OEE, TV, PCP, estoque, custos. Muda só **como a produção é medida**:

```
injetora:   peças = leituras do totalizador (ou ciclos × cavidades)
extrusora:  kg    = rotação do motor (lida do inversor) × vazão específica do produto naquela extrusora
```

A extrusora entra como **um novo tipo de máquina que grava nos mesmos fatos**
(`contagens`, `paradas`, `ordem_execucoes`, `lotes`) — não um MES paralelo. Por isso
quase todo o produto passa a valer para extrusão com ajustes de unidade.

---

## 2. Como sai o kg

**Premissa física.** Com o mesmo material, perfil de temperatura, matriz e telas, a
vazão de uma extrusora monorosca é praticamente proporcional à rotação da rosca. A
rosca gira numa relação fixa com o motor (redutor), então dá para trabalhar direto
na rotação do motor que o inversor informa:

```
kg/h agora     = k × rpm
kg no período  = k × Σ(rpm × Δt) ÷ 3600        Δt em segundos
               = k × rotações ÷ 60
k = vazão específica: kg/h por rpm de motor, do produto naquela extrusora
```

Exemplo:

```
Calibração:  a 1.200 rpm, 1 min de tubo pesou 2,10 kg  →  126 kg/h  →  k = 126 ÷ 1.200 = 0,105
Minuto seguinte a 1.150 rpm:  0,105 × 1.150 ÷ 60 = 2,01 kg          (≈ 120,8 kg/h)
```

O mesmo k lido de outro jeito: 0,105 kg/h por rpm = **1,75 g por rotação do motor**.
Se o firmware publicar a frequência (Hz) em vez de rpm, funciona igual: o k e a
rotação mínima são cadastrados na mesma grandeza.

**O que faz o k mudar** — por isso ele é por produto × extrusora e precisa de
calibração fácil:

- material e mistura (índice de fluidez, % de reciclado/moído, densidade aparente);
- contrapressão: matriz, telas entupindo (a pressão sobe, a vazão por rpm cai);
- desgaste de rosca e cilindro (o k cai devagar ao longo dos meses);
- rotação muito alta (a relação deixa de ser linear);
- alimentação: funil vazio ou "ponte" — a rosca gira e não sai nada.

**Precisão.** É uma estimativa. A meta a confirmar no piloto (Fase 0) é estimado ×
pesado dentro de ~3% por OP, com calibração por produto. Duas defesas entram no
desenho:

- **Calibração por pesagem** (5.6): o operador pesa uma amostra cronometrada ou um
  rolo/bobina; o sistema calcula o k real e o supervisor aplica.
- **Carga do motor** (corrente ou torque, do inversor): rotação sem carga = "rodando
  em vazio", não conta kg.

De quebra, o histórico do k do mesmo produto na mesma extrusora vira indicador de
manutenção: queda contínua = rosca/cilindro gastando ou tela entupida.

---

## 3. O que reaproveita e o que muda

| Área | Na extrusora |
|---|---|
| Cartões RFID (OP, máquina, operador, qualidade), legenda, motivos de parada | iguais |
| OP: estados, cartão, tela, ERP/CSV | iguais; quantidade em kg (decimal) |
| Paradas | detectadas pela rotação (abaixo da mínima por N s); motivo pelo cartão, igual |
| Produção | kg pela rotação (novo) |
| OEE | disponibilidade e qualidade iguais; performance pela vazão nominal (kg/h) |
| Lotes e rastreabilidade | iguais (OP × máquina × dia × turno), em kg, com rpm média e k usado |
| Visão geral e TV | cartão com rpm, kg/h e kg do turno |
| Processo e receitas | encaixa direto: zonas de temperatura, pressão e temperatura de massa, corrente — já funciona por "variável da máquina" |
| Qualidade e Controle estatístico | iguais (espessura, diâmetro, gramatura...) |
| Manutenção | igual; depois, preventiva por horas de rosca ou kg |
| Ficha técnica, estoque, custos, PCP, pedidos, expedição | em kg (5.9) |
| Moldes, saúde da contagem, início automático de OP pelo molde | não se aplicam (a extrusora fica de fora) |

---

## 4. O que o gateway da extrusora deve publicar

Labels sugeridos (editáveis em Configurações → Coleta MES, como os das injetoras):

| Variável | Valor | Quando | |
|---|---|---|---|
| `rpm` | rotação do motor lida do inversor | a cada 10 s, e na hora em que cruza a rotação mínima | obrigatória |
| `rotacoes` | totalizador de rotações do motor (integrado no ESP32 a cada 1 s) | a cada 1 min e na troca de OP | recomendada |
| `corrente` (ou `torque`) | carga do motor (A ou %) | a cada 10–60 s | recomendada |
| `falha_inv` | código de falha do inversor (0 = ok) | na mudança | opcional |
| `op_rfid`, `maq_rfid`, `fun_rfid`, `quali_rfid` | cartões, iguais aos das injetoras | na batida | obrigatórias |
| `reset_reason`, `wifi_rssi` | diagnóstico | iguais | opcionais |
| `temp_z1`… `pressao_massa` | processo (módulo Processo e receitas) | 1 min | opcionais |

Regras do totalizador `rotacoes`:

- **Não zerar na troca de OP** (diferente do `injecao_hora`): o MES separa as OPs
  pelos cartões. Publicar uma leitura na hora da troca deixa a fronteira exata.
- Persistir em NVS (a cada minuto e na queda de tensão). Reinício sem persistência
  vira "reinício do contador", que o MES já trata (anomalia 1): perde só o que não
  foi gravado.
- **Fila offline com o horário original**: o jkcontrol.online aceita `timestamp` no
  payload até 30 dias para trás (`server/src/utils/deviceTimestamp.js` do NEXUS
  CORE). Reenviar a fila com o horário NTP da leitura resolve o "chega com o
  horário da reconexão" que hoje afeta os cartões.

Com `rotacoes`, uma queda de rede não perde produção: o delta da próxima leitura
traz tudo. Só com `rpm`, o período sem dados fica sem kg (e a tela mostra a lacuna).

---

## 5. Desenho técnico

### 5.1 Banco (migração V16)

```
maquinas              + tipo ('injetora' | 'extrusora'), extr_fonte ('rpm' | 'rotacoes'),
                        extr_rpm_min, extr_parada_min_s (padrão 120), extr_rpm_max (teto de salto),
                        extr_carga_min (corrente/torque mínimo com material), extr_reducao (motor ÷ rosca)
contagens             + rotacoes, rpm_media, segundos (com dado no intervalo), fator (k usado)
extrusao_vazoes         maquina_id, produto_id (vazio = padrão da extrusora), k, rpm_nominal,
                        vazao_nominal_kg_h, revisao, atualizado_por, atualizado_ms
extrusao_calibracoes    maquina_id, produto_id, ordem_id, ini_ms, fim_ms, kg_pesado, rotacoes,
                        kg_estimado, k_antes, k_medido, aplicada, usuario, observacao, criado_ms
```

- Por que `tipo` e não um valor novo em `fonte_contagem`: essa coluna tem
  `CHECK (fonte_contagem IN ('contador', 'ciclo'))`, e no SQLite mudar um CHECK exige
  recriar a tabela `maquinas`, referenciada por quase todas as outras.
- `contagens.pecas` continua sendo a coluna da quantidade — passa a significar
  "quantidade na unidade do produto" (kg na extrusora). Renomear tocaria o sistema
  inteiro sem ganho.

### 5.2 Quantidade com unidade (núcleo)

Hoje tudo é peça inteira:

- a quantidade da OP (`ordens._campos_comuns`), o refugo (`apontamentos`) e o
  pedido (`pedidos`) são validados com `_inteiro`;
- a ingestão arredonda as peças (`calcular_delta` e o modo ciclo);
- cerca de 100 linhas com "peças" em 13 templates (só `mes.html` tem 34), mais CSV,
  PDF e API.

Mudança:

- A quantidade está na **unidade do produto** (`produtos.unidade` já existe — PC por
  padrão — e hoje só aparece no cadastro). KG aceita 3 casas.
- OP sem produto (nasceu do cartão) numa extrusora assume KG.
- Telas, CSV, PDF e API mostram a unidade; a API ganha o campo `unidade` e aceita
  decimal (inteiro continua valendo — as integrações atuais não quebram).
- **Totais da fábrica não somam peças com kg**: a produção aparece por unidade
  ("12.340 pç · 3.420,5 kg").

**Como ficou (Fase 1, 18/12/2026)** — `app/mes/unidades.py`:

- Só "KG" muda as regras. Qualquer outro texto (PC, UN, CX… vindo do ERP) conta como
  peça e o texto gravado não muda. Peça continua inteira, com a mesma validação de
  antes; kg aceita 3 casas e precisa ser maior que zero.
- Sem migração: a coluna INTEGER do SQLite já guarda o decimal.
- A unidade do produto (peça ↔ kg) trava depois que ele tem OP, pedido, estoque ou
  ficha técnica — para a outra unidade, cadastra-se outro produto. Assim nada já
  lançado muda de sentido.
- OP de conjunto (2+ moldes) com produto em kg é recusada: conjunto conta peças.
- OP sem produto conta como peça por enquanto; "assume KG numa extrusora" entra na
  Fase 2, junto com o tipo de máquina.
- Os campos antigos (`pecas`, `pecas_dia`, `refugo`…) continuam só com peças; os novos
  `kg`, `refugo_kg`, `kg_dia` e `totais` (lista por unidade, peça primeiro) trazem o kg.
  Fábrica só de injetoras vê as telas como antes — a sigla "kg" só aparece com kg, e
  "pç" só quando peças e kg estão lado a lado.
- OP, lote, refugo, pedido, estoque, custos (R$/kg), expedição (kg por volume,
  romaneio e etiquetas), etiqueta do lote, apontamentos para o ERP, CSV, PDF e IA
  mostram a quantidade na unidade. API: campo `unidade` no payload da OP e
  `produto_unidade` ao criar; o CSV de OPs ganhou a coluna `produto_unidade`
  (apelidos `unidade` e `un`).
- Fica para a Fase 2: a ingestão (`calcular_delta` e o modo ciclo) continua contando
  peças inteiras — o kg entra pela extrusora.

### 5.3 Ritmo nominal numa função só

A conta `3600 ÷ ciclo padrão × cavidades` está repetida em `previsao.py`, `pcp.py`,
`custos.py`, `operadores.py` (SQL) e `producao.oee` (SQL). Vira uma função única que
devolve unidades por hora e a origem:

- injetora: `3600 ÷ ciclo × cavidades` (como hoje — mesmo resultado);
- extrusora: vazão nominal (kg/h) do produto naquela extrusora.

OEE, previsão, PCP, custos e produção por operador passam a usar "tempo ideal =
quantidade ÷ ritmo nominal", que vale para as duas.

**Como ficou (Fase 1)** — `app/mes/ritmo.py`: `por_hora()` e `tempo_ideal_s()` fazem as
contas na mesma ordem das antigas, então o número sai idêntico, até a última casa.
Previsão, PCP, custos e OEE usam a função. A produção por operador manteve a soma no
SQL (`peças × ciclo ÷ cavidades`), com o kg de fora. Produto em kg ainda não tem vazão
nominal (ela vem na Fase 2): a previsão usa só o ritmo real, PCP e custos avisam "sem
vazão nominal" (o PCP conta essas OPs à parte, em "Sem vazão nominal") e a performance
do OEE fica vazia para a máquina em kg. O tempo dessa máquina fica fora da performance
consolidada da fábrica e do desempenho e peças/h do operador: performance desconhecida
não conta como 0%.

### 5.4 Ingestão da extrusora

Arquivo novo `app/mes/extrusao.py`; `ingestao.processar_maquina` desvia para ele
quando `tipo = 'extrusora'` (no lugar de `_ingerir_ciclos` e `_ingerir_contador`).
Cartões, execuções de OP, atribuição de lote, motivos e webhooks continuam os mesmos.

**Fonte `rpm` (integração no servidor):**

1. Leituras em ordem; entre duas leituras seguidas, rotações = média das duas ÷ 60 ×
   Δt — só se as duas estão acima da rotação mínima e Δt ≤ lacuna máxima (padrão
   90 s). Lacuna maior = "sem dados": não soma kg e aparece na saúde da coleta.
2. As rotações são repartidas numa grade de **1 minuto**; cada minuto vira uma linha
   em `contagens` (`ts_ms` = fim do minuto, `ref_ms` = meio) com rotações, rpm média,
   segundos com dado, k vigente e kg = k × rotações ÷ 60.
3. Idempotente: o coletor já relê os últimos 10 min a cada passada; os minutos dessa
   janela são recalculados e gravados de novo (pela chave máquina + instante), e lote
   e OP recalculados — como já manda a regra "totais sempre recalculados a partir
   dos fatos".

**Fonte `rotacoes` (totalizador):** igual ao `injecao_hora` — delta entre leituras
(reinício e salto impossível tratados como em `calcular_delta`, com o teto pela
`extr_rpm_max`), sem a regra de "zerou na troca de OP"; kg = k × Δrotações ÷ 60.

Com as duas publicadas: kg pelo totalizador; rpm para status, gráfico e paradas; a
diferença entre as duas vira indicador na saúde da coleta.

**Sem k cadastrado:** as rotações são gravadas assim mesmo (kg = 0) e a tela avisa; ao
cadastrar o k, "aplicar desde…" recalcula.

**Paradas pela rotação:** a série de rpm vira uma série 0/1 com histerese — parada
quando fica `extr_parada_min_s` abaixo da rotação mínima (início = primeira leitura
abaixo); fim quando volta e fica 30 s acima. Essa série entra no `_ingerir_paradas`
que já existe, sem o desconto de 5 min do alerta das injetoras (o instante já é o
real). Abaixo da rotação nominal e acima da mínima não é parada: é perda de
performance.

**Rodando em vazio:** com `corrente`, rotação acima da mínima com carga abaixo de
`extr_carga_min` não soma kg e vira parada (o motivo vem do cartão, como sempre).

**Status ao vivo:** *produzindo* (última rpm ≥ mínima, com carga), *parada* (parada
aberta), *sem dados* (sem leitura há mais de 3 min). "Ociosa" (sem ciclo) não se
aplica.

**Volume:** 1 linha por minuto por extrusora ≈ 525 mil linhas/ano por extrusora.
Para comparar, as 45 injetoras da Nitron gravam ~90 mil ciclos/dia (~33 milhões/ano).
Se um dia pesar, compactar minutos antigos em 15 min, com o resumo no lote (como já
se faz com os ciclos).

**Como ficou (Fase 2, 19/12/2026)** — `app/mes/extrusao.py`:

- Como descrito acima: lacuna máxima de 90 s, retorno da parada depois de 30 s acima
  da mínima, *sem dados* depois de 3 min sem leitura. Diferente do previsto, há
  também *ociosa*: rpm abaixo da mínima, ainda dentro do tempo de parada.
- As leituras cruas de rpm ficam em `extrusao_leituras` (35 dias,
  `retencao_leituras_dias`); os minutos que uma passada toca são refeitos delas.
  Cada minuto guarda o k que usou (`contagens.fator`), e minuto refeito com a mesma
  OP mantém o seu k: recalibrar vale dali em diante, ou desde o "aplicar desde".
- A histerese é refeita a cada passada desde a 1ª leitura da passada menos o tempo
  de parada e 15 min de folga, e entra em `_ingerir_paradas(..., sem_atraso=True)`.
  Parada que já vinha de antes do começo do histórico entra com `inicio_estimado`.
- Ficam para a Fase 3: "rodando em vazio" pela `corrente` (a coluna
  `extr_carga_min` já existe) e a diferença rpm × totalizador na saúde da coleta.
  (Feitos: ver abaixo.)
- Limite conhecido: cartão de OP que chega depois que a coleta já passou daquele
  instante (fila do firmware sem rede) não reatribui os minutos já gravados; o
  remédio é iniciar a OP pela tela com o horário certo.
- Conferido com o gabarito do simulador (16 h, 3 OPs, 7 paradas): paradas nos
  instantes exatos e kg de cada OP a menos de 0,4% do esperado pelo k nominal — a
  diferença é só o trecho de transição em que uma das pontas está abaixo da mínima.
  E ao vivo em 19/12/2026, com a extrusora fictícia publicando no jkcontrol.online:
  1.774 minutos, 11 paradas (10 com o motivo do cartão; a primeira já vinha de antes
  da coleta, com início estimado), cartão "Produzindo" com 1.111 rpm e 116,7 kg/h
  (= 1.111 × k 0,105) e o kg da OP igual à soma dos minutos.

**Como ficou (Fase 3, 19/12/2026)** — rosca em vazio: o papel `corrente` só é pedido
à plataforma para a extrusora com `extr_carga_min` preenchida (Configurações →
Extrusoras, "Carga mínima (A)"); a corrente vai para a mesma linha da rpm em
`extrusao_leituras`. Leitura com a corrente abaixo da carga mínima é "em vazio": não
soma rotações nem kg (pela rpm e pelo totalizador) e o trecho conta como parada. É
coletada a partir do cadastro da carga mínima — o que já foi contado não muda.

### 5.5 Coleta e jkcontrol.online

Quatro ajustes no que existe:

1. **Descoberta.** `coletor.ativar_mes` desativa todo dispositivo sem a variável
   `ciclo` ("esteira, gateway") — as extrusoras seriam descartadas. Passa a
   reconhecer como extrusora o dispositivo que tem `rpm` (ou `rotacoes`) e não tem
   `ciclo`; o gestor confirma o tipo em Configurações → Máquinas.
2. **Variáveis por tipo de máquina.** O coletor pede a todas as máquinas todas as
   variáveis configuradas. No Ubidots isso sai de graça (consulta em lote), mas no
   jkcontrol.online é 1 requisição por máquina × variável a cada passada
   (`_buscar_uma_a_uma`): cada extrusora geraria meia dúzia de requisições inúteis
   (ciclo, contador, cavidade, alerta...) e cada injetora outras 3. Cada tipo passa
   a pedir só os seus papéis.
3. **Corte de 5.000 pontos.** A rota de histórico do NEXUS CORE (`getHistoricalData`)
   devolve os **5.000 mais recentes** da janela e só avisa se pedirem `withMeta=1`;
   o `NexusCoreClient.get_values` pede `limit=5000` sem `withMeta`. Com `rpm` a cada
   10 s, uma fatia de 6 h do histórico inicial tem 2.160 pontos (cabe); a cada 2 s,
   10.800 — o começo da janela some calado e, com ele, os kg. Correção: `withMeta=1`
   e, se vier `truncated`, dividir a janela ao meio (o que `_lote_sem_truncar` já faz
   para o Ubidots). Conferido com a extrusora fictícia em 18/12/2026: pedindo 24 h de
   `rpm` (8.598 leituras), o cliente atual recebe as 5.000 mais recentes e perde as
   primeiras 10 h sem aviso.
4. **Uma plataforma por instalação.** O coletor só busca as máquinas da `plataforma`
   da configuração. Fábrica só no jkcontrol.online: ok. Injetoras no Ubidots +
   extrusoras no jkcontrol.online na mesma fábrica exigiria coleta multiplataforma
   (um cursor por plataforma) — fica para quando aparecer um cliente assim.

Também:

- Token do jkcontrol.online renovado no `.env` em 18/12/2026 (o anterior dava 401). A
  organização desse token não tinha nenhuma extrusora; para desenvolver, há a
  extrusora fictícia da seção 9. Os dados reais virão da organização do cliente, com
  token próprio.
- Opcional, já que o NEXUS CORE é de vocês: uma rota de séries em lote (vários
  dispositivo/variável numa chamada) tira o coletor do 1-por-1. O modo `bucket` que
  existe faz média simples das leituras (`$avg`): serve para gráfico, não para
  integrar rotação publicada em intervalos irregulares.

**Como ficou (Fase 2)**:

1. `coletor.ativar_mes` marca como extrusora (`cadastros.marcar_extrusoras`) o
   dispositivo novo com `rpm` ou `rotacoes` e sem `ciclo` — fonte do kg `rotacoes`
   se ele publica o totalizador, senão `rpm` — só com o módulo `extrusao` liberado.
   Sem o módulo, fica de fora como antes. O tipo se confirma em Configurações →
   Extrusoras.
2. `coletor.papeis_da_maquina`: a injetora pede `ingestao.PAPEIS` — as mesmas 11
   variáveis de antes (conferido com o código da Fase 1) —, a extrusora
   `extrusao.papeis` (rpm, OP, motivo, operador, qualidade; `rotacoes` só se é a
   fonte), as duas mais os parâmetros de processo. `rpm` e `rotacoes` só entram na
   passada se há extrusora.
3. `NexusCoreClient.get_values_completos`, que o coletor usa, pede `withMeta=1` e,
   com `truncated`, divide a janela ao meio até caber; as metades se juntam sem
   repetir a leitura da fronteira (a rota compara as datas ao segundo, inclusive).
   Conferido ao vivo com `limit=100` em 2 h: o mesmo conjunto de leituras de
   `limit=5000`. O `get_values` das outras telas (/live, relatórios, moldes, paradas)
   continua como era: uma requisição, as leituras mais recentes.
4. Continua uma plataforma por instalação (Fase 5).

Achado no teste ao vivo: cada `httpx.AsyncClient()` novo recarregava os
certificados TLS (~0,8 s de CPU no Windows, com o loop travado); com 1 requisição por
máquina × variável, cada fatia de 6 h do histórico levava ~90 s. O contexto TLS do
cliente jkcontrol agora é montado uma vez por processo (40 requisições: de 58 s para
7 s). O cliente do Ubidots cria o cliente do mesmo jeito, mas faz poucas consultas
(em lote).

### 5.6 Vazão específica e calibração

- **Cadastro** (aba Extrusão → Vazões): uma linha por produto × extrusora, mais uma
  linha "padrão" por extrusora. Preenche-se por um ponto de referência — "a ___ rpm
  faz ___ kg/h" — e o sistema guarda o k. Rotação nominal e vazão nominal (kg/h)
  servem para OEE, PCP e custos. Vale a mais específica: produto + extrusora, depois
  o padrão da extrusora.
- **Pesagem** (ação na OP ou na extrusora; permissão *Apontar*): botões "começar
  amostra" e "terminar amostra" no tablet da máquina (o servidor marca os instantes)
  ou início e fim digitados para um rolo/bobina inteiro; informa o peso. O sistema
  soma as rotações do intervalo (buscando as leituras cruas na plataforma, para não
  depender da grade de 1 min) e calcula `k medido = kg × 60 ÷ rotações`, mostrando o
  k atual e a diferença em %. Amostras de pelo menos 3 min (ou o rolo inteiro): 1 min
  sofre com o relógio.
- **Aplicar** (permissão nova *Extrusão*): vale dali em diante; na OP em andamento há
  a opção "recalcular desde o início da OP" (as rotações estão gravadas). OP
  concluída não muda sozinha.
- **Histórico do k** por produto × extrusora, com gráfico: queda contínua sugere
  desgaste de rosca/cilindro ou tela entupida — com o módulo Manutenção, vira alerta
  e sugestão de OS.

**Como ficou (Fase 2)**: só o cadastro, em Configurações → Extrusoras (a aba Extrusão
da Fábrica é da Fase 3): ponto de referência (rpm, kg/h) → k, por produto em kg ou
padrão da extrusora, e o "aplicar desde", que refaz o kg das linhas que usam aquela
vazão a partir do instante dado. Pesagem, calibrações (a tabela
`extrusao_calibracoes` já existe) e histórico do k ficam para a Fase 3.

**Como ficou (Fase 3, 19/12/2026)** — `app/mes/extrusao_calibracao.py` e migração V17:

- **Pesagem**: amostra pelo servidor (`extrusao_amostras`, uma por extrusora; começar,
  terminar, cancelar) ou início e fim digitados; 3 min a 24 h; até 100.000 kg. As
  rotações saem das leituras gravadas em `extrusao_leituras` (a cada 10 s), não da
  grade de 1 min e sem nova ida à plataforma; descontam lacunas e rosca em vazio.
  Guarda rotações, rpm média, cobertura (fração do intervalo com leitura), tempo
  parado, k usado (o vigente quando a pesagem foi registrada), estimado e k medido.
  Pesagem cujas leituras ainda não chegaram fica `pendente` e é refeita a cada
  passada da coleta;
  depois de 30 min fecha com o dado que houver. Cobertura abaixo de 95% = pouco
  confiável (fora da tendência e dos alertas). A OP da pesagem é a que rodou no
  intervalo; intervalo com duas OPs de produtos diferentes é recusado.
- **Aplicar**: só pela permissão *Extrusão*, nunca automático. Destino: produto da OP
  ou padrão da extrusora; opção "refazer desde o início da OP" (OP em andamento ou
  pausada; concluída não muda). Grava em `extrusao_vazoes` pelo mesmo caminho do
  cadastro, com revisão, e o webhook `extrusao.fator_aplicado`.
- **Histórico do k** (`extrusao_k_historico`): toda troca — cadastro, aplicação de
  pesagem, API, exclusão — com origem, usuário e a pesagem que originou. A V17
  semeia o histórico com as vazões que já existiam.
- **Tendência**: reta (mínimos quadrados) do k medido no tempo, com as pesagens
  confiáveis dos últimos 90 dias; aparece com 3 pesagens. Queda de 5% ou mais entre a
  primeira e a última, cobrindo 7 dias ou mais, vira alerta (com o módulo Manutenção,
  a tela oferece abrir OS de inspeção).
- **Alertas**: queda do k, extrusora sem k que já tem pesagem confiável e última
  pesagem 5% ou mais longe do estimado sem aplicar.
- Conferido ao vivo em 19/12/2026 com a extrusora fictícia: rolo de 30 min pesado
  (75,3 kg) deu k medido 0,14021 contra ≈ 0,138 do gabarito do simulador para aquele
  produto (a tela entupindo e o lote mexem no k real); aplicado como padrão com
  "refazer desde o início da OP", a OP em andamento passou a contar 850 kg.

### 5.7 OEE da extrusora

- **Disponibilidade**: igual (paradas pela rotação, com a classe da legenda).
- **Performance** = tempo ideal ÷ tempo produzindo, com tempo ideal = kg ÷ vazão
  nominal. Na prática é rpm média produzindo ÷ rotação nominal. Sem vazão nominal, a
  referência é o kg/h que a própria extrusora sustentou no período (percentil 80 dos
  minutos produzindo), marcada com `*` — o mesmo espírito do percentil 20 do ciclo
  nas injetoras.
- **Qualidade** = (kg − refugo) ÷ kg; refugo em kg (purga/borra, aparas, fora de
  especificação), com motivo.

Exemplo — turno de 8 h, 1 h de paradas não planejadas, 800 kg, vazão nominal
130 kg/h, 24 kg de refugo:

```
Disponibilidade = 7 ÷ 8              = 87,5%
Performance     = (800 ÷ 130) ÷ 7    = 87,9%
Qualidade       = (800 − 24) ÷ 800   = 97,0%
OEE                                   = 74,6%
```

Consolidado da fábrica: disponibilidade e performance já somam tempos (servem para
injetora e extrusora juntas); a qualidade consolidada passa a ser ponderada pelo
tempo ideal quando houver unidades diferentes.

**Como ficou (Fase 2)**: como acima. O percentil 80 usa os minutos com kg e pelo
menos 30 s de dado, e precisa de 20 deles. A qualidade consolidada com peças e kg é
ponderada pelo **tempo produzindo** das máquinas de cada unidade (não pelo tempo
ideal, que não existe para quem está sem ritmo nominal). O exemplo acima dá 87,5% /
87,9% / 97,0% / 74,6% no teste.

### 5.8 Telas

- **Fábrica → Visão geral e TV**: cartão da extrusora com rpm do motor (e da rosca,
  se houver redução), kg/h agora, kg no turno, OP e %, operador; situação
  produzindo / parada / sem dados.
- **Fábrica → aba Extrusão** (nova, do módulo): agora nas extrusoras; gráfico do dia
  por minuto (rpm e kg/h, paradas sombreadas, trocas de OP); Vazões; Calibrações
  (pesagens e histórico do k); Saúde da coleta (% do tempo com dado, lacunas,
  reinícios do totalizador, estimado × pesado).
- **Ordens**: quantidade e produzido em kg; ação *pesagem*.
- **Configurações → Máquinas**: tipo e parâmetros da extrusora. **→ Coleta MES**:
  labels `rpm`, `rotacoes`, `corrente`.
- **Rastreabilidade**: lote em kg com rpm média, kg/h, k usado e as pesagens do período.
- **Códigos de parada**: lista sugerida de extrusão para importar — troca de tela,
  troca de matriz, troca de cor/material, aquecimento, falta de material, quebra do
  produto/balão, puxador/bobinador, setup de partida...

**Como ficou (Fase 2)**: cartão da Visão geral com rpm, kg/h agora (ou "sem vazão
(k) cadastrada"), kg da OP e do dia; TV com a rpm no lugar do ciclo; OEE com `*`
para a vazão estimada; Configurações → Extrusoras (tipo, parâmetros e vazões) e
Coleta MES com `rpm`, `rotacoes` e a retenção das leituras. O resto desta seção é da
Fase 3.

**Como ficou (Fase 3)** — `app/templates/_mes_extrusao.html` e
`app/mes/extrusao_painel.py`: aba **Extrusão** com KPIs, "Agora nas extrusoras"
(situação, rpm e corrente, kg/h agora, kg no turno e no período, k vigente, amostra),
gráfico do dia em SVG sem biblioteca (rpm média com faixa mínima–máxima, kg/h,
corrente, paradas, faixa das OPs, pesagens; baldes de 1 min até ~720 pontos; hover),
pesagens do período, histórico do k (degraus do vigente, pontos medidos, tendência),
saúde da coleta e o atalho para as vazões em Configurações. Visão geral: alerta da
extrusão e cartão com "rosca em vazio", kg/h agora e kg no turno; TV com kg/h em
destaque (rpm sem k); Ordens: ação *pesagem* e selo "pesado ±x%"; lote: rpm média,
kg/h, k usado e pesagens; Códigos de parada: "Sugestões para extrusão" (15 paradas
típicas nos próximos códigos livres, pulando os já publicados pelas máquinas).
Corrigido de passagem: em Configurações, as variáveis do bloco `content` não chegavam
ao bloco `scripts` do Jinja, e a tabela Extrusoras ficava sempre desabilitada.

### 5.9 Gestão fabril em kg

- **Ficha técnica** por kg de produto, com ajudante de formulação em % (ex.: PEAD 96%
  + master 3% + aditivo 1% → 0,96 / 0,03 / 0,01 kg por kg, mais a perda).
- **Estoque**: acabado em kg; a baixa automática já é "produzido × ficha × (1 +
  perda)" — vale como está.
- **Custos**: padrão por kg = matéria-prima + R$/h ÷ vazão nominal.
- **PCP**: duração = kg ÷ vazão nominal; a troca entre produtos (ou matrizes)
  diferentes usa o tempo de setup que já existe. Ordem de cores (claro → escuro)
  fica para depois.
- **Pedidos e expedição**: em kg; no romaneio, peso = quantidade e "kg por volume"
  (rolo, bobina, fardo).

**Como ficou (Fase 4)**: `ritmo.vazao_h()` dá a vazão nominal de uma OP em kg — a do
produto na extrusora, senão a padrão dela; produto em kg fora de extrusora não tem — e
é a mesma para previsão de término (OP sem produção nas últimas 2 h), PCP (duração =
kg ÷ vazão) e custos (padrão por kg = Σ ficha × (1 + perda) × custo + R$/h ÷ vazão).
No PCP, a troca na extrusora é de produto ou de matriz (o molde da OP, quando
informado); nas injetoras nada mudou. A extrusora só recebe OP em kg: pela tela
(nova OP, editar, mover no PCP) OP de produto em peças é recusada, e a que vier do
ERP aparece marcada "produto em peças numa extrusora", fora do Gantt. Ficha técnica
do produto em kg: coluna Formulação % na tela (o % não é gravado: é a quantidade por
kg × 100; a API devolve `pct` e `formulacao_pct`), soma das matérias-primas em kg,
embalagem direto por kg, Matriz no lugar do Molde, sem galho nem "pelo peso".
Estoque (baixa pela formulação), MRP, pedidos e expedição já funcionavam em kg desde a
Fase 1 e ficaram provados de ponta a ponta numa extrusora
(`tests/test_extrusao_gestao.py`). Ficaram para depois: ordem de cores no PCP (feita na
Fase 5, seção 5.11) e o desempenho do operador em kg (a produção por operador soma kg
à parte, mas o desempenho ainda é só de peças).

### 5.10 API, IA, licença e permissões

- **API v1**: quantidades decimais + `unidade`; rotas novas
  `GET/POST /api/v1/extrusao/vazoes`, `POST /api/v1/extrusao/pesagens` (balança ligada
  a um PC ou supervisório) e `GET /api/v1/extrusao/situacao`. Webhook
  `extrusao.fator_aplicado`.
- **IA**: consultas de extrusão em `app/ai/mes_tools.py` (extrusoras agora, vazões e
  calibrações) e textos em `app/ai/contexto_mes.py`, como manda a regra dos módulos.
- **Licença**: `Modulo("extrusao", ...)` no `app/modulos/catalogo.py` (grupo MES),
  incluído nos modelos de `tools/licenca/modelos.json`; extrusora conta no limite de
  máquinas. Sem o módulo, não dá para marcar máquina como extrusora.
- **Permissões**: *Extrusão* (vazões, aplicar calibração, parâmetros da extrusora) —
  supervisor e técnico por padrão; pesagem com *Apontar*.
- **Docs**: seção nova no `docs/MES.md` e no manual (Claude Docs).

**Como ficou (Fase 2)**: módulo `extrusao` no catálogo (grupo MES), no modelo "mes"
e num modelo novo "Extrusão" (com qualidade, manutenção, PCP, mão de obra, processo e
estatística); permissão *Extrusão* para supervisor e técnico; rotas das telas
`/api/mes/extrusao/maquinas` e `/api/mes/extrusao/vazoes`. A ingestão roda com ou sem
o módulo (máquina que já é extrusora continua contando); sem ele não dá para marcar,
configurar nem cadastrar vazões. Seção 6h5 no `docs/MES.md`. API v1, webhook, IA e
manual ficam para a Fase 3.

**Como ficou (Fase 3)**: API v1 `GET /extrusao/situacao`, `GET|POST /extrusao/vazoes`
(item pelo `k` ou por `rpm_nominal` + `vazao_nominal_kg_h`, com `aplicar_desde`),
`GET|POST /extrusao/pesagens` (por período, máquina ou OP; envio com `maquina`,
`inicio`, `fim`, `kg`) e `GET /extrusao/historico-k`, todas exigindo o módulo; envio
com chave de escrita. Webhook `extrusao.fator_aplicado`. IA: `extrusao_agora`,
`extrusao_pesagens`, `extrusao_historico_k` e `extrusao_saude`, com os textos em
`contexto_mes.py`. Rotas das telas em `app/mes/rotas_extrusao.py` (painel, gráfico,
histórico do k, pesagens, aplicar, amostras, alertas, motivos sugeridos). Manual
(Claude Docs) a atualizar.

### 5.11 Opcionais (Fase 5)

Escolhidos para a primeira rodada: ordem de cores no PCP e preventiva por horas de
rosca/kg. Os demais (balança no fechamento, OP em metros, dosador gravimétrico,
coleta multiplataforma, rota em lote no NEXUS CORE) seguem sob demanda.

**Como ficou (Fase 5)**:

- **Migração V18**: `produtos.cor` (nome, até 40 caracteres) e `produtos.cor_tom`
  (0 = natural/mais claro … 9 = preto/mais escuro); `manut_planos.intervalo_horas` e
  `manut_planos.intervalo_kg` (opcionais, maiores que zero).
- **Ordem de cores no PCP** (`app/mes/pcp.py`): na fila da extrusora, a troca para um
  tom menor que o da OP anterior soma `pcp_purga_min` (Configurações → Coleta MES,
  padrão 60 min) à troca de produto — barra laranja no Gantt, chip "purga" e "N
  purgas" por máquina. `ordem_por_cor()` + `ordenar_por_cor()` (botão na fila,
  `POST /api/mes/pcp/ordenar-cor`, permissão *Planejar OP*, auditado) gravam a fila a
  partir da cor que está rodando: o mesmo produto dela primeiro, os tons iguais ou
  mais escuros em ordem, uma volta só para os mais claros; no mesmo tom, mesmo
  produto e matriz juntos e o prazo mais cedo antes; OP de produto sem tom vai para o
  fim, na ordem em que estava (OP sem produto também, sem pedir o tom). Cor e tom no
  cadastro do produto só com o módulo Extrusão; na injetora a cor não entra na troca.
- **Preventiva por horas de rosca e kg** (`app/mes/manutencao.py`): só para extrusora;
  o intervalo em dias continua obrigatório e vence o que chegar primeiro. Horas = os
  segundos com rotação das contagens (rosca em vazio e parada não entram); kg = os da
  extrusora, refugo incluído; desde a última preventiva (ou a criação do plano).
  *Perto* a partir de 90%; a data da próxima por horas/kg sai do ritmo dos últimos 14
  dias (ou dos dias com coleta, se ela começou depois); `vence_por` e `proxima_por`
  dizem o que vence primeiro e de onde veio a data. As somas ficam 5 minutos em cache
  (um ano de minutos leva ~0,2 s e os avisos da Visão geral pedem a cada 30 s).
  Editar o plano sem mexer na data não regrava mais a "última feita".
- **IA**: `pcp_programacao` traz cor, tom, purga e `purga_min`; `manutencao_preventivas`
  e os textos de `contexto_mes.py` explicam horas/kg e a purga.
- Testes em `tests/test_extrusao_opcionais.py`.

---

## 6. Fases

| Fase | O quê | Pronto quando | Tamanho |
|---|---|---|---|
| **0 — Piloto de medição** (campo, em paralelo à Fase 1) | 1–2 extrusoras, 2–3 produtos; firmware com `rpm` a cada 10 s, `rotacoes` e `corrente`; 10+ pesagens cronometradas por produto em 3 rotações diferentes | sabemos se 1 k por produto basta (linearidade), o erro estimado × pesado e de quanto em quanto tempo recalibrar | firmware + campo |
| **1 — Quantidade com unidade** (feita em 18/12/2026) | decimais e unidade em OP, refugo, lote, pedido, estoque, telas, CSV, PDF e API; totais por unidade; ritmo nominal numa função | os testes atuais passam e os números das injetoras (OEE, previsão, PCP, custos) ficam idênticos na base da Nitron; um produto em KG funciona de ponta a ponta | grande |
| **2 — Extrusora no MES** (feita em 19/12/2026) | V16; tipo de máquina; rpm → kg e rotações → kg; paradas pela rotação; status; vazões (cadastro simples); OEE; descoberta e variáveis por tipo; cliente jkcontrol sem o corte de 5.000; módulo na licença | séries simuladas (lacunas, paradas, troca de OP, virada de turno) dão os kg e o OEE da conta à mão; reprocessar a janela não muda nada; a extrusora do piloto aparece produzindo | grande |
| **3 — Calibração e telas** (feita em 19/12/2026) | aba Extrusão, pesagem, histórico do k, saúde da coleta, carga do motor, TV, genealogia, motivos sugeridos, IA, docs e manual | o operador pesa, o supervisor aplica o k pela tela e cada OP mostra estimado × pesado | média |
| **4 — Gestão fabril em kg** (feita em 19/12/2026) | formulação em %, estoque, custos, PCP, pedidos e expedição conferidos em kg | um pedido em kg vai do PCP à expedição com baixa de MP pela formulação | média |
| **5 — Opcionais, sob demanda** (ordem de cores no PCP e preventiva por horas/kg feitas em 19/12/2026) | balança no fechamento (rolo/fardo com etiqueta e peso real), OP em metros (peso linear g/m) e velocidade do puxador, dosador gravimétrico como fonte de kg, preventiva por horas de rosca/kg, coleta multiplataforma, rota em lote no NEXUS CORE, ordem de cores no PCP | — | por item |

A Fase 1 vem antes porque mexe no núcleo que as 45 injetoras da Nitron usam; separada,
dá para provar que nada mudou para elas antes de a extrusão entrar.

---

## 7. Decisões (com a recomendação)

1. **Fonte do kg** — `rpm` já no piloto; `rotacoes` como padrão dos gateways novos
   (não perde produção na queda de rede).
2. **Onde mora o k** — produto × extrusora, com o padrão da extrusora de reserva.
3. **Recalibrar corrige o passado?** — Não por conta própria: vale dali em diante; a
   OP em andamento pode recalcular desde o início; OP concluída só por reprocesso do
   gestor.
4. **Licença vencida há mais de 30 dias** — a coleta das extrusoras continua
   (produção nunca deixa de ser registrada); travam só vazões e calibração. É
   diferente de Processo e Estoque, que param de gravar no modo leitura — mas, sem a
   coleta, a extrusora ficaria sem produção nenhuma.
5. **Unidade da OP** — kg na primeira versão; metros ou peças pelo peso linear depois.
6. **Grade** — 1 minuto em `contagens`.
7. **Balança** — pesagem de amostra na primeira versão; pesagem de fechamento (rolo a
   rolo) como opcional.
8. **Plataforma** — cliente de extrusão 100% no jkcontrol.online; multiplataforma só
   com cliente misto.

---

## 8. Riscos

| Risco | O que fazer |
|---|---|
| k errado ou desatualizado → kg errado | calibração fácil, histórico do k, estimado × pesado por OP, "estimado" escrito na tela |
| Rosca girando sem material | `corrente`/`torque` no firmware; sem eles, avisar na implantação que o kg pode sair a mais |
| Regressão nas injetoras ao mexer na quantidade | Fase 1 isolada, testes de regressão e conferência dos números da Nitron antes e depois |
| Corte de 5.000 pontos e 1 requisição por variável no jkcontrol.online | itens 2 e 3 da seção 5.5, dentro da Fase 2 |
| Firmware publica Hz e não rpm | funciona: k e rotação mínima na mesma grandeza; a tela mostra a unidade configurada |
| Volume de linhas | 1 por minuto é aceitável; compactação só se aparecer lentidão |

---

## 9. Testes

- Integração rpm → kg: lacunas, limiar, minuto na virada de turno, ponto atrasado,
  reprocessamento idêntico.
- Totalizador: reinício, salto impossível, leitura na troca de OP.
- Paradas: histerese, duração mínima, parada que já estava aberta no início do histórico.
- OEE da extrusora e consolidado com injetora + extrusora.
- Quantidade decimal em OP, refugo, lote, estoque, pedido e API.
- Regressão: todos os testes atuais e os números da Nitron iguais.
- Simulador `tools/simular_extrusora.py` (feito em 18/12/2026): publica no
  jkcontrol.online a extrusora fictícia `jkcontrol_extrusora_sim01`, como o gateway
  da seção 4 — rpm e corrente a cada 10 s, totalizador `rotacoes`, temperatura e
  pressão da massa, cartões de OP, operador, motivo e qualidade. O roteiro é
  determinístico (trocas de OP com setup, troca de tela, falta de material com a rosca
  em vazio, quebra às vezes sem cartão, micro-paradas, uma queda de rede por dia) e o
  `--gabarito` grava o esperado — kg reais, kg pelo k nominal, paradas — para conferir
  a ingestão. Rodar de novo continua de onde a plataforma parou; `--ao-vivo` segue em
  tempo real; `--seco` só mostra.
- Fase 2 (19/12/2026): `tests/test_extrusao.py` cobre os itens acima de rpm,
  totalizador, paradas e OEE, mais a coleta por tipo, a API e a licença, a janela
  cortada do jkcontrol.online e o gabarito do simulador. Regressão das injetoras: a
  suíte inteira passa, o retrato sintético dos números (OEE, previsão, PCP, custos)
  deu 0 diferença e as variáveis coletadas são as mesmas. Na base real da Nitron,
  conferir na cópia do banco antes do deploy, como na Fase 1.

---

## 10. Fora do escopo

- Escrever no inversor ou mudar setpoint: o MES só lê.
- Financeiro, fiscal e RH (regra do plano modular).
- Um MES separado para extrusão.

## 11. Para confirmar com o cliente piloto

- O que extrudam (tubo, perfil, filme, chapa) — define se a OP em metros entra cedo.
- Marca/modelo dos inversores, como a rotação é lida hoje (Modbus ou saída
  analógica) e de quanto em quanto tempo é publicada.
- Em qual organização do jkcontrol.online as extrusoras publicam e com que label (o
  token `ag_` é por organização; a do `.env` não tem nenhuma extrusora).
- Se há balança na saída da linha (e se dá para ligá-la ao sistema).
- Se a fábrica também tem injetoras, e em qual plataforma.
