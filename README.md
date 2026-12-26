# Nexus Industrial

App web pra consultar dados historicos, calcular **OEE de injetoras**, tocar a fabrica (**MES**) e fazer **analise com IA**
com os dados do **jkcontrol.online** (NEXUS CORE) ou da mesma plataforma instalada na fabrica.

Tres tipos de saida: **Preview na tela**, **PDF formatado**, **CSV pra Excel/PowerBI**.

## Funcionalidades

- 📊 **Relatorios** - filtro por dispositivo/variavel/periodo, com transformacoes de unidade configuraveis
- ⚙️ **OEE** - Disponibilidade × Performance × Qualidade das maquinas do MES e onde foi o tempo; sem o MES, calculadora pelos ciclos da plataforma
- 🤖 **IA** - chat em portugues que consulta as APIs e analisa os dados (Claude / GPT / Gemini / Ollama)
- 🐳 **Docker** - empacotado pra rodar em qualquer servidor Linux

## Arquitetura

```
app/
├── main.py                 # FastAPI, rotas /, /oee, /ai, /config + endpoints /api/*
├── config.py               # pydantic-settings (.env): endereco e token da plataforma
├── transforms.py           # mapa (plataforma, variavel) -> conversao (ex.: ms->s)
├── oee.py                  # tela OEE e PDF: do MES ou, sem ele, dos ciclos da plataforma
├── paradas.py              # tela Paradas e PDF, com as mesmas duas origens
├── clients/
│   ├── nexus.py            # cliente NEXUS CORE (Bearer ag_...), nuvem ou local
│   ├── mqtt.py             # MQTT minimo, so para os paineis (nome e OP completa)
│   └── __init__.py         # factory make_client(platform)
├── mes/                    # MES: coleta, ordens, paradas, OEE, lotes (docs/MES.md)
├── reports/
│   ├── csv_report.py       # UTF-8 BOM, colunas ctx.* separadas
│   ├── pdf_report.py       # reportlab, landscape se tem context
│   ├── pdf_oee.py          # PDF de OEE com KPI cards coloridos
│   ├── pdf_paradas.py      # PDF de paradas
│   └── pdf_moldes.py       # PDF de moldes
├── ai/
│   ├── agent.py            # loop agentico (LLM -> tool -> LLM)
│   ├── tools.py            # 8 tools (list_devices, compute_oee, generate_report_link...)
│   ├── db.py               # SQLite local pra historico de conversas
│   └── providers/          # adapters Anthropic / OpenAI / Google / Ollama
├── templates/              # Jinja2 (base + 4 paginas)
└── static/                 # CSS (design tokens, dark mode) + app.js
```

## Como rodar - 3 opcoes

### Opcao A: Local Windows (desenvolvimento)
Veja [README-DEV.md](README-DEV.md) - usa Python embarcado, basta duplo-click no `run.bat`.

### Opcao B: Docker (recomendado para producao)
```bash
# Cliente:
git clone https://github.com/<Jeffersonjkcontrol>/relatorios-iot
cd relatorios-iot
cp .env.example .env
nano .env                       # tokens
docker compose up -d            # builda e sobe
```
Acesse `http://localhost:8000`.

### Opcao C: Mini PC Ubuntu 24.04 (instalacao em campo)
Use o instalador one-liner:
```bash
curl -fsSL https://raw.githubusercontent.com/<Jeffersonjkcontrol>/relatorios-iot/main/deploy/linux/install.sh | sudo bash
```
Documentacao completa em [deploy/linux/README.md](deploy/linux/README.md).

## Configuracao

`.env` na raiz do projeto:
```env
# Origem dos dados: jkcontrol.online ou o endereco da plataforma local
JKCONTROL_BASE_URL=https://jkcontrol.online
JKCONTROL_TOKEN=ag_...

# IA (opcional)
GOOGLE_API_KEY=AIza...        # https://aistudio.google.com/apikey (free tier)
ANTHROPIC_API_KEY=sk-ant-...  # https://console.anthropic.com ($5 gratis)
OPENAI_API_KEY=sk-...         # https://platform.openai.com ($5 gratis)
OLLAMA_BASE_URL=              # http://localhost:11434 se rodar local
```

## API REST

`platform` e sempre `jkcontrol`.

| Metodo | Rota | Descricao |
|---|---|---|
| GET | `/api/groups?platform=X` | Lista grupos de dispositivos |
| GET | `/api/devices?platform=X&group=Y` | Lista dispositivos |
| GET | `/api/variables?platform=X&device=Y` | Lista variaveis |
| GET | `/api/preview?platform=X&device=Y&variable=Z&start=&end=` | Preview com stats |
| POST | `/relatorio` | PDF/CSV de uma variavel |
| POST | `/relatorio_oee` | PDF de OEE |
| GET | `/api/oee?periodo=7d&maquina=` | OEE (JSON); `periodo=datas` usa `inicio` e `fim` |
| GET | `/api/moldes?periodo=90d&molde=&maquina=` | Ciclo projetado x real por molde e injetora (JSON) |
| POST | `/relatorio_moldes` | O mesmo em PDF ou CSV (`formato`) |
| GET | `/api/ai/providers` | LLM providers configurados |
| POST | `/api/ai/chat` | Chat com IA (SSE streaming) |

## Origem dos dados

| Plataforma | Auth | Listagem | Historico |
|---|---|---|---|
| **JKControl (NEXUS CORE)**, em jkcontrol.online ou instalada na fabrica | `Authorization: Bearer ag_...` | `/api/devices` retorna array, vars embutidas; `/api/devices/data`, so a ultima leitura | `/api/devices/<d>/variables/<v>/data` |

Codigo do cliente em `app/clients/nexus.py`.

## Stack

- **Backend:** Python 3.12 + FastAPI 0.115 + httpx + reportlab + pydantic-settings
- **Frontend:** Jinja2 + JS vanilla (sem build), marked.js pra markdown da IA
- **IA:** Anthropic SDK 0.39 / OpenAI SDK 1.54 / Google GenAI / Ollama via REST
- **Banco:** SQLite (apenas para historico de IA)
- **Empacotamento:** Docker multi-stage (~76MB final)

## Licenca

Proprietary. Contato: jefferson.piccirillo@jkcontrol.com.br
