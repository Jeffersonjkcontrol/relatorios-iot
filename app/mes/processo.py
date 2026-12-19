"""Processo e receitas (módulo Processo e receitas).

PARÂMETRO de processo = o que se mede na injetora: tempo de ciclo, temperaturas,
pressões, velocidades... Cada um tem uma ORIGEM:
- `ciclo`: o tempo de ciclo que a Nitron já publica (tabela ciclos). Vira uma
  leitura a cada 10 min (mediana dos ciclos da janela, mínimo 3 ciclos);
- `variavel`: outra variável da máquina na plataforma IoT (ex.: `temp_bico`), que
  o coletor passa a buscar quando o módulo está liberado;
- `manual`: o preparador/operador lança o valor na tela (ou um supervisório pela API).

RECEITA = a faixa-padrão (nominal, mínimo, máximo) de cada parâmetro para um
produto e/ou molde. Vale a mais específica: produto + molde > só o molde > só o
produto. Toda gravação incrementa a revisão e guarda o retrato dos itens.

Cada LEITURA grava junto a OP, o molde, a receita/revisão e a faixa vigente
naquele instante — a faixa muda depois, o histórico não. Leitura fora da faixa
vira alerta na Fábrica e evento `processo.fora_da_faixa` (e `processo.normalizado`
quando volta). Nunca bloqueia a produção.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import statistics

from app.mes import conjunto, eventos
from app.mes.db import agora_ms, get_conn

MIN_MS = 60_000
JANELA_CICLO_MS = 10 * MIN_MS            # leitura de ciclo = mediana dos ciclos de 10 min
MIN_CICLOS_JANELA = 3
VALIDADE_AUTO_MS = 30 * MIN_MS           # leitura automática mais velha que isso não vale como "agora"
VALIDADE_MANUAL_MS = 12 * 60 * MIN_MS    # leitura manual vale até 12 h (ou até a OP trocar)
MOLDE_RECENTE_MS = 30 * MIN_MS
JANELA_EVENTO_MS = 30 * MIN_MS           # webhooks só do que é recente (não inundar no histórico)
PREFIXO_PAPEL = "proc:"
ORIGENS = {"ciclo": "Tempo de ciclo (já coletado)", "variavel": "Variável da máquina (coletada)",
           "manual": "Lançamento manual"}


def _num(v, campo: str) -> float | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        return float(str(v).replace(",", "."))
    except ValueError:
        raise ValueError(f"{campo}: número inválido ({v}).")


# ------------------------------------------------------------------ parâmetros
def listar_parametros(so_ativos: bool = False) -> list[dict]:
    sql = "SELECT * FROM processo_parametros" + (" WHERE ativo = 1" if so_ativos else "")
    with get_conn() as c:
        rows = [dict(r) for r in c.execute(sql + " ORDER BY seq, nome")]
        usados = {r[0]: r[1] for r in c.execute(
            "SELECT parametro_id, COUNT(*) FROM receita_itens GROUP BY parametro_id")}
    for r in rows:
        r["receitas"] = usados.get(r["id"], 0)
    return rows


def _labels_reservados() -> set[str]:
    """Labels que a coleta do MES já usa. A corrente do motor da extrusora fica livre: a mesma
    variável pode ser um parâmetro com faixa na receita (na coleta do jkcontrol.online, cada
    papel pede a sua série)."""
    from app.mes import config
    return {v.lower() for p, v in config.variaveis().items() if p != "corrente"}


def salvar_parametro(dados: dict) -> int:
    pid = dados.get("id")
    codigo = str(dados.get("codigo") or "").strip()
    nome = str(dados.get("nome") or "").strip()
    origem = str(dados.get("origem") or "manual").strip()
    variavel = str(dados.get("variavel") or "").strip()
    if not codigo or not nome:
        raise ValueError("Informe o código e o nome do parâmetro.")
    if origem not in ORIGENS:
        raise ValueError("Origem inválida.")
    with get_conn() as c:
        atual = c.execute("SELECT * FROM processo_parametros WHERE id = ?", (pid,)).fetchone() if pid else None
        if pid and not atual:
            raise ValueError("Parâmetro não encontrado.")
        if atual and atual["origem"] == "ciclo":
            origem, codigo = "ciclo", atual["codigo"]          # o do ciclo é fixo (só nome/faixa/ativo mudam)
        elif origem == "ciclo":
            raise ValueError("Já existe o parâmetro de tempo de ciclo; escolha 'variável da máquina' ou 'manual'.")
        if origem == "variavel":
            if not variavel:
                raise ValueError("Informe o nome da variável na plataforma IoT (ex.: temp_bico).")
            if variavel.lower() in _labels_reservados():
                raise ValueError(f"A variável '{variavel}' já é usada pela coleta do MES (Coleta MES). Use outra.")
        else:
            variavel = ""
        casas = int(_num(dados.get("casas"), "Casas decimais") or 0)
        valores = (codigo[:40], nome[:80], str(dados.get("unidade") or "").strip()[:12], origem, variavel[:80],
                   max(0, min(casas, 4)), 0 if dados.get("ativo") in (False, 0, "0") else 1,
                   int(_num(dados.get("seq"), "Ordem") or 0))
        try:
            if atual:
                c.execute("UPDATE processo_parametros SET codigo=?, nome=?, unidade=?, origem=?, variavel=?, casas=?, "
                          "ativo=?, seq=? WHERE id=?", (*valores, pid))
                return int(pid)
            return c.execute("INSERT INTO processo_parametros (codigo, nome, unidade, origem, variavel, casas, ativo, "
                             "seq, criado_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (*valores, agora_ms())).lastrowid
        except sqlite3.IntegrityError:
            raise ValueError(f"Já existe um parâmetro com o código {codigo}.")


def excluir_parametro(pid: int) -> None:
    with get_conn() as c:
        p = c.execute("SELECT origem FROM processo_parametros WHERE id = ?", (pid,)).fetchone()
        if not p:
            raise LookupError("Parâmetro não encontrado.")
        if p["origem"] == "ciclo":
            raise ValueError("O tempo de ciclo não pode ser excluído (pode ser desativado).")
        if c.execute("SELECT 1 FROM processo_leituras WHERE parametro_id = ? LIMIT 1", (pid,)).fetchone():
            raise ValueError("O parâmetro já tem leituras gravadas: desative em vez de excluir (o histórico fica).")
        c.execute("DELETE FROM processo_parametros WHERE id = ?", (pid,))


def papeis_de_coleta() -> dict[str, str]:
    """{'proc:<id>': label} das variáveis que o coletor deve buscar (módulo liberado)."""
    from app.modulos import registro
    if not registro.liberado("processo", escrita=True):
        return {}
    with get_conn() as c:
        return {f"{PREFIXO_PAPEL}{r['id']}": r["variavel"] for r in c.execute(
            "SELECT id, variavel FROM processo_parametros WHERE ativo = 1 AND origem = 'variavel' AND variavel <> ''")}


# --------------------------------------------------------------------- receitas
_SQL_RECEITA = """
SELECT r.*, p.codigo AS produto_codigo, p.descricao AS produto_descricao,
       m.codigo AS molde_codigo, m.descricao AS molde_descricao,
       (SELECT COUNT(*) FROM receita_itens i WHERE i.receita_id = r.id) AS n_itens
FROM receitas r LEFT JOIN produtos p ON p.id = r.produto_id LEFT JOIN moldes m ON m.id = r.molde_id"""


def _itens(c: sqlite3.Connection, receita_id: int) -> list[dict]:
    return [dict(r) for r in c.execute(
        "SELECT i.parametro_id, i.nominal, i.minimo, i.maximo, p.codigo, p.nome, p.unidade, p.casas, p.origem, p.ativo "
        "FROM receita_itens i JOIN processo_parametros p ON p.id = i.parametro_id "
        "WHERE i.receita_id = ? ORDER BY p.seq, p.nome", (receita_id,))]


def listar_receitas(busca: str = "") -> list[dict]:
    sql, args = _SQL_RECEITA, []
    if busca.strip():
        sql += " WHERE p.codigo LIKE ? OR p.descricao LIKE ? OR m.codigo LIKE ? OR m.descricao LIKE ?"
        args = [f"%{busca.strip()}%"] * 4
    with get_conn() as c:
        out = [dict(r) for r in c.execute(sql + " ORDER BY COALESCE(p.codigo, ''), COALESCE(m.codigo, '')", args)]
        for r in out:
            r["itens"] = _itens(c, r["id"])
    return out


def obter_receita(rid: int) -> dict:
    with get_conn() as c:
        r = c.execute(_SQL_RECEITA + " WHERE r.id = ?", (rid,)).fetchone()
        if not r:
            raise LookupError("Receita não encontrada.")
        out = dict(r)
        out["itens"] = _itens(c, rid)
        out["revisoes"] = [{**dict(x), "itens": json.loads(x["itens"])} for x in c.execute(
            "SELECT revisao, itens, motivo, usuario, ts_ms FROM receita_revisoes WHERE receita_id = ? "
            "ORDER BY revisao DESC", (rid,))]
    return out


def _normalizar_itens(c: sqlite3.Connection, itens) -> list[dict]:
    if not isinstance(itens, list) or not itens:
        raise ValueError("A receita precisa de ao menos um parâmetro com faixa.")
    params = {r["id"]: dict(r) for r in c.execute("SELECT * FROM processo_parametros")}
    por_codigo = {p["codigo"].lower(): p for p in params.values()}
    vistos, out = set(), []
    for it in itens:
        if not isinstance(it, dict):
            raise ValueError("Item de receita inválido.")
        p = params.get(int(it["parametro_id"])) if str(it.get("parametro_id") or "").strip() else \
            por_codigo.get(str(it.get("parametro") or it.get("parametro_codigo") or "").strip().lower())
        if not p:
            raise ValueError(f"Parâmetro não encontrado: {it.get('parametro_id') or it.get('parametro') or '?'}.")
        if p["id"] in vistos:
            raise ValueError(f"O parâmetro {p['nome']} aparece duas vezes na receita.")
        vistos.add(p["id"])
        nominal = _num(it.get("nominal"), f"{p['nome']}: nominal")
        minimo = _num(it.get("minimo"), f"{p['nome']}: mínimo")
        maximo = _num(it.get("maximo"), f"{p['nome']}: máximo")
        if minimo is None and maximo is None:
            raise ValueError(f"{p['nome']}: informe o mínimo e/ou o máximo da faixa.")
        if minimo is not None and maximo is not None and minimo > maximo:
            raise ValueError(f"{p['nome']}: o mínimo ({minimo:g}) é maior que o máximo ({maximo:g}).")
        if nominal is not None and ((minimo is not None and nominal < minimo) or (maximo is not None and nominal > maximo)):
            raise ValueError(f"{p['nome']}: o nominal ({nominal:g}) está fora da própria faixa.")
        out.append({"parametro_id": p["id"], "parametro": p["codigo"], "nominal": nominal, "minimo": minimo,
                    "maximo": maximo})
    return out


def _id_por_codigo(c, tabela: str, valor, rotulo: str) -> int | None:
    if valor in (None, ""):
        return None
    if isinstance(valor, int) or str(valor).isdigit():
        row = c.execute(f"SELECT id FROM {tabela} WHERE id = ?", (int(valor),)).fetchone()
    else:
        row = c.execute(f"SELECT id FROM {tabela} WHERE codigo = ?", (str(valor).strip(),)).fetchone()
    if not row:
        raise ValueError(f"{rotulo} não encontrado: {valor}.")
    return row["id"]


def salvar_receita(dados: dict, usuario: str = "") -> int:
    """Cria ou altera (pelo id, ou pela chave produto+molde). Substitui os itens e
    abre uma revisão nova quando eles mudam."""
    agora = agora_ms()
    with get_conn() as c:
        produto_id = _id_por_codigo(c, "produtos", dados.get("produto_id") or dados.get("produto_codigo"), "Produto")
        molde_id = _id_por_codigo(c, "moldes", dados.get("molde_id") or dados.get("molde_codigo"), "Molde")
        if produto_id is None and molde_id is None:
            raise ValueError("Escolha o produto, o molde ou os dois.")
        itens = _normalizar_itens(c, dados.get("itens"))
        rid = dados.get("id")
        if rid:
            atual = c.execute("SELECT * FROM receitas WHERE id = ?", (rid,)).fetchone()
            if not atual:
                raise ValueError("Receita não encontrada.")
        else:
            atual = c.execute("SELECT * FROM receitas WHERE COALESCE(produto_id, 0) = ? AND COALESCE(molde_id, 0) = ?",
                              (produto_id or 0, molde_id or 0)).fetchone()
        obs = str(dados.get("observacao") or "").strip()[:500]
        ativo = 0 if dados.get("ativo") in (False, 0, "0") else 1
        retrato = [{k: i[k] for k in ("parametro", "nominal", "minimo", "maximo")} for i in itens]
        try:
            if atual:
                rid = atual["id"]
                antes = [{"parametro": x["codigo"], "nominal": x["nominal"], "minimo": x["minimo"], "maximo": x["maximo"]}
                         for x in _itens(c, rid)]
                mudou = sorted(antes, key=lambda x: x["parametro"]) != sorted(retrato, key=lambda x: x["parametro"])
                revisao = atual["revisao"] + (1 if mudou else 0)
                c.execute("UPDATE receitas SET produto_id=?, molde_id=?, revisao=?, observacao=?, ativo=?, "
                          "atualizado_por=?, atualizado_ms=? WHERE id=?",
                          (produto_id, molde_id, revisao, obs, ativo, usuario, agora, rid))
            else:
                mudou, revisao = True, 1
                rid = c.execute("INSERT INTO receitas (produto_id, molde_id, revisao, observacao, ativo, atualizado_por, "
                                "atualizado_ms) VALUES (?, ?, 1, ?, ?, ?, ?)",
                                (produto_id, molde_id, obs, ativo, usuario, agora)).lastrowid
        except sqlite3.IntegrityError:
            raise ValueError("Já existe uma receita para este produto e molde.")
        c.execute("DELETE FROM receita_itens WHERE receita_id = ?", (rid,))
        c.executemany("INSERT INTO receita_itens (receita_id, parametro_id, nominal, minimo, maximo) VALUES (?, ?, ?, ?, ?)",
                      [(rid, i["parametro_id"], i["nominal"], i["minimo"], i["maximo"]) for i in itens])
        if mudou:
            c.execute("INSERT INTO receita_revisoes (receita_id, revisao, itens, motivo, usuario, ts_ms) "
                      "VALUES (?, ?, ?, ?, ?, ?)", (rid, revisao, json.dumps(retrato, ensure_ascii=False),
                                                    str(dados.get("motivo") or "").strip()[:300], usuario, agora))
        return int(rid)


def excluir_receita(rid: int) -> None:
    with get_conn() as c:
        if not c.execute("DELETE FROM receitas WHERE id = ?", (rid,)).rowcount:
            raise LookupError("Receita não encontrada.")


def receita_para(c: sqlite3.Connection, produto_id: int | None, molde_id: int | None) -> dict | None:
    """A receita ativa mais específica: produto + molde > só o molde > só o produto."""
    candidatas = []
    if produto_id and molde_id:
        candidatas.append(("produto_id = ? AND molde_id = ?", (produto_id, molde_id)))
    if molde_id:
        candidatas.append(("produto_id IS NULL AND molde_id = ?", (molde_id,)))
    if produto_id:
        candidatas.append(("produto_id = ? AND molde_id IS NULL", (produto_id,)))
    for filtro, args in candidatas:
        r = c.execute(f"SELECT id, revisao, produto_id, molde_id FROM receitas WHERE ativo = 1 AND {filtro}",
                      args).fetchone()
        if r:
            out = dict(r)
            out["itens"] = {i["parametro_id"]: i for i in _itens(c, r["id"])}
            return out
    return None


def fora_da_faixa(valor: float | None, minimo: float | None, maximo: float | None) -> int | None:
    if valor is None or (minimo is None and maximo is None):
        return None
    return int((minimo is not None and valor < minimo) or (maximo is not None and valor > maximo))


# ------------------------------------------------------------- contexto da leitura
def contexto(c: sqlite3.Connection, maquina_id: int, ts_ms: int) -> dict:
    """OP, produto e molde na máquina naquele instante."""
    ex = c.execute("SELECT e.ordem_id, e.inicio_ms, o.numero, o.produto_id, o.molde_id FROM ordem_execucoes e "
                   "JOIN ordens o ON o.id = e.ordem_id WHERE e.maquina_id = ? AND e.inicio_ms <= ? "
                   "AND (e.fim_ms IS NULL OR e.fim_ms > ?) ORDER BY e.inicio_ms DESC LIMIT 1",
                   (maquina_id, ts_ms, ts_ms)).fetchone()
    molde = c.execute("SELECT molde_id FROM ciclos WHERE maquina_id = ? AND ts_ms <= ? AND ts_ms > ? "
                      "AND molde_id IS NOT NULL ORDER BY ts_ms DESC LIMIT 1",
                      (maquina_id, ts_ms, ts_ms - MOLDE_RECENTE_MS)).fetchone()
    molde_id = molde["molde_id"] if molde else None
    if ex is None:
        return {"ordem_id": None, "numero": None, "produto_id": None, "molde_id": molde_id, "desde_ms": None}
    if molde_id is None:
        eh, da_linha = conjunto.molde_na_maquina(c, ex["ordem_id"], maquina_id)
        molde_id = da_linha if eh else ex["molde_id"]
    return {"ordem_id": ex["ordem_id"], "numero": ex["numero"], "produto_id": ex["produto_id"], "molde_id": molde_id,
            "desde_ms": ex["inicio_ms"]}


# --------------------------------------------------------------------- leituras
def _gravar_leitura(c: sqlite3.Connection, maquina: dict, parametro: dict, ts_ms: int, valor: float,
                    origem: str = "auto", usuario: str = "", observacao: str = "", publicar: bool = True,
                    substituir: bool = False, cache: dict | None = None, ctx_ts: int | None = None) -> dict | None:
    ctx_ts = ctx_ts or ts_ms                     # instante que define OP/molde/receita
    chave_ctx = (maquina["id"], ctx_ts // MIN_MS)
    ctx = cache.get(chave_ctx) if cache is not None else None
    if ctx is None:
        ctx = contexto(c, maquina["id"], ctx_ts)
        rec = receita_para(c, ctx["produto_id"], ctx["molde_id"])
        ctx = {**ctx, "receita": rec}
        if cache is not None:
            cache[chave_ctx] = ctx
    rec = ctx["receita"]
    item = rec["itens"].get(parametro["id"]) if rec else None
    minimo, maximo = (item["minimo"], item["maximo"]) if item else (None, None)
    fora = fora_da_faixa(valor, minimo, maximo)
    linha = (maquina["id"], parametro["id"], ts_ms, valor, origem, ctx["ordem_id"], ctx["molde_id"],
             rec["id"] if item else None, rec["revisao"] if item else None, minimo, maximo, fora, usuario,
             observacao[:300])
    sql = ("INSERT INTO processo_leituras (maquina_id, parametro_id, ts_ms, valor, origem, ordem_id, molde_id, "
           "receita_id, revisao, minimo, maximo, fora, usuario, observacao) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
    if substituir:
        ja = c.execute("SELECT id FROM processo_leituras WHERE maquina_id = ? AND parametro_id = ? AND ts_ms = ?",
                       (maquina["id"], parametro["id"], ts_ms)).fetchone()
        if ja:
            c.execute("UPDATE processo_leituras SET valor=?, ordem_id=?, molde_id=?, receita_id=?, revisao=?, minimo=?, "
                      "maximo=?, fora=? WHERE id=?", (valor, *linha[5:12], ja["id"]))
            return None
    if not c.execute(sql.replace("INSERT", "INSERT OR IGNORE", 1), linha).rowcount:
        return None
    if publicar and fora is not None:
        ant = c.execute("SELECT fora FROM processo_leituras WHERE maquina_id = ? AND parametro_id = ? AND ts_ms < ? "
                        "ORDER BY ts_ms DESC LIMIT 1", (maquina["id"], parametro["id"], ts_ms)).fetchone()
        antes = ant["fora"] if ant else None
        if fora == 1 and antes != 1:
            evento = "processo.fora_da_faixa"
        elif fora == 0 and antes == 1:
            evento = "processo.normalizado"
        else:
            evento = None
        if evento:
            eventos.publicar(c, evento, {
                "maquina": maquina["codigo"], "parametro": parametro["codigo"], "nome": parametro["nome"],
                "unidade": parametro["unidade"], "valor": valor, "minimo": minimo, "maximo": maximo,
                "nominal": item["nominal"] if item else None, "origem": origem, "ordem": ctx["numero"],
                "receita_revisao": rec["revisao"] if item else None, "ts_ms": ts_ms, "usuario": usuario})
    return {"maquina_id": maquina["id"], "parametro_id": parametro["id"], "ts_ms": ts_ms, "valor": valor,
            "fora": fora, "minimo": minimo, "maximo": maximo}


def _parametros(c: sqlite3.Connection) -> dict[int, dict]:
    return {r["id"]: dict(r) for r in c.execute("SELECT * FROM processo_parametros WHERE ativo = 1")}


def ingerir(c: sqlite3.Connection, maquina: dict, series: dict, agora: int, ciclos_de: int | None = None) -> int:
    """Chamado pela ingestão, dentro da transação da máquina. `series` = {'proc:<id>':
    [Ponto]}; `ciclos_de` = instante do ciclo mais antigo recebido (recalcula as janelas
    de 10 min a partir dele). Devolve quantas leituras gravou."""
    params = _parametros(c)
    if not params:
        return 0
    n, cache = 0, {}
    for papel, pontos in series.items():
        try:
            p = params.get(int(papel[len(PREFIXO_PAPEL):]))
        except ValueError:
            continue
        if not p or p["origem"] != "variavel":
            continue
        for ponto in pontos:
            try:
                v = float(ponto.valor)
            except (TypeError, ValueError):
                continue
            if v != v:          # NaN
                continue
            n += bool(_gravar_leitura(c, maquina, p, int(ponto.ts_ms), v, publicar=agora - ponto.ts_ms <= JANELA_EVENTO_MS,
                                      cache=cache))
    ciclo = next((p for p in params.values() if p["origem"] == "ciclo"), None)
    if ciclo and ciclos_de is not None:
        n += _janelas_de_ciclo(c, maquina, ciclo, ciclos_de, agora, cache)
    return n


def _janelas_de_ciclo(c, maquina, parametro, desde_ms: int, agora: int, cache: dict) -> int:
    ini = desde_ms - desde_ms % JANELA_CICLO_MS
    rows = c.execute("SELECT ts_ms, duracao_ms FROM ciclos WHERE maquina_id = ? AND ts_ms >= ? ORDER BY ts_ms",
                     (maquina["id"], ini)).fetchall()
    janelas: dict[int, list[int]] = {}
    for r in rows:
        janelas.setdefault(r["ts_ms"] - r["ts_ms"] % JANELA_CICLO_MS, []).append(r["duracao_ms"])
    n = 0
    for j, duracoes in sorted(janelas.items()):
        if len(duracoes) < MIN_CICLOS_JANELA:
            continue
        fim = j + JANELA_CICLO_MS
        valor = round(statistics.median(duracoes) / 1000, 3)
        ref = min(fim, agora) - 1
        n += bool(_gravar_leitura(c, maquina, parametro, fim, valor, publicar=agora - ref <= JANELA_EVENTO_MS,
                                  substituir=True, cache=cache, ctx_ts=ref))
    return n


def registrar_manual(dados: dict, usuario: str) -> dict:
    """Leitura lançada na tela (ou pela API). Instante = agora, salvo `ts_ms` (API)."""
    agora = agora_ms()
    with get_conn() as c:
        mid = _id_por_codigo(c, "maquinas", dados.get("maquina_id") or dados.get("maquina"), "Máquina")
        if mid is None:
            raise ValueError("Escolha a máquina.")
        maquina = dict(c.execute("SELECT * FROM maquinas WHERE id = ?", (mid,)).fetchone())
        pid = dados.get("parametro_id")
        p = c.execute("SELECT * FROM processo_parametros WHERE id = ?", (pid,)).fetchone() if pid else \
            c.execute("SELECT * FROM processo_parametros WHERE codigo = ?",
                      (str(dados.get("parametro") or "").strip(),)).fetchone()
        if not p:
            raise ValueError("Parâmetro não encontrado.")
        if not p["ativo"]:
            raise ValueError(f"O parâmetro {p['nome']} está desativado.")
        if p["origem"] == "ciclo":
            raise ValueError("O tempo de ciclo vem da máquina; não é lançado à mão.")
        valor = _num(dados.get("valor"), p["nome"])
        if valor is None:
            raise ValueError(f"Informe o valor de {p['nome']}.")
        ts = int(dados.get("ts_ms") or agora)
        if ts > agora + 5 * MIN_MS:
            raise ValueError("O instante da leitura está no futuro.")
        while c.execute("SELECT 1 FROM processo_leituras WHERE maquina_id = ? AND parametro_id = ? AND ts_ms = ?",
                        (mid, p["id"], ts)).fetchone():
            ts += 1
        r = _gravar_leitura(c, maquina, dict(p), ts, valor, origem="manual", usuario=usuario,
                            observacao=str(dados.get("observacao") or "").strip())
    return {**r, "parametro": p["nome"], "maquina": maquina["nome"]}


def excluir_leitura(lid: int) -> None:
    with get_conn() as c:
        r = c.execute("SELECT origem FROM processo_leituras WHERE id = ?", (lid,)).fetchone()
        if not r:
            raise LookupError("Leitura não encontrada.")
        if r["origem"] != "manual":
            raise ValueError("Só leituras lançadas à mão podem ser excluídas.")
        c.execute("DELETE FROM processo_leituras WHERE id = ?", (lid,))


# ------------------------------------------------------------------- situação
def situacao(agora: int | None = None) -> dict:
    """Agora em cada máquina ativa com OP ou ciclando: receita vigente e o último valor
    de cada parâmetro dela contra a faixa."""
    agora = agora or agora_ms()
    with get_conn() as c:
        maqs = [dict(r) for r in c.execute("SELECT id, codigo, nome FROM maquinas WHERE ativo = 1 ORDER BY nome")]
        params = _parametros(c)
        out, alertas = [], []
        for m in maqs:
            ctx = contexto(c, m["id"], agora)
            if ctx["ordem_id"] is None and ctx["molde_id"] is None:
                continue
            rec = receita_para(c, ctx["produto_id"], ctx["molde_id"])
            molde = c.execute("SELECT codigo, descricao FROM moldes WHERE id = ?", (ctx["molde_id"],)).fetchone() \
                if ctx["molde_id"] else None
            produto = c.execute("SELECT codigo, descricao FROM produtos WHERE id = ?", (ctx["produto_id"],)).fetchone() \
                if ctx["produto_id"] else None
            linhas = []
            for pid, item in (rec["itens"] if rec else {}).items():
                p = params.get(pid)
                if not p:
                    continue
                validade = VALIDADE_MANUAL_MS if p["origem"] == "manual" else VALIDADE_AUTO_MS
                desde = agora - validade
                if p["origem"] == "manual" and ctx["desde_ms"]:
                    desde = max(desde, ctx["desde_ms"])
                ult = c.execute("SELECT id, ts_ms, valor, origem, usuario FROM processo_leituras WHERE maquina_id = ? "
                                "AND parametro_id = ? AND ts_ms > ? AND ts_ms <= ? ORDER BY ts_ms DESC LIMIT 1",
                                (m["id"], pid, desde, agora + JANELA_CICLO_MS)).fetchone()
                fora = fora_da_faixa(ult["valor"], item["minimo"], item["maximo"]) if ult else None
                lin = {"parametro_id": pid, "codigo": p["codigo"], "nome": p["nome"], "unidade": p["unidade"],
                       "casas": p["casas"], "origem": p["origem"], "nominal": item["nominal"], "minimo": item["minimo"],
                       "maximo": item["maximo"], "valor": ult["valor"] if ult else None,
                       "ts_ms": ult["ts_ms"] if ult else None, "usuario": ult["usuario"] if ult else "",
                       "situacao": "sem_leitura" if not ult else ("fora" if fora else "ok")}
                linhas.append(lin)
                if fora:
                    alertas.append({"maquina_id": m["id"], "maquina": m["nome"], **lin})
            out.append({"maquina_id": m["id"], "maquina": m["nome"], "codigo": m["codigo"], "ordem": ctx["numero"],
                        "ordem_id": ctx["ordem_id"], "produto": dict(produto) if produto else None,
                        "molde": dict(molde) if molde else None,
                        "receita": {"id": rec["id"], "revisao": rec["revisao"],
                                    "por": "produto e molde" if rec["produto_id"] and rec["molde_id"]
                                    else ("molde" if rec["molde_id"] else "produto")} if rec else None,
                        "parametros": linhas, "fora": sum(1 for x in linhas if x["situacao"] == "fora")})
    return {"maquinas": out, "alertas": alertas, "manuais": [p for p in params.values() if p["origem"] == "manual"]}


# ------------------------------------------------------------------ histórico
def historico(maquina_id: int, parametro_id: int, ini_ms: int, fim_ms: int, limite: int = 5000) -> dict:
    with get_conn() as c:
        p = c.execute("SELECT * FROM processo_parametros WHERE id = ?", (parametro_id,)).fetchone()
        if not p:
            raise LookupError("Parâmetro não encontrado.")
        pontos = [dict(r) for r in c.execute(
            "SELECT l.ts_ms, l.valor, l.minimo, l.maximo, l.fora, l.origem, l.usuario, o.numero AS ordem "
            "FROM processo_leituras l LEFT JOIN ordens o ON o.id = l.ordem_id WHERE l.maquina_id = ? "
            "AND l.parametro_id = ? AND l.ts_ms >= ? AND l.ts_ms < ? ORDER BY l.ts_ms DESC LIMIT ?",
            (maquina_id, parametro_id, ini_ms, fim_ms, limite))]
    pontos.reverse()
    return {"parametro": dict(p), "pontos": pontos}


def relatorio(ini_ms: int, fim_ms: int, maquina_id: int | None = None) -> dict:
    filtro, args = "", [ini_ms, fim_ms]
    if maquina_id:
        filtro, args = " AND l.maquina_id = ?", args + [maquina_id]
    with get_conn() as c:
        resumo = [dict(r) for r in c.execute(f"""
            SELECT l.maquina_id, q.nome AS maquina, l.parametro_id, p.nome AS parametro, p.unidade, p.casas,
                   COUNT(*) AS leituras, SUM(l.fora IS NOT NULL) AS com_faixa, SUM(l.fora = 1) AS fora,
                   MIN(l.valor) AS minimo, MAX(l.valor) AS maximo, AVG(l.valor) AS media
            FROM processo_leituras l JOIN maquinas q ON q.id = l.maquina_id
            JOIN processo_parametros p ON p.id = l.parametro_id
            WHERE l.ts_ms >= ? AND l.ts_ms < ?{filtro}
            GROUP BY l.maquina_id, l.parametro_id ORDER BY SUM(l.fora = 1) DESC, q.nome, p.seq""", args)]
        desvios = [dict(r) for r in c.execute(f"""
            SELECT l.id, l.ts_ms, q.nome AS maquina, p.nome AS parametro, p.unidade, p.casas, l.valor, l.minimo,
                   l.maximo, l.origem, l.usuario, l.observacao, l.revisao, o.numero AS ordem, m.codigo AS molde
            FROM processo_leituras l JOIN maquinas q ON q.id = l.maquina_id
            JOIN processo_parametros p ON p.id = l.parametro_id
            LEFT JOIN ordens o ON o.id = l.ordem_id LEFT JOIN moldes m ON m.id = l.molde_id
            WHERE l.fora = 1 AND l.ts_ms >= ? AND l.ts_ms < ?{filtro} ORDER BY l.ts_ms DESC LIMIT 200""", args)]
        manuais = [dict(r) for r in c.execute(f"""
            SELECT l.id, l.ts_ms, q.nome AS maquina, p.nome AS parametro, p.unidade, p.casas, l.valor, l.minimo,
                   l.maximo, l.fora, l.usuario, l.observacao, o.numero AS ordem
            FROM processo_leituras l JOIN maquinas q ON q.id = l.maquina_id
            JOIN processo_parametros p ON p.id = l.parametro_id LEFT JOIN ordens o ON o.id = l.ordem_id
            WHERE l.origem = 'manual' AND l.ts_ms >= ? AND l.ts_ms < ?{filtro} ORDER BY l.ts_ms DESC LIMIT 200""", args)]
    for r in resumo:
        r["fora"] = r["fora"] or 0
        r["pct_fora"] = round(100 * r["fora"] / r["com_faixa"], 1) if r["com_faixa"] else None
    com_faixa = sum(r["com_faixa"] or 0 for r in resumo)
    fora = sum(r["fora"] for r in resumo)
    geral = {"leituras": sum(r["leituras"] for r in resumo), "com_faixa": com_faixa, "fora": fora,
             "pct_fora": round(100 * fora / com_faixa, 1) if com_faixa else None,
             "maquinas_com_desvio": len({r["maquina_id"] for r in resumo if r["fora"]})}
    return {"geral": geral, "resumo": resumo, "desvios": desvios, "manuais": manuais}


def csv_leituras(ini_ms: int, fim_ms: int, maquina_id: int | None = None, limite: int = 100_000) -> str:
    from app.mes import tempo
    filtro, args = "", [ini_ms, fim_ms]
    if maquina_id:
        filtro, args = " AND l.maquina_id = ?", args + [maquina_id]
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["data_hora", "maquina", "parametro", "unidade", "valor", "minimo", "maximo", "situacao", "origem",
                "op", "molde", "receita_revisao", "usuario", "observacao"])
    br = lambda v: "" if v is None else f"{v:g}".replace(".", ",")   # noqa: E731
    with get_conn() as c:
        for r in c.execute(f"""
                SELECT l.*, q.codigo AS maq, p.codigo AS par, p.unidade, o.numero AS op, m.codigo AS molde_cod
                FROM processo_leituras l JOIN maquinas q ON q.id = l.maquina_id
                JOIN processo_parametros p ON p.id = l.parametro_id
                LEFT JOIN ordens o ON o.id = l.ordem_id LEFT JOIN moldes m ON m.id = l.molde_id
                WHERE l.ts_ms >= ? AND l.ts_ms < ?{filtro} ORDER BY l.ts_ms LIMIT {int(limite)}""", args):
            w.writerow([tempo.ms_para_dt(r["ts_ms"]).strftime("%d/%m/%Y %H:%M:%S"), r["maq"], r["par"], r["unidade"],
                        br(r["valor"]), br(r["minimo"]), br(r["maximo"]),
                        {1: "fora", 0: "ok"}.get(r["fora"], "sem receita"), r["origem"], r["op"] or "",
                        r["molde_cod"] or "", r["revisao"] or "", r["usuario"], r["observacao"]])
    return buf.getvalue()


def expurgar(dias: int, agora: int | None = None) -> int:
    """Apaga leituras automáticas mais velhas que `dias` (as manuais ficam)."""
    if dias <= 0:
        return 0
    corte = (agora or agora_ms()) - dias * 86_400_000
    with get_conn() as c:
        return c.execute("DELETE FROM processo_leituras WHERE origem = 'auto' AND ts_ms < ?", (corte,)).rowcount
