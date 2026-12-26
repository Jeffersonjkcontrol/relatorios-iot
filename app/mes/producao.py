"""Leituras para os painéis: estado das máquinas, produção, paradas e OEE.

Tudo sai do banco local (mes.db) — abrir o painel não gera nenhuma chamada à
plataforma IoT, então dez telas abertas custam o mesmo que uma.

OEE = Disponibilidade × Performance × Qualidade, por máquina e período:
- tempo planejado = janela − paradas de classe 'planejada' (refeição, sem programação);
  a janela da máquina começa quando o MES passa a ter dados dela (`_conhecida_desde`)
- Disponibilidade  = (planejado − paradas não planejadas e de setup) / planejado
- Performance      = tempo ideal do que foi feito / tempo produzindo
                     (tempo ideal no ritmo nominal — `ritmo.py`: peças ÷ cavidades
                     × ciclo padrão; na extrusora, kg ÷ vazão nominal do produto)
- Qualidade        = (quantidade − refugo) / quantidade
O ciclo padrão vem da OP ou do molde; sem cadastro, usa-se como referência o
ciclo que a própria máquina sustentou no período (percentil 20) e o resultado
sai marcado como estimado. Na extrusora sem vazão nominal, a referência é o kg/h
que ela sustentou (percentil 80 dos minutos produzindo), também estimado.

Peças e kg nunca se somam: cada total sai por unidade (`pecas`, `kg` e a lista
`totais` para mostrar "12.340 pç · 3.420,5 kg"). A unidade é a do produto da OP;
produção sem OP conta peça — menos na extrusora, que é sempre kg.
"""
from __future__ import annotations

from app.cadastros import motivos_info, resolve_map
from app.mes import cadastros, config, extrusao, tempo, unidades
from app.mes import ritmo as nominal
from app.mes.db import agora_ms, get_conn
from app.mes.unidades import KG, PC

HORA_MS = 3600 * 1000
SEM_MOTIVO = "Sem motivo apontado"
SEM_CRACHA = "Sem crachá"
_TIPO = unidades.sql_tipo("pr", ordem="o", contagem="k")       # PC/KG da contagem (extrusora: kg)
_TIPO_REFUGO = unidades.sql_tipo("pr", ordem="o", maquina="q")   # PC/KG do refugo
_COM_PRODUTO = "LEFT JOIN ordens o ON o.id = k.ordem_id LEFT JOIN produtos pr ON pr.id = o.produto_id"


# -------------------------------------------------------------------- período
def resolver_periodo(nome: str = "hoje", inicio: str = "", fim: str = "") -> dict:
    """Converte 'hoje' | 'ontem' | 'turno' | '7d' | '30d' | '90d' | '365d' | datas em janela [ini, fim)."""
    turnos = cadastros.turnos_ativos()
    agora = agora_ms()
    hoje = tempo.dia_fabril(agora, turnos)
    if inicio:
        ini = tempo.parse_local(inicio)
        fim_ms = tempo.parse_local(fim) if fim else agora
        rotulo = f"{tempo.fmt(ini)} a {tempo.fmt(fim_ms)}"
    elif nome == "ontem":
        ini, fim_ms = tempo.janela_dia(tempo.somar_dias(hoje, -1), turnos)
        rotulo = "Ontem"
    elif nome == "turno":
        dia, turno = tempo.classificar(agora, turnos)
        if turno:
            ini, fim_ms = tempo.janela_turno(dia, turno)
            rotulo = f"Turno atual ({turno.nome})"
        else:
            ini, fim_ms = tempo.janela_dia(hoje, turnos)
            rotulo = "Hoje (fora de turno)"
    elif nome in ("7d", "30d", "90d", "365d"):
        dias = int(nome[:-1])
        ini = tempo.janela_dia(tempo.somar_dias(hoje, -(dias - 1)), turnos)[0]
        fim_ms = tempo.janela_dia(hoje, turnos)[1]
        rotulo = "Últimos 12 meses" if dias == 365 else f"Últimos {dias} dias"
    else:
        ini, fim_ms = tempo.janela_dia(hoje, turnos)
        rotulo = "Hoje"
    return {"ini_ms": ini, "fim_ms": fim_ms, "ate_ms": min(fim_ms, agora), "rotulo": rotulo, "nome": nome}


# ------------------------------------------------------------------- legenda
def _legenda() -> dict[str, dict]:
    return motivos_info()


def descrever_motivo(codigo: str | None, legenda: dict[str, dict]) -> dict:
    if codigo is None:
        return {"codigo": None, "nome": SEM_MOTIVO, "categoria": "", "classe": "parada", "cor": "#94a3b8",
                "cadastrado": True}
    info = legenda.get(codigo)
    if info:
        return {"codigo": codigo, "nome": info["nome"], "categoria": info["categoria"], "classe": info["classe"],
                "cor": info["cor"], "cadastrado": True}
    return {"codigo": codigo, "nome": f"Código {codigo} (sem nome)", "categoria": "", "classe": "parada",
            "cor": "#ef4444", "cadastrado": False}


# --------------------------------------------------------- estado das máquinas
def estado_maquinas() -> list[dict]:
    """Um retrato de cada máquina ativa: status, OP, operador, molde, último ciclo, peças do dia."""
    agora = agora_ms()
    turnos = cadastros.turnos_ativos()
    ini_dia, _ = tempo.janela_dia(tempo.dia_fabril(agora, turnos), turnos)
    ocioso_ms = max(1, config.get_int("ocioso_min", 3)) * 60 * 1000
    legenda = _legenda()
    nomes_func = resolve_map("funcionario")
    out = []
    with get_conn() as c:
        maquinas = c.execute("SELECT * FROM maquinas WHERE ativo = 1 ORDER BY nome COLLATE NOCASE").fetchall()
        # Máquina por máquina, pelo índice (o CROSS JOIN fixa essa ordem no SQLite). Com GROUP BY
        # ele lia todos os ciclos já gravados
        ultimos = {r["maquina_id"]: r for r in c.execute(
            "SELECT x.maquina_id, x.ts_ms, x.duracao_ms, d.codigo AS molde_codigo, d.descricao AS molde_descricao "
            "FROM maquinas m CROSS JOIN ciclos x ON x.maquina_id = m.id "
            "AND x.ts_ms = (SELECT MAX(ts_ms) FROM ciclos WHERE maquina_id = m.id) "
            "LEFT JOIN moldes d ON d.id = x.molde_id WHERE m.ativo = 1")}
        paradas = {r["maquina_id"]: r for r in c.execute("SELECT * FROM paradas WHERE fim_ms IS NULL")}
        dia: dict[int, dict[str, float]] = {}
        for r in c.execute(f"SELECT k.maquina_id, {_TIPO} AS un, SUM(k.pecas) FROM contagens k {_COM_PRODUTO} "
                           f"WHERE k.ref_ms >= ? GROUP BY k.maquina_id, un", (ini_dia,)):
            dia.setdefault(r[0], {})[r[1]] = r[2]
        # A OP pode ter rodado em mais de uma máquina: a produção dela é uma, e a de cada máquina, outra
        # (o + faz a busca ser pela OP, que tem poucas linhas, e não pelo histórico da máquina)
        ops = {r["maquina_id"]: r for r in c.execute("""
            SELECT e.maquina_id, e.inicio_ms, o.id, o.numero, o.quantidade, o.qtd_produzida, o.qtd_refugo,
                   o.ciclo_padrao_s, p.codigo AS produto_codigo, p.descricao AS produto_descricao,
                   p.unidade AS produto_unidade, o.unidade AS unidade_op,
                   COALESCE((SELECT SUM(l.pecas) FROM lotes l
                              WHERE l.ordem_id = o.id AND +l.maquina_id = e.maquina_id), 0) AS feitas_aqui,
                   COALESCE((SELECT SUM(r.quantidade) FROM refugos r
                              WHERE r.ordem_id = o.id AND +r.maquina_id = e.maquina_id), 0) AS refugo_aqui
            FROM ordem_execucoes e JOIN ordens o ON o.id = e.ordem_id
            LEFT JOIN produtos p ON p.id = o.produto_id WHERE e.fim_ms IS NULL""")}
        operadores = {r["maquina_id"]: r for r in c.execute(
            "SELECT s.maquina_id, s.codigo, s.ts_ms FROM sinais s JOIN "
            "(SELECT maquina_id, MAX(ts_ms) AS t FROM sinais WHERE variavel = 'funcionario' AND ts_ms >= ? "
            " GROUP BY maquina_id) u ON u.maquina_id = s.maquina_id AND u.t = s.ts_ms "
            "WHERE s.variavel = 'funcionario'", (agora - 24 * HORA_MS,))}
        extrusoras = extrusao.situacao(c, maquinas, agora)
        if extrusoras:                             # extrusora: kg no turno atual (cartão e TV)
            dia_t, turno = tempo.classificar(agora, turnos)
            ini_turno = tempo.janela_turno(dia_t, turno)[0] if turno else ini_dia
            kg_turno = {r[0]: r[1] for r in c.execute(
                "SELECT maquina_id, SUM(pecas) FROM contagens WHERE ref_ms >= ? AND rotacoes IS NOT NULL "
                "GROUP BY maquina_id", (ini_turno,))}
            for mid, ex in extrusoras.items():
                ex["kg_turno"] = round(kg_turno.get(mid) or 0, 3)
                ex["turno"] = turno.nome if turno else None
    for m in maquinas:
        mid = m["id"]
        ult, par, op = ultimos.get(mid), paradas.get(mid), ops.get(mid)
        ext = extrusoras.get(mid)
        if par:
            status = "parada"
        elif ext is not None:
            # extrusora: pela última rpm (abaixo da mínima, sem parada confirmada ainda = ociosa)
            status = ("produzindo" if ext["acima_minima"] else "ociosa") if ext["recente"] else "sem_dados"
        elif ult and agora - ult["ts_ms"] <= ocioso_ms:
            status = "produzindo"
        elif ult:
            status = "ociosa"
        else:
            status = "sem_dados"
        item = {
            "id": mid, "codigo": m["codigo"], "nome": m["nome"], "status": status,
            "tipo": m["tipo"], "extrusora": ext,
            "ultimo_ciclo_ms": ult["ts_ms"] if ult else None,
            "ciclo_s": round(ult["duracao_ms"] / 1000, 2) if ult else None,
            "pecas_dia": dia.get(mid, {}).get(PC, 0) or 0,
            "kg_dia": unidades.arredondar(dia.get(mid, {}).get(KG, 0) or 0, KG),
            "producao_dia": unidades.totais(dia.get(mid, {})),
            "operador": None, "parada": None, "op": None, "molde": None,
        }
        cracha = operadores.get(mid)
        if cracha and cracha["codigo"]:
            item["operador"] = {"codigo": cracha["codigo"], "nome": nomes_func.get(cracha["codigo"]),
                                "desde_ms": cracha["ts_ms"]}
        if ult and ult["molde_codigo"]:
            item["molde"] = {"codigo": ult["molde_codigo"], "descricao": ult["molde_descricao"]}
        if par:
            item["parada"] = {"id": par["id"], "inicio_ms": par["inicio_ms"],
                              "duracao_s": round((agora - par["inicio_ms"]) / 1000),
                              **descrever_motivo(par["motivo_codigo"], legenda)}
        if op:
            un = unidades.da_linha(op["produto_unidade"], op["unidade_op"])
            boas = unidades.arredondar(max(0, op["qtd_produzida"] - op["qtd_refugo"]), un)
            daqui = unidades.arredondar(max(0, op["feitas_aqui"] - op["refugo_aqui"]), un)
            if abs(daqui - boas) < 0.01:                   # em kg, a mesma soma pode arredondar para lados opostos
                daqui = boas
            pct, atingida = unidades.progresso(boas, op["quantidade"])
            item["op"] = {
                "id": op["id"], "numero": op["numero"], "inicio_ms": op["inicio_ms"],
                "produto": op["produto_descricao"] or op["produto_codigo"],
                "quantidade": op["quantidade"], "boas": boas, "unidade": un, "sigla": unidades.sigla(un),
                "pct": pct, "atingida": atingida,          # as boas chegaram à quantidade planejada
                "ciclo_padrao_s": op["ciclo_padrao_s"],
                # `boas`, `pct` e `atingida` são da OP inteira; aqui, o que esta máquina fez dela
                "aqui": {"boas": daqui, "refugo": unidades.arredondar(op["refugo_aqui"], un)},
            }
        out.append(item)
    return out


# ------------------------------------------------------------------ produção
def producao_por_hora(ini_ms: int, fim_ms: int, maquina_id: int | None = None) -> list[dict]:
    """Produção por hora cheia (no fuso da fábrica), incluindo as horas sem produção:
    `pecas` e `kg` separados."""
    filtro, args = "", [ini_ms, fim_ms]
    if maquina_id:
        filtro = " AND k.maquina_id = ?"
        args.append(maquina_id)
    with get_conn() as c:
        linhas = c.execute(
            f"SELECT k.ref_ms, k.pecas, {_TIPO} AS un FROM contagens k {_COM_PRODUTO} "
            f"WHERE k.ref_ms >= ? AND k.ref_ms < ? AND k.pecas > 0{filtro}", args).fetchall()
    baldes: dict[int, int] = {}
    baldes_kg: dict[int, float] = {}
    for r in linhas:
        dt = tempo.ms_para_dt(r["ref_ms"]).replace(minute=0, second=0, microsecond=0)
        chave = tempo.dt_para_ms(dt)
        destino = baldes_kg if r["un"] == KG else baldes
        destino[chave] = destino.get(chave, 0) + r["pecas"]
    out = []
    hora = tempo.dt_para_ms(tempo.ms_para_dt(ini_ms).replace(minute=0, second=0, microsecond=0))
    limite = min(fim_ms, agora_ms())
    while hora < limite:
        out.append({"hora_ms": hora, "rotulo": tempo.fmt(hora, "%H:%M"), "pecas": baldes.get(hora, 0),
                    "kg": unidades.arredondar(baldes_kg.get(hora, 0), KG)})
        hora += HORA_MS
    return out


def producao_por_maquina(ini_ms: int, fim_ms: int) -> list[dict]:
    with get_conn() as c:
        return [dict(r) for r in c.execute("""
            SELECT q.id, q.codigo, q.nome,
                   COALESCE(SUM(CASE WHEN {_TIPO} = 'PC' THEN k.pecas END), 0) AS pecas,
                   ROUND(COALESCE(SUM(CASE WHEN {_TIPO} = 'KG' THEN k.pecas END), 0), 3) AS kg,
                   (SELECT COUNT(*) FROM ciclos x WHERE x.maquina_id = q.id AND x.ts_ms >= ? AND x.ts_ms < ?) AS leituras,
                   (SELECT ROUND(AVG(x.duracao_ms) / 1000.0, 2) FROM ciclos x
                     WHERE x.maquina_id = q.id AND x.ts_ms >= ? AND x.ts_ms < ?) AS ciclo_medio_s
            FROM maquinas q LEFT JOIN contagens k ON k.maquina_id = q.id AND k.ref_ms >= ? AND k.ref_ms < ?
            {_COM_PRODUTO}
            WHERE q.ativo = 1 GROUP BY q.id ORDER BY pecas DESC, kg DESC, q.nome""".format(
            _TIPO=_TIPO, _COM_PRODUTO=_COM_PRODUTO),
            (ini_ms, fim_ms, ini_ms, fim_ms, ini_ms, fim_ms))]


# -------------------------------------------------------------------- paradas
def _paradas_no_periodo(c, ini_ms: int, ate_ms: int, maquina_id: int | None = None):
    filtro, args = "", [ate_ms, ate_ms, ini_ms]
    if maquina_id:
        filtro = " AND p.maquina_id = ?"
        args.append(maquina_id)
    return c.execute(f"""
        SELECT p.*, q.codigo AS maquina_codigo, q.nome AS maquina_nome, o.numero AS ordem_numero
        FROM paradas p JOIN maquinas q ON q.id = p.maquina_id LEFT JOIN ordens o ON o.id = p.ordem_id
        WHERE q.ativo = 1 AND p.inicio_ms < ? AND COALESCE(p.fim_ms, ?) > ?{filtro}
        ORDER BY p.inicio_ms DESC""", args).fetchall()


def paradas(ini_ms: int, fim_ms: int, maquina_id: int | None = None, limite: int = 500) -> dict:
    """As paradas do período no MES (ver `somar_paradas`)."""
    ate = min(fim_ms, agora_ms())
    with get_conn() as c:
        linhas = _paradas_no_periodo(c, ini_ms, ate, maquina_id)
    return somar_paradas(linhas, ini_ms, ate, limite)


def somar_paradas(linhas, ini_ms: int, ate_ms: int, limite: int = 500) -> dict:
    """Eventos (duração recortada na janela) + totais por motivo, por máquina e por funcionário.

    `linhas`: as da tabela `paradas`, ou as reconstruídas da plataforma com os mesmos campos (app/paradas.py)."""
    legenda = _legenda()
    nomes_func = resolve_map("funcionario")
    eventos, por_motivo, por_classe, por_maquina, por_funcionario = [], {}, {}, {}, {}
    total_s, abertas = 0.0, 0
    for p in linhas:
        fim = p["fim_ms"] if p["fim_ms"] is not None else ate_ms
        dur = max(0, min(fim, ate_ms) - max(p["inicio_ms"], ini_ms)) / 1000
        desc = descrever_motivo(p["motivo_codigo"], legenda)
        if desc["classe"] == "producao":
            continue
        total_s += dur
        abertas += p["fim_ms"] is None
        por_classe[desc["classe"]] = por_classe.get(desc["classe"], 0) + dur
        cod = p["funcionario_codigo"]
        nome = nomes_func.get(cod)
        motivo = por_motivo.setdefault(desc["codigo"] or "", {**desc, "ocorrencias": 0, "tempo_s": 0.0})
        maquina = por_maquina.setdefault(p["maquina_id"], {
            "maquina": p["maquina_nome"], "ocorrencias": 0, "tempo_s": 0.0, "maior_s": 0.0})
        pessoa = por_funcionario.setdefault(cod or "", {
            "codigo": cod, "nome": nome or (f"Código {cod} (sem nome)" if cod else SEM_CRACHA),
            "cadastrado": bool(nome or not cod), "ocorrencias": 0, "tempo_s": 0.0})
        for ag in (motivo, maquina, pessoa):
            ag["ocorrencias"] += 1
            ag["tempo_s"] += dur
        maquina["maior_s"] = max(maquina["maior_s"], dur)
        if len(eventos) < limite:
            eventos.append({
                "id": p["id"], "maquina_id": p["maquina_id"], "maquina": p["maquina_nome"],
                "inicio_ms": p["inicio_ms"], "fim_ms": p["fim_ms"], "duracao_s": round(dur),
                "em_andamento": p["fim_ms"] is None, "motivo": desc,
                "motivo_origem": p["motivo_origem"], "ordem": p["ordem_numero"],
                "funcionario": nome or cod,
            })
    pareto = sorted(por_motivo.values(), key=lambda m: -m["tempo_s"])
    for m in pareto:
        m["pct"] = round(m["tempo_s"] / total_s * 100, 1) if total_s else 0
        m["tempo_s"] = round(m["tempo_s"])
    for ag in (*por_maquina.values(), *por_funcionario.values()):
        ag["tempo_s"] = round(ag["tempo_s"])
    for m in por_maquina.values():
        m["maior_s"] = round(m["maior_s"])
    com_motivo = sum(m["ocorrencias"] for m in pareto if m["codigo"])
    n = sum(m["ocorrencias"] for m in pareto)
    return {
        "total": n, "tempo_s": round(total_s), "pct_apontadas": round(com_motivo / n * 100, 1) if n else None,
        "em_andamento": abertas, "por_classe": {k: round(v) for k, v in por_classe.items()}, "pareto": pareto,
        "por_maquina": sorted(por_maquina.values(), key=lambda m: -m["tempo_s"]),
        "por_funcionario": sorted(por_funcionario.values(), key=lambda f: -f["ocorrencias"]), "eventos": eventos,
    }


def codigos_vistos(papel: str = "motivo", dias: int = 90) -> list[dict]:
    """Códigos de cartão que as máquinas publicaram, com quantas vezes — base
    para preencher a legenda sem precisar adivinhar o que existe."""
    with get_conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT codigo, COUNT(*) AS vezes, MAX(ts_ms) AS ultima_ms FROM sinais "
            "WHERE variavel = ? AND codigo IS NOT NULL AND ts_ms >= ? GROUP BY codigo ORDER BY vezes DESC",
            (papel, agora_ms() - dias * 86400 * 1000))]


# ------------------------------------------------------------------------ OEE
def _percentil(valores: list[int], p: float) -> float | None:
    if len(valores) < 20:
        return None
    valores = sorted(valores)
    return valores[int(len(valores) * p)]


def _conhecida_desde(c, maquina_id: int) -> int | None:
    """Desde quando o MES sabe da máquina; None = nenhum dado. É o primeiro sinal de parada (a última leitura de
    antes do histórico já diz se ela rodava), a primeira parada ou o começo da primeira contagem com peças."""
    return c.execute("""
        SELECT MIN(ms) FROM (
            SELECT MIN(ts_ms) AS ms FROM sinais WHERE maquina_id = :m AND variavel = 'parada'
            UNION ALL SELECT MIN(inicio_ms) FROM paradas WHERE maquina_id = :m
            UNION ALL SELECT 2 * ref_ms - ts_ms FROM (SELECT ref_ms, ts_ms FROM contagens
                WHERE maquina_id = :m AND pecas > 0 ORDER BY ts_ms LIMIT 1))""", {"m": maquina_id}).fetchone()[0]


def oee(ini_ms: int, fim_ms: int, maquina_id: int | None = None) -> dict:
    """OEE por máquina e consolidado. Máquina sem produção no período fica fora
    do consolidado (não estava programada)."""
    ate = min(fim_ms, agora_ms())
    legenda = _legenda()
    filtro = " AND q.id = ?" if maquina_id else ""
    args_m = [maquina_id] if maquina_id else []
    with get_conn() as c:
        maquinas = c.execute(f"SELECT q.* FROM maquinas q WHERE q.ativo = 1{filtro} ORDER BY q.nome", args_m).fetchall()
        prod = c.execute(f"""
            SELECT k.maquina_id, k.ordem_id, SUM(k.pecas) AS pecas, {_TIPO} AS unidade, o.produto_id,
                   {nominal.SQL_CAVIDADES} AS cav,
                   COALESCE(o.ciclo_padrao_s, m.ciclo_padrao_s, pr.ciclo_padrao_s) AS ciclo_s
            FROM contagens k JOIN maquinas q ON q.id = k.maquina_id
            LEFT JOIN ordens o ON o.id = k.ordem_id
            LEFT JOIN produtos pr ON pr.id = o.produto_id
            LEFT JOIN moldes m ON m.id = COALESCE(o.molde_id, k.molde_id)
            WHERE q.ativo = 1 AND k.ref_ms >= ? AND k.ref_ms < ? AND k.pecas > 0{filtro}
            GROUP BY k.maquina_id, k.ordem_id, cav, ciclo_s""", (ini_ms, ate, *args_m)).fetchall()
        refugo: dict[str, dict[int, float]] = {PC: {}, KG: {}}
        for r in c.execute(
                f"SELECT r.maquina_id, {_TIPO_REFUGO} AS un, SUM(r.quantidade) FROM refugos r "
                f"JOIN maquinas q ON q.id = r.maquina_id "
                f"LEFT JOIN ordens o ON o.id = r.ordem_id LEFT JOIN produtos pr ON pr.id = o.produto_id "
                f"WHERE r.ts_ms >= ? AND r.ts_ms < ? GROUP BY r.maquina_id, un", (ini_ms, ate)):
            refugo[r[1]][r[0]] = r[2]
        # sem ciclo padrão no cadastro, a referência é o ciclo que a própria máquina sustentou
        refs = {mid: _percentil([r[0] for r in c.execute(
                    "SELECT duracao_ms FROM ciclos WHERE maquina_id = ? AND ts_ms >= ? AND ts_ms < ?", (mid, ini_ms, ate))], 0.2)
                for mid in {g["maquina_id"] for g in prod if g["unidade"] == PC and not g["ciclo_s"]}}
        # extrusora: vazão nominal de cada OP; sem ela, o kg/h que a extrusora sustentou
        vazoes: dict[tuple[int, int | None], float | None] = {}
        ref_kg_h: dict[int, float | None] = {}
        for m in maquinas:
            if extrusao.eh_extrusora(m):
                for g in prod:
                    if g["maquina_id"] == m["id"] and g["unidade"] == KG:
                        vazoes[(m["id"], g["produto_id"])] = extrusao.vazao_nominal(c, m["id"], g["produto_id"])
                if None in [v for (mid_, _), v in vazoes.items() if mid_ == m["id"]]:
                    ref_kg_h[m["id"]] = extrusao.kg_h_referencia(c, m["id"], ini_ms, ate)
        linhas = _paradas_no_periodo(c, ini_ms, ate, maquina_id)
        desde = {m["id"]: _conhecida_desde(c, m["id"]) for m in maquinas}
    parado: dict[int, dict[str, float]] = {}
    for p in linhas:
        fim = p["fim_ms"] if p["fim_ms"] is not None else ate
        dur = max(0, min(fim, ate) - max(p["inicio_ms"], ini_ms)) / 1000
        classe = descrever_motivo(p["motivo_codigo"], legenda)["classe"]
        if classe != "producao":
            d = parado.setdefault(p["maquina_id"], {})
            d[classe] = d.get(classe, 0) + dur

    out, soma = [], {"planejado": 0.0, "produzindo": 0.0, "ideal": 0.0, "ideal_sem_limite": 0.0, "pecas": 0,
                     "refugo": 0, "produzindo_com_ritmo": 0.0, "setup": 0.0, "planejada": 0.0}
    soma_kg = {"kg": 0.0, "refugo": 0.0, "produzindo": 0.0}   # máquinas que produziram só kg
    for m in maquinas:
        mid = m["id"]
        grupos = [g for g in prod if g["maquina_id"] == mid]
        pecas = sum(g["pecas"] for g in grupos if g["unidade"] == PC)
        kg = unidades.arredondar(sum(g["pecas"] for g in grupos if g["unidade"] == KG), KG)
        # a qualidade sai na unidade da máquina; com peças e kg no mesmo período, pelas peças
        unidade = KG if kg and not pecas else PC
        qtd = kg if unidade == KG else pecas
        par = parado.get(mid, {})
        inicio = max(ini_ms, desde[mid]) if desde[mid] is not None else ate
        planejado = max(0.0, (ate - inicio) / 1000 - par.get("planejada", 0))
        indisponivel = min(planejado, par.get("parada", 0) + par.get("setup", 0))
        produzindo = planejado - indisponivel
        ref = refs.get(mid)
        ideal, estimado, sem_ritmo, vazao_estimada = 0.0, False, False, False
        for g in grupos:
            if g["unidade"] == KG:
                vazao_h = vazoes.get((mid, g["produto_id"]))
                if vazao_h is None and ref_kg_h.get(mid):
                    vazao_h, vazao_estimada = ref_kg_h[mid], True
                t = nominal.tempo_ideal_s(g["pecas"], None, None, KG, vazao_h)
                if t is None:
                    sem_ritmo = True
                else:
                    ideal += t
                continue
            ciclo_s = g["ciclo_s"]
            if not ciclo_s:
                ciclo_s, estimado = (ref / 1000 if ref else None), True
            if ciclo_s:
                ideal += nominal.tempo_ideal_s(g["pecas"], ciclo_s, g["cav"])
        ref_q = min(refugo[unidade].get(mid, 0) or 0, qtd)
        if unidade == KG:
            ref_q = unidades.arredondar(ref_q, KG)
        disp = produzindo / planejado if planejado else None
        perf = min(1.0, ideal / produzindo) if produzindo and ideal else None
        qual = (qtd - ref_q) / qtd if qtd else None
        valor = disp * perf * qual if None not in (disp, perf, qual) else None
        item = {
            "id": mid, "codigo": m["codigo"], "nome": m["nome"], "pecas": pecas, "refugo": ref_q,
            "kg": kg, "unidade": unidade, "sigla": unidades.sigla(unidade), "quantidade": qtd,
            "totais": unidades.totais({PC: pecas, KG: kg}),
            "planejado_s": round(planejado), "parado_s": round(indisponivel),
            "setup_s": round(par.get("setup", 0)), "planejada_s": round(par.get("planejada", 0)),
            "produzindo_s": round(produzindo), "ideal_s": round(ideal),
            "desde_ms": desde[mid] if (desde[mid] or 0) > ini_ms else None,    # o MES só sabe dela a partir daqui
            "disponibilidade": disp, "performance": perf, "qualidade": qual, "oee": valor,
            "ciclo_estimado": estimado and pecas > 0, "sem_ritmo_nominal": sem_ritmo and not ideal,
            "vazao_estimada": vazao_estimada and kg > 0, "tipo": m["tipo"],
        }
        out.append(item)
        if pecas > 0 or kg > 0:
            soma["planejado"] += planejado
            soma["produzindo"] += produzindo
            soma["ideal"] += min(ideal, produzindo)         # a performance de cada máquina para em 100%
            soma["ideal_sem_limite"] += ideal
            soma["setup"] += min(indisponivel, par.get("setup", 0))
            soma["planejada"] += par.get("planejada", 0)
            if ideal:                           # sem ritmo de referência a performance é desconhecida, não 0%
                soma["produzindo_com_ritmo"] += produzindo
        if unidade == PC and pecas > 0:
            soma["pecas"] += pecas
            soma["refugo"] += ref_q
        elif unidade == KG:
            soma_kg["kg"] += kg
            soma_kg["refugo"] += ref_q
            soma_kg["produzindo"] += produzindo
    d = soma["produzindo"] / soma["planejado"] if soma["planejado"] else None
    p = soma["ideal"] / soma["produzindo_com_ritmo"] if soma["produzindo_com_ritmo"] and soma["ideal"] else None
    q = (soma["pecas"] - soma["refugo"]) / soma["pecas"] if soma["pecas"] else None
    if soma_kg["kg"]:
        # peças e kg não se somam: a qualidade de cada unidade pesa pelo tempo produzindo das suas máquinas
        q_kg = (soma_kg["kg"] - soma_kg["refugo"]) / soma_kg["kg"]
        w_kg = soma_kg["produzindo"]
        w_pc = soma["produzindo"] - w_kg
        if q is None:
            q = q_kg
        elif w_pc + w_kg > 0:
            q = (q * w_pc + q_kg * w_kg) / (w_pc + w_kg)
    kg_total = unidades.arredondar(sum(i["kg"] for i in out), KG)
    return {
        "geral": {"disponibilidade": d, "performance": p, "qualidade": q,
                  "oee": d * p * q if None not in (d, p, q) else None,
                  "pecas": soma["pecas"], "refugo": soma["refugo"],
                  "kg": kg_total, "refugo_kg": unidades.arredondar(soma_kg["refugo"], KG),
                  "totais": unidades.totais({PC: sum(i["pecas"] for i in out), KG: kg_total}),
                  "maquinas_com_producao": sum(1 for i in out if i["pecas"] > 0 or i["kg"] > 0),
                  "planejado_s": round(soma["planejado"]), "produzindo_s": round(soma["produzindo"]),
                  "parado_s": round(soma["planejado"] - soma["produzindo"]), "setup_s": round(soma["setup"]),
                  "planejada_s": round(soma["planejada"]), "ideal_s": round(soma["ideal"]),
                  "ideal_sem_limite_s": round(soma["ideal_sem_limite"]),
                  # só as máquinas com ritmo de referência: a base da performance
                  "produzindo_com_ritmo_s": round(soma["produzindo_com_ritmo"])},
        "maquinas": sorted(out, key=lambda i: (i["oee"] is None, -(i["oee"] or 0))),
    }


# ---------------------------------------------------------- saúde da contagem
RESET = {1: "energia ligada", 3: "reinício por software", 4: "falha de software", 5: "watchdog",
         6: "watchdog", 7: "watchdog", 9: "queda de tensão"}


def saude_contagem(ini_ms: int, fim_ms: int) -> dict:
    """A máquina está contando tudo o que produz?

    Compara duas medidas independentes do mesmo dispositivo: as PEÇAS do
    totalizador e as LEITURAS de ciclo. Cada leitura publicada vale N ciclos da
    máquina (2 no firmware atual), e cada ciclo vale `cavidades` peças — então
    peças ÷ (leituras × N × cavidades) deveria dar ~100%. Bem abaixo disso, o
    totalizador está perdendo contagem (reinícios, contagem bloqueada).
    """
    ate = min(fim_ms, agora_ms())
    fator = max(0.1, float(config.get("ciclos_por_publicacao") or 1))
    with get_conn() as c:
        # a extrusora não tem leitura de ciclo nem totalizador de peças: não entra
        maquinas = c.execute("SELECT * FROM maquinas WHERE ativo = 1 AND tipo <> 'extrusora' "
                             "ORDER BY nome COLLATE NOCASE").fetchall()
        pecas = {r[0]: r[1] for r in c.execute(
            "SELECT maquina_id, SUM(pecas) FROM contagens WHERE ref_ms >= ? AND ref_ms < ? GROUP BY maquina_id",
            (ini_ms, ate))}
        leituras = {r[0]: r[1] for r in c.execute(
            "SELECT maquina_id, COUNT(*) FROM ciclos WHERE ts_ms >= ? AND ts_ms < ? GROUP BY maquina_id",
            (ini_ms, ate))}
        cav = {r[0]: r[1] for r in c.execute(
            "SELECT s.maquina_id, s.valor FROM sinais s JOIN (SELECT maquina_id, MAX(ts_ms) AS t FROM sinais "
            "WHERE variavel = 'cavidade' GROUP BY maquina_id) u ON u.maquina_id = s.maquina_id AND u.t = s.ts_ms "
            "WHERE s.variavel = 'cavidade'")}
        reinicios: dict[int, dict[str, int]] = {}
        for r in c.execute("SELECT maquina_id, valor FROM sinais WHERE variavel = 'reinicio' AND ts_ms >= ? "
                           "AND ts_ms < ?", (ini_ms, ate)):
            causa = RESET.get(int(r["valor"] or 0), f"código {int(r['valor'] or 0)}")
            d = reinicios.setdefault(r["maquina_id"], {})
            d[causa] = d.get(causa, 0) + 1
        bloqueios = c.execute(
            "SELECT maquina_id, ts_ms, valor FROM sinais WHERE variavel = 'bloqueio' AND ts_ms < ? "
            "ORDER BY maquina_id, ts_ms", (ate,)).fetchall()
        ciclos_ts: dict[int, list[int]] = {}
        for r in c.execute("SELECT maquina_id, ts_ms FROM ciclos WHERE ts_ms >= ? AND ts_ms < ?", (ini_ms, ate)):
            ciclos_ts.setdefault(r["maquina_id"], []).append(r["ts_ms"])

    # intervalos em que o dispositivo ficou com a contagem bloqueada, recortados no período
    bloqueado: dict[int, list[tuple[int, int]]] = {}
    aberto: dict[int, int] = {}
    for r in bloqueios:
        mid = r["maquina_id"]
        if (r["valor"] or 0) >= 0.5:
            aberto.setdefault(mid, r["ts_ms"])
        elif mid in aberto:
            ini = aberto.pop(mid)
            if r["ts_ms"] > ini_ms:
                bloqueado.setdefault(mid, []).append((max(ini, ini_ms), r["ts_ms"]))
    for mid, ini in aberto.items():
        bloqueado.setdefault(mid, []).append((max(ini, ini_ms), ate))

    out, tot_pecas, tot_esperado = [], 0, 0.0
    for m in maquinas:
        mid = m["id"]
        n = int(round(cav.get(mid) or m["cavidades_padrao"] or 1)) or 1
        intervalos = bloqueado.get(mid, [])
        ts = ciclos_ts.get(mid, [])
        # leituras feitas com a contagem bloqueada não eram para contar: saem do esperado
        sem_contar = sum(1 for t in ts if any(a <= t < b for a, b in intervalos))
        lidas = leituras.get(mid, 0)
        esperado = (lidas - sem_contar) * fator * n
        p = pecas.get(mid, 0) or 0
        razao = p / esperado if esperado >= 50 else None      # pouca produção: não dá para julgar
        if razao is None:
            situacao = "sem_base"
        elif razao >= 0.9:
            situacao = "ok"
        elif razao >= 0.7:
            situacao = "atencao"
        else:
            situacao = "subcontando"
        rei = reinicios.get(mid, {})
        out.append({
            "id": mid, "nome": m["nome"], "pecas": p, "leituras": lidas, "esperado": round(esperado),
            "razao": razao, "situacao": situacao, "cavidades": n,
            "faltando": max(0, round(esperado - p)) if razao is not None else 0,
            "reinicios": sum(rei.values()), "causas": rei,
            "bloqueado_s": round(sum(b - a for a, b in intervalos) / 1000), "ciclos_bloqueados": round(sem_contar * fator),
        })
        if razao is not None:
            tot_pecas += p
            tot_esperado += esperado
    ordem = {"subcontando": 0, "atencao": 1, "ok": 2, "sem_base": 3}
    out.sort(key=lambda i: (ordem[i["situacao"]], i["razao"] if i["razao"] is not None else 9))
    return {
        "fator": fator,
        "geral": {"razao": tot_pecas / tot_esperado if tot_esperado else None,
                  "subcontando": sum(1 for i in out if i["situacao"] == "subcontando"),
                  "atencao": sum(1 for i in out if i["situacao"] == "atencao"),
                  "ok": sum(1 for i in out if i["situacao"] == "ok"),
                  "faltando": sum(i["faltando"] for i in out),
                  "reinicios": sum(i["reinicios"] for i in out),
                  "ciclos_bloqueados": sum(i["ciclos_bloqueados"] for i in out)},
        "maquinas": out,
    }


def resumo(ini_ms: int, fim_ms: int) -> dict:
    """Números do topo do painel."""
    estados = estado_maquinas()
    contagem = {"produzindo": 0, "parada": 0, "ociosa": 0, "sem_dados": 0}
    for e in estados:
        contagem[e["status"]] += 1
    o = oee(ini_ms, fim_ms)
    par = paradas(ini_ms, fim_ms, limite=0)
    with get_conn() as c:
        ops = c.execute("SELECT COUNT(DISTINCT ordem_id) FROM ordem_execucoes WHERE fim_ms IS NULL").fetchone()[0]
        incompletas = c.execute(
            "SELECT COUNT(*) FROM ordens WHERE status = 'em_producao' AND (produto_id IS NULL OR quantidade = 0)"
        ).fetchone()[0]
    return {"maquinas": contagem, "total_maquinas": len(estados), "oee": o["geral"],
            "ops_em_producao": ops, "ops_incompletas": incompletas,
            "paradas": {"total": par["total"], "tempo_s": par["tempo_s"], "pct_apontadas": par["pct_apontadas"]}}
