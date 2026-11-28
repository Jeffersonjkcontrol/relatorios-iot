"""Licença instalada: quais módulos esta instalação pode usar.

Formato e assinatura: ver assinatura.py. Funciona sem internet.
- Venceu: 30 dias de carência com tudo ligado; depois os módulos ficam em modo
  leitura. Nada é apagado e a produção (núcleo) nunca para.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import date, datetime

from app.admin.settings import _get, _set
from app.modulos.assinatura import LicencaInvalida, decodificar

__all__ = ["LicencaInvalida", "decodificar", "instalacao_id", "Estado", "estado", "instalar", "remover",
           "CARENCIA_DIAS"]

CARENCIA_DIAS = 30


# ------------------------------------------------------------ instalação

def instalacao_id() -> str:
    """Código desta instalação, criado uma vez. A licença é emitida para ele."""
    atual = _get("instalacao_id", "")
    if not atual:
        alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # sem 0/O e 1/I: ditado por telefone
        blocos = ["".join(secrets.choice(alfabeto) for _ in range(4)) for _ in range(3)]
        atual = "JK-" + "-".join(blocos)
        _set("instalacao_id", atual)
    return atual


# ------------------------------------------------------------ estado

@dataclass
class Estado:
    situacao: str            # sem_licenca | valida | carencia | vencida | invalida
    mensagem: str = ""
    cliente: str = ""
    emitida: str = ""
    validade: str | None = None
    maquinas: int | None = None
    modulos: dict[str, str] = field(default_factory=dict)
    dias: int | None = None  # dias até vencer (valida) ou até virar leitura (carencia)

    @property
    def libera(self) -> bool:
        """Módulos da licença funcionando por completo."""
        return self.situacao in ("valida", "carencia")


def _hoje() -> date:
    from app.mes.tempo import TZ
    return datetime.now(TZ).date()


def _avaliar(payload: dict, hoje: date) -> Estado:
    validade = payload.get("validade")
    est = Estado("valida", cliente=str(payload.get("cliente", "")), emitida=str(payload.get("emitida", "")),
                 validade=validade, maquinas=payload.get("maquinas"),
                 modulos={str(k): str(v) for k, v in payload["modulos"].items()})
    if not validade:
        est.mensagem = "Licença sem data de vencimento."
        return est
    fim = date.fromisoformat(validade)
    restante = (fim - hoje).days
    if restante >= 0:
        est.dias = restante
        est.mensagem = f"Válida até {fim:%d/%m/%Y}."
    elif restante >= -CARENCIA_DIAS:
        est.situacao = "carencia"
        est.dias = CARENCIA_DIAS + restante
        est.mensagem = (f"Licença venceu em {fim:%d/%m/%Y}. Os módulos continuam funcionando por mais "
                        f"{est.dias} dia(s); depois ficam só para consulta. Fale com a JKControl.")
    else:
        est.situacao = "vencida"
        est.mensagem = (f"Licença venceu em {fim:%d/%m/%Y}. Os módulos estão só para consulta — nenhum dado "
                        f"foi apagado. Fale com a JKControl para renovar.")
    return est


def estado(hoje: date | None = None) -> Estado:
    texto = _get("licenca", "")
    if not texto:
        return Estado("sem_licenca", "Nenhuma licença instalada: só o núcleo MES está liberado.")
    try:
        payload = decodificar(texto)
    except LicencaInvalida as e:
        return Estado("invalida", str(e))
    if payload.get("instalacao") != instalacao_id():
        return Estado("invalida", "Esta licença foi emitida para outra instalação.")
    try:
        return _avaliar(payload, hoje or _hoje())
    except ValueError:
        return Estado("invalida", "Data de validade da licença inválida.")


def instalar(texto: str) -> Estado:
    """Valida e grava. Só grava se for desta instalação e com assinatura correta."""
    texto = (texto or "").strip()
    if not texto:
        raise LicencaInvalida("Cole o texto da licença ou escolha o arquivo .lic.")
    payload = decodificar(texto)
    if payload.get("instalacao") != instalacao_id():
        raise LicencaInvalida(f"Esta licença é da instalação {payload.get('instalacao')}; "
                              f"o código desta é {instalacao_id()}.")
    _set("licenca", texto)
    return estado()


def remover() -> None:
    _set("licenca", "")
