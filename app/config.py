import os
from pathlib import Path
from urllib.parse import urlparse
from pydantic_settings import BaseSettings, SettingsConfigDict


def _clean(s: str) -> str:
    """Remove espaços e aspas (simples/duplas) das pontas. Usuários costumam colar
    valores entre aspas no .env por engano e o pydantic-settings não tira."""
    if not s:
        return s
    s = s.strip()
    for q in ('"', "'"):
        if len(s) >= 2 and s.startswith(q) and s.endswith(q):
            s = s[1:-1].strip()
    return s


def _strip_api_suffix(url: str) -> str:
    """Reduz a URL da plataforma a `https://host` (descarta /api, paths e querystrings —
    assim o usuario pode colar tanto o host quanto um endereco copiado do navegador)."""
    url = _clean(url)
    p = urlparse(url)
    if not p.scheme or not p.netloc:
        return url.rstrip("/")
    return f"{p.scheme}://{p.netloc}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parent.parent / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # jkcontrol.online, ou a mesma plataforma na rede da fabrica: o endereco que se abre no
    # navegador (ex.: http://192.168.0.10:8080)
    jkcontrol_base_url: str = "https://jkcontrol.online"
    jkcontrol_token: str = ""

    host: str = "127.0.0.1"
    port: int = 8000

    def platform(self, name: str) -> tuple[str, str]:
        """(endereco, chave em uso). A chave nasce no .env e o gestor pode trocar na tela."""
        if name == "jkcontrol":
            from app.mes import config as mes
            return self.endereco(), mes.chave_em_uso(_clean(self.jkcontrol_token))
        raise ValueError(f"Plataforma desconhecida: {name}")

    def endereco(self) -> str:
        return _strip_api_suffix(self.jkcontrol_base_url)

    def trocar_chave(self, nova: str) -> None:
        from app.mes import config as mes
        mes.trocar_chave(nova, _clean(self.jkcontrol_token))


settings = Settings()


_ENDERECO = urlparse(settings.endereco()).netloc or settings.endereco()

# O endereco aparece no topo das telas e nos relatorios: diz se os dados vem do
# jkcontrol.online ou da plataforma instalada na fabrica
PLATFORMS = [
    {"id": "jkcontrol", "label": f"JKControl ({_ENDERECO})", "endereco": _ENDERECO},
]

# Diretorio de dados persistentes (relatorios + SQLite). Em Docker, defina DATA_DIR=/app/data
DATA_DIR = Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parent.parent)
DATA_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR = DATA_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)
