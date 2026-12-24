"""Expedição (módulo Expedição): romaneio de carga, separação conferida, saída e
rastreabilidade para a frente (de um lote até o cliente que o recebeu).

- Romaneio = UM cliente + itens dos pedidos dele (quantidade, volumes, peso) +
  transportadora, placa e motorista.
- Cada item recebe os LOTES DE PRODUÇÃO que vão no caminhão: automático (os das
  OPs do próprio pedido primeiro, depois o mais antigo — FIFO) ou escolhido à mão.
- Confirmar a saída, numa transação só: registra a entrega em cada item do pedido,
  dá baixa no acabado (módulo Estoque) e publica `romaneio.expedido` — o pacote que
  o emissor de nota externo precisa. Estornar a saída desfaz tudo isso.
- Só o setor fabril: sem preço, faturamento ou nota. O nº da NF emitida no emissor
  da empresa fica anotado (pela tela ou pela API).

Situação: cancelado → expedido → conferido (todos os itens conferidos) → em separação.
"""
from __future__ import annotations

import io
import math
import sqlite3

from app.mes import eventos, parceiros, pedidos, tempo, unidades
from app.mes.cadastros import _decimal, _inteiro, _linhas, _opcional
from app.mes.db import agora_ms, get_conn

SITUACOES = {"aberto": "Em separação", "conferido": "Conferido", "expedido": "Expedido", "cancelado": "Cancelado"}
_EPS = 1e-4

_SQL_ITENS = """
    SELECT r.*, i.pedido_id, i.produto_id, i.quantidade AS qtd_pedido, p.numero AS pedido_numero,
           p.ref_externa AS pedido_ref, p.cliente_id AS pedido_cliente_id, p.cliente_nome AS pedido_cliente,
           pr.codigo AS produto_codigo, pr.descricao AS produto_descricao, pr.unidade, pr.peso_g,
           pr.pecas_por_volume,
           COALESCE((SELECT SUM(x.quantidade) FROM romaneio_lotes x WHERE x.romaneio_item_id = r.id), 0) AS alocado
    FROM romaneio_itens r
    JOIN pedido_itens i ON i.id = r.pedido_item_id
    JOIN pedidos p ON p.id = i.pedido_id
    JOIN produtos pr ON pr.id = i.produto_id
"""


def _data(valor, campo: str) -> str | None:
    if valor is None or str(valor).strip() == "":
        return None
    try:
        return tempo.parse_data(str(valor))
    except ValueError:
        raise ValueError(f"{campo}: data inválida ('{valor}').")


def _proximo_numero(c: sqlite3.Connection) -> str:
    n = c.execute("SELECT COUNT(*) FROM romaneios").fetchone()[0] + 1
    while c.execute("SELECT 1 FROM romaneios WHERE numero = ?", (f"RM-{n:05d}",)).fetchone():
        n += 1
    return f"RM-{n:05d}"


def _reservado(c: sqlite3.Connection, pedido_item_id: int, exceto_romaneio: int | None = None) -> float:
    """Quanto do item do pedido já está em romaneios em separação (ainda não saiu)."""
    return c.execute(
        "SELECT COALESCE(SUM(r.quantidade), 0) FROM romaneio_itens r JOIN romaneios m ON m.id = r.romaneio_id "
        "WHERE r.pedido_item_id = ? AND m.status = 'aberto' AND m.id != ?",
        (pedido_item_id, exceto_romaneio or 0)).fetchone()[0]


def _item_pedido(c: sqlite3.Connection, pedido_item_id: int) -> dict:
    row = c.execute(pedidos._SQL_ITENS + " WHERE i.id = ?", (pedido_item_id,)).fetchone()
    if not row:
        raise ValueError("Item de pedido não encontrado.")
    ped = dict(c.execute("SELECT * FROM pedidos WHERE id = ?", (row["pedido_id"],)).fetchone())
    return {**pedidos._completar_item(dict(row), ped), "pedido": ped}


def _saldo_produto(c: sqlite3.Connection, produto_id: int) -> float:
    return round(c.execute("SELECT COALESCE(SUM(quantidade), 0) FROM estoque_movimentos "
                           "WHERE item_tipo = 'produto' AND item_id = ?", (produto_id,)).fetchone()[0], 4)


# ------------------------------------------------------------------- lotes
def _lotes_disponiveis(c: sqlite3.Connection, produto_id: int, pedido_item_id: int,
                       exceto_item: int | None = None) -> list[dict]:
    """Lotes de produção do produto com peças boas ainda não comprometidas em outro
    romaneio (em separação ou expedido). Os das OPs do próprio pedido vêm primeiro,
    depois o mais antigo."""
    linhas = _linhas(c.execute("""
        SELECT l.id, l.codigo, l.dia, l.turno_nome, l.inicio_ms, q.nome AS maquina_nome, o.numero AS ordem_numero,
               MAX(0, l.pecas - l.refugo) / COALESCE(pl.pecas_por_conjunto, 1) AS boas,
               (o.pedido_item_id = ?) AS do_pedido,
               COALESCE((SELECT SUM(x.quantidade) FROM romaneio_lotes x
                         JOIN romaneio_itens ri ON ri.id = x.romaneio_item_id
                         JOIN romaneios m ON m.id = ri.romaneio_id
                         WHERE x.lote_id = l.id AND m.status != 'cancelado' AND ri.id != ?), 0) AS comprometido
        FROM lotes l JOIN ordens o ON o.id = l.ordem_id JOIN maquinas q ON q.id = l.maquina_id
        -- OP de conjunto: o lote que acompanha o produto é o da 1ª peça (em conjuntos)
        LEFT JOIN ordem_moldes pl ON pl.ordem_id = o.id AND pl.seq = 0
        WHERE o.produto_id = ? AND l.pecas > 0
          AND (pl.id IS NULL OR l.molde_id = pl.molde_id OR (l.molde_id IS NULL AND l.maquina_id = pl.maquina_id))
        ORDER BY do_pedido DESC, l.inicio_ms""", (pedido_item_id, exceto_item or 0, produto_id)))
    for x in linhas:
        x["disponivel"] = round(max(0.0, x["boas"] - x["comprometido"]), 4)
        x["do_pedido"] = bool(x["do_pedido"])
    return [x for x in linhas if x["disponivel"] > _EPS]


def _alocar(c: sqlite3.Connection, item: sqlite3.Row | dict) -> float:
    """Alocação automática (FIFO). Devolve o que ficou sem lote."""
    c.execute("DELETE FROM romaneio_lotes WHERE romaneio_item_id = ?", (item["id"],))
    falta = float(item["quantidade"])
    for lt in _lotes_disponiveis(c, item["produto_id"], item["pedido_item_id"], item["id"]):
        if falta <= _EPS:
            break
        q = min(falta, lt["disponivel"])
        c.execute("INSERT INTO romaneio_lotes (romaneio_item_id, lote_id, lote_codigo, quantidade) VALUES (?, ?, ?, ?)",
                  (item["id"], lt["id"], lt["codigo"], round(q, 4)))
        falta -= q
    return round(max(0.0, falta), 4)


def _romaneio(c: sqlite3.Connection, romaneio_id: int) -> dict:
    row = c.execute("SELECT * FROM romaneios WHERE id = ?", (romaneio_id,)).fetchone()
    if not row:
        raise ValueError("Romaneio não encontrado.")
    return dict(row)


def _aberto(c: sqlite3.Connection, romaneio_id: int) -> dict:
    r = _romaneio(c, romaneio_id)
    if r["status"] != "aberto":
        raise ValueError("Romaneio " + ("já expedido: estorne a saída para alterar." if r["status"] == "expedido"
                                        else "cancelado: reabra-o para alterar."))
    return r


def _item(c: sqlite3.Connection, item_id: int) -> sqlite3.Row:
    row = c.execute(_SQL_ITENS + " WHERE r.id = ?", (item_id,)).fetchone()
    if not row:
        raise ValueError("Item do romaneio não encontrado.")
    return row


# ---------------------------------------------------------------- escrita
def salvar(dados: dict, usuario: str = "") -> int:
    """Cria ou atualiza o romaneio. Os itens enviados substituem os anteriores; item
    novo ou com quantidade mudada recebe os lotes automaticamente (e perde a
    conferência)."""
    itens = dados.get("itens")
    if not isinstance(itens, list) or not itens:
        raise ValueError("O romaneio precisa de ao menos um item.")
    agora = agora_ms()
    with get_conn() as c:
        romaneio_id = int(dados["id"]) if dados.get("id") else None
        atual = _aberto(c, romaneio_id) if romaneio_id else None
        cliente_id = int(dados["cliente_id"]) if dados.get("cliente_id") else \
            parceiros.achar(c, "clientes", dados.get("cliente"))
        if not cliente_id and atual:
            cliente_id = atual["cliente_id"]
        if not cliente_id:
            raise ValueError("Informe um cliente cadastrado.")
        cli = c.execute("SELECT nome FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
        if not cli:
            raise ValueError("Cliente não encontrado.")
        campos = (_data(dados.get("data_prevista"), "Data de carregamento"), _opcional(dados.get("transportadora"), 120),
                  _opcional(dados.get("placa"), 12).upper(), _opcional(dados.get("motorista"), 80),
                  _opcional(dados.get("observacao"), 500))
        numero = _opcional(dados.get("numero"), 40)
        if atual is None:
            try:
                romaneio_id = c.execute(
                    "INSERT INTO romaneios (numero, cliente_id, cliente_nome, data_prevista, transportadora, placa, "
                    "motorista, observacao, criado_por, criado_ms, atualizado_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (numero or _proximo_numero(c), cliente_id, cli["nome"], *campos, usuario, agora, agora)).lastrowid
            except sqlite3.IntegrityError:
                raise ValueError(f"Já existe um romaneio com o número '{numero}'.")
        else:
            try:
                c.execute("UPDATE romaneios SET numero = ?, cliente_id = ?, cliente_nome = ?, data_prevista = ?, "
                          "transportadora = ?, placa = ?, motorista = ?, observacao = ?, atualizado_ms = ? WHERE id = ?",
                          (numero or atual["numero"], cliente_id, cli["nome"], *campos, agora, romaneio_id))
            except sqlite3.IntegrityError:
                raise ValueError(f"Já existe um romaneio com o número '{numero}'.")
        existentes = {r["pedido_item_id"]: r for r in c.execute(_SQL_ITENS + " WHERE r.romaneio_id = ?", (romaneio_id,))}
        vistos = set()
        for it in itens:
            if not isinstance(it, dict):
                raise ValueError("Itens do romaneio inválidos.")
            pi = _inteiro(it.get("pedido_item_id"), "Item do pedido", 1)
            if pi in vistos:
                raise ValueError("O mesmo item de pedido aparece duas vezes no romaneio.")
            vistos.add(pi)
            ped_item = _item_pedido(c, pi)
            ped = ped_item["pedido"]
            rotulo = f"{ped['numero']} / {ped_item['produto_codigo']}"
            if ped["cancelado"]:
                raise ValueError(f"{rotulo}: pedido cancelado.")
            if ped["cliente_id"] != cliente_id:
                raise ValueError(f"{rotulo}: o pedido é de outro cliente ({ped['cliente_nome']}).")
            qtd = _decimal(it.get("quantidade"), f"{rotulo}: quantidade", obrigatorio=True)
            if qtd <= 0:
                raise ValueError(f"{rotulo}: a quantidade precisa ser maior que zero.")
            livre = ped_item["a_entregar"] - _reservado(c, pi, romaneio_id)
            if qtd > livre + _EPS:
                raise ValueError(f"{rotulo}: só falta entregar {max(0, livre):g} (fora o que já está em outro romaneio).")
            un = unidades.tipo(ped_item.get("unidade"))
            ppv = unidades.quantidade(it.get("pecas_por_volume"), un,
                                      f"{rotulo}: {'kg' if un == unidades.KG else 'peças'} por volume",
                                      obrigatorio=False)
            if ppv and ppv != ped_item.get("pecas_por_volume"):
                c.execute("UPDATE produtos SET pecas_por_volume = ? WHERE id = ?", (ppv, ped_item["produto_id"]))
            ppv = ppv or c.execute("SELECT pecas_por_volume FROM produtos WHERE id = ?",
                                   (ped_item["produto_id"],)).fetchone()[0]
            volumes = _inteiro(it.get("volumes"), f"{rotulo}: volumes", 0, obrigatorio=False)
            if volumes is None and ppv:
                volumes = math.ceil(qtd / ppv - _EPS)
            peso = _decimal(it.get("peso_kg"), f"{rotulo}: peso", 0)
            if peso is None and un == unidades.KG:
                peso = round(qtd, 3)                       # produto em kg: o peso é a própria quantidade
            elif peso is None:
                pg = c.execute("SELECT peso_g FROM produtos WHERE id = ?", (ped_item["produto_id"],)).fetchone()[0]
                peso = round(qtd * pg / 1000, 3) if pg else None
            obs = _opcional(it.get("observacao"), 200)
            if pi in existentes:
                ex = existentes[pi]
                mudou = abs(ex["quantidade"] - qtd) > _EPS
                c.execute("UPDATE romaneio_itens SET quantidade = ?, volumes = ?, peso_kg = ?, observacao = ?"
                          + (", conferido_ms = NULL, conferido_por = ''" if mudou else "") + " WHERE id = ?",
                          (qtd, volumes, peso, obs, ex["id"]))
                if mudou or ex["alocado"] <= _EPS:
                    _alocar(c, _item(c, ex["id"]))
            else:
                novo = c.execute("INSERT INTO romaneio_itens (romaneio_id, pedido_item_id, quantidade, volumes, peso_kg, "
                                 "observacao) VALUES (?, ?, ?, ?, ?, ?)",
                                 (romaneio_id, pi, qtd, volumes, peso, obs)).lastrowid
                _alocar(c, _item(c, novo))
        for pi, ex in existentes.items():
            if pi not in vistos:
                c.execute("DELETE FROM romaneio_itens WHERE id = ?", (ex["id"],))
    return romaneio_id


def definir_lotes(item_id: int, lotes: list | None, automatico: bool = False) -> None:
    """Lotes escolhidos à mão para o item ({lote_id ou lote_codigo, quantidade}).
    Pode sobrar quantidade sem lote (aparece como aviso), não pode passar."""
    with get_conn() as c:
        item = _item(c, item_id)
        _aberto(c, item["romaneio_id"])
        if automatico:
            _alocar(c, item)
            return
        disp = {x["id"]: x for x in _lotes_disponiveis(c, item["produto_id"], item["pedido_item_id"], item_id)}
        por_codigo = {x["codigo"].lower(): x for x in disp.values()}
        c.execute("DELETE FROM romaneio_lotes WHERE romaneio_item_id = ?", (item_id,))
        total = 0.0
        for lt in lotes or []:
            if not isinstance(lt, dict):
                raise ValueError("Lotes inválidos.")
            qtd = _decimal(lt.get("quantidade"), "Quantidade do lote", 0) or 0
            if qtd <= _EPS:
                continue
            x = disp.get(int(lt["lote_id"])) if lt.get("lote_id") else \
                por_codigo.get(str(lt.get("lote_codigo") or "").strip().lower())
            if not x:
                raise ValueError(f"Lote {lt.get('lote_codigo') or lt.get('lote_id')}: não é deste produto ou não tem "
                                 f"peças livres.")
            if qtd > x["disponivel"] + _EPS:
                raise ValueError(f"Lote {x['codigo']}: só tem {x['disponivel']:g} peças livres.")
            c.execute("INSERT INTO romaneio_lotes (romaneio_item_id, lote_id, lote_codigo, quantidade) "
                      "VALUES (?, ?, ?, ?)", (item_id, x["id"], x["codigo"], round(qtd, 4)))
            total += qtd
        if total > item["quantidade"] + _EPS:
            raise ValueError(f"Os lotes somam {total:g}, mais que a quantidade do item ({item['quantidade']:g}).")


def conferir(item_id: int, sim: bool = True, usuario: str = "") -> None:
    with get_conn() as c:
        item = _item(c, item_id)
        _aberto(c, item["romaneio_id"])
        c.execute("UPDATE romaneio_itens SET conferido_ms = ?, conferido_por = ? WHERE id = ?",
                  (agora_ms() if sim else None, usuario if sim else "", item_id))


def expedir(romaneio_id: int, dados: dict | None = None, usuario: str = "", baixar_estoque: bool = False) -> dict:
    """Saída do caminhão: entrega em cada item do pedido + baixa do acabado, tudo ou nada."""
    dados = dados or {}
    agora = agora_ms()
    with get_conn() as c:
        rom = _aberto(c, romaneio_id)
        documento = _opcional(dados.get("documento"), 60) or rom["documento"]
        itens = c.execute(_SQL_ITENS + " WHERE r.romaneio_id = ? ORDER BY r.id", (romaneio_id,)).fetchall()
        if not itens:
            raise ValueError("Romaneio sem itens.")
        doc = documento or f"romaneio {rom['numero']}"
        pacote = []
        for it in itens:
            ped_item = _item_pedido(c, it["pedido_item_id"])
            if ped_item["pedido"]["cancelado"]:
                raise ValueError(f"{it['pedido_numero']}: pedido cancelado.")
            if it["quantidade"] > ped_item["a_entregar"] + _EPS:
                raise ValueError(f"{it['pedido_numero']} / {it['produto_codigo']}: só falta entregar "
                                 f"{ped_item['a_entregar']:g}.")
            entrega = c.execute(
                "INSERT INTO pedido_entregas (item_id, ts_ms, quantidade, documento, observacao, usuario, romaneio_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", (it["pedido_item_id"], agora, it["quantidade"], doc,
                                                f"romaneio {rom['numero']}", usuario, romaneio_id)).lastrowid
            if baixar_estoque:
                from app.mes import estoque
                mov = estoque._inserir(c, "produto", it["produto_id"], -it["quantidade"], "saida", documento=doc,
                                       observacao=f"romaneio {rom['numero']} / pedido {it['pedido_numero']}",
                                       usuario=usuario, ts_ms=agora)
                c.execute("UPDATE pedido_entregas SET movimento_id = ? WHERE id = ?", (mov, entrega))
            lts = _linhas(c.execute("SELECT lote_codigo AS codigo, quantidade FROM romaneio_lotes "
                                    "WHERE romaneio_item_id = ? ORDER BY id", (it["id"],)))
            pacote.append({"pedido": it["pedido_numero"], "pedido_ref": it["pedido_ref"],
                           "produto": it["produto_codigo"], "descricao": it["produto_descricao"],
                           "unidade": it["unidade"], "quantidade": it["quantidade"], "volumes": it["volumes"],
                           "peso_kg": it["peso_kg"], "lotes": lts})
            eventos.publicar(c, "pedido.entrega", {"pedido": it["pedido_numero"], "cliente": rom["cliente_nome"],
                                                   "produto": it["produto_codigo"], "quantidade": it["quantidade"],
                                                   "documento": doc, "romaneio": rom["numero"]})
        c.execute("UPDATE romaneios SET status = 'expedido', expedido_ms = ?, expedido_por = ?, documento = ?, "
                  "atualizado_ms = ? WHERE id = ?", (agora, usuario, documento, agora, romaneio_id))
        cli = c.execute("SELECT codigo, documento, cidade, uf FROM clientes WHERE id = ?", (rom["cliente_id"],)).fetchone()
        payload = {"numero": rom["numero"], "cliente": rom["cliente_nome"],
                   "cliente_codigo": cli["codigo"] if cli else None, "cliente_documento": cli["documento"] if cli else None,
                   "cidade": cli["cidade"] if cli else None, "uf": cli["uf"] if cli else None,
                   "documento": documento, "transportadora": rom["transportadora"], "placa": rom["placa"],
                   "motorista": rom["motorista"], "expedido_ms": agora,
                   "volumes": sum(i["volumes"] or 0 for i in pacote),
                   "peso_kg": round(sum(i["peso_kg"] or 0 for i in pacote), 3), "itens": pacote}
        eventos.publicar(c, "romaneio.expedido", payload)
    return payload


def estornar_expedicao(romaneio_id: int, usuario: str = "") -> None:
    """Saída lançada errado (ou o caminhão não saiu): desfaz as entregas e devolve o
    acabado ao estoque. O romaneio volta para separação, com os mesmos lotes."""
    with get_conn() as c:
        rom = _romaneio(c, romaneio_id)
        if rom["status"] != "expedido":
            raise ValueError("Só se estorna um romaneio expedido.")
        from app.mes import estoque
        for e in c.execute("SELECT * FROM pedido_entregas WHERE romaneio_id = ?", (romaneio_id,)).fetchall():
            if e["movimento_id"]:
                m = c.execute("SELECT * FROM estoque_movimentos WHERE id = ?", (e["movimento_id"],)).fetchone()
                if m and not m["estornado_por"]:
                    novo = estoque._inserir(c, m["item_tipo"], m["item_id"], -m["quantidade"], "estorno",
                                            documento=m["documento"], usuario=usuario,
                                            observacao=f"estorno da saída do romaneio {rom['numero']}")
                    c.execute("UPDATE estoque_movimentos SET estornado_por = ? WHERE id = ?", (novo, m["id"]))
            c.execute("DELETE FROM pedido_entregas WHERE id = ?", (e["id"],))
        c.execute("UPDATE romaneios SET status = 'aberto', expedido_ms = NULL, expedido_por = '', atualizado_ms = ? "
                  "WHERE id = ?", (agora_ms(), romaneio_id))


def definir_documento(romaneio_id: int, documento) -> None:
    """Nº da nota emitida no emissor externo (pode vir depois da saída)."""
    doc = _opcional(documento, 60)
    with get_conn() as c:
        rom = _romaneio(c, romaneio_id)
        if rom["status"] == "cancelado":
            raise ValueError("Romaneio cancelado.")
        c.execute("UPDATE romaneios SET documento = ?, atualizado_ms = ? WHERE id = ?", (doc, agora_ms(), romaneio_id))
        c.execute("UPDATE pedido_entregas SET documento = ? WHERE romaneio_id = ?",
                  (doc or f"romaneio {rom['numero']}", romaneio_id))


def cancelar(romaneio_id: int, sim: bool = True) -> None:
    with get_conn() as c:
        rom = _romaneio(c, romaneio_id)
        if sim:
            if rom["status"] != "aberto":
                raise ValueError("Só se cancela romaneio em separação (expedido: estorne a saída antes).")
            c.execute("UPDATE romaneios SET status = 'cancelado', atualizado_ms = ? WHERE id = ?",
                      (agora_ms(), romaneio_id))
            return
        if rom["status"] != "cancelado":
            raise ValueError("O romaneio não está cancelado.")
        for it in c.execute(_SQL_ITENS + " WHERE r.romaneio_id = ?", (romaneio_id,)).fetchall():
            livre = _item_pedido(c, it["pedido_item_id"])["a_entregar"] - _reservado(c, it["pedido_item_id"], romaneio_id)
            if it["quantidade"] > livre + _EPS:
                raise ValueError(f"{it['pedido_numero']} / {it['produto_codigo']}: já foi entregue ou está em outro "
                                 f"romaneio — edite as quantidades num romaneio novo.")
        c.execute("UPDATE romaneios SET status = 'aberto', atualizado_ms = ? WHERE id = ?", (agora_ms(), romaneio_id))
        for it in c.execute(_SQL_ITENS + " WHERE r.romaneio_id = ?", (romaneio_id,)).fetchall():
            _alocar(c, it)       # os lotes podem ter ido para outro romaneio enquanto este estava cancelado


def excluir(romaneio_id: int) -> None:
    with get_conn() as c:
        if _romaneio(c, romaneio_id)["status"] == "expedido":
            raise ValueError("Romaneio expedido não se exclui: estorne a saída antes.")
        c.execute("DELETE FROM romaneios WHERE id = ?", (romaneio_id,))


# --------------------------------------------------------------- consultas
def _montar(c: sqlite3.Connection, roms: list[dict]) -> list[dict]:
    if not roms:
        return []
    ids = [r["id"] for r in roms]
    marcas = ",".join("?" * len(ids))
    itens: dict[int, list] = {}
    for it in c.execute(_SQL_ITENS + f" WHERE r.romaneio_id IN ({marcas}) ORDER BY r.id", ids):
        itens.setdefault(it["romaneio_id"], []).append(dict(it))
    lotes: dict[int, list] = {}
    for lt in c.execute(f"SELECT x.* FROM romaneio_lotes x JOIN romaneio_itens r ON r.id = x.romaneio_item_id "
                        f"WHERE r.romaneio_id IN ({marcas}) ORDER BY x.id", ids):
        lotes.setdefault(lt["romaneio_item_id"], []).append(dict(lt))
    saldos: dict[int, float] = {}
    for r in roms:
        r["itens"] = itens.get(r["id"], [])
        for it in r["itens"]:
            it["lotes"] = lotes.get(it["id"], [])
            it["sem_lote"] = round(max(0.0, it["quantidade"] - it["alocado"]), 4)
            it["conferido"] = bool(it["conferido_ms"])
            if it["produto_id"] not in saldos:
                saldos[it["produto_id"]] = _saldo_produto(c, it["produto_id"])
            it["estoque"] = saldos[it["produto_id"]]
        todos = bool(r["itens"]) and all(i["conferido"] for i in r["itens"])
        r["situacao"] = "conferido" if r["status"] == "aberto" and todos else r["status"]
        r["situacao_rotulo"] = SITUACOES[r["situacao"]]
        r["quantidade"] = round(sum(i["quantidade"] for i in r["itens"]), 4)
        por_un: dict[str, float] = {}                 # peças e kg não se somam
        for i in r["itens"]:
            u = unidades.tipo(i["unidade"])
            por_un[u] = por_un.get(u, 0) + i["quantidade"]
        r["totais"] = unidades.totais(por_un)
        r["volumes"] = sum(i["volumes"] or 0 for i in r["itens"])
        pesos = [i["peso_kg"] for i in r["itens"]]
        r["peso_kg"] = round(sum(p or 0 for p in pesos), 3) if any(p is not None for p in pesos) else None
        r["pedidos"] = sorted({i["pedido_numero"] for i in r["itens"]})
        r["conferidos"] = sum(1 for i in r["itens"] if i["conferido"])
        r["sem_lote"] = round(sum(i["sem_lote"] for i in r["itens"]), 4)
    return roms


def listar(filtro: str = "abertos", busca: str = "", limite: int = 300) -> list[dict]:
    sql, args = "SELECT * FROM romaneios WHERE 1 = 1", []
    if filtro == "abertos":
        sql += " AND status = 'aberto'"
    elif filtro == "expedidos":
        sql += " AND status = 'expedido'"
    if busca.strip():
        like = f"%{busca.strip()}%"
        sql += (" AND (numero LIKE ? OR cliente_nome LIKE ? OR documento LIKE ? OR placa LIKE ? OR id IN ("
                "SELECT r.romaneio_id FROM romaneio_itens r JOIN pedido_itens i ON i.id = r.pedido_item_id "
                "JOIN pedidos p ON p.id = i.pedido_id JOIN produtos pr ON pr.id = i.produto_id "
                "WHERE p.numero LIKE ? OR pr.codigo LIKE ?) OR id IN (SELECT r.romaneio_id FROM romaneio_itens r "
                "JOIN romaneio_lotes x ON x.romaneio_item_id = r.id WHERE x.lote_codigo LIKE ?))")
        args += [like] * 7
    sql += " ORDER BY (status = 'aberto') DESC, COALESCE(expedido_ms, criado_ms) DESC LIMIT ?"
    args.append(limite)
    with get_conn() as c:
        return _montar(c, _linhas(c.execute(sql, args)))


def obter(romaneio_id: int) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM romaneios WHERE id = ?", (romaneio_id,)).fetchone()
        if not row:
            return None
        r = _montar(c, [dict(row)])[0]
        cli = c.execute("SELECT codigo, documento, cidade, uf, contato, telefone FROM clientes WHERE id = ?",
                        (r["cliente_id"],)).fetchone()
        r["cliente"] = dict(cli) if cli else {}
        return r


def obter_por_numero(numero: str) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT id FROM romaneios WHERE numero = ?", (str(numero or "").strip(),)).fetchone()
    return obter(row["id"]) if row else None


def lotes_do_item(item_id: int) -> dict:
    """Para a tela de escolha: os lotes livres do produto e os já escolhidos."""
    with get_conn() as c:
        item = dict(_item(c, item_id))
        escolhidos = {x["lote_id"]: x["quantidade"] for x in c.execute(
            "SELECT lote_id, quantidade FROM romaneio_lotes WHERE romaneio_item_id = ?", (item_id,))}
        disp = _lotes_disponiveis(c, item["produto_id"], item["pedido_item_id"], item_id)
    for x in disp:
        x["escolhido"] = escolhidos.get(x["id"], 0)
    return {"item": item, "lotes": disp}


def pendentes() -> list[dict]:
    """Itens de pedidos abertos com algo a entregar que ainda não está em romaneio,
    com o saldo de acabado — a fila da expedição."""
    out = []
    with get_conn() as c:
        abertos = [p for p in pedidos._montar(c, _linhas(c.execute("SELECT * FROM pedidos WHERE cancelado = 0")))
                   if p["situacao"] not in ("entregue", "cancelado")]
        saldos: dict[int, float] = {}
        codigos = {r["id"]: r["codigo"] for r in c.execute("SELECT id, codigo FROM clientes")}
        for p in abertos:
            for i in p["itens"]:
                livre = round(i["a_entregar"] - _reservado(c, i["id"]), 4)
                if livre <= _EPS:
                    continue
                if i["produto_id"] not in saldos:
                    saldos[i["produto_id"]] = _saldo_produto(c, i["produto_id"])
                out.append({"pedido_item_id": i["id"], "pedido_id": p["id"], "pedido_numero": p["numero"],
                            "cliente_id": p["cliente_id"], "cliente_nome": p["cliente_nome"],
                            "cliente_codigo": codigos.get(p["cliente_id"]),
                            "produto_id": i["produto_id"], "produto_codigo": i["produto_codigo"],
                            "produto_descricao": i["produto_descricao"], "unidade": i["unidade"],
                            "a_entregar": i["a_entregar"], "livre": livre, "produzido": i["produzido"],
                            "estoque": saldos[i["produto_id"]], "prazo": i["prazo"], "atrasado": i["atrasado"],
                            "situacao": i["situacao"]})
        ppv = {r["id"]: (r["pecas_por_volume"], r["peso_g"]) for r in c.execute(
            "SELECT id, pecas_por_volume, peso_g FROM produtos")}
    for x in out:
        x["pecas_por_volume"], x["peso_g"] = ppv.get(x["produto_id"], (None, None))
        x["pronto"] = x["situacao"] == "pronto" or x["estoque"] + _EPS >= x["livre"]
    return sorted(out, key=lambda x: (x["cliente_nome"].lower(), x["prazo"] or "9999", x["pedido_numero"]))


# ------------------------------------------------------- rastreabilidade
def expedicoes_do_lote(c: sqlite3.Connection, lote_id: int) -> list[dict]:
    """Para onde foram as peças de um lote de produção (romaneios não cancelados)."""
    return _linhas(c.execute("""
        SELECT m.id AS romaneio_id, m.numero AS romaneio, m.status, m.cliente_nome, m.documento, m.expedido_ms,
               p.numero AS pedido, x.quantidade
        FROM romaneio_lotes x JOIN romaneio_itens r ON r.id = x.romaneio_item_id
        JOIN romaneios m ON m.id = r.romaneio_id JOIN pedido_itens i ON i.id = r.pedido_item_id
        JOIN pedidos p ON p.id = i.pedido_id
        WHERE x.lote_id = ? AND m.status != 'cancelado' ORDER BY COALESCE(m.expedido_ms, m.criado_ms)""", (lote_id,)))


def rastrear(codigo: str) -> dict:
    """Para a frente: de um lote de matéria-prima, lote de produção ou OP até os
    clientes que receberam as peças (recall)."""
    s = str(codigo or "").strip()
    if not s:
        raise ValueError("Informe o código do lote ou da OP.")
    with get_conn() as c:
        origem, ids = None, set()
        row = c.execute("SELECT id, codigo FROM lotes WHERE codigo = ? COLLATE NOCASE", (s,)).fetchone()
        if row:
            origem, ids = {"tipo": "lote", "codigo": row["codigo"]}, {row["id"]}
        if not ids:
            mps = c.execute("SELECT l.id, l.codigo, m.codigo AS mp_codigo, m.descricao AS mp_descricao FROM lotes_mp l "
                            "JOIN materias_primas m ON m.id = l.mp_id WHERE l.codigo = ? COLLATE NOCASE", (s,)).fetchall()
            if mps:
                origem = {"tipo": "lote_mp", "codigo": mps[0]["codigo"],
                          "materias_primas": [f"{m['mp_codigo']} {m['mp_descricao']}" for m in mps]}
                for k in c.execute(f"SELECT maquina_id, inicio_ms, fim_ms FROM consumo_mp WHERE lote_mp_id IN "
                                   f"({','.join('?' * len(mps))})", [m["id"] for m in mps]).fetchall():
                    ids |= {r[0] for r in c.execute(
                        "SELECT id FROM lotes WHERE maquina_id = ? AND inicio_ms <= ? AND fim_ms >= ? AND pecas > 0",
                        (k["maquina_id"], k["fim_ms"] or 2 ** 62, k["inicio_ms"]))}
        if not origem:
            op = c.execute("SELECT id, numero FROM ordens WHERE numero = ? COLLATE NOCASE", (s,)).fetchone()
            if op:
                origem = {"tipo": "ordem", "codigo": op["numero"]}
                ids = {r[0] for r in c.execute("SELECT id FROM lotes WHERE ordem_id = ? AND pecas > 0", (op["id"],))}
        if not origem:
            raise ValueError(f"Nenhum lote de produção, lote de matéria-prima ou OP com o código '{s}'.")
        lotes = []
        for lid in sorted(ids):
            lt = dict(c.execute(
                "SELECT l.id, l.codigo, l.dia, l.turno_nome, l.pecas, l.refugo, q.nome AS maquina_nome, "
                "o.numero AS ordem_numero, pr.codigo AS produto_codigo, pr.descricao AS produto_descricao "
                "FROM lotes l JOIN maquinas q ON q.id = l.maquina_id LEFT JOIN ordens o ON o.id = l.ordem_id "
                "LEFT JOIN produtos pr ON pr.id = o.produto_id WHERE l.id = ?", (lid,)).fetchone())
            lt["boas"] = max(0, lt["pecas"] - lt["refugo"])
            lt["expedicoes"] = expedicoes_do_lote(c, lid)
            lt["expedido"] = round(sum(e["quantidade"] for e in lt["expedicoes"] if e["status"] == "expedido"), 4)
            lt["na_fabrica"] = round(max(0.0, lt["boas"] - lt["expedido"]), 4)
            lotes.append(lt)
    clientes: dict[str, float] = {}
    for lt in lotes:
        for e in lt["expedicoes"]:
            if e["status"] == "expedido":
                clientes[e["cliente_nome"]] = clientes.get(e["cliente_nome"], 0) + e["quantidade"]
    return {"origem": origem, "lotes": lotes,
            "clientes": [{"cliente": k, "quantidade": round(v, 4)} for k, v in sorted(clientes.items())],
            "expedido": round(sum(lt["expedido"] for lt in lotes), 4),
            "na_fabrica": round(sum(lt["na_fabrica"] for lt in lotes), 4)}


# ----------------------------------------------------------------- PDFs
def _fmt(n, casas: int = 0) -> str:
    if n is None:
        return "—"
    s = f"{n:,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _qtd(n, unidade) -> str:
    """Quantidade na unidade do produto: peça inteira (como sempre), kg com até 3 casas."""
    if n is None:
        return "—"
    return unidades.fmt(n, unidade, com_sigla=False)


def _empresa() -> str:
    try:
        from app.modulos import licenca
        return licenca.estado().cliente or ""
    except Exception:  # noqa: BLE001 — o PDF sai mesmo sem licença
        return ""


def romaneio_pdf(romaneio_id: int) -> bytes | None:
    """Romaneio de carga em A4: itens com volumes, peso e lotes, e as assinaturas."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from app.reports import marca

    r = obter(romaneio_id)
    if not r:
        return None
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm,
                            bottomMargin=12 * mm, title=f"Romaneio {r['numero']}")
    p = ParagraphStyle("p", fontName="Helvetica", fontSize=8.5, leading=11)
    pb = ParagraphStyle("pb", parent=p, fontName="Helvetica-Bold")
    titulo = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=15, leading=18)
    cli = r["cliente"]
    situ = {"expedido": f"Expedido em {tempo.fmt(r['expedido_ms'], '%d/%m/%Y %H:%M')}"}.get(r["status"], r["situacao_rotulo"])
    cab = Table([
        [Paragraph(f"ROMANEIO DE CARGA {r['numero']}", titulo), Paragraph(_empresa(), pb)],
        [Paragraph(f"<b>Cliente:</b> {r['cliente_nome']}" + (f" ({cli.get('codigo')})" if cli.get("codigo") else "")
                   + (f" · {cli['cidade']}/{cli['uf']}" if cli.get("cidade") else ""), p),
         Paragraph(f"<b>Situação:</b> {situ}", p)],
        [Paragraph(f"<b>Transportadora:</b> {r['transportadora'] or '—'} · <b>Placa:</b> {r['placa'] or '—'} · "
                   f"<b>Motorista:</b> {r['motorista'] or '—'}", p),
         Paragraph(f"<b>Carregamento:</b> {'/'.join(reversed(r['data_prevista'].split('-'))) if r['data_prevista'] else '—'}"
                   f" · <b>Nota:</b> {r['documento'] or '—'}", p)],
    ], colWidths=[118 * mm, 64 * mm])
    cab.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    linhas = [[Paragraph(h, pb) for h in ("Pedido", "Produto", "Quantidade", "Vol.", "Peso (kg)", "Lotes de produção",
                                          "Conf.")]]
    for it in r["itens"]:
        un = it["unidade"]
        lts = ", ".join(f"{x['lote_codigo']} ({_qtd(x['quantidade'], un)})" for x in it["lotes"])
        if it["sem_lote"] > _EPS:
            lts += (", " if lts else "") + f"sem lote ({_qtd(it['sem_lote'], un)})"
        linhas.append([Paragraph(it["pedido_numero"] + (f"<br/>{it['pedido_ref']}" if it["pedido_ref"] else ""), p),
                       Paragraph(f"<b>{it['produto_codigo']}</b><br/>{it['produto_descricao']}", p),
                       Paragraph(f"{_qtd(it['quantidade'], un)} {it['unidade']}", p), Paragraph(_fmt(it["volumes"]), p),
                       Paragraph(_fmt(it["peso_kg"], 2), p), Paragraph(lts or "—", p),
                       Paragraph("sim" if it["conferido"] else "", p)])
    total = (unidades.texto_totais(r["totais"]) if len(r["totais"]) > 1
             else _qtd(r["quantidade"], r["totais"][0]["unidade"] if r["totais"] else unidades.PC))
    linhas.append([Paragraph("Total", pb), "", Paragraph(total, pb), Paragraph(_fmt(r["volumes"]), pb),
                   Paragraph(_fmt(r["peso_kg"], 2), pb), "", ""])
    tab = Table(linhas, colWidths=[24 * mm, 45 * mm, 22 * mm, 11 * mm, 17 * mm, 49 * mm, 14 * mm], repeatRows=1)
    tab.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                             ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeeee")),
                             ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f6f6f6"))]))
    assina = Table([["", "", ""], ["Conferente", "Motorista", "Recebido pelo cliente (nome, data)"]],
                   colWidths=[58 * mm, 58 * mm, 66 * mm], rowHeights=[16 * mm, None])
    assina.setStyle(TableStyle([("LINEABOVE", (0, 1), (-1, 1), 0.6, colors.black), ("FONTSIZE", (0, 1), (-1, 1), 8),
                                ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6)]))
    corpo = [cab, Spacer(1, 4 * mm), tab]
    if r["observacao"]:
        corpo += [Spacer(1, 3 * mm), Paragraph(f"<b>Observação:</b> {r['observacao']}", p)]
    corpo += [Spacer(1, 4 * mm), Paragraph("Documento de controle de carga. Não é nota fiscal.", p),
              Spacer(1, 8 * mm), assina]
    doc.build(corpo, onFirstPage=marca.no_topo, onLaterPages=marca.no_topo)
    return buf.getvalue()


def etiquetas_pdf(romaneio_id: int, url_lote: str = "") -> bytes | None:
    """Uma etiqueta 100 × 70 mm por volume: cliente, pedido, produto, quantidade no
    volume, "volume n/N" do romaneio e o lote (QR para a genealogia, se lote único)."""
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    from app.reports import marca

    r = obter(romaneio_id)
    if not r:
        return None
    etiquetas = []
    for it in r["itens"]:
        n = max(1, it["volumes"] or 1)
        kg = unidades.tipo(it["unidade"]) == unidades.KG
        por = it["pecas_por_volume"] or (round(it["quantidade"] / n, 3) if kg else math.ceil(it["quantidade"] / n))
        resto = it["quantidade"]
        for k in range(n):
            q = min(por, resto) if k < n - 1 else resto
            resto = round(resto - q, 3) if kg else resto - q
            etiquetas.append((it, max(0, q)))
    total = len(etiquetas)
    buf = io.BytesIO()
    larg, alt = 100 * mm, 70 * mm
    pdf = canvas.Canvas(buf, pagesize=(larg, alt))
    pdf.setTitle(f"Etiquetas {r['numero']}")

    def campo(y, rotulo, valor, tam=10, x=5 * mm, largura=None):
        pdf.setFont("Helvetica", 6.5)
        pdf.setFillGray(0.4)
        pdf.drawString(x, y + max(3.6, tam * 0.3 + 1.2) * mm, rotulo.upper())
        pdf.setFillGray(0)
        pdf.setFont("Helvetica-Bold", tam)
        pdf.drawString(x, y, str(valor)[:largura])

    for n, (it, q) in enumerate(etiquetas, start=1):
        lotes = [x["lote_codigo"] for x in it["lotes"]]
        if len(lotes) == 1 and url_lote:
            qr = QrCodeWidget(url_lote + lotes[0], barLevel="M")
            x0, y0, x1, y1 = qr.getBounds()
            lado = 26 * mm
            d = Drawing(lado, lado, transform=[lado / (x1 - x0), 0, 0, lado / (y1 - y0), 0, 0])
            d.add(qr)
            renderPDF.draw(d, pdf, larg - lado - 4 * mm, alt - lado - 14 * mm)
        campo(alt - 11 * mm, "Cliente", r["cliente_nome"], 12, largura=30)
        campo(alt - 22 * mm, "Produto", f"{it['produto_codigo']} {it['produto_descricao']}", 9, largura=40)
        campo(alt - 33 * mm, "Pedido", it["pedido_numero"] + (f"  ·  {it['pedido_ref']}" if it["pedido_ref"] else ""),
              9, largura=36)
        campo(alt - 45 * mm, "Quantidade", f"{_qtd(q, it['unidade'])} {it['unidade']}", 14)
        campo(alt - 45 * mm, "Volume", f"{n}/{total}", 14, x=60 * mm)
        campo(alt - 56 * mm, "Lote" + ("s" if len(lotes) > 1 else ""),
              *marca.linha_que_cabe(lotes, "Helvetica-Bold", 8, larg - 9 * mm))
        pdf.setFont("Helvetica", 7)
        pdf.drawString(5 * mm, 4 * mm, f"Romaneio {r['numero']}" + (f"  ·  Nota: {r['documento']}" if r["documento"] else ""))
        marca.em_etiqueta(pdf, larg, y=3 * mm, altura=7.5 * mm)
        pdf.showPage()
    pdf.save()
    return buf.getvalue()
