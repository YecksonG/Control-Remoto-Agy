import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_ENV_FILE = Path("~/.config/antigravity/mewtwo.env")


def load_env_file(env_path: Path) -> None:
    """Load key=value pairs from `env_path` into `os.environ` if not already set."""
    resolved = env_path.expanduser()
    if not resolved.is_file():
        return

    for raw_line in resolved.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    base_dir: Path
    env_file: Path
    pin_hash: str = ""
    pin_salt: str = ""
    session_secret: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    sabor_base_url: str = ""
    remote_api_secret: str = ""


def get_settings() -> Settings:
    """Build runtime settings from environment variables and optional env file."""
    env_file_raw = os.getenv("MEWTWO_ENV_FILE") or str(DEFAULT_ENV_FILE)
    env_file = Path(env_file_raw).expanduser()
    load_env_file(env_file)

    host = os.getenv("MEWTWO_HOST") or "127.0.0.1"
    port = int(os.getenv("MEWTWO_PORT") or "7682")
    base_dir_raw = os.getenv("MEWTWO_BASE_DIR") or str(Path.cwd())
    base_dir = Path(base_dir_raw).expanduser().resolve()

    return Settings(
        host=host,
        port=port,
        base_dir=base_dir,
        env_file=env_file,
        pin_hash=os.getenv("MEWTWO_PIN_HASH") or "",
        pin_salt=os.getenv("MEWTWO_PIN_SALT") or "",
        session_secret=os.getenv("MEWTWO_SESSION_SECRET") or "",
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN") or "",
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID") or "",
        sabor_base_url=os.getenv("SABOR_BASE_URL") or "",
        remote_api_secret=os.getenv("REMOTE_API_SECRET") or "",
    )
