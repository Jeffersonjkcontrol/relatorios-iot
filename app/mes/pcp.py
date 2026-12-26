"""PCP / Programação (módulo PCP): sequência de OPs por máquina e Gantt.

Como a programação é calculada (sempre na hora, nada fica gravado além da fila):
- Cada máquina tem a sua fila: primeiro a OP que está rodando, depois as outras
  pela prioridade (a ordem que o PCP arrasta na tela).
- Duração = quantidade que falta ÷ ritmo. Ritmo da OP rodando: o real das últimas
  2 h (previsao.py); das demais: 3600 ÷ ciclo padrão × cavidades — na extrusora,
  a vazão nominal (kg/h) do produto nela, senão a vazão padrão dela.
- Troca de molde entre OPs seguidas com molde diferente (ou produto diferente,
  quando o molde não está informado) consome `pcp_setup_min` minutos. Na
  extrusora, a troca é de produto ou de matriz (o molde da OP, quando informado),
  e a que volta para uma cor mais clara (tom menor no cadastro do produto) soma
  `pcp_purga_min`. "Ordenar por cor" (`ordenar_por_cor`) põe a fila da extrusora do
  claro ao escuro, a partir da cor que está rodando; sem ele vale a fila arrastada.
- A extrusora só programa OP em kg: OP de produto em peças não vai para a fila
  dela pela tela, e a que já estiver lá fica marcada, fora do gráfico.
- O tempo só corre dentro dos turnos cadastrados (sem turnos: 24 h por dia).
  Paradas não planejadas não entram: a previsão é o "se tudo correr bem".
- Atrasada = termina depois do fim do dia do prazo (data_fim_prev da OP).
- `rodando` = a OP está aberta na máquina. Se a máquina produz agora é outra coisa, e quem
  diz é `com_situacao`, com o mesmo estado da Fábrica e da TV.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import timedelta

from app.mes import cadastros, config, ordens, previsao, producao, tempo, unidades
from app.mes import ritmo as nominal
from app.mes.db import agora_ms, get_conn
from app.modulos import registro as modulos

DIA_MS = 86_400_000
HORA_MS = 3_600_000
HORIZONTE_DIAS = 180            # além disso o calendário corre 24 h (só para não travar)


def ordens_no_pcp() -> bool:
    """Onde se planeja a OP (nova, completar, liberar, editar, cancelar e reabrir). Com o PCP em uso, na aba
    Ordens dele, e a Fábrica só executa. Sem o módulo, com a licença vencida ou com o PCP escondido do menu,
    tudo em Fábrica → Ordens: criar OP é do MES e nunca para por causa do PCP."""
    return modulos.visivel("pcp") and modulos.liberado("pcp", escrita=True)


def onde_planejar() -> str:
    """A tela da regra acima, pelo nome do menu."""
    return "PCP → Ordens" if ordens_no_pcp() else "Fábrica → Ordens"


def link_planejar() -> str:
    """O endereço dela: com ?op=<número>#ordens, abre a OP."""
    return "/pcp" if ordens_no_pcp() else "/mes"


def janelas_de_trabalho(ini_ms: int, fim_ms: int, turnos: list) -> list[tuple[int, int]]:
    """Intervalos [a, b) de trabalho entre ini e fim, pelos turnos (unidos e ordenados)."""
    if not turnos:
        return [(ini_ms, fim_ms)]
    brutos = []
    d = tempo.ms_para_dt(ini_ms).date() - timedelta(days=1)       # turno da véspera que cruza a meia-noite
    ultimo = tempo.ms_para_dt(fim_ms).date()
    while d <= ultimo:
        for t in turnos:
            if d.weekday() in t.dias:
                a, b = tempo.janela_turno(d.isoformat(), t)
                a, b = max(a, ini_ms), min(b, fim_ms)
                if a < b:
                    brutos.append((a, b))
        d += timedelta(days=1)
    brutos.sort()
    unidos: list[tuple[int, int]] = []
    for a, b in brutos:
        if unidos and a <= unidos[-1][1]:
            unidos[-1] = (unidos[-1][0], max(unidos[-1][1], b))
        else:
            unidos.append((a, b))
    return unidos


class Calendario:
    def __init__(self, inicio_ms: int, turnos: list, horizonte_dias: int = HORIZONTE_DIAS):
        self.fim = inicio_ms + horizonte_dias * DIA_MS
        self.janelas = janelas_de_trabalho(inicio_ms, self.fim, turnos)
        self._fins = [b for _, b in self.janelas]

    def avancar(self, t: int, duracao_ms: int) -> tuple[int, int]:
        """(início efetivo, fim) de um trabalho de `duracao_ms` que pode começar em t."""
        inicio = None
        i = bisect_right(self._fins, t)
        restante = max(0, duracao_ms)
        for a, b in self.janelas[i:]:
            a = max(a, t)
            if a >= b:
                continue
            if inicio is None:
                inicio = a
                if restante == 0:
                    return a, a
            if restante <= b - a:
                return inicio, a + restante
            restante -= b - a
        base = max(t, self.fim)
        return (inicio if inicio is not None else base), base + restante

    def disponivel(self, a: int, b: int) -> int:
        """Milissegundos de trabalho dentro de [a, b)."""
        return sum(max(0, min(y, b) - max(x, a)) for x, y in self.janelas)


def _prazo_ms(prazo) -> int | None:
    if not prazo:
        return None
    try:
        return tempo.parse_local(str(prazo)[:10]) + DIA_MS          # vale até o fim do dia
    except ValueError:
        return None


def programar(agora: int | None = None, dias_vista: int = 14) -> dict:
    """Programação de todas as OPs abertas por máquina."""
    agora = agora or agora_ms()
    turnos = cadastros.turnos_ativos()
    cal = Calendario(agora, turnos)
    setup_ms = max(0, config.get_int("pcp_setup_min", 60)) * 60_000
    purga_ms = max(0, config.get_int("pcp_purga_min", 60)) * 60_000
    ops = ordens.listar(status=list(ordens.ABERTAS), limite=5000)
    with get_conn() as c:
        previsao.prever(c, ops, agora)
        rodando = {r["ordem_id"]: (r["maquina_id"], r["inicio_ms"]) for r in c.execute(
            "SELECT ordem_id, maquina_id, MIN(inicio_ms) AS inicio_ms FROM ordem_execucoes "
            "WHERE fim_ms IS NULL GROUP BY ordem_id")}
        rodando_maq = {(r["ordem_id"], r["maquina_id"]): r["inicio_ms"] for r in c.execute(
            "SELECT ordem_id, maquina_id, inicio_ms FROM ordem_execucoes WHERE fim_ms IS NULL")}
    maquinas = [m for m in cadastros.listar_maquinas() if m.get("ativo", 1)]
    filas: dict[int | None, list[dict]] = {m["id"]: [] for m in maquinas}
    for o in ops:
        if o.get("linhas"):
            # OP de conjunto: cada peça entra na fila da máquina dela
            for l in o["linhas"]:
                maq = l["maquina_id"] if l["maquina_id"] in filas else None
                filas.setdefault(maq, []).append(_parte(o, l, rodando_maq.get((o["id"], l["maquina_id"]))))
            continue
        maq = rodando[o["id"]][0] if o["id"] in rodando else o["maquina_id"]
        o["_rodando_ms"] = rodando[o["id"]][1] if o["id"] in rodando else None
        filas.setdefault(maq if maq in filas else None, []).append(o)
    extrusoras = {m["id"] for m in maquinas if m.get("tipo") == "extrusora"}
    with get_conn() as c:          # vazão nominal de cada produto em kg na extrusora da fila
        vazoes = {(mid, o["produto_id"]): nominal.vazao_h(c, mid, o["produto_id"], o.get("unidade"))
                  for mid, fila in filas.items() if mid in extrusoras for o in fila}

    def chave(o):
        if o["_rodando_ms"] is not None:
            return (0, o["_rodando_ms"], 0)
        return (1, o["prioridade"], o["id"])

    semana = (agora, agora + 7 * DIA_MS)
    disp_semana = cal.disponivel(*semana)
    resultado, sem_maquina, atrasadas, sem_ciclo, sem_vazao = [], [], set(), 0, 0
    for m in maquinas + [None]:
        mid = m["id"] if m else None
        fila = sorted(filas.get(mid, []), key=chave)
        cursor, anterior, barras, ocupado = agora, None, [], 0
        tom_ant, purgas = None, 0                  # extrusora: tom da cor da OP anterior
        for o in fila:
            unidade = o.get("unidade") or unidades.PC
            b = {"ordem_id": o["id"], "numero": o["numero"], "status": o["status"],
                 "rodando": o["_rodando_ms"] is not None, "peca": o.get("_peca"),
                 "maquinas": o.get("exec_maquinas"),         # onde a OP roda agora (pode ser em mais de uma)
                 "incompleta": o["cadastro_incompleto"],     # nasceu do cartão: falta o produto ou a quantidade
                 "produto": o["produto_descricao"] or o["produto_codigo"] or "",
                 "produto_codigo": o["produto_codigo"], "molde_codigo": o["molde_codigo"], "cliente": o["cliente"],
                 "pedido": o["pedido"], "quantidade": o["quantidade"], "boas": o["qtd_boas"],
                 "cor": o.get("produto_cor") or "", "cor_tom": o.get("produto_cor_tom"), "purga": False,
                 "unidade": unidade, "sigla": unidades.sigla(unidade),
                 "restante": o["restante"], "prazo": o["data_fim_prev"], "prioridade": o["prioridade"],
                 "ciclo_s": o["ciclo_efetivo_s"], "cavidades": o["cavidades_efetivas"],
                 "setup_ini_ms": None, "setup_fim_ms": None, "inicio_ms": None, "fim_ms": None,
                 "horas": None, "ritmo_h": None, "base": None, "atrasada": False, "folga_h": None, "aviso": ""}
            barras.append(b)
            if mid is None:
                b["aviso"] = "sem máquina"
                continue
            if not o["restante"]:
                b["aviso"] = "sem quantidade" if o["restante"] is None else "quantidade atingida"
                continue
            if mid in extrusoras and unidades.tipo(unidade) != unidades.KG:
                b["aviso"] = "produto em peças numa extrusora"
                continue
            ritmo = o.get("ritmo_h") if b["rodando"] else None
            base = o.get("previsao_base") if ritmo else None
            if not ritmo:
                ritmo, base = nominal.por_hora(o["ciclo_efetivo_s"], o["cavidades_efetivas"], unidade,
                                               vazoes.get((mid, o["produto_id"]))), "teorico"
            if not ritmo:
                b["aviso"] = "sem " + nominal.falta(unidade)
                if unidades.tipo(unidade) == unidades.KG:
                    sem_vazao += 1
                else:
                    sem_ciclo += 1
                continue
            # extrusora: produto (cor, receita) ou matriz diferente é troca; injetora: o molde
            identidade = (o["molde_id"], o["produto_id"]) if mid in extrusoras \
                else o["molde_id"] or ("p", o["produto_id"])
            tom = o.get("produto_cor_tom") if mid in extrusoras else None
            troca = anterior is not None and identidade != anterior and not b["rodando"]
            # extrusora voltando para uma cor mais clara: a troca leva a purga
            b["purga"] = troca and tom is not None and tom_ant is not None and tom < tom_ant
            duracao_troca = setup_ms + (purga_ms if b["purga"] else 0)
            if troca and duracao_troca:
                b["setup_ini_ms"], b["setup_fim_ms"] = cal.avancar(cursor, duracao_troca)
                ocupado += cal.disponivel(max(b["setup_ini_ms"], semana[0]), min(b["setup_fim_ms"], semana[1]))
                cursor = b["setup_fim_ms"]
            purgas += b["purga"]
            tom_ant = tom
            dur = int(o["restante"] / ritmo * HORA_MS)
            b["inicio_ms"], b["fim_ms"] = cal.avancar(cursor, dur)
            if b["rodando"]:
                b["inicio_ms"] = min(b["inicio_ms"], o["_rodando_ms"])
            b["horas"], b["ritmo_h"], b["base"] = round(dur / HORA_MS, 2), nominal.arredondar_h(ritmo, unidade), base
            ocupado += cal.disponivel(max(cursor, semana[0]), min(b["fim_ms"], semana[1]))
            cursor, anterior = b["fim_ms"], identidade
            prazo = _prazo_ms(o["data_fim_prev"])
            if prazo:
                b["atrasada"] = b["fim_ms"] > prazo
                b["folga_h"] = round((prazo - b["fim_ms"]) / HORA_MS, 1)
                if b["atrasada"]:
                    atrasadas.add(o["id"])
        if m is None:
            sem_maquina = barras
            continue
        resultado.append({"id": mid, "codigo": m["codigo"], "nome": m["nome"] or m["codigo"],
                          "tipo": m.get("tipo") or "injetora", "ops": barras, "purgas": purgas,
                          "fim_ms": cursor if barras else None,
                          "carga_semana_h": round(ocupado / HORA_MS, 1),
                          "disponivel_semana_h": round(disp_semana / HORA_MS, 1),
                          "carga_pct": round(ocupado / disp_semana * 100) if disp_semana else None})
    vista_fim = agora + max(1, min(dias_vista, 60)) * DIA_MS
    return {"agora": agora, "vista_fim_ms": vista_fim, "setup_min": setup_ms // 60_000,
            "purga_min": purga_ms // 60_000, "com_turnos": bool(turnos),
            "janelas": [list(j) for j in janelas_de_trabalho(agora, vista_fim, turnos)] if turnos else [],
            "maquinas": resultado, "sem_maquina": sem_maquina,
            # a OP de conjunto está em mais de uma fila, e é uma só
            "resumo": {"ops": len({o["id"] for o in ops}), "atrasadas": len(atrasadas),
                       "sem_maquina": len(sem_maquina), "sem_ciclo": sem_ciclo, "sem_vazao": sem_vazao}}


def com_situacao(prog: dict) -> dict:
    """A programação com a situação de cada máquina agora, a mesma da Fábrica e da TV. A OP pode estar na
    máquina com ela parada: nada sai dela, e a previsão conta como se voltasse agora."""
    estados = {e["id"]: e for e in producao.estado_maquinas()}
    nomes = {m["id"]: m["nome"] for m in prog["maquinas"]}
    fila = {b["ordem_id"]: m["nome"] for m in prog["maquinas"] for b in m["ops"] if not b["peca"]}
    produzindo: dict[int, list[int]] = {}                       # OP -> máquinas em que ela sai agora
    for e in estados.values():
        if e["op"] and e["status"] == "produzindo" and e["id"] in nomes:
            produzindo.setdefault(e["op"]["id"], []).append(e["id"])
    for m in prog["maquinas"]:
        e = estados.get(m["id"]) or {"status": "sem_dados", "parada": None, "op": None}
        op, parada = e["op"], e["parada"]
        m["situacao"] = e["status"]
        m["parada"] = {"motivo": parada["nome"], "duracao_s": parada["duracao_s"]} if parada else None
        # a OP aberta em duas máquinas fica só na fila da primeira
        m["op_de_outra_fila"] = {"numero": op["numero"], "fila": fila.get(op["id"])} \
            if op and all(b["ordem_id"] != op["id"] for b in m["ops"]) else None
    # em "sem máquina" também: a OP pode estar aberta numa máquina que saiu do MES
    for mid, itens in [*((m["id"], m["ops"]) for m in prog["maquinas"]), (None, prog["sem_maquina"])]:
        for b in itens:
            onde = produzindo.get(b["ordem_id"], []) if b["rodando"] else []
            b["produzindo_em"] = [nomes[i] for i in onde if not b["peca"] or i == mid]
    return prog


def _parte(o: dict, l: dict, rodando_ms: int | None) -> dict:
    """Uma peça de OP de conjunto como item da fila da máquina dela."""
    ppc = l["pecas_por_conjunto"]
    return {**o, "molde_id": l["molde_id"], "molde_codigo": l["molde_codigo"], "_rodando_ms": rodando_ms,
            "_peca": f"{l['molde_codigo']}" + (f" ×{ppc}" if ppc > 1 else ""),
            "quantidade": l["necessarias"] or 0, "qtd_boas": l["boas"], "restante": l["restante_pecas"],
            "ciclo_efetivo_s": l["ciclo_s"], "cavidades_efetivas": l["cavidades"],
            "ritmo_h": l.get("ritmo_h"), "previsao_base": l.get("previsao_base")}


def fim_por_ordem(agora: int | None = None) -> dict[int, int]:
    """{ordem_id: fim previsto} — usado pelos pedidos para comparar com o prazo.
    OP de conjunto: o fim da última peça."""
    p = programar(agora)
    out: dict[int, int] = {}
    for m in p["maquinas"]:
        for b in m["ops"]:
            if b["fim_ms"]:
                out[b["ordem_id"]] = max(out.get(b["ordem_id"], 0), b["fim_ms"])
    return out


def sequenciar(maquina_id: int | None, ordem_ids: list, usuario: str = "") -> None:
    """Grava a fila de uma máquina (ou a lista "sem máquina") na ordem recebida.
    A OP que está rodando não muda de máquina por aqui."""
    if not isinstance(ordem_ids, list):
        raise ValueError("Lista de OPs inválida.")
    agora = agora_ms()
    with get_conn() as c:
        destino = None
        if maquina_id:
            destino = c.execute("SELECT id, nome, codigo, tipo FROM maquinas WHERE id = ?",
                                (int(maquina_id),)).fetchone()
            if not destino:
                raise ValueError("Máquina não encontrada.")
        posicao = 10
        for oid in ordem_ids:
            o = c.execute("SELECT o.id, o.numero, o.status, o.maquina_id, o.unidade, p.unidade AS produto_unidade, "
                          "q.nome AS maquina_nome FROM ordens o LEFT JOIN maquinas q ON q.id = o.maquina_id "
                          "LEFT JOIN produtos p ON p.id = o.produto_id WHERE o.id = ?", (int(oid),)).fetchone()
            if not o:
                raise ValueError("OP não encontrada.")
            if o["status"] not in ordens.ABERTAS:
                raise ValueError(f"OP {o['numero']} já está {ordens.ROTULOS[o['status']].lower()}.")
            if c.execute("SELECT 1 FROM ordem_moldes WHERE ordem_id = ? LIMIT 1", (o["id"],)).fetchone():
                # conjunto: a máquina de cada peça é definida na OP; aqui só muda a prioridade
                c.execute("UPDATE ordens SET prioridade = ?, atualizado_ms = ? WHERE id = ?", (posicao, agora, o["id"]))
                posicao += 10
                continue
            rodando = c.execute("SELECT maquina_id FROM ordem_execucoes WHERE ordem_id = ? AND fim_ms IS NULL",
                                (o["id"],)).fetchone()
            if rodando:
                if destino and rodando["maquina_id"] != destino["id"]:
                    raise ValueError(f"OP {o['numero']} está rodando em outra máquina: pause-a antes de mudar.")
                continue
            novo = destino["id"] if destino else None
            if o["maquina_id"] != novo and destino and destino["tipo"] == "extrusora" \
                    and unidades.da_linha(o["produto_unidade"], o["unidade"]) != unidades.KG:
                raise ValueError(f"A {destino['nome'] or destino['codigo']} é uma extrusora e produz em kg — "
                                 f"o produto da OP {o['numero']} está em peças.")
            if o["maquina_id"] != novo:
                ordens._evento(c, o["id"], "replanejada",
                               f"máquina: {o['maquina_nome'] or 'nenhuma'} → {destino['nome'] if destino else 'nenhuma'}",
                               usuario, agora)
            c.execute("UPDATE ordens SET maquina_id = ?, prioridade = ?, atualizado_ms = ? WHERE id = ?",
                      (novo, posicao, agora, o["id"]))
            posicao += 10


# ------------------------------------------------------------ ordem de cores
def _grupo_cor(b: dict) -> tuple:
    return b.get("cor_tom"), b.get("molde_codigo"), b.get("produto_codigo")


def ordem_por_cor(fila: list[dict], rodando: dict | None = None) -> list[dict]:
    """A fila da extrusora do claro ao escuro (tom do cadastro do produto, 0 a 9).

    Começa na cor que está rodando: primeiro os tons iguais ou mais escuros que ela
    (o mesmo produto dela antes de tudo, sem troca), depois uma volta só para os mais
    claros (uma purga). No mesmo tom, o mesmo produto na mesma matriz fica junto e os
    grupos seguem o prazo mais cedo. OP de produto sem tom vai para o fim, na ordem
    em que estava."""
    tom_atual = rodando.get("cor_tom") if rodando else None
    atual = _grupo_cor(rodando) if rodando else None

    def prazo(b: dict) -> float:
        return _prazo_ms(b.get("prazo")) or float("inf")

    grupos: dict[tuple, list[tuple[int, dict]]] = {}
    for pos, b in enumerate(fila):
        if b.get("cor_tom") is not None:
            grupos.setdefault(_grupo_cor(b), []).append((pos, b))

    def volta(tom: int) -> tuple[int, int]:
        return (0, tom) if tom_atual is None or tom >= tom_atual else (1, tom)

    chaves = sorted(grupos, key=lambda k: (volta(k[0]), k != atual, min(prazo(b) for _, b in grupos[k]),
                                           grupos[k][0][0]))
    em_ordem = [b for k in chaves for _, b in sorted(grupos[k], key=lambda x: (prazo(x[1]), x[0]))]
    return em_ordem + [b for b in fila if b.get("cor_tom") is None]


def ordenar_por_cor(maquina_id, usuario: str = "") -> dict:
    """Grava a fila da extrusora na ordem de `ordem_por_cor`; a OP que está rodando
    continua no topo e dá a cor de partida."""
    try:
        mid = int(maquina_id)
    except (TypeError, ValueError):
        raise ValueError("Escolha a extrusora.")
    m = next((x for x in programar()["maquinas"] if x["id"] == mid), None)
    if not m:
        raise ValueError("Máquina não encontrada.")
    if m["tipo"] != "extrusora":
        raise ValueError(f"A {m['nome']} não é uma extrusora: a ordem por cor vale para a fila de uma extrusora.")
    rodando = [b for b in m["ops"] if b["rodando"]]
    fila = [b for b in m["ops"] if not b["rodando"]]
    nova = ordem_por_cor(fila, rodando[0] if rodando else None)
    ids = list(dict.fromkeys(b["ordem_id"] for b in nova))
    if ids:
        sequenciar(mid, ids, usuario)
    # para o aviso "cadastre o tom": OP sem produto (a que a coleta abriu pelo cartão) não conta
    return {"ordem_ids": ids, "sem_tom": sum(1 for b in fila if b.get("cor_tom") is None and b.get("produto_codigo"))}
