"""Pesagens da extrusora: o k medido na balança, a aplicação do k e o histórico
(docs/PLANO_EXTRUSAO.md, Fase 3).

    k medido = kg pesados × 60 ÷ rotações do intervalo

O operador pesa o que a extrusora fez num intervalo e informa o peso (permissão
Apontar): uma amostra cronometrada — "começar" e "terminar" no tablet, com os
instantes do servidor — ou um rolo/bobina inteiro, com início e fim digitados.
As rotações do intervalo saem das leituras cruas de rpm já gravadas (a mesma conta
do kg, cortada nas bordas do intervalo, sem a grade de 1 minuto) ou, com o
totalizador, das linhas dele, na proporção do tempo que cai dentro do intervalo.
Se a coleta ainda não trouxe o fim do intervalo, a pesagem fica "aguardando a
coleta" e é refeita a cada passada (até 30 min depois do fim; aí fecha com o que
houver, e a cobertura mostra quanto do intervalo tinha leitura).

A pesagem compara o peso com o que o MES estimaria com o k vigente; o supervisor
(permissão Extrusão) aplica o k medido no produto da OP (ou no padrão da
extrusora). Vale dali em diante ou, na OP em andamento, desde o início dela
(decisão 3 do plano: OP encerrada não muda). Cada k que uma vazão teve fica em
`extrusao_k_historico`. Com a mesma receita, o k medido caindo semana a semana
sugere desgaste de rosca ou cilindro, ou tela entupida.
"""
from __future__ import annotations

import sqlite3

from app.mes import cadastros, config, extrusao, tempo
from app.mes.db import agora_ms, get_conn
from app.mes.extrusao import LACUNA_MS, MINUTO_MS

DIA_MS = 86_400_000


def pct_br(v: float, sinal: bool = False) -> str:
    """1 casa com vírgula, como na tela: 16,8 · +5,0."""
    return f"{v:{'+' if sinal else ''}.1f}".replace(".", ",")

AMOSTRA_MIN_MS = 3 * MINUTO_MS        # 1 minuto sofre com o relógio do gateway
INTERVALO_MAX_MS = 24 * 3600 * 1000   # um rolo inteiro cabe com folga
ESPERA_COLETA_MS = 30 * MINUTO_MS     # depois disso a pesagem fecha com o dado que houver
COBERTURA_BOA = 0.95                  # abaixo disso o k medido sai marcado como pouco confiável
KG_MAX = 100_000.0
DIFERENCA_AVISO = 5.0                 # % entre pesado e estimado que sugere aplicar o k medido
TENDENCIA_DIAS = 90                   # janela da tendência do k medido
TENDENCIA_MIN_PESAGENS = 3
TENDENCIA_MIN_DIAS = 7                # desgaste é lento: 3 pesagens no mesmo dia não dizem nada
TENDENCIA_QUEDA = 5.0                 # % de queda do k medido que vira alerta


# ------------------------------------------------------------------ medição
def integrar_intervalo(leituras: list[tuple[int, float]], rpm_min: float, ini_ms: int, fim_ms: int,
                       lacuna_ms: int = LACUNA_MS) -> tuple[float, float, float]:
    """(rotações, segundos com leitura, segundos produzindo) em [ini, fim]: a regra de
    `extrusao.integrar` (trapézio entre leituras a até 90 s, as duas na rotação mínima ou
    acima), cortada nas bordas do intervalo em vez das viradas de minuto."""
    rot = dado = prod = 0.0
    for (ta, va), (tb, vb) in zip(leituras, leituras[1:]):
        dt = tb - ta
        if dt <= 0 or dt > lacuna_ms:
            continue
        a, b = max(ta, ini_ms), min(tb, fim_ms)
        if b <= a:
            continue
        dado += (b - a) / 1000
        if va < rpm_min or vb < rpm_min:
            continue
        v0 = va + (vb - va) * (a - ta) / dt
        v1 = va + (vb - va) * (b - ta) / dt
        rot += (v0 + v1) / 2 * (b - a) / MINUTO_MS
        prod += (b - a) / 1000
    return rot, dado, prod


def medir(c: sqlite3.Connection, maquina, ini_ms: int, fim_ms: int) -> dict:
    """Rotações da fonte do kg em [ini, fim], com a cobertura, o tempo parado e a rpm média."""
    par = extrusao.parametros(maquina)
    mid = maquina["id"]
    leit = extrusao.leituras_efetivas(c, mid, ini_ms - LACUNA_MS, fim_ms + LACUNA_MS, par)
    rot, dado_rpm, prod = integrar_intervalo(leit, par.rpm_min, ini_ms, fim_ms)
    dado = dado_rpm
    if par.fonte == "rotacoes":
        # cada linha do totalizador cobre (leitura anterior, leitura]; entra a parte dentro do intervalo
        rot = dado = 0.0
        for r in c.execute(
                "SELECT ts_ms, segundos, rotacoes FROM contagens WHERE maquina_id = ? AND contador IS NOT NULL "
                "AND segundos > 0 AND ts_ms > ? AND ts_ms <= ? ORDER BY ts_ms", (mid, ini_ms, fim_ms + DIA_MS)):
            a, b = r["ts_ms"] - r["segundos"] * 1000, r["ts_ms"]
            sobre = min(b, fim_ms) - max(a, ini_ms)
            if sobre > 0 and b > a:
                rot += (r["rotacoes"] or 0) * sobre / (b - a)
                dado += sobre / 1000
    total_s = (fim_ms - ini_ms) / 1000
    return {"rotacoes": round(rot, 3),
            "cobertura": round(min(1.0, dado / total_s), 4) if total_s > 0 else 0.0,
            "parado_s": round(max(0.0, dado_rpm - prod), 1),
            "rpm_media": round(rot * 60 / prod, 1) if prod > 0 else None}


def _dados_completos(c: sqlite3.Connection, maquina, fim_ms: int) -> bool:
    """A coleta já trouxe leitura depois do fim do intervalo: a conta não muda mais."""
    if extrusao.parametros(maquina).fonte == "rotacoes":
        sql = "SELECT 1 FROM contagens WHERE maquina_id = ? AND contador IS NOT NULL AND ts_ms >= ? LIMIT 1"
    else:
        sql = "SELECT 1 FROM extrusao_leituras WHERE maquina_id = ? AND rpm IS NOT NULL AND ts_ms >= ? LIMIT 1"
    return c.execute(sql, (maquina["id"], fim_ms)).fetchone() is not None


def _calcular(c: sqlite3.Connection, cal, maquina, agora: int) -> None:
    """(Re)faz as contas de uma pesagem com as leituras gravadas. O k de antes fica o
    da hora em que o operador pesou."""
    med = medir(c, maquina, cal["ini_ms"], cal["fim_ms"])
    pendente = not _dados_completos(c, maquina, cal["fim_ms"]) and agora - cal["fim_ms"] <= ESPERA_COLETA_MS
    rot = med["rotacoes"]
    k_medido = round(cal["kg_pesado"] * 60 / rot, 9) if rot > 0 else None
    kg_estimado = round(cal["k_antes"] * rot / 60, 3) if cal["k_antes"] else None
    c.execute("UPDATE extrusao_calibracoes SET rotacoes = ?, kg_estimado = ?, k_medido = ?, rpm_media = ?, "
              "cobertura = ?, parado_s = ?, pendente = ? WHERE id = ?",
              (rot, kg_estimado, k_medido, med["rpm_media"], med["cobertura"], med["parado_s"], int(pendente),
               cal["id"]))


def atualizar_pendentes(c: sqlite3.Connection, maquina, agora: int) -> int:
    """Refaz as pesagens desta extrusora que esperavam a coleta (chamado a cada passada)."""
    linhas = c.execute("SELECT * FROM extrusao_calibracoes WHERE maquina_id = ? AND pendente = 1",
                       (maquina["id"],)).fetchall()
    for cal in linhas:
        _calcular(c, cal, maquina, agora)
    return len(linhas)


def _atualizar_todas(c: sqlite3.Connection, agora: int) -> None:
    """Com a coleta parada, a pesagem também fecha (pelo tempo de espera) quando alguém olha."""
    for (mid,) in c.execute("SELECT DISTINCT maquina_id FROM extrusao_calibracoes WHERE pendente = 1").fetchall():
        m = c.execute("SELECT * FROM maquinas WHERE id = ?", (mid,)).fetchone()
        if m:
            atualizar_pendentes(c, m, agora)


# ------------------------------------------------------------------ amostra no tablet
def _extrusora(c: sqlite3.Connection, maquina_id) -> sqlite3.Row:
    try:
        mid = int(maquina_id)
    except (TypeError, ValueError):
        raise ValueError("Informe a extrusora.")
    m = c.execute("SELECT * FROM maquinas WHERE id = ?", (mid,)).fetchone()
    if not m:
        raise LookupError("Máquina não encontrada.")
    if not extrusao.eh_extrusora(m):
        raise ValueError(f"A {m['nome']} não é extrusora.")
    return m


def amostras() -> dict[int, dict]:
    with get_conn() as c:
        return {r["maquina_id"]: dict(r) for r in c.execute("SELECT * FROM extrusao_amostras")}


def comecar_amostra(maquina_id: int, usuario: str) -> dict:
    """O servidor marca o início (o relógio do tablet não importa)."""
    agora = agora_ms()
    with get_conn() as c:
        m = _extrusora(c, maquina_id)
        a = c.execute("SELECT * FROM extrusao_amostras WHERE maquina_id = ?", (m["id"],)).fetchone()
        if a:
            quem = a["usuario"] or "sem usuário"
            raise ValueError(f"A {m['nome']} já tem uma amostra correndo desde {tempo.fmt(a['ini_ms'], '%H:%M')} "
                             f"({quem}): termine ou cancele." if a["fim_ms"] is None else
                             f"A {m['nome']} tem uma amostra terminada esperando o peso ({quem}): informe o peso "
                             f"ou cancele.")
        c.execute("INSERT INTO extrusao_amostras (maquina_id, ini_ms, usuario, criado_ms) VALUES (?, ?, ?, ?)",
                  (m["id"], agora, usuario, agora))
    return {"maquina_id": m["id"], "ini_ms": agora, "fim_ms": None, "usuario": usuario}


def terminar_amostra(maquina_id: int) -> dict:
    agora = agora_ms()
    with get_conn() as c:
        m = _extrusora(c, maquina_id)
        a = c.execute("SELECT * FROM extrusao_amostras WHERE maquina_id = ?", (m["id"],)).fetchone()
        if not a:
            raise ValueError(f"Não há amostra correndo na {m['nome']}.")
        if a["fim_ms"] is not None:
            raise ValueError("A amostra já foi terminada: informe o peso.")
        if agora - a["ini_ms"] < AMOSTRA_MIN_MS:
            raise ValueError(f"A amostra tem {round((agora - a['ini_ms']) / 1000)} s: espere completar 3 minutos "
                             "(menos que isso sofre com o relógio).")
        c.execute("UPDATE extrusao_amostras SET fim_ms = ? WHERE maquina_id = ?", (agora, m["id"]))
    return {"maquina_id": m["id"], "ini_ms": a["ini_ms"], "fim_ms": agora, "usuario": a["usuario"]}


def cancelar_amostra(maquina_id: int) -> None:
    with get_conn() as c:
        if not c.execute("DELETE FROM extrusao_amostras WHERE maquina_id = ?", (int(maquina_id),)).rowcount:
            raise LookupError("Não há amostra nesta extrusora.")


# ------------------------------------------------------------------ pesagem
def _instante(valor, campo: str) -> int:
    if valor in (None, ""):
        raise ValueError(f"{campo}: obrigatório.")
    if isinstance(valor, (int, float)) or str(valor).strip().isdigit():
        return int(valor)
    try:
        return tempo.parse_local(str(valor).strip())
    except ValueError:
        raise ValueError(f"{campo}: data/hora inválida.")


def _ordem_do_intervalo(c: sqlite3.Connection, m, ini_ms: int, fim_ms: int, ordem_id) -> tuple[int | None, int | None]:
    """A OP da pesagem: a informada ou a que ficou mais tempo na extrusora no intervalo.
    Intervalo com OPs de produtos diferentes não serve para calibrar."""
    execs = c.execute(
        "SELECT e.ordem_id, o.numero, o.produto_id, MIN(COALESCE(e.fim_ms, ?), ?) - MAX(e.inicio_ms, ?) AS dentro "
        "FROM ordem_execucoes e JOIN ordens o ON o.id = e.ordem_id WHERE e.maquina_id = ? AND e.inicio_ms < ? "
        "AND (e.fim_ms IS NULL OR e.fim_ms > ?)", (fim_ms, fim_ms, ini_ms, m["id"], fim_ms, ini_ms)).fetchall()
    if len({r["produto_id"] for r in execs}) > 1:
        numeros = ", ".join(sorted({r["numero"] for r in execs}))
        raise ValueError(f"O intervalo pega OPs de produtos diferentes ({numeros}): pese cada uma separadamente.")
    if ordem_id not in (None, ""):
        o = c.execute("SELECT id, numero, produto_id FROM ordens WHERE id = ?", (int(ordem_id),)).fetchone()
        if not o:
            raise LookupError("OP não encontrada.")
        if execs and o["id"] not in {r["ordem_id"] for r in execs}:
            raise ValueError(f"A OP {o['numero']} não estava na {m['nome']} nesse intervalo "
                             f"(estava a {execs[0]['numero']}).")
        return o["id"], o["produto_id"]
    if not execs:
        return None, None
    melhor = max(execs, key=lambda r: r["dentro"])
    return melhor["ordem_id"], melhor["produto_id"]


def registrar_pesagem(dados: dict, usuario: str, origem: str = "tela") -> dict:
    """Registra uma pesagem: `amostra` (a terminada no tablet) ou `ini` e `fim`; `kg`.
    A OP sai do intervalo (ou `ordem_id`); o k de antes é o vigente do produto dela."""
    kg = cadastros._decimal(dados.get("kg"), "Peso (kg)", 0.001, obrigatorio=True)
    if kg > KG_MAX:
        raise ValueError("Peso (kg): o máximo é 100.000 kg.")
    obs = str(dados.get("observacao") or "").strip()[:300]
    agora = agora_ms()
    with get_conn() as c:
        m = _extrusora(c, dados.get("maquina_id"))
        amostra = None
        if dados.get("amostra"):
            amostra = c.execute("SELECT * FROM extrusao_amostras WHERE maquina_id = ?", (m["id"],)).fetchone()
            if not amostra:
                raise ValueError("Não há amostra nesta extrusora: comece e termine uma, ou informe o início e o fim.")
            if amostra["fim_ms"] is None:
                raise ValueError("Termine a amostra antes de informar o peso.")
            ini, fim, origem = amostra["ini_ms"], amostra["fim_ms"], "amostra"
        else:
            ini, fim = _instante(dados.get("ini"), "Início"), _instante(dados.get("fim"), "Fim")
        if fim <= ini:
            raise ValueError("O fim precisa ser depois do início.")
        if fim - ini < AMOSTRA_MIN_MS:
            raise ValueError("A pesagem precisa de pelo menos 3 minutos de produção (menos que isso sofre com o relógio).")
        if fim - ini > INTERVALO_MAX_MS:
            raise ValueError("Intervalo maior que 24 h: pese rolo a rolo.")
        if fim > agora + MINUTO_MS:
            raise ValueError("O fim está no futuro.")
        dias = config.get_int("retencao_leituras_dias", 35)
        if extrusao.parametros(m).fonte == "rpm" and dias > 0 and ini < agora - dias * DIA_MS:
            raise ValueError(f"As leituras cruas de rpm ficam {dias} dias: esse intervalo já não pode ser medido.")
        ordem_id, produto_id = _ordem_do_intervalo(c, m, ini, fim, dados.get("ordem_id"))
        v = extrusao.vazao(c, m["id"], produto_id)
        cal_id = c.execute(
            "INSERT INTO extrusao_calibracoes (maquina_id, produto_id, ordem_id, ini_ms, fim_ms, kg_pesado, k_antes, "
            "usuario, observacao, origem, criado_ms, pendente) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (m["id"], produto_id, ordem_id, ini, fim, round(kg, 3), v["k"] if v else None, usuario, obs, origem,
             agora)).lastrowid
        _calcular(c, c.execute("SELECT * FROM extrusao_calibracoes WHERE id = ?", (cal_id,)).fetchone(), m, agora)
        cal = _uma(c, cal_id)
        if not cal["pendente"] and not (cal["rotacoes"] or 0) > 0:
            raise ValueError("A extrusora não girou nesse intervalo (ou não há leituras dele): confira o início e o fim.")
        if amostra:
            c.execute("DELETE FROM extrusao_amostras WHERE maquina_id = ?", (m["id"],))
        return cal


_SQL_LISTA = """
    SELECT k.*, q.codigo AS maquina_codigo, q.nome AS maquina_nome, p.codigo AS produto_codigo,
           p.descricao AS produto_descricao, o.numero AS ordem_numero, o.status AS ordem_status
    FROM extrusao_calibracoes k JOIN maquinas q ON q.id = k.maquina_id
    LEFT JOIN produtos p ON p.id = k.produto_id LEFT JOIN ordens o ON o.id = k.ordem_id"""


def _formatar(r) -> dict:
    d = dict(r)
    est = d.get("kg_estimado")
    # pesado ÷ estimado − 1 é o mesmo que k medido ÷ k de antes − 1 (as rotações são as mesmas)
    d["diferenca_pct"] = round((d["kg_pesado"] - est) / est * 100, 1) if est else None
    d["duracao_s"] = round((d["fim_ms"] - d["ini_ms"]) / 1000)
    d["confiavel"] = bool(not d["pendente"] and d.get("k_medido") and (d.get("cobertura") or 0) >= COBERTURA_BOA)
    d["situacao"] = ("aguardando" if d["pendente"] else "aplicada" if d["aplicada"] else
                     "sem_rotacao" if not d.get("k_medido") else "medida")
    return d


def _uma(c: sqlite3.Connection, cal_id: int) -> dict:
    r = c.execute(_SQL_LISTA + " WHERE k.id = ?", (cal_id,)).fetchone()
    if not r:
        raise LookupError("Pesagem não encontrada.")
    return _formatar(r)


def pesagens_no_intervalo(c: sqlite3.Connection, maquina_id: int, ini_ms: int, fim_ms: int) -> list[dict]:
    """Pesagens da extrusora que pegam parte do intervalo (genealogia do lote)."""
    return [_formatar(r) for r in c.execute(
        _SQL_LISTA + " WHERE k.maquina_id = ? AND k.fim_ms > ? AND k.ini_ms < ? ORDER BY k.ini_ms",
        (maquina_id, ini_ms, fim_ms))]


def obter_pesagem(cal_id: int) -> dict:
    with get_conn() as c:
        return _uma(c, cal_id)


def listar_pesagens(ini_ms: int | None = None, fim_ms: int | None = None, maquina_id: int | None = None,
                    ordem_id: int | None = None, limite: int = 300) -> list[dict]:
    """Pesagens cujo intervalo cai no período (as mais recentes primeiro)."""
    with get_conn() as c:
        _atualizar_todas(c, agora_ms())
        sql, args = _SQL_LISTA + " WHERE 1 = 1", []
        if ini_ms is not None:
            sql += " AND k.fim_ms >= ?"
            args.append(ini_ms)
        if fim_ms is not None:
            sql += " AND k.ini_ms < ?"
            args.append(fim_ms)
        if maquina_id:
            sql += " AND k.maquina_id = ?"
            args.append(maquina_id)
        if ordem_id:
            sql += " AND k.ordem_id = ?"
            args.append(ordem_id)
        return [_formatar(r) for r in c.execute(sql + " ORDER BY k.fim_ms DESC, k.id DESC LIMIT ?", [*args, limite])]


def excluir_pesagem(cal_id: int) -> None:
    """Pesagem errada (peso digitado errado, intervalo trocado) sai da conta. A aplicada fica:
    o k vigente veio dela."""
    with get_conn() as c:
        cal = c.execute("SELECT aplicada FROM extrusao_calibracoes WHERE id = ?", (cal_id,)).fetchone()
        if not cal:
            raise LookupError("Pesagem não encontrada.")
        if cal["aplicada"]:
            raise ValueError("Esta pesagem já foi aplicada: o k vigente veio dela. Para mudar o k, aplique outra "
                             "pesagem ou cadastre o valor em Configurações → Extrusoras.")
        c.execute("DELETE FROM extrusao_calibracoes WHERE id = ?", (cal_id,))


# ------------------------------------------------------------------ aplicar o k medido
def aplicar(cal_id: int, dados: dict | None, usuario: str) -> dict:
    """O k medido vira o k da vazão. `destino`: 'produto' (o produto da OP nesta extrusora;
    padrão quando há produto) ou 'padrao' (o da extrusora). `desde_inicio_op`: refaz o kg
    desde o início da OP — só a OP em andamento (a encerrada não muda pela pesagem)."""
    dados = dados or {}
    destino = str(dados.get("destino") or "").strip().lower() or None
    agora = agora_ms()
    with get_conn() as c:
        cal = c.execute("SELECT * FROM extrusao_calibracoes WHERE id = ?", (cal_id,)).fetchone()
        if not cal:
            raise LookupError("Pesagem não encontrada.")
        m = _extrusora(c, cal["maquina_id"])
        if cal["pendente"]:
            _calcular(c, cal, m, agora)
            cal = c.execute("SELECT * FROM extrusao_calibracoes WHERE id = ?", (cal_id,)).fetchone()
            if cal["pendente"]:
                raise ValueError("Aguardando a coleta trazer as leituras do intervalo: tente de novo em alguns minutos.")
        if cal["aplicada"]:
            raise ValueError(f"Esta pesagem já foi aplicada ({tempo.fmt(cal['aplicada_ms'])}, "
                             f"{cal['aplicada_por'] or 'sem usuário'}).")
        if not cal["k_medido"]:
            raise ValueError("Sem rotação no intervalo: não há k medido para aplicar.")
        destino = destino or ("produto" if cal["produto_id"] else "padrao")
        if destino not in ("produto", "padrao"):
            raise ValueError("Destino: use 'produto' ou 'padrao'.")
        if destino == "produto" and not cal["produto_id"]:
            raise ValueError("Esta pesagem não tem produto (não havia OP com produto na extrusora): aplique como "
                             "padrão da extrusora.")
        produto_id = cal["produto_id"] if destino == "produto" else None
        base = extrusao.vazao(c, m["id"], produto_id)            # a do produto ou, sem ela, o padrão
        rpm_nominal = (base["rpm_nominal"] if base else None) or (round(cal["rpm_media"]) if cal["rpm_media"] else None)
        desde_ms = None
        if dados.get("desde_inicio_op"):
            o = c.execute("SELECT numero, status FROM ordens WHERE id = ?", (cal["ordem_id"],)).fetchone() \
                if cal["ordem_id"] else None
            if not o:
                raise ValueError("Esta pesagem não tem OP: o k vale daqui em diante.")
            if o["status"] not in ("em_producao", "pausada"):
                raise ValueError(f"A OP {o['numero']} não está em andamento: o kg de OP encerrada não muda pela "
                                 "pesagem (só por reprocesso do gestor).")
            desde_ms = c.execute("SELECT MIN(inicio_ms) FROM ordem_execucoes WHERE ordem_id = ? AND maquina_id = ?",
                                 (cal["ordem_id"], m["id"])).fetchone()[0]
        vz = extrusao.gravar_vazao(c, {"maquina_id": m["id"], "produto_id": produto_id, "k": cal["k_medido"],
                                       "rpm_nominal": rpm_nominal, "aplicar_desde": desde_ms},
                                   usuario, "calibracao", cal["id"])
        c.execute("UPDATE extrusao_calibracoes SET aplicada = 1, aplicada_por = ?, aplicada_ms = ?, vazao_id = ? "
                  "WHERE id = ?", (usuario, agora, vz["id"], cal["id"]))
        return {"pesagem": _uma(c, cal["id"]), "vazao": vz}


# ------------------------------------------------------------------ histórico e tendência
def tendencia(pontos: list[tuple[int, float]], agora: int) -> dict | None:
    """Reta (mínimos quadrados) do k medido nos últimos 90 dias: variação entre a primeira
    e a última pesagem. Precisa de 3 pesagens; alerta com queda de 5% em 7 dias ou mais."""
    p = sorted((t, k) for t, k in pontos if k and agora - t <= TENDENCIA_DIAS * DIA_MS)
    if len(p) < TENDENCIA_MIN_PESAGENS:
        return None
    n = len(p)
    tm = sum(t for t, _ in p) / n
    km = sum(k for _, k in p) / n
    sxx = sum((t - tm) ** 2 for t, _ in p)
    if sxx <= 0:
        return None
    b = sum((t - tm) * (k - km) for t, k in p) / sxx
    t0, t1 = p[0][0], p[-1][0]
    k0, k1 = km + b * (t0 - tm), km + b * (t1 - tm)
    if k0 <= 0:
        return None
    variacao = (k1 - k0) / k0 * 100
    dias = (t1 - t0) / DIA_MS
    return {"pesagens": n, "dias": round(dias, 1), "desde_ms": t0, "ate_ms": t1, "k_inicio": round(k0, 6),
            "k_fim": round(k1, 6), "variacao_pct": round(variacao, 1),
            "alerta": variacao <= -TENDENCIA_QUEDA and dias >= TENDENCIA_MIN_DIAS}


def historico_k(maquina_id: int, produto_id: int | None = None, dias: int = 365) -> dict:
    """O k de uma extrusora × produto (sem produto = o padrão): cada valor que a vazão teve e
    os k medidos nas pesagens, com a tendência."""
    agora = agora_ms()
    filtro = "produto_id = ?" if produto_id else "produto_id IS NULL"
    args = (maquina_id, produto_id) if produto_id else (maquina_id,)
    with get_conn() as c:
        m = _extrusora(c, maquina_id)
        p = c.execute("SELECT id, codigo, descricao FROM produtos WHERE id = ?", (produto_id,)).fetchone() \
            if produto_id else None
        vigente = [dict(r) for r in c.execute(
            f"SELECT k, k_anterior, origem, calibracao_id, usuario, criado_ms FROM extrusao_k_historico "
            f"WHERE maquina_id = ? AND {filtro} ORDER BY criado_ms, id", args)]
        medidos = [_formatar(r) for r in c.execute(
            _SQL_LISTA + f" WHERE k.maquina_id = ? AND k.{filtro} AND k.fim_ms >= ? AND k.k_medido IS NOT NULL "
            f"AND k.pendente = 0 ORDER BY k.fim_ms", (*args, agora - dias * DIA_MS))]
        atual = extrusao.vazao(c, maquina_id, produto_id)
    for h in vigente:
        h["origem_nome"] = extrusao.ORIGENS_K.get(h["origem"], h["origem"])
    return {"maquina": {"id": m["id"], "codigo": m["codigo"], "nome": m["nome"]},
            "produto": dict(p) if p else None, "vigente": vigente, "medidos": medidos,
            "k_atual": atual["k"] if atual else None,
            "k_atual_do_padrao": bool(atual and produto_id and atual["produto_id"] is None),
            "tendencia": tendencia([(r["fim_ms"], r["k_medido"]) for r in medidos if r["confiavel"]], agora)}


def pares_k() -> list[dict]:
    """Extrusora × produto com vazão ou pesagem (o seletor do histórico do k)."""
    with get_conn() as c:
        return [dict(r) for r in c.execute("""
            SELECT x.maquina_id, x.produto_id, q.nome AS maquina_nome, p.codigo AS produto_codigo,
                   p.descricao AS produto_descricao
            FROM (SELECT maquina_id, produto_id FROM extrusao_vazoes
                  UNION SELECT maquina_id, produto_id FROM extrusao_calibracoes WHERE k_medido IS NOT NULL) x
            JOIN maquinas q ON q.id = x.maquina_id LEFT JOIN produtos p ON p.id = x.produto_id
            WHERE q.ativo = 1 AND q.tipo = 'extrusora'
            ORDER BY q.nome COLLATE NOCASE, x.produto_id IS NOT NULL, p.codigo""")]


def alertas(agora: int | None = None) -> list[dict]:
    """O que pede atenção: k medido caindo (desgaste), última pesagem longe do k vigente e
    extrusora sem k que já tem pesagem para começar."""
    agora = agora or agora_ms()
    out: list[dict] = []
    with get_conn() as c:
        linhas = [_formatar(r) for r in c.execute(
            _SQL_LISTA + " WHERE k.fim_ms >= ? AND k.k_medido IS NOT NULL AND k.pendente = 0 AND q.ativo = 1 "
            "AND q.tipo = 'extrusora' ORDER BY k.fim_ms, k.id", (agora - TENDENCIA_DIAS * DIA_MS,))]
        grupos: dict[tuple, list[dict]] = {}
        for r in linhas:
            grupos.setdefault((r["maquina_id"], r["produto_id"]), []).append(r)
        for (mid, pid), lista in grupos.items():
            ult = lista[-1]
            alvo = ult["maquina_nome"] + (f" · {ult['produto_codigo']}" if ult["produto_codigo"] else "")
            base = {"maquina_id": mid, "produto_id": pid, "maquina": ult["maquina_nome"],
                    "produto": ult["produto_codigo"]}
            t = tendencia([(r["fim_ms"], r["k_medido"]) for r in lista if r["confiavel"]], agora)
            if t and t["alerta"]:
                out.append({**base, "tipo": "queda_k", "tendencia": t,
                            "texto": f"{alvo}: o k medido caiu {pct_br(abs(t['variacao_pct']))}% em {t['dias']:.0f} dias "
                                     f"({t['pesagens']} pesagens). Com a mesma receita, verifique rosca, cilindro e "
                                     f"tela (filtro)."})
            if ult["aplicada"] or not ult["confiavel"]:
                continue
            if ult["k_antes"] is None and extrusao.vazao(c, mid, pid) is None:
                out.append({**base, "tipo": "sem_k", "calibracao_id": ult["id"],
                            "texto": f"{alvo}: sem vazão (k) cadastrada — aplique a pesagem de "
                                     f"{tempo.fmt(ult['fim_ms'])} para o kg começar a contar."})
            elif ult["diferenca_pct"] is not None and abs(ult["diferenca_pct"]) >= DIFERENCA_AVISO:
                out.append({**base, "tipo": "aplicar", "calibracao_id": ult["id"],
                            "texto": f"{alvo}: a pesagem de {tempo.fmt(ult['fim_ms'])} deu "
                                     f"{pct_br(ult['diferenca_pct'], sinal=True)}% sobre o estimado com o k vigente — confira e "
                                     f"aplique o k medido."})
    return out


# ------------------------------------------------------------------ OPs
def enriquecer_ordens(c: sqlite3.Connection, lista: list[dict]) -> None:
    """Nas OPs em kg que rodam (ou rodaram) numa extrusora: `extrusora_id` (para a ação de
    pesagem) e `pesagens` — pesado × estimado das pesagens da OP."""
    ids = [o["id"] for o in lista if o.get("unidade") == "KG"]
    if not ids:
        return
    extrusoras = {r[0] for r in c.execute("SELECT id FROM maquinas WHERE tipo = 'extrusora'")}
    if not extrusoras:
        return
    marcas = ",".join("?" * len(ids))
    ultima = {r[0]: r[1] for r in c.execute(
        f"SELECT ordem_id, maquina_id, MAX(inicio_ms) FROM ordem_execucoes WHERE ordem_id IN ({marcas}) "
        f"GROUP BY ordem_id", ids)}
    resumo = {r["ordem_id"]: r for r in c.execute(
        f"SELECT ordem_id, COUNT(*) AS n, SUM(kg_pesado) AS pesado, SUM(kg_estimado) AS estimado, "
        f"MAX(fim_ms) AS ultima_ms FROM extrusao_calibracoes WHERE pendente = 0 AND kg_estimado > 0 "
        f"AND ordem_id IN ({marcas}) GROUP BY ordem_id", ids)}
    for o in lista:
        if o.get("unidade") != "KG":
            continue
        mid = ultima.get(o["id"]) or o.get("maquina_id")
        if mid in extrusoras:
            o["extrusora_id"] = mid
        r = resumo.get(o["id"])
        if r:
            o["pesagens"] = {"n": r["n"], "kg_pesado": round(r["pesado"], 3), "kg_estimado": round(r["estimado"], 3),
                             "diferenca_pct": round((r["pesado"] - r["estimado"]) / r["estimado"] * 100, 1),
                             "ultima_ms": r["ultima_ms"]}
