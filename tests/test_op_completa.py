"""OP completa no painel: a máquina é avisada quando a OP dela chega à quantidade planejada."""
import asyncio
import json
import logging

import pytest

from apoio import C, P, ingerir, t
from app.mes import apontamentos, cadastros, coletor, config, cracha, op_completa, ordens
from app.mes.ingestao import Resumo
from app.mes.op_completa import Situacao
from broker_mqtt import Broker
from test_coletor import coleta  # noqa: F401 (fixture)
from test_conjunto import cena  # noqa: F401 (fixture)
from test_cracha import ate, fun_rfid, lido
from test_nucleo import nova_op

TOKEN = "token-do-nexus-no-painel"
LIGOU, CAIU = b'{"value":1}', b'{"value":0}'


def topico(variavel, label="inj01"):
    return f"v1.6/devices/{label}/{variavel}"


def cartao(numero):
    """O que o painel publica quando o cartão de OP passa: o value é sempre 1."""
    return json.dumps({"value": 1, "context": {"op_rfid": numero}}).encode()


@pytest.fixture()
def fabrica(banco, maq, monkeypatch):
    """Roda um cenário com o MES ligado, o broker no ar e o Nexus conectado aos painéis."""
    monkeypatch.setenv("MES_COLETOR", "1")
    for nome, valor in (("ESPERA_MIN_S", 0.02), ("ESPERA_MAX_S", 0.05), ("ESPACO_S", 0.01)):
        monkeypatch.setattr(cracha, nome, valor)
    config.set_("ativo", True)

    def rodar(cenario, paineis=("inj01", "inj02")):
        async def tudo():
            async with Broker(dict.fromkeys(paineis, TOKEN)) as b:
                cracha.salvar_servidor({"host": "127.0.0.1", "porta": b.porta, "tls": False})
                for label in paineis:
                    cracha.salvar_painel({"label": label, "token": TOKEN}, "ana")
                r = cracha.Respondedor()
                await r.aplicar()
                try:
                    for label in paineis:
                        await ate(r, "conectado", label)
                    return await cenario(b, r)
                finally:
                    await r.parar()
        return asyncio.run(asyncio.wait_for(tudo(), 20))
    return rodar


async def quieto(r):
    """Espera o Nexus dizer tudo o que tinha para dizer."""
    while any(p.tarefa and not p.tarefa.done() for p in r._paineis.values()):
        await asyncio.sleep(0.002)


async def conferir(r):
    await r.conferir_ops()
    await quieto(r)


async def passa(b, r, corpo, variavel="op_rfid", retida=False):
    """O painel publica, e o crachá que vai atrás garante que o Nexus já leu."""
    antes = sum(p[2].endswith("fun_nome") for p in b.publicadas)
    b.painel_publica(topico(variavel), corpo, retida=retida)
    b.painel_publica(fun_rfid("inj01"), lido("9"))
    async with asyncio.timeout(3):
        while sum(p[2].endswith("fun_nome") for p in b.publicadas) == antes:
            await asyncio.sleep(0.002)
    await quieto(r)


def avisos(b):
    """O que os painéis receberam desde a última vez: (painel, value, OP, planejado, boas)."""
    novos, b.publicadas = b.publicadas, []
    out = []
    for _, usuario, assunto, corpo, qos, retida in novos:
        if assunto.endswith("fun_nome"):
            continue
        assert (assunto, qos, retida) == (topico("op_completa", usuario), 1, False)
        m = json.loads(corpo)
        assert set(m) == {"value", "context"} and set(m["context"]) == {"op_rfid", "planejado", "boas"}
        out.append((usuario, m["value"], *(m["context"][k] for k in ("op_rfid", "planejado", "boas"))))
    return out


def em_producao(banco, maquina, numero="4711", quantidade=100, feitas=80):
    """A OP na máquina desde as 8h, com `feitas` peças até as 8h30."""
    oid = nova_op(banco, maquina, quantidade, numero=numero)
    ordens.iniciar(oid, "ana", maquina_id=maquina["id"], inicio_ms=t(8))
    ingerir(banco, maquina, contador=[P(t(8, 1), 1000), P(t(8, 30), 1000 + feitas)])
    return oid


# ------------------------------------------------------------- contrato
def test_contrato_do_aviso():
    assert json.loads(op_completa.montar_aviso(Situacao("1234", 500, True, 512))) == \
        {"value": 1, "context": {"op_rfid": "1234", "planejado": 500, "boas": 512}}
    assert op_completa.montar_aviso(Situacao("OP-01", 250.5, False, 0)) == \
        b'{"value": 0, "context": {"op_rfid": "OP-01", "planejado": 250.5, "boas": 0}}'
    assert Situacao("1", 500, False, 10) == Situacao("1", 500, False, 20)              # só andou: não é novidade
    assert Situacao("1", 500, False, 10) != Situacao("1", 600, False, 10)
    for corpo in (LIGOU, b"1", b"1.0", b'{"value": 1, "context": {}}'):
        assert op_completa.ligou(corpo), corpo
    for corpo in (CAIU, b"0", b"", b"[]", b"null", b'"1"', b'{"value": null}', b"nao e json", b"\xff\xfe"):
        assert not op_completa.ligou(corpo), corpo


# ------------------------------------------------------------- quando avisa
def test_avisa_quando_completa_e_so_quando_muda(fabrica, banco, maq):
    oid = em_producao(banco, maq)

    async def cenario(b, r):
        assert r.status()["inj01"]["aviso"] is None
        await conferir(r)
        assert avisos(b) == [("inj01", 0, "4711", 100, 80)]              # a máquina ao lado, sem OP, não ouve nada
        ingerir(banco, maq, contador=[P(t(8, 40), 1099)])
        await conferir(r)
        assert avisos(b) == []                                           # 99 de 100: andou, e não completou
        ingerir(banco, maq, contador=[P(t(8, 45), 1104)])
        await conferir(r)
        assert avisos(b) == [("inj01", 1, "4711", 100, 104)]
        a = r.status()["inj01"]["aviso"]
        assert a["ts_ms"] and {k: a[k] for k in ("op", "completa", "planejado", "boas")} == \
            {"op": "4711", "completa": True, "planejado": 100, "boas": 104}
        ingerir(banco, maq, contador=[P(t(9), 1110)])
        await conferir(r)
        await conferir(r)
        assert avisos(b) == []                                           # já foi avisada
        # refugo lançado depois: faltam peças boas de novo
        apontamentos.apontar_refugo({"ordem_id": oid, "maquina_id": maq["id"], "quantidade": 15}, "ana", origem="api")
        await conferir(r)
        assert avisos(b) == [("inj01", 0, "4711", 100, 95)]
        ordens.atualizar(oid, {"quantidade": 95}, "ana")
        await conferir(r)
        assert avisos(b) == [("inj01", 1, "4711", 95, 95)]
        ordens.atualizar(oid, {"quantidade": 200}, "ana")
        await conferir(r)
        assert avisos(b) == [("inj01", 0, "4711", 200, 95)]
        assert ordens.obter(oid)["status"] == "em_producao"              # avisar não encerra
    fabrica(cenario)


def test_op_do_cartao_so_avisa_depois_que_alguem_informa_a_quantidade(fabrica, banco, maq):
    ingerir(banco, maq, op=[C(t(8), op_rfid="777")], contador=[C(t(8, 1), 0, op_rfid="777"), C(t(8, 30), 60, op_rfid="777")])
    oid = ordens.obter_por_numero("777")["id"]
    assert ordens.ordem_na_maquina(maq["id"])["qtd_boas"] == 60

    async def cenario(b, r):
        await conferir(r)
        await passa(b, r, cartao("777"))
        assert avisos(b) == []
        pid = cadastros.salvar_produto({"codigo": "P-1", "descricao": "Tampa azul"})
        ordens.atualizar(oid, {"produto_id": pid, "quantidade": 50}, "ana")
        await conferir(r)
        assert avisos(b) == [("inj01", 1, "777", 50, 60)]
    fabrica(cenario)


def test_mesma_op_em_duas_maquinas_soma_e_avisa_as_duas(fabrica, banco, maq):
    oid, outra = em_producao(banco, maq, feitas=70), cadastros.obter_maquina_por_codigo("inj02")
    ordens.iniciar(oid, "ana", maquina_id=outra["id"], inicio_ms=t(8))

    async def cenario(b, r):
        await conferir(r)
        assert sorted(avisos(b)) == [("inj01", 0, "4711", 100, 70), ("inj02", 0, "4711", 100, 70)]
        ingerir(banco, outra, contador=[P(t(8, 1), 500), P(t(8, 30), 530)])
        await conferir(r)
        assert sorted(avisos(b)) == [("inj01", 1, "4711", 100, 100), ("inj02", 1, "4711", 100, 100)]
    fabrica(cenario)


def test_conjunto_avisa_cada_maquina_pela_peca_dela(fabrica, banco, cena):
    """100 baldes: 100 tampas na INJ01 e 200 alças na INJ02."""
    ordens.atualizar(cena["oid"], {"observacao": "x"}, "ana")
    numero = ordens.obter(cena["oid"])["numero"]
    ordens.iniciar(cena["oid"], "ana", inicio_ms=t(8))
    ingerir(banco, cena["inj1"], contador=[P(t(8, 1), 1000), P(t(8, 30), 1100)])
    ingerir(banco, cena["inj2"], contador=[P(t(8, 1), 500), P(t(8, 30), 650)])

    async def cenario(b, r):
        await conferir(r)
        assert sorted(avisos(b)) == [("inj01", 1, numero, 100, 100), ("inj02", 0, numero, 200, 150)]
        ingerir(banco, cena["inj2"], contador=[P(t(8, 45), 700)])
        await conferir(r)
        assert avisos(b) == [("inj02", 1, numero, 200, 200)]             # a INJ01 já sabia
        apontamentos.apontar_refugo({"ordem_id": cena["oid"], "maquina_id": cena["inj1"]["id"], "quantidade": 4},
                                    "ana", origem="api")
        await conferir(r)
        assert avisos(b) == [("inj01", 0, numero, 100, 96)]
    fabrica(cenario)


# ------------------------------------------------------------- cartão de OP
def test_cartao_de_op_tem_resposta_na_hora_e_a_cada_vez(fabrica, banco, maq):
    em_producao(banco, maq, numero="OP-000321", feitas=100)

    async def cenario(b, r):
        await passa(b, r, cartao("OP-000321"))
        await passa(b, r, cartao("OP-000321"))
        assert avisos(b) == [("inj01", 1, "OP-000321", 100, 100)] * 2
        await passa(b, r, cartao(" op-000321  "))                        # volta letra por letra: o painel compara
        assert avisos(b) == [("inj01", 1, " op-000321  ", 100, 100)]
        # OP que ainda não existe, cartão vazio ou ilegível, releitura do passado
        for corpo in (cartao("999"), cartao(""), cartao(None), b"1", b"nao e json"):
            await passa(b, r, corpo)
        await passa(b, r, cartao("OP-000321"), retida=True)
        assert avisos(b) == []
    fabrica(cenario)


def test_coleta_seguinte_ao_cartao_traz_as_pecas_que_o_painel_fechou_com_ele(fabrica, banco, maq):
    """O cartão da mesma OP passa de novo: o painel publica a contagem e zera. A resposta sai
    antes de o Nexus coletar essa contagem, e é a coleta que acerta o número."""
    em_producao(banco, maq)

    async def cenario(b, r):
        await conferir(r)
        await passa(b, r, cartao("4711"))
        assert avisos(b) == [("inj01", 0, "4711", 100, 80)] * 2
        ingerir(banco, maq, op=[C(t(8, 40), op_rfid="4711")],
                contador=[C(t(8, 40), 1093, op_rfid="4711"), C(t(8, 45), 2, op_rfid="4711")])
        await conferir(r)
        assert avisos(b) == [("inj01", 0, "4711", 100, 95)]
        await conferir(r)
        assert avisos(b) == []
    fabrica(cenario)


def test_coleta_repete_o_numero_como_o_cartao_o_trouxe(fabrica, banco, maq):
    oid = nova_op(banco, maq, 100, numero="OP-000321")
    ordens.liberar(oid, "ana")
    ingerir(banco, maq, op=[C(t(8), op_rfid="op-000321 ")], contador=[P(t(8, 1), 1000), P(t(8, 30), 1100)])
    assert ordens.ordem_na_maquina(maq["id"])["id"] == oid

    async def cenario(b, r):
        await conferir(r)
        assert avisos(b) == [("inj01", 1, "op-000321 ", 100, 100)]
        # outra OP iniciada pela tela, sem cartão: o número dela, e não o do último cartão
        outra = nova_op(banco, maq, 30, numero="4712")
        ordens.iniciar(outra, "ana", maquina_id=maq["id"], inicio_ms=t(9), substituir="concluir")
        await conferir(r)
        assert avisos(b) == [("inj01", 0, "4712", 30, 0)]
    fabrica(cenario)


# ------------------------------------------------------------- quem estava fora
def test_painel_que_volta_ouve_de_novo_na_coleta_seguinte(fabrica, banco, maq, monkeypatch):
    em_producao(banco, maq, feitas=100)

    async def cenario(b, r):
        async def coleta_depois_de(corpo, espera, **extra):
            monkeypatch.setattr(cracha, "ESPERA_ASSINAR_S", espera)
            await passa(b, r, corpo, "status", **extra)
            await conferir(r)
            return avisos(b)
        um_aviso = [("inj01", 1, "4711", 100, 100)]
        await conferir(r)
        assert avisos(b) == um_aviso
        assert await coleta_depois_de(LIGOU, 60) == []                   # ele ainda pode não ter assinado
        assert await coleta_depois_de(LIGOU, 0) == um_aviso
        assert await coleta_depois_de(CAIU, 0) == []
        assert await coleta_depois_de(LIGOU, 0, retida=True) == []       # já estava lá quando o Nexus assinou
    fabrica(cenario)


def test_nexus_que_volta_diz_so_a_situacao_de_agora(fabrica, banco, maq):
    em_producao(banco, maq)

    async def cenario(b, r):
        await conferir(r)
        assert avisos(b) == [("inj01", 0, "4711", 100, 80)]
        b.logins = {}                                                    # a plataforma saiu do ar
        b.derrubar_todos()
        await ate(r, "recusado", "inj01")
        for minuto, total in ((40, 1090), (45, 1100)):
            ingerir(banco, maq, contador=[P(t(8, minuto), total)])
            await conferir(r)
        b.logins = dict.fromkeys(("inj01", "inj02"), TOKEN)
        await ate(r, "conectado", "inj01")
        await quieto(r)
        assert avisos(b) == []                                           # espera a coleta, para não dizer coisa velha
        await conferir(r)
        assert avisos(b) == [("inj01", 1, "4711", 100, 100)]
    fabrica(cenario)


def test_aviso_negado_aparece_na_tela_e_nao_segura_o_cracha(fabrica, banco, maq):
    em_producao(banco, maq, feitas=100)

    async def cenario(b, r):
        b.negar_publicacao = "op_completa"
        for tentativa in range(1, cracha.TENTATIVAS + 1):
            logins = len(b.logins_feitos)
            await r.conferir_ops()
            async with asyncio.timeout(3):                               # negar derruba a conexão, e o Nexus volta
                while len(b.logins_feitos) == logins or r._paineis["inj01"].conexao is None:
                    await asyncio.sleep(0.002)
            assert b.negadas == tentativa
            assert (r.status()["inj01"]["situacao"] == "sem_resposta") == (tentativa == cracha.TENTATIVAS)
        assert "OP completa" in r.status()["inj01"]["detalhe"] and r.status()["inj01"]["aviso"] is None
        assert r.status()["inj02"]["situacao"] == "conectado"
        await passa(b, r, b"", "outra")                                  # um crachá, e ele tem resposta
        assert b.negadas == cracha.TENTATIVAS                            # sem insistir entre uma coleta e outra
        b.negar_publicacao = False
        await conferir(r)
        assert avisos(b) == [("inj01", 1, "4711", 100, 100)]
        s = r.status()["inj01"]
        assert (s["situacao"], s["detalhe"], s["aviso"]["op"]) == ("conectado", "", "4711")
    fabrica(cenario)


# ------------------------------------------------------------- quem não é avisado
def test_maquina_fora_do_mes_e_mes_pausado(fabrica, banco, maq):
    em_producao(banco, maq, feitas=100)

    async def cenario(b, r):
        config.set_("ativo", False)                                      # pausado: a contagem está velha
        await passa(b, r, cartao("4711"))
        assert avisos(b) == []
        config.set_("ativo", True)
        await passa(b, r, cartao("4711"))
        assert len(avisos(b)) == 1
    fabrica(cenario)
    assert list(op_completa.das_maquinas()) == ["inj01"] and op_completa.do_cartao("inj01", "4711").completa
    assert op_completa.do_cartao("painel_sem_maquina", "4711") is None
    for coluna, valor in (("ativo", 0), ("plataforma", "outra")):
        with banco.get_conn() as c:
            antes = c.execute(f"SELECT {coluna} FROM maquinas WHERE codigo = 'inj01'").fetchone()[0]
            c.execute(f"UPDATE maquinas SET {coluna} = ? WHERE codigo = 'inj01'", (valor,))
        assert op_completa.das_maquinas() == {} and op_completa.do_cartao("inj01", "4711") is None, coluna
        with banco.get_conn() as c:
            c.execute(f"UPDATE maquinas SET {coluna} = ? WHERE codigo = 'inj01'", (antes,))


# ------------------------------------------------------------- junto da coleta
@pytest.mark.parametrize("resultado, confere", [(Resumo(), True), (None, False), (RuntimeError("fora do ar"), False)])
def test_so_a_coleta_que_terminou_leva_a_conferir(banco, monkeypatch, resultado, confere):
    """MES pausado ou plataforma fora do ar: não há contagem nova para comparar."""
    col, feito, dormir = coletor.Coletor(), [], asyncio.sleep

    async def passada():
        if feito:
            raise asyncio.CancelledError
        feito.append("coleta")
        col.acordar()
        if isinstance(resultado, Exception):
            raise resultado
        return resultado

    async def conferir_ops():
        feito.append("confere")

    async def nada():
        pass
    monkeypatch.setattr(cracha.respondedor, "conferir_ops", conferir_ops, raising=False)
    for nome, falso in (("passada", passada), ("_estoque", nada), ("_faxina", nada)):
        monkeypatch.setattr(col, nome, falso)
    monkeypatch.setattr(coletor.asyncio, "sleep", lambda _s: dormir(0))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(col._laco(), 5))
    assert feito == ["coleta"] + ["confere"] * confere


def test_falha_ao_ler_as_ops_nao_derruba_a_coleta(fabrica, caplog):
    async def cenario(b, r):
        def quebrou():
            raise RuntimeError("banco ocupado")
        r._ops = quebrou
        with caplog.at_level(logging.ERROR, "mes.cracha"):
            await conferir(r)
        assert "banco ocupado" in caplog.text and r.status()["inj01"]["situacao"] == "conectado"
    fabrica(cenario)


def test_da_ultima_peca_ao_painel(coleta, monkeypatch):
    """O caminho todo: o painel conta e publica, o Nexus coleta e avisa."""
    p, banco = coleta.plataforma, coleta.banco
    maq = cadastros.obter_maquina_por_codigo("inj01")
    ordens.liberar(nova_op(banco, maq, 100, numero="4711"), "ana")
    p.publicar("inj01", "op_rfid", (t(8), 1, {"op_rfid": "4711"}))
    p.publicar("inj01", "injecao_hora", (t(7, 45), 40, {}), (t(8), 48, {}), (t(8, 15), 60, {"op_rfid": "4711"}))
    for nome, valor in (("ESPERA_MIN_S", 0.02), ("ESPACO_S", 0.01)):
        monkeypatch.setattr(cracha, nome, valor)

    async def tudo():
        async with Broker({"inj01": TOKEN}) as b:
            cracha.salvar_servidor({"host": "127.0.0.1", "porta": b.porta, "tls": False})
            cracha.salvar_painel({"label": "inj01", "token": TOKEN})
            r = cracha.Respondedor()
            await r.aplicar()

            async def coletar(agora):
                coleta.relogio[0] = agora
                assert await coleta.coletor.passada()
                await conferir(r)
                return avisos(b)
            try:
                await ate(r, "conectado", "inj01")
                assert await coletar(t(8, 16)) == [("inj01", 0, "4711", 100, 60)]
                assert await coletar(t(8, 17)) == []
                p.publicar("inj01", "injecao_hora", (t(8, 30), 101, {"op_rfid": "4711"}))
                assert await coletar(t(8, 31)) == [("inj01", 1, "4711", 100, 101)]
            finally:
                await r.parar()
    asyncio.run(asyncio.wait_for(tudo(), 20))
