"""Настройки системы: переменные окружения с префиксом FLORAPLAN_ или файл .env."""
from functools import lru_cache
from pathlib import Path
import os
import sys

import secrets

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator
from .http_security import DEFAULT_CSP

# прежнее значение по умолчанию и пример из deploy/.env.example — такие ключи не используются
_WEAK_SECRETS = {"change-me-in-production", "длинная-случайная-строка-для-подписи-токенов"}
_secret_cache: dict[Path, str] = {}


def _default_data_dir() -> Path:
    # в собранной Windows-версии данные лежат рядом с exe, иначе — в backend/data
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "data"
    return Path(__file__).resolve().parent.parent / "data"


def _env_files() -> tuple[str, ...]:
    # .env в текущем каталоге; в Windows-версии — ещё и рядом с exe (запуск ярлыком из другого каталога)
    if getattr(sys, "frozen", False):
        return (str(Path(sys.executable).resolve().parent / ".env"), ".env")
    return (".env",)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FLORAPLAN_", env_file=_env_files(), extra="ignore", hide_input_in_errors=True)

    data_dir: Path = _default_data_dir()
    # postgresql+psycopg://user:pass@host:5432/flora_db  или sqlite:///путь.db
    database_url: str = ""
    # ключ подписи токенов входа; не задан — создаётся случайный и хранится в data/secret.key
    secret_key: str = ""
    token_hours: int = 12

    # ключи внешних систем (заголовок X-API-Key)
    shop_api_key: str = "shop-demo-key"
    onec_api_key: str = "1c-demo-key"

    # почта для отправки заказов поставщикам; без SMTP заказы кладутся в data/outbox
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "zakupki@floraplan.local"
    smtp_tls: bool = True
    supplier_api_allowed_origins: str = ""  # deployment-controlled, exact HTTPS origins

    # погодный сервис Open-Meteo (координаты Тулы по умолчанию)
    weather_enabled: bool = True
    latitude: float = 54.19
    longitude: float = 37.62

    # адрес сайта для активной выгрузки остатков и цен каждые 15 минут (С-14); пусто — сайт сам опрашивает API
    shop_webhook_url: str = ""

    # процессов для расчёта прогноза (Р-1); 0 — по числу физических ядер, но не меньше 100 рядов на процесс; 1 — в одном
    forecast_workers: int = 0
    # Opt-in only: dedicated hosts with enough memory for a warm process pool.
    forecast_reuse_pool: bool = False
    forecast_pool_idle_seconds: int = Field(default=60, ge=10, le=300)

    # HTTPS прямо в сервере (Б-1): сертификат и закрытый ключ в формате PEM; пусто — HTTP
    # (в Docker HTTPS обеспечивает прокси Caddy, см. deploy/docker-compose.yml)
    ssl_certfile: str = ""
    ssl_keyfile: str = ""

    # адрес и порт веб-сервера Windows-версии (floraplan run принимает --host и --port)
    host: str = "127.0.0.1"
    port: int = 8000
    no_browser: bool = False

    scheduler_enabled: bool = True
    timezone: str = "Europe/Moscow"
    cors_origins: str = ""
    environment: str = Field(default_factory=lambda: os.getenv("ENV", "development"))
    hsts_enabled: bool | None = None  # None: enabled in production only
    csp_policy: str = DEFAULT_CSP
    forwarded_allow_ips: str = "127.0.0.1"
    timeout_keep_alive: int = Field(default=65, ge=1, le=300)
    statement_timeout_ms: int = Field(default=30000, ge=1000, le=300000)
    rate_limit_enabled: bool = True
    rate_limit_ordinary: int = Field(default=60, ge=1, le=10000)
    rate_limit_auth: int = Field(default=10, ge=1, le=1000)
    rate_limit_heavy: int = Field(default=30, ge=1, le=5000)
    rate_limit_redis_url: str = ""  # Render Key Value URL, never commit it

    @model_validator(mode="after")
    def production_secrets(self):
        if self.environment.lower() != "production":
            return self
        if not self.secret_key or self.secret_key in _WEAK_SECRETS or len(self.secret_key) < 32:
            raise ValueError("Production requires a unique secret key of at least 32 characters")
        if self.shop_api_key.endswith("-demo-key"):
            self.shop_api_key = ""
        if self.onec_api_key.endswith("-demo-key"):
            self.onec_api_key = ""
        return self

    @property
    def use_hsts(self) -> bool:
        return self.hsts_enabled if self.hsts_enabled is not None else self.environment.lower() == "production"

    @property
    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'floraplan.db').as_posix()}"

    @property
    def token_secret(self) -> str:
        """Ключ подписи токенов (Б-1). Без FLORAPLAN_SECRET_KEY ключ создаётся один раз при первом запуске
        и лежит в data/secret.key: общеизвестный ключ по умолчанию позволил бы подделать вход."""
        if self.secret_key and self.secret_key not in _WEAK_SECRETS:
            return self.secret_key
        path = self.data_dir / "secret.key"
        cached = _secret_cache.get(path)
        if cached:
            return cached
        self.ensure_dirs()
        try:
            with open(path, "x", encoding="ascii") as f:     # "x": два процесса не создадут разные ключи
                f.write(secrets.token_urlsafe(48))
        except FileExistsError:
            pass
        key = path.read_text(encoding="ascii").strip()
        if not key:
            raise RuntimeError(f"Пустой файл ключа {path}: удалите его, ключ создастся заново")
        _secret_cache[path] = key
        return key

    @property
    def ssl(self) -> dict:
        """Параметры TLS для uvicorn."""
        if not self.ssl_certfile:
            return {}
        return {"ssl_certfile": self.ssl_certfile, "ssl_keyfile": self.ssl_keyfile or None}

    @property
    def outbox_dir(self) -> Path:
        return self.data_dir / "outbox"

    @property
    def inbox_1c_dir(self) -> Path:
        return self.data_dir / "inbox_1c"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backup"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.outbox_dir, self.inbox_1c_dir, self.inbox_1c_dir / "processed", self.backup_dir):
            os.makedirs(d, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
