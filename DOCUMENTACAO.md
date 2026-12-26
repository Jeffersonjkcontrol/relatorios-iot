# 📊 Nexus Industrial — Documentação Completa

Sistema web para consulta histórica, cálculo de OEE, análise de moldes e chat com IA sobre dados de máquinas injetoras e extrusoras conectadas ao **jkcontrol.online** ou à mesma plataforma instalada na fábrica.

**Repositório:** https://github.com/Jeffersonjkcontrol/relatorios-iot
**Imagem Docker:** `ghcr.io/jeffersonjkcontrol/relatorios-iot:latest`
**Contato:** jefferson.piccirillo@jkcontrol.com.br

---

## 📑 Índice

1. [Visão geral](#1-visão-geral)
2. [Arquitetura](#2-arquitetura)
3. [Instalação no mini PC Linux](#3-instalação-no-mini-pc-linux)
4. [Configuração dos tokens (.env)](#4-configuração-dos-tokens-env)
5. [Páginas do app](#5-páginas-do-app)
6. [Acesso na LAN (mDNS / nome amigável)](#6-acesso-na-lan-mdns--nome-amigável)
7. [Acesso remoto via NetBird](#7-acesso-remoto-via-netbird)
8. [Painel Admin](#8-painel-admin)
9. [IA — provedores e uso](#9-ia--provedores-e-uso)
10. [Manutenção: backup, restauração, atualização](#10-manutenção)
11. [Troubleshooting](#11-troubleshooting)
12. [Stack técnico](#12-stack-técnico)
13. [Cheatsheet de comandos](#13-cheatsheet-de-comandos)
14. [Playbook de entrega para cliente novo](#14-playbook-de-entrega-para-cliente-novo)
15. [Roadmap](#15-roadmap)

> **MES** (página Fábrica, ordens, OEE, rastreabilidade, integração com ERP): ver [docs/MES.md](docs/MES.md).

---

## 1. Visão geral

### Funcionalidades

- 📊 **Relatórios** — consulta histórica de variáveis com preview, exportação PDF/CSV
- ⚙️ **OEE** — Disponibilidade × Performance × Qualidade das máquinas do MES, onde foi o tempo planejado e o PDF; sem o MES, calculadora pelos ciclos da plataforma
- 🤖 **IA** — chat em português que consulta as APIs (Anthropic / OpenAI / Google / Ollama)
- 📡 **Dashboard ao vivo** — a OP, o operador, a produção, o ciclo e a parada de cada máquina, atualizando a cada 10s
- 🔧 **Moldes** — ciclo projetado × ciclo real de cada molde em cada injetora, e em qual delas ele rende mais
- 🔐 **Multi-usuário** — papéis "gestor" (total) e "operador" (leitura)
- 🛠️ **Painel Admin** — modo manutenção, restart, backup, logs
- 🐳 **Containerizado** — imagem Docker ~76MB
- 🌐 **Acesso remoto** — via NetBird (VPN mesh WireGuard, zero config de NAT)

### Origem dos dados

| Origem | `JKCONTROL_BASE_URL` | Auth |
|---|---|---|
| **jkcontrol.online** (NEXUS CORE) | `https://jkcontrol.online` | header `Authorization: Bearer ag_...` |
| **Plataforma local**: a mesma, instalada na rede da fábrica | o endereço que se abre no navegador, ex.: `http://192.168.0.10:8080` | token `ag_...` criado nela |

É uma origem por instalação. O endereço em uso aparece no topo das telas. O app só lê pela API (`/api/devices`, `/api/devices/data`, `/api/devices/<d>/variables/<v>/data`); só publica, por MQTT, o nome do crachá e o aviso de OP completa nos painéis ([docs/MES.md](docs/MES.md), seções 4a e 4b).

---

## 2. Arquitetura

```
relatorios_ubidots/
├── app/
│   ├── main.py                    # FastAPI — rotas
│   ├── config.py                  # pydantic-settings (.env)
│   ├── transforms.py              # conversão (ms→s, etc.)
│   ├── oee.py                     # a tela OEE e o PDF: do MES ou, sem ele, dos ciclos da plataforma
│   ├── paradas.py                 # a tela Paradas e o PDF, com as mesmas duas origens
│   ├── fonte.py                   # as máquinas dessas duas telas
│   ├── live.py                    # os cartões do Ao vivo
│   │
│   ├── auth/                      # autenticação multi-usuário
│   │   ├── db.py                  # SQLite + bcrypt
│   │   └── session.py             # o login: cookie HTTPOnly assinado, com prazo
│   │
│   ├── admin/                     # painel admin
│   │   ├── settings.py            # modo manutenção, prazo e segredo do login
│   │   └── operations.py          # Docker API via unix socket
│   │
│   ├── clients/                   # acesso à plataforma
│   │   ├── nexus.py               # API do NEXUS CORE (jkcontrol.online ou local) + retry
│   │   ├── mqtt.py                # MQTT mínimo, só para os painéis (nome e OP completa)
│   │   └── base.py                # formato de uma leitura
│   │
│   ├── reports/                   # geração PDF/CSV (reportlab)
│   │   ├── csv_report.py
│   │   ├── pdf_report.py
│   │   ├── pdf_oee.py
│   │   ├── pdf_paradas.py
│   │   ├── pdf_moldes.py
│   │   └── comum.py               # abertura, tabelas e folha dos PDFs de OEE, Paradas e Moldes
│   │
│   ├── ai/                        # IA
│   │   ├── agent.py               # loop agêntico
│   │   ├── tools.py               # 8 ferramentas chamáveis pela IA
│   │   ├── db.py                  # SQLite de conversas
│   │   └── providers/             # adapters Anthropic, OpenAI, Google, Ollama
│   │
│   ├── templates/                 # Jinja2 (10 páginas)
│   └── static/                    # CSS + JS
│
├── deploy/linux/
│   ├── install.sh                 # instalador automatizado Ubuntu 22/24
│   ├── update.sh                  # atualizar mini PC já instalado
│   └── uninstall.sh
│
├── Dockerfile                     # multi-stage, imagem final ~76MB
├── docker-compose.yml             # com docker socket + volumes
├── entrypoint.sh                  # ajusta GID do docker socket
└── requirements.txt
```

### Stack

- **Backend:** Python 3.12 + FastAPI + httpx + pydantic-settings
- **Banco:** SQLite (usuários, sessões, histórico IA, modo manutenção)
- **PDF:** reportlab
- **Frontend:** Jinja2 + JS vanilla + marked.js (markdown da IA)
- **Auth:** bcrypt + itsdangerous (cookies HTTPOnly)
- **IA:** Anthropic SDK / OpenAI SDK / Google GenAI SDK / Ollama REST
- **Empacotamento:** Docker multi-stage
- **CI/CD:** GitHub Actions → ghcr.io
- **Acesso remoto:** NetBird (mesh VPN WireGuard, open source)

---

## 3. Instalação no mini PC Linux

### Hardware recomendado

- CPU: Intel N100 ou superior
- RAM: 4 GB mínimo, 8 GB recomendado
- Disco: 64 GB SSD (uso real: ~5 GB)
- Rede: Ethernet Gigabit
- OS: **Ubuntu Server 24.04 LTS** (mínimo recomendado)

### Pré-requisitos no mini PC

1. Ubuntu Server 24.04 instalado, SSH habilitado
2. Usuário com permissão `sudo` (ex.: `jkcontrol`)
3. IP fixo na LAN (configurar via `/etc/netplan/`)

### Instalação automatizada (1 comando)

No SSH do mini PC:

```bash
sudo apt update && sudo apt install -y curl

curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/install.sh | sudo bash
```

O instalador faz tudo:
- ✅ Atualiza apt
- ✅ Instala Docker CE oficial
- ✅ Cria estrutura em `/opt/relatorios-iot`
- ✅ Configura firewall UFW (libera porta 8000 só da LAN `192.168.0.0/16`)
- ✅ Cria systemd service (autostart no boot)
- ✅ Configura backup diário automático (02:00, retém 14 dias)
- ✅ Baixa imagem Docker e sobe container

Tempo total: ~5-10 minutos.

### Variáveis opcionais

```bash
# Mudar porta do app:
PORT=80 curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/install.sh | sudo bash

# Mudar faixa da LAN no firewall:
LAN_CIDR=10.0.0.0/8 curl ... | sudo bash
```

> O NetBird é instalado em passo separado (seção 7) — o instalador não o cobre.

### Dar o nome padrão `nexus-industrial` (recomendado)

Em vez do hostname feio (ex.: `jkcontrol-mini-pc`), o mini PC passa a se chamar
`nexus-industrial` — o endereço que o cliente digita:

```bash
curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/renomear_endereco.sh | sudo SEM_APELIDO=1 bash
```

Depois disso o cliente acessa via **mDNS** (zero config): `http://nexus-industrial.local`.
Detalhes e troca de nome numa fábrica que já usa o sistema: seção 6.

### Acesso final

| De onde | URL |
|---|---|
| **LAN da fábrica** (qualquer device) | `http://nexus-industrial.local` ⭐ |
| LAN pelo IP (fallback) | `http://192.168.0.251` |
| **Via NetBird** (você, de qualquer lugar) ⭐ | `http://nexus-<cliente>.netbird.cloud` |
| Local no próprio mini PC | `http://localhost` |

> A porta 80 é publicada pelo Docker (`80->8000/tcp`), por isso as URLs não levam `:8000`. Dentro do container o app continua escutando na 8000.

Login inicial: `admin` / `admin` (força trocar senha no primeiro acesso).

---

## 4. Configuração dos tokens (.env)

```bash
sudo nano /opt/relatorios-iot/.env
```

Conteúdo:

```env
# === Origem dos dados ===
# jkcontrol.online, ou o endereço da plataforma instalada na fábrica
JKCONTROL_BASE_URL=https://jkcontrol.online
JKCONTROL_TOKEN=ag_seuTokenJKControlAqui

# === IA (configure ao menos 1 provedor) ===
ANTHROPIC_API_KEY=sk-ant-...    # $5 grátis no signup
GOOGLE_API_KEY=AIza...          # free tier ~1500 req/dia (Gemini Flash)
OPENAI_API_KEY=                 # $5 grátis 90 dias (opcional)
OLLAMA_BASE_URL=                # http://localhost:11434 se rodar Ollama local

# === Servidor ===
HOST=0.0.0.0
PORT=8000
```

**⚠️ NÃO use aspas em volta dos valores.** O app aceita, mas é confusão evitar.

**Login:** não há nada para configurar aqui. O segredo que assina os logins é de cada instalação: o Nexus cria o dele na primeira vez que liga e guarda em `ai_history.db`. Para definir um à mão, ponha `SESSION_SECRET=` no `.env`; trocar o valor derruba os logins abertos. Quantos dias o login vale se escolhe em **Admin → Sessão dos usuários**.

Salvar (`Ctrl+O` Enter `Ctrl+X`) e reiniciar:

```bash
sudo systemctl restart relatorios-iot
```

### Obtendo os tokens

| Token | Onde gerar |
|---|---|
| `JKCONTROL_TOKEN` | https://jkcontrol.online → Segurança & API → Gerar Chave de API, nível VIEWER (Apenas Leitura). Também dá para deixar em branco e colar na tela: Configurações → Coleta MES |
| `ANTHROPIC_API_KEY` | https://console.anthropic.com → API Keys → Create Key |
| `GOOGLE_API_KEY` | https://aistudio.google.com/apikey → Create API key (free tier) |
| `OPENAI_API_KEY` | https://platform.openai.com/api-keys → Create new secret key |

---

## 5. Páginas do app

As cores de todas as páginas vêm das listas no alto de `app/static/style.css`, uma para o tema claro e outra para o escuro (o botão no canto direito do menu alterna). Azul é para o que se clica; verde, laranja e vermelho são só para situação. A TV (`mes_tv.html`) e os PDFs (`app/reports/`) repetem os mesmos tons, e `tests/test_cores.py` avisa se eles saírem do tom ou se um texto ficar difícil de ler.

### 🏠 `/` — Relatórios

Consulta histórica e exportação. Fluxo:
1. Selecionar Grupo (opcional) → Dispositivo → Variável
2. Período (datetime-local) → "Visualizar"
3. Preview com estatísticas + tabela das últimas amostras
4. Botões **Baixar PDF** / **Baixar CSV**

**Detalhes:**
- Datalist auto-preenche conforme você digita
- Transformações automáticas (ex.: `ciclo` em ms → s)
- Context dos pontos (molde) vai pro CSV em colunas separadas (`ctx.molde`, etc.)
- PDF em landscape se houver context; em retrato se não

### ⚙️ `/oee` — OEE

Com o **MES ligado**, mostra o OEE das máquinas do MES, os mesmos números de **Fábrica → OEE**. As paradas, as peças, o refugo, as cavidades e o ciclo padrão são os que o MES já tem: não há nada para digitar. As extrusoras entram em kg. As regras da conta estão em [docs/MES.md](docs/MES.md), seção 5.

**A página mostra:**
- OEE, Disponibilidade, Performance e Qualidade em cartões: verde a partir de 85%, amarelo a partir de 60%, vermelho abaixo
- Produção, refugo e os tempos: planejado, rodando e parado
- **Onde foi o tempo planejado**: quanto virou produção boa (o próprio OEE) e quanto se perdeu em paradas, setup, ritmo abaixo do padrão e refugo. Soma 100%
- A tabela por máquina e, embaixo dela, os avisos do que pesa no número, como a performance estimada e o período com dados só de uma parte
- O **memorial de cálculo**, com a conta passo a passo. Quando a performance para em 100%, ele mostra o tempo ideal inteiro e quanto dele valeu na conta

**Filtros:** hoje, turno atual, ontem, 7, 30 ou 90 dias, ou **Escolher datas…**, com dia e hora; e a máquina. O **Baixar PDF** sai com os mesmos filtros (permissão *Relatórios*).

**Com o MES desligado**, a tela é uma calculadora de uma injetora, pelos ciclos lidos da plataforma. A pessoa escolhe a máquina e informa o **ciclo ideal** (segundos), as **cavidades** (peças por ciclo) e o **refugo** (peças):

```
Disponibilidade = tempo rodando ÷ período
Performance     = ciclos × ciclo ideal ÷ tempo rodando
Qualidade       = (peças − refugo) ÷ peças
OEE             = as três multiplicadas
```

O ciclo maior que 3 vezes o ideal conta como parada.

### 📡 `/live` — Dashboard ao vivo

Um cartão por máquina com o que está nela agora, atualizado a cada 10 segundos:

- **OP** e produto, com as peças boas, a meta e a barra de quanto já saiu. Se a mesma OP roda em mais de uma máquina, o número grande é o que **esta máquina** fez, e a linha de baixo é a **OP inteira**, com a meta, o percentual e a barra. Com a quantidade feita, a barra fica verde e aparece **quantidade atingida**
- **Operador**: o último crachá, que vale por 24 h, e desde quando
- **Hoje**: a produção do dia fabril
- **Ciclo**: o último, o típico dos últimos 30 minutos (com ↑ ou ↓ quando está mudando) e o padrão. O típico é a mediana, porque o primeiro ciclo depois de uma parada vem com a parada inteira dentro
- **Molde**, **refugo** desta máquina na OP e **término previsto** da OP, com o aviso de quando passa da entrega
- Na extrusora, a rotação, os kg/h e os kg do turno no lugar do ciclo

| Situação | Critério |
|---|---|
| 🟢 **Produzindo** | Ciclo há menos de 3 min (o tempo de "ociosa" da coleta do MES). Na extrusora, rotação acima da mínima |
| 🟡 **Ociosa** | Sem ciclo há mais que isso, e sem aviso de parada |
| 🔴 **Parada** | O painel avisou a parada. O cartão diz há quanto tempo e o motivo |
| ⚫ **Sem sinal** | O painel não publica nada há mais de 1 hora. Depois de 24 h o cartão fica só com a hora da última leitura: a OP que estava nela pode ser de meses atrás |

**De onde vem:** do que o MES guardou até a última coleta, com as leituras mais novas da plataforma por cima. O crachá ou o cartão de OP passado agora aparece em até 20 segundos, sem esperar a coleta.

**Máquina fora do MES** também aparece, só com o que o painel dela publica. No lugar da meta vem a contagem do próprio painel, desde que o cartão da OP passou (o painel publica o contador a cada 15 minutos).

**Mostrar também** põe no cartão qualquer outra variável da conta (temperatura, nível, pressão). O dispositivo que não é máquina, como um medidor de água, aparece quando publica uma das escolhidas. A escolha fica guardada no navegador.

**Plataforma fora do ar:** um aviso no topo diz o motivo, e as máquinas do MES continuam na tela com o que tinha sido coletado.

**Consultas à plataforma:** uma por atualização para a conta inteira, guardada por 8 s; dez telas abertas custam o mesmo que uma. Cada máquina fora do MES que estiver rodando custa mais uma, a do ciclo típico.

### ⏸️ `/paradas` — Análise de paradas

Com o **MES ligado**, mostra as paradas das máquinas do MES, as mesmas de **Fábrica → Paradas**: o motivo do cartão ou apontado na tela, a OP e o funcionário que estava na máquina. As da extrusora também entram.

**A página mostra:**
- KPIs: paradas (e quantas em andamento), tempo parado, tempo médio, **% com motivo apontado** (disciplina operacional!), tempo em setup e em paradas planejadas
- **Tempo parado por motivo**, com o tipo (parada, setup ou planejada) e a categoria
- Tabelas por máquina e por funcionário
- Os eventos, do mais recente ao mais antigo: até 300 na tela e 200 no PDF. Os totais são sempre do período inteiro

**Filtros:** hoje, turno atual, ontem, 7, 30 ou 90 dias, e a máquina. O **Baixar PDF** sai com os mesmos filtros (permissão *Relatórios*). A parada que começou antes do período conta só a parte de dentro dele.

**O que não aparece:** o que aconteceu antes de a máquina entrar no MES, e a máquina desmarcada em Configurações → Coleta MES.

**Motivo errado ou faltando:** aponte em **Fábrica → Paradas**, e vale nas duas telas. O cartão sem nome aparece como `"Código 24 (sem nome)"`; o nome entra em **Configurações → Códigos de parada** (ou **Funcionários**).

**Com o MES desligado**, as paradas são reconstruídas das leituras da plataforma, sem a OP e sem o motivo apontado na tela:

| Variável | O que é |
|---|---|
| `parada` | 1 = máquina parada, 0 = rodando. As mudanças marcam o início e o fim do evento |
| `maq_rfid` | Cartão do **motivo**: vale o mais perto do início, dentro da parada (± 2 min de tolerância) |
| `fun_rfid` | Crachá do **funcionário**: vale o último antes do fim da parada (até 24 h) |

O código do cartão vem no contexto da leitura (`{"maq_rfid": "24"}`), com o valor sempre 1. No firmware antigo, o próprio valor é o código.

### 🗂️ `/cadastros` — Cadastros RFID (só gestor)

Traduz os códigos brutos dos cartões em nomes legíveis:

- **Motivos de parada**: código + nome + categoria (Material, Mecânica, Elétrica, Setup, Qualidade, Operacional)
- **Funcionários**: código + nome. Para cadastrar todos de uma vez, a lista entra por arquivo CSV em **Configurações → Funcionários → Importar lista**

Código que aparece nas análises sem cadastro é exibido como `"Código 12345 (sem nome)"` — basta cadastrar aqui que as análises passam a mostrar o nome.

### 🔧 `/moldes` — Moldes

Módulo **Moldes** da licença, com o **MES ligado**. Compara o **ciclo projetado** (o ciclo padrão de **Configurações → Moldes**) com o **ciclo real** de cada molde em cada injetora, e diz em qual delas ele rende mais.

**A página mostra:**
- Por molde e injetora: os dois ciclos, a diferença, as produções, as paradas, o refugo e as peças boas por hora. Com o mouse em cima aparecem as OPs, as horas e as peças de cada número
- A **diferença** em verde até 5% acima do projetado, em laranja até 15% e em vermelho daí para cima. Mais de 15% abaixo também fica laranja: confira o ciclo padrão do molde
- **Em qual injetora rende mais**: as peças boas por hora de cada uma, o motivo da diferença e a confiança. Com pouco histórico, ou quando a diferença pode ser acaso, ela avisa em vez de apontar uma
- O **ciclo real ao longo do tempo** contra o projetado, por semana (por dia em 7 e 30 dias). Um clique na linha da tabela escolhe o molde e a injetora
- As OPs que ficaram de fora por não terem molde, com o link para completar

**Filtros:** 7, 30 ou 90 dias ou 12 meses, o molde e a injetora. O **Baixar PDF** e o **CSV** saem com os mesmos filtros (permissão *Relatórios*).

**De qual molde é a produção:** do molde da OP. Escolhido depois, ele vale para tudo o que a OP já produziu; a OP encerrada precisa ser reaberta para isso. Na OP de conjunto, cada injetora tem o seu. Quando a própria máquina informa outro molde no ciclo, vale o dela.

A conta está na própria tela, em **Como a conta é feita**, e com mais detalhe na seção 6c do `docs/MES.md`.

### 🤖 `/ai` — Chat com IA

Sidebar de conversas anteriores + chat principal.

**Provedores disponíveis:** Anthropic Claude, OpenAI GPT, Google Gemini, Ollama (local).

**Modelos recomendados:**
- Claude Haiku 4.5 (~$0,005 por conversa, mais barato)
- Gemini 2.5 Flash (free tier generoso)
- GPT-4o-mini (~$0,002 por conversa)

**Tools que a IA pode chamar:**
- `list_platforms`, `list_groups`, `list_devices`, `list_variables`
- `summarize_variable` — estatísticas + 10 últimas amostras
- `compute_oee` — cálculo completo pelos ciclos da plataforma (com o MES ativo, a IA usa o OEE do MES)
- `compare_devices` — comparar várias máquinas
- `analyze_paradas` — paradas com Pareto por motivo, por máquina e por funcionário
- `list_rfid_codes` — códigos RFID cadastrados (motivos/funcionários)
- `calculate` — calculadora segura (estatística, math)
- `generate_report_link` — gera botão de download PDF/CSV

**Escopo limitado:** se você perguntar sobre clima, política, receitas, etc., ela recusa educadamente.

**Exemplos:**
- "Liste todas as injetoras"
- "Resumo de ciclo da inj01 nas últimas 24h"
- "Calcule OEE da inj02 hoje, ciclo ideal 60s, sem refugo"
- "Compare ciclo médio das inj01 e inj02 nesta semana"
- "Gere PDF de OEE da inj01 ontem" (com o MES ativo, o PDF sai da tela OEE)

### 👥 `/users` — Usuários e permissões (só gestor)

Listar, criar, excluir usuários, redefinir senha e trocar o papel de cada um.

**Cinco papéis:**
- **Gestor:** acesso total, sempre.
- **Supervisor**, **Líder de produção**, **Técnico** e **Operador:** o gestor marca o que
  cada um pode fazer na tabela **Permissões por papel** (vale na hora para todos do papel).
  A tabela abaixo é só o ponto de partida de cada papel:
  - **Líder de produção:** conduz o turno na linha — o do operador mais excluir refugo e
    ver a produção por operador.
  - **Técnico:** manutenção e qualidade — atende ordens de serviço, inspeciona, cuida de
    processo/receitas e do controle estatístico; não executa nem planeja OP.

| Permissão | Supervisor | Líder de produção | Técnico | Operador |
|---|:---:|:---:|:---:|:---:|
| **Executar OP** — Iniciar, pausar e concluir ordens de produção | ✓ | ✓ |  | ✓ |
| **Apontar** — Apontar refugo e motivo de parada | ✓ | ✓ | ✓ | ✓ |
| **Planejar OP** — Criar, editar, liberar, cancelar e reabrir OPs; importar OPs por CSV | ✓ |  |  |  |
| **Excluir refugo** — Excluir um apontamento de refugo | ✓ | ✓ |  |  |
| **Legenda** — Editar códigos de parada e funcionários | ✓ |  |  |  |
| **Cadastros** — Editar produtos, moldes, matérias-primas e lotes, e turnos | ✓ |  |  |  |
| **Manutenção** — Atender ordens de serviço (iniciar, concluir, cancelar), cadastrar planos de preventiva, escolher os motivos de falha e registrar a preventiva de molde (módulo Manutenção). Abrir OS usa Apontar | ✓ |  | ✓ |  |
| **Inspecionar** — Registrar inspeção de qualidade na OP (módulo Qualidade) | ✓ | ✓ | ✓ | ✓ |
| **Estoque** — Lançar entrada, saída, inventário e estorno de estoque (módulo Estoque) | ✓ |  |  |  |
| **Pedidos** — Criar e editar pedidos de venda e registrar entregas (módulo Pedidos) | ✓ |  |  |  |
| **Compras** — Criar pedidos de compra e registrar o recebimento da matéria-prima (módulo MRP e compras) | ✓ |  |  |  |
| **Custos** — Ver os custos de produção e editar o custo da matéria-prima e da hora-máquina (módulo Custos) |  |  |  |  |
| **Expedição** — Montar romaneio, conferir a separação e confirmar a saída da carga (módulo Expedição) | ✓ |  |  |  |
| **Processo e receitas** — Cadastrar parâmetros de processo e receitas (faixas por produto e molde) (módulo Processo e receitas) | ✓ |  | ✓ |  |
| **Controle estatístico** — Cadastrar as características medidas da peça e fixar os limites de controle (módulo Controle estatístico) | ✓ |  | ✓ |  |
| **Produção por operador** — Ver a produção por operador e cadastrar a habilitação do operador por máquina (módulo Produção por operador) | ✓ | ✓ |  |  |
| **Cartões RFID** — Gravar e ler cartões RFID | ✓ |  |  |  |
| **Relatórios** — Gerar relatórios em PDF e CSV | ✓ | ✓ | ✓ | ✓ |
| **IA** — Usar o assistente de IA | ✓ | ✓ | ✓ | ✓ |
| **Auditoria** — Ver o registro de quem fez o quê |  |  |  |  |

Sempre só do gestor (não delegável): Admin (manutenção, reiniciar, backup, logs),
usuários e permissões, coleta do MES, integrações com ERP e conhecimento da IA.
Se fossem delegáveis, quem as tivesse poderia se dar acesso total.

Ver painéis (Fábrica, TV, Ao vivo, OEE, Paradas, Moldes) é liberado para todos.
O bloqueio vale no servidor: abrir um endereço sem permissão devolve "sem
permissão", e a tentativa fica na auditoria como recusada.

### 🛠️ `/admin` — Painel admin (só gestor)

Veja [seção 7](#7-painel-admin).

### ⚙️ `/config` — Configurações (só gestor)

- Mostra de onde vêm os dados (jkcontrol.online ou plataforma local) e se o token está configurado
- Mostra status dos provedores de IA configurados
- Info do app (versão, fuso horário, etc.)

---

## 6. Acesso na LAN (mDNS / nome amigável)

Dentro da fábrica, o cliente **não precisa decorar IP**. O `avahi-daemon` anuncia o nome do mini PC na rede local e qualquer dispositivo conectado acessa pelo nome. O nome padrão é **`nexus-industrial`**.

### Setup

O script `deploy/linux/renomear_endereco.sh` troca o nome do mini PC, ajusta o `/etc/hosts`, reinicia o avahi e confere o nome na rede:

```bash
# instalação nova (não precisa manter o nome antigo)
curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/renomear_endereco.sh | sudo SEM_APELIDO=1 bash

# fábrica que já usa o sistema com outro nome (ex.: relatorios.local)
curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/renomear_endereco.sh | sudo bash

# outro nome
curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/renomear_endereco.sh | sudo NOME=nexus-cliente bash
```

Sem `SEM_APELIDO=1`, o nome antigo **continua respondendo** como apelido (serviço `nexus-apelido-mdns`, que anuncia o nome antigo no IP atual do mini PC). Assim favoritos, TVs e o **QR code das etiquetas de lote já impressas** — que guardam o endereço do dia em que foram impressas — continuam abrindo. Etiquetas novas já saem com o nome novo. O script não mexe no app, nos dados, na porta nem no NetBird, e pode rodar de novo.

Para tirar o apelido depois: rode de novo com `SEM_APELIDO=1`.

### Acesso

De qualquer device da LAN:
```
http://nexus-industrial.local
```

**Compatibilidade:**

| Sistema | mDNS funciona? |
|---|---|
| Windows 10/11 | ✅ Nativo |
| macOS / iOS / iPadOS | ✅ Bonjour nativo |
| Linux (Ubuntu, etc.) | ✅ avahi |
| Android (recente) | ⚠️ Parcial — Chrome 113+ funciona; apps antigos podem não. App "Fing" da Play Store ajuda |

### Plano B: reserva DHCP (se mDNS não funcionar na rede do cliente)

Algumas redes corporativas bloqueiam mDNS. Nesse caso, a TI do cliente reserva um IP fixo no roteador:

1. Roteador → "Reserva DHCP" ou "Static Lease"
2. MAC do mini PC → IP livre (ex.: `192.168.0.50`)
3. Cliente acessa `http://192.168.0.50`

### Plano C: bookmark no navegador

Independente da URL, ensine o cliente a salvar nos favoritos no primeiro acesso. Aí ele clica direto, sem digitar.

---

## 7. Acesso remoto via NetBird

### O que é

NetBird é uma VPN mesh baseada em WireGuard. Cria uma rede privada entre seus dispositivos com IPs `100.x.x.x`. Você acessa o mini PC de **qualquer lugar do mundo**, sem mexer no roteador da fábrica.

> **Por que NetBird e não Tailscale?** O projeto nasceu com Tailscale, mas em 11/2026 o plano gratuito deixou de atender o uso comercial. O NetBird cobre o mesmo cenário com plano gratuito de **5 usuários / 100 máquinas** e, diferente do Tailscale, é **open source e self-hostable** — se um dia o plano mudar, você sobe o servidor de gerenciamento num VPS próprio em vez de migrar tudo de novo.

### Vantagens críticas (por que adotar)

- **Independência de IP local** — cliente troca de roteador, muda sub-rede, leva o mini PC pra outra unidade → seu acesso continua igual
- **Sem port forward** — não precisa configurar nada no firewall do cliente
- **Funciona atrás de CGNAT** — operadoras 4G/5G que não dão IP público funcionam normalmente
- **DNS privado** — `http://nexus-<cliente>.netbird.cloud` em vez de decorar IP
- **Criptografia WireGuard** ponta a ponta
- **Open source** — dá pra self-hostar (plano B contra mudança de preço)

### Como funciona

```
[Seu notebook / celular]                  [Mini PC fábrica]
note-dell-jkcontrol                        relatorios
100.67.4.107    ←─ NetBird mesh ─→        100.67.8.127
                                             ↓
                                      Roda o app na porta 80
```

### Instalação no mini PC

**1. Crie a Setup Key** no dashboard (https://app.netbird.io) → **Setup Keys** → **Create Setup Key**:

| Campo | Valor |
|---|---|
| Name | `jkcontrol-maquinas` |
| Reusable | ✅ Ligado |
| Expires in | 30 dias |

**2. Instale o agente:**

```bash
curl -fsSL https://pkgs.netbird.io/install.sh | sh
```

> ⚠️ **Se o download travar** (`Conexão expirou` ao baixar o `.deb` de ~16 MB): o CDN do NetBird é lento no Brasil. O metadata baixa, o pacote não. Use o GitHub release, que é bem mais rápido:
>
> ```bash
> curl -fL --retry 5 --retry-delay 3 -C - -o /tmp/netbird.deb \
>   https://github.com/netbirdio/netbird/releases/download/v0.82.0/netbird_0.82.0_linux_amd64.deb
> ls -lh /tmp/netbird.deb     # confira ~16 MB antes de instalar
> sudo dpkg -i /tmp/netbird.deb
> ```
>
> O `-C -` retoma de onde parou — se cair, roda de novo. Isso não quebra atualizações futuras: o repositório `apt` já está configurado, então `apt upgrade` continua funcionando.

**3. Conecte:**

```bash
sudo netbird up --setup-key <SUA-SETUP-KEY>
```

**4. Libere o firewall** (sem isso o UFW bloqueia tudo que entra pela VPN — SSH, porta 80, ping):

```bash
sudo ufw allow in on wt0
```

**5. Confira:**

```bash
sudo netbird status -d
```

Procure por `Management: Connected`, `Signal: Connected`, e anote o **NetBird IP** e o **FQDN**.

### Instalação nos seus dispositivos

| Dispositivo | Como |
|---|---|
| **Windows / Mac / Linux** | Dashboard → **Peers** → **Add Peer** → escolha o SO |
| **Android** | Play Store → "NetBird" |
| **iPhone / iPad** | App Store → "NetBird" |

Nos seus dispositivos pessoais use **login por navegador** (mesma conta) — Setup Key só nas máquinas headless.

### Acesso

| De onde | URL |
|---|---|
| **Na fábrica** (LAN) | `http://nexus-industrial.local` |
| **De fora** (com NetBird ligado) ⭐ | `http://nexus-<cliente>.netbird.cloud` |
| De fora, pelo IP | `http://100.67.8.127` |
| SSH remoto | `ssh jkcontrol@nexus-<cliente>.netbird.cloud` |

Simetria fácil de lembrar: **`.local` dentro, `.netbird.cloud` fora**.

### Dashboard

https://app.netbird.io

Mostra todos os peers, último handshake e permite revogar acesso individual.

### Segurança

- Tráfego **end-to-end criptografado** (WireGuard)
- Quem não tem NetBird **não consegue acessar** o IP `100.x.x.x`
- Login do app ainda é necessário — o NetBird só dá o "túnel"
- Operadores comuns não precisam de NetBird — acessam só pela LAN local
- 🔑 **Revogue a Setup Key** depois de terminar as instalações (Dashboard → **Setup Keys**). Ela é reutilizável e fica gravada no histórico do bash da máquina — quem tiver a chave pluga um dispositivo na sua rede.

### "Último handshake: Nunca" — não é erro

A partir da versão 0.82 o NetBird usa **lazy connections**: o túnel com um peer só sobe quando há tráfego de verdade. Enquanto ninguém usa, o painel mostra `Nunca` e a bolinha apagada.

Para forçar: `ping 100.67.8.127`. Depois atualize o painel (↻) — o handshake aparece.

Efeito prático: o primeiro acesso pode demorar 1-2 segundos a mais. Normal.

### Opcional: acessar a rede inteira da fábrica

Por padrão você alcança só o mini PC. Se quiser chegar em **outros equipamentos** da LAN do cliente (gateways, CLPs, outras máquinas) sem instalar agente em cada um:

Dashboard → **Networks** → **Add Network** → **Entire Subnet** → `192.168.0.0/24`, escolhendo o mini PC (`relatorios`) como *routing peer*.

Útil pra diagnosticar a rede das injetoras sem depender de alguém no local.

### Troubleshooting

| Sintoma | Causa provável | Solução |
|---|---|---|
| `Daemon status: NeedsLogin` | Não autenticou ainda | `sudo netbird up --setup-key <KEY>` |
| Handshake "Nunca" | Lazy connection (normal) | `ping <ip-do-peer>` pra forçar |
| Ping não responde | Policy de acesso | Dashboard → **Access Control → Policies**: precisa de regra cobrindo os grupos dos dois peers (padrão: `All` → `All`) |
| Conecta mas não abre o app | UFW bloqueando a VPN | `sudo ufw allow in on wt0` |
| Download do `.deb` expira | CDN do NetBird lento no BR | Baixar do GitHub release (ver acima) |
| **Cartões RFID** não lê nem grava, com o agente aberto | AgenteRFID de antes da 1.1.0, que só aceita a página pela rede da fábrica | Fechar a janela dele, baixar o novo pelo link da tela e abrir |

```bash
sudo netbird status -d          # status detalhado
sudo netbird down && sudo netbird up   # reconectar
sudo systemctl restart netbird  # reiniciar o serviço
```

### Migração do Tailscale (se a máquina ainda tiver)

Remova **antes** de instalar o NetBird — os dois disputam a mesma faixa `100.64.0.0/10` e o roteamento pode embolar:

```bash
sudo tailscale down; sudo apt remove --purge tailscale -y
sudo rm -f /etc/apt/sources.list.d/tailscale.list /usr/share/keyrings/tailscale-archive-keyring.gpg
```

⚠️ Faça isso **pela rede local** (SSH no IP `192.168.0.x`), nunca pela própria VPN — você se desconecta no meio e fica sem acesso à máquina.

### Alternativa: Cloudflare Tunnel (domínio próprio + HTTPS)

Para URL personalizada e pública (ex.: `https://relatorios.suaempresa.com.br`), sem o cliente precisar de VPN:

1. Cria conta gratuita em https://cloudflare.com
2. Instala `cloudflared` no mini PC
3. Cria tunnel apontando pra `localhost:80`
4. Configura subdomain no Cloudflare DNS

Combina bem com **Cloudflare Access** (autenticação por e-mail antes do app).

⚠️ Cuidado: o app fica exposto na web — confie nas senhas dos usuários.

---

## 8. Painel Admin

Acessível em `/admin` apenas pra usuários **gestor**.

### 1️⃣ Modo manutenção

Ativa uma tela `/maintenance` pra operadores. Você (gestor) continua usando normal.

**Como usar:**
1. Digita uma mensagem (ex.: "Sistema em manutenção até 18h")
2. Clica "Ativar manutenção"
3. Operadores que tentarem acessar caem na tela de splash (auto-refresh a cada 30s)
4. Quando desliga, todos voltam ao normal

**Casos de uso:**
- Atualização rápida (`docker compose pull`)
- Mudança de tokens
- Cliente em atraso (bloqueia sem quebrar)
- Investigar bug

### 2️⃣ Status do container

Cards em tempo real:
- Estado (`running ✓`)
- Saúde (`healthy`)
- CPU %
- Memória (MB + %)
- Restarts (quantidade)
- Iniciado em (data/hora)

### 3️⃣ Ações

- **↻ Reiniciar container** — restart em ~10s sem precisar SSH
- **💾 Backup agora** — backup manual do volume
- **📋 Ver logs** — últimas 200 linhas em terminal escuro

### 🕵️ Auditoria (quem fez o quê)

**Admin → Auditoria.** Registra automaticamente toda ação que altera dados:
criar/editar/excluir, iniciar/concluir OP, apontar refugo e motivo de parada,
gravar cartão RFID, mudar legenda, turnos, produtos, usuários e configurações,
importações e chamadas do ERP pela API (identificadas pelo nome da chave).
Também entram o login (inclusive tentativas com senha errada) e o logout.

- Cada registro: data/hora, usuário e papel, IP, ação em português, item afetado,
  campos enviados e o resultado (ok / recusado).
- **Senhas, chaves e segredos nunca são gravados.**
- Consultas (abrir telas, ver painéis) não entram.
- Filtros por usuário, período, texto e "só recusadas"; exportação em CSV.
- Guardado por 1 ano; o mais antigo é apagado automaticamente.
- Vale só daqui para frente: ações anteriores à versão 1.8 não foram registradas.

### 4️⃣ Backups recentes

Lista dos arquivos `.tar.gz` em `/opt/relatorios-iot/backups/` com tamanho e data.

---

## 9. IA — provedores e uso

### Comparação de custos

| Provedor / Modelo | Custo / conversa típica | Free tier |
|---|---|---|
| **Claude Haiku 4.5** ⭐ | ~$0,005 (½ centavo) | $5 grátis no signup (~1000 conversas) |
| Claude Sonnet 4.5 | ~$0,03 | — |
| GPT-4o-mini | ~$0,002 | $5 grátis 90 dias |
| GPT-4o | ~$0,02 | — |
| **Gemini 2.5 Flash** ⭐ | ~$0,001 ou grátis | Free tier ~1500 req/dia |
| Gemini 2.5 Pro | ~$0,01 | Free tier limitado |
| Ollama (local) | $0 | Roda 100% local, qualidade depende do modelo |

### Recomendação

- **Começar:** Gemini 2.5 Flash (free tier alto, basta criar conta Google)
- **Produção robusta:** Claude Haiku 4.5 (mais confiável em tool use)
- **Análises complexas:** Claude Sonnet 4.5
- **Total privacidade:** Ollama com Llama 3.1 ou Qwen 2.5

### Configuração

No `.env`, configure ao menos uma chave. Reinicie o serviço.

Na página `/config`, você verá quais provedores estão ativos.

Na página `/ai`, escolha provedor + modelo no dropdown do topo.

### Como funciona o tool use

1. Você pergunta em português
2. A IA decide chamar uma "tool" (ex.: `list_devices`)
3. Backend executa a tool e devolve JSON
4. A IA recebe o resultado e formula a resposta
5. Pode chamar várias tools em sequência se a pergunta exigir

**Tudo isso é transparente — você só vê a resposta final.** Os chips abaixo da resposta mostram o nome de cada consulta feita (ex.: "OEE e produção").

### IA com o MES ativo

Com o MES ativo, a IA consulta o banco local do MES (máquinas agora, OEE, paradas, OPs com previsão, lotes, alertas) e as consultas dos **módulos liberados na licença**, só o que **o usuário que pergunta** pode ver na tela. As instruções da IA e os exemplos da página mudam conforme os módulos. Ela não grava nada. Detalhes em `docs/MES.md`, seção 6j.

Os provedores leem as chaves das **variáveis de ambiente** (no mini PC o Docker as entrega a partir do `.env`).

### Histórico de conversas

Salvo em SQLite. Sidebar à esquerda lista conversas anteriores (clique pra reabrir). Botão "+ Nova conversa" pra começar do zero.

Cada usuário vê só as próprias conversas. As conversas de antes da versão 1.10.0 (sem dono) ficam visíveis só para o gestor. Cada conversa fica até ser apagada (botão ×).

---

## 10. Manutenção

### Backup automático

Configurado pelo `install.sh`:
- Diariamente às **02:00**
- Mantém **14 dias** de backups
- Armazena em `/opt/relatorios-iot/backups/relatorios-AAAAMMDD_HHMMSS.tar.gz`
- Contém: SQLite (conversas IA, usuários, settings) + relatórios em `output/`

**Verificar status:**
```bash
sudo systemctl status relatorios-iot-backup.timer
ls -lh /opt/relatorios-iot/backups/
```

### Backup manual

```bash
sudo /usr/local/bin/relatorios-iot-backup
```

Ou via painel `/admin` → botão "Backup agora".

### Restaurar backup

```bash
sudo systemctl stop relatorios-iot
docker run --rm \
    -v relatorios-iot-data:/data \
    -v /opt/relatorios-iot/backups:/backup \
    alpine sh -c "rm -rf /data/* && tar xzf /backup/relatorios-AAAAMMDD_HHMMSS.tar.gz -C /data"
sudo systemctl start relatorios-iot
```

Substitua `AAAAMMDD_HHMMSS` pelo nome do arquivo desejado.

### Atualizar para versão nova

Quando há nova versão publicada no GitHub:

**Opção A — script de update (recomendado):**
```bash
curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/update.sh | sudo bash
```

**Opção B — manual:**
```bash
cd /opt/relatorios-iot
sudo docker compose pull
sudo docker compose down
sudo docker compose up -d
```

Downtime: ~10 segundos.

### Logs

```bash
# Logs em tempo real:
cd /opt/relatorios-iot
sudo docker compose logs -f

# Últimas 200 linhas:
sudo docker compose logs --tail 200
```

Ou via painel `/admin` → "Ver logs".

### Recursos do servidor

```bash
# CPU/RAM do container:
docker stats relatorios-iot --no-stream

# Espaço em disco:
df -h /
du -sh /opt/relatorios-iot
```

### Reiniciar serviço

```bash
sudo systemctl restart relatorios-iot
```

Ou via painel `/admin` → "Reiniciar container".

### Parar serviço

```bash
sudo systemctl stop relatorios-iot
```

---

## 11. Troubleshooting

### App não responde / página não abre

1. Verifique se o container está rodando:
   ```bash
   sudo systemctl status relatorios-iot
   docker ps | grep relatorios-iot
   ```
2. Veja logs:
   ```bash
   cd /opt/relatorios-iot && sudo docker compose logs --tail 100
   ```
3. Tente reiniciar:
   ```bash
   sudo systemctl restart relatorios-iot
   ```

### Token inválido / erro 401

1. Edite o `.env`:
   ```bash
   sudo nano /opt/relatorios-iot/.env
   ```
2. **Confira que os tokens NÃO estão entre aspas**
3. Reinicie:
   ```bash
   sudo systemctl restart relatorios-iot
   ```

### Erro 429 "Too Many Requests"

Limite de requisições de quem está respondendo (a plataforma ou o provedor de IA). Nas consultas à plataforma o app já tenta até 3 vezes, esperando entre elas. Se persistir:
- Outras integrações estão usando o mesmo token? Aguarde alguns minutos
- Na IA, o plano gratuito do provedor tem limite por minuto e por dia

### IA não responde

- Verifique se há chave de provedor configurada (`/config`)
- Verifique se há crédito no provedor escolhido
- Recarregue a página, abra nova conversa

### Esqueci a senha do admin

Acesso ao SQLite via container:
```bash
docker exec -it relatorios-iot python -c "
from app.auth.db import change_password, get_user_by_username
res = get_user_by_username('admin')
change_password(res[0].id, 'novaSenhaForte123')
print('Senha do admin redefinida para: novaSenhaForte123')
"
```

### Espaço em disco cheio

```bash
# Limpa imagens Docker antigas:
sudo docker image prune -af

# Apaga backups manuais (mantém os automáticos do cron):
find /opt/relatorios-iot/backups -name "*.tar.gz" -mtime +30 -delete
```

### Container fica reiniciando

```bash
# Ver os últimos logs antes do crash:
sudo docker compose logs --tail 200

# Se é problema de configuração, edite .env e restart
# Se persistir, abra issue no GitHub
```

### `nexus-industrial.local` não abre no navegador

**No PC do cliente, testar resolução:**

```bash
# Windows (cmd):
ping nexus-industrial.local

# Linux/Mac:
ping nexus-industrial.local
```

Se o ping não resolve:

1. **avahi-daemon parou?** No mini PC:
   ```bash
   sudo systemctl status avahi-daemon
   sudo systemctl enable --now avahi-daemon
   sudo systemctl restart avahi-daemon
   ```

2. **Wi-Fi com isolamento de clientes?** Alguns roteadores bloqueiam comunicação entre dispositivos por padrão. TI precisa desativar "AP isolation" ou "Client isolation". Alternativa: conectar via cabo.

3. **Android antigo?** mDNS não funciona em Chrome Android <113. Solução: instalar app "Fing" da Play Store, ou usar IP direto.

4. **Nome antigo não abre mais** (ex.: `relatorios.local` depois da troca)? No mini PC:
   ```bash
   sudo systemctl status nexus-apelido-mdns
   sudo systemctl restart nexus-apelido-mdns
   ```

5. **Fallback:** o IP `192.168.0.251` sempre funciona enquanto não trocar de IP.

### NetBird offline no painel

No mini PC:
```bash
sudo netbird status -d
sudo netbird up                  # reconecta
sudo systemctl restart netbird
```

Se o peer aparece com **"Último handshake: Nunca"**, não é erro — é a *lazy connection* da versão 0.82+: o túnel só sobe quando há tráfego. Force com `ping <ip-do-peer>` e atualize o painel.

Se continuar sem responder, verifique as **Access Control → Policies** no dashboard: precisa de regra ativa cobrindo os grupos dos dois peers. E confirme que o UFW libera a VPN: `sudo ufw allow in on wt0`.

---

## 12. Stack técnico

### Backend (Python)

- **FastAPI 0.115** — framework HTTP async
- **httpx** — cliente HTTP (com cache compartilhado e retry 429)
- **pydantic-settings** — leitura do `.env`
- **bcrypt 4.x** — hash de senhas
- **itsdangerous** — assinatura de cookies de sessão
- **reportlab 4.x** — geração de PDFs
- **anthropic-sdk / openai-sdk / google-genai** — IA
- **tzdata** — fuso horário (necessário no Windows)

### Infraestrutura

- **Docker** multi-stage (Python 3.12-slim, imagem final ~76MB)
- **SQLite** — banco único pra conversas IA, usuários, settings
- **systemd** — autostart no boot
- **UFW** — firewall (libera porta 80 só da LAN + interface `wt0` da VPN)
- **NetBird** — VPN mesh WireGuard pra acesso remoto (open source)

### CI/CD

- **GitHub Actions** — build automático em cada push pra main
- **ghcr.io** — registry da imagem (público)

---

## 13. Cheatsheet de comandos

### Status e diagnóstico

```bash
sudo systemctl status relatorios-iot                # status do serviço
docker ps | grep relatorios-iot                     # container rodando?
docker stats relatorios-iot --no-stream             # CPU/RAM
cd /opt/relatorios-iot && sudo docker compose logs -f  # logs em tempo real
```

### Operação

```bash
sudo systemctl restart relatorios-iot               # reiniciar
sudo systemctl stop relatorios-iot                  # parar
sudo systemctl start relatorios-iot                 # iniciar
sudo nano /opt/relatorios-iot/.env                  # editar config
```

### Backup

```bash
sudo /usr/local/bin/relatorios-iot-backup           # backup manual
ls -lh /opt/relatorios-iot/backups/                 # listar backups
```

### Atualização

```bash
curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/update.sh | sudo bash
```

### NetBird

```bash
sudo netbird status -d                              # status detalhado + IP + FQDN
sudo netbird up                                     # conectar
sudo netbird down                                   # desconectar (cuidado!)
sudo netbird up --setup-key <KEY>                   # registrar máquina nova
sudo systemctl restart netbird                      # reiniciar o serviço
sudo ufw allow in on wt0                            # liberar firewall pra VPN
```

### Hostname / mDNS

```bash
hostname                                            # ver hostname atual
curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/renomear_endereco.sh | sudo bash   # trocar para nexus-industrial (mantém o antigo)
sudo systemctl restart avahi-daemon                 # anunciar o nome de novo na LAN
avahi-resolve -4 -n nexus-industrial.local          # conferir no próprio mini PC
ping nexus-industrial.local                         # testar resolução mDNS de outro device
```

### Docker compose direto

```bash
cd /opt/relatorios-iot
sudo docker compose pull                            # baixar nova imagem
sudo docker compose up -d                           # subir
sudo docker compose down                            # parar
sudo docker compose ps                              # status
sudo docker compose logs --tail 200                 # logs
```

### Acessos

| O quê | URL |
|---|---|
| **App via mDNS (cliente, na LAN)** ⭐ | `http://nexus-industrial.local` |
| App pela LAN (IP) | `http://192.168.0.251` |
| **App via NetBird (você, de fora)** ⭐ | `http://nexus-<cliente>.netbird.cloud` |
| App via NetBird (IP) | `http://100.67.8.127` |
| SSH local | `ssh jkcontrol@nexus-industrial.local` |
| SSH via NetBird | `ssh jkcontrol@nexus-<cliente>.netbird.cloud` |
| GitHub repo | https://github.com/Jeffersonjkcontrol/relatorios-iot |
| Dashboard NetBird | https://app.netbird.io |
| GitHub Actions | https://github.com/Jeffersonjkcontrol/relatorios-iot/actions |
| Imagem Docker | `ghcr.io/jeffersonjkcontrol/relatorios-iot:latest` |

---

## 14. Playbook de entrega para cliente novo

Passo a passo reproduzível pra cada nova instalação. Tempo total: ~30-45 minutos.

### Pré-instalação (você prepara)

1. Compra/separa mini PC (Beelink S12, Mele Quieter, ou similar — ver seção 3)
2. Cria pendrive bootável Ubuntu Server 24.04 LTS
3. Pré-gera a **Setup Key** do NetBird em https://app.netbird.io → **Setup Keys** (marque *Reusable*)

### No cliente (presencial ou remoto via VNC)

```
[1] Instala Ubuntu Server 24.04
    - Hostname temporário: qualquer (vai trocar depois)
    - Habilita SSH durante a instalação
    - Cria usuário 'jkcontrol' com senha forte

[2] Conecta na rede do cliente (cabo de rede ou Wi-Fi)

[3] Descobre IP via DHCP
    - Roda 'ip a' no console local OU
    - Procura no painel do roteador

[4] SSH no mini PC
    ssh jkcontrol@<ip-descoberto>

[5] Instala curl
    sudo apt update && sudo apt install -y curl

[6] Roda o instalador
    curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/install.sh | sudo bash

[7] Dá o nome padrão (nexus-industrial)
    curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/renomear_endereco.sh | sudo SEM_APELIDO=1 bash
    exit  # sai e reconecta com nome novo

[8] Configura tokens
    ssh jkcontrol@nexus-industrial.local
    sudo nano /opt/relatorios-iot/.env
    # cola JKCONTROL_TOKEN e GOOGLE_API_KEY (ou outra IA)
    sudo systemctl restart relatorios-iot

[9] Instala NetBird (acesso remoto)
    curl -fsSL https://pkgs.netbird.io/install.sh | sh
    # se o download do .deb expirar, baixe do GitHub release (ver seção 7)
    sudo netbird up --setup-key <SUA-SETUP-KEY> --hostname nexus-<cliente>
    sudo ufw allow in on wt0        # sem isso o UFW bloqueia a VPN
    sudo netbird status -d          # anota o FQDN: nexus-<cliente>.netbird.cloud

[10] Primeiro login no app
     Abre http://nexus-industrial.local
     admin / admin → troca senha forte

[11] Cria usuário gestor real
     Vai em /users → Cria 'gestor' / senha forte / papel gestor
     (mantém o admin como backup ou exclui se preferir)

[12] (Opcional) Cria operadores
     Mesmo passo, papel 'operador'
```

### Entrega final

Imprime/envia ao cliente um cartão:

```
NEXUS INDUSTRIAL — <Nome do Cliente>
─────────────────────────────────────

🌐 Acesso (qualquer dispositivo da rede da fábrica):
    http://nexus-industrial.local

🔑 Login fornecido em separado.

📞 Suporte:
   Jefferson Piccirillo
   jefferson.piccirillo@jkcontrol.com.br
```

E pra você fica:
```
Acesso remoto: http://nexus-<cliente>.netbird.cloud
SSH:           ssh jkcontrol@nexus-<cliente>.netbird.cloud
```

> O nome na rede da fábrica pode ser `nexus-industrial` em todos os clientes (cada fábrica é uma rede separada). Já o nome no NetBird é um só para todas as suas máquinas: sem `--hostname`, ele vem do nome do mini PC e os clientes colidem. Por isso o `netbird up` do passo [9] leva `--hostname nexus-<cliente>`. O nome em uso em cada cliente está em https://app.netbird.io → **Peers**.
>
> Para renomear um peer que já existe: https://app.netbird.io → **Peers** → clique no peer → clique no nome, troque e salve. O endereço `<nome>.netbird.cloud` muda em segundos e o IP NetBird continua o mesmo. O endereço antigo deixa de existir: troque os favoritos e as TVs que abrem por ele e faça login no endereço novo. Os QR codes impressos com a tela aberta pelo antigo não abrem mais. Não use `netbird down`/`up` pelo SSH remoto: derruba a conexão. No primeiro `ssh` pelo nome novo, responda `yes` à pergunta de confiança (o nome mudou).

### Checklist de validação (antes de sair)

- [ ] App responde em `http://nexus-industrial.local` (mDNS)
- [ ] Login funciona (admin trocou senha)
- [ ] Página `/relatorios` lista dispositivos (token da plataforma OK)
- [ ] Página `/live` mostra os cartões das máquinas atualizando
- [ ] Página `/ai` aceita perguntas (provedor IA OK)
- [ ] Peer aparece no dashboard NetBird com nome correto
- [ ] ⚠️ **Testado com 4G do celular** (fora da rede da fábrica): `http://<fqdn>.netbird.cloud` e `ssh jkcontrol@<fqdn>.netbird.cloud` — testar pela LAN não prova acesso remoto
- [ ] Setup Key revogada no dashboard após as instalações
- [ ] Container reinicia limpo (`sudo systemctl restart relatorios-iot`)

---

## 15. Roadmap

### Próximas features sugeridas

- 🔔 **Alertas via Telegram** — IA monitora e avisa quando OEE cai
- 📺 **Modo kiosk** — tela cheia rotativa pra TV de chão de fábrica
- 🔄 **Comparação entre turnos** — agrupar dados manhã/tarde/noite
- 📊 **Excel formatado** — `.xlsx` com fórmulas, formatação condicional
- 🔐 **Kill-switch online** — bloqueio remoto pra modelo SaaS
- 🔄 **Atualização via UI** — botão "Atualizar app" no painel admin
- 🗄️ **Restaurar backup via UI** — sem precisar SSH
- 📈 **Gráficos no preview** — Chart.js inline nos relatórios

### Como contribuir / pedir features

Abrir issue em https://github.com/Jeffersonjkcontrol/relatorios-iot/issues ou contato direto.

---

## 📞 Suporte

**Jefferson Piccirillo**
✉️ jefferson.piccirillo@jkcontrol.com.br
🌐 https://jkcontrol.com.br

**Versão da documentação:** 1.26.1 — Dezembro/2026

### Changelog

- **1.26.1** — **OEE da OP de conjunto**: no produto feito com vários moldes, cada injetora usa agora o ciclo e as cavidades do molde que ela roda. Antes todas usavam os do primeiro molde da lista, e a performance das outras saía errada. O mesmo acerto vale para o desempenho em Produção por operador, o ciclo padrão no Ao vivo, a janela de custo da OP e as respostas da IA. Os períodos passados se corrigem sozinhos, e as OPs de um molde só não mudam. Se um molde do conjunto não tem ciclo padrão, a performance da injetora dele sai estimada (`*`): o ciclo do produto não entra, porque um número só não vale para peças diferentes. **Moldes**: trocar as máquinas das peças com a OP já produzindo passava para o outro molde o que já tinha sido feito; agora não muda. **Excluir molde**: o que está numa OP de conjunto dava erro; agora a tela explica que ele precisa ser desativado.
- **1.26.0** — **Ciclo projetado × real, e em qual injetora cada molde rende mais**: a tela **Moldes** foi refeita com os dados do MES. Para cada molde em cada injetora, ela mostra o ciclo projetado, o ciclo real, a diferença, as produções, as paradas, o refugo e as peças boas por hora. Abaixo, diz em qual injetora ele rende mais, por quê e com que confiança, e mostra o ciclo ao longo do tempo contra o projetado. A comparação é estatística: com pouco histórico, ou quando a diferença pode ser acaso, ela avisa em vez de apontar uma. Sai em PDF e CSV, e a IA responde com a mesma conta. O molde escolhido depois vale para tudo o que a OP já produziu. Antes a tela só conhecia o molde que vinha no contexto do ciclo, e a média do ciclo levava junto o tempo das paradas. Corrigido junto: a limpeza dos ciclos com mais de 400 dias podia cortar um lote no meio e refazer o resumo dele só com os ciclos que sobravam
- **1.25.2** — **Completar a OP que nasceu do cartão**: o botão **completar** agora é azul e fica ao lado do aviso *sem cadastro*, em Ordens; antes era uma palavra cinza no meio das ações da linha. O mesmo botão aparece na fila da máquina, em PCP → Programação, e em Fábrica → Ordens leva ao PCP. **Gravar cartão**: gravar o cartão não cria a OP, que só nasce quando ele passa na máquina. A tela agora avisa quando o Nexus ainda não tem a OP e oferece o cadastro na hora, com o número já preenchido. **Nova OP**: ao salvar, a lista mostra a OP criada; antes a tela continuava em outra lista. Detalhes em [docs/MES.md](docs/MES.md) (Completar a OP que nasceu do cartão)
- **1.25.1** — **PCP com a situação da máquina**: a fila de cada máquina mostra se ela está produzindo, parada (e há quanto tempo), ociosa ou sem dados, pela mesma regra da Fábrica e da TV. A OP só aparece como **rodando** enquanto a máquina produz; antes aparecia assim mesmo com a máquina parada. Com ela parada, a OP aparece como **na máquina**, com a barra só contornada no Gantt, e o fim previsto vale *se a máquina voltar agora*. **OP sem barra**: a que já fez a quantidade planejada, ou que não tem quantidade, agora aparece escrita na linha da máquina; antes a linha ficava vazia. A OP de conjunto conta uma vez só em **OPs abertas** e em **Terminam atrasadas**. O assistente de IA recebe as mesmas informações. **Fábrica e Ao vivo**: o nome comprido de máquina quebra de linha, e a situação não sai mais do cartão. Detalhes em [docs/MES.md](docs/MES.md) (PCP e pedidos de venda)
- **1.25.0** — **Cores novas**: o aplicativo usa agora as cores da marca JKControl, no tema claro e no escuro: menu azul-marinho, botões e links em azul e o turquesa do logo nos detalhes. Verde, laranja e vermelho ficam só para situação (produzindo, atenção e parada). Os cartões do OEE trocaram o fundo cheio por um tom claro, com o número colorido. A tela da TV e os PDFs seguem as mesmas cores. **Leitura**: nas 79 telas e janelas medidas, nenhum texto fica abaixo do contraste mínimo recomendado (WCAG AA), no claro nem no escuro; antes, no tema claro, era um em cada quatro. O cartão da máquina parada deixa de aparecer apagado em Fábrica → Visão geral. Os dados e o jeito de usar não mudam

- **1.24.0** — **Ordens no PCP**: o PCP passa a ter duas abas. **Programação** é a tela de antes, com o Gantt e as filas. **Ordens** é onde se planeja a OP: Nova OP, completar, liberar, editar, cancelar e reabrir, junto com todas as outras ações. **Fábrica → Ordens** fica com o que se faz na máquina: iniciar, pausar, concluir, refugo, matéria-prima, pesagem e inspeção. Quem planeja tem ali o atalho **Planejar no PCP**. Sem o PCP na licença, com a licença dele vencida ou com o PCP escondido do menu, tudo continua em Fábrica → Ordens. As permissões e a API não mudam. **Todos os botões da OP à vista**: em tela de notebook, os últimos ficavam escondidos à direita; agora passam para a linha de baixo. Detalhes em [docs/MES.md](docs/MES.md) (Onde se planeja e onde se executa)

- **1.23.0** — **OP completa no painel**: quando a OP da máquina chega à quantidade planejada, o Nexus avisa o painel dela por MQTT (`op_completa`), pelo mesmo acesso do nome do crachá. O aviso leva o número da OP, a quantidade planejada e as peças boas. Se um refugo lançado depois ou uma quantidade maior deixar a OP incompleta de novo, o painel também fica sabendo. O aviso se repete quando o painel volta de uma queda e quando o cartão da OP passa de novo. Cada máquina de um conjunto é avisada pela peça dela. Ele segue a contagem, que o painel publica a cada 15 minutos e, a partir do firmware 2.7.0, também quando a OP chega à quantidade planejada. A tabela dos painéis, em Configurações → Coleta MES, mostra o último aviso de cada um. O painel mostra o aviso a partir do firmware 2.7.0; os anteriores ignoram. Detalhes em [docs/MES.md](docs/MES.md) (seção 4b)

- **1.22.6** — **Quantidade atingida**: a OP que fez a quantidade planejada agora avisa na lista de ordens e no cartão da máquina (Fábrica, Ao vivo e TV), com a barra em verde. Antes a barra só parava em 100%, e 99,96% já aparecia como 100%. A OP continua contando até o cartão da próxima passar na máquina ou alguém concluir. **Encerradas com o dia**: a aba diz se a OP foi concluída ou cancelada e quando, da última para a primeira. **Concluir no PCP**: o botão fica no cartão da OP que está rodando. A pergunta, lá e em Ordens, passa a dizer o que falta, em que máquinas a OP roda e que o próximo ciclo reabre a OP se a máquina continuar com o cartão dela. A lista de ordens se atualiza sozinha a cada 30 s. Detalhes em [docs/MES.md](docs/MES.md) (Quando a OP termina)

- **1.22.5** — **A OP conta do zero**: no primeiro cartão de OP de um painel que já vinha contando sem OP, tudo o que ele tinha no contador entrava na OP nova. Agora essas peças ficam na produção da máquina, sem OP, e só as feitas desde que o MES a acompanha. As que já tinham entrado a mais saem sozinhas na atualização; quantas foram fica no histórico da OP, que a IA consulta. A contagem também ficou certa quando o operador passa de novo o cartão da mesma OP, passa um cartão de molde no meio dela ou troca de OP com o painel sem rede. **Cartão errado corrigido em seguida**: o da OP certa, passado menos de 2 minutos depois, podia ser ignorado, e a máquina seguia na OP errada. **Memorial do OEE**: o tempo ideal aparecia já cortado pelo limite de 100% da performance, e a conta escrita não fechava. Agora ele mostra o tempo inteiro e, quando o limite entra, quanto valeu na conta

- **1.22.4** — **Tela OEE com os dados do MES**: a tela OEE do menu lia os ciclos de uma máquina por vez direto da plataforma, contava uma peça por ciclo e pedia o ciclo ideal e o refugo na mão. Agora ela mostra os mesmos números da Fábrica, de todas as máquinas, com as paradas, o refugo e o ciclo padrão que o MES já tem. Mostra também onde foi o tempo planejado, o memorial de cálculo e os avisos do que pesa no número, e o PDF também. Com o MES desligado, continua uma calculadora, agora com as cavidades. **Cavidades da OP que nasce do cartão**: sem cadastro, a conta usava 1 peça por ciclo, e a performance parava em 100% mesmo com a máquina lenta. Agora usa as que o painel informa, no OEE e no desempenho do operador. **Máquina nova no MES**: os dias de antes de ela entrar contavam como tempo rodando, o que levantava a disponibilidade e o MTBF e derrubava a performance. Agora a conta começa quando o MES passa a ter dados dela. **IA**: avisa o mesmo que a tela no OEE, e passa a ler período com hora nas consultas de variáveis ("das 8h às 12h")

- **1.22.3** — **Análise de paradas com os dados do MES**: a tela Paradas do menu refazia a conta direto da plataforma e lia só o valor do cartão, que no Display 43B é sempre 1. Todo motivo e todo funcionário saíam como "Código 1 (não cadastrado)". Agora ela mostra as mesmas paradas da Fábrica, com o motivo do cartão ou apontado na tela, a OP, o nome do funcionário e o tipo (parada, setup ou planejada), e o PDF também. O período ganhou turno atual, ontem e dia fabril. Com o MES desligado, continua lendo a plataforma, com o código certo do cartão. **Cartão de motivo na parada certa**: quando a máquina dava um ciclo e parava de novo, o cartão passado na parada nova ia para a anterior, e a nova ficava sem motivo

- **1.22.2** — **Cartões RFID pelo NetBird**: com o app aberto de fora da fábrica, o agente do leitor recusava a página, e a tela dizia que ele estava fechado. O AgenteRFID 1.1.0 aceita a página aberta pelo NetBird, e continua recusando sites da internet; quem já tem o agente precisa baixar o novo, pelo link da tela. A tela também passa a dizer quando o agente está aberto mas não aceita o endereço

- **1.22.1** — **Cartão com o que cada máquina fez**: quando a mesma OP estava aberta em duas máquinas, as duas mostravam as peças e o refugo da OP inteira, mesmo a que não tinha feito nada. Agora o número é o da máquina, e o total da OP aparece à parte, com a meta e o percentual (Ao vivo, TV, Fábrica e IA). A máquina sem sinal há mais de 24 h não mostra mais a OP no Ao vivo e na TV. **O login vale o prazo escolhido em Admin → Sessão dos usuários**: antes acabava em 7 dias, qualquer que fosse a escolha. E o segredo que assina os logins passa a ser de cada instalação, criado por ela mesma; quem não tinha `SESSION_SECRET` no `.env` entra de novo depois desta atualização, a TV também

- **1.22.0** — **Tela de TV com todos os dados e letra proporcional**: cada cartão mostra a situação na cor do topo e há quanto tempo, o motivo da parada, a OP e o produto com a produção e a meta, o operador, o ciclo, a produção do dia e o término previsto. Antes o nome comprido saía cortado e empurrava a situação para fora, a máquina parada não dizia a OP e o operador não aparecia. A letra é a maior com que todos os cartões cabem, igual em todos, também em TV 4K e em TV em pé. A máquina que parou de publicar sai como **Sem sinal**, e não como parada há dias. O painel ligado que ainda não fez nenhum ciclo sai como **Ociosa**, e a extrusora com a coleta atrasada vale pela última rotação publicada; no Ao vivo, as duas apareciam como Sem sinal. Quem abre a TV ou outra página sem estar logado volta para ela depois do login: antes caía na página inicial. Detalhes em [docs/MES.md](docs/MES.md) (Tela de TV)

- **1.21.0** — **Ao vivo com a máquina inteira no cartão**: a OP e o produto com a produção e a meta, o operador, a produção do dia, o ciclo (último, típico e padrão), o molde, o refugo, o término previsto e, na parada, há quanto tempo e o motivo. Antes o cartão mostrava uma variável por vez. O crachá ou o cartão de OP passado agora aparece em segundos, sem esperar a coleta. Máquina fora do MES também aparece, com a contagem do próprio painel. Em **Mostrar também**, qualquer outra variável da conta entra no cartão. Com a plataforma fora do ar, a tela diz o motivo e fica com o que o MES tinha coletado. A tela Fábrica e a TV ficaram mais leves para o servidor: saber o último ciclo de cada máquina não lê mais todos os ciclos já gravados. Detalhes na seção `/live`

- **1.20.0** — **Funcionários e códigos de parada entram por arquivo CSV** (Configurações → Funcionários ou Códigos de parada → Importar lista). As colunas são reconhecidas pelo título, em qualquer ordem e com outras no meio, e os acentos saem certos nos formatos em que o Excel salva. Antes de gravar, a tela mostra quem é novo, quem muda de nome e as linhas que ficam de fora, com o motivo; ninguém é apagado. Colar a lista passa pela mesma conferência: antes, uma linha de título diferente de `codigo` virava funcionário, e nome e matrícula em ordem trocada eram gravados trocados. Lista grande entra de uma vez (mil nomes levavam quase meio minuto). Detalhes em [docs/MES.md](docs/MES.md) (Importar a lista de um CSV)

- **1.19.0** — **A chave de leitura da plataforma se troca na tela** (Configurações → Coleta MES, só o gestor), sem mexer no `.env` nem reiniciar. Ela é testada antes de ser guardada, e a que pode mais do que ler (MANAGER e ADMIN) é recusada. Quando a plataforma recusa a chave em uso, o campo se abre sozinho e a **lista de máquinas não some mais**: ficam as que já estão no MES, e dá para tirar uma mesmo sem a plataforma. **Cadastrar um painel à mão** passa a recusar chave de API: a ADMIN colada ali ficava guardada. Corrigido: na Fábrica, com o módulo Manutenção à mostra, o motivo de um abastecimento de matéria-prima recusado não aparecia. Detalhes em [docs/MES.md](docs/MES.md) (Trocar a chave de leitura)

- **1.18.0** — **Dados só do jkcontrol.online ou da plataforma local**: a Ubidots saiu do app (cliente, tokens, seletor de plataforma, telas e os exemplos com máquinas daquela época). Instalação que coletava de lá fica com a coleta desligada até o gestor ativar na origem nova; aí as máquinas antigas saem dos painéis, com o histórico guardado. **O gestor escolhe as máquinas**: Configurações → Coleta MES lista os dispositivos da conta, e só entra no MES o que for marcado, um a um ou todos de uma vez; o novo aparece na lista e espera. Dá para tirar e pôr de volta sem perder o histórico. Na mesma tela, com uma chave ADMIN da plataforma usada na hora e nunca guardada, o Nexus **cria o acesso ao crachá de todas as máquinas marcadas de uma vez**, sem gerar um token para cada. "Ciclos da máquina por leitura de ciclo publicada" passa a vir em 1, o valor do Display 43B (com painéis V12.x, mudar para 2). **Coleta refeita**: uma consulta leve por minuto diz o que tem leitura nova, e só isso é buscado; queda da rede ou da plataforma não deixa mais buraco (antes, a leitura de uma consulta que falhasse no jkcontrol.online se perdia); a primeira coleta e a máquina que entra depois trazem o estado em que a máquina já estava, sem o refugo digitado antes do histórico. No jkcontrol.online, `ciclo` passa a aparecer **em segundos** em Relatórios, OEE, Ao vivo, Moldes e IA (saía em milissegundos, e o OEE saía errado). Corrigidos: mínimo, máximo e média da prévia do relatório, que saíam divididos por 1000 duas vezes; "Dias de histórico" em 0, que impedia a coleta de começar; e o código do lote, que saía cortado nas etiquetas quando o nome do dispositivo é longo. Detalhes em [docs/MES.md](docs/MES.md) (Colocar para funcionar)

- **1.17.0** — **Nome no painel (crachá)**: quando alguém passa o crachá num painel 43B, o Nexus responde por MQTT com o nome cadastrado em Funcionários (`fun_rfid` → `fun_nome`), ou avisa que a matrícula não tem cadastro. Os painéis são ligados um a um em Configurações → Coleta MES, com um token próprio da jkcontrol.online ou num broker da rede da fábrica; painel fora da lista não é nem consultado. Precisa do firmware 43B v2.4.9 ou mais novo. Detalhes em [docs/MES.md](docs/MES.md) (Nome no painel)

- **1.16.1** — O **refugo digitado na máquina** passa a seguir a OP que vier no contexto (`op_rfid`, a mesma chave do ciclo), como o ciclo já seguia: o refugo que ficou na fila sem rede e só subiu depois da troca de OP continua na OP em que foi digitado, mesmo já concluída, sem reabri-la. Sem a OP no contexto (firmware 43B v2.4.1), continua valendo a OP que estava rodando quando o refugo chegou. Detalhes em [docs/MES.md](docs/MES.md)

- **1.16.0** — **Injetora da jkcontrol.online** (firmware Display 43B): o **refugo digitado na tela da máquina** (variável `refugo`, contexto `unidade` `peca` ou `kilo`) entra sozinho como refugo da OP que estava rodando, sem motivo e com "máquina" em quem apontou; kg numa OP em peças vira peças pelo peso da peça do produto (sem o peso, não é lançado e o aviso aparece na coleta); reprocessar não duplica e o excluído não volta. O **tempo de alerta de parada** (`alertaparada`) passa a ser lido como o firmware lê: abaixo de 1000, segundos; de 1000 para cima, milissegundos. Detalhes em [docs/MES.md](docs/MES.md)
- **1.15.0** — **Opcionais da extrusão** (módulo Extrusão, quinta fase, primeira rodada): **cor e tom no produto** (0 = natural ou mais claro … 9 = preto; Configurações → Produtos) e, no PCP da extrusora, a **purga** somada à troca quando a fila volta para uma cor mais clara (*PCP: purga*, padrão 60 min; barra laranja no Gantt e chip no cartão) e o botão **ordenar por cor (claro → escuro)**, que parte da cor que está rodando e junta o mesmo produto. **Preventiva da extrusora por horas de rosca e/ou kg extrudados**, além dos dias — vence o que chegar primeiro, com a data da próxima estimada pelo ritmo de uso e o aviso dizendo o que venceu. Editar um plano de preventiva sem mexer na data não regrava mais a "última feita". Detalhes em `docs/MES.md` (PCP e Manutenção)
- **1.14.0** — **Gestão fabril em kg** (módulo Extrusão, quarta fase): **ficha técnica por kg** com a coluna **Formulação %** (PEAD 96 + master 3 + aditivo 1 → 0,96 / 0,03 / 0,01 kg por kg, com a soma das matérias-primas em kg e a perda à parte; embalagem direto por kg; Matriz no lugar do Molde). **Previsão de término, PCP e custos pela vazão nominal** da extrusora (a do produto, senão a padrão): a OP em kg que ainda não produziu tem previsão, entra no Gantt com duração = kg ÷ vazão e tem custo-padrão por kg = formulação × custo + R$/h ÷ vazão. No PCP da extrusora a troca é de produto ou de matriz, e a extrusora só recebe OP em kg — pela tela (nova OP, editar, mover no PCP) OP de produto em peças não vai para ela. Consumo da OP no estoque em kg. Pedido em kg vai do PCP à expedição com a baixa de matéria-prima pela formulação. Detalhes em `docs/MES.md` (Unidade, Gestão fabril, PCP e Custos)
- **1.13.0** — **Calibração e telas da extrusão** (módulo Extrusão, terceira fase): aba **Fábrica → Extrusão** com as extrusoras agora, **pesagem** (amostra entre dois cortes ou rolo já pesado: o MES integra as rotações do intervalo e mostra o k medido, o estimado e a diferença), **aplicar o k** pela tela (produto ou padrão da extrusora, com a opção de refazer o kg da OP desde o início; nunca automático), histórico do k com a tendência (queda sugere desgaste de rosca/cilindro ou tela entupindo, com OS de inspeção), gráfico do dia (rpm, kg/h, corrente, paradas, OPs e pesagens) e saúde da coleta. **Rosca em vazio**: com a carga mínima (A) cadastrada, a corrente do motor é coletada e a rotação sem material não soma kg. Ação de pesagem e selo "pesado ±x%" nas Ordens, bloco da extrusora na genealogia do lote, kg/h e kg no turno no cartão e na TV, alertas na Visão geral, sugestões de motivos de parada para extrusão, API v1 (`/api/v1/extrusao/...`: situação, vazões, pesagens, histórico do k), consultas da IA e webhook `extrusao.fator_aplicado`. Corrigido: a tabela **Configurações → Extrusoras** ficava sempre desabilitada (o script da página não enxergava o estado do módulo). Detalhes em `docs/MES.md` (Extrusoras)
- **1.12.0** — **Extrusora no MES** (módulo Extrusão, segunda fase): máquina do tipo extrusora com a produção em kg pela rotação do motor — rpm do inversor ou totalizador de rotações do gateway, kg = k × rotações ÷ 60, minuto a minuto; paradas pela rotação (abaixo da mínima pelo tempo de parada), com o motivo pelo cartão como nas injetoras; situação produzindo/ociosa/parada/sem dados e cartão com rpm e kg/h agora; vazão específica (k) por produto ou padrão da extrusora em **Configurações → Extrusoras**, com "aplicar desde"; OEE pela vazão nominal. Com o módulo na licença, **Ativar coleta** reconhece a extrusora (publica `rpm` ou `rotacoes` e não tem `ciclo`). Cada tipo de máquina coleta só as suas variáveis — as injetoras pedem as mesmas de antes e os números delas não mudam. A coleta do MES no jkcontrol.online não perde mais o começo de janelas com mais de 5.000 leituras, e o cliente não recarrega os certificados TLS a cada requisição. Permissão e modelo de licença *Extrusão*. Detalhes em `docs/MES.md` (Extrusoras)
- **1.11.0** — **Produto em kg** (primeira fase do módulo Extrusão): campo **Unidade** no cadastro do produto (Peças ou Quilos); em kg, OP, refugo, lote, pedido, estoque, custo (R$/kg), romaneio (kg por volume e peso), etiquetas, API e CSV aceitam até 3 casas. Peças e kg nunca se somam: os totais saem por unidade ("12.340 pç · 3.420,5 kg"). A unidade trava depois que o produto tem OP, pedido, estoque ou ficha técnica. Fábrica só de injetoras vê tudo como antes. A coleta automática ainda conta peças — o kg medido pela extrusora vem na próxima fase. Detalhes em `docs/MES.md` (Unidade: peças ou kg)
- **1.10.1** — Papéis **Líder de produção** e **Técnico**, configuráveis como o Supervisor e o Operador (padrões próprios, editáveis em Usuários → Permissões por papel); o banco de usuários antigo é atualizado sozinho. Topo da tela: Sair e Alternar tema sempre visíveis (menu em duas linhas quando não cabe)
- **1.10.0** — **IA ligada ao MES**: consultas ao banco local do MES (mesmos números da tela Fábrica) e dos módulos liberados na licença, filtradas pela permissão de quem pergunta; instruções e exemplos montados pelos módulos; com o MES ativo, OEE e paradas pela plataforma IoT saem da IA; recusa também financeiro, fiscal e RH; conversas da IA separadas por usuário
- **1.9.0** — Endereço na fábrica passa a ser **`http://nexus-industrial.local`**: script `deploy/linux/renomear_endereco.sh` troca o nome do mini PC e mantém o nome antigo (`relatorios.local`) como apelido, para favoritos, TVs e QR codes de etiquetas já impressas. NetBird de clientes novos com `--hostname nexus-<cliente>`. Nitron: peer NetBird renomeado para `nexus-nitron` (`http://nexus-nitron.netbird.cloud`) e o nome antigo `relatorios.local` deixa de ser usado
- **1.8.0** — Módulo **MES** (ordens de produção, OEE, paradas com legenda de cartões, rastreabilidade por lote, integração com ERP). Documentado em [docs/MES.md](docs/MES.md)
- **1.7.0** — Migração Tailscale → **NetBird** (seção 7 reescrita): instalação com Setup Key, workaround do CDN lento via GitHub release, regra de firewall `wt0`, *lazy connections*, roteamento de sub-rede, revogação de chave. URLs atualizadas para porta 80 (`http://relatorios.local`) e IP fixo `192.168.0.251`
- **1.6.0** — Hostname amigável `relatorios.local` (mDNS), playbook de entrega, troubleshooting expandido, compartilhamento Tailscale, Tailscale Funnel/Cloudflare Tunnel
- **1.5.0** — Versão inicial com login multi-usuário, dashboard ao vivo, moldes, painel admin, Tailscale
