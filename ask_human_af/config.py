"""Settings come from one TOML file, named by --config or ASK_HUMAN_AF_CONFIG."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG_ENV = "ASK_HUMAN_AF_CONFIG"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class ServerConfig:
    port: int
    data_dir: Path
    key_file: Path
    allowed_logins: frozenset[str]
    retain_hours: float


class Config:
    def __init__(self, path: str | None):
        chosen = path or os.environ.get(CONFIG_ENV)
        if not chosen:
            raise ConfigError(f"no config file: pass --config PATH or set {CONFIG_ENV} (see config.example.toml)")
        self.path = Path(chosen).expanduser().resolve()
        try:
            self.data = tomllib.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise ConfigError(f"cannot read config {self.path}: {err}") from err

    def _get(self, section: str, name: str, kind: type | tuple[type, ...]):
        value = self.data.get(section, {}).get(name)
        if not isinstance(value, kind) or isinstance(value, bool) or value == "":
            raise ConfigError(f"{self.path}: [{section}] {name} is missing or has the wrong type")
        return value

    def _path(self, name: str) -> Path:
        """A relative path is relative to the config file's folder, not the current one."""
        return self.path.parent / Path(self._get("server", name, str)).expanduser()

    def client_url(self) -> str:
        url = self._get("client", "url", str).rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ConfigError(f"{self.path}: [client] url must start with http:// or https://")
        return url

    def key_file(self) -> Path:
        return self._path("key_file")

    def server(self) -> ServerConfig:
        logins = self._get("server", "allowed_logins", list)
        if not all(isinstance(login, str) and login for login in logins):
            raise ConfigError(f"{self.path}: [server] allowed_logins must be a list of strings")
        return ServerConfig(port=self._get("server", "port", int), data_dir=self._path("data_dir"),
                            key_file=self.key_file(), allowed_logins=frozenset(logins),
                            retain_hours=self._get("server", "retain_hours", (int, float)))
