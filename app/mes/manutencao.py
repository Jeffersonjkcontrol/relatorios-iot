"""Manutenção de máquinas e moldes (módulo Manutenção).

ORDEM DE SERVIÇO (OS) = um pedido de manutenção de uma máquina ou de um molde:
  corretiva (quebrou), preventiva (do plano) ou melhoria. Qualquer um com a
  permissão Apontar abre (o operador pede); quem tem a permissão Manutenção
  inicia, conclui (o que foi feito, a causa, as peças) ou cancela. A corretiva
  aberta com a máquina parada já fica ligada àquela parada.

PLANO DE PREVENTIVA da máquina = a cada N dias, com uma lista de tarefas que
  vira o checklist da OS. Na extrusora, também a cada N horas de rosca e/ou N kg
  extrudados (da produção gravada minuto a minuto): vence o que chegar primeiro, e a
  data da próxima sai do ritmo dos últimos 14 dias. Concluir a OS do plano marca o
  plano como feito. O
  molde continua com a preventiva por batidas (cadastro do molde); concluir a
  OS preventiva do molde zera a contagem, e registrar a preventiva pelo
  cadastro do molde também deixa a OS no histórico.

INDICADORES vêm das PARADAS (automáticas) cujo motivo conta como falha de
  máquina — a lista é escolhida na tela; até alguém escolher, vale a sugestão
  pelo nome e pela categoria do motivo (mecânica, elétrica, manutenção...):
  - falhas: paradas de falha que começaram no período;
  - MTTR: duração média dessas paradas já encerradas (tempo até voltar);
  - MTBF: tempo em operação ÷ falhas, com o tempo em operação na mesma base do
    OEE (tempo planejado menos as paradas e o setup).

As tabelas existem sempre; a licença só decide se as telas e rotas aparecem.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import unicodedata

from app.cadastros import motivos_info, resolve_map
from app.mes import cadastros, config, eventos, producao, tempo
from app.mes import db as banco
from app.mes.db import agora_ms, get_conn

DIA_MS = 86_400_000
TIPOS = {"corretiva": "Corretiva", "preventiva": "Preventiva", "melhoria": "Melhoria"}
PRIORIDADES = {"urgente": "Urgente", "alta": "Alta", "normal": "Normal", "baixa": "Baixa"}
SITUACOES = {"aberta": "Aberta", "em_andamento": "Em andamento", "concluida": "Concluída", "cancelada": "Cancelada"}
ABERTAS = ("aberta", "em_andamento")
CAUSAS = ("mecânica", "elétrica", "hidráulica", "pneumática", "molde", "desgaste", "operação", "outra")
CHAVE_FALHAS = "manut_motivos_falha"          # config: JSON com os códigos de parada que são falha
_PALAVRAS_FALHA = ("manut", "mecan", "eletr", "hidraul", "pneum", "quebr", "falha", "defeito", "vazament")
_ORDEM_PRIORIDADE = "CASE o.prioridade WHEN 'urgente' THEN 0 WHEN 'alta' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END"
ATENCAO_MAX_DIAS = 7                          # plano por dias: avisar com 10% do intervalo, no máximo 7 dias antes
ATENCAO_USO = 0.9                             # por horas de rosca ou kg: avisar a partir de 90% do intervalo
RITMO_USO_DIAS = 14                           # ritmo de uso (h/dia, kg/dia) que estima a data da próxima
                                              # (máquina com menos tempo de coleta: os dias que tem, mínimo 1)
HORAS_MAX, KG_MAX = 200_000, 100_000_000
USO_CACHE_MS = 5 * 60_000                     # a soma de um ano de minutos leva ~0,2 s; os alertas pedem a cada 30 s
_uso_cache: dict[tuple, tuple[int, tuple]] = {}


# ------------------------------------------------------------------ apoio
def _texto(valor, rotulo: str, maximo: int, obrigatorio: bool = False, minimo: int = 3) -> str:
    s = str(valor or "").strip()
    if obrigatorio and len(s) < minimo:
        raise ValueError(f"Informe {rotulo}.")
    if len(s) > maximo:
        raise ValueError(f"{rotulo[0].upper() + rotulo[1:]} muito longo(a) (máx. {maximo}).")
    return s


def _instante(valor, rotulo: str, padrao: int | None = None) -> int | None:
    """Epoch ms, texto de data/hora local ou vazio (= padrão). Nunca no futuro."""
    if valor is None or str(valor).strip() == "":
        return padrao
    try:
        ms = int(valor) if isinstance(valor, (int, float)) else tempo.parse_local(str(valor))
    except ValueError:
        raise ValueError(f"{rotulo}: data/hora inválida.")
    if ms > agora_ms() + 5 * 60_000:
        raise ValueError(f"{rotulo} não pode estar no futuro.")
    return ms


def _sem_acento(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


def _id(valor) -> int | None:
    if valor in (None, ""):
        return None
    try:
        return int(valor)
    except (TypeError, ValueError):
        raise ValueError("Identificador inválido.")


# ------------------------------------------------------------ motivos de falha
def _sugeridos(legenda: dict[str, dict]) -> set[str]:
    return {cod for cod, i in legenda.items() if i["classe"] == "parada"
            and any(p in _sem_acento(f"{i['nome']} {i.get('categoria', '')}") for p in _PALAVRAS_FALHA)}


def motivos_falha(legenda: dict[str, dict] | None = None) -> tuple[set[str], bool]:
    """(códigos de parada que contam como falha de máquina, se alguém definiu a lista).
    Sem definição, vale a sugestão pelo nome e pela categoria do motivo."""
    legenda = motivos_info() if legenda is None else legenda
    bruto = config.get(CHAVE_FALHAS, "")
    if bruto:
        try:
            return {str(x) for x in json.loads(bruto)}, True
        except (ValueError, TypeError):
            pass
    return _sugeridos(legenda), False


def listar_motivos_falha() -> dict:
    """Motivos de parada não planejada da legenda, com a marca de falha."""
    legenda = motivos_info()
    falha, definido = motivos_falha(legenda)
    sugeridos = _sugeridos(legenda)
    motivos = [{"codigo": cod, "nome": i["nome"], "categoria": i["categoria"], "cor": i["cor"],
                "falha": cod in falha, "sugerido": cod in sugeridos}
               for cod, i in legenda.items() if i["classe"] == "parada"]
    return {"definido": definido, "motivos": sorted(motivos, key=lambda m: m["nome"].lower())}


def salvar_motivos_falha(codigos) -> list[str]:
    if not isinstance(codigos, list):
        raise ValueError("Envie a lista de códigos de parada que contam como falha.")
    legenda = motivos_info()
    lista = sorted({str(c).strip() for c in codigos if str(c).strip()})
    fora = [c for c in lista if c not in legenda or legenda[c]["classe"] != "parada"]
    if fora:
        raise ValueError(f"Código(s) que não são parada não planejada na legenda: {', '.join(fora)}.")
    config.set_(CHAVE_FALHAS, json.dumps(lista))
    return lista


# ------------------------------------------------------------------ indicadores
def indicadores(ini_ms: int, fim_ms: int, maquina_id: int | None = None) -> dict:
    """Falhas, tempo parado por falha, MTTR e MTBF por máquina e no geral."""
    ate = min(fim_ms, agora_ms())
    legenda = motivos_info()
    falha, definido = motivos_falha(legenda)
    base = {m["id"]: m for m in producao.oee(ini_ms, fim_ms, maquina_id)["maquinas"]}
    with get_conn() as c:
        linhas = producao._paradas_no_periodo(c, ini_ms, ate, maquina_id)
        abertas = {r[0]: r[1] for r in c.execute(
            "SELECT maquina_id, COUNT(*) FROM manut_os WHERE situacao IN ('aberta', 'em_andamento') "
            "AND maquina_id IS NOT NULL GROUP BY maquina_id")}
        concluidas = {r[0]: r[1] for r in c.execute(
            "SELECT maquina_id, COUNT(*) FROM manut_os WHERE situacao = 'concluida' AND fim_ms >= ? AND fim_ms < ? "
            "AND maquina_id IS NOT NULL GROUP BY maquina_id", (ini_ms, ate))}
    por: dict[int, dict] = {}
    motivos: dict[str, dict] = {}
    sem_motivo = 0
    for p in linhas:
        comecou = p["inicio_ms"] >= ini_ms
        if p["motivo_codigo"] is None:
            sem_motivo += comecou
            continue
        if p["motivo_codigo"] not in falha:
            continue
        fim = p["fim_ms"] if p["fim_ms"] is not None else ate
        dur = max(0, min(fim, ate) - max(p["inicio_ms"], ini_ms)) / 1000
        d = por.setdefault(p["maquina_id"], {"falhas": 0, "parado_s": 0.0, "reparos": []})
        d["parado_s"] += dur
        if comecou:
            d["falhas"] += 1
            if p["fim_ms"] is not None:
                d["reparos"].append((p["fim_ms"] - p["inicio_ms"]) / 1000)
            nome = legenda.get(p["motivo_codigo"], {}).get("nome") or f"Código {p['motivo_codigo']}"
            ag = motivos.setdefault(p["motivo_codigo"], {"codigo": p["motivo_codigo"], "nome": nome,
                                                          "ocorrencias": 0, "tempo_s": 0.0})
            ag["ocorrencias"] += 1
            ag["tempo_s"] += dur

    linhas_out, soma_op, soma_falhas, reparos, soma_parado = [], 0.0, 0, [], 0.0
    for mid, m in base.items():
        d = por.get(mid, {"falhas": 0, "parado_s": 0.0, "reparos": []})
        if not (m["pecas"] or d["falhas"] or d["parado_s"] or abertas.get(mid)):
            continue                                       # não estava programada e não falhou
        operando = max(0.0, m["planejado_s"] - m["parado_s"])
        item = {
            "maquina_id": mid, "codigo": m["codigo"], "maquina": m["nome"],
            "falhas": d["falhas"], "parado_falha_s": round(d["parado_s"]),
            "pct_falha": round(d["parado_s"] / m["planejado_s"] * 100, 1) if m["planejado_s"] else None,
            "operando_s": round(operando),
            "mttr_s": round(sum(d["reparos"]) / len(d["reparos"])) if d["reparos"] else None,
            "mtbf_s": round(operando / d["falhas"]) if d["falhas"] else None,
            "os_abertas": abertas.get(mid, 0), "os_concluidas": concluidas.get(mid, 0),
        }
        linhas_out.append(item)
        soma_op += operando
        soma_falhas += d["falhas"]
        soma_parado += d["parado_s"]
        reparos += d["reparos"]
    pareto = sorted(motivos.values(), key=lambda x: -x["tempo_s"])
    for x in pareto:
        x["tempo_s"] = round(x["tempo_s"])
    return {
        "geral": {"falhas": soma_falhas, "parado_falha_s": round(soma_parado),
                  "mttr_s": round(sum(reparos) / len(reparos)) if reparos else None,
                  "mtbf_s": round(soma_op / soma_falhas) if soma_falhas else None,
                  "operando_s": round(soma_op), "paradas_sem_motivo": sem_motivo,
                  "motivos_falha": len(falha), "motivos_definidos": definido},
        "maquinas": sorted(linhas_out, key=lambda i: (-i["falhas"], -i["parado_falha_s"], i["maquina"].lower())),
        "motivos": pareto,
    }


def falhas_sem_os(ini_ms: int, fim_ms: int, limite: int = 60) -> list[dict]:
    """Paradas de falha do período que ainda não têm OS (para abrir a corretiva)."""
    legenda = motivos_info()
    falha, _ = motivos_falha(legenda)
    if not falha:
        return []
    marcas = ",".join("?" * len(falha))
    with get_conn() as c:
        rows = c.execute(f"""
            SELECT p.id, p.maquina_id, p.inicio_ms, p.fim_ms, p.motivo_codigo, q.nome AS maquina, o.numero AS ordem
            FROM paradas p JOIN maquinas q ON q.id = p.maquina_id LEFT JOIN ordens o ON o.id = p.ordem_id
            WHERE q.ativo = 1 AND p.inicio_ms >= ? AND p.inicio_ms < ? AND p.motivo_codigo IN ({marcas})
              AND NOT EXISTS (SELECT 1 FROM manut_os s WHERE s.parada_id = p.id AND s.situacao != 'cancelada')
            ORDER BY p.inicio_ms DESC LIMIT ?""", (ini_ms, fim_ms, *sorted(falha), int(limite))).fetchall()
    agora = agora_ms()
    return [{"parada_id": r["id"], "maquina_id": r["maquina_id"], "maquina": r["maquina"], "inicio_ms": r["inicio_ms"],
             "fim_ms": r["fim_ms"], "em_andamento": r["fim_ms"] is None,
             "duracao_s": round(((r["fim_ms"] or agora) - r["inicio_ms"]) / 1000),
             "motivo": legenda.get(r["motivo_codigo"], {}).get("nome") or f"Código {r['motivo_codigo']}",
             "ordem": r["ordem"]} for r in rows]


# ---------------------------------------------------------------- planos
def _uso(c: sqlite3.Connection, maquina_id: int, ini_ms: int, fim_ms: int) -> tuple[float, float]:
    """(horas de rosca, kg) da extrusora em [ini, fim): os minutos gravados com rotação
    (rosca em vazio e parada não entram) e o kg deles, refugo incluído."""
    r = c.execute("SELECT COALESCE(SUM(CASE WHEN rotacoes > 0 THEN segundos END), 0) AS s, "
                  "COALESCE(SUM(pecas), 0) AS kg FROM contagens WHERE maquina_id = ? AND ref_ms >= ? AND ref_ms < ? "
                  "AND rotacoes IS NOT NULL", (maquina_id, ini_ms, fim_ms)).fetchone()
    return r["s"] / 3600, float(r["kg"])


def _ritmo(c: sqlite3.Connection, maquina_id: int, agora: int) -> tuple[float, float]:
    """(h/dia, kg/dia) dos últimos 14 dias. Se a coleta da máquina começou depois, conta
    só os dias que ela tem (no mínimo 1): senão a instalação nova estima a próxima longe demais."""
    ini = agora - RITMO_USO_DIAS * DIA_MS
    h, kg = _uso(c, maquina_id, ini, agora)
    primeira = c.execute("SELECT MIN(ref_ms) AS m FROM contagens WHERE maquina_id = ? AND ref_ms >= ? AND ref_ms < ? "
                         "AND rotacoes IS NOT NULL", (maquina_id, ini, agora)).fetchone()["m"]
    antes = primeira is not None and c.execute(
        "SELECT 1 FROM contagens WHERE maquina_id = ? AND ref_ms < ? AND rotacoes IS NOT NULL LIMIT 1",
        (maquina_id, ini)).fetchone()
    dias = RITMO_USO_DIAS if primeira is None or antes else max(1.0, (agora - primeira) / DIA_MS)
    return h / dias, kg / dias


def _uso_do_plano(c: sqlite3.Connection, p: dict, agora: int) -> tuple[tuple[float, float], tuple[float, float]]:
    """(horas, kg) desde a última preventiva e o ritmo por dia (h/dia, kg/dia). Guardado
    por 5 minutos: a preventiva não precisa do último minuto."""
    desde = p["ultima_ms"] or p["criado_ms"]
    chave = (str(banco.DB_PATH), p["maquina_id"], desde)
    guardado = _uso_cache.get(chave)
    if guardado and 0 <= agora - guardado[0] < USO_CACHE_MS:
        return guardado[1]
    out = (_uso(c, p["maquina_id"], desde, agora), _ritmo(c, p["maquina_id"], agora))
    if len(_uso_cache) > 1000:
        _uso_cache.clear()
    _uso_cache[chave] = (agora, out)
    return out


def _situacao_plano(p: dict, agora: int, uso: tuple[float, float] | None = None,
                    ritmo: tuple[float, float] | None = None) -> dict:
    """Situação do plano pelo que vencer primeiro: dias e, na extrusora, horas de rosca
    e kg desde a última (`uso`). A data da próxima por horas/kg sai do ritmo por dia."""
    intervalo = p["intervalo_dias"] * DIA_MS
    base = p["ultima_ms"] or p["criado_ms"]
    proxima = base + intervalo
    aviso = min(intervalo * 0.1, ATENCAO_MAX_DIAS * DIA_MS)
    situacao = "vencida" if agora >= proxima else "atencao" if agora >= proxima - aviso else "ok"
    out = {"proxima_ms": proxima, "situacao": situacao, "pct": round((agora - base) / intervalo * 100, 1),
           "dias_para": round((proxima - agora) / DIA_MS, 1), "vence_por": "dias", "proxima_por": "dias",
           "horas_desde": None, "kg_desde": None}
    peso = {"ok": 0, "atencao": 1, "vencida": 2}
    for i, (chave, campo) in enumerate((("horas", "intervalo_horas"), ("kg", "intervalo_kg"))):
        limite = p.get(campo)
        if not limite or uso is None:
            continue
        feito = uso[i]
        out[f"{chave}_desde"] = round(feito, 1)
        pct = round(feito / limite * 100, 1)
        sit = "vencida" if feito >= limite else "atencao" if feito >= limite * ATENCAO_USO else "ok"
        por_dia = ritmo[i] if ritmo else 0
        dias = 0.0 if feito >= limite else (limite - feito) / por_dia if por_dia > 0 else None
        # vale o que estiver mais perto: a situação pior; empate, a data mais cedo
        mais_cedo = dias is not None and dias < out["dias_para"]
        if peso[sit] > peso[out["situacao"]] or (peso[sit] == peso[out["situacao"]] and mais_cedo):
            out["situacao"], out["vence_por"] = sit, chave
        out["pct"] = max(out["pct"], pct)
        if mais_cedo:
            out["dias_para"] = round(dias, 1)
            out["proxima_ms"] = int(agora + dias * DIA_MS)
            out["proxima_por"] = chave             # estimada pelo ritmo de uso
    return out


def _tarefas_de(texto: str) -> list[str]:
    return [t.strip(" -•\t") for t in (texto or "").splitlines() if t.strip(" -•\t")]


def listar_planos(maquina_id: int | None = None, so_ativos: bool = False, agora: int | None = None) -> list[dict]:
    agora = agora or agora_ms()
    filtro, args = [], []
    if maquina_id:
        filtro.append("p.maquina_id = ?")
        args.append(maquina_id)
    if so_ativos:
        filtro.append("p.ativo = 1 AND q.ativo = 1")
    where = ("WHERE " + " AND ".join(filtro)) if filtro else ""
    with get_conn() as c:
        rows = c.execute(f"""
            SELECT p.*, q.codigo AS maquina_codigo, q.nome AS maquina, q.tipo AS maquina_tipo,
                   (SELECT s.id FROM manut_os s WHERE s.plano_id = p.id AND s.situacao IN ('aberta', 'em_andamento')
                     ORDER BY s.id DESC LIMIT 1) AS os_aberta,
                   (SELECT COUNT(*) FROM manut_os s WHERE s.plano_id = p.id AND s.situacao = 'concluida') AS feitas
            FROM manut_planos p JOIN maquinas q ON q.id = p.maquina_id {where}
            ORDER BY q.nome COLLATE NOCASE, p.nome COLLATE NOCASE""", args).fetchall()
    out = []
    with get_conn() as c:
        for r in rows:
            p = dict(r)
            p["lista_tarefas"] = _tarefas_de(p["tarefas"])
            uso = ritmo = None
            if p.get("intervalo_horas") or p.get("intervalo_kg"):
                uso, ritmo = _uso_do_plano(c, p, agora)
            p.update(_situacao_plano(p, agora, uso, ritmo))
            out.append(p)
    return out


def obter_plano(pid: int) -> dict | None:
    return next((p for p in listar_planos() if p["id"] == pid), None)


def salvar_plano(dados: dict) -> int:
    pid = _id(dados.get("id"))
    maquina = None
    if dados.get("maquina_id"):
        maquina = cadastros.obter_maquina(_id(dados["maquina_id"]))
    elif str(dados.get("maquina") or "").strip():
        maquina = cadastros.obter_maquina_por_codigo(str(dados["maquina"]).strip())
    if not maquina:
        raise ValueError("Escolha a máquina do plano.")
    nome = _texto(dados.get("nome"), "o nome do plano (ex.: Lubrificação geral)", 80, obrigatorio=True)
    try:
        intervalo = int(dados.get("intervalo_dias") or 0)
    except (TypeError, ValueError):
        raise ValueError("Intervalo inválido: informe de quantos em quantos dias.")
    if not 1 <= intervalo <= 3650:
        raise ValueError("O intervalo deve ser de 1 a 3650 dias.")
    uso: dict[str, float | None] = {}
    for campo, rotulo, maximo in (("intervalo_horas", "Horas de rosca", HORAS_MAX),
                                  ("intervalo_kg", "Kg extrudados", KG_MAX)):
        if campo not in dados:
            continue
        valor = cadastros._decimal(dados.get(campo), rotulo)
        if valor is not None and not 0 < valor <= maximo:
            teto = f"{maximo:,}".replace(",", ".")
            raise ValueError(f"{rotulo}: informe mais que 0 e até {teto} (vazio = não usa).")
        uso[campo] = valor
    if any(uso.values()) and (maquina.get("tipo") or "injetora") != "extrusora":
        raise ValueError("Horas de rosca e kg valem só para extrusora: na injetora, o plano conta por dias.")
    tarefas = _tarefas_de(str(dados.get("tarefas") or ""))
    if len(tarefas) > 60 or any(len(t) > 200 for t in tarefas):
        raise ValueError("Checklist muito longo: até 60 tarefas de até 200 caracteres.")
    ultima = _instante(dados.get("ultima_ms") if dados.get("ultima_ms") not in (None, "") else dados.get("ultima"),
                       "Última preventiva")
    ativo = 0 if dados.get("ativo") in (False, 0, "0", "false") else 1
    agora = agora_ms()
    try:
        with get_conn() as c:
            if pid is None:
                existe = c.execute("SELECT id FROM manut_planos WHERE maquina_id = ? AND nome = ? COLLATE NOCASE",
                                   (maquina["id"], nome)).fetchone()
                pid = existe["id"] if existe else None
            if pid is None:
                return c.execute(
                    "INSERT INTO manut_planos (maquina_id, nome, intervalo_dias, intervalo_horas, intervalo_kg, tarefas, "
                    "ultima_ms, ativo, criado_ms, atualizado_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (maquina["id"], nome, intervalo, uso.get("intervalo_horas"), uso.get("intervalo_kg"),
                     "\n".join(tarefas), ultima, ativo, agora, agora)).lastrowid
            atual = c.execute("SELECT ultima_ms, tarefas, intervalo_horas, intervalo_kg FROM manut_planos WHERE id = ?",
                              (pid,)).fetchone()
            if not atual:
                raise LookupError("Plano não encontrado.")
            horas = uso["intervalo_horas"] if "intervalo_horas" in uso else atual["intervalo_horas"]
            kg = uso["intervalo_kg"] if "intervalo_kg" in uso else atual["intervalo_kg"]
            if (horas or kg) and (maquina.get("tipo") or "injetora") != "extrusora":
                raise ValueError("Horas de rosca e kg valem só para extrusora: na injetora, o plano conta por dias.")
            # o que não veio fica como está (checklist, data da última, horas e kg)
            c.execute("UPDATE manut_planos SET maquina_id = ?, nome = ?, intervalo_dias = ?, intervalo_horas = ?, "
                      "intervalo_kg = ?, tarefas = ?, ultima_ms = ?, ativo = ?, atualizado_ms = ? WHERE id = ?",
                      (maquina["id"], nome, intervalo, horas, kg,
                       "\n".join(tarefas) if "tarefas" in dados else atual["tarefas"],
                       ultima if ultima is not None else atual["ultima_ms"], ativo, agora, pid))
            return pid
    except sqlite3.IntegrityError:
        raise ValueError(f"Já existe um plano '{nome}' para esta máquina.")


def excluir_plano(pid: int) -> None:
    with get_conn() as c:
        if c.execute("DELETE FROM manut_planos WHERE id = ?", (pid,)).rowcount == 0:
            raise LookupError("Plano não encontrado.")


def preventivas(agora: int | None = None) -> list[dict]:
    """Planos ativos das máquinas (por dias; na extrusora, também por horas de rosca e kg)
    e preventivas dos moldes (por batidas), juntos."""
    from app.mes import previsao
    agora = agora or agora_ms()
    out = []
    for p in listar_planos(so_ativos=True, agora=agora):
        out.append({"origem": "maquina", "id": p["id"], "alvo": p["maquina"], "maquina_id": p["maquina_id"],
                    "nome": p["nome"], "situacao": p["situacao"], "pct": p["pct"], "proxima_ms": p["proxima_ms"],
                    "dias_para": p["dias_para"], "ultima_ms": p["ultima_ms"], "intervalo_dias": p["intervalo_dias"],
                    "intervalo_horas": p["intervalo_horas"], "intervalo_kg": p["intervalo_kg"],
                    "horas_desde": p["horas_desde"], "kg_desde": p["kg_desde"], "vence_por": p["vence_por"],
                    "proxima_por": p["proxima_por"],
                    "tarefas": len(p["lista_tarefas"]), "os_aberta": p["os_aberta"]})
    with get_conn() as c:
        abertas_molde = {r[0]: r[1] for r in c.execute(
            "SELECT molde_id, MAX(id) FROM manut_os WHERE molde_id IS NOT NULL AND tipo = 'preventiva' "
            "AND situacao IN ('aberta', 'em_andamento') GROUP BY molde_id")}
    for m in cadastros.listar_moldes(so_ativos=True):
        if not m.get("manut_intervalo_ciclos"):
            continue
        s = previsao.preventiva(m)
        out.append({"origem": "molde", "id": m["id"], "alvo": f"{m['codigo']} — {m['descricao']}", "molde_id": m["id"],
                    "nome": "Preventiva por batidas", "situacao": s["situacao"], "pct": s["pct"],
                    "batidas_desde": s["batidas_desde"], "intervalo_ciclos": m["manut_intervalo_ciclos"],
                    "faltam": s["faltam"], "os_aberta": abertas_molde.get(m["id"])})
    peso = {"vencida": 0, "atencao": 1, "ok": 2}
    return sorted(out, key=lambda x: (peso.get(x["situacao"], 3), -(x["pct"] or 0)))


# ------------------------------------------------------------------ OS
_SQL_OS = """
    SELECT o.*, q.codigo AS maquina_codigo, q.nome AS maquina, m.codigo AS molde_codigo, m.descricao AS molde_descricao,
           pl.nome AS plano, pa.inicio_ms AS parada_inicio_ms, pa.fim_ms AS parada_fim_ms,
           pa.motivo_codigo AS parada_motivo
    FROM manut_os o LEFT JOIN maquinas q ON q.id = o.maquina_id LEFT JOIN moldes m ON m.id = o.molde_id
    LEFT JOIN manut_planos pl ON pl.id = o.plano_id LEFT JOIN paradas pa ON pa.id = o.parada_id
"""


def _publica(r, legenda: dict | None = None) -> dict:
    o = dict(r)
    o["tarefas"] = json.loads(o["tarefas"]) if o.get("tarefas") else []
    o["tipo_nome"] = TIPOS[o["tipo"]]
    o["situacao_nome"] = SITUACOES[o["situacao"]]
    o["prioridade_nome"] = PRIORIDADES[o["prioridade"]]
    o["alvo"] = " · ".join(x for x in (o.get("maquina"), o.get("molde_codigo") and f"molde {o['molde_codigo']}") if x)
    o["atendimento_s"] = round((o["fim_ms"] - o["inicio_ms"]) / 1000) \
        if o["situacao"] == "concluida" and o["inicio_ms"] and o["fim_ms"] else None
    if o.get("parada_motivo") is not None or o.get("parada_inicio_ms"):
        legenda = motivos_info() if legenda is None else legenda
        o["parada_motivo_nome"] = producao.descrever_motivo(o.get("parada_motivo"), legenda)["nome"]
    return o


def _evento(o: dict) -> dict:
    return {"os": o["id"], "tipo": o["tipo"], "situacao": o["situacao"], "prioridade": o["prioridade"],
            "maquina": o.get("maquina_codigo"), "molde": o.get("molde_codigo"), "plano": o.get("plano"),
            "problema": o["problema"], "solicitante": o["solicitante"], "responsavel": o["responsavel"],
            "aberta_ms": o["aberta_ms"], "inicio_ms": o["inicio_ms"], "fim_ms": o["fim_ms"], "causa": o["causa"],
            "servico": o["servico"], "pecas": o["pecas"], "parada_id": o["parada_id"]}


def _obter(c, oid: int) -> dict:
    r = c.execute(_SQL_OS + " WHERE o.id = ?", (oid,)).fetchone()
    if not r:
        raise LookupError(f"OS {oid} não encontrada.")
    return _publica(r)


def obter_os(oid: int) -> dict:
    with get_conn() as c:
        return _obter(c, oid)


def listar_os(situacao: str = "abertas", ini_ms: int | None = None, fim_ms: int | None = None,
              maquina_id: int | None = None, molde_id: int | None = None, limite: int = 500) -> list[dict]:
    """abertas (todas, sem período) | encerradas (concluídas e canceladas no período) | todas (as duas)."""
    filtros, args = [], []
    abertas = "o.situacao IN ('aberta', 'em_andamento')"
    encerradas = "(o.situacao IN ('concluida', 'cancelada') AND o.fim_ms >= ? AND o.fim_ms < ?)"
    if situacao == "abertas":
        filtros.append(abertas)
    elif situacao in ("encerradas", "todas"):
        if ini_ms is None or fim_ms is None:
            raise ValueError("Informe o período.")
        filtros.append(encerradas if situacao == "encerradas" else f"({abertas} OR {encerradas})")
        args += [ini_ms, fim_ms]
    else:
        raise ValueError("Situação inválida: use abertas, encerradas ou todas.")
    if maquina_id:
        filtros.append("o.maquina_id = ?")
        args.append(maquina_id)
    if molde_id:
        filtros.append("o.molde_id = ?")
        args.append(molde_id)
    ordem = f"{_ORDEM_PRIORIDADE}, o.aberta_ms" if situacao == "abertas" else "COALESCE(o.fim_ms, o.aberta_ms) DESC"
    legenda = motivos_info()
    with get_conn() as c:
        rows = c.execute(_SQL_OS + f" WHERE {' AND '.join(filtros)} ORDER BY {ordem} LIMIT {int(limite)}",
                         args).fetchall()
    return [_publica(r, legenda) for r in rows]


def _resolver_alvo(c, dados: dict) -> tuple[dict | None, dict | None]:
    maquina = molde = None
    if dados.get("maquina_id"):
        maquina = cadastros.obter_maquina(_id(dados["maquina_id"]))
        if not maquina:
            raise ValueError("Máquina não encontrada.")
    elif str(dados.get("maquina") or "").strip():
        maquina = cadastros.obter_maquina_por_codigo(str(dados["maquina"]).strip())
        if not maquina:
            raise ValueError(f"Máquina '{dados['maquina']}' não encontrada.")
    if dados.get("molde_id"):
        molde = cadastros.obter_molde(_id(dados["molde_id"]))
        if not molde:
            raise ValueError("Molde não encontrado.")
    elif str(dados.get("molde") or dados.get("molde_codigo") or "").strip():
        cod = str(dados.get("molde") or dados.get("molde_codigo")).strip()
        molde = cadastros.obter_molde_por_codigo(cod)
        if not molde:
            raise ValueError(f"Molde '{cod}' não encontrado.")
    return maquina, molde


def abrir_os(dados: dict, usuario: str) -> dict:
    tipo = str(dados.get("tipo") or "corretiva").strip()
    if tipo not in TIPOS:
        raise ValueError("Tipo inválido: corretiva, preventiva ou melhoria.")
    prioridade = str(dados.get("prioridade") or "normal").strip()
    if prioridade not in PRIORIDADES:
        raise ValueError("Prioridade inválida: urgente, alta, normal ou baixa.")
    with get_conn() as c:
        maquina, molde = _resolver_alvo(c, dados)
        plano = parada = None
        tarefas = None
        problema = str(dados.get("problema") or "").strip()
        if dados.get("plano_id"):
            plano = c.execute("SELECT * FROM manut_planos WHERE id = ?", (_id(dados["plano_id"]),)).fetchone()
            if not plano:
                raise ValueError("Plano de preventiva não encontrado.")
            aberta = c.execute("SELECT id FROM manut_os WHERE plano_id = ? AND situacao IN ('aberta', 'em_andamento')",
                               (plano["id"],)).fetchone()
            if aberta:
                raise ValueError(f"Este plano já tem a OS {aberta['id']} aberta.")
            tipo, maquina = "preventiva", cadastros.obter_maquina(plano["maquina_id"])
            problema = problema or f"Preventiva: {plano['nome']}"
            tarefas = [{"tarefa": t, "feita": False} for t in _tarefas_de(plano["tarefas"])]
        if dados.get("parada_id"):
            parada = c.execute("SELECT * FROM paradas WHERE id = ?", (_id(dados["parada_id"]),)).fetchone()
            if not parada:
                raise ValueError("Parada não encontrada.")
            if maquina and maquina["id"] != parada["maquina_id"]:
                raise ValueError("A parada é de outra máquina.")
            maquina = maquina or cadastros.obter_maquina(parada["maquina_id"])
        if not maquina and not molde:
            raise ValueError("Informe a máquina ou o molde da OS.")
        if tipo == "preventiva" and molde and not plano:
            aberta = c.execute("SELECT id FROM manut_os WHERE molde_id = ? AND tipo = 'preventiva' "
                               "AND situacao IN ('aberta', 'em_andamento')", (molde["id"],)).fetchone()
            if aberta:
                raise ValueError(f"O molde já tem a OS preventiva {aberta['id']} aberta.")
            problema = problema or f"Preventiva do molde {molde['codigo']} (por batidas)"
        if tipo == "corretiva" and maquina and not parada:
            # máquina parada agora: a OS fica ligada a essa parada (o MTTR vem dela)
            parada = c.execute("SELECT * FROM paradas WHERE maquina_id = ? AND fim_ms IS NULL ORDER BY inicio_ms DESC "
                               "LIMIT 1", (maquina["id"],)).fetchone()
        if parada:
            ja = c.execute("SELECT id FROM manut_os WHERE parada_id = ? AND situacao != 'cancelada'",
                           (parada["id"],)).fetchone()
            if ja and dados.get("parada_id"):
                raise ValueError(f"Esta parada já tem a OS {ja['id']}.")
            if ja:
                parada = None                              # a parada em curso já tem OS: abre sem ligar
        problema = _texto(problema, "o problema (o que está acontecendo)", 1000, obrigatorio=True)
        agora = agora_ms()
        oid = c.execute(
            "INSERT INTO manut_os (tipo, maquina_id, molde_id, plano_id, parada_id, prioridade, situacao, problema, "
            "solicitante, aberta_ms, tarefas, observacao, atualizado_ms) VALUES (?, ?, ?, ?, ?, ?, 'aberta', ?, ?, ?, ?, ?, ?)",
            (tipo, maquina["id"] if maquina else None, molde["id"] if molde else None, plano["id"] if plano else None,
             parada["id"] if parada else None, prioridade, problema,
             _texto(dados.get("solicitante") or usuario, "o solicitante", 80), agora,
             json.dumps(tarefas, ensure_ascii=False) if tarefas else None,
             _texto(dados.get("observacao"), "a observação", 1000), agora)).lastrowid
        o = _obter(c, oid)
        eventos.publicar(c, "manutencao.os_aberta", _evento(o))
        return o


def _tarefas_marcadas(atual: list[dict], novas) -> list[dict]:
    """Aceita a lista [{tarefa, feita}] ou só os índices feitos; não deixa trocar o texto do plano."""
    if novas is None:
        return atual
    if isinstance(novas, list) and all(isinstance(x, int) for x in novas):
        feitas = set(novas)
        return [{**t, "feita": i in feitas} for i, t in enumerate(atual)]
    if isinstance(novas, list) and all(isinstance(x, dict) for x in novas):
        por_texto = {str(x.get("tarefa")): bool(x.get("feita")) for x in novas}
        return [{**t, "feita": por_texto.get(t["tarefa"], t["feita"])} for t in atual]
    raise ValueError("Checklist inválido.")


def atualizar_os(oid: int, dados: dict, usuario: str) -> dict:
    """Edita os campos da OS (não muda a situação). OS cancelada não se edita."""
    with get_conn() as c:
        o = _obter(c, oid)
        if o["situacao"] == "cancelada":
            raise ValueError("OS cancelada não pode ser editada.")
        campos = {}
        if "problema" in dados:
            campos["problema"] = _texto(dados["problema"], "o problema", 1000, obrigatorio=True)
        if "prioridade" in dados:
            if dados["prioridade"] not in PRIORIDADES:
                raise ValueError("Prioridade inválida.")
            campos["prioridade"] = dados["prioridade"]
        for chave, rotulo, maximo in (("responsavel", "o responsável", 80), ("causa", "a causa", 80),
                                      ("servico", "o serviço feito", 2000), ("pecas", "as peças usadas", 1000),
                                      ("observacao", "a observação", 1000)):
            if chave in dados:
                campos[chave] = _texto(dados[chave], rotulo, maximo)
        if o["situacao"] == "concluida" and "servico" in campos and not campos["servico"]:
            raise ValueError("OS concluída precisa do serviço feito.")
        if "tarefas" in dados:
            campos["tarefas"] = json.dumps(_tarefas_marcadas(o["tarefas"], dados["tarefas"]), ensure_ascii=False)
        ini = _instante(dados.get("inicio_ms"), "Início do atendimento", o["inicio_ms"]) if "inicio_ms" in dados else o["inicio_ms"]
        fim = _instante(dados.get("fim_ms"), "Fim do atendimento", o["fim_ms"]) if "fim_ms" in dados else o["fim_ms"]
        if o["situacao"] == "concluida" and ini and fim and fim < ini:
            raise ValueError("O fim do atendimento é antes do início.")
        if ini != o["inicio_ms"]:
            campos["inicio_ms"] = ini
        if o["situacao"] == "concluida" and fim != o["fim_ms"]:
            campos["fim_ms"] = fim
        if campos:
            campos["atualizado_ms"] = agora_ms()
            c.execute(f"UPDATE manut_os SET {', '.join(k + ' = ?' for k in campos)} WHERE id = ?", (*campos.values(), oid))
            if o["situacao"] == "concluida" and "fim_ms" in campos and o["plano_id"]:
                _marcar_plano(c, o["plano_id"])
        return _obter(c, oid)


def iniciar_os(oid: int, dados: dict, usuario: str) -> dict:
    with get_conn() as c:
        o = _obter(c, oid)
        if o["situacao"] != "aberta":
            raise ValueError(f"Só OS aberta pode ser iniciada (esta está {o['situacao_nome'].lower()}).")
        inicio = _instante(dados.get("inicio_ms"), "Início do atendimento", agora_ms())
        if inicio < o["aberta_ms"] - 31 * DIA_MS:
            raise ValueError("Início do atendimento muito antes da abertura da OS.")
        c.execute("UPDATE manut_os SET situacao = 'em_andamento', inicio_ms = ?, responsavel = ?, atualizado_ms = ? "
                  "WHERE id = ?", (inicio, _texto(dados.get("responsavel") or o["responsavel"] or usuario,
                                                  "o responsável", 80), agora_ms(), oid))
        return _obter(c, oid)


def _marcar_plano(c, plano_id: int) -> None:
    """O plano conta a partir da última OS concluída dele."""
    r = c.execute("SELECT MAX(fim_ms) FROM manut_os WHERE plano_id = ? AND situacao = 'concluida'", (plano_id,)).fetchone()
    if r and r[0]:
        c.execute("UPDATE manut_planos SET ultima_ms = ?, atualizado_ms = ? WHERE id = ?", (r[0], agora_ms(), plano_id))


def _zerar_molde(c, molde_id: int) -> None:
    c.execute("UPDATE moldes SET ciclos_ultima_manut = ciclos_acumulados, atualizado_ms = ? WHERE id = ?",
              (agora_ms(), molde_id))


def concluir_os(oid: int, dados: dict, usuario: str) -> dict:
    with get_conn() as c:
        o = _obter(c, oid)
        if o["situacao"] not in ABERTAS:
            raise ValueError(f"Esta OS já está {o['situacao_nome'].lower()}.")
        servico = _texto(dados.get("servico") if dados.get("servico") is not None else o["servico"],
                         "o serviço feito", 2000, obrigatorio=True)
        agora = agora_ms()
        fim = _instante(dados.get("fim_ms"), "Fim do atendimento", agora)
        inicio = _instante(dados.get("inicio_ms"), "Início do atendimento", o["inicio_ms"] or fim)
        if fim < inicio:
            raise ValueError("O fim do atendimento é antes do início.")
        tarefas = _tarefas_marcadas(o["tarefas"], dados.get("tarefas"))
        campos = {
            "situacao": "concluida", "inicio_ms": inicio, "fim_ms": fim, "servico": servico,
            "responsavel": _texto(dados.get("responsavel") or o["responsavel"] or usuario, "o responsável", 80),
            "causa": _texto(dados.get("causa") if dados.get("causa") is not None else o["causa"], "a causa", 80),
            "pecas": _texto(dados.get("pecas") if dados.get("pecas") is not None else o["pecas"], "as peças usadas", 1000),
            "observacao": _texto(dados.get("observacao") if dados.get("observacao") is not None else o["observacao"],
                                 "a observação", 1000),
            "tarefas": json.dumps(tarefas, ensure_ascii=False) if tarefas else None,
            "atualizado_ms": agora,
        }
        c.execute(f"UPDATE manut_os SET {', '.join(k + ' = ?' for k in campos)} WHERE id = ?", (*campos.values(), oid))
        if o["plano_id"]:
            _marcar_plano(c, o["plano_id"])
        if o["tipo"] == "preventiva" and o["molde_id"]:
            _zerar_molde(c, o["molde_id"])
        o = _obter(c, oid)
        eventos.publicar(c, "manutencao.os_concluida", _evento(o))
        return o


def cancelar_os(oid: int, dados: dict, usuario: str) -> dict:
    motivo = _texto(dados.get("motivo"), "o motivo do cancelamento", 300, obrigatorio=True)
    with get_conn() as c:
        o = _obter(c, oid)
        if o["situacao"] not in ABERTAS:
            raise ValueError(f"Esta OS já está {o['situacao_nome'].lower()}.")
        obs = (o["observacao"] + "\n" if o["observacao"] else "") + f"Cancelada por {usuario}: {motivo}"
        c.execute("UPDATE manut_os SET situacao = 'cancelada', fim_ms = ?, observacao = ?, atualizado_ms = ? WHERE id = ?",
                  (agora_ms(), obs[:1500], agora_ms(), oid))
        return _obter(c, oid)


def registrar_preventiva_molde(molde_id: int, usuario: str) -> dict:
    """Preventiva de molde registrada pelo cadastro do molde: zera as batidas e deixa a OS no
    histórico (conclui a OS preventiva aberta do molde, ou cria uma já concluída)."""
    from app.mes import previsao
    molde = cadastros.obter_molde(molde_id)
    if not molde:
        raise ValueError("Molde não encontrado.")
    desde = previsao.preventiva(molde)["batidas_desde"]
    with get_conn() as c:
        aberta = c.execute("SELECT id FROM manut_os WHERE molde_id = ? AND tipo = 'preventiva' "
                           "AND situacao IN ('aberta', 'em_andamento') ORDER BY id DESC LIMIT 1", (molde_id,)).fetchone()
        agora = agora_ms()
        if aberta:
            oid = aberta["id"]
            c.execute("UPDATE manut_os SET situacao = 'concluida', inicio_ms = COALESCE(inicio_ms, ?), fim_ms = ?, "
                      "servico = CASE WHEN servico = '' THEN ? ELSE servico END, "
                      "responsavel = CASE WHEN responsavel = '' THEN ? ELSE responsavel END, atualizado_ms = ? WHERE id = ?",
                      (agora, agora, "Preventiva registrada no cadastro do molde.", usuario, agora, oid))
        else:
            oid = c.execute(
                "INSERT INTO manut_os (tipo, molde_id, prioridade, situacao, problema, solicitante, aberta_ms, responsavel, "
                "inicio_ms, fim_ms, servico, atualizado_ms) VALUES ('preventiva', ?, 'normal', 'concluida', ?, ?, ?, ?, ?, ?, ?, ?)",
                (molde_id, f"Preventiva do molde {molde['codigo']} por batidas ({desde} batidas desde a anterior)",
                 usuario, agora, usuario, agora, agora, "Preventiva registrada no cadastro do molde.", agora)).lastrowid
        _zerar_molde(c, molde_id)
        o = _obter(c, oid)
        eventos.publicar(c, "manutencao.os_concluida", _evento(o))
        return o


# ---------------------------------------------------------------- alertas
def alertas(agora: int | None = None) -> dict:
    """Para a Visão geral: preventivas de máquina vencidas e OS urgentes abertas."""
    agora = agora or agora_ms()
    vencidas = [{"id": p["id"], "maquina": p["maquina"], "nome": p["nome"], "proxima_ms": p["proxima_ms"],
                 "os_aberta": p["os_aberta"], "vence_por": p["vence_por"]}
                for p in listar_planos(so_ativos=True, agora=agora) if p["situacao"] == "vencida"]
    with get_conn() as c:
        urgentes = [{"id": r["id"], "alvo": r["maquina"] or r["molde_codigo"], "problema": r["problema"],
                     "aberta_ms": r["aberta_ms"], "situacao": r["situacao"]}
                    for r in c.execute(_SQL_OS + " WHERE o.situacao IN ('aberta', 'em_andamento') AND o.prioridade = 'urgente' "
                                                 "ORDER BY o.aberta_ms").fetchall()]
    return {"preventivas_vencidas": vencidas, "urgentes": urgentes}


def resumo_abertas() -> dict:
    with get_conn() as c:
        r = c.execute("SELECT COUNT(*) AS n, SUM(situacao = 'em_andamento') AS andamento, "
                      "SUM(prioridade = 'urgente') AS urgentes, MIN(aberta_ms) AS mais_antiga "
                      "FROM manut_os WHERE situacao IN ('aberta', 'em_andamento')").fetchone()
    return {"abertas": r["n"] or 0, "em_andamento": r["andamento"] or 0, "urgentes": r["urgentes"] or 0,
            "mais_antiga_ms": r["mais_antiga"]}


def opcoes() -> dict:
    """Máquinas, moldes e nomes já usados como responsável (para sugerir na tela)."""
    with get_conn() as c:
        maquinas = [dict(r) for r in c.execute("SELECT id, codigo, nome, tipo FROM maquinas WHERE ativo = 1 ORDER BY nome")]
        moldes = [dict(r) for r in c.execute("SELECT id, codigo, descricao FROM moldes WHERE ativo = 1 ORDER BY codigo")]
        usados = [r[0] for r in c.execute("SELECT DISTINCT responsavel FROM manut_os WHERE responsavel != '' "
                                          "AND aberta_ms >= ? ORDER BY responsavel", (agora_ms() - 365 * DIA_MS,))]
    nomes = sorted(set(usados) | set(resolve_map("funcionario").values()), key=str.lower)
    return {"maquinas": maquinas, "moldes": moldes, "responsaveis": nomes, "causas": list(CAUSAS),
            "tipos": TIPOS, "prioridades": PRIORIDADES}


# ------------------------------------------------------------------ CSV
def csv_os(ini_ms: int, fim_ms: int, maquina_id: int | None = None) -> str:
    """OS abertas ou encerradas no período."""
    filtro, args = "", [ini_ms, fim_ms, ini_ms, fim_ms]
    if maquina_id:
        filtro, args = " AND o.maquina_id = ?", args + [maquina_id]
    legenda = motivos_info()
    with get_conn() as c:
        rows = c.execute(_SQL_OS + " WHERE ((o.aberta_ms >= ? AND o.aberta_ms < ?) OR (o.fim_ms >= ? AND o.fim_ms < ?))"
                         + filtro + " ORDER BY o.id", args).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["os", "tipo", "situacao", "prioridade", "maquina", "molde", "plano", "problema", "solicitante", "aberta",
                "responsavel", "inicio", "fim", "atendimento_min", "causa", "servico", "pecas", "parada_inicio",
                "parada_motivo", "tarefas_feitas", "observacao"])
    for r in rows:
        o = _publica(r, legenda)
        w.writerow([o["id"], o["tipo_nome"], o["situacao_nome"], o["prioridade_nome"], o["maquina_codigo"] or "",
                    o["molde_codigo"] or "", o["plano"] or "", o["problema"], o["solicitante"], tempo.fmt(o["aberta_ms"]),
                    o["responsavel"], tempo.fmt(o["inicio_ms"]), tempo.fmt(o["fim_ms"]),
                    "" if o["atendimento_s"] is None else round(o["atendimento_s"] / 60),
                    o["causa"], o["servico"], o["pecas"], tempo.fmt(o["parada_inicio_ms"]),
                    o.get("parada_motivo_nome", ""),
                    f"{sum(t['feita'] for t in o['tarefas'])}/{len(o['tarefas'])}" if o["tarefas"] else "",
                    o["observacao"]])
    return buf.getvalue()
