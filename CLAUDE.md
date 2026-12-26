# relatorios_ubidots

Nexus Industrial: app web local (FastAPI + Python embarcado) com o MES da fabrica, relatorios PDF/CSV, OEE e IA. Os dados vem so do **jkcontrol.online** ou da mesma plataforma instalada na fabrica (`JKCONTROL_BASE_URL`). A Ubidots saiu do projeto em 24/12/2026; o nome da pasta ficou.

## Arquitetura

```
relatorios_ubidots/
├── python_runtime/         # Python 3.12.7 embeddable (auto-contido, NAO mexer)
├── app/
│   ├── main.py             # FastAPI: /, /api/groups, /api/devices, /api/variables, /api/preview, /relatorio
│   ├── mes/                # MES: coletor, ingestao, ordens, paradas, lotes... (ver docs/MES.md)
│   ├── config.py           # Settings via pydantic-settings (.env). _strip_api_suffix aceita URLs com path/query
│   ├── transforms.py       # Mapa (platform, variable) -> {factor, unit, decimals} - PONTO DE EXTENSAO
│   ├── clients/
│   │   ├── __init__.py     # make_client(platform_id) -> PlatformClient (Protocol)
│   │   ├── base.py         # ValuePoint (uma leitura) e datas
│   │   ├── nexus.py        # NexusCoreClient: Bearer ag_..., /api/devices array, variaveis embutidas
│   │   └── mqtt.py         # MQTT minimo, so para os paineis: nome e OP completa (app/mes/cracha.py)
│   ├── reports/
│   │   ├── csv_report.py   # UTF-8 BOM, ; separator, colunas ctx.<chave> separadas + valor_convertido
│   │   └── pdf_report.py   # reportlab, landscape se tem context, formato BR para numeros
│   ├── templates/index.html
│   └── static/style.css
├── output/
├── .env                    # token da plataforma e chaves de IA (NAO commitar)
├── .env.example
├── requirements.txt
└── run.bat                 # duplo-clique sobe servidor em 127.0.0.1:8000
```

## Origem dos dados: JKControl (NEXUS CORE)

- `jkcontrol.online` ou a plataforma local: muda so o endereco (`JKCONTROL_BASE_URL`) e o token
- Auth: header `Authorization: Bearer ag_...`. A chave em uso (`settings.platform()`) e a do `.env` ou a que o gestor trocou na tela, guardada na config do `mes.db` (`CHAVE_TROCADA`, fora de `config.todas()`): vale a mudanca mais recente
- Base REST: `/api` (sem prefixo de versao)
- `GET /api/devices` retorna ARRAY direto com variaveis **embutidas** (`{label, name, variables: [{label, unit, data: [...]}]}`)
- `GET /api/devices/data`: so a ultima leitura de cada variavel de todos os dispositivos (base da coleta do MES e do Ao vivo)
- Historico: `GET /api/devices/:label/variables/:var/data?startDate=&endDate=&limit=` -> array `[{_id, timestamp(ISO), value, context}]`; `limit` ate 5000 (as mais recentes), `withMeta=1` diz se cortou
- `POST /api/devices/:label/tokens` `{name}` cria a credencial MQTT do dispositivo: só com chave de nivel ADMIN do dono dele (o Nexus pede na tela e nao guarda, `app/mes/conta.py`)
- O label do dispositivo leva o prefixo da empresa (`empresa_inj01`)
- Grupos: campo string `group` no proprio device (derivado localmente, sem endpoint dedicado)
- Docs completas: `C:\Users\JKControl\Desktop\PROJETOS IA\projeto Antigravitiy emqx Multitenancy\API_DOCS.md`

## Sistema de transformacoes (app/transforms.py)

Ponto de extensao quando o valor armazenado nao esta na unidade desejada. Mapa `(platform_id, variable_label) -> Transform`:

```python
TRANSFORMS = {
    ("jkcontrol", "ciclo"): Transform(factor=1/1000, unit="s", decimals=3,
                                    description="ciclo gravado em ms, exibir em segundos"),
}
```

Aplicado em preview, CSV (coluna `valor_convertido`) e PDF (cabecalho "Valor (unit)"). Numeros saem em formato BR (`71,296` com virgula decimal).

## Como rodar

1. Duplo-clique em `run.bat` (cria `.env` na 1a vez)
2. Edite `.env` com o token, ou cole a chave na tela (Configuracoes -> Coleta MES)
3. http://127.0.0.1:8000
4. Fluxo: Grupo (opcional) -> Dispositivo -> Variavel -> Datas -> **Visualizar** -> **Baixar PDF/CSV**

## Pontos de atencao

- **Migracoes do mes.db** (`app/mes/schema.py`): nunca editar uma ja publicada, so acrescentar ao fim
- **JKControl /api/analytics/csv/** documentado mas pode retornar 404 no deploy atual - geramos CSV nos mesmo
- **tzdata** eh dependencia obrigatoria no Windows (zoneinfo nao tem dados nativos)
- **Python embarcado** usa `Lib\site-packages` via `python312._pth` (NAO usar venv)
- Para adicionar outra plataforma: novo cliente em `app/clients/`, registrar em `PLATFORMS` e em `make_client()`
