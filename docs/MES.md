# MES — execução da manufatura

Módulo que transforma o que as injetoras publicam em produção rastreável: ordens
de produção, peças por máquina e por turno, paradas com motivo, OEE e lotes. Com o
módulo Extrusão, as extrusoras entram também, com a produção em kg pela rotação do
motor (seção 6h5).

Desenvolvido e validado com uma fábrica de 45 injetoras (firmware JKControl
V12.x). Nada é fixo para ela — nomes de variáveis, turnos e
a legenda dos cartões são configuráveis por empresa.

---

## 1. Como funciona

```
 injetoras ──MQTT──▶ jkcontrol.online, ou a ──(API, a cada minuto)──▶ coletor
                     plataforma da fábrica                               │
   mes.db (SQLite local) ◀─ ingestão: ciclos, contagens, paradas, lotes ◀┘
        │
        └──▶ painéis (/mes) · API do ERP (/api/v1) · webhooks
```

- O **coletor** roda dentro do app. A cada minuto pergunta à plataforma quando cada
  variável publicou pela última vez (uma consulta leve para a conta inteira), busca só
  as que podem ter leitura nova e grava em `mes.db`. Abrir os painéis não consulta a
  plataforma.
- Na ativação ele traz o histórico (3 dias por padrão; "Dias de histórico trazidos ao
  ativar") e o estado em que cada máquina já estava: cavidades, base do totalizador, se
  estava parada. Refugo digitado antes desse período não entra. Máquina que entra depois
  traz o mesmo histórico, só o dela.
- Se o app ficar desligado, ou a rede ou a plataforma cair, a coleta recomeça do ponto
  em que parou quando voltar: a lacuna é preenchida. Enquanto dura, a aba Coleta MES
  mostra o erro.
- Rodar com **um único processo** (`uvicorn` sem `--workers`): dois processos
  seriam dois coletores.

### O que é lido das máquinas

| Dado | Variável padrão | Uso |
|---|---|---|
| Tempo de ciclo | `ciclo` | ciclo real; o contexto traz o nº da OP |
| Totalizador de peças | `injecao_hora` | **fonte das peças produzidas** |
| Parada | `parada` | eventos de parada |
| Cartão de máquina | `maq_rfid` | motivo da parada |
| Cartão do operador | `fun_rfid` | quem estava na máquina |
| Cartão da OP | `op_rfid` | qual OP está rodando |
| Cartão da qualidade | `quali_rfid` | aprovado / reprovado |
| Cavidades | `cavidade` | peças por ciclo |
| Tempo de alerta de parada | `alertaparada` | quanto recuar o início da parada (regra 3) |
| Refugo apontado na máquina | `refugo` | refugo da OP; contexto `unidade`: `peca` ou `kilo` e, se vier, a OP (`op_rfid`) (seção 6c) |
| Diagnóstico | `cont_bloq`, `reset_reason` | contagem bloqueada, reinícios |
| Rotação do motor (extrusora) | `rpm` | kg, situação e paradas da extrusora (seção 6h5) |
| Totalizador de rotações (extrusora) | `rotacoes` | kg da extrusora, quando é a fonte |

Os nomes são editáveis em **Configurações → Coleta MES**. Variável em branco não é coletada.
Cada máquina pede só o que o tipo dela usa: a injetora não pede `rpm` nem `rotacoes`;
a extrusora não pede ciclo, totalizador de peças, parada, cavidades nem diagnóstico.

### Quatro regras que explicam os números

1. **As peças vêm do totalizador, não da contagem de ciclos.** Quantas leituras de
   `ciclo` a máquina publica depende do firmware: o Display 43B (desde a v2.2.2), uma por
   injeção; o V12.x, uma a cada 2, e contar leituras daria metade da produção. O Nexus vem
   ajustado para o 43B. Com painéis V12.x, "Ciclos da máquina por leitura de ciclo
   publicada" (Configurações → Coleta MES) vai para 2, senão a saúde da contagem não
   percebe a perda. É um valor só para a instalação inteira.
2. **Cada leitura do totalizador vale para o intervalo que ela cobre.** A leitura
   das 14:00 conta o que foi feito das 13:45 às 14:00, então pertence ao turno que
   terminou às 14:00 — não ao seguinte.
3. **A parada começa quando a máquina parou, não quando o dispositivo avisou.** O
   firmware só publica `parada = 1` depois de 5 minutos sem injeção; o MES desconta
   esse atraso: o valor da variável `alertaparada` da máquina ou, sem ela,
   `alerta_parada_s`. O `alertaparada` é lido como o firmware lê: abaixo de 1000 são
   segundos (como o jkcontrol.online manda), de 1000 para cima, milissegundos (como no
   firmware V12.x, 300000).
4. **O cartão de OP zera o totalizador do painel, e cada OP conta do zero.** O que o
   painel já tinha contado antes do primeiro cartão não entra na OP: fica na produção da
   máquina, sem OP, e só desde que o MES a acompanha. O cartão de molde não zera, e a
   contagem segue na OP que está na máquina. Sem rede na hora da troca, o painel guarda a
   contagem final e o cartão, e as peças entram na OP certa quando a rede volta.

---

## 2. Colocar para funcionar

1. A **chave de leitura** da conta (começa com `ag_`): na plataforma, em **Segurança & API**,
   gerar uma com o nível **VIEWER (Apenas Leitura)** e colar em **Configurações → Coleta MES →
   Trocar a chave de leitura da plataforma**, ou no `.env` (`JKCONTROL_TOKEN`). Os dados vêm do
   jkcontrol.online ou da mesma plataforma instalada na fábrica: nesse caso, no `.env`,
   `JKCONTROL_BASE_URL` com o endereço que se abre no navegador (ex.:
   `http://192.168.0.10:8080`), e a chave é criada nela. É uma origem por vez; o topo das
   telas mostra qual.
2. **Configurações → Coleta MES → Máquinas do MES**: a lista traz todos os dispositivos
   da conta. Marcar os que são máquinas da fábrica e salvar; **Marcar todas que publicam
   ciclo** marca de uma vez as que produziram nos últimos 30 dias. Para o nome aparecer no
   painel quando alguém passa o crachá, colar também a chave ADMIN (seção 4a).
3. **Ativar coleta**, no alto da mesma página.
4. **Configurações → Códigos de parada**: dar nome aos códigos (seção 4).
5. Abrir **Fábrica** (`/mes`).

Desligar de emergência sem mexer na tela: variável de ambiente `MES_COLETOR=0`.

### Escolher as máquinas

Só é coletado o que está marcado na lista **Máquinas do MES**. O dispositivo criado depois na
plataforma aparece nela e espera o gestor: a conta também tem o que não é máquina, como
medidor de água, gateway e painel de bancada.

- **Incluir** (marcar e salvar): a máquina entra na hora, já com o que publicou nos últimos
  dias ("Dias de histórico trazidos ao ativar"). Com o módulo Extrusão, a que publica `rpm`
  ou `rotacoes` e não tem `ciclo` entra como extrusora (seção 6h5).
- **Acertar o nome e o label antes de incluir.** O label é o código da máquina: sai nos
  lotes, nas etiquetas e nas integrações. O nome é copiado quando ela entra e não acompanha
  o que mudar depois na plataforma.
- **Tirar** (desmarcar e salvar): a máquina sai dos painéis e do OEE, a OP que estiver
  rodando nela é pausada e o painel deixa de receber o nome. O histórico fica nas telas de
  consulta.
- **Pôr de volta** (marcar de novo): ela continua com o nome, o histórico e o acesso ao
  crachá que tinha. A OP não recomeça sozinha: iniciar na tela, ou passar o cartão. Se a
  máquina ficou fora por mais tempo que os "Dias de histórico", só esses últimos dias entram:
  o que ela fez antes deles, fora do MES, não vira produção nem parada.
- Máquina não sai da lista por ficar parada. A que foi apagada na plataforma aparece como
  **não existe mais na plataforma**: desmarcar.
- Plataforma instalada na fábrica: da versão 3.9.1 em diante (aparece na tela de login
  dela). O painel publica no servidor gravado no firmware dele: para usar a plataforma da
  fábrica, o firmware tem que apontar para ela.

### Trocar a chave de leitura

Quando a plataforma recusa a chave (**HTTP 401**: ela foi excluída lá, ou está errada), a
coleta para e o campo para trocar se abre sozinho em **Configurações → Coleta MES**. Só o
gestor troca.

- A chave é **testada antes**: a tela recusa a que a plataforma não aceita e a que pode mais
  do que ler (MANAGER e ADMIN), porque esta fica guardada. Se a nova não servir, a que estava
  em uso não muda.
- **Nada se perde** com a coleta parada: com a chave nova, ela segue de onde estava.
- Enquanto isso, a lista mostra só as máquinas que já estão no MES, e ainda dá para tirar uma.
- **Cada Nexus usa a sua chave.** Dar a ela o nome da instalação: na plataforma só o nome
  aparece, e excluir a chave errada para a coleta de quem a usa.
- Ela fica no `mes.db`, vai junto no backup e não aparece em tela nenhuma. Vale a mudança
  mais recente: se `JKCONTROL_TOKEN` mudar depois no `.env`, volta a valer a de lá.

### Instalação que coletava pela Ubidots

Desde a versão 1.18.0 (24/12/2026) a Ubidots não é mais uma origem de dados: entram só os
dispositivos do jkcontrol.online ou da plataforma da fábrica. **Enquanto for preciso
acompanhar as máquinas que publicam na Ubidots, não atualizar essa instalação.** Ao
atualizar:

- A **coleta fica desligada** até o gestor marcar as máquinas novas na lista e clicar em
  **Ativar coleta**.
- Na ativação, as **máquinas antigas saem dos painéis e do OEE**, e a OP que ainda constar
  como rodando nelas é pausada. OPs, lotes, paradas e rastreabilidade delas continuam nas
  telas de consulta.
- Dispositivo com o **mesmo label** de uma máquina antiga é a mesma máquina: marcado na
  lista, segue com o nome e o histórico que ela já tinha. Com outro label, é uma máquina nova.
- Voltar para a versão anterior só restaurando o backup de antes da atualização.

---

## 3. Ordens de produção

A OP é identificada pelo **número**. Ela pode nascer de quatro jeitos:

| Origem | Como |
|---|---|
| Tela | **Nova OP**, em PCP → Ordens (sem o PCP, em Fábrica → Ordens) |
| Cartão na máquina | o operador bate o cartão da OP; se o MES não conhece o número, cria a OP na hora, sem produto nem quantidade ("sem cadastro") |
| ERP | `POST /api/v1/ordens` |
| CSV | Configurações → Integrações |

Como o número é a chave, importar do ERP uma OP que já nasceu do cartão **só
completa o cadastro** — a produção contada é mantida.

**Gravar o cartão não cria a OP.** Ela nasce quando o cartão passa no leitor da máquina. Se a OP
já foi criada com o mesmo número, pela tela ou pelo ERP, o cartão cai nela. A tela que grava o
cartão avisa quando o Nexus ainda não tem a OP e oferece o cadastro na hora (seção 6i).

Estados: planejada → liberada → em produção ⇄ pausada → concluída (ou cancelada).

- A mesma OP pode rodar em mais de uma máquina ao mesmo tempo. O cartão de cada uma
  mostra as peças e o refugo **dela**; o total da OP, com a meta, aparece à parte.
- A OP só sai de "em produção" quando sai de todas as máquinas. Se uma delas parou de
  publicar com a OP aberta, desmarque-a em Configurações → Coleta MES: a OP segue nas outras.
- Cartão batido de novo reabre uma OP concluída.
- Cartão errado: bater em seguida o da OP certa, que volta para a máquina na hora. As
  peças feitas entre um e outro ficam na OP do cartão errado.

### Onde se planeja e onde se executa

Com o módulo **PCP** em uso, cada tela fica com uma parte:

| | O que se faz | Onde | Permissão |
|---|---|---|---|
| **Planejar** | Nova OP, completar, liberar, editar, cancelar e reabrir | **PCP → Ordens** | *Planejar OP* |
| **Executar** | iniciar, pausar, concluir, refugo, matéria-prima, pesagem e inspeção | **Fábrica → Ordens** | *Executar OP*, *Apontar* e *Inspecionar* |

PCP → Ordens tem também as ações de executar, para quem tem as duas permissões não precisar
trocar de tela. Quem planeja vê em Fábrica → Ordens o atalho **Planejar no PCP**. Quem só
executa não abre o PCP e trabalha em Fábrica → Ordens, como sempre.

Sem o PCP na licença, com a licença dele vencida ou com o PCP escondido do menu
(Configurações → Geral → Módulos), as duas partes ficam em **Fábrica → Ordens**. Criar OP não
depende do módulo.

### Completar a OP que nasceu do cartão

A OP que nasceu do cartão aparece **sem cadastro** e com o botão azul **completar**, para quem
tem a permissão *Planejar OP*:

- em **Ordens**, ao lado do aviso *sem cadastro* (ou *sem quantidade*, se só falta ela). Em
  Fábrica → Ordens, com o PCP em uso, o botão abre a janela no PCP
- em **PCP → Programação**, na fila da máquina

A janela pede o produto e a quantidade planejada. Um código de produto que ainda não existe é
cadastrado junto. O que a máquina já produziu continua na OP, e o progresso e a previsão de
término passam a aparecer. Ao salvar em Ordens, uma OP nova ou completada, a tela mostra a lista
em que ela está.

### Quando a OP termina

Chegar à quantidade planejada **não encerra** a OP. Ela segue em produção e contando, com o
aviso **quantidade atingida** na lista de ordens, no cartão da máquina (Fábrica, Ao vivo e TV)
e no PCP. O painel da máquina também recebe o aviso (seção 4b). Só peça boa conta: um refugo lançado depois pode tirar o aviso. A OP sem quantidade,
como a que nasceu do cartão, só avisa depois que completarem o cadastro. O percentual chega a
100% só com a quantidade feita; antes disso, o máximo é 99,9%.

Ela passa a **concluída** quando:

- o cartão de outra OP passa na máquina e a quantidade já foi atingida
  (`auto_concluir_na_troca`). Se ainda falta, ela fica **pausada**
- alguém clica em **concluir**, na lista de ordens ou no cartão da OP no PCP (permissão *Executar OP*). A
  tela pergunta antes, com o que falta e as máquinas em que a OP roda: ela termina em todas.
  Se a máquina continuar rodando com o cartão dessa OP, o próximo ciclo reabre a OP; passe
  antes o cartão da próxima
- alguém inicia outra OP na máquina pela tela, com a opção **Concluir a OP que está lá**
- ficou pausada pela troca de cartão e não voltou à máquina em 7 dias (`auto_concluir_dias`)

A lista **Encerradas**, em Ordens, mostra cada OP com a situação (concluída ou cancelada) e o
dia e a hora em que terminou, da última para a primeira. Na que saiu pela troca de cartão ou
pelos 7 dias, vale a hora em que ela deixou a máquina. A lista de ordens se atualiza sozinha a
cada 30 s.

### Unidade: peças ou kg

A quantidade da OP — e do refugo, lote, pedido, estoque e romaneio — está na
**unidade do produto** (Configurações → Produtos → Unidade):

- **Peças (PC)**, o padrão: número inteiro, como sempre. Outro texto vindo do ERP
  (UN, CX…) também conta como peça.
- **Quilos (KG)**: até 3 casas decimais ("1.250,5 kg"); o custo sai por kg, a
  expedição em kg por volume e o peso do item no romaneio é a própria quantidade.
- **Peças e kg nunca se somam**: com os dois na fábrica, a produção aparece por
  unidade ("12.340 pç · 3.420,5 kg"). Fábrica só com peças vê as telas como antes.
- A unidade trava depois que o produto tem OP, pedido, estoque ou ficha técnica —
  para a outra unidade, cadastre outro produto.
- OP de conjunto conta peças: produto em kg não pode ter vários moldes.
- Numa **extrusora** o kg é medido pela rotação do motor e a vazão nominal (kg/h)
  vem do cadastro de vazões (seção 6h5): a do produto naquela extrusora, senão a
  padrão dela. OEE, previsão de término, PCP e custos usam essa vazão; a ficha
  técnica do produto em kg é por kg, com a formulação em % (seção 6d). Produto em
  kg feito fora de uma extrusora não tem ritmo nominal: a performance do OEE fica
  vazia, o PCP e os custos avisam "sem vazão nominal" e o tempo dessa máquina fica
  fora da performance da fábrica e do desempenho e peças/h do operador —
  performance desconhecida não conta como 0%.

### Molde da OP

No formulário da OP (Nova OP / editar), o campo **Molde** lista primeiro os moldes
ligados ao produto. Ciclo e cavidades em branco herdam do molde (o campo mostra o
valor herdado). Se o produto tem um molde só, ele já vem escolhido. Com o molde
informado, a OP começa sozinha quando esse molde cicla na máquina (início automático).

### OP de conjunto (produto completo feito com vários moldes)

Quando o produto completo precisa de peças de moldes diferentes — ex.: balde =
1 corpo + 1 tampa + 2 alças —, marque **"Produto completo montado com peças de
moldes diferentes"** e preencha uma linha por peça: **molde**, **máquina** e
**peças por conjunto**.

```
OP-3001  Balde 20 L completo   quantidade 5.000
  M-CORPO  ×1  Injetora 01   4.800 peças  → 4.800 conjuntos
  M-TAMPA  ×1  Injetora 02   5.100 peças  → 5.100
  M-ALCA   ×2  Injetora 03   7.800 peças  → 3.900   ← gargalo
Conjuntos completos: 3.900
```

- A OP conta **conjuntos completos**: em cada peça, peças boas ÷ peças por conjunto;
  vale o menor (a peça mais atrasada manda). Não há estoque separado de peça.
- Refugo é apontado **na peça** (o diálogo de refugo pergunta qual). O refugo da OP
  são os conjuntos que deixaram de fechar por causa dele.
- **Iniciar** sem escolher máquina abre a OP em todas as máquinas das peças. Cada
  peça também começa sozinha quando o seu molde cicla — mesmo com a OP já rodando
  nas outras máquinas. O cartão de outra OP numa das máquinas tira a OP só dela;
  **pausar**, na lista de OPs, e **concluir**, ali ou no PCP, valem para todas.
- Qual peça recebe cada contagem: a do molde que a máquina informa; sem molde no
  contexto, a peça planejada para aquela máquina. Por isso duas peças do mesmo
  conjunto não podem ficar na mesma máquina. Trocar a máquina de uma peça vale dali em
  diante: o que já foi contado fica com o molde gravado na hora.
- **Ciclo e cavidades** são os do molde de cada peça: no PCP, na previsão, nos custos, no
  OEE, em Produção por operador e no Ao vivo. O ciclo padrão do produto não entra:
  cadastre o de cada molde em **Configurações → Moldes**.
- **Previsão**: a OP termina quando a peça mais lenta terminar. No **PCP**, cada
  peça entra na fila da sua máquina (quantidade em peças = conjuntos × peças por
  conjunto, ciclo e cavidades do molde); arrastar muda só a prioridade — a máquina
  de cada peça é trocada na OP.
- **Nova OP** do mesmo produto sugere a estrutura da última OP de conjunto
  ("usar a mesma estrutura").
- Aproximações: a ficha técnica é do produto completo — o consumo de matéria-prima é
  por conjunto e a repartição entre os lotes de MP das máquinas é proporcional. Na
  expedição, o lote que acompanha o produto é o da **1ª peça** da lista (em conjuntos).
- ERP: `POST /api/v1/ordens` com `moldes: [{molde_codigo, maquina, pecas_por_conjunto}]`.

---

## 4. Legenda dos cartões

**Configurações → Códigos de parada** e **→ Funcionários**. Os códigos que as
máquinas já publicaram aparecem listados para preencher, um a um. `06` e `6` são o
mesmo código. A lista inteira entra por arquivo CSV.

Cada código de parada tem um tipo, que define o efeito no OEE:

| Tipo | Exemplo | Efeito |
|---|---|---|
| Parada não planejada | falta de material, manutenção | reduz a disponibilidade |
| Setup / troca de molde | troca de molde, regulagem | reduz a disponibilidade, mostrado à parte |
| Parada planejada | refeição, sem programação | sai do tempo planejado (não penaliza) |
| Produção (liberação) | cartão que libera a máquina | não é motivo de parada |

Mudar a legenda **corrige o histórico**: as paradas dos últimos 90 dias são reavaliadas.

Regra de associação: vale a última batida de cartão entre 10 minutos antes do
início da parada e 2 minutos depois do fim. Se a máquina deu um ciclo e parou de
novo, o cartão passado depois do novo aviso é da parada nova. Motivo apontado
manualmente na tela tem precedência sobre o cartão.

### Importar a lista de um CSV

No fim de cada uma das duas abas, em **Importar lista**: **Escolher arquivo CSV**, ou colar
as linhas copiadas da planilha e clicar em **Conferir**. A tela mostra o que é novo, o que
muda de nome (e qual era o anterior) e as linhas que ficam de fora, com o motivo. Só o
botão **Gravar** muda o cadastro. Precisa da permissão Legenda.

- **Colunas:** com títulos, valem em qualquer ordem e com outras no meio, como o sistema de
  RH exporta. A do código é reconhecida por Matrícula, Crachá, Cartão, Chapa, Código ou Nº;
  a do nome, por Nome ou Funcionário. Sem títulos, a 1ª é o código e a 2ª é o nome.
- **Título que não dá para reconhecer:** a lista é recusada inteira, e a mensagem diz que
  coluna faltou. Basta mudar o título na própria caixa de texto e conferir de novo.
- **Quem já está cadastrado** e não aparece na lista continua como está: importar não apaga
  ninguém. Matrícula que já existe com outro nome passa a ter o da lista.
- **Matrícula repetida na lista com dois nomes:** fica a primeira, e a outra vira linha com erro.
- **Arquivo:** CSV separado por ponto e vírgula, vírgula ou tabulação, nas codificações em
  que o Excel salva (CSV, CSV UTF-8 e Texto Unicode). Planilha `.xlsx` não é lida: no Excel,
  usar **Arquivo → Salvar como → CSV UTF-8**.
- **Códigos de parada:** aceitam uma coluna Tipo (parada, setup, planejada ou producao). Sem
  ela, o código novo entra como parada, e o que já existe mantém o seu.

Para testar há uma lista pronta, com 30 nomes fictícios, em
[exemplos/funcionarios_teste.csv](exemplos/funcionarios_teste.csv).

---

## 4a. Nome no painel (crachá)

Quando alguém passa o crachá num painel 43B, o Nexus responde na hora com o nome
cadastrado em **Configurações → Funcionários**, e o painel mostra o nome no lugar da
matrícula. A coleta só lê: em MQTT, o Nexus só publica este nome e o aviso de OP completa
(seção 4b).

| | Tópico | Corpo |
|---|---|---|
| O painel leu um crachá | `v1.6/devices/<painel>/fun_rfid` | `{"value": 1, "context": {"fun_rfid": "333333", …}}` |
| Resposta com cadastro | `v1.6/devices/<painel>/fun_nome` | `{"value": 1, "context": {"fun_rfid": "333333", "nome": "JOAO SILVA"}}` |
| Resposta sem cadastro | `v1.6/devices/<painel>/fun_nome` | `{"value": 0, "context": {"fun_rfid": "333333"}}` |

**Ligar os painéis** (Configurações → Coleta MES → Máquinas do MES). Para responder, o Nexus
precisa de um acesso em cada painel. Ele mesmo cria todos de uma vez, com uma chave ADMIN:

1. Na plataforma, em **Segurança & API**, gerar uma chave com o nível **ADMIN (Total)**,
   entrando com o mesmo usuário que criou os dispositivos.
2. No Nexus, marcar as máquinas, colar a chave e salvar. Cada máquina marcada que ainda não
   tem acesso ganha o dela, chamado `Nexus MES` e o código da instalação. Com 30 máquinas
   leva uns 10 segundos.
3. A coluna **Nome no painel** passa a **Conectado**; se não passar, a tabela no fim da página
   diz o motivo. Passar um crachá e conferir nela a coluna **Último crachá**.
4. Excluir a chave ADMIN na plataforma, se ela não tiver outro uso. Os acessos já criados
   continuam valendo.

A chave ADMIN também apaga dispositivos, por isso **o Nexus não a guarda**: usa na hora e
descarta. A que fica guardada é a de leitura (seção 2). A ADMIN só é pedida de novo quando
entra uma máquina sem acesso, ou quando o acesso de alguma foi excluído na plataforma
(**Token recusado**). Para cancelar o acesso do Nexus a um painel sem parar a máquina, basta
excluir esse token na plataforma, em **Segurança e Gestão de Tokens** do dispositivo.

Sem chave ADMIN, dá para ligar um painel de cada vez em **Cadastrar um painel à mão**: criar
no dispositivo um token chamado Nexus e colar com o label. Não usar a senha do próprio painel.
Chave de API ali é recusada: ela ficaria guardada, e abre a conta inteira.

O servidor padrão é `jkcontrol.online`, porta 8883, com TLS. Para um broker na rede da
fábrica, trocar o servidor e a porta na mesma tela. Sem TLS, só endereço da rede local
é aceito: pela internet, o token e os nomes iriam em texto aberto.

Como ele responde:

- **Só os painéis da lista recebem nome**, e o nome só sai do cadastro desta
  instalação. Matrícula é número curto e se repete entre empresas: painel fora da
  lista não é nem consultado.
- A matrícula volta exatamente como veio, para o painel saber de qual crachá é a
  resposta. No cadastro, `001234` e `1234` são o mesmo funcionário.
- O nome vai sem acento: a fonte do painel não tem letra acentuada.
- Crachá lido com o painel sem rede, ou com o Nexus desligado, é respondido quando a
  conexão volta, na ordem. O servidor guarda por tempo limitado (2 h no padrão do EMQX).
- A resposta nunca é retida, e entre duas respostas ao mesmo painel passam 0,3 s: a
  plataforma guarda só a última mensagem de cada variável a cada 250 ms.

O que saber antes de ligar:

- **O painel precisa do firmware 43B v2.4.9 ou mais novo**, o primeiro que trata
  `fun_nome`. Um mais antigo ignora a resposta, e nenhum dos dois lados avisa: a tela do
  Nexus conta como respondido. O painel guarda até 31 letras do nome.
- **O label do painel não pode se repetir na plataforma**, nem em outro cliente: o
  tópico só leva o label, então dois painéis iguais recebem os nomes um do outro.
- Cada nome enviado fica no histórico da variável `fun_nome`, na plataforma.
- O token de um painel pode publicar em qualquer variável dele: guardar como senha. Ele fica
  no `mes.db` e vai junto no backup.
- **Só uma instalação do Nexus atende cada painel.** Duas ligadas à mesma conta respondem as
  duas, cada uma com o seu cadastro de funcionários.
- `MES_COLETOR=0` também desliga o nome no painel e o aviso de OP. Usar sempre que o banco for copiado
  para outro computador: com o mesmo cadastro, um derrubaria a conexão do outro.

---

## 4b. OP completa no painel

Quando a OP da máquina chega à quantidade planejada, o Nexus avisa o painel dela, pelo mesmo
acesso do nome (seção 4a). No Nexus não há o que ligar: o painel que está **Conectado** já
recebe. O painel mostra o aviso a partir do firmware **2.7.0**; os anteriores o ignoram.

Depois de atualizar um painel para o 2.7.0, passe um cartão de OP nele, mesmo que seja o da OP
que já está lá. Só com o cartão ele sabe qual OP está na máquina, e até lá descarta o aviso.

| | Tópico | Corpo |
|---|---|---|
| A OP está completa | `v1.6/devices/<painel>/op_completa` | `{"value": 1, "context": {"op_rfid": "1234", "planejado": 500, "boas": 500}}` |
| Ainda não está, ou deixou de estar | `v1.6/devices/<painel>/op_completa` | `{"value": 0, "context": {"op_rfid": "1234", "planejado": 500, "boas": 120}}` |

O `value` é a situação da OP, não um evento, e o mesmo aviso pode chegar mais de uma vez. O
Nexus manda:

- **na hora**, quando um cartão de OP passa no painel, mesmo que seja o da OP que já está lá,
  e outra vez na coleta seguinte, já com as peças que o painel publicou ao ler o cartão;
- **na coleta seguinte** (de minuto em minuto), quando a OP completa, quando deixa de estar
  completa (refugo lançado depois, quantidade aumentada), quando a quantidade planejada muda e
  quando a máquina troca de OP;
- **na coleta seguinte também**, quando o painel ou o Nexus volta de uma queda. Se o painel
  estava fora quando a OP completou, é assim que ele fica sabendo.

As regras:

- `boas` é o que foi produzido, menos o refugo: a mesma conta das telas.
- OP em mais de uma máquina: soma todas, e todas são avisadas.
- OP de conjunto: cada máquina é avisada quando a **peça dela** chega à quantidade, mesmo que
  faltem as outras. `planejado` e `boas` são os dessa peça.
- OP sem quantidade planejada não tem aviso. É o caso da que nasceu do cartão, até alguém
  completar o cadastro.
- O número da OP vai como o cartão o trouxe. O painel compara com o último cartão de OP que
  leu e descarta o aviso de outra: é o que acontece se a OP foi iniciada pela tela numa
  máquina que está com outro cartão.
- O aviso não encerra a OP (seção 3) e nunca é retido.

**Quanto tempo leva.** O aviso segue a contagem oficial, e o painel publica o contador a cada
15 minutos: ele pode sair até 16 minutos depois da última peça. O Nexus não adianta a conta
pelos ciclos, porque com o contador travado por um cartão de máquina o painel publica o ciclo e
não conta a peça. Quem adianta é o firmware, a partir do 2.7.0: com o `planejado` e o `boas`
que recebe quando o cartão passa, ele sabe quantas peças faltam e publica o contador assim que
elas saem. O Nexus confirma em até 1 minuto. Em OP com quantidade quebrada (por peso) ele não
adianta, porque conta peças. Em OP rodando em mais de uma máquina também não: cada painel só
conhece as próprias peças, e o aviso sai com a contagem normal, em até 16 minutos. Na de
conjunto ele adianta, porque cada peça é de uma máquina só.

A coluna **Último aviso de OP**, em Configurações → Coleta MES, mostra o que cada painel
recebeu por último, e quando.

---

## 5. OEE

`OEE = Disponibilidade × Performance × Qualidade`, por máquina e período.

- **Tempo planejado** = período − paradas planejadas.
- **Disponibilidade** = (planejado − paradas não planejadas e de setup) ÷ planejado.
- **Performance** = tempo ideal das peças feitas ÷ tempo produzindo, onde tempo
  ideal = peças ÷ cavidades × ciclo padrão. A de cada máquina para em 100%: o tempo
  ideal dela só vale até o tempo que ela rodou.
- **Qualidade** = (peças − refugo) ÷ peças.

O ciclo padrão vem da OP, do molde ou do produto, nesta ordem. Na **OP de conjunto**,
cada máquina usa o ciclo e as cavidades do molde que ela roda; o ciclo do produto não
entra, porque um número só não vale para peças diferentes. **Sem ciclo padrão cadastrado**,
a referência é o ciclo que a própria máquina sustentou no período (percentil 20) e a
Performance sai marcada com `*` (estimada). Máquina sem produção no período não entra no
OEE da fábrica.

As **cavidades** são as da OP, do molde ou do produto. A OP que nasce do cartão não tem
nenhum dos três: valem as que o painel informava (`cavidade`) na hora de cada contagem e,
sem elas, as cavidades padrão da máquina. O desempenho do operador usa a mesma regra.

O período de cada máquina **começa quando o MES passa a ter dados dela**. Os dias de antes
não contam nem como rodando, nem como parada. Vale também para o MTBF.

Tempo parado sem motivo conta como parada não planejada. Enquanto a noite sem
turno não tiver um código de "parada planejada", ela derruba a disponibilidade.

Na **extrusora** (seção 6h5), tempo ideal = kg ÷ vazão nominal; sem vazão
cadastrada, a referência é o kg/h que ela sustentou no período (percentil 80 dos
minutos produzindo) e a Performance sai com `*`. Qualidade = (kg − refugo) ÷ kg.
Com peças e kg no mesmo período, a qualidade da fábrica é a de cada unidade,
ponderada pelo tempo produzindo das suas máquinas.

Os números estão em **Fábrica → OEE** e na tela **OEE** do menu, que traz também:

- **onde foi o tempo planejado**: produção boa (o próprio OEE), paradas, setup, ritmo
  abaixo do padrão e refugo, somando 100%;
- o **memorial de cálculo**, com a conta passo a passo, e o **PDF**. Quando o limite de
  100% entra, eles mostram o tempo ideal inteiro e quanto dele valeu na conta;
- os **avisos** do que pesa no número: performance estimada, máquina sem ritmo de
  referência, produção que não cabe no tempo rodando (a performance para em 100%) e
  período com dados só de uma parte. A IA recebe os mesmos avisos.

---

## 6. Rastreabilidade

O lote é criado sozinho: **OP × máquina × dia fabril × turno**. Código:

```
112729.261110.T1.INJ13     OP · AAMMDD · turno · máquina
SEMOP.261110.T1.INJ13      produção sem OP apontada
```

O dia fabril começa no primeiro turno (06:00 por padrão): a produção das 03:00
pertence ao dia anterior, turno da noite.

A genealogia do lote (**Fábrica → Rastreabilidade**) mostra OP e produto, período,
peças boas e refugo, ciclo médio/mínimo/máximo, operadores, cartões da qualidade,
paradas com motivo e matéria-prima apontada. A etiqueta em PDF (100 × 70 mm) traz
um QR code que abre essa página.

---

## 6a. Saúde da contagem

**Fábrica → Saúde da contagem** responde: a máquina está contando tudo o que produz?

Compara duas medidas independentes do mesmo dispositivo: as **peças do
totalizador** e as **leituras de ciclo**. Cada leitura publicada vale N ciclos da
máquina (1 no Display 43B, 2 no V12.x; ajustável em `ciclos_por_publicacao`) e cada
ciclo vale `cavidades` peças. Então:

```
contado ÷ esperado = peças ÷ (leituras × N × cavidades)
```

| Resultado | Situação |
|---|---|
| ≥ 90% | Contando certo |
| 70–90% | Atenção |
| < 70% | Subcontando — o totalizador está perdendo peças |
| esperado < 50 peças | Pouca produção para julgar |

Ciclos feitos com a **contagem bloqueada** (`cont_bloq = 1`, ex.: cartão de setup)
saem do esperado — não contar ali é proposital. A tabela também mostra os
reinícios do dispositivo e a causa (`reset_reason`: queda de tensão, watchdog...).

## 6b. Tela de TV

`/mes/tv` — para deixar numa TV no chão de fábrica: tela cheia, um cartão por máquina
em ordem numérica (cada uma sempre no mesmo lugar), atualizada a cada 15 s.
Abre também pelo link **Abrir tela de TV** na página Fábrica.

O cartão mostra:

- a **situação**, na cor do topo (verde produzindo, vermelho parada, amarelo ociosa,
  cinza sem sinal), e há quanto tempo a máquina está parada, ociosa ou sem sinal
- o **motivo** da parada
- a **OP** e o produto, com as peças boas, a meta e a barra de quanto já saiu. Se a
  mesma OP roda em mais de uma máquina, "1.145 pç aqui" é o que esta fez, e "53% da OP"
  e a barra são da OP inteira. Com a quantidade feita, a faixa verde **✓ Quantidade
  atingida** entra no lugar da barra
- o **operador**: o último crachá, que vale por 24 h
- o último **ciclo**, a produção de **hoje** e o **término** previsto, em rosa quando
  passa da entrega
- na extrusora, os kg/h (sem o kg por rotação cadastrado, a rotação) e os kg do turno

A letra é a maior com que os cartões cabem, igual em todos. Quando ela ficaria pequena
demais para ler de longe, as máquinas se dividem em telas que se alternam sozinhas:
numa TV Full HD cabem até 18 por tela. No endereço dá para mudar:

- `?porpagina=24` — até 24 máquinas por tela, com letra menor
- `?troca=15` — segundos por tela (padrão 15)
- `?ordem=situacao` — paradas primeiro, depois ociosas, produzindo e sem sinal

Exige login: entre uma vez no navegador da TV com um usuário só de consulta
(papel **operador**), e ela volta para esta tela. O login vale os dias escolhidos em
Admin → **Sessão dos usuários** (7, se ninguém mudou); depois disso a TV cai na tela de
entrada. Para ela passar meses sem pedir senha, escolha um prazo maior **antes** de entrar
nela: a mudança vale para os próximos logins, os de todos os usuários.

O prefixo comum dos nomes ("Fábrica inj01" → "inj01") é omitido para o número ficar
legível de longe.

Os dados são os do **Ao vivo** (`/live`): o que a coleta trouxe, com as últimas leituras
da plataforma por cima. Por isso a máquina que parou de publicar sai como "Sem sinal" e
não como parada, que é o que a Fábrica mostra; depois de 24 h, a OP que ficou aberta nela
também sai do cartão. O Ao vivo traz ainda o molde, o refugo, o ciclo típico e as máquinas
que estão fora do MES. Ver a seção `/live` em [DOCUMENTACAO.md](../DOCUMENTACAO.md).

- **Um dispositivo que não é máquina** (medidor de água, placa de teste) está na TV:
  desmarque em Configurações → Coleta MES.
- **Depois de atualizar o Nexus**, recarregue a página na TV (F5).

---

## 6c. Moldes, matéria-prima, previsão e qualidade

- **Moldes** (Configurações → Moldes): ciclo padrão, cavidades e produto. Moldes
  que o firmware envia no ciclo aparecem sozinhos (origem "auto"). O ciclo real de
  cada um, contra o padrão, fica no menu Moldes (abaixo).
- **Matérias-primas** (Configurações → Matérias-primas): cadastro e lotes recebidos.
  Na OP, a ação **matéria-prima** registra o lote que entrou na máquina (dá para
  cadastrar o lote na hora). Abastecer um lote novo da mesma matéria-prima
  encerra o anterior. É o que liga lote de resina → lote de peças na genealogia.
- **Previsão de término** (na lista de ordens): quanto falta ÷ ritmo. Ritmo real das
  últimas 2 h; sem produção recente, pelo ciclo padrão × cavidades ("teórico") —
  na extrusora, pela vazão nominal do produto (kg/h). Avisa quando a previsão passa
  da entrega.
- **Refugo** apontado pela tela exige motivo (pelo ERP continua opcional).
- **Refugo digitado na própria máquina** (firmware com tela, variável `refugo`, valor
  e contexto `unidade`: `peca` ou `kilo`): entra sozinho como refugo da OP, sem
  motivo e com "máquina" em quem apontou. Vale para injetora e extrusora. A OP é a
  que vier no contexto (`op_rfid`, a mesma chave do ciclo: o cartão manda); sem ela,
  a que estava rodando no instante em que o refugo chegou (sem OP, fica na
  máquina). Com a OP no contexto, o refugo que ficou na fila sem rede e só subiu
  depois da troca continua na OP em que foi digitado (no último lote dela), mesmo
  já concluída, e não a reabre. Sem ela (firmware 43B v2.4.1), o refugo digitado
  depois de bater o cartão da OP seguinte cai na OP nova. Kg numa OP contada em
  peças (ou o contrário) vira a unidade da OP pelo peso da peça do produto, e a
  observação guarda a medida original. Sem o peso (ou sem OP para tirar o
  produto), o refugo não é lançado: o valor fica guardado e o aviso aparece em
  Configurações → Coleta MES como último erro, só até a passada seguinte (cerca de
  1 min). Reprocessar a coleta não duplica, e o refugo que o gestor excluir não
  volta.
- Módulo **Manutenção** (licença): preventiva do molde a cada N batidas, alerta na
  visão geral a partir de 90% e botão "preventiva feita" (que também deixa a OS no
  histórico da aba Manutenção — ver 6h4).
- Módulo **Qualidade** (licença): plano de inspeção por produto (a cada N minutos,
  amostra de X peças), ação **inspeção** na OP, selo "inspeção atrasada" e alerta
  na visão geral. Reprovar exige descrever o problema. Webhook `inspecao.registrada`.
  Com o módulo **Controle estatístico**, a inspeção também recebe as medidas das
  peças (ver 6h3).

### Ciclo projetado × real, e em qual injetora o molde rende mais (módulo Moldes)

O menu **Moldes** mostra cada molde em cada injetora, em 7, 30 ou 90 dias ou 12 meses:

- **Ciclo projetado**: o ciclo padrão do cadastro do molde; sem ele, o da OP ou, na OP
  de um molde só, o do produto.
- **Ciclo real**: a mediana dos ciclos. A média não serve, porque o primeiro ciclo
  depois de uma parada vem com a parada dentro.
- **Produção**: uma OP na injetora; sem OP, cada dia. O tempo dela vai do primeiro ciclo
  à última peça, enquanto a OP está na máquina, sem o setup, as paradas planejadas e
  as de mais de 4 h sem motivo (noite, fim de semana).
- **Paradas**: a parte desse tempo com a injetora parada.
- **Boas por hora**: as peças boas por hora desse tempo. Junta o ciclo, as paradas, o
  refugo e as cavidades abertas, e é por ela que as injetoras são comparadas. A OP de
  produto em kg fica de fora, porque peça e kg não se somam.

**Quem decide a melhor injetora é a estatística, não a IA.** Cada produção é uma amostra:
os ciclos de uma mesma OP se parecem entre si, e contar um por um daria certeza com uma
OP só. A tela aponta uma injetora quando cada uma tem pelo menos 3 produções e 8 horas com
o molde, a diferença passa de 2% e a chance de ela ser acaso não passa de 5% (teste de
Mann-Whitney, que olha a ordem das produções e não o tamanho da diferença: uma produção
fora do comum não decide sozinha). Com a chance em até 1%, a confiança é alta; senão, média.
Fora disso ela diz "sem diferença clara", "ainda não dá para comparar" ou "pouco histórico".

O motivo que aparece ao lado (ciclo mais curto, menos paradas, menos refugo) é o que pesou
nas peças boas por hora. "Menos ciclos demorados" é o que sobra: ciclos longos que não
chegaram a contar como parada.

**Para o molde aparecer**, cadastre o ciclo padrão dele e escolha o molde na OP. Pode ser
depois: o que a OP já produziu entra junto (a encerrada precisa ser reaberta). As OPs sem
molde ficam listadas embaixo da tabela, com o link para completar. O PDF e o CSV saem com
os mesmos filtros da tela (permissão *Relatórios*).

---

## 6d. Gestão fabril (módulos Cadastros mestres, Ficha técnica e Estoque)

Para a fábrica que não tem ERP. Menu **Gestão** (aparece com a licença). Só o
setor fabril: faturamento, financeiro, fiscal e RH ficam fora.

- **Clientes e fornecedores** (Cadastros mestres): CNPJ/CPF conferido pelos
  dígitos. O cliente liga ao produto (Configurações → Produtos, campo Cliente);
  o fornecedor, à matéria-prima e ao lote recebido. Cadastro em uso não se
  exclui — desativa.
- **Ficha técnica**: materiais por **peça produzida** (a refugada também gastou
  material), na unidade da matéria-prima, com perda %. Para resina, o botão
  "pelo peso" calcula `(peso da peça + galho ÷ cavidades) ÷ 1000` kg. Roteiro:
  molde e máquina preferida — a OP nova sem molde/máquina já vem com eles.
  Cada gravação sobe a revisão.
- **Ficha de produto em kg** (extrusão): materiais por **kg produzido**, com a
  coluna **Formulação %** — PEAD 96 + master 3 + aditivo 1 vira 0,96 / 0,03 /
  0,01 kg por kg, e embaixo aparece a soma das matérias-primas em kg (fecha 100%,
  ou quanto falta/sobra). A perda de processo continua em Perda %, fora da
  formulação. O que não é em kg (tubete, etiqueta) vai direto em "Por kg" — 0,04
  tubete = 1 a cada 25 kg. O campo Molde vira **Matriz** (opcional, do cadastro de
  moldes) e o galho some. Só a quantidade por kg é gravada: o % é ela × 100. A
  baixa no estoque é a mesma conta, com os kg produzidos.
- **Estoque**: livro de movimentos; o saldo é a soma (nada se apaga — erro se
  desfaz com *estornar*).
  - Receber lote em Configurações → Matérias-primas (ou na Entrada) = entrada no estoque.
  - **Baixa automática** a cada coleta: a OP dá entrada nas peças boas e baixa a
    matéria-prima (produzidas × ficha × (1 + perda)) no lote que estava abastecido
    na máquina; sem lote abastecido, baixa sem lote. É reconciliação: lança só a
    diferença, então refugo apontado depois corrige sozinho.
  - A OP congela a ficha quando começa a produzir: mudar a ficha não muda o
    consumo de OP em andamento.
  - **Empenhado**: o que as OPs abertas ainda vão consumir; **disponível** =
    saldo − empenhado. Alerta na visão geral: saldo negativo, abaixo do mínimo ou
    falta para as OPs.
  - Saldo negativo é permitido (a nota pode chegar depois), mas aparece em vermelho.
  - **Ao ligar o módulo, faça um inventário** (Inventário → quantidade contada):
    OPs em andamento recebem a baixa de toda a produção já feita.
- Permissões: *Cadastros* edita clientes, fornecedores e fichas; *Estoque*
  lança entrada, saída, inventário e estorno (supervisor tem por padrão).
- Modo **integrado**: o ERP manda clientes, fornecedores, fichas e inventário pela
  API e importa os movimentos (inclusive a baixa da produção) em
  `GET /api/v1/estoque/movimentos`.

## 6e. PCP e pedidos de venda (módulos PCP e Pedidos)

**PCP** (menu **PCP**, permissão *Planejar OP*), com duas abas: **Programação** e **Ordens**.
Em Ordens se criam e se editam as OPs (*Onde se planeja e onde se executa*, seção 3). A
Programação transforma a fila de cada máquina num calendário:

- Ordem da fila: a OP que está na máquina primeiro (não muda de lugar nem de
  máquina); depois as demais pela prioridade, que o PCP define arrastando os
  cartões (ou ▲ ▼ / "mover para…"). Mudar de fila troca a máquina da OP e fica
  no histórico dela como *replanejada*.
- **Situação da máquina**: o alto de cada fila mostra se a máquina está produzindo, parada (e há
  quanto tempo), ociosa ou sem dados, pela mesma regra da Fábrica e da TV. A OP que está na
  máquina só aparece como **rodando** enquanto a máquina produz. Com ela parada, ociosa ou sem
  dados, a OP aparece como **na máquina**, e o fim previsto vale *se a máquina voltar agora*.
  A OP que está em duas máquinas fica na fila da primeira; a outra mostra *está nesta máquina,
  na fila da …*.
- O cartão da OP que está na máquina tem o botão **concluir** (permissão *Executar OP*), o mesmo
  da lista de ordens. A OP que já fez o planejado aparece com **quantidade atingida** e não
  ocupa mais tempo na fila (ver *Quando a OP termina*, seção 3). A OP sem produto ou sem
  quantidade, na máquina ou na fila, tem o botão **completar** (seção 3).
- **Máquina sem nenhuma barra no Gantt**: a linha dela mostra o número da OP e o motivo, como
  *quantidade atingida*, *sem quantidade* (informe no botão **completar**, na fila) ou *sem ciclo padrão*.
- Duração: a OP que está na máquina, pelo ritmo real (o mesmo da previsão de término); as
  próximas por `3600 ÷ ciclo padrão × cavidades` (do molde, se tiver) — na
  **extrusora**, kg que faltam ÷ vazão nominal do produto nela (sem vazão própria,
  a padrão da extrusora). Sem ciclo padrão (ou sem vazão nominal, em kg) a OP fica
  fora do Gantt e aparece no aviso.
- O tempo só corre dentro dos **turnos** cadastrados (sem turnos: 24 h por dia).
- **Troca de molde**: entre OPs de moldes diferentes (ou produtos diferentes, sem
  molde) entra o tempo de *PCP: troca de molde* (Configurações → MES, padrão 60 min).
  Na **extrusora** a troca é de produto ou de matriz (o molde da OP): OPs seguidas
  do mesmo produto na mesma matriz não têm troca.
- **Cores na extrusora**: o produto tem cor e **tom** (0 = natural ou mais claro …
  9 = preto; Configurações → Produtos, com o módulo Extrusão). Voltar para um tom
  mais claro que o da OP anterior soma a **purga** à troca (*PCP: purga*,
  Configurações → Coleta MES, padrão 60 min): barra listrada laranja no Gantt, chip
  "purga" no cartão e "N purgas" no cabeçalho da fila. O botão **ordenar por cor
  (claro → escuro)** da fila da extrusora grava a ordem a partir da cor que está
  na máquina: o mesmo produto dela primeiro, os tons iguais ou mais escuros, e uma
  volta só para os mais claros; no mesmo tom, mesmo produto e matriz ficam juntos e
  o prazo mais cedo vai antes; OP de produto sem tom vai para o fim. Depois dá para
  arrastar à vontade. Na injetora a cor não muda nada.
- A **extrusora só recebe OP em kg**: pela tela (nova OP, editar, mover no PCP), OP
  de produto em peças não vai para ela; a que vier do ERP aparece marcada
  "produto em peças numa extrusora", fora do Gantt.
- Cores do Gantt: verde rodando, só o contorno tracejado na máquina sem produzir, azul na
  fila, laranja termina a menos de 24 h do prazo, vermelho termina depois do prazo
  (`data_fim_prev` da OP).
- **Carga**: horas programadas nos próximos 7 dias ÷ horas de turno no período.
- A OP de conjunto aparece na fila de cada máquina das peças dela, e conta uma vez só em
  *OPs abertas* e em *Terminam atrasadas*.

**Pedidos** (aba **Pedidos** da Gestão, permissão *Pedidos*):

- Pedido = cliente (cadastrado) + itens (produto, quantidade, prazo do item ou do
  pedido). Número automático `PV-00001` se não for informado.
- **Gerar OP** (permissão *Planejar OP*) abre a OP com o que falta (pedido −
  já em OP); a OP leva cliente, nº do pedido e prazo. A máquina se escolhe no PCP.
- Situação calculada: aberto → em produção → pronto para entregar → entregue em
  parte → entregue. **Em risco**: a previsão do PCP passa do prazo; **atrasado**:
  o prazo passou e falta entregar.
- **Entrega**: quantidade e nº da nota/romaneio; com o Estoque ligado dá baixa no
  acabado. Entrega errada se estorna (o acabado volta). A nota fiscal continua no
  emissor da empresa.
- Item com OP ou entrega não sai do pedido e não fica menor que o entregue.
  Pedido com OP ou entrega não se exclui — cancela (as OPs continuam).
- **Carteira por produto**: a entregar, estoque, em OPs abertas e *falta
  produzir* (= a entregar − estoque − OPs abertas). Maior que zero = falta abrir OP.
- Modo **integrado**: o ERP envia os pedidos em `POST /api/v1/pedidos` (produto
  desconhecido é criado, como nas OPs) e acompanha a situação em `GET /api/v1/pedidos`.

## 6f. MRP, compras e custos (módulos MRP e compras, Custos)

Abas **Compras** e **Custos** da Gestão. Continua só o setor fabril: sem contas a
pagar, condição de pagamento, nota de entrada ou contabilidade.

**MRP** — uma linha do tempo por matéria-prima:

- começa no saldo do estoque;
- sai o que as OPs abertas ainda vão consumir (falta produzir × ficha da OP), na
  data em que a OP começa pelo PCP (sem o módulo PCP: agora — a conta conservadora);
- sai o que os pedidos de venda ainda não viraram OP (× ficha atual), no prazo do
  pedido (com o módulo Pedidos);
- entra o que as compras em aberto vão entregar, na data prevista.

| Coluna | Significado |
|---|---|
| Ruptura | primeiro instante em que o saldo projetado fica abaixo do mínimo |
| Pedir até | ruptura − prazo de entrega do fornecedor (*prazo/múltiplo* na linha) |
| Sugestão | o que falta para o saldo final voltar ao mínimo, arredondado para cima no múltiplo de compra |
| Situação | *comprar já* (pedir até ≤ hoje), *comprar até a data*, *compra chega tarde* (coberto, mas a entrega é depois da ruptura), *coberto* |

Produto sem ficha técnica não entra na conta (aparece no aviso abaixo da tabela).
Marque as linhas e **Gerar pedido de compra**: sai um pedido por fornecedor, com a
previsão = hoje + o maior prazo e o último preço pago (ou o custo-padrão).

**Pedidos de compra** (permissão *Compras*): fornecedor cadastrado + itens
(matéria-prima, quantidade, preço unitário, previsão). **Receber** cria ou completa
o lote, dá entrada no estoque e guarda o preço no lote (média ponderada se o mesmo
lote chegar em mais de uma vez); aceita até 10% acima do pedido. O primeiro preço
recebido vira o custo-padrão da matéria-prima que ainda não tinha. Recebimento
errado se estorna; compra com recebimento não se exclui — cancela.

**Custos** (permissão *Custos*; o supervisor não tem por padrão):

- **Padrão por peça** = Σ ficha (quantidade × (1 + perda)) × custo-padrão da MP +
  R$/h da máquina ÷ (3600 ÷ ciclo padrão × cavidades). Produto em kg: **padrão por
  kg** = Σ ficha por kg × (1 + perda) × custo-padrão + R$/h da extrusora ÷ vazão
  nominal (kg/h) do produto nela; o real sai por kg bom.
- **Real da OP** = matéria-prima baixada no estoque, pelo custo do **lote**
  consumido (lote sem preço: custo-padrão; sem o módulo Estoque: produzidas × ficha)
  + horas em que a OP ocupou cada máquina, com as paradas × R$/h da máquina.
- Real por peça boa = total ÷ (produzidas − refugo); o refugo aparece como o que
  custou (total × refugo ÷ produzidas). Variação = real ÷ padrão − 1.
- **Custo por produto**: média das OPs concluídas no período.
- **Parâmetros de custo**: custo-padrão de cada matéria-prima, R$/h de cada máquina
  e a hora-máquina padrão (para a máquina sem valor). Faltando algum, a OP aparece
  como *incompleta* e diz o que falta.

## 6g. Expedição e romaneio (módulo Expedição)

Aba **Expedição** da Gestão. Continua só o setor fabril: o romaneio é controle de
carga, não nota fiscal — a nota sai no emissor da empresa e aqui só se anota o número.

- **Para expedir**: itens de pedidos em aberto que ainda não estão em nenhum
  romaneio, por cliente, com o acabado em estoque. *Pronto* = produzido ou com
  estoque suficiente.
- **Romaneio** = um cliente + itens dos pedidos dele (quantidade, peças por volume,
  volumes, peso) + transportadora, placa e motorista. Peças por volume ficam gravadas
  no produto; volumes = quantidade ÷ peças por volume (arredondado para cima); peso =
  quantidade × peso da peça, se não for informado. O que já está num romaneio em
  separação não aparece para outro.
- **Lotes de produção** de cada item são escolhidos sozinhos: primeiro os das OPs do
  próprio pedido, depois o mais antigo (FIFO), só com peças boas ainda não
  comprometidas. Dá para trocar à mão (botão *lotes*). Peça sem lote aparece como
  aviso (rastreio incompleto).
- **Conferido**: marque cada item na separação. Não é obrigatório, mas a saída avisa.
- **Confirmar saída** (uma transação): registra a entrega em cada item do pedido,
  dá baixa no acabado e publica o webhook `romaneio.expedido` — cliente (código,
  CNPJ, cidade/UF), transporte, volumes, peso, itens com o pedido do cliente e os lotes:
  o que o emissor de nota precisa. A entrega feita pelo romaneio só se desfaz por
  **Estornar saída** (o acabado volta ao estoque e o romaneio volta para separação,
  com os mesmos lotes).
- **Imprimir romaneio** (A4, com assinaturas do conferente, do motorista e do cliente)
  e **etiquetas de volume** (100 × 70 mm, uma por volume: cliente, produto, pedido,
  quantidade, volume n/N, lote, QR da genealogia quando o item tem um lote só).
- **Rastrear para a frente (recall)**: um lote de matéria-prima, um lote de produção
  ou o nº de uma OP → os lotes de produção envolvidos e os clientes que receberam as
  peças. A genealogia do lote no MES também mostra *Para onde foi*.

Permissão *Expedição* (o supervisor tem por padrão).

## 6h. Produção por operador (módulo Produção por operador)

Aba **Operadores** da Fábrica. Usa o cartão RFID que o operador bate na leitora
da máquina (sinal `funcionario`, que a Nitron já publica). Só produção: não é
ponto, jornada nem folha — o tempo é tempo de máquina.

- **Período no posto**: cada batida vale naquela máquina até a próxima batida nela
  (troca de operador), o fim do turno em que caiu (batida até 1 h antes do turno
  conta para ele) ou 12 h, o que vier primeiro. A mesma pessoa batendo de novo só
  emenda o período; batida em outra máquina não encerra (um operador pode cuidar
  de várias).
- **Por operador**: máquinas, tempo no posto, tempo parado, peças, refugo, peças/h
  e **desempenho** = tempo-padrão das peças (peças ÷ cavidades × ciclo padrão, como
  no OEE) ÷ (tempo no posto − paradas). Asterisco = parte das peças sem ciclo padrão.
  *Detalhes* abre a quebra por máquina, por dia e cada período (com as OPs). CSV.
- **Peças sem operador**: o que a máquina contou sem nenhum cartão válido — mostra
  quanto falta para o hábito de bater o cartão pegar.
- **Habilitação**: em quais máquinas (ou todas) cada operador está treinado, com
  validade opcional. Com pelo menos uma cadastrada, operador numa máquina fora da
  lista aparece em *Agora nas máquinas*, no detalhe e como alerta na Visão geral;
  habilitação vencida ou a vencer em 30 dias também avisa. Nunca bloqueia a produção.

Permissão *Produção por operador* (o supervisor tem por padrão; o operador não).

## 6h2. Processo e receitas (módulo Processo e receitas)

Aba **Processo** da Fábrica. Guarda a faixa-padrão de cada parâmetro de processo
por produto e/ou molde e avisa quando a máquina sai dela. Nunca bloqueia a produção.

- **Parâmetros** (cadastro no fim da aba). Cada um tem uma origem:
  - *Tempo de ciclo*: o `ciclo` que a Nitron já publica. A cada 10 min vira uma
    leitura = mediana dos ciclos da janela (mínimo 3 ciclos). Já vem cadastrado.
  - *Variável da máquina*: outra variável que o dispositivo publique na plataforma
    (ex.: `temp_bico`). Cadastrada aqui, o coletor passa a buscá-la sozinho. Hoje o
    firmware Nitron só publica o ciclo; temperaturas e pressões dependem de o
    firmware (ou um supervisório, pela API) passar a enviar.
  - *Lançamento manual*: o preparador/operador lança o valor (botão **Lançar
    leitura**, permissão *Apontar*).
- **Receita** = nominal, mínimo e máximo de cada parâmetro para um produto, um
  molde ou os dois. Vale a mais específica: produto + molde, depois só o molde,
  depois só o produto. O molde da máquina vem do contexto do ciclo; sem ele, o da OP
  (na OP de conjunto, o molde da peça daquela máquina). Toda alteração dos itens
  abre uma **revisão** (quem, quando, motivo e as faixas da época).
- **Leitura**: grava junto a OP, o molde, a receita/revisão e a faixa vigente
  naquele instante — mudar a receita depois não reescreve o histórico.
- **Agora nas máquinas**: em cada máquina com OP ou ciclando, a receita e o último
  valor de cada parâmetro (verde dentro, vermelho fora, cinza sem leitura). Leitura
  automática vale por 30 min; manual, até 12 h ou até a OP trocar. Clique abre o
  gráfico com a faixa.
- **Alerta**: fora da faixa aparece na aba e na Visão geral, e dispara o webhook
  `processo.fora_da_faixa` (uma vez por saída; `processo.normalizado` quando volta).
- **Desvios no período**, resumo por máquina e parâmetro (% fora, mín./média/máx.)
  e CSV das leituras.
- Leituras automáticas são guardadas por 365 dias (Configurações → Coleta MES;
  0 = sempre); as manuais ficam sempre.

Ver é para todos; parâmetros e receitas exigem a permissão *Processo e receitas*
(o supervisor tem por padrão).

## 6h3. Controle estatístico (módulo Controle estatístico)

Aba **Controle estatístico** da Fábrica — o que as normas e auditorias chamam de
CEP. Acompanha as medidas da peça com cartas de controle e mostra se o processo
cabe na especificação. Nunca bloqueia a produção. Exige o módulo Qualidade.

- **Características** (cadastro no fim da aba): o que se mede na peça (peso,
  diâmetro, altura...), por produto, com a especificação do desenho (LIE, LSE e
  nominal; característica de um lado só leva só um limite) e quantas peças medir
  a cada vez (subgrupo de 1 a 10).
- **Medidas**: entram pela **inspeção da OP** (ação *inspeção* em Ordens), numa
  grade peça × característica abaixo da amostra, ou por **Lançar medição** na aba
  (escolhe a característica e a máquina). Permissão *Inspecionar*. Cada medição
  grava a OP, a máquina, o molde e o lote do instante, e aparece no detalhe do lote
  (Rastreabilidade). Na inspeção, peça com medida fora da especificação tem de estar
  entre as reprovadas (a tela já sobe o número e sugere a observação).
- **Cartas**: subgrupo de 2 a 10 = média e amplitude (X̄-R); subgrupo 1 = valor
  individual e amplitude móvel. Peça faltando no subgrupo é aceita: o limite daquele
  ponto usa o próprio n. Clique em **carta** para ver as duas cartas, o histograma
  com a especificação e a curva normal, a capacidade e a lista de pontos com sinal.
  Uma linha por característica **e máquina**: cada máquina e molde é um processo;
  misturar máquinas gera sinais falsos (a carta avisa).
- **Sinais** avaliados em cada ponto: além do limite de controle (média ou
  amplitude); 7 pontos seguidos do mesmo lado da média; 6 seguidos subindo ou
  descendo; 2 de 3 além de 2 sigma do mesmo lado; peça fora da especificação. Sinal
  no último ponto (medido nas últimas 8 h) vira alerta na aba e na Visão geral e
  dispara o webhook `medicao.fora_de_controle`.
- **Limites de controle**: calculados do período mostrado até alguém **fixar**.
  Fixar usa os subgrupos do período (mínimo 10; pontos além dos limites ficam de
  fora) ou a média e o sigma informados. A referência é **por máquina**; a fixada
  sem máquina vale para as máquinas que não têm a sua. Fixe com o processo estável:
  daí em diante cada ponto novo é comparado com a referência.
- **Capacidade**: Cp e Cpk com a variação dentro do subgrupo; Pp e Ppk com a
  variação total do período. 1,33 ou mais = capaz; 1,00 a 1,33 = no limite; abaixo
  de 1,00 = não cabe na especificação. Com menos de 25 subgrupos o índice é
  preliminar (*).
- **Carta de parâmetro de processo** (com o módulo Processo e receitas): valores
  individuais das leituras de um parâmetro, com a faixa da receita como
  especificação — mostra deriva antes de sair da faixa.
- Avisa as OPs em produção cujo produto tem características e ainda não teve
  medida. CSV das medições do período.

Ver é para todos; características e limites exigem a permissão *Controle
estatístico* (o supervisor tem por padrão); excluir uma medição também.

## 6h4. Manutenção de máquinas (módulo Manutenção)

Aba **Manutenção** da Fábrica. Ordens de serviço, preventiva por máquina e os
indicadores de falha (MTBF e MTTR) tirados das paradas que a máquina já registra.
Nunca bloqueia a produção.

- **Ordem de serviço (OS)** de uma máquina ou de um molde: *corretiva* (quebrou),
  *preventiva* (do plano) ou *melhoria*, com prioridade (urgente, alta, normal,
  baixa). Quem tem *Apontar* abre — o operador pede pela tela; quem tem
  *Manutenção* inicia o atendimento, conclui (serviço feito, causa, peças e
  materiais, início e fim do atendimento) ou cancela (com motivo). OS urgente
  aberta vira alerta na aba e na Visão geral.
- **Ligada à parada**: a corretiva aberta com a máquina parada fica ligada àquela
  parada (a OS mostra o motivo e se a máquina ainda está parada). A lista **Falhas
  sem OS** traz as paradas de falha do período que ainda não têm OS, para abrir a
  corretiva num clique.
- **Planos de preventiva da máquina**: a cada N dias, com um checklist (uma tarefa
  por linha) que vira a lista da OS. Situação *em dia*, *perto* (falta 10% do
  intervalo, no máximo 7 dias) ou *vencida* (alerta na Visão geral). Concluir a OS
  do plano marca o plano como feito; a próxima conta a partir daí.
- **Na extrusora, também por horas de rosca ou kg**: o plano pode ter, além dos
  dias, *a cada N horas de rosca* (girando com material: rosca em vazio e parada não
  contam) e/ou *a cada N kg extrudados* (refugo incluído), desde a última. Vence o que
  chegar primeiro; *perto* a partir de 90% das horas ou dos kg. A data da próxima por
  horas/kg é estimada pelo ritmo dos últimos 14 dias (ou dos dias com coleta, se ela
  começou depois) e o aviso diz "vencida pelos kg" ou "pelas horas de rosca". As
  somas são refeitas a cada 5 minutos. Na injetora o plano continua só por dias.
- **Preventiva do molde** continua por batidas (cadastro do molde) e aparece na
  mesma lista de preventivas; concluir a OS preventiva do molde zera a contagem.
- **Indicadores por máquina** no período: falhas, tempo parado por falha, % do
  tempo planejado, **MTTR** (duração média das paradas de falha já encerradas: o
  tempo até a máquina voltar) e **MTBF** (tempo em operação ÷ falhas; tempo em
  operação na mesma base do OEE: planejado menos paradas e setup). Falha que começou
  antes do período soma tempo, mas não conta como falha; parada em andamento conta
  como falha e fica fora do MTTR. Paradas sem motivo não entram (a tela avisa
  quantas). Use 30 dias para o MTBF.
- **Motivos que contam como falha**: escolhidos na própria aba entre os códigos de
  parada não planejada da legenda. Até alguém salvar, vale a sugestão pelo nome e
  pela categoria do motivo (mecânica, elétrica, hidráulica, pneumática, manutenção,
  quebra, falha, defeito, vazamento). Setup e parada planejada nunca contam.
- CSV das OS do período. Webhooks `manutencao.os_aberta` e `manutencao.os_concluida`.

Ver é para todos; abrir OS exige *Apontar* ou *Manutenção*; atender, planos e
motivos de falha exigem a permissão *Manutenção* (o supervisor tem por padrão).

## 6h5. Extrusoras (módulo Extrusão)

Na extrusora de plástico a produção sai em **kg pela rotação do motor**, lida do
inversor (`rpm`) ou de um totalizador de rotações do gateway (`rotacoes`):

```
kg = k × rotações ÷ 60          k = vazão específica (kg/h por rpm do motor)
```

Cartões de OP, motivo, operador e qualidade, execuções, lotes, refugo e webhooks
são os mesmos das injetoras. O plano completo, com as próximas fases, está em
`docs/PLANO_EXTRUSAO.md`.

- **Entrar no MES**: com o módulo na licença, o dispositivo que publica `rpm` ou
  `rotacoes` e não tem `ciclo` aparece na lista de máquinas como **Rotação (extrusora)** e
  entra como extrusora ao ser marcado (seção 2). Tipo e parâmetros ficam em
  **Configurações → Extrusoras**: de onde sai o kg (rpm do inversor ou
  totalizador), rotação mínima (padrão 50 rpm), parada após (padrão 120 s), rotação
  máxima (teto do salto do totalizador; vazio = 6.000 rpm) e redução motor ÷ rosca
  (só para mostrar).
- **Vazão (k)**: na mesma aba, um ponto de referência medido — "a 1.200 rpm faz
  126 kg/h" — por produto em kg ou como padrão da extrusora. Vale o mais
  específico: o do produto da OP, depois o padrão. O k novo vale dali em diante:
  cada minuto gravado guarda o k que usou. Para refazer o kg desde um instante (a
  OP toda, por exemplo), preencha **Aplicar desde**. Sem k, as rotações ficam
  gravadas com 0 kg e o cartão da máquina avisa "sem vazão (k) cadastrada".
- **Pela rpm**: entre duas leituras seguidas — as duas na rotação mínima ou acima,
  a até 90 s uma da outra — a rotação é integrada e repartida em minutos; cada
  minuto com produção vira uma linha com rotações, rpm média, k e kg. Lacuna maior
  que 90 s não soma kg. **Pelo totalizador**: o kg sai da diferença entre leituras,
  com reinício e salto impossível tratados como no totalizador de peças; a rpm
  continua vindo, para a situação e as paradas.
- **Paradas pela rotação**: parada quando a rpm fica abaixo da mínima pelo tempo de
  parada (o início é a primeira leitura abaixo); acaba quando a rpm volta e fica
  30 s acima. O motivo vem do cartão, como nas injetoras, sem o desconto do alerta
  (o instante já é o real). Entre a mínima e a nominal não é parada: é perda de
  performance.
- **Situação**: *produzindo* (última rpm na mínima ou acima), *ociosa* (abaixo da
  mínima, ainda dentro do tempo de parada), *parada* (parada aberta) ou *sem dados*
  (sem leitura há mais de 3 min). O cartão mostra a rpm, o kg/h agora, os kg da OP
  e do dia; a TV mostra a rpm no lugar do ciclo.
- **OEE** pela vazão nominal (seção 5); **previsão de término, PCP e custos**
  também (seções 6c, 6e e 6f), e a ficha técnica do produto em kg tem a formulação
  em % (6d).
- Refugo e lote sem OP numa extrusora são em kg; OP aberta pelo cartão sem produto
  cadastrado nasce em kg. Pela tela, OP de produto em peças não abre numa
  extrusora.
- Reprocessar a mesma janela não muda nada: os minutos são refeitos das leituras
  gravadas.

### Aba Extrusão: pesagem e calibração do k

Em **Fábrica → Extrusão**:

- **Agora nas extrusoras**: situação, rpm (e a corrente, quando coletada), kg/h
  agora, kg no turno e no período, k vigente e a amostra para pesar.
- **Pesagem** — o operador confere o k pesando um trecho do produto:
  - **começar amostra** num corte e **terminar** no corte seguinte: a pesagem abre
    com os dois horários e só falta o peso da balança (sem o tubete); ou
  - **rolo já pesado**: os horários dos dois cortes e o peso.

  O intervalo vai de 3 min a 24 h. O MES integra as rotações do motor no intervalo
  e mostra o **k medido** (`kg pesado × 60 ÷ rotações`), o estimado com o k que
  estava valendo e a diferença. Pesagem que termina antes de a coleta trazer as
  leituras fica *aguardando* e fecha sozinha (em até 30 min, com o dado que
  houver). Com menos de 95% do intervalo com leitura de rpm, o k medido sai como
  pouco confiável e fica fora da tendência. **A pesagem nunca muda o k sozinha.**
- **Aplicar o k** (permissão *Extrusão*): **Aplicar este k** na pesagem — só para o
  produto da OP ou como padrão da extrusora —, com a opção de **refazer o kg da OP
  desde o início dela** (OP em andamento). Sem marcar, o k novo vale dali em
  diante. A troca entra no **histórico do k** com usuário e origem e sai no webhook
  `extrusao.fator_aplicado`. Cadastrar a vazão à mão em Configurações → Extrusoras
  também entra no histórico.
- **Gráfico do dia** (por extrusora): rpm média com a faixa mínima–máxima, kg/h
  contados, corrente do motor, paradas, OPs e pesagens; passe o mouse para ver os
  valores de cada minuto.
- **Histórico do k**: o k vigente no tempo, o k medido em cada pesagem e a
  **tendência** (aparece com 3 pesagens confiáveis em 90 dias). Queda de 5% ou mais
  em 7 dias ou mais vira alerta: com a mesma receita, costuma ser desgaste de rosca
  e cilindro ou tela (filtro) entupindo, e com o módulo Manutenção a tela oferece
  abrir uma OS de inspeção.
- **Saúde da coleta**: % do período com leitura de rpm, intervalo entre leituras,
  lacunas (mais de 90 s sem leitura não somam kg), reinícios e saltos do
  totalizador, rpm × totalizador, tempo de rosca em vazio e pesado × estimado, com
  avisos.
- **Alertas** (também na Visão geral e na IA): extrusora sem k que já tem pesagem
  para começar, pesagem 5% ou mais longe do estimado ainda não aplicada e queda do
  k medido.

**Rosca em vazio pela corrente do motor**: com a **carga mínima (A)** preenchida em
Configurações → Extrusoras, o MES passa a coletar também a variável `corrente`
(publicada junto com a rpm). Girando com a corrente abaixo da carga mínima (purga,
falta de material), a rotação não soma kg e o tempo conta como parada. A corrente
é coletada a partir do cadastro da carga mínima: o que já foi contado não muda.

**No resto do MES**:

- **Ordens**: ação **pesagem** nas OPs em kg de uma extrusora (em produção, pausada
  ou concluída) e o selo "pesado ±x%" quando a OP tem pesagem comparável.
- **Rastreabilidade**: o lote da extrusora mostra rpm média, kg/h produzindo, k
  usado e as pesagens do período; quantidades em kg.
- **Visão geral e TV**: kg/h agora (com k), kg no turno e o aviso "rosca em vazio".
- **Configurações → Códigos de parada**: **Sugestões para extrusão** preenche a
  lista de importação com paradas típicas (troca de tela, troca de matriz, purga,
  quebra do produto...) nos próximos códigos livres, pulando os que as máquinas já
  publicam. Confira com os cartões impressos antes de importar.
- **API v1** (com o módulo): `GET /api/v1/extrusao/situacao`,
  `GET|POST /api/v1/extrusao/vazoes` (pelo k ou pelo ponto "a ___ rpm faz ___
  kg/h"), `GET|POST /api/v1/extrusao/pesagens` (ex.: da balança) e
  `GET /api/v1/extrusao/historico-k`. Envio exige chave com escrita.
- **IA**: extrusoras agora, pesagens, histórico do k e saúde da coleta.

Cadastrar vazões e parâmetros e aplicar k exige a permissão *Extrusão*
(supervisor e técnico por padrão); registrar pesagem e amostra, a permissão
*Apontar*.

## 6i. Gravar cartões RFID

**Configurações → Cartões RFID** grava os cartões das máquinas com o leitor
**ACR122U** plugado num PC que abre o app pela rede da fábrica ou pelo NetBird.

### Como funciona

O navegador não fala com leitor USB sozinho, então o PC do leitor roda um
pequeno programa, o **AgenteRFID.exe**:

```
página do app (navegador)  ->  AgenteRFID.exe (127.0.0.1:47321)  ->  ACR122U (USB)
```

- Baixe em https://github.com/Jeffersonjkcontrol/relatorios-iot/releases/download/agente-rfid/AgenteRFID.exe
  (o link também aparece na tela quando o agente não está aberto). Não precisa de Java.
- Precisa do driver do ACR122U instalado (o mesmo do programa antigo).
- Deixe a janela do agente aberta enquanto grava. Se o navegador perguntar se a
  página pode acessar a rede local, permita.
- O agente só aceita pedidos de páginas da rede da fábrica: direto (`nexus-industrial.local`,
  IPs 192.168/10/172.16-31, localhost) ou pelo NetBird (nomes `.netbird.cloud`, IPs
  100.64 a 100.127), este a partir do agente 1.1.0. Um site da internet não consegue usá-lo.
- Se a tela disser que o agente aberto **não aceita este endereço**, ele é de antes da
  1.1.0 (a versão aparece na janela dele): feche-o, baixe o novo pelo link da tela e abra-o.

### O que dá para gravar

| Tipo | Bloco 1 | Bloco 2 |
|---|---|---|
| Ordem de produção | `op_rfid` | nº da OP (só números) |
| Funcionário | `fun_rfid` | código (letras/números, sem espaço) |
| Código de parada | `maq_rfid` | código (só números) |
| Qualidade | `quali_rfid` | `aprovado` ou `reprovado` |

Máximo de 16 caracteres, sem acento. Os blocos 4 e 5 são sempre regravados em
branco (o firmware emenda o conteúdo dos blocos 2, 4 e 5). Os blocos de chave do
cartão (0, 3, 7…) nunca são gravados.

Cada gravação é **lida de volta e conferida**. A tela também:
- avisa ao gravar os códigos de parada 10 e 24 (bloqueiam a contagem) e 13 (não libera o relé);
- cadastra na legenda o nome digitado para um código novo;
- avisa, ao gravar ou ler o cartão de uma OP, se o Nexus ainda não tem essa OP ou se ela está sem
  cadastro. Quem planeja tem ali o botão **Cadastrar a OP** (ou **Completar a OP**), que abre a
  janela com o número do cartão já preenchido; quem só grava cartões vê onde ela vai aparecer;
- **lê** um cartão e mostra o tipo, o conteúdo e o nome;
- grava **em sequência** (marque vários códigos e vá trocando o cartão);
- guarda o **histórico**: quem gravou, quando e o número de série do cartão.

O `.exe` é gerado automaticamente pelo GitHub Actions (workflow `agente-rfid.yml`)
quando a pasta `agente_rfid/` muda.

## 6j. Assistente de IA com o MES

Com o MES ativo, a página **IA** consulta o banco local do MES com as mesmas funções
das telas — o OEE, as paradas e a previsão das OPs que ela dá são os da tela Fábrica.

- **Núcleo** (sempre, com o MES ativo): máquinas agora, OEE e produção, paradas
  (Pareto, por máquina, em andamento, mais longas), ordens de produção com previsão
  de término e atraso, detalhe de uma OP, lotes e genealogia, saúde da contagem,
  produtos e moldes, e **alertas** (tudo o que pede atenção agora, juntando os módulos).
- **Módulos**: cada módulo liberado na licença acrescenta as suas consultas — ciclo
  projetado × real e em qual injetora cada molde rende mais (Moldes);
  inspeções (Qualidade); OS, MTBF/MTTR e preventivas (Manutenção); processo agora e
  no período (Processo e receitas); Cp/Cpk e sinais (Controle estatístico); produção
  por operador; programação do PCP; estoque; ficha técnica; pedidos de venda; MRP e
  pedidos de compra; custos; romaneios e recall (Expedição). Módulo em modo consulta
  (licença vencida) continua consultável.
- **Permissão de quem pergunta**: a IA só recebe as consultas que o usuário pode ver
  na tela (ex.: custos só com a permissão *Custos*; PCP com *Planejar OP*; Gestão com
  as permissões da Gestão). Se perguntarem de um módulo sem permissão ou não
  contratado, ela diz qual é o caso, sem inventar números. A execução confere licença
  e permissão de novo.
- **Instruções montadas pelos módulos**: a IA recebe o significado de OP, lote, OEE,
  MTBF, Cpk etc. e "onde fica / como fazer" só dos módulos que o usuário tem.
- **Só consulta**: nenhuma consulta grava no banco. Para criar ou alterar algo, a IA
  explica onde fazer na tela. Fora do chão de fábrica (inclusive financeiro, fiscal e
  RH) ela recusa.
- Com o MES ativo, o OEE e as paradas pela plataforma IoT saem da IA; as consultas de
  variável da plataforma continuam para dados brutos que o MES não guarda.
- **Conversas por usuário**: cada um vê só as próprias; as antigas (de antes desta
  versão) ficam só para o gestor.

Código: `app/ai/mes_tools.py` (consultas, licença, permissão e limpeza do resultado —
datas locais, durações, OEE em %, sem ids, teto de ~14 mil caracteres) e
`app/ai/contexto_mes.py` (textos por módulo e exemplos da página). Módulo novo: some
a consulta em `mes_tools.py` com `modulo=` e `perms=`, e os textos em `contexto_mes.py`.

---

## 7. Integração com ERP

### CSV

Configurações → Integrações. Cabeçalho obrigatório; separador `;`, `,` ou tab.

```
numero;produto_codigo;produto_descricao;quantidade;maquina;ciclo_padrao_s;data_fim_prev;cliente;liberar
112729;TP-01;Tampa 20L azul;5000;inj13;17,2;14/11/2026;ACME;sim
```

Obrigatórias: `numero`, `produto_codigo`, `quantidade`. Aceita também `molde_codigo`,
`cavidades`, `data_inicio_prev`, `pedido`, `observacao` e `produto_unidade` (PC ou KG;
também `unidade` ou `un` — só vale para produto novo). Quantidade em kg aceita
decimal ("1500,75"). Reimportar o mesmo arquivo não duplica.

### API `/api/v1`

Chave criada em Configurações → Integrações, enviada em `X-API-Key: mes_...`
(ou `Authorization: Bearer mes_...`). Chave de leitura não envia dados.
Documentação interativa em `/docs` (com login).

| Método | Rota | Para quê |
|---|---|---|
| GET | `/api/v1/status` | situação da coleta |
| POST | `/api/v1/ordens` | cria/atualiza uma OP ou uma lista, pelo número |
| GET | `/api/v1/ordens?status=em_producao` | lista OPs |
| GET | `/api/v1/ordens/{numero}` | uma OP com a produção contada; `pct` só chega a 100 com a quantidade feita; `unidade` = PC ou KG (quantidades em kg com até 3 casas) |
| GET | `/api/v1/apontamentos?desde=&ate=&ordem=` | produção por lote (últimas 24 h se sem datas) |
| GET | `/api/v1/paradas?desde=&ate=` | paradas com motivo |
| GET | `/api/v1/lotes/{codigo}` | genealogia do lote |
| POST | `/api/v1/funcionarios` | sincroniza `[{codigo, nome}]` |
| GET/POST | `/api/v1/clientes`, `/api/v1/fornecedores` | lista / cria-atualiza pelo `codigo` (Cadastros mestres) |
| POST | `/api/v1/fichas` | `{produto_codigo, molde_codigo, maquina, peso_galho_g, itens:[{mp_codigo, quantidade, perda_pct}]}` |
| GET | `/api/v1/estoque/saldos?tipo=mp\|produto` | saldos, empenho e situação |
| GET | `/api/v1/estoque/movimentos?desde=&ate=&tipo=` | movimentos (inclui `consumo_op` e `producao_op`) |
| POST | `/api/v1/estoque/movimentos` | `{tipo: entrada\|saida\|ajuste, item_tipo: mp\|produto, codigo, quantidade, lote_codigo, documento}` |
| POST | `/api/v1/estoque/inventario` | `{item_tipo, codigo, contado, lote_codigo}` — o MES lança o ajuste |
| GET | `/api/v1/pedidos?filtro=abertos\|atrasados\|todos` | pedidos com entregue, em OP, produzido, previsão e situação |
| GET | `/api/v1/pedidos/{numero}` | um pedido, com OPs e entregas |
| POST | `/api/v1/pedidos` | `{numero, cliente, data_pedido, data_entrega, ref_externa, itens:[{produto_codigo, quantidade, data_entrega}]}` |
| GET | `/api/v1/mrp` | necessidade por matéria-prima: saldo, OPs, pedidos, em compra, projetado, ruptura, pedir até, sugestão |
| GET | `/api/v1/compras?filtro=abertos\|atrasados\|todos`, `/api/v1/compras/{numero}` | pedidos de compra com o recebido |
| POST | `/api/v1/compras` | `{numero, fornecedor, data_pedido, data_prevista, itens:[{mp_codigo, quantidade, preco_unitario, data_prevista}]}` |
| POST | `/api/v1/compras/{numero}/recebimentos` | `{mp_codigo, quantidade, lote_codigo, documento, preco_unitario}` — cria o lote e dá entrada |
| GET | `/api/v1/custos/ordens?dias=30` | custo padrão x real das OPs e resumo por produto |
| GET | `/api/v1/romaneios?filtro=expedidos\|abertos\|todos`, `/api/v1/romaneios/{numero}` | romaneios com itens, volumes, peso e lotes |
| POST | `/api/v1/romaneios/{numero}/documento` | `{documento}` — o emissor devolve o nº da nota emitida |
| GET | `/api/v1/rastrear/{codigo}` | de um lote (MP ou produção) ou OP até os clientes que receberam |
| GET | `/api/v1/operadores?periodo=hoje\|ontem\|7d\|30d&maquina_id=` | produção por operador: tempo no posto, peças, refugo, desempenho, por máquina e por dia (módulo Produção por operador) |
| GET / POST | `/api/v1/processo/receitas` | receitas de processo; POST `{produto_codigo?, molde_codigo?, motivo?, itens: [{parametro, nominal?, minimo?, maximo?}]}` cria ou substitui pela chave produto + molde (módulo Processo e receitas) |
| GET | `/api/v1/processo/situacao` | agora: receita e último valor de cada parâmetro por máquina, e os que estão fora da faixa |
| POST | `/api/v1/processo/leituras` | `{maquina, parametro, valor, ts_ms?, observacao?}` — leituras vindas de um supervisório; fora da faixa dispara o webhook |
| GET | `/api/v1/processo/leituras?periodo=` | resumo por máquina e parâmetro e os desvios do período |
| GET / POST | `/api/v1/estatistica/caracteristicas` | características medidas da peça; POST `{produto_codigo, nome, unidade?, nominal?, lie?, lse?, casas?, subgrupo?}` cria ou atualiza pela chave produto + nome (módulo Controle estatístico) |
| POST | `/api/v1/estatistica/medicoes` | um subgrupo: `{produto_codigo, caracteristica, valores: [...], maquina \| ordem, ts_ms?, observacao?}` — de uma balança ou equipamento de medição; sinal dispara o webhook |
| GET | `/api/v1/estatistica/carta?produto=&caracteristica=&periodo=&maquina=` | pontos, limites, sinais e capacidade de uma característica |
| GET | `/api/v1/estatistica/resumo?periodo=` | capacidade e sinais por característica e máquina |
| GET | `/api/v1/manutencao/os?situacao=abertas\|encerradas\|todas&periodo=&maquina=` | ordens de serviço (módulo Manutenção) |
| POST | `/api/v1/manutencao/os` | abre OS: `{maquina \| molde, problema, tipo?, prioridade?, solicitante?, observacao?}` — de um sistema de manutenção ou supervisório; corretiva com a máquina parada fica ligada à parada |
| GET | `/api/v1/manutencao/indicadores?periodo=30d` | falhas, tempo parado por falha, MTTR e MTBF por máquina |

As rotas de gestão respondem 403 se o módulo não estiver na licença. Todas aceitam
um objeto ou uma lista e devolvem o resultado item a item.

```bash
curl -X POST http://nexus-industrial.local/api/v1/ordens -H "X-API-Key: mes_..." \
  -H "Content-Type: application/json" \
  -d '{"numero":"112729","produto_codigo":"TP-01","produto_descricao":"Tampa 20L","quantidade":5000,"liberar":true}'
```

Datas: `AAAA-MM-DD` ou `AAAA-MM-DDTHH:MM` (horário da fábrica).

### Webhooks

O MES faz `POST` no endereço cadastrado quando ocorre um evento: `ordem.criada`,
`ordem.liberada`, `ordem.iniciada`, `ordem.pausada`, `ordem.concluida`,
`ordem.cancelada`, `ordem.meta_atingida`, `refugo.apontado`, `inspecao.registrada`,
`estoque.movimentado`, `pedido.salvo`, `pedido.entrega`, `compra.salva`, `compra.recebida`, `romaneio.expedido`, `processo.fora_da_faixa`, `processo.normalizado`, `medicao.fora_de_controle`, `manutencao.os_aberta`, `manutencao.os_concluida`, `parada.iniciada`, `parada.encerrada`.

- Corpo: `{"evento": "...", "ts_ms": ..., "dados": {...}}`.
- Cabeçalhos: `X-MES-Evento` e `X-MES-Assinatura: sha256=<HMAC-SHA256 do corpo com o segredo>`.
- Falhou (erro de rede ou HTTP ≥ 300): novas tentativas em 1 min, 5 min, 30 min, 2 h e 6 h.
- Eventos antigos trazidos pelo histórico inicial não disparam webhook de parada/início.

---

## 8. Para quem desenvolve

```
app/mes/
  schema.py, db.py     banco mes.db (SQLite, WAL) e migrações numeradas
  config.py            configuração editável (tabela config)
  tempo.py             fuso, dia fabril, turnos
  cadastros.py         máquinas, produtos, moldes, matérias-primas, turnos, refugo
  ordens.py            OPs: estados, execuções, auditoria
  unidades.py          peça × kg: validação, arredondamento, formato, progresso da OP, totais por unidade
  ritmo.py             ritmo nominal (peças ou kg por hora), tempo ideal e o molde de cada contagem — conta única
  conjunto.py          OP de vários moldes (ordem_moldes): conjuntos completos
  lotes.py             atribuição de produção a OP e lote
  ingestao.py          pontos da plataforma -> ciclos, contagens, paradas
  coletor.py           laço de coleta, histórico, máquina que entra ou volta depois
  conta.py             máquinas do MES: a lista da conta, quem entra e quem sai, chave de leitura, acesso ao crachá
  producao.py          estado das máquinas, produção, paradas, OEE
  rastreabilidade.py   genealogia e etiqueta
  apontamentos.py      refugo, matéria-prima, motivo manual
  previsao.py          previsão de término da OP, situação da preventiva
  moldes.py            ciclo projetado × real por injetora, e em qual o molde rende mais (módulo Moldes)
  pcp.py               fila e calendário de cada máquina; em que tela se planeja a OP (ordens_no_pcp)
  qualidade.py         plano de inspeção e inspeções (módulo Qualidade)
  processo.py          parâmetros, receitas (revisões), leituras e faixa (módulo Processo e receitas)
  estatistica.py       características, medições, cartas, sinais e capacidade (módulo Controle estatístico)
  manutencao.py        ordens de serviço, planos de preventiva, motivos de falha, MTBF/MTTR (módulo Manutenção)
  extrusao.py          extrusora: rpm/rotações → kg por minuto, paradas e situação pela rotação, vazões (módulo Extrusão)
  rotas_extrusao.py    /api/mes/extrusao/* (Configurações → Extrusoras)
  retencao.py          expurgo dos ciclos brutos antigos, um lote inteiro de cada vez
  parceiros.py         clientes e fornecedores (Cadastros mestres)
  ficha.py             ficha técnica e roteiro
  estoque.py           livro de movimentos, baixa pela produção, empenho
  integracao.py        chaves, CSV, webhooks
  cracha.py            painéis por MQTT, uma conexão por painel: o nome do crachá (seção 4a) e a entrega do aviso de OP
  op_completa.py       a situação da OP de cada máquina e o aviso para o painel dela (seção 4b)
  rotas_cracha.py      /api/mes/cracha (Configurações → Coleta MES)
  api.py               /api/v1 (ERP)      rotas.py   /api/mes/* (telas)
  rotas_gestao.py      /gestao e /api/mes/{clientes,fornecedores,fichas,estoque}
app/templates/_mes_ordens.html  lista de ordens, ações e diálogos: Fábrica → Ordens e PCP → Ordens
app/cadastros.py       legenda dos cartões RFID (fica em ai_history.db)
app/mes/lista_legenda.py  lê, confere e grava a lista de funcionários ou de paradas vinda de um CSV
app/clients/nexus.py   cliente da API do jkcontrol.online ou da plataforma local (só leitura, menos criar o acesso ao crachá)
app/clients/mqtt.py    cliente MQTT 3.1.1 mínimo, em asyncio (só o que os painéis usam)
```

- **Migrações**: nunca editar uma já publicada; acrescentar ao fim de `MIGRATIONS`.
- **Totais** (`ordens.qtd_*`, `lotes.pecas`) são sempre recalculados a partir dos
  fatos, nunca incrementados.
- **Ingestão idempotente**: reprocessar os mesmos pontos não duplica nada.
- **Falha na coleta interrompe a passada**: nenhum erro de consulta é engolido, porque o
  cursor (`coletor_cursor_ms`) andaria por cima de leitura que não veio.
- **Unidade**: campos `pecas*` e `refugo` dos totais são só peças; kg vem em `kg*`,
  `refugo_kg` e `totais` (lista por unidade). Nunca somar os dois. Ritmo nominal só
  por `ritmo.py`.
- **Extrusora**: cada linha de `contagens` dela tem `rotacoes`, `rpm_media`,
  `segundos` e o `fator` (k) que usou; kg = k × rotações ÷ 60 (`extrusao.kg_de`).
  As leituras cruas de rpm ficam em `extrusao_leituras`, as vazões em
  `extrusao_vazoes`.
- **Testes**: `python_runtime\python.exe -m pip install -r requirements-dev.txt`,
  depois `python_runtime\python.exe -m pytest tests -q`. Não tocam na plataforma
  nem no banco real.
- **Backup**: `mes.db` fica no mesmo volume de dados já copiado pelo backup diário.

### Limites conhecidos

- Contagem com resolução do totalizador (15 min nos firmwares JKControl V12.x e 43B): as peças e o
  aviso de OP completa seguem essa cadência; ciclo e status são de minuto em minuto. O 43B, a
  partir do 2.7.0, publica também assim que a OP chega à quantidade planejada.
- Eventos de cartão enfileirados pelo firmware sem rede chegam com o horário da
  reconexão, não o da batida. As peças vão para a OP certa, menos quando houve várias
  trocas na mesma queda e um cartão de molde no meio: as de uma podem ir para a vizinha.
- Ciclos brutos (~90 mil leituras/dia com 45 máquinas) são guardados por 400 dias
  (Configurações → Coleta MES; 0 = sempre). Antes de apagar, o resumo do ciclo
  fica no lote — a genealogia continua completa. Peças, paradas, OPs, lotes e
  refugo nunca são apagados. Períodos mais antigos que a retenção perdem o ciclo
  real no OEE quando o produto/molde não tem ciclo padrão cadastrado.
- Extrusora: as leituras cruas de rpm ficam 35 dias (`retencao_leituras_dias`); os
  minutos (rotações, k e kg) ficam para sempre, e o "aplicar desde" refaz o kg a
  partir deles.
- Extrusora: cartão de OP que chega depois que a coleta já passou daquele instante
  (fila do firmware sem rede) não leva para a OP nova os minutos já gravados.
  Corrija iniciando a OP pela tela com o horário certo (início retroativo).
- Extrusora: sem a carga mínima (A) cadastrada, ou sem a variável `corrente` no
  dispositivo, rotação acima da mínima conta como produção mesmo sem material
  (rodando em vazio). Com ela, a rosca em vazio não soma kg e, passado o tempo de
  parada, vira parada (seção 6h5).
- Uma origem de dados por instalação: o jkcontrol.online ou a plataforma da fábrica, não
  as duas ao mesmo tempo.
- A coleta lê pela API da plataforma. Só o broker MQTT na rede da fábrica, sem a
  plataforma, não basta para a produção; para o nome no painel (seção 4a), basta.
