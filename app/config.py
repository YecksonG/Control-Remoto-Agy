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


def get_settings() -> Settings:
    """Build runtime settings from environment variables and optional env file."""
    env_file = Path(os.getenv("MEWTWO_ENV_FILE", str(DEFAULT_ENV_FILE))).expanduser()
    load_env_file(env_file)

    host = os.getenv("MEWTWO_HOST", "127.0.0.1")
    port = int(os.getenv("MEWTWO_PORT", "7682"))
    base_dir = Path(os.getenv("MEWTWO_BASE_DIR", str(Path.cwd()))).expanduser().resolve()

    return Settings(
        host=host,
        port=port,
        base_dir=base_dir,
        env_file=env_file,
    )
