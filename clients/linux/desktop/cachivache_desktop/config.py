"""The app's settings: which programs make up Cachivache and where logs go.

`~/.config/cachivache/app.toml`, written once by `install.sh` and then
Sergio's (or an agent's) to edit. Every service is a plain command, so the
app never guesses paths at run time.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ORDER = ("whisper", "brain", "client")  # start order; stop is the reverse
LABELS = {"whisper": "Speech to text", "brain": "Brain", "client": "Voice client"}


@dataclass
class ServiceConfig:
    name: str
    command: list[str]
    port: int | None = None  # ready once this loopback port accepts
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    ready_timeout: float = 90.0

    @property
    def label(self) -> str:
        return LABELS.get(self.name, self.name)


@dataclass
class AppConfig:
    services: list[ServiceConfig]
    log_dir: Path
    keys_command: list[str] | None = None
    keep_transcripts: bool = False
    path: Path | None = None


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "cachivache"


def default_path() -> Path:
    return config_dir() / "app.toml"


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(base) / "cachivache"


def _expand(s: str) -> str:
    return os.path.expandvars(os.path.expanduser(s))


class ConfigError(ValueError):
    pass


def parse(text: str, path: Path | None = None) -> AppConfig:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path or 'config'}: {e}") from e
    services_raw = data.get("services", {})
    if not isinstance(services_raw, dict):
        raise ConfigError("[services] must be a table")
    unknown = set(services_raw) - set(ORDER)
    if unknown:
        raise ConfigError(f"unknown services: {', '.join(sorted(unknown))} (expected {', '.join(ORDER)})")
    if "client" not in services_raw:
        raise ConfigError("[services.client] is required")
    services = []
    for name in ORDER:
        raw = services_raw.get(name)
        if raw is None:
            continue
        cmd = raw.get("command")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
            raise ConfigError(f"[services.{name}] command must be a non-empty list of strings")
        port = raw.get("port")
        if port is not None and (not isinstance(port, int) or not 0 < port < 65536):
            raise ConfigError(f"[services.{name}] port must be 1-65535")
        env = raw.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            raise ConfigError(f"[services.{name}] env must map names to strings")
        services.append(
            ServiceConfig(
                name=name,
                command=[_expand(c) for c in cmd],
                port=port,
                cwd=_expand(raw["cwd"]) if raw.get("cwd") else None,
                env={k: _expand(v) for k, v in env.items()},
                ready_timeout=float(raw.get("ready_timeout", 90)),
            )
        )
    keys = data.get("keys", {}).get("command")
    if keys is not None and (not isinstance(keys, list) or not all(isinstance(c, str) for c in keys)):
        raise ConfigError("[keys] command must be a list of strings")
    log_dir = Path(_expand(data.get("log_dir", str(state_dir() / "logs"))))
    return AppConfig(
        services=services,
        log_dir=log_dir,
        keys_command=[_expand(c) for c in keys] if keys else None,
        keep_transcripts=bool(data.get("keep_transcripts", False)),
        path=path,
    )


def load(path: Path | None = None) -> AppConfig:
    path = path or default_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise ConfigError(f"{path} is missing: run clients/linux/desktop/install.sh") from e
    return parse(text, path)
