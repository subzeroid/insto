"""Config loader: env + ~/.insto/config.toml with cli precedence.

Precedence (highest first): explicit flag (cli_overrides) > env var > toml file >
hard-coded default. The home directory `~/.insto` is created with mode `0700`
and `config.toml` is written with mode `0600`. Loading a world- or
group-readable `config.toml` is refused with a clear `BackendError` so a token
never silently leaks via permissions drift.

Tests can isolate the on-disk state by setting `$INSTO_HOME` to a tmp_path.
"""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import tomli_w

from insto._redact import _PROXY_USERINFO_RE, register_secret
from insto.exceptions import BackendError
from insto.ui.theme import DEFAULT_THEME_NAME

CONFIG_HOME_ENV = "INSTO_HOME"
DEFAULT_CONFIG_DIR_NAME = ".insto"

ENV_TOKEN = "HIKERAPI_TOKEN"
ENV_PROXY = "HIKERAPI_PROXY"
ENV_OUTPUT_DIR = "INSTO_OUTPUT_DIR"
ENV_DB_PATH = "INSTO_DB_PATH"
ENV_WATCH_WEBHOOK_URL = "INSTO_WATCH_WEBHOOK_URL"
ENV_THEME = "INSTO_THEME"
ENV_AIOGRAPI_USERNAME = "AIOGRAPI_USERNAME"
ENV_AIOGRAPI_PASSWORD = "AIOGRAPI_PASSWORD"
ENV_AIOGRAPI_TOTP = "AIOGRAPI_TOTP_SEED"
BACKEND_HIKERAPI = "hikerapi"
LEGACY_BACKEND_HIKER = "hiker"
BACKEND_AIOGRAPI = "aiograpi"
BACKEND_FAKE = "fake"
HIKERAPI_SECTION = "hikerapi"
LEGACY_HIKER_SECTION = "hiker"

Origin = Literal["flag", "env", "toml", "default"]


def config_dir() -> Path:
    """Return path to ~/.insto (or $INSTO_HOME for test isolation)."""
    override = os.environ.get(CONFIG_HOME_ENV)
    if override:
        return Path(override)
    return Path.home() / DEFAULT_CONFIG_DIR_NAME


def config_file_path() -> Path:
    """Return path to ~/.insto/config.toml."""
    return config_dir() / "config.toml"


def db_path() -> Path:
    """Default sqlite store path (~/.insto/store.db)."""
    return config_dir() / "store.db"


def output_dir() -> Path:
    """Default output directory for exports and downloaded media."""
    return Path("./output")


def cli_history_path() -> Path:
    """Path to the prompt_toolkit history file (~/.insto/cli_history)."""
    return config_dir() / "cli_history"


def ensure_config_dir() -> Path:
    """Create ~/.insto if missing; ensure mode 0700; return its Path."""
    p = config_dir()
    if p.exists():
        if not p.is_dir():
            raise BackendError(f"config dir is not a directory: {p}")
        p.chmod(0o700)
    else:
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
        p.chmod(0o700)
    return p


@dataclass(slots=True)
class Config:
    """Resolved configuration. `sources` maps each key to where its value came from."""

    hiker_token: str | None = None
    hiker_proxy: str | None = None
    output_dir: Path = field(default_factory=lambda: Path("./output"))
    db_path: Path = field(default_factory=db_path)
    cli_history_path: Path = field(default_factory=cli_history_path)
    theme: str = DEFAULT_THEME_NAME
    backend: str = BACKEND_HIKERAPI
    aiograpi_username: str | None = None
    aiograpi_password: str | None = None
    aiograpi_totp_seed: str | None = None
    aiograpi_session_path: Path = field(
        default_factory=lambda: config_dir() / "aiograpi.session.json"
    )
    sources: dict[str, Origin] = field(default_factory=dict)
    watch_webhook_url: str | None = None


def _check_not_world_readable(path: Path) -> None:
    """Raise BackendError if `path` has any group/other permission bits set."""
    st = path.stat()
    leaked = st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
    if leaked:
        raise BackendError(
            f"refusing to read group/world-accessible config: {path} "
            f"(mode={oct(st.st_mode & 0o777)}); chmod 600 required"
        )


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    if sys.platform == "win32":
        from win32con import OPEN_EXISTING

        from insto._windows_files import open_private

        try:
            fd = open_private(path, disposition=OPEN_EXISTING, readonly=True)
        except OSError as exc:
            raise BackendError(
                f"refusing to read inaccessible or non-private config: {path}"
            ) from exc
        with os.fdopen(fd, "rb") as stream:
            return tomllib.load(stream)
    _check_not_world_readable(path)
    with path.open("rb") as f:
        return tomllib.load(f)


def _pick(
    cli: dict[str, Any],
    cli_key: str,
    env_var: str | None,
    toml_value: Any,
    default: Any,
) -> tuple[Any, Origin]:
    """Apply precedence: cli > env > toml > default."""
    if cli_key in cli and cli[cli_key] is not None:
        return cli[cli_key], "flag"
    if env_var:
        env_value = os.environ.get(env_var)
        if env_value is not None and env_value != "":
            return env_value, "env"
    if toml_value is not None:
        return toml_value, "toml"
    return default, "default"


def normalize_backend(value: Any) -> str:
    """Return the public backend name, accepting legacy config aliases."""
    backend = str(value) if value else BACKEND_HIKERAPI
    if backend == LEGACY_BACKEND_HIKER:
        return BACKEND_HIKERAPI
    return backend


def load_config(
    cli_overrides: dict[str, Any] | None = None,
    *,
    toml_data: dict[str, Any] | None = None,
) -> Config:
    """Build a Config with precedence: cli_overrides > env > toml > defaults.

    Recognised `cli_overrides` keys:
        hiker_token, hiker_proxy, output_dir, db_path
    """
    cli = cli_overrides or {}
    toml_data = _read_toml(config_file_path()) if toml_data is None else toml_data
    raw_hikerapi = toml_data.get(HIKERAPI_SECTION)
    raw_legacy_hiker = toml_data.get(LEGACY_HIKER_SECTION)
    if isinstance(raw_hikerapi, dict):
        hiker_toml: dict[str, Any] = raw_hikerapi
    elif isinstance(raw_legacy_hiker, dict):
        hiker_toml = raw_legacy_hiker
    else:
        hiker_toml = {}
    raw_aio = toml_data.get("aiograpi")
    aio_toml: dict[str, Any] = raw_aio if isinstance(raw_aio, dict) else {}

    sources: dict[str, Origin] = {}

    token, sources["hikerapi.token"] = _pick(
        cli, "hiker_token", ENV_TOKEN, hiker_toml.get("token"), None
    )
    proxy, sources["hikerapi.proxy"] = _pick(
        cli, "hiker_proxy", ENV_PROXY, hiker_toml.get("proxy"), None
    )
    out_value, sources["output_dir"] = _pick(
        cli, "output_dir", ENV_OUTPUT_DIR, toml_data.get("output_dir"), "./output"
    )
    db_value, sources["db_path"] = _pick(
        cli, "db_path", ENV_DB_PATH, toml_data.get("db_path"), str(db_path())
    )
    theme_value, sources["theme"] = _pick(
        cli, "theme", ENV_THEME, toml_data.get("theme"), DEFAULT_THEME_NAME
    )
    backend_value, sources["backend"] = _pick(
        cli, "backend", "INSTO_BACKEND", toml_data.get("backend"), BACKEND_HIKERAPI
    )
    aio_user, sources["aiograpi.username"] = _pick(
        cli, "aiograpi_username", ENV_AIOGRAPI_USERNAME, aio_toml.get("username"), None
    )
    aio_pass, sources["aiograpi.password"] = _pick(
        cli, "aiograpi_password", ENV_AIOGRAPI_PASSWORD, aio_toml.get("password"), None
    )
    aio_totp, sources["aiograpi.totp_seed"] = _pick(
        cli, "aiograpi_totp_seed", ENV_AIOGRAPI_TOTP, aio_toml.get("totp_seed"), None
    )
    aio_session_raw = aio_toml.get("session_path")
    aio_session = (
        Path(str(aio_session_raw)).expanduser().resolve()
        if aio_session_raw
        else config_dir() / "aiograpi.session.json"
    )
    sources["aiograpi.session_path"] = "toml" if aio_session_raw else "default"
    sources["cli_history_path"] = "default"
    watch_webhook_url = os.environ.get(ENV_WATCH_WEBHOOK_URL) or None
    sources["watch.webhook_url"] = "env" if watch_webhook_url else "default"

    # Register the resolved token / proxy with the redaction set so any error
    # message that happens to echo them (SDK exception strings, httpx logs,
    # tracebacks containing constructor args) is scrubbed before reaching
    # stderr or the rotating log file. `register_secret` is a no-op for
    # values shorter than 4 chars, so empty/short fixtures are safe.
    if isinstance(token, str):
        register_secret(token)
    if isinstance(proxy, str):
        register_secret(proxy)
    if isinstance(aio_pass, str):
        register_secret(aio_pass)
    if isinstance(aio_totp, str):
        register_secret(aio_totp)
    if watch_webhook_url:
        register_secret(watch_webhook_url)

    return Config(
        hiker_token=token,
        hiker_proxy=proxy,
        output_dir=Path(out_value),
        db_path=Path(db_value),
        cli_history_path=cli_history_path(),
        watch_webhook_url=watch_webhook_url,
        theme=str(theme_value) if theme_value else DEFAULT_THEME_NAME,
        backend=normalize_backend(backend_value),
        aiograpi_username=aio_user,
        aiograpi_password=aio_pass,
        aiograpi_totp_seed=aio_totp,
        aiograpi_session_path=aio_session,
        sources=sources,
    )


def write_config(values: dict[str, Any]) -> Path:
    """Write `values` to ~/.insto/config.toml as 0600. Refuse world-readable result.

    `values` mirrors what `load_config` reads, e.g.
    `{"hikerapi": {"token": "...", "proxy": "..."}, "output_dir": "./out"}`.
    """
    ensure_config_dir()
    path = config_file_path()
    payload = tomli_w.dumps(values).encode("utf-8")
    if sys.platform == "win32":
        from insto._windows_files import private_temporary

        fd, tmp = private_temporary(path.parent)
    else:
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
        tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if sys.platform != "win32":
            tmp.chmod(0o600)
            _check_not_world_readable(tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def _redact(value: str) -> str:
    """Mask all but the last 4 chars of a secret."""
    if len(value) <= 4:
        return "***"
    return f"***{value[-4:]}"


def effective_config_report(config: Config) -> list[dict[str, Any]]:
    """Return rows of `{key, value, origin}` for the `/config` command."""
    redacted_keys = {"hikerapi.token", "aiograpi.password", "aiograpi.totp_seed"}
    snapshot: dict[str, Any] = {
        "hikerapi.token": config.hiker_token,
        "hikerapi.proxy": config.hiker_proxy,
        "output_dir": str(config.output_dir),
        "db_path": str(config.db_path),
        "cli_history_path": str(config.cli_history_path),
        "watch.webhook_url": "configured" if config.watch_webhook_url else "disabled",
        "theme": config.theme,
        "backend": config.backend,
        "aiograpi.username": config.aiograpi_username,
        "aiograpi.password": config.aiograpi_password,
        "aiograpi.totp_seed": config.aiograpi_totp_seed,
        "aiograpi.session_path": str(config.aiograpi_session_path),
    }
    rows: list[dict[str, Any]] = []
    for key, value in snapshot.items():
        display: Any
        if value is None:
            display = None
        elif key in redacted_keys:
            display = _redact(str(value))
        elif key == "hikerapi.proxy":
            # Proxy URLs may carry `user:pass@host:port` userinfo. Mask the
            # credentials but keep the host/port visible so the operator can
            # still verify which proxy is configured.
            display = _PROXY_USERINFO_RE.sub(r"\1***:***@", str(value))
        else:
            display = value
        rows.append(
            {
                "key": key,
                "value": display,
                "origin": config.sources.get(key, "default"),
            }
        )
    return rows
