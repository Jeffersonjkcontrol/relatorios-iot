"""Ingestão: pontos brutos da plataforma IoT -> fatos do MES.

Recebe, por máquina, as séries já buscadas pelo coletor (por PAPEL, não pelo
label da plataforma) e grava:

    ciclo        -> ciclos          tempo de ciclo; o contexto traz a OP e/ou o molde
    contador     -> contagens       delta do totalizador = peças produzidas
    parada       -> paradas         eventos reconstruídos das transições 0/1
    op           -> execuções       cartão de OP batido no leitor da máquina
    motivo       -> motivo da parada (cartão de máquina)
    funcionario / cod_fun           operador da parada e da genealogia
    qualidade, bloqueio, reinicio,
    cavidade, alerta                guardados em `sinais` para consulta

Quatro fatos medidos em campo moldam este módulo:

1. O firmware V12.x publica `ciclo` a cada 2 ciclos da máquina (o Display 43B, a
   cada um), e o totalizador conta todas as peças. Por isso a PRODUÇÃO vem do
   contador; o ciclo serve para tempo de ciclo e para saber qual OP/molde está na
   máquina.
2. O totalizador sai a cada 15 min (ou 5), e a leitura das 14:00 cobre o que foi
   feito das 13:45 às 14:00. Cada contagem é atribuída ao MEIO do intervalo que
   cobre (ref_ms) — senão o fim de cada turno cairia no turno seguinte.
3. `parada = 1` só é publicado depois de N minutos sem injeção. O início real da
   parada é o instante do sinal menos esse atraso.
4. O painel zera o totalizador no cartão de OP, mesmo no da OP que já estava nele, e só
   nesse: o de molde tira a OP do contexto, e a contagem segue de onde estava. Antes de
   zerar ele publica a contagem final, com a OP que estava nele; no 1º cartão não havia
   nenhuma, e ela sai já com a OP nova. Sem rede, ele guarda essa contagem e o cartão.
   Quando a rede volta, os dois saem logo depois da leitura do período, que já é da OP nova.

Tudo é idempotente — reprocessar o mesmo lote de pontos não duplica nada: ciclos
têm chave única (máquina, instante) e as séries de estado (contador, parada) só
aceitam pontos posteriores ao último gravado.
"""
from __future__ import annotations

import json
import sqlite3
from bisect import bisect_right
from dataclasses import asdict, dataclass, field

from app.cadastros import _normalize_codigo, codigos_da_classe
from app.mes import cadastros, config, conjunto, eventos, lotes, molde_ctx, ordens, processo, tempo, unidades
from app.mes.db import agora_ms
from app.mes.lotes import Atribuidor
from app.transforms import get_transform

PAPEIS = ("ciclo", "contador", "parada", "cavidade", "alerta", "motivo", "funcionario",
          "cod_fun", "op", "qualidade", "bloqueio", "reinicio", "refugo")
# Papéis de extrusora (app/mes/extrusao.py): rpm e o totalizador de rotações
PAPEIS_EXTRUSORA = ("rpm", "rotacoes")
# Papéis guardados como vieram (os demais viram fatos em tabelas próprias)
PAPEIS_DE_SINAL = ("cavidade", "alerta", "motivo", "funcionario", "cod_fun", "op",
                   "qualidade", "bloqueio", "reinicio")

TAXA_MAX_PECAS_S = 40                    # acima disso o salto do contador é erro, não produção
DUR_MAX_CICLO_MS = 6 * 3600 * 1000
ALERTA_MAX_MS = 3600 * 1000
MEIO_INTERVALO_MAX_MS = 15 * 60 * 1000   # atribuição recua no máximo 15 min (intervalo de 30)
ANTES_MOTIVO_MS = 10 * 60 * 1000         # cartão batido um pouco antes de a máquina parar
DEPOIS_MOTIVO_MS = 2 * 60 * 1000
MAX_IDADE_FUNC_MS = 24 * 3600 * 1000
RETORNO_ESPURIO_MS = 2 * 60 * 1000       # ciclo da OP anterior que chega logo após a troca
JANELA_AUTO_INICIO_MS = 30 * 60 * 1000   # início automático de OP só com dado "de agora"
JANELA_EVENTO_MS = 30 * 60 * 1000        # webhooks só para o que é recente (não inundar no histórico)
FOLGA_CARTAO_MS = 1000                   # o cartão de OP e a contagem que o painel fecha com ele saem juntos


@dataclass
class Ponto:
    ts_ms: int
    valor: float | None
    contexto: dict | None = None


def _variaveis_padrao() -> dict[str, str]:
    return {papel: config.PADROES[chave] for papel, chave in config.PAPEL_PARA_CONFIG.items()}


@dataclass
class Opcoes:
    plataforma: str = "jkcontrol"
    variaveis: dict[str, str] = field(default_factory=_variaveis_padrao)   # papel -> label
    ctx_op: str = "op_rfid"
    ctx_molde: str = "molde"
    alerta_padrao_ms: int = 300_000
    auto_cadastrar_moldes: bool = True
    auto_iniciar_op: bool = True
    auto_concluir_na_troca: bool = True
    codigos_liberacao: frozenset = frozenset()   # cartões de máquina que NÃO são motivo de parada
    processo: bool = False                       # módulo Processo e receitas: grava as leituras de processo

    @classmethod
    def da_config(cls, cfg: dict[str, str] | None = None) -> "Opcoes":
        cfg = cfg or config.todas()
        extras = processo.papeis_de_coleta()            # {'proc:<id>': label}; vazio sem o módulo
        from app.modulos import registro
        return cls(
            plataforma=cfg["plataforma"],
            variaveis={**config.variaveis(cfg), **extras},
            processo=registro.liberado("processo", escrita=True),
            ctx_op=cfg.get("ctx_op", "").strip(),
            ctx_molde=cfg.get("ctx_molde", "").strip(),
            alerta_padrao_ms=max(0, int(float(cfg.get("alerta_parada_s") or 0))) * 1000,
            auto_cadastrar_moldes=cfg["auto_cadastrar_moldes"] == "1",
            auto_iniciar_op=cfg["auto_iniciar_op"] == "1",
            auto_concluir_na_troca=cfg["auto_concluir_na_troca"] == "1",
            codigos_liberacao=liberacoes_cadastradas(),
        )


def liberacoes_cadastradas() -> frozenset:
    """Códigos de cartão de máquina cadastrados como 'produção (liberação)'."""
    return frozenset(codigos_da_classe("producao"))


@dataclass
class Resumo:
    ciclos: int = 0
    contagens: int = 0
    pecas: int = 0
    paradas_abertas: int = 0
    paradas_fechadas: int = 0
    moldes_novos: int = 0
    ops_criadas: int = 0
    ops_iniciadas: int = 0
    reinicios_contador: int = 0
    saltos_descartados: int = 0
    refugos: int = 0                      # apontados na tela da própria máquina
    kg: float = 0.0                       # extrusoras (as peças ficam em `pecas`)
    maquinas: int = 0
    erros: list[str] = field(default_factory=list)

    def somar(self, outro: "Resumo") -> None:
        for campo, valor in asdict(outro).items():
            if campo == "erros":
                self.erros.extend(valor)
            else:
                setattr(self, campo, getattr(self, campo) + valor)

    def as_dict(self) -> dict:
        return asdict(self)


# ------------------------------------------------------------------ utilidades
def _numero(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def alerta_em_ms(valor) -> int | None:
    """Tempo de alerta de parada da plataforma em ms, lido como o firmware lê.

    O Display 43B recebe segundos: valor abaixo de 1000 é segundos, de 1000 para cima
    é ms. O firmware V12.23 sempre recebeu ms (300000), que a regra mantém. Ler igual
    ao firmware põe o início da parada no instante em que ele começou a contar."""
    v = _numero(valor)
    if v is None:
        return None
    ms = int(v)                          # o firmware recebe inteiro: corta as casas
    if ms <= 0:
        return None
    return ms * 1000 if ms < 1000 else ms


def _ordenados(pontos: list[Ponto] | None) -> list[Ponto]:
    return sorted(pontos or [], key=lambda p: p.ts_ms)


def duracao_ms(valor, plataforma: str, var_ciclo: str = "ciclo") -> int | None:
    """Tempo de ciclo em ms, a partir do valor bruto publicado.

    Usa a transformação cadastrada em app/transforms.py; sem ela, deduz a
    unidade (ciclo de injeção nunca passa de 1000 s, então >= 1000 é ms).
    """
    v = _numero(valor)
    if v is None or v <= 0:
        return None
    tr = get_transform(plataforma, var_ciclo)
    segundos = v * tr.factor if tr else (v / 1000 if v >= 1000 else v)
    ms = int(round(segundos * 1000))
    return ms if 0 < ms <= DUR_MAX_CICLO_MS else None


def op_do_contexto(contexto, chave: str) -> str | None:
    """Nº da OP que o dispositivo anexou ao ponto (cartão de OP batido no leitor)."""
    if not chave or not isinstance(contexto, dict):
        return None
    numero = str(contexto.get(chave) or "").strip()[:40]
    return numero or None


def codigo_do_ponto(p: Ponto, papel: str, chave: str) -> str | None:
    """Código textual de um evento de cartão.

    O firmware publica valor 1 e o conteúdo do cartão no contexto
    ({"maq_rfid": "30"}); firmwares mais simples mandam o código como valor.
    """
    ctx = p.contexto if isinstance(p.contexto, dict) else {}
    if papel == "qualidade":
        status = str(ctx.get("status") or "").strip().lower()
        if status:
            return status[:20]
        v = _numero(p.valor)
        return None if v is None else ("aprovado" if v >= 0.5 else "reprovado")
    if papel == "op":
        return op_do_contexto(ctx, chave)
    if papel in ("motivo", "funcionario", "cod_fun"):
        bruto = ctx.get(chave)
        if bruto is None or str(bruto).strip() == "":
            bruto = _numero(p.valor)
            if bruto is None:
                return None
        return _normalize_codigo(bruto)[:40] or None
    return None


class _Serie:
    """Último valor conhecido de um sinal numérico num instante (cavidade, alerta)."""

    def __init__(self, c: sqlite3.Connection, maquina_id: int, papel: str, novos: list[Ponto]):
        pontos = {r["ts_ms"]: r["valor"] for r in c.execute(
            "SELECT ts_ms, valor FROM sinais WHERE maquina_id = ? AND variavel = ?", (maquina_id, papel))}
        for p in novos:
            if _numero(p.valor) is not None:
                pontos[p.ts_ms] = p.valor
        self._ts = sorted(pontos)
        self._val = [pontos[t] for t in self._ts]

    def em(self, ts_ms: int) -> float | None:
        if not self._ts:
            return None
        # antes do 1º registro, o primeiro valor conhecido é o melhor palpite
        return self._val[max(0, bisect_right(self._ts, ts_ms) - 1)]


class _MoldeAtual:
    """Molde em uso num instante: o do ciclo mais recente até ali."""

    def __init__(self, c: sqlite3.Connection, maquina_id: int):
        self._c, self._mid = c, maquina_id
        self._ts: list[int] = []
        self._ids: list[int] = []
        self._cache_banco: dict[int, int | None] = {}

    def registrar(self, ts_ms: int, molde_id: int) -> None:
        self._ts.append(ts_ms)
        self._ids.append(molde_id)

    def em(self, ts_ms: int) -> int | None:
        i = bisect_right(self._ts, ts_ms) - 1
        if i >= 0:
            return self._ids[i]
        if ts_ms not in self._cache_banco:   # anterior aos ciclos deste lote de trabalho
            row = self._c.execute(
                "SELECT molde_id FROM ciclos WHERE maquina_id = ? AND ts_ms <= ? AND molde_id IS NOT NULL "
                "ORDER BY ts_ms DESC LIMIT 1", (self._mid, ts_ms)).fetchone()
            self._cache_banco[ts_ms] = row["molde_id"] if row else None
        return self._cache_banco[ts_ms]


class _Ops:
    """OPs apontadas pelo cartão: cria as desconhecidas e mantém as execuções."""

    def __init__(self, c, maquina: dict, opcoes: Opcoes, agora: int, resumo: Resumo):
        self.c, self.maquina, self.opcoes, self.agora, self.resumo = c, maquina, opcoes, agora, resumo
        self._ids: dict[str, int] = {}
        self._moldes: dict[int, int | None] = {}
        self.sairam: dict[int, int] = {}          # ordem_id -> instante em que saiu da máquina

    def id_de(self, numero: str, ts_ms: int) -> int:
        chave = numero.lower()
        if chave not in self._ids:
            recente = self.agora - ts_ms <= JANELA_EVENTO_MS
            ordem_id, criada = ordens.garantir_do_chao(self.c, numero, ts_ms, self.maquina, publicar=recente)
            self._ids[chave] = ordem_id
            self.resumo.ops_criadas += criada
        return self._ids[chave]

    def molde_de(self, ordem_id: int) -> int | None:
        """Molde que esta máquina roda para a OP. No conjunto, o da peça desta máquina."""
        if ordem_id not in self._moldes:
            eh_conj, molde = conjunto.molde_na_maquina(self.c, ordem_id, self.maquina["id"])
            if not eh_conj:
                row = self.c.execute("SELECT molde_id FROM ordens WHERE id = ?", (ordem_id,)).fetchone()
                molde = row["molde_id"] if row else None
            self._moldes[ordem_id] = molde
        return self._moldes[ordem_id]

    def sincronizar(self, eventos_op: list[Ponto], ciclos: list[Ponto]) -> None:
        """Abre/fecha execuções conforme a OP que o dispositivo declara.

        A fonte são os eventos do cartão de OP e o contexto dos CICLOS. As leituras
        do contador ficam de fora de propósito: na troca, o firmware publica a
        contagem final da OP ANTIGA no mesmo instante em que anuncia a nova.
        """
        chave = self.opcoes.ctx_op
        linha = [(p.ts_ms, n, True) for p in eventos_op if (n := op_do_contexto(p.contexto, chave))]
        linha += [(p.ts_ms, n, False) for p in ciclos if (n := op_do_contexto(p.contexto, chave))]
        if not linha:
            return
        linha.sort()
        mid = self.maquina["id"]
        aberta = self.c.execute(
            "SELECT e.ordem_id, e.inicio_ms, o.numero FROM ordem_execucoes e JOIN ordens o ON o.id = e.ordem_id "
            "WHERE e.maquina_id = ? AND e.fim_ms IS NULL", (mid,)).fetchone()
        atual = (aberta["numero"].lower(), aberta["inicio_ms"]) if aberta else None
        ultimo_fim = self.c.execute(
            "SELECT MAX(fim_ms) FROM ordem_execucoes WHERE maquina_id = ?", (mid,)).fetchone()[0] or 0
        anterior: tuple[str, int] | None = None     # (OP que acabou de sair, instante da troca)

        for ts, numero, cartao in linha:
            n = numero.lower()
            if atual and atual[0] == n:
                continue
            if (atual and ts <= atual[1]) or ts < ultimo_fim:
                continue                             # ponto antigo, relido pela sobreposição
            if not cartao and anterior and anterior[0] == n and ts - anterior[1] <= RETORNO_ESPURIO_MS:
                continue                             # ciclo medido antes da troca, publicado depois
            recente = self.agora - ts <= JANELA_EVENTO_MS
            if n not in self._ids:
                self.id_de(numero, ts)
            ordem_id, saiu, _ = ordens.trocar_op_por_cartao(self.c, self.maquina, numero, ts, recente)
            self._ids[n] = ordem_id
            if saiu:
                self.sairam[saiu] = ts
            self.sairam.pop(ordem_id, None)          # voltou à máquina neste mesmo lote
            if atual:
                anterior = (atual[0], ts)
                ultimo_fim = ts
            atual = (n, ts)
            self.resumo.ops_iniciadas += 1


# ------------------------------------------------------------------- por série
def _gravar_sinais(c: sqlite3.Connection, maquina_id: int, papel: str, pontos: list[Ponto],
                   chave: str) -> int:
    n = 0
    for p in pontos:
        v = _numero(p.valor)
        codigo = codigo_do_ponto(p, papel, chave)
        if v is None and codigo is None:
            continue
        ctx = json.dumps(p.contexto, ensure_ascii=False) if p.contexto else None
        n += c.execute(
            "INSERT OR IGNORE INTO sinais (maquina_id, variavel, ts_ms, valor, codigo, contexto) "
            "VALUES (?, ?, ?, ?, ?, ?)", (maquina_id, papel, p.ts_ms, v, codigo, ctx)).rowcount
    return n


def _cavidades_em(cav: _Serie, ts_ms: int, padrao: int) -> int:
    v = cav.em(ts_ms)
    n = int(round(v)) if v else 0
    return n if 1 <= n <= 128 else max(1, int(padrao or 1))


def _ingerir_ciclos(c, maquina, pontos, opcoes, atrib, ops, molde_atual, cav, resumo, agora,
                    batidas: dict[int, float], turnos) -> None:
    if not pontos:
        return
    mid = maquina["id"]
    ja_gravados = {r[0] for r in c.execute(
        "SELECT ts_ms FROM ciclos WHERE maquina_id = ? AND ts_ms BETWEEN ? AND ?",
        (mid, pontos[0].ts_ms, pontos[-1].ts_ms))}
    cache_moldes: dict[str, int] = {}
    modo_ciclo = maquina["fonte_contagem"] == "ciclo"
    fator = float(maquina.get("ciclos_por_leitura") or 1)
    var_ciclo = opcoes.variaveis.get("ciclo", "ciclo")

    for p in pontos:
        dur = duracao_ms(p.valor, opcoes.plataforma, var_ciclo)
        if dur is None:
            continue
        ctx = p.contexto if isinstance(p.contexto, dict) else {}
        molde_id = None
        desc = molde_ctx.parse(ctx.get(opcoes.ctx_molde)) if opcoes.ctx_molde else None
        if desc:
            if opcoes.auto_cadastrar_moldes:
                molde_id = cadastros.garantir_molde_do_contexto(
                    c, desc, _cavidades_em(cav, p.ts_ms, maquina["cavidades_padrao"]), cache_moldes)
            else:
                row = c.execute("SELECT id FROM moldes WHERE codigo = ?", (desc.chave[:40],)).fetchone()
                molde_id = row["id"] if row else None
        if molde_id is not None:
            molde_atual.registrar(p.ts_ms, molde_id)
        if p.ts_ms in ja_gravados:
            continue

        numero = op_do_contexto(ctx, opcoes.ctx_op)
        if numero:
            ordem_id = ops.id_de(numero, p.ts_ms)          # o cartão manda
        else:
            ordem_id = atrib.ordem_em(p.ts_ms)             # execução aberta pela tela
            if (ordem_id is None and opcoes.auto_iniciar_op and molde_id is not None
                    and agora - p.ts_ms <= JANELA_AUTO_INICIO_MS):
                candidata = ordens.candidata_auto_inicio(c, mid, molde_id, p.ts_ms)
                if candidata:
                    ordens.abrir_execucao(c, candidata, maquina, p.ts_ms, origem="molde",
                                          turnos=turnos, reatribuir=False)
                    atrib.recarregar_execucoes()
                    ordem_id = candidata
                    resumo.ops_iniciadas += 1
        if molde_id is None and ordem_id:
            molde_id = ops.molde_de(ordem_id)              # sem molde no contexto: o da OP

        lote_id = atrib.lote_para(p.ts_ms, ordem_id, molde_id)
        c.execute(
            "INSERT INTO ciclos (maquina_id, ts_ms, duracao_ms, op_ctx, molde_id, ordem_id, lote_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", (mid, p.ts_ms, dur, numero, molde_id, ordem_id, lote_id))
        resumo.ciclos += 1

        if modo_ciclo:
            # máquina sem totalizador: cada leitura de ciclo vale cavidades × fator peças
            pecas = max(1, int(round(_cavidades_em(cav, p.ts_ms, maquina["cavidades_padrao"]) * fator)))
            c.execute(
                "INSERT OR IGNORE INTO contagens (maquina_id, ts_ms, ref_ms, contador, pecas, op_ctx, "
                "molde_id, ordem_id, lote_id) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?)",
                (mid, p.ts_ms, p.ts_ms, pecas, numero, molde_id, ordem_id, lote_id))
            resumo.contagens += 1
            resumo.pecas += pecas
            if molde_id is not None:
                batidas[molde_id] = batidas.get(molde_id, 0) + fator


def calcular_delta(anterior: float | None, atual: float, intervalo_s: float,
                   zerou: bool = False) -> tuple[int, int]:
    """(peças, anomalia) entre duas leituras do totalizador.

    zerou=True: o dispositivo zerou o contador de propósito (cartão de OP) — o
    valor atual já é o produzido desde então, e isso não é anomalia.
    anomalia: 0 = normal, 1 = contador reiniciou sozinho (dispositivo religou /
    operador zerou), 2 = salto impossível descartado.
    """
    if anterior is None:
        return 0, 0                       # primeira leitura: só estabelece a base
    teto = max(1.0, intervalo_s) * TAXA_MAX_PECAS_S
    if zerou:
        return (int(round(atual)), 0) if atual <= teto else (0, 2)
    delta = atual - anterior
    if delta < 0:
        return (int(round(atual)), 1) if atual <= teto else (0, 2)
    if delta > teto:
        return 0, 2
    return int(round(delta)), 0


def instante_de_atribuicao(ts_anterior: int | None, ts_ms: int) -> int:
    """Meio do intervalo que a leitura cobre (recuando no máximo 15 min)."""
    if ts_anterior is None:
        return ts_ms
    return ts_ms - min((ts_ms - ts_anterior) // 2, MEIO_INTERVALO_MAX_MS)


def _ingerir_contador(c, maquina, pontos, opcoes, atrib, ops, molde_atual, resumo, batidas,
                      so_base: bool = False) -> None:
    """Peças pelas diferenças do totalizador. `so_base`: a leitura só marca de onde contar — o
    que a máquina fez até ali, enquanto estava fora do MES, não é produção daquele turno."""
    if not pontos or maquina["fonte_contagem"] != "contador":
        return
    mid = maquina["id"]
    ult = c.execute(
        "SELECT ts_ms, contador, op_ctx FROM contagens WHERE maquina_id = ? AND contador IS NOT NULL "
        "ORDER BY ts_ms DESC LIMIT 1", (mid,)).fetchone()
    ts_ant, val_ant, op_ant = (ult["ts_ms"], ult["contador"], ult["op_ctx"]) if ult else (None, None, None)
    cartoes = [r[0] for r in c.execute(
        "SELECT ts_ms FROM sinais WHERE maquina_id = ? AND variavel = 'op' AND codigo IS NOT NULL AND ts_ms >= ? "
        "ORDER BY ts_ms", (mid, (ts_ant or 0) - FOLGA_CARTAO_MS))]
    desde = ts_ant                         # começo do intervalo: as que saem juntas cobrem o mesmo
    cav_molde: dict[int, int] = {}

    for i, p in enumerate(pontos):
        valor = _numero(p.valor)
        if valor is None or valor < 0:
            continue
        if ts_ant is not None and p.ts_ms <= ts_ant:
            continue                       # já ingerido (ou fora de ordem): a série é só-acréscimo
        numero = op_do_contexto(p.contexto, opcoes.ctx_op)
        junto = [ts for ts in cartoes if p.ts_ms <= ts <= p.ts_ms + FOLGA_CARTAO_MS]
        if junto and sum(q.ts_ms <= junto[-1] for q in pontos[i + 1:]) >= len(junto):
            continue                       # cada cartão tem a sua contagem final: esta é a do período, e vem de novo
        lido = ts_ant is not None and any(ts_ant <= ts + FOLGA_CARTAO_MS < p.ts_ms for ts in cartoes)
        outra_op = bool(numero) and ts_ant is not None and numero.lower() != (op_ant or "").lower()
        # OP nova sem cartão antes: ou ele não é coletado, ou é o 1º do painel e vem junto com esta leitura,
        # que fecha o que foi contado antes dele
        fechamento = outra_op and not lido and not op_ant and not so_base and valor >= val_ant
        if desde is None or p.ts_ms - ts_ant > FOLGA_CARTAO_MS:
            desde = ts_ant
        intervalo_s = (p.ts_ms - desde) / 1000 if desde is not None else 0
        pecas, anomalia = (0, 0) if so_base else calcular_delta(val_ant, valor, intervalo_s,
                                                                zerou=lido or (outra_op and not fechamento))
        ref_ms = instante_de_atribuicao(ts_ant, p.ts_ms)

        if fechamento:
            ordem_id, valor = atrib.ordem_em(ref_ms), 0.0     # a próxima leitura conta do zero
        else:
            ordem_id = ops.id_de(numero, p.ts_ms) if numero else atrib.ordem_em(ref_ms)
        molde_id = molde_atual.em(p.ts_ms)
        if molde_id is None and ordem_id:
            molde_id = ops.molde_de(ordem_id)
        lote_id = atrib.lote_para(ref_ms, ordem_id, molde_id) if pecas > 0 else None
        c.execute(
            "INSERT INTO contagens (maquina_id, ts_ms, ref_ms, contador, pecas, anomalia, op_ctx, "
            "molde_id, ordem_id, lote_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (mid, p.ts_ms, ref_ms, valor, pecas, anomalia, numero, molde_id, ordem_id, lote_id))
        resumo.contagens += 1
        resumo.pecas += pecas
        resumo.reinicios_contador += anomalia == 1
        resumo.saltos_descartados += anomalia == 2
        if pecas and molde_id is not None:
            if molde_id not in cav_molde:
                row = c.execute("SELECT cavidades FROM moldes WHERE id = ?", (molde_id,)).fetchone()
                cav_molde[molde_id] = max(1, row["cavidades"] if row else 1)
            batidas[molde_id] = batidas.get(molde_id, 0) + pecas / cav_molde[molde_id]
        ts_ant, val_ant, op_ant = p.ts_ms, valor, numero


def _ingerir_paradas(c, maquina, pontos, opcoes, atrib, alerta: _Serie | None, resumo, agora,
                     sem_atraso: bool = False) -> None:
    """Paradas pelas transições 0/1. `sem_atraso`: o instante já é o real (extrusora,
    pela rotação) — nada de descontar o tempo de alerta do firmware das injetoras."""
    if not pontos:
        return
    mid = maquina["id"]
    ult = c.execute(
        "SELECT ts_ms, valor FROM sinais WHERE maquina_id = ? AND variavel = 'parada' "
        "ORDER BY ts_ms DESC LIMIT 1", (mid,)).fetchone()
    estado: bool | None = (ult["valor"] >= 0.5) if ult else None
    ts_ant = ult["ts_ms"] if ult else None
    fim_anterior = c.execute(
        "SELECT MAX(fim_ms) FROM paradas WHERE maquina_id = ?", (mid,)).fetchone()[0] or 0

    for p in pontos:
        v = _numero(p.valor)
        if v is None:
            continue
        if ts_ant is not None and p.ts_ms <= ts_ant:
            continue
        parada = v >= 0.5
        c.execute("INSERT OR IGNORE INTO sinais (maquina_id, variavel, ts_ms, valor) VALUES (?, 'parada', ?, ?)",
                  (mid, p.ts_ms, v))
        recente = agora - p.ts_ms <= JANELA_EVENTO_MS
        if parada and estado is not True:
            aberta = c.execute("SELECT 1 FROM paradas WHERE maquina_id = ? AND fim_ms IS NULL", (mid,)).fetchone()
            if not aberta:
                if estado is None:
                    inicio, estimado = p.ts_ms, 1      # já estava parada: início real desconhecido
                elif sem_atraso:
                    inicio, estimado = max(p.ts_ms, fim_anterior + 1), 0
                else:
                    atraso = alerta_em_ms(alerta.em(p.ts_ms))
                    atraso = atraso if atraso and atraso <= ALERTA_MAX_MS else opcoes.alerta_padrao_ms
                    # a máquina parou `atraso` antes de o dispositivo avisar
                    inicio, estimado = max(p.ts_ms - atraso, fim_anterior + 1), 0
                c.execute(
                    "INSERT OR IGNORE INTO paradas (maquina_id, inicio_ms, sinal_ms, inicio_estimado, ordem_id) "
                    "VALUES (?, ?, ?, ?, ?)", (mid, inicio, p.ts_ms, estimado, atrib.ordem_em(inicio)))
                resumo.paradas_abertas += 1
                if recente:
                    eventos.publicar(c, "parada.iniciada", {
                        "maquina": maquina["codigo"], "maquina_nome": maquina["nome"],
                        "inicio": tempo.ms_para_dt(inicio).isoformat(timespec="seconds")})
        elif not parada and estado is True:
            ev = c.execute("SELECT id, inicio_ms FROM paradas WHERE maquina_id = ? AND fim_ms IS NULL",
                           (mid,)).fetchone()
            if ev:
                fim = max(p.ts_ms, ev["inicio_ms"])
                c.execute("UPDATE paradas SET fim_ms = ? WHERE id = ?", (fim, ev["id"]))
                fim_anterior = fim
                resumo.paradas_fechadas += 1
                if recente:
                    eventos.publicar(c, "parada.encerrada", {
                        "maquina": maquina["codigo"], "maquina_nome": maquina["nome"],
                        "inicio": tempo.ms_para_dt(ev["inicio_ms"]).isoformat(timespec="seconds"),
                        "fim": tempo.ms_para_dt(fim).isoformat(timespec="seconds"),
                        "duracao_s": round((fim - ev["inicio_ms"]) / 1000)})
        estado, ts_ant = parada, p.ts_ms


def associar_apontamentos(c: sqlite3.Connection, maquina_id: int, desde_ms: int, agora: int,
                          liberacao: frozenset = frozenset()) -> int:
    """Liga cartões RFID (motivo e funcionário) às paradas da máquina.

    Regras:
    - Motivo: vale a ÚLTIMA batida entre 10 min antes do início e 2 min depois do
      fim. Uma batida pertence a uma parada só (a mais antiga que a cobre), e a que
      veio depois de o dispositivo avisar a parada seguinte é da seguinte.
    - Cartões de 'produção (liberação)' — o que o operador bate para voltar a
      produzir — não são motivo e são ignorados.
    - Motivo apontado manualmente na tela nunca é sobrescrito pelo cartão.
    - Funcionário: último cartão batido até o fim da parada, com no máximo 24 h.

    É recalculável: rodar de novo depois de mudar a legenda corrige o histórico.
    """
    paradas = c.execute(
        "SELECT * FROM paradas WHERE maquina_id = ? AND COALESCE(fim_ms, ?) >= ? ORDER BY inicio_ms",
        (maquina_id, agora, desde_ms - ANTES_MOTIVO_MS)).fetchall()
    if not paradas:
        return 0
    primeira = paradas[0]["inicio_ms"]
    batidas = [b for b in c.execute(
        "SELECT ts_ms, codigo, valor FROM sinais WHERE maquina_id = ? AND variavel = 'motivo' AND ts_ms >= ? "
        "ORDER BY ts_ms", (maquina_id, primeira - ANTES_MOTIVO_MS)).fetchall()
        if (b["codigo"] or _normalize_codigo(b["valor"])) not in liberacao]
    cartoes = c.execute(
        "SELECT ts_ms, codigo, valor FROM sinais WHERE maquina_id = ? AND variavel = 'funcionario' "
        "AND ts_ms >= ? ORDER BY ts_ms", (maquina_id, primeira - MAX_IDADE_FUNC_MS)).fetchall()
    anterior = c.execute(
        "SELECT fim_ms FROM paradas WHERE maquina_id = ? AND inicio_ms < ? ORDER BY inicio_ms DESC LIMIT 1",
        (maquina_id, primeira)).fetchone()
    fim_anterior = anterior["fim_ms"] if anterior else None

    def ultima_batida(fim_ms: int, seguinte: sqlite3.Row) -> int:
        """Até quando a batida ainda é da parada que acabou em `fim_ms`."""
        return min(fim_ms + DEPOIS_MOTIVO_MS, (seguinte["sinal_ms"] or seguinte["inicio_ms"]) - 1)

    alteradas = 0
    for ev, seguinte in zip(paradas, [*paradas[1:], None]):
        fim = ev["fim_ms"] if ev["fim_ms"] is not None else agora
        inicio_janela = ev["inicio_ms"] - ANTES_MOTIVO_MS
        if fim_anterior is not None:
            inicio_janela = max(inicio_janela, ultima_batida(fim_anterior, ev) + 1)
        fim_janela = ultima_batida(fim, seguinte) if seguinte else fim + DEPOIS_MOTIVO_MS
        if ev["motivo_origem"] != "manual":
            candidatas = [b for b in batidas if inicio_janela <= b["ts_ms"] <= fim_janela]
            if candidatas:
                b = candidatas[-1]
                codigo = b["codigo"] or _normalize_codigo(b["valor"])
                if codigo != ev["motivo_codigo"] or b["ts_ms"] != ev["motivo_ts_ms"]:
                    c.execute("UPDATE paradas SET motivo_codigo = ?, motivo_origem = 'rfid', motivo_ts_ms = ? "
                              "WHERE id = ?", (codigo, b["ts_ms"], ev["id"]))
                    alteradas += 1
            elif ev["motivo_codigo"] is not None:
                # o cartão que estava aqui deixou de valer (virou "liberação" na legenda)
                c.execute("UPDATE paradas SET motivo_codigo = NULL, motivo_origem = NULL, motivo_ts_ms = NULL "
                          "WHERE id = ?", (ev["id"],))
                alteradas += 1
        operador = None
        for k in cartoes:
            if k["ts_ms"] > fim:
                break
            if fim - k["ts_ms"] <= MAX_IDADE_FUNC_MS:
                operador = k
        if operador is not None:
            codigo = operador["codigo"] or _normalize_codigo(operador["valor"])
            if codigo != ev["funcionario_codigo"]:
                c.execute("UPDATE paradas SET funcionario_codigo = ? WHERE id = ?", (codigo, ev["id"]))
                alteradas += 1
        fim_anterior = fim
    return alteradas


def reassociar_tudo(dias: int = 90) -> int:
    """Refaz motivo/funcionário das paradas recentes de todas as máquinas — para
    quando a legenda dos cartões muda (ex.: um código virou 'liberação')."""
    from app.mes.db import get_conn
    agora = agora_ms()
    liberacao = liberacoes_cadastradas()
    total = 0
    with get_conn() as c:
        for row in c.execute("SELECT id FROM maquinas").fetchall():
            total += associar_apontamentos(c, row["id"], agora - dias * 86400 * 1000, agora, liberacao)
    return total


# ------------------------------------------------------------------- refugo
_UNIDADES_REFUGO = {"peca": unidades.PC, "peça": unidades.PC, "pc": unidades.PC, "pç": unidades.PC,
                    "kilo": unidades.KG, "quilo": unidades.KG, "kg": unidades.KG}


def refugo_na_unidade(valor: float, de: str, para: str, peso_g: float | None = None):
    """Refugo na unidade da OP (`para`) a partir do que a máquina mandou (`valor` em `de`).

    Peça é inteira (a parte decimal é descartada, como no apontamento pela tela);
    kg tem 3 casas. Entre peça e kg só pelo peso da peça: sem ele, None."""
    if de != para:
        if not peso_g or peso_g <= 0:
            return None
        valor = round(valor * 1000 / peso_g) if para == unidades.PC else valor * peso_g / 1000
    q = int(valor) if para == unidades.PC else round(valor, 3)
    return q if q > 0 else None


def _peso_da_peca(c: sqlite3.Connection, ordem_id: int | None) -> float | None:
    if not ordem_id:
        return None
    row = c.execute("SELECT p.peso_g FROM ordens o JOIN produtos p ON p.id = o.produto_id WHERE o.id = ?",
                    (ordem_id,)).fetchone()
    return row[0] if row and row[0] and row[0] > 0 else None


def _ingerir_refugos(c: sqlite3.Connection, maquina: dict, pontos: list[Ponto], opcoes: Opcoes,
                     atrib: Atribuidor, ops: _Ops, resumo: Resumo, agora: int) -> None:
    """Refugo digitado na tela da própria máquina (firmware 43B): valor e o contexto
    `unidade` ("peca" ou "kilo"). Vira apontamento de refugo da OP, na unidade dela e
    sem motivo (a máquina não manda).

    A OP é a que o dispositivo anexou ao contexto (a mesma chave do ciclo, `ctx_op`),
    como no ciclo: o cartão manda. Sem ela, a que estava na máquina naquele instante.
    Com a OP no contexto, o refugo que ficou na fila sem rede e só subiu depois da
    troca de OP continua na OP em que foi digitado (e no último lote dela).

    O ponto bruto entra antes em `sinais`, e só o que entrou agora vira apontamento:
    reprocessar a mesma janela não duplica, e o apontamento que o gestor excluiu não
    volta. Kg numa OP contada em peças (ou o contrário) se converte pelo peso da peça
    do produto da OP; sem ele, o refugo não é lançado e o aviso vai para a coleta."""
    mid = maquina["id"]
    for p in pontos:
        v = _numero(p.valor)
        if v is None or v <= 0:
            continue
        ctx = p.contexto if isinstance(p.contexto, dict) else {}
        un_txt = str(ctx.get("unidade") or "").strip().lower()
        if not c.execute(
                "INSERT OR IGNORE INTO sinais (maquina_id, variavel, ts_ms, valor, codigo, contexto) "
                "VALUES (?, 'refugo', ?, ?, ?, ?)",
                (mid, p.ts_ms, v, un_txt[:20] or None, json.dumps(ctx, ensure_ascii=False) if ctx else None),
        ).rowcount:
            continue                                     # já lançado numa passada anterior
        numero = op_do_contexto(ctx, opcoes.ctx_op)
        ordem_id = ops.id_de(numero, p.ts_ms) if numero else atrib.ordem_em(p.ts_ms)
        para = unidades.da_ordem(c, ordem_id, mid)
        de = _UNIDADES_REFUGO.get(un_txt, para)          # sem unidade: vale a da OP
        peso = _peso_da_peca(c, ordem_id) if de != para else None
        qtd = refugo_na_unidade(v, de, para, peso)
        if qtd is None:
            if de != para:
                quando = tempo.ms_para_dt(p.ts_ms).strftime("%d/%m %H:%M")
                nome = unidades.info(para)["nome"]
                falta = (f"a OP conta em {nome} e o produto dela não tem o peso da peça" if ordem_id
                         else f"sem OP na máquina, não há peso da peça para converter em {nome}")
                resumo.erros.append(f"{maquina['codigo']}: refugo de {unidades.fmt(v, de)} em {quando} "
                                    f"não lançado: {falta}")
            continue
        obs = "Apontado na máquina"
        if de != para:
            obs += f": {unidades.fmt(v, de)} (peça de {f'{peso:g}'.replace('.', ',')} g)"
        lote_id = lotes.lote_para_refugo(c, mid, ordem_id, p.ts_ms)
        c.execute(
            "INSERT INTO refugos (maquina_id, ordem_id, lote_id, ts_ms, quantidade, observacao, usuario, origem) "
            "VALUES (?, ?, ?, ?, ?, ?, 'máquina', 'dispositivo')", (mid, ordem_id, lote_id, p.ts_ms, qtd, obs))
        atrib.lotes_tocados.add(lote_id)
        atrib.ordens_tocadas.add(ordem_id)
        resumo.refugos += 1
        if agora - p.ts_ms <= JANELA_EVENTO_MS:
            numero = (c.execute("SELECT numero FROM ordens WHERE id = ?", (ordem_id,)).fetchone()[0]
                      if ordem_id else None)
            eventos.publicar(c, "refugo.apontado", {
                "ordem": numero, "maquina": maquina["codigo"], "quantidade": qtd, "motivo_id": None,
                "ts": tempo.ms_para_dt(p.ts_ms).isoformat(timespec="seconds"), "origem": "dispositivo"})


# ------------------------------------------------------------------ orquestração
def processar_maquina(c: sqlite3.Connection, maquina: dict, series: dict[str, list[Ponto]],
                      opcoes: Opcoes, turnos: list[tempo.Turno], agora: int | None = None,
                      so_base: bool = False) -> Resumo:
    """Ingere as séries de UMA máquina dentro da transação de `c`. `so_base`: são as últimas
    leituras de antes do histórico, o estado em que a máquina já estava."""
    agora = agora or agora_ms()
    if maquina.get("tipo") == "extrusora":
        from app.mes import extrusao                     # kg pela rotação do motor
        return extrusao.processar(c, maquina, series, opcoes, turnos, agora, so_base)
    resumo = Resumo(maquinas=1)
    mid = maquina["id"]
    ser = {papel: _ordenados(series.get(papel)) for papel in PAPEIS}
    proc = {papel: _ordenados(pontos) for papel, pontos in series.items()
            if papel.startswith(processo.PREFIXO_PAPEL) and pontos} if opcoes.processo else {}
    todos = [p.ts_ms for lista in ser.values() for p in lista]
    if not todos:
        if proc:
            processo.ingerir(c, maquina, proc, agora)
        return resumo
    mais_antigo = min(todos)
    moldes_antes = c.execute("SELECT COUNT(*) FROM moldes").fetchone()[0]

    for papel in PAPEIS_DE_SINAL:
        chave = opcoes.ctx_op if papel == "op" else opcoes.variaveis.get(papel, papel)
        _gravar_sinais(c, mid, papel, ser[papel], chave)
    cav = _Serie(c, mid, "cavidade", ser["cavidade"])
    alerta = _Serie(c, mid, "alerta", ser["alerta"])

    # 1º as execuções (quem está na máquina), depois os fatos que dependem delas
    ops = _Ops(c, maquina, opcoes, agora, resumo)
    ops.sincronizar(ser["op"], ser["ciclo"])
    atrib = Atribuidor(c, maquina, turnos, desde_ms=mais_antigo)
    molde_atual = _MoldeAtual(c, mid)
    batidas: dict[int, float] = {}

    _ingerir_ciclos(c, maquina, ser["ciclo"], opcoes, atrib, ops, molde_atual, cav, resumo, agora,
                    batidas, turnos)
    _ingerir_contador(c, maquina, ser["contador"], opcoes, atrib, ops, molde_atual, resumo, batidas, so_base)
    _ingerir_paradas(c, maquina, ser["parada"], opcoes, atrib, alerta, resumo, agora)
    if opcoes.processo:
        processo.ingerir(c, maquina, proc, agora, ciclos_de=ser["ciclo"][0].ts_ms if ser["ciclo"] else None)
    if ser["parada"] or ser["motivo"] or ser["funcionario"]:
        associar_apontamentos(c, mid, mais_antigo, agora, opcoes.codigos_liberacao)
    _ingerir_refugos(c, maquina, ser["refugo"], opcoes, atrib, ops, resumo, agora)

    for molde_id, n in batidas.items():
        if round(n):
            c.execute("UPDATE moldes SET ciclos_acumulados = ciclos_acumulados + ? WHERE id = ?",
                      (int(round(n)), molde_id))
    atrib.finalizar()
    # Só agora, com os totais em dia: avisa a meta e decide o destino de quem saiu
    # da máquina (nessa ordem — senão a OP seria concluída sem o aviso de meta).
    ordens.notificar_meta(c, atrib.ordens_tocadas | set(ops.sairam))
    for ordem_id, ts in ops.sairam.items():
        ordens.definir_status_apos_saida(c, ordem_id, opcoes.auto_concluir_na_troca,
                                         publicar=agora - ts <= JANELA_EVENTO_MS)
    resumo.moldes_novos = c.execute("SELECT COUNT(*) FROM moldes").fetchone()[0] - moldes_antes
    return resumo
