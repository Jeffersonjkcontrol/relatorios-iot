"""Módulos licenciados: o que está liberado, visível e em modo leitura.

Situação de um módulo:
- "ativo"      funciona por completo (licença válida, em carência ou em transição)
- "leitura"    licença vencida há mais de 30 dias: telas abrem, nada se altera
- "desligado"  não licenciado (ou ainda não construído): some do menu

Desligar nunca apaga dados: as tabelas existem sempre; a licença só decide o que
aparece e o que pode ser alterado. Religar devolve tudo como estava.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from fastapi import HTTPException

from app.admin.settings import _get, _set
from app.modulos import licenca
from app.modulos.catalogo import CATALOGO, GRUPOS, POR_ID, Modulo

TRANSICAO_DIAS = 30
# Módulos que existiam como liga/desliga antes da licença: quem já usava não perde
# de uma hora para outra — ganha 30 dias para instalar a licença.
_LEGADO = {"moldes": "modulo_moldes"}

_ORDEM = {"desligado": 0, "leitura": 1, "ativo": 2}


@dataclass
class Situacao:
    estado: str          # ativo | leitura | desligado
    motivo: str = ""     # licenca | carencia | vencida | transicao | dependencia | indisponivel | sem_licenca
    ate: str | None = None


def _transicao(modulo_id: str, hoje: date) -> Situacao | None:
    chave = _LEGADO.get(modulo_id)
    if not chave or _get(chave, "0") != "1":
        return None
    ate = _get(f"transicao_ate:{modulo_id}", "")
    if not ate:
        ate = (hoje + timedelta(days=TRANSICAO_DIAS)).isoformat()
        _set(f"transicao_ate:{modulo_id}", ate)
    if hoje <= date.fromisoformat(ate):
        return Situacao("ativo", "transicao", ate)
    return None


def situacao(modulo_id: str, est: licenca.Estado | None = None, hoje: date | None = None,
             _vistos: frozenset = frozenset()) -> Situacao:
    m = POR_ID.get(modulo_id)
    if not m or not m.disponivel:
        return Situacao("desligado", "indisponivel")
    est = est or licenca.estado(hoje)
    hoje = hoje or licenca._hoje()

    if modulo_id in est.modulos and est.situacao in ("valida", "carencia", "vencida"):
        s = Situacao("leitura" if est.situacao == "vencida" else "ativo",
                     {"valida": "licenca", "carencia": "carencia", "vencida": "vencida"}[est.situacao],
                     est.validade)
    else:
        s = _transicao(modulo_id, hoje) or Situacao("desligado", "sem_licenca")

    # Um módulo nunca fica "mais ligado" que aquilo de que depende
    for dep in m.depende:
        if dep in _vistos:
            continue
        sd = situacao(dep, est, hoje, _vistos | {modulo_id})
        if _ORDEM[sd.estado] < _ORDEM[s.estado]:
            s = Situacao(sd.estado, "dependencia", s.ate)
    return s


def oculto(modulo_id: str) -> bool:
    """O gestor pode esconder do menu um módulo licenciado que não usa."""
    return _get(f"modulo_oculto:{modulo_id}", "0") == "1"


def ocultar(modulo_id: str, sim: bool) -> None:
    if modulo_id not in POR_ID:
        raise ValueError("Módulo desconhecido.")
    _set(f"modulo_oculto:{modulo_id}", "1" if sim else "0")


def visivel(modulo_id: str, est: licenca.Estado | None = None) -> bool:
    return situacao(modulo_id, est).estado != "desligado" and not oculto(modulo_id)


def liberado(modulo_id: str, escrita: bool = False, est: licenca.Estado | None = None) -> bool:
    e = situacao(modulo_id, est).estado
    return e == "ativo" if escrita else e != "desligado"


def exigir(modulo_id: str, escrita: bool = False):
    """Dependência FastAPI para rotas de um módulo (a checagem é no servidor)."""
    def dependencia():
        s = situacao(modulo_id)
        if s.estado == "desligado":
            raise HTTPException(status_code=403, detail=f"Módulo {POR_ID[modulo_id].nome} não está liberado "
                                                        f"nesta instalação. Fale com a JKControl.")
        if escrita and s.estado != "ativo":
            raise HTTPException(status_code=403, detail=f"Módulo {POR_ID[modulo_id].nome} em modo consulta: "
                                                        f"a licença venceu. Nenhum dado foi apagado.")
    return dependencia


def modo(modulo_id: str) -> str:
    """'proprio' (a fábrica é dona dos dados) ou 'integrado' (o ERP do cliente é)."""
    from app.modulos.catalogo import PROPRIO
    return licenca.estado().modulos.get(modulo_id) or PROPRIO


def resumo() -> dict:
    """Tudo o que as telas precisam: menu, página de licença e configurações."""
    est = licenca.estado()
    itens = []
    for m in CATALOGO:
        s = situacao(m.id, est)
        itens.append({"id": m.id, "nome": m.nome, "descricao": m.descricao, "grupo": m.grupo,
                      "disponivel": m.disponivel, "estado": s.estado, "motivo": s.motivo, "ate": s.ate,
                      "oculto": oculto(m.id), "visivel": s.estado != "desligado" and not oculto(m.id),
                      "menu": m.menu, "perms": m.perms, "modo": est.modulos.get(m.id),
                      "depende": [POR_ID[d].nome for d in m.depende]})
    return {"licenca": est, "modulos": itens, "grupos": GRUPOS,
            "menu": [(rot, url, i["id"], i["perms"]) for i in itens if i["visivel"] for rot, url in i["menu"]]}
