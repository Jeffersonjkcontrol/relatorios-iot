"""Ferramentas da IA que leem o MES (banco local da fábrica).

Cada ferramenta usa as MESMAS funções que as telas e a API v1 usam, então a IA
dá os mesmos números da tela Fábrica. A IA só recebe as ferramentas:
- do núcleo, quando o MES está ativo nesta instalação;
- dos módulos que a licença libera (em modo consulta também: só lemos);
- que o usuário que pergunta pode ver (ex.: custos só para quem tem a permissão).

Assim a IA "cresce" junto com a licença: liberou o módulo, a ferramenta aparece.

REGRA: nada aqui grava no banco. A IA consulta; quem altera é a pessoa, na tela.
"""
from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from typing import Callable

from app.ai.providers import ToolDef
from app.auth.permissoes import pode
from app.modulos import registro as modulos

LIMITE_CHARS = 14000          # teto do que volta para a IA por chamada (custo de tokens)
_EPOCH_MIN = 10 ** 12         # *_ms acima disto é data (epoch); abaixo, duração
HORA_MS = 3600 * 1000

# Quem abre cada área (as mesmas tuplas das rotas das telas)
VER_GESTAO = ("cadastros", "estoque", "op_planejar", "pedidos", "compras", "custos", "expedicao")
VER_MRP = ("compras", "estoque", "op_planejar", "cadastros")
VER_EXPEDICAO = ("expedicao", "pedidos", "estoque")

STATUS_MAQUINA = {"produzindo": "Produzindo", "parada": "Parada", "ociosa": "Ociosa (sem ciclo recente)",
                  "sem_dados": "Sem dados"}


# ------------------------------------------------------------------ registro
@dataclass
class Ferramenta:
    nome: str
    rotulo: str                      # o que aparece no chip da conversa
    descricao: str
    parametros: dict
    fn: Callable                     # fn(user, **args) -> dict | list
    modulo: str | None = None        # None = núcleo do MES
    perms: tuple[str, ...] | None = None   # basta uma; None = qualquer usuário com IA

    def definicao(self) -> ToolDef:
        return ToolDef(name=self.nome, description=self.descricao, parameters=self.parametros)


FERRAMENTAS: dict[str, Ferramenta] = {}


def _ferramenta(nome: str, rotulo: str, descricao: str, props: dict | None = None,
                obrigatorios: list[str] | None = None, modulo: str | None = None,
                perms: tuple[str, ...] | None = None):
    def registrar(fn):
        FERRAMENTAS[nome] = Ferramenta(
            nome, rotulo, descricao,
            {"type": "object", "properties": props or {}, "required": obrigatorios or []},
            fn, modulo, perms)
        return fn
    return registrar


def mes_ativo() -> bool:
    try:
        from app.mes import config
        return config.mes_ativo()
    except Exception:  # noqa: BLE001 - instalação só com relatórios IoT
        return False


def disponivel(f: Ferramenta, user) -> bool:
    if f.modulo and not modulos.liberado(f.modulo):
        return False
    if f.perms and not any(pode(user, p) for p in f.perms):
        return False
    return True


def ferramentas_para(user) -> list[Ferramenta]:
    """As ferramentas do MES que ESTE usuário pode usar agora."""
    if not mes_ativo():
        return []
    return [f for f in FERRAMENTAS.values() if disponivel(f, user)]


def rotulo(nome: str) -> str | None:
    f = FERRAMENTAS.get(nome)
    return f.rotulo if f else None


async def executar(nome: str, argumentos: dict | None, user) -> str:
    """Executa (de novo conferindo licença e permissão) e devolve JSON compacto para a IA."""
    f = FERRAMENTAS.get(nome)
    if not f or not mes_ativo() or not disponivel(f, user):
        return json.dumps({"error": "Consulta não disponível para este usuário (módulo não liberado na licença "
                                    "ou sem permissão). Explique isso ao usuário sem inventar números."},
                          ensure_ascii=False)
    args = {k: v for k, v in (argumentos or {}).items() if v is not None}
    try:
        resultado = await asyncio.to_thread(f.fn, user, **args)
    except TypeError as e:
        return json.dumps({"error": f"Parâmetros inválidos para {nome}: {e}"}, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001 - o erro volta para a IA explicar
        return json.dumps({"error": str(e)}, ensure_ascii=False)
    return compactar(resultado)


# ------------------------------------------------------------------ limpeza
_FORA = {"id", "cor", "cores", "cadastrado", "meta_notificada", "ref_externa", "ciclo_quad_ms", "janelas"}
_PCT = {"disponibilidade", "performance", "qualidade", "oee"}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _limpar(x, n: int, nivel: int = 0):
    """Deixa o resultado legível e barato: datas em texto local, durações em h/min,
    OEE em %, sem ids internos, sem cores, sem vazios, listas cortadas em n.
    No primeiro nível a lista vazia fica (ex.: "ops_atrasadas": [] = nenhuma)."""
    from app.mes import tempo
    if isinstance(x, dict):
        out = {}
        for k, v in x.items():
            k = str(k)
            if k in _FORA or k.endswith("_id") or k.startswith("_"):
                continue
            if v is None or v == "" or (nivel > 0 and (v == [] or v == {})):
                continue
            if k.endswith("_ms") and _num(v):
                if v >= _EPOCH_MIN:
                    out[k[:-3]] = tempo.fmt(int(v))
                    continue
                k, v = k[:-3] + "_s", v / 1000
            if k in _PCT and _num(v) and v <= 1.5:
                out[k + "_pct"] = round(v * 100, 1)
                continue
            if k.endswith("_s") and "ciclo" not in k and _num(v):
                out[k[:-2]] = tempo.fmt_duracao(v)
                continue
            out[k] = _limpar(v, n, nivel + 1)
        return out
    if isinstance(x, (list, tuple)):
        itens = [_limpar(v, n, nivel + 1) for v in x[:n]]
        if len(x) > n:
            itens.append(f"(+{len(x) - n} itens não mostrados — refine com máquina, período ou busca)")
        return itens
    if isinstance(x, float):
        return round(x, 2) if abs(x) >= 1 else round(x, 4)
    return x


def compactar(resultado) -> str:
    if resultado in (None, [], {}):
        resultado = {"resultado": "Nenhum registro encontrado para esse filtro."}
    texto = ""
    for n in (40, 20, 10, 5):
        texto = json.dumps(_limpar(resultado, n), ensure_ascii=False, default=str, separators=(",", ":"))
        if len(texto) <= LIMITE_CHARS:
            return texto
    return texto[:LIMITE_CHARS] + " ... (resultado cortado: refine a pergunta com máquina, período ou busca)"


# ------------------------------------------------------------------ apoio
P_PERIODO = {
    "periodo": {"type": "string", "enum": ["hoje", "ontem", "turno", "7d", "30d"],
                "description": "Período pronto. 'turno' = turno atual; o dia segue os turnos da fábrica."},
    "inicio": {"type": "string", "description": "Período livre: início 'AAAA-MM-DD' ou 'AAAA-MM-DD HH:MM'. "
                                                "Tem prioridade sobre 'periodo'. Um dia só: inicio e fim iguais."},
    "fim": {"type": "string", "description": "Fim do período livre (vazio = agora)."},
}
P_MAQUINA = {"maquina": {"type": "string", "description": "Código ou nome da máquina (ex.: inj01, 'injetora 01'). "
                                                          "Vazio = todas."}}


def _so_data(s: str) -> bool:
    return len(s.strip()) <= 10


def _periodo(periodo: str = "", inicio: str = "", fim: str = "", padrao: str = "hoje") -> dict:
    from app.mes import cadastros, producao, tempo
    from app.mes.db import agora_ms
    if not (inicio or "").strip():
        p = producao.resolver_periodo(periodo or padrao)
    else:
        turnos = cadastros.turnos_ativos()
        ini = (tempo.janela_dia(tempo.parse_data(inicio), turnos)[0] if _so_data(inicio)
               else tempo.parse_local(inicio))
        if (fim or "").strip():
            fim_ms = (tempo.janela_dia(tempo.parse_data(fim), turnos)[1] if _so_data(fim)
                      else tempo.parse_local(fim))
        else:
            fim_ms = agora_ms()
        if fim_ms <= ini:
            raise ValueError("O fim do período precisa ser depois do início.")
        p = {"ini_ms": ini, "fim_ms": fim_ms, "rotulo": f"{tempo.fmt(ini)} a {tempo.fmt(fim_ms)}"}
    p["texto"] = f'{p["rotulo"]} ({tempo.fmt(p["ini_ms"])} a {tempo.fmt(min(p["fim_ms"], agora_ms()))})'
    return p


def _digitos(s: str) -> str:
    return "".join(ch for ch in (s or "") if ch.isdigit()).lstrip("0")


def _maquina(texto: str | None) -> dict | None:
    """Acha a máquina pelo código, nome ou número ('12' acha inj12 / Injetora 12)."""
    if not texto or not str(texto).strip():
        return None
    from app.mes import cadastros
    t = str(texto).strip().lower()
    maqs = cadastros.listar_maquinas()
    for m in maqs:
        if t in ((m.get("codigo") or "").lower(), (m.get("nome") or "").lower()):
            return m
    num = _digitos(t)
    if num:
        cands = [m for m in maqs if num in (_digitos(m.get("codigo")), _digitos(m.get("nome")))]
        if len(cands) == 1:
            return cands[0]
    cands = [m for m in maqs if t in (m.get("nome") or "").lower() or t in (m.get("codigo") or "").lower()]
    if len(cands) == 1:
        return cands[0]
    nomes = ", ".join(f'{m["codigo"]} ({m["nome"]})' for m in maqs[:40])
    raise ValueError(f"Máquina '{texto}' não encontrada. Cadastradas: {nomes}")


def _mid(m: dict | None) -> int | None:
    return m["id"] if m else None


def _data_br(iso: str | None) -> str | None:
    if not iso:
        return None
    try:
        a, m, d = str(iso)[:10].split("-")
        return f"{d}/{m}/{a}"
    except ValueError:
        return str(iso)


def _hoje_iso() -> str:
    from app.mes import tempo
    from app.mes.db import agora_ms
    return tempo.ms_para_dt(agora_ms()).date().isoformat()


def _resumo_op(o: dict, insp: dict | None = None, hoje: str | None = None) -> dict:
    from app.mes import ordens
    hoje = hoje or _hoje_iso()
    prazo = o.get("data_fim_prev")
    d = {
        "numero": o["numero"], "situacao": o.get("status_rotulo") or o.get("status"),
        "produto": " – ".join(x for x in (o.get("produto_codigo"), o.get("produto_descricao")) if x) or None,
        "molde": o.get("molde_codigo"), "maquina": o.get("exec_maquinas") or o.get("maquina_nome"),
        "quantidade": o.get("quantidade"), "boas": o.get("qtd_boas"), "refugo": o.get("qtd_refugo"),
        "unidade": "kg" if o.get("unidade") == "KG" else None,      # sem o campo = peças
        "restante": o.get("restante"), "pct_concluido": o.get("pct"),
        "cliente": o.get("cliente"), "pedido": o.get("pedido"), "entrega_prevista": _data_br(prazo),
        "iniciada_ms": o.get("iniciada_ms"), "concluida_ms": o.get("concluida_ms"),
        "previsao_termino_ms": o.get("previsao_ms"), "ritmo_pecas_h": o.get("ritmo_h"),
    }
    if o.get("previsao_base"):
        d["base_da_previsao"] = "ritmo real da última hora" if o["previsao_base"] == "real" else "ciclo padrão (teórico)"
    if o.get("atrasada"):
        d["termina_depois_da_entrega"] = True
    if prazo and str(prazo)[:10] < hoje and o.get("status") in ordens.ABERTAS:
        d["entrega_vencida"] = True
    if o.get("cadastro_incompleto"):
        d["cadastro_incompleto"] = True
    if insp:
        d["inspecao"] = {"proxima_ms": insp.get("proxima_ms"), "atrasada": insp.get("atrasada"),
                         "a_cada_min": insp.get("intervalo_min"), "amostra": insp.get("amostra")}
    return d


def _inspecoes_por_op() -> dict:
    if not modulos.liberado("qualidade"):
        return {}
    from app.mes import qualidade
    return qualidade.situacao_ops()


def _ordens_previstas(status=None, maquina_id=None, busca: str = "", limite: int = 300) -> list[dict]:
    from app.mes import ordens, previsao
    from app.mes.db import get_conn
    lista = ordens.listar(status=status, maquina_id=maquina_id, busca=busca or "", limite=limite)
    with get_conn() as c:
        previsao.prever(c, lista)
    return lista


def _atrasada(o: dict, hoje: str) -> bool:
    from app.mes import ordens
    prazo = o.get("data_fim_prev")
    return bool(o.get("atrasada")) or bool(prazo and str(prazo)[:10] < hoje and o.get("status") in ordens.ABERTAS)


def _pode_ver(user, perms) -> bool:
    return any(pode(user, p) for p in perms)


# ======================================================================
# NÚCLEO DO MES
# ======================================================================
@_ferramenta(
    "mes_maquinas_agora", "Máquinas agora",
    "Retrato AGORA de cada máquina do MES: situação (produzindo, parada, ociosa, sem dados), OP em execução "
    "com o que esta máquina fez dela e o total e o % da OP inteira (que pode rodar em várias máquinas), último "
    "ciclo, peças do dia fabril, operador logado e a parada em curso com o motivo. "
    "Use para 'como está a fábrica', 'quais máquinas estão paradas', 'o que a inj01 está fazendo'.",
    {**P_MAQUINA})
def t_maquinas_agora(user, maquina: str = "") -> dict:
    from app.mes import producao
    m = _maquina(maquina)
    estados = producao.estado_maquinas()
    if m:
        estados = [e for e in estados if e["id"] == m["id"]]
    cont = Counter(STATUS_MAQUINA.get(e["status"], e["status"]) for e in estados)
    maqs = []
    for e in estados:
        d = {"maquina": f'{e["codigo"]} – {e["nome"]}', "situacao": STATUS_MAQUINA.get(e["status"], e["status"]),
             "pecas_hoje": e.get("pecas_dia"), "kg_hoje": e.get("kg_dia") or None, "ultimo_ciclo_s": e.get("ciclo_s"),
             "ultimo_ciclo_ms": e.get("ultimo_ciclo_ms"), "operador": e.get("operador")}
        p = e.get("parada")
        if p:
            d["parada"] = {"motivo": p.get("nome") or "Sem motivo apontado", "desde_ms": p.get("inicio_ms"),
                           "duracao_s": p.get("duracao_s"), "classe": p.get("classe")}
        op = e.get("op")
        if op:
            d["op"] = {"numero": op.get("numero"), "produto": op.get("produto"), "quantidade": op.get("quantidade"),
                       "boas_nesta_maquina": op["aqui"]["boas"], "boas_op_inteira": op.get("boas"),
                       "pct_concluido": op.get("pct"), "desde_ms": op.get("inicio_ms")}
        maqs.append(d)
    return {"contagem": dict(cont), "total_maquinas": len(estados), "maquinas": maqs}


@_ferramenta(
    "mes_oee", "OEE e produção",
    "OEE do MES (o MESMO número da tela Fábrica) consolidado e por máquina num período: disponibilidade, "
    "performance, qualidade, peças boas, refugo, tempo programado, parado e setup, mais o resumo das paradas. "
    "Use para OEE, produção, eficiência, refugo e ranking de máquinas.",
    {**P_PERIODO, **P_MAQUINA})
def t_oee(user, periodo: str = "", inicio: str = "", fim: str = "", maquina: str = "") -> dict:
    from app.mes import producao
    from app.oee import avisos_do_mes
    p = _periodo(periodo, inicio, fim)
    m = _maquina(maquina)
    o = producao.oee(p["ini_ms"], p["fim_ms"], _mid(m))
    par = producao.paradas(p["ini_ms"], p["fim_ms"], _mid(m), limite=0)
    maqs = [{"maquina": f'{x["codigo"]} – {x["nome"]}', "oee": x.get("oee"),
             "disponibilidade": x.get("disponibilidade"), "performance": x.get("performance"),
             "qualidade": x.get("qualidade"), "pecas": x.get("pecas"), "kg": x.get("kg") or None,
             "refugo": x.get("refugo"), "unidade_do_refugo": "kg" if x.get("unidade") == "KG" else None,
             "tempo_programado_s": x.get("planejado_s"), "parado_s": x.get("parado_s"), "setup_s": x.get("setup_s"),
             "parada_planejada_s": x.get("planejada_s"),
             "ciclo_padrao_estimado": True if x.get("ciclo_estimado") else None}
            for x in sorted(o["maquinas"], key=lambda x: -(x.get("oee") or 0))]
    return {"periodo": p["texto"], "geral": o["geral"], "por_maquina": maqs,
            "paradas": {"total": par["total"], "tempo_parado_s": par["tempo_s"],
                        "pct_com_motivo_apontado": par["pct_apontadas"]},
            "avisos": avisos_do_mes(o["maquinas"]),
            "obs": "Máquina sem produção no período fica fora do consolidado (não estava programada)."}


@_ferramenta(
    "mes_paradas", "Paradas",
    "Paradas registradas pelo MES num período: total, tempo parado, % com motivo apontado, Pareto por motivo, "
    "tempo por máquina, paradas em andamento e as mais longas (com operador e OP). Use para motivos de "
    "parada, tempo parado, máquina que mais para e disciplina de apontamento.",
    {**P_PERIODO, **P_MAQUINA})
def t_paradas(user, periodo: str = "", inicio: str = "", fim: str = "", maquina: str = "") -> dict:
    from app.mes import producao
    p = _periodo(periodo, inicio, fim)
    m = _maquina(maquina)
    r = producao.paradas(p["ini_ms"], p["fim_ms"], _mid(m), limite=5000)
    por_maq: dict[str, dict] = {}
    for e in r["eventos"]:
        a = por_maq.setdefault(e.get("maquina") or "?", {"maquina": e.get("maquina"), "ocorrencias": 0,
                                                          "tempo_s": 0, "sem_motivo": 0})
        a["ocorrencias"] += 1
        a["tempo_s"] += e.get("duracao_s") or 0
        if not (e.get("motivo") or {}).get("codigo"):
            a["sem_motivo"] += 1

    def ev(e):
        mot = e.get("motivo") or {}
        return {"maquina": e.get("maquina"), "inicio_ms": e.get("inicio_ms"), "fim_ms": e.get("fim_ms"),
                "duracao_s": e.get("duracao_s"), "motivo": mot.get("nome") or producao.SEM_MOTIVO,
                "classe": mot.get("classe"), "op": e.get("ordem"), "funcionario": e.get("funcionario"),
                "em_andamento": True if e.get("em_andamento") else None}
    eventos = r["eventos"]
    return {"periodo": p["texto"], "total": r["total"], "tempo_parado_s": r["tempo_s"],
            "pct_com_motivo_apontado": r["pct_apontadas"],
            "tempo_por_classe": {f"{k}_s": v for k, v in (r.get("por_classe") or {}).items()},
            "pareto_motivos": [{"motivo": x.get("nome"), "codigo": x.get("codigo"), "classe": x.get("classe"),
                                "ocorrencias": x.get("ocorrencias"), "tempo_s": x.get("tempo_s"), "pct": x.get("pct")}
                               for x in r["pareto"]],
            "por_maquina": sorted(por_maq.values(), key=lambda a: -a["tempo_s"]),
            "em_andamento": [ev(e) for e in eventos if e.get("em_andamento")],
            "mais_longas": [ev(e) for e in sorted(eventos, key=lambda e: -(e.get("duracao_s") or 0))[:12]]}


_SITUACOES_OP = {
    "abertas": ["planejada", "liberada", "em_producao", "pausada"], "em_producao": ["em_producao"],
    "pausadas": ["pausada"], "planejadas": ["planejada", "liberada"], "atrasadas": None,
    "concluidas": ["concluida"], "canceladas": ["cancelada"], "todas": None,
}


@_ferramenta(
    "mes_ordens", "Ordens de produção",
    "Lista ordens de produção (OP) com produto, molde, máquina, quantidade, boas, refugo, % concluído, "
    "entrega prevista, PREVISÃO DE TÉRMINO pelo ritmo real e se vai atrasar; com o módulo Qualidade, a "
    "próxima inspeção. 'atrasadas' = vai terminar depois da entrega ou a entrega já venceu.",
    {"situacao": {"type": "string", "enum": list(_SITUACOES_OP), "description": "Padrão: abertas"},
     "busca": {"type": "string", "description": "Número da OP, produto, cliente ou pedido"}, **P_MAQUINA})
def t_ordens(user, situacao: str = "abertas", busca: str = "", maquina: str = "") -> dict:
    from app.mes import ordens
    if situacao not in _SITUACOES_OP:
        raise ValueError(f"situacao deve ser uma de: {', '.join(_SITUACOES_OP)}")
    m = _maquina(maquina)
    status = list(ordens.ABERTAS) if situacao == "atrasadas" else _SITUACOES_OP[situacao]
    lista = _ordens_previstas(status, _mid(m), busca)
    hoje = _hoje_iso()
    if situacao == "atrasadas":
        lista = [o for o in lista if _atrasada(o, hoje)]
    insp = _inspecoes_por_op()
    contagem = {ordens.ROTULOS.get(k, k): v for k, v in ordens.contagem_por_status().items()}
    return {"contagem_geral": contagem, "listadas": len(lista),
            "ordens": [_resumo_op(o, insp.get(o["id"]), hoje) for o in lista]}


@_ferramenta(
    "mes_ordem", "Detalhe da OP",
    "Tudo sobre UMA ordem de produção pelo número: situação, previsão de término, execuções por máquina, "
    "histórico, lotes produzidos e, conforme os módulos liberados, inspeções, materiais consumidos (estoque) "
    "e custo padrão x real (custos).",
    {"numero": {"type": "string", "description": "Número da OP (ex.: OP-1001)"}}, ["numero"])
def t_ordem(user, numero: str) -> dict:
    from app.mes import ordens, rastreabilidade
    o = ordens.obter_por_numero(numero.strip())
    if not o:
        achadas = ordens.listar(busca=numero.strip(), limite=6)
        if len(achadas) == 1:
            o = ordens.obter(achadas[0]["id"])
        elif achadas:
            raise ValueError("Mais de uma OP parecida: " + ", ".join(a["numero"] for a in achadas))
        else:
            raise ValueError(f"OP '{numero}' não encontrada.")
    from app.mes import previsao
    from app.mes.db import get_conn
    with get_conn() as c:
        previsao.prever(c, [o])
    insp = _inspecoes_por_op()
    d = _resumo_op(o, insp.get(o["id"]))
    d.update({"origem": o.get("origem_rotulo"), "observacao": o.get("observacao"), "prioridade": o.get("prioridade"),
              "criada_ms": o.get("criado_ms"), "liberada_ms": o.get("liberada_ms")})
    if not o.get("linhas"):
        d.update({"ciclo_padrao_s": o.get("ciclo_efetivo_s"), "cavidades": o.get("cavidades_efetivas")})
    else:                                      # cada peça tem o ciclo e as cavidades do molde dela
        d["conjunto"] = [{"molde": l.get("molde_codigo"), "maquina": l.get("maquina_nome"),
                          "ciclo_padrao_s": l.get("ciclo_s"), "cavidades": l.get("cavidades"),
                          "pecas_por_conjunto": l.get("pecas_por_conjunto"), "restante_pecas": l.get("restante_pecas"),
                          "previsao_ms": l.get("previsao_ms")} for l in o["linhas"]]
    d["execucoes"] = ordens.execucoes(o["id"])
    d["historico_recente"] = ordens.historico(o["id"])[:15]
    d["lotes"] = [{"lote": x["codigo"], "maquina": x.get("maquina_nome"), "dia": _data_br(x.get("dia")),
                   "turno": x.get("turno_nome"), "pecas": x.get("pecas"), "refugo": x.get("refugo")}
                  for x in rastreabilidade.buscar(o["numero"], limite=30) if x.get("ordem_numero") == o["numero"]]
    if modulos.liberado("qualidade"):
        from app.mes import qualidade
        d["inspecoes"] = [{"quando_ms": i.get("ts_ms"), "resultado": i.get("resultado"), "amostra": i.get("amostra"),
                           "reprovadas": i.get("reprovadas"), "lote": i.get("lote_codigo"),
                           "observacao": i.get("observacao"), "usuario": i.get("usuario")}
                          for i in qualidade.listar(o["id"], limite=10)]
    if modulos.liberado("estoque") and _pode_ver(user, VER_GESTAO):
        from app.mes import estoque
        d["materiais"] = estoque.materiais_da_op(o["id"])
    if modulos.liberado("custos") and pode(user, "custos"):
        from app.mes import custos
        d["custo"] = custos.da_ordem(o["id"])
    return d


@_ferramenta(
    "mes_lotes", "Rastreabilidade de lotes",
    "Rastreabilidade: com o código do lote devolve a genealogia (OP, máquina, turno, peças, matéria-prima "
    "usada, inspeções e para quem foi expedido, conforme os módulos); com busca/dia lista os lotes. O código "
    "do lote é OP.AAMMDD.TURNO.MAQUINA (ex.: OP-1001.261128.T2.INJ01).",
    {"codigo": {"type": "string", "description": "Código exato do lote"},
     "busca": {"type": "string", "description": "Parte do código, OP, produto ou cliente"},
     "dia": {"type": "string", "description": "Dia de produção AAAA-MM-DD (opcional)"}, **P_MAQUINA})
def t_lotes(user, codigo: str = "", busca: str = "", dia: str = "", maquina: str = "") -> dict:
    from app.mes import rastreabilidade, tempo
    if codigo.strip():
        g = rastreabilidade.genealogia(codigo.strip())
        if g:
            return {"lote": g}
    m = _maquina(maquina)
    lista = rastreabilidade.buscar(busca or codigo, tempo.parse_data(dia) if dia.strip() else "", _mid(m), limite=60)
    if len(lista) == 1:
        return {"lote": rastreabilidade.genealogia(lista[0]["codigo"])}
    return {"encontrados": len(lista),
            "lotes": [{"lote": x["codigo"], "op": x.get("ordem_numero"), "produto": x.get("produto_descricao"),
                       "maquina": x.get("maquina_nome"), "dia": _data_br(x.get("dia")), "turno": x.get("turno_nome"),
                       "pecas": x.get("pecas"), "refugo": x.get("refugo"), "cliente": x.get("cliente")}
                      for x in lista]}


@_ferramenta(
    "mes_saude_contagem", "Saúde da contagem",
    "Confere se a contagem de peças bate com os ciclos de cada máquina (subcontando, atenção, ok, sem base), "
    "reinícios do contador e ciclos bloqueados. Use quando a produção parecer errada ou diferente do esperado.",
    {**P_PERIODO})
def t_saude(user, periodo: str = "", inicio: str = "", fim: str = "") -> dict:
    from app.mes import producao
    p = _periodo(periodo, inicio, fim)
    return {"periodo": p["texto"], **producao.saude_contagem(p["ini_ms"], p["fim_ms"])}


@_ferramenta(
    "mes_produtos_moldes", "Produtos e moldes",
    "Cadastro de produtos (ciclo padrão, cavidades, peso) e moldes (cavidades, ciclo, batidas acumuladas e, com "
    "o módulo Manutenção, a situação da preventiva por batidas).",
    {"busca": {"type": "string", "description": "Código ou descrição"}})
def t_produtos_moldes(user, busca: str = "") -> dict:
    from app.mes import cadastros, previsao
    prev = modulos.liberado("manutencao")
    moldes = []
    for m in cadastros.listar_moldes(busca, limite=60):
        d = {k: m.get(k) for k in ("codigo", "descricao", "cavidades", "ciclo_padrao_s", "ciclos_acumulados", "ativo")}
        if prev:
            d["preventiva"] = previsao.preventiva(m)
        moldes.append(d)
    produtos = [{k: p.get(k) for k in ("codigo", "descricao", "ciclo_padrao_s", "cavidades", "peso_g", "cliente",
                                       "unidade", "ativo")}
                for p in cadastros.listar_produtos(busca, limite=60)]
    return {"produtos": produtos, "moldes": moldes}


@_ferramenta(
    "mes_alertas", "Alertas",
    "Tudo o que pede atenção AGORA, juntando os módulos liberados: máquinas paradas há mais de 15 min, "
    "paradas sem motivo, OPs atrasadas ou com cadastro incompleto, inspeções atrasadas, preventivas vencidas, "
    "OS urgentes, moldes no limite de batidas, processo fora da faixa, sinais do controle estatístico, "
    "estoque abaixo do mínimo, compras urgentes e pedidos em risco (os três últimos conforme a permissão).")
def t_alertas(user) -> dict:
    from app.mes import cadastros, ordens, previsao, producao
    out: dict = {}
    paradas = []
    for e in producao.estado_maquinas():
        p = e.get("parada")
        if p and (p.get("duracao_s") or 0) >= 15 * 60:
            paradas.append({"maquina": e["nome"], "motivo": p.get("nome") or producao.SEM_MOTIVO,
                            "duracao_s": p.get("duracao_s"), "op": (e.get("op") or {}).get("numero")})
    out["maquinas_paradas_15min"] = paradas
    hoje = _hoje_iso()
    abertas = _ordens_previstas(list(ordens.ABERTAS))
    out["ops_atrasadas"] = [{"numero": o["numero"], "situacao": o.get("status_rotulo"),
                             "entrega_prevista": _data_br(o.get("data_fim_prev")),
                             "previsao_termino_ms": o.get("previsao_ms"), "maquina": o.get("maquina_nome")}
                            for o in abertas if _atrasada(o, hoje)]
    out["ops_cadastro_incompleto"] = [o["numero"] for o in abertas if o.get("cadastro_incompleto")]
    if modulos.liberado("qualidade"):
        out["inspecoes_atrasadas"] = [{"op": s["numero"], "devia_ms": s["proxima_ms"]}
                                      for s in _inspecoes_por_op().values() if s.get("atrasada")]
    if modulos.liberado("manutencao"):
        from app.mes import manutencao
        a = manutencao.alertas()
        out["preventivas_vencidas"] = a.get("preventivas_vencidas")
        out["os_urgentes"] = a.get("urgentes")
        out["moldes_preventiva"] = [{"molde": m["codigo"], **previsao.preventiva(m)}
                                    for m in cadastros.listar_moldes(so_ativos=True)
                                    if previsao.preventiva(m)["situacao"] in ("atencao", "vencida")]
    if modulos.liberado("processo"):
        from app.mes import processo
        out["processo_fora_da_faixa"] = processo.situacao().get("alertas")
    if modulos.liberado("estatistica"):
        from app.mes import estatistica
        out["controle_estatistico"] = estatistica.alertas()
    if modulos.liberado("estoque") and _pode_ver(user, VER_GESTAO):
        from app.mes import estoque
        out["estoque"] = [{"item": f'{s["codigo"]} – {s["descricao"]}', "situacao": s["situacao"],
                           "saldo": s.get("saldo"), "minimo": s.get("minimo"), "disponivel": s.get("disponivel"),
                           "unidade": s.get("unidade")} for s in estoque.alertas()]
    if modulos.liberado("mrp_compras") and _pode_ver(user, VER_MRP):
        from app.mes import mrp
        out["comprar_ja"] = [{"mp": f'{i["codigo"]} – {i["descricao"]}', "sugestao": i.get("sugestao"),
                              "unidade": i.get("unidade"), "ruptura_ms": i.get("ruptura_ms"),
                              "pedir_ate": _data_br(i.get("pedir_ate"))}
                             for i in mrp.calcular()["itens"] if i.get("situacao") == "comprar_ja"]
    if modulos.liberado("pedidos") and _pode_ver(user, VER_GESTAO):
        from app.mes import pedidos
        out["pedidos_atrasados_ou_em_risco"] = [{"pedido": p["numero"], "cliente": p.get("cliente_nome"),
                                                 "entrega": _data_br(p.get("data_entrega")),
                                                 "situacao": p.get("situacao"), "atrasado": p.get("atrasado"),
                                                 "em_risco": p.get("em_risco")}
                                                for p in pedidos.listar("atrasados")]
    return out


# ======================================================================
# MÓDULOS LICENCIADOS
# ======================================================================
@_ferramenta(
    "moldes_por_injetora", "Moldes por injetora",
    "Cada molde em cada injetora, com os MESMOS números da tela Moldes: ciclo projetado (o padrão do cadastro) contra "
    "o ciclo real, produções, paradas, refugo e peças boas por hora. 'rende_mais' diz em qual injetora o molde rende "
    "mais, por quê e com que confiança, ou que ainda falta histórico: responda com ele, não eleja outra pelos números "
    "soltos. Use para 'em qual injetora o molde X rende mais', ciclo real x projetado e moldes lentos.",
    {"molde": {"type": "string", "description": "Código ou descrição do molde (ex.: M-030). Vazio = todos."},
     **P_MAQUINA, **P_PERIODO,
     "periodo": {"type": "string", "enum": ["7d", "30d", "90d", "365d"],
                 "description": "Período pronto. Vazio = 90d: a comparação precisa de histórico."}}, modulo="moldes")
def t_moldes(user, molde: str = "", maquina: str = "", periodo: str = "", inicio: str = "", fim: str = "") -> dict:
    from app.mes import moldes
    p = _periodo(periodo, inicio, fim, padrao="90d")
    m = _maquina(maquina)
    d = moldes.analisar(maquina=str(m["id"]) if m else "", janela=p)
    t = molde.strip().lower()
    achados = ([x for x in d["moldes"] if x["codigo"].lower() == t] or [x for x in d["moldes"] if t in x["nome"].lower()])
    if t and not achados:
        com = ", ".join(x["nome"] for x in d["moldes"][:40]) or "nenhum"
        raise ValueError(f"Nenhuma produção do molde '{molde}' neste período. Moldes com produção: {com}.")
    return {"periodo": p["texto"], "ops_sem_molde_fora_da_conta": d["sem_molde"]["ordens"], "moldes": [
        {"molde": x["nome"], "ciclo_projetado_s": x["ciclo_projetado_s"],
         "rende_mais": "{titulo}. {texto} {confianca}".format(**x["comparacao"]).strip(),
         "injetoras": [{"injetora": li["maquina"], "ciclo_real_s": li["ciclo_real_s"],
                        "diferenca_do_ciclo_s": li["dif_s"], "diferenca_pct": li["dif_pct"],
                        "producoes": li["producoes"], "horas": li["horas"], "parado_pct": li["parado_pct"],
                        "refugo_pct": li["refugo_pct"], "boas_por_hora": li["boas_h"],
                        "pouco_historico": li["pouco_historico"]} for li in x["linhas"]]} for x in achados]}


@_ferramenta(
    "qualidade_inspecoes", "Inspeções de qualidade",
    "Plano de inspeção nas OPs em produção (próxima inspeção, atrasadas) e as últimas inspeções registradas "
    "(resultado, amostra, reprovadas).",
    {"op": {"type": "string", "description": "Número da OP (opcional)"}}, modulo="qualidade")
def t_inspecoes(user, op: str = "") -> dict:
    from app.mes import ordens, qualidade
    oid = None
    if op.strip():
        o = ordens.obter_por_numero(op.strip())
        if not o:
            raise ValueError(f"OP '{op}' não encontrada.")
        oid = o["id"]
    sit = sorted(qualidade.situacao_ops().values(), key=lambda s: s.get("proxima_ms") or 0)
    if op.strip():
        sit = [s for s in sit if s["numero"] == op.strip()]
    return {"proximas": [{"op": s["numero"], "proxima_ms": s["proxima_ms"], "atrasada": s["atrasada"],
                          "a_cada_min": s["intervalo_min"], "amostra": s["amostra"], "ultima_ms": s.get("ultima_ms")}
                         for s in sit],
            "ultimas": [{"quando_ms": i.get("ts_ms"), "op": i.get("ordem_numero"), "maquina": i.get("maquina_nome"),
                         "lote": i.get("lote_codigo"), "resultado": i.get("resultado"), "amostra": i.get("amostra"),
                         "reprovadas": i.get("reprovadas"), "observacao": i.get("observacao"),
                         "usuario": i.get("usuario")} for i in qualidade.listar(oid, limite=25)]}


@_ferramenta(
    "manutencao_os", "Ordens de serviço",
    "Ordens de serviço (OS) de manutenção de máquinas e moldes: abertas (todas) ou encerradas/todas no "
    "período, com tipo (corretiva, preventiva, melhoria), prioridade, problema, responsável, causa e serviço.",
    {"situacao": {"type": "string", "enum": ["abertas", "encerradas", "todas"], "description": "Padrão: abertas"},
     **P_PERIODO, **P_MAQUINA}, modulo="manutencao")
def t_os(user, situacao: str = "abertas", periodo: str = "", inicio: str = "", fim: str = "",
         maquina: str = "") -> dict:
    from app.mes import manutencao
    p = _periodo(periodo, inicio, fim, padrao="30d")
    m = _maquina(maquina)
    lista = manutencao.listar_os(situacao, p["ini_ms"], p["fim_ms"], _mid(m), limite=200)
    campos = ("tipo_nome", "situacao_nome", "prioridade_nome", "alvo", "problema", "solicitante", "responsavel",
              "aberta_ms", "inicio_ms", "fim_ms", "causa", "servico", "pecas", "plano", "parada_motivo_nome",
              "atendimento_s", "observacao")
    return {"periodo": p["texto"] if situacao != "abertas" else "todas as abertas",
            "resumo_abertas": manutencao.resumo_abertas(),
            "os": [{"os": o["id"], **{k: o.get(k) for k in campos}} for o in lista]}


@_ferramenta(
    "manutencao_indicadores", "MTBF e MTTR",
    "Indicadores de manutenção no período: falhas, tempo parado por falha, MTBF (tempo médio entre falhas) e "
    "MTTR (tempo médio de reparo) geral e por máquina, motivos de falha e paradas por falha que ficaram sem OS.",
    {**P_PERIODO, **P_MAQUINA}, modulo="manutencao")
def t_mtbf(user, periodo: str = "", inicio: str = "", fim: str = "", maquina: str = "") -> dict:
    from app.mes import manutencao
    p = _periodo(periodo, inicio, fim, padrao="30d")
    m = _maquina(maquina)
    ind = manutencao.indicadores(p["ini_ms"], p["fim_ms"], _mid(m))
    obs = None if ind.get("geral", {}).get("motivos_definidos") else (
        "Os motivos de falha ainda não foram escolhidos em Manutenção: o sistema está sugerindo pelos nomes dos "
        "motivos de parada.")
    return {"periodo": p["texto"], **ind, "falhas_sem_os": manutencao.falhas_sem_os(p["ini_ms"], p["fim_ms"], 20),
            "obs": obs}


@_ferramenta(
    "manutencao_preventivas", "Preventivas",
    "Preventivas de máquina (por dias, com checklist; na extrusora também por horas de rosca e kg extrudados, "
    "o que vencer primeiro — vence_por diz qual) e de molde (por batidas): situação (ok, atenção, vencida), "
    "próxima data, % do intervalo e se já há OS aberta.", modulo="manutencao")
def t_preventivas(user) -> dict:
    from app.mes import manutencao
    return {"preventivas": manutencao.preventivas()}


@_ferramenta(
    "processo_agora", "Processo agora",
    "Parâmetros de processo AGORA em cada máquina com OP ou molde: receita vigente (por produto e/ou molde), "
    "último valor de cada parâmetro contra a faixa e o que está fora.", modulo="processo")
def t_processo_agora(user) -> dict:
    from app.mes import processo
    s = processo.situacao()
    return {"maquinas": s.get("maquinas"), "fora_da_faixa": s.get("alertas")}


@_ferramenta(
    "processo_periodo", "Processo no período",
    "Relatório de processo no período: por máquina e parâmetro, leituras, % fora da faixa, mínimo, máximo e média.",
    {**P_PERIODO, **P_MAQUINA}, modulo="processo")
def t_processo_periodo(user, periodo: str = "", inicio: str = "", fim: str = "", maquina: str = "") -> dict:
    from app.mes import processo
    p = _periodo(periodo, inicio, fim)
    m = _maquina(maquina)
    return {"periodo": p["texto"], **processo.relatorio(p["ini_ms"], p["fim_ms"], _mid(m))}


@_ferramenta(
    "controle_estatistico", "Controle estatístico",
    "Controle estatístico das características medidas (peso, cotas): por característica e máquina, média, "
    "desvio, Cp, Cpk, Pp, Ppk, pontos fora da especificação, sinais de fora de controle (regras R1-R4) e os "
    "alertas das últimas 8 h.",
    {**P_PERIODO, **P_MAQUINA}, modulo="estatistica")
def t_estatistica(user, periodo: str = "", inicio: str = "", fim: str = "", maquina: str = "") -> dict:
    from app.mes import estatistica
    p = _periodo(periodo, inicio, fim, padrao="7d")
    m = _maquina(maquina)
    return {"periodo": p["texto"], **estatistica.resumo(p["ini_ms"], p["fim_ms"], _mid(m)),
            "alertas": estatistica.alertas()}


@_ferramenta(
    "producao_por_operador", "Produção por operador",
    "Produção por operador (cartão RFID) no período: tempo no posto, peças, refugo, desempenho contra o ciclo "
    "padrão e máquinas em que trabalhou, com alerta de operador sem habilitação para a máquina.",
    {**P_PERIODO, **P_MAQUINA,
     "funcionario": {"type": "string", "description": "Nome ou código do cartão do operador (opcional)"}},
    modulo="mao_obra", perms=("operadores",))
def t_operadores(user, periodo: str = "", inicio: str = "", fim: str = "", maquina: str = "",
                 funcionario: str = "") -> dict:
    from app.mes import operadores
    p = _periodo(periodo, inicio, fim)
    m = _maquina(maquina)
    return {"periodo": p["texto"],
            **operadores.relatorio(p["ini_ms"], p["fim_ms"], _mid(m), funcionario.strip() or None)}


@_ferramenta(
    "pcp_programacao", "Programação (PCP)",
    "Programação do PCP por máquina para os próximos 14 dias: fila de OPs na ordem, início e fim previstos "
    "(respeitando turnos e troca de molde; na extrusora, a purga quando volta para uma cor mais clara), horas, "
    "ritmo, cor e tom do produto (0 claro a 9 escuro) e se termina depois da entrega (folga em horas). Traz a "
    "situacao de cada máquina agora: a OP em produção pode estar numa máquina parada, e aí a previsão conta como "
    "se ela voltasse agora (produzindo_em vazio = nada sai dessa OP neste momento).",
    {**P_MAQUINA}, modulo="pcp", perms=("op_planejar",))
def t_pcp(user, maquina: str = "") -> dict:
    from app.mes import pcp
    m = _maquina(maquina)
    prog = pcp.com_situacao(pcp.programar())
    campos = ("numero", "status", "produzindo_em", "produto", "molde_codigo", "cliente", "pedido", "quantidade",
              "boas", "restante", "prazo", "setup_ini_ms", "setup_fim_ms", "inicio_ms", "fim_ms", "horas", "ritmo_h",
              "atrasada", "folga_h", "aviso", "cor", "cor_tom", "purga")
    maqs = []
    for q in prog.get("maquinas", []):
        if m and q.get("id") != m["id"]:
            continue
        maqs.append({"maquina": f'{q.get("codigo")} – {q.get("nome")}', "tipo": q.get("tipo"),
                     "situacao": q["situacao"], "parada": q["parada"], "purgas": q.get("purgas"),
                     "ops": [{k: o.get(k) for k in campos} for o in q.get("ops", [])]})
    return {"troca_de_molde_min": prog.get("setup_min"), "purga_min": prog.get("purga_min"),
            "respeita_turnos": prog.get("com_turnos"), "maquinas": maqs}


@_ferramenta(
    "estoque_saldos", "Estoque",
    "Saldo de estoque de matéria-prima e produto acabado: saldo, empenhado nas OPs abertas, disponível, mínimo "
    "e situação (ok, abaixo do mínimo, negativo, falta para as OPs).",
    {"tipo": {"type": "string", "enum": ["mp", "produto"], "description": "mp = matéria-prima; vazio = os dois"},
     "busca": {"type": "string", "description": "Código ou descrição"},
     "so_alertas": {"type": "boolean", "description": "Só os itens que pedem atenção"}},
    modulo="estoque", perms=VER_GESTAO)
def t_estoque(user, tipo: str = "", busca: str = "", so_alertas: bool = False) -> dict:
    from app.mes import estoque
    lista = estoque.alertas() if so_alertas else estoque.saldos(tipo or "", busca or "")
    if so_alertas and (tipo or busca):
        b = (busca or "").lower()
        lista = [s for s in lista if (not tipo or s.get("item_tipo") == tipo)
                 and (not b or b in f'{s.get("codigo")} {s.get("descricao")}'.lower())]
    return {"itens": [{k: s.get(k) for k in ("item_tipo", "codigo", "descricao", "unidade", "tipo", "saldo",
                                             "empenhado", "disponivel", "minimo", "situacao", "fornecedor",
                                             "ultimo_ms")} for s in lista]}


@_ferramenta(
    "ficha_tecnica", "Ficha técnica",
    "Ficha técnica de um produto: materiais por peça (resina pelo peso, master, embalagem, com galho e perda) — "
    "em produto em kg (extrusão), por kg produzido, com a formulação em % (pct, formulacao_pct) —, roteiro "
    "(molde/matriz e máquina) e, se informar a quantidade, a necessidade de cada material.",
    {"produto": {"type": "string", "description": "Código ou descrição do produto"},
     "pecas": {"type": "number", "description": "Quantidade (peças, ou kg em produto em kg) para calcular a "
                                                 "necessidade (opcional)"}},
    ["produto"], modulo="ficha_tecnica", perms=VER_GESTAO)
def t_ficha(user, produto: str, pecas: float | None = None) -> dict:
    from app.mes import cadastros, ficha
    p = cadastros.obter_produto_por_codigo(produto.strip())
    if not p:
        achados = cadastros.listar_produtos(produto.strip(), limite=8)
        if len(achados) != 1:
            nomes = ", ".join(f'{a["codigo"]} ({a["descricao"]})' for a in achados) or "nenhum"
            raise ValueError(f"Produto '{produto}' não identificado. Parecidos: {nomes}")
        p = achados[0]
    f = ficha.obter(p["id"])
    if not f:
        return {"produto": f'{p["codigo"]} – {p["descricao"]}', "ficha": None,
                "obs": "Este produto ainda não tem ficha técnica (Gestão → Fichas técnicas)."}
    out = {"produto": f'{p["codigo"]} – {p["descricao"]}', "ficha": f}
    if pecas:
        out["necessidade_para"] = pecas
        out["necessidade"] = ficha.necessidade(p["id"], float(pecas))
    return out


@_ferramenta(
    "pedidos_venda", "Pedidos de venda",
    "Pedidos de venda: itens, quantidade pedida, produzida e entregue, prazo, situação, se está atrasado ou EM "
    "RISCO pela previsão do PCP; sem busca também traz a carteira por produto.",
    {"filtro": {"type": "string", "enum": ["abertos", "atrasados", "todos"], "description": "Padrão: abertos "
                                                                                           "(atrasados = atrasados ou em risco)"},
     "busca": {"type": "string", "description": "Número, cliente ou produto"}},
    modulo="pedidos", perms=VER_GESTAO)
def t_pedidos(user, filtro: str = "abertos", busca: str = "") -> dict:
    from app.mes import pedidos
    out = {"pedidos": pedidos.listar(filtro, busca or "", limite=200)}
    if not (busca or "").strip():
        out["carteira_por_produto"] = pedidos.carteira()
    return out


@_ferramenta(
    "mrp_necessidades", "MRP",
    "MRP da matéria-prima: saldo, necessidade das OPs e dos pedidos, em compra, projetado, data de ruptura, "
    "pedir até, sugestão de compra e situação (comprar já, comprar, ok).",
    {"busca": {"type": "string", "description": "Código ou descrição da matéria-prima"}},
    modulo="mrp_compras", perms=VER_MRP)
def t_mrp(user, busca: str = "") -> dict:
    from app.mes import mrp
    itens = mrp.calcular()["itens"]
    b = (busca or "").strip().lower()
    if b:
        itens = [i for i in itens if b in f'{i.get("codigo")} {i.get("descricao")}'.lower()]
    for i in itens:
        i["eventos"] = (i.get("eventos") or [])[:6]
        i["pedir_ate"] = _data_br(i.get("pedir_ate"))
    return {"itens": itens}


@_ferramenta(
    "compras_pedidos", "Pedidos de compra",
    "Pedidos de compra de matéria-prima: fornecedor, itens, quantidade pedida e recebida, data prevista e "
    "situação (aberto, parcial, recebido, atrasado).",
    {"filtro": {"type": "string", "enum": ["abertos", "atrasados", "todos"], "description": "Padrão: abertos"},
     "busca": {"type": "string", "description": "Número, fornecedor ou matéria-prima"}},
    modulo="mrp_compras", perms=VER_MRP)
def t_compras(user, filtro: str = "abertos", busca: str = "") -> dict:
    from app.mes import compras
    return {"compras": compras.listar(filtro, busca or "", limite=150)}


@_ferramenta(
    "custos_producao", "Custos de produção",
    "Custo de produção padrão x real por OP e por produto nos últimos N dias (matéria-prima pelo lote "
    "consumido e hora-máquina).",
    {"dias": {"type": "integer", "description": "Janela em dias (padrão 30)"},
     "busca": {"type": "string", "description": "OP ou produto"}},
    modulo="custos", perms=("custos",))
def t_custos(user, dias: int = 30, busca: str = "") -> dict:
    from app.mes import custos
    return custos.listar(int(dias or 30), busca or "")


@_ferramenta(
    "expedicao_romaneios", "Expedição",
    "Romaneios de carga (abertos, expedidos ou todos) com cliente, itens, lotes, conferência e a lista do que "
    "está pronto para expedir por pedido.",
    {"filtro": {"type": "string", "enum": ["abertos", "expedidos", "todos"], "description": "Padrão: abertos"},
     "busca": {"type": "string", "description": "Romaneio, cliente, pedido, produto, placa, documento ou lote"}},
    modulo="expedicao", perms=VER_EXPEDICAO)
def t_expedicao(user, filtro: str = "abertos", busca: str = "") -> dict:
    from app.mes import expedicao
    return {"romaneios": expedicao.listar(filtro, busca or "", limite=100), "pendentes": expedicao.pendentes()}


@_ferramenta(
    "expedicao_recall", "Recall / rastrear cliente",
    "Recall: a partir de um lote de matéria-prima, lote de produção ou OP, mostra quais clientes receberam e "
    "em quais romaneios.",
    {"codigo": {"type": "string", "description": "Lote de MP, lote de produção ou número da OP"}}, ["codigo"],
    modulo="expedicao", perms=VER_EXPEDICAO)
def t_recall(user, codigo: str) -> dict:
    from app.mes import expedicao
    return expedicao.rastrear(codigo.strip())


# ------------------------------------------------------------------ extrusão
@_ferramenta(
    "extrusao_agora", "Extrusoras agora",
    "Extrusoras agora: rpm do motor (e da rosca), kg/h, kg no turno e no dia, k (vazão específica) em uso, "
    "rosca em vazio (corrente abaixo da carga mínima), OP, parada e amostra de pesagem em andamento; e as "
    "vazões (k) cadastradas por extrusora e produto.", modulo="extrusao")
def t_extrusao_agora(user) -> dict:
    from app.mes import extrusao, extrusao_calibracao, producao
    amostras = extrusao_calibracao.amostras()
    maqs = []
    for m in producao.estado_maquinas():
        if m.get("tipo") != "extrusora":
            continue
        ex, a = m.get("extrusora") or {}, amostras.get(m["id"])
        maqs.append({"maquina": m["nome"], "codigo": m["codigo"], "status": m["status"], "rpm": ex.get("rpm"),
                     "rpm_rosca": ex.get("rpm_rosca"), "kg_h": ex.get("kg_h"), "k": ex.get("k"),
                     "kg_turno": ex.get("kg_turno"), "turno": ex.get("turno"), "kg_dia": m.get("kg_dia"),
                     "rosca_em_vazio": ex.get("vazio") or None, "corrente_a": ex.get("corrente"),
                     "carga_minima_a": ex.get("carga_min"),
                     "fonte_do_kg": "totalizador de rotações" if ex.get("fonte") == "rotacoes" else "rpm do inversor",
                     "op": (m.get("op") or {}).get("numero"), "parada": (m.get("parada") or {}).get("nome"),
                     "amostra": {"inicio_ms": a["ini_ms"], "fim_ms": a["fim_ms"], "por": a["usuario"],
                                 "situacao": "esperando o peso" if a["fim_ms"] else "em andamento"} if a else None})
    vazoes = [{"maquina": v["maquina_nome"], "produto": v["produto_codigo"] or "padrão da extrusora", "k": v["k"],
               "rpm_nominal": v["rpm_nominal"], "vazao_nominal_kg_h": v["vazao_nominal_kg_h"], "revisao": v["revisao"],
               "alterada_ms": v["atualizado_ms"], "por": v["atualizado_por"]} for v in extrusao.listar_vazoes()]
    return {"extrusoras": maqs, "vazoes": vazoes,
            "obs": None if maqs else "Nenhuma máquina ativa cadastrada como extrusora (Configurações → Extrusoras)."}


@_ferramenta(
    "extrusao_pesagens", "Pesagens da extrusão",
    "Pesagens de calibração das extrusoras no período (balança × kg estimado pelo k no mesmo intervalo): k "
    "medido, diferença %, cobertura de leitura de rpm (abaixo de 95% = pouco confiável), situação (aguardando a "
    "coleta, medida, aplicada) e os alertas do k (k medido caindo = desgaste; pesagem longe do k em uso; "
    "extrusora sem k).", {**P_PERIODO, **P_MAQUINA}, modulo="extrusao")
def t_extrusao_pesagens(user, periodo: str = "", inicio: str = "", fim: str = "", maquina: str = "") -> dict:
    from app.mes import extrusao_calibracao
    p = _periodo(periodo, inicio, fim, padrao="30d")
    m = _maquina(maquina)
    lista = extrusao_calibracao.listar_pesagens(p["ini_ms"], p["fim_ms"], _mid(m), limite=200)
    boas = [x for x in lista if x["confiavel"] and x["diferenca_pct"] is not None]
    campos = ("maquina_nome", "ordem_numero", "produto_codigo", "ini_ms", "fim_ms", "kg_pesado", "kg_estimado",
              "diferenca_pct", "k_medido", "rpm_media", "parado_s", "situacao", "origem", "usuario", "aplicada_por",
              "observacao")
    return {"periodo": p["texto"],
            "resumo": {"pesagens": len(lista), "confiaveis": len(boas), "aguardando": sum(x["pendente"] for x in lista),
                       "erro_medio_pct": round(sum(abs(x["diferenca_pct"]) for x in boas) / len(boas), 1) if boas else None},
            "pesagens": [{**{k: x.get(k) for k in campos}, "k_usado": x["k_antes"],
                          "cobertura_pct": round((x["cobertura"] or 0) * 100, 1), "confiavel": x["confiavel"]}
                         for x in lista],
            "alertas": [a["texto"] for a in extrusao_calibracao.alertas()]}


@_ferramenta(
    "extrusao_historico_k", "Histórico do k",
    "Histórico da vazão específica k (kg/h por rpm do motor) de uma extrusora — o padrão dela ou o de um "
    "produto: cada valor que vigorou (cadastro, pesagem aplicada, API, exclusão; quem e quando), os k medidos "
    "nas pesagens e a tendência dos últimos 90 dias.",
    {"maquina": {"type": "string", "description": "Código ou nome da extrusora"},
     "produto": {"type": "string", "description": "Código do produto (vazio = k padrão da extrusora)"}},
    ["maquina"], modulo="extrusao")
def t_extrusao_historico_k(user, maquina: str, produto: str = "") -> dict:
    from app.mes import cadastros, extrusao_calibracao
    m = _maquina(maquina)
    pid = None
    if (produto or "").strip():
        pr = cadastros.obter_produto_por_codigo(produto.strip())
        if not pr:
            raise ValueError(f"Produto '{produto}' não encontrado.")
        pid = pr["id"]
    h = extrusao_calibracao.historico_k(m["id"], pid)
    return {"maquina": h["maquina"]["nome"], "produto": produto or "padrão da extrusora", "k_atual": h["k_atual"],
            "usa_o_k_padrao": h["k_atual_do_padrao"] or None, "tendencia_90_dias": h["tendencia"],
            "vigente": [{"k": v["k"] if v["k"] is not None else "vazão excluída", "k_anterior": v["k_anterior"],
                         "origem": v["origem_nome"], "por": v["usuario"], "em_ms": v["criado_ms"]} for v in h["vigente"]],
            "medidos": [{"fim_ms": x["fim_ms"], "k_medido": x["k_medido"], "kg_pesado": x["kg_pesado"],
                         "diferenca_pct": x["diferenca_pct"], "confiavel": x["confiavel"],
                         "aplicada": bool(x["aplicada"])} for x in h["medidos"]]}


@_ferramenta(
    "extrusao_saude", "Saúde da coleta (extrusão)",
    "Saúde da coleta das extrusoras no período: % do tempo com leitura de rpm, intervalo entre leituras, "
    "lacunas (mais de 90 s sem leitura não soma kg), reinícios e saltos do totalizador, rpm × totalizador, "
    "tempo de rosca em vazio e pesado × estimado, com os avisos.", {**P_PERIODO, **P_MAQUINA}, modulo="extrusao")
def t_extrusao_saude(user, periodo: str = "", inicio: str = "", fim: str = "", maquina: str = "") -> dict:
    from app.mes import extrusao_painel
    p = _periodo(periodo, inicio, fim, padrao="hoje")
    m = _maquina(maquina)
    return {"periodo": p["texto"], "extrusoras": extrusao_painel.saude(p["ini_ms"], p["fim_ms"], _mid(m))}
