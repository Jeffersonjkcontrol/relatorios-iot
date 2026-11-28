"""Assistente de licenças com modelos (tools/licenca/nova_licenca.py)."""
import sys
from datetime import date
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from app.modulos import assinatura
from test_fase1 import chave  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "licenca"))
import gerar_licenca as gl  # noqa: E402
import nova_licenca as nl  # noqa: E402


def test_modelos_e_dependencias():
    modelos = {m["id"]: m for m in nl.carregar_modelos()}
    assert {"completo", "completo_integrado", "mes", "fabril", "moldes", "teste"} <= set(modelos)
    completo = nl.modulos_do_modelo(modelos["completo"])
    assert "mao_obra" in completo and "energia" not in completo            # só os prontos
    assert set(completo.values()) == {"proprio"}
    integ = nl.modulos_do_modelo(modelos["completo_integrado"])
    assert integ["estoque"] == "integrado" and integ["custos"] == "proprio"   # custos não aceita integrado
    for m in modelos.values():                                               # todo modelo fecha as dependências
        mods = nl.modulos_do_modelo(m)
        assert nl.completar_dependencias(dict(mods))[1] == []
        gl.montar_modulos([f"{k}:{v}" for k, v in mods.items()])
    mods, incluidos = nl.completar_dependencias({"expedicao": "integrado"})
    assert list(mods) == ["cadastros_mestres", "ficha_tecnica", "estoque", "pedidos", "expedicao"]
    assert mods["estoque"] == "integrado" and len(incluidos) == 4


def test_leitura_de_respostas():
    hoje = date(2026, 1, 31)
    assert nl.ler_validade("", hoje) is None and nl.ler_validade("sem", hoje) is None
    assert nl.ler_validade("+30d", hoje) == "2026-03-02"
    assert nl.ler_validade("+1m", hoje) == "2026-02-28"                     # fim do mês
    assert nl.ler_validade("12m", hoje) == "2027-01-31" and nl.ler_validade("+1a", hoje) == "2027-01-31"
    assert nl.ler_validade("31/12/2026", hoje) == "2026-12-31"
    with pytest.raises(ValueError):
        nl.ler_validade("01/01/2020", hoje)
    with pytest.raises(ValueError):
        nl.ler_validade("amanhã", hoje)
    assert nl.ler_maquinas("") is None and nl.ler_maquinas("sem") is None and nl.ler_maquinas("45") == 45
    with pytest.raises(ValueError):
        nl.ler_maquinas("muitas")
    assert gl.validar_instalacao("jk rnnl wy62 bds2") == "JK-RNNL-WY62-BDS2"
    assert gl.validar_instalacao("RNNLWY62BDS2") == "JK-RNNL-WY62-BDS2"
    with pytest.raises(ValueError):
        gl.validar_instalacao("JK-123")


def test_gerar_salva_registra_e_reemite(chave, tmp_path):
    pem = tmp_path / "privada.pem"
    pem.write_bytes(chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
    pasta = tmp_path / "licencas"
    modelo = {m["id"]: m for m in nl.carregar_modelos()}["mes"]
    r = nl.gerar("jk-abcd-efgh-jkmn", "Fábrica Ação", modelo, nl.modulos_do_modelo(modelo), 10, "2027-12-31",
                 pasta, pem)
    assert r["arquivo"].name == "Fabrica_Acao_JK-ABCD-EFGH-JKMN_" + date.today().isoformat() + ".lic"
    lido = assinatura.decodificar(r["arquivo"].read_text(encoding="utf-8").strip())
    assert lido["instalacao"] == "JK-ABCD-EFGH-JKMN" and lido["maquinas"] == 10 and "pcp" in lido["modulos"]
    r2 = nl.gerar("JK-ABCD-EFGH-JKMN", "Fábrica Ação", modelo, {"moldes": "proprio", "estoque": "integrado",
                  "ficha_tecnica": "proprio", "cadastros_mestres": "proprio"}, None, None, pasta, pem)
    assert r2["arquivo"].name.endswith("_2.lic")                            # não sobrescreve
    ult = nl.ultimo_registro(pasta, "JK-ABCD-EFGH-JKMN")
    assert ult["cliente"] == "Fábrica Ação" and ult["modelo"] == "mes" and ult["maquinas"] == ""
    assert "estoque:integrado" in ult["modulos"].split(",")
    assert nl.ultimo_registro(pasta, "JK-ZZZZ-ZZZZ-ZZZZ") is None
    with pytest.raises(ValueError, match="depende"):
        nl.gerar("JK-ABCD-EFGH-JKMN", "X", modelo, {"custos": "proprio"}, None, None, pasta, pem)
    with pytest.raises(ValueError, match="Chave privada"):
        nl.gerar("JK-ABCD-EFGH-JKMN", "X", modelo, {"moldes": "proprio"}, None, None, pasta, tmp_path / "nada.pem")
