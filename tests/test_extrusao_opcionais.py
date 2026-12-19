"""Opcionais da extrusão (Fase 5, docs/PLANO_EXTRUSAO.md): a cor do produto e a ordem de cores na
fila da extrusora (com a purga quando volta para uma cor mais clara) e a preventiva da máquina também
por horas de rosca e por kg extrudados, o que vencer primeiro."""
import pytest

from app.mes import cadastros, config, manutencao, ordens, pcp
from app.mes.db import agora_ms
from test_extrusao import extrusora
from test_fase1 import chave, cliente, como, licenciar  # noqa: F401 (fixtures)

MIN = 60_000
HORA = 60 * MIN
DIA = 24 * HORA


def _produto(codigo, tom=None, cor=None):
    dados = {"codigo": codigo, "descricao": f"Tubo {codigo}", "unidade": "kg"}
    if tom is not None:
        dados["cor_tom"] = tom
    if cor is not None:
        dados["cor"] = cor
    return cadastros.salvar_produto(dados)


def test_cor_e_tom_no_cadastro_do_produto(banco):
    pid = _produto("TB-AZ", 5, "Azul 2045")
    p = cadastros.obter_produto(pid)
    assert (p["cor"], p["cor_tom"]) == ("Azul 2045", 5)
    with pytest.raises(ValueError, match="Tom da cor"):
        cadastros.salvar_produto({"codigo": "TB-AZ", "descricao": "Tubo azul", "cor_tom": 10}, pid)
    with pytest.raises(ValueError, match="Cor: no máximo 40"):
        cadastros.salvar_produto({"codigo": "TB-AZ", "descricao": "Tubo azul", "cor": "x" * 41}, pid)
    # quem não manda a cor (o ERP, por exemplo) não apaga o que foi cadastrado
    cadastros.salvar_produto({"codigo": "TB-AZ", "descricao": "Tubo azul 50 mm", "unidade": "kg"}, pid)
    p = cadastros.obter_produto(pid)
    assert (p["descricao"], p["cor"], p["cor_tom"]) == ("Tubo azul 50 mm", "Azul 2045", 5)
    # o formulário manda vazio para limpar
    cadastros.salvar_produto({"codigo": "TB-AZ", "descricao": "Tubo azul", "cor": "", "cor_tom": ""}, pid)
    p = cadastros.obter_produto(pid)
    assert (p["cor"], p["cor_tom"]) == ("", None)


def test_purga_e_ordem_de_cores_na_fila_da_extrusora(banco, maq):
    config.set_("pcp_setup_min", "60")
    config.set_("pcp_purga_min", "90")
    ext = extrusora()                       # vazão padrão 130 kg/h: 130 kg = 1 h
    pr, br, az, nt, sem = (_produto("PR", 9, "Preto"), _produto("BR", 1, "Branco"), _produto("AZ", 5, "Azul"),
                           _produto("NT", 0, "Natural"), _produto("SEM"))

    def op(numero, pid, qtd=130, **extra):
        return ordens.criar({"produto_id": pid, "quantidade": qtd, "maquina_id": ext["id"], "numero": numero,
                             **extra}, "pcp")

    p1, p2, p3, p4, p5 = op("P1", pr), op("P2", br), op("P3", az), op("P4", sem), op("P5", nt)
    p6 = op("P6", br, 65, data_fim_prev="2030-01-10")
    agora = agora_ms()
    m = next(x for x in pcp.programar(agora)["maquinas"] if x["id"] == ext["id"])
    fila = {b["numero"]: b for b in m["ops"]}
    assert list(fila) == ["P1", "P2", "P3", "P4", "P5", "P6"]
    # do preto para o branco: a troca leva a purga (60 + 90 min); para uma cor mais escura, não
    assert (fila["P2"]["purga"], fila["P2"]["setup_ini_ms"], fila["P2"]["setup_fim_ms"]) == \
        (True, agora + HORA, agora + HORA + 150 * MIN)
    assert (fila["P2"]["cor"], fila["P2"]["cor_tom"]) == ("Branco", 1)
    assert [b["purga"] for b in m["ops"]] == [False, True, False, False, False, False]   # sem tom: não se sabe
    assert m["purgas"] == 1 and fila["P6"]["fim_ms"] == agora + 12 * HORA

    # ordenar por cor: do claro ao escuro, o mesmo produto junto (o prazo mais cedo antes), sem tom no fim
    r = pcp.ordenar_por_cor(ext["id"], "pcp")
    assert r == {"ordem_ids": [p5, p6, p2, p3, p1, p4], "sem_tom": 1}
    m = next(x for x in pcp.programar(agora)["maquinas"] if x["id"] == ext["id"])
    assert [b["numero"] for b in m["ops"]] == ["P5", "P6", "P2", "P3", "P1", "P4"]
    assert m["purgas"] == 0 and m["fim_ms"] == agora + 9 * HORA + 30 * MIN     # 2,5 h a menos
    assert next(b for b in m["ops"] if b["numero"] == "P2")["setup_ini_ms"] is None   # mesmo produto da P6

    # com uma OP rodando, ela fica no topo e dá a cor de partida: o mesmo produto dela primeiro (mesmo que
    # outro do mesmo tom tenha prazo mais cedo), os mais escuros, e uma volta só para os mais claros
    vd = _produto("VD", 5, "Verde")
    p7 = op("P7", vd, data_fim_prev="2030-01-05")
    p8 = op("P8", az, 65)
    ordens.iniciar(p3, "joao", inicio_ms=agora)
    r = pcp.ordenar_por_cor(ext["id"], "pcp")
    assert r["ordem_ids"] == [p8, p7, p1, p5, p6, p2, p4]
    m = next(x for x in pcp.programar(agora)["maquinas"] if x["id"] == ext["id"])
    assert [b["numero"] for b in m["ops"]] == ["P3", "P8", "P7", "P1", "P5", "P6", "P2", "P4"]
    assert [b["numero"] for b in m["ops"] if b["purga"]] == ["P5"] and m["purgas"] == 1
    # OP sem produto (a que a coleta abre pelo cartão) vai para o fim, mas não pede "cadastre o tom"
    p9 = op("P9", sem)
    with banco.get_conn() as c:
        c.execute("UPDATE ordens SET produto_id = NULL WHERE id = ?", (p9,))
    assert pcp.ordenar_por_cor(ext["id"], "pcp") == {"ordem_ids": [p8, p7, p1, p5, p6, p2, p4, p9], "sem_tom": 1}

    with pytest.raises(ValueError, match="não é uma extrusora"):
        pcp.ordenar_por_cor(maq["id"], "pcp")
    with pytest.raises(ValueError, match="Máquina não encontrada"):
        pcp.ordenar_por_cor(99999, "pcp")
    with pytest.raises(ValueError, match="Escolha a extrusora"):
        pcp.ordenar_por_cor(None, "pcp")


def test_ordem_por_cor_sem_op_rodando_e_injetora_sem_purga(banco, maq):
    # a função pura: sem tom ninguém se mexe; sem OP rodando começa do mais claro
    fila = [{"numero": "A", "cor_tom": None}, {"numero": "B", "cor_tom": 7, "produto_codigo": "X"},
            {"numero": "C", "cor_tom": 2, "produto_codigo": "Y"}, {"numero": "D", "cor_tom": None}]
    assert [b["numero"] for b in pcp.ordem_por_cor(fila)] == ["C", "B", "A", "D"]
    assert [b["numero"] for b in pcp.ordem_por_cor(fila, {"cor_tom": 5})] == ["B", "C", "A", "D"]
    # na injetora a cor não muda a troca (a purga é só da extrusora)
    config.set_("pcp_setup_min", "60")
    pr = cadastros.salvar_produto({"codigo": "TP-PR", "descricao": "Tampa preta", "ciclo_padrao_s": 36,
                                   "cavidades": 1, "cor_tom": 9})
    br = cadastros.salvar_produto({"codigo": "TP-BR", "descricao": "Tampa branca", "ciclo_padrao_s": 36,
                                   "cavidades": 1, "cor_tom": 1})
    for n, pid in (("I1", pr), ("I2", br)):
        ordens.criar({"produto_id": pid, "quantidade": 100, "maquina_id": maq["id"], "numero": n}, "pcp")
    m = next(x for x in pcp.programar()["maquinas"] if x["id"] == maq["id"])
    assert [b["purga"] for b in m["ops"]] == [False, False] and m["purgas"] == 0


def _producao(banco, maquina_id, ini_ms, dias, horas_dia=20, kg_h=130):
    """Uma linha por hora de rosca girando com material (a soma não depende do tamanho do trecho)."""
    with banco.get_conn() as c:
        for d in range(dias):
            for h in range(horas_dia):
                ref = ini_ms + d * DIA + h * HORA
                c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, rotacoes, rpm_media, segundos, "
                          "fator) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (maquina_id, ref + HORA - 1, ref, kg_h, 78_000, 1300, 3600, 0.1))


def test_preventiva_por_horas_de_rosca_e_kg(banco, maq):
    ext = extrusora()
    agora = agora_ms()
    _producao(banco, ext["id"], agora - 14 * DIA, 14)        # 20 h/dia, 2.600 kg/dia nos últimos 14 dias
    with banco.get_conn() as c:                                # rosca parada não conta hora
        c.execute("INSERT INTO contagens (maquina_id, ts_ms, ref_ms, pecas, rotacoes, segundos) "
                  "VALUES (?, ?, ?, 0, 0, 3600)", (ext["id"], agora - 2 * HORA + 5, agora - 2 * HORA))
    ultima = agora - 10 * DIA                                   # desde a última: 200 h e 26.000 kg

    def plano(nome, dias, **extra):
        return manutencao.salvar_plano({"maquina_id": ext["id"], "nome": nome, "intervalo_dias": dias,
                                        "ultima_ms": ultima, **extra})

    a = plano("Rosca e cilindro", 90, intervalo_horas=220)
    b = plano("Filtro de tela", 30, intervalo_kg="20000")
    c = plano("Redutor", 365, intervalo_horas=2000)
    d = plano("Inspeção semanal", 7, intervalo_horas=5000)
    e = manutencao.salvar_plano({"maquina_id": maq["id"], "nome": "Lubrificação", "intervalo_dias": 30})
    planos = {p["id"]: p for p in manutencao.listar_planos(agora=agora)}

    pa = planos[a]                                              # 90,9% das horas: perto; falta 1 dia no ritmo
    assert (pa["situacao"], pa["vence_por"], pa["horas_desde"], pa["pct"]) == ("atencao", "horas", 200.0, 90.9)
    assert (pa["proxima_ms"], pa["dias_para"], pa["proxima_por"]) == (agora + DIA, 1.0, "horas")
    pb = planos[b]                                              # passou dos kg, mesmo com os dias em dia
    assert (pb["situacao"], pb["vence_por"], pb["kg_desde"], pb["pct"], pb["horas_desde"]) == \
        ("vencida", "kg", 26000.0, 130.0, None)
    pc = planos[c]                                              # em dia; as horas vencem antes dos dias
    assert (pc["situacao"], pc["vence_por"], pc["proxima_por"], pc["dias_para"], pc["pct"]) == \
        ("ok", "horas", "horas", 90.0, 10.0)
    pd = planos[d]                                              # os dias vencem antes das horas
    assert (pd["situacao"], pd["vence_por"], pd["proxima_por"], pd["dias_para"]) == ("vencida", "dias", "dias", -3.0)
    pe = planos[e]                                              # injetora: só dias, como antes
    assert (pe["situacao"], pe["vence_por"], pe["horas_desde"], pe["kg_desde"]) == ("ok", "dias", None, None)
    # extrusora com só 2 dias de coleta: o ritmo é o desses 2 dias, não dividido por 14
    ext2 = extrusora("ext02")
    _producao(banco, ext2["id"], agora - 2 * DIA, 2)            # 40 h em 2 dias = 20 h/dia
    f = manutencao.salvar_plano({"maquina_id": ext2["id"], "nome": "Rosca", "intervalo_dias": 365,
                                 "intervalo_horas": 100, "ultima_ms": agora - 2 * DIA})
    pf = next(p for p in manutencao.listar_planos(agora=agora) if p["id"] == f)
    assert (pf["horas_desde"], pf["dias_para"], pf["proxima_por"]) == (40.0, 3.0, "horas")     # faltam 60 h

    venc = {(x["nome"], x["vence_por"]) for x in manutencao.alertas(agora)["preventivas_vencidas"]}
    assert venc == {("Filtro de tela", "kg"), ("Inspeção semanal", "dias")}
    prev = next(x for x in manutencao.preventivas(agora) if x["origem"] == "maquina" and x["id"] == b)
    assert (prev["intervalo_kg"], prev["kg_desde"], prev["vence_por"]) == (20000.0, 26000.0, "kg")

    # validação: horas e kg só na extrusora, maiores que zero
    with pytest.raises(ValueError, match="só para extrusora"):
        manutencao.salvar_plano({"maquina_id": maq["id"], "nome": "Graxa", "intervalo_dias": 30, "intervalo_horas": 100})
    with pytest.raises(ValueError, match="mais que 0"):
        plano("Graxa", 30, intervalo_horas=0)
    with pytest.raises(ValueError, match="número inválido"):
        plano("Graxa", 30, intervalo_kg="abc")
    with pytest.raises(ValueError, match="só para extrusora"):               # levar para a injetora
        manutencao.salvar_plano({"id": a, "maquina_id": maq["id"], "nome": "Rosca e cilindro", "intervalo_dias": 90})
    # editar sem mandar horas e kg mantém; vazio tira
    manutencao.salvar_plano({"id": a, "maquina_id": ext["id"], "nome": "Rosca e cilindro", "intervalo_dias": 60})
    assert (manutencao.obter_plano(a)["intervalo_horas"], manutencao.obter_plano(a)["intervalo_dias"]) == (220, 60)
    manutencao.salvar_plano({"id": c, "maquina_id": ext["id"], "nome": "Redutor", "intervalo_dias": 365,
                             "intervalo_horas": ""})
    pc = manutencao.obter_plano(c)
    assert (pc["intervalo_horas"], pc["horas_desde"], pc["vence_por"]) == (None, None, "dias")

    # concluir a OS do plano zera a conta: os kg passam a contar da conclusão
    o = manutencao.abrir_os({"plano_id": b}, "ana")
    manutencao.concluir_os(o["id"], {"servico": "Tela trocada"}, "carlos")
    pb = manutencao.obter_plano(b)
    assert (pb["situacao"], pb["kg_desde"], pb["ultima_ms"]) == ("ok", 0.0, manutencao.obter_os(o["id"])["fim_ms"])


def test_telas_e_api(banco, maq, chave, cliente):
    licenciar(chave, "pcp", "extrusao", "manutencao")
    ext = extrusora()
    gest = como(cliente, "gest")
    r = gest.post("/api/mes/produtos", json={"codigo": "TB-PR", "descricao": "Tubo preto", "unidade": "KG",
                                              "cor": "Preto", "cor_tom": "9"})
    assert r.status_code == 200
    assert gest.post("/api/mes/produtos", json={"codigo": "TB-BR", "descricao": "Tubo branco", "unidade": "KG",
                                                 "cor_tom": "12"}).status_code == 400
    gest.post("/api/mes/produtos", json={"codigo": "TB-BR", "descricao": "Tubo branco", "unidade": "KG",
                                         "cor": "Branco", "cor_tom": "1"})
    prods = {p["codigo"]: p for p in gest.get("/api/mes/produtos").json()}
    assert (prods["TB-PR"]["cor"], prods["TB-PR"]["cor_tom"], prods["TB-BR"]["cor_tom"]) == ("Preto", 9, 1)
    assert 'name="cor_tom"' in gest.get("/config").text
    ids = [ordens.criar({"produto_id": prods[cod]["id"], "quantidade": 130, "maquina_id": ext["id"], "numero": n},
                        "pcp") for n, cod in (("OP-1", "TB-PR"), ("OP-2", "TB-BR"))]

    d = gest.get("/api/mes/pcp").json()
    m = next(x for x in d["maquinas"] if x["id"] == ext["id"])
    assert (d["purga_min"], m["purgas"], [b["purga"] for b in m["ops"]]) == (60, 1, [False, True])
    assert "ordenar por cor" in gest.get("/pcp").text
    assert como(cliente, "oper").post("/api/mes/pcp/ordenar-cor", json={"maquina_id": ext["id"]}).status_code == 403
    gest = como(cliente, "gest")
    r = gest.post("/api/mes/pcp/ordenar-cor", json={"maquina_id": ext["id"]})
    assert r.status_code == 200 and r.json() == {"ordem_ids": [ids[1], ids[0]], "sem_tom": 0}
    r = gest.post("/api/mes/pcp/ordenar-cor", json={"maquina_id": maq["id"]})
    assert r.status_code == 400 and "não é uma extrusora" in r.json()["detail"]

    supe = como(cliente, "supe")
    r = supe.post("/api/mes/manutencao/planos", json={"maquina_id": ext["id"], "nome": "Rosca", "intervalo_dias": 180,
                                                      "intervalo_horas": "2000", "intervalo_kg": ""})
    assert r.status_code == 200
    r = supe.post("/api/mes/manutencao/planos", json={"maquina_id": maq["id"], "nome": "Graxa", "intervalo_dias": 30,
                                                      "intervalo_kg": 100})
    assert r.status_code == 400 and "só para extrusora" in r.json()["detail"]
    prev = next(p for p in supe.get("/api/mes/manutencao/painel").json()["preventivas"] if p["nome"] == "Rosca")
    assert (prev["intervalo_horas"], prev["intervalo_kg"], prev["horas_desde"]) == (2000, None, 0.0)
    assert 'name="intervalo_horas"' in supe.get("/mes").text
    tipos = {x["id"]: x["tipo"] for x in supe.get("/api/mes/manutencao/opcoes").json()["maquinas"]}
    assert tipos[ext["id"]] == "extrusora"
    aud = como(cliente, "gest").get("/admin/auditoria.csv").text
    assert "Ordenou a fila da extrusora por cor" in aud

    licenciar(chave, "pcp", "manutencao")                       # sem a extrusão: sem cor no cadastro
    assert 'name="cor_tom"' not in como(cliente, "gest").get("/config").text
