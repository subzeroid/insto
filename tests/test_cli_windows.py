"""Cross-platform startup and lock contracts exercised on native Windows in CI."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from insto.config import load_config
from insto.exceptions import BackendError, DailyBudgetReached
from insto.service.usage import UsageLedger
from insto.service.watch_lock import WatchProcessLock


def test_installed_cli_help_and_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("INSTO_HOME", str(home))
    monkeypatch.setenv("INSTO_BACKEND", "hikerapi")
    monkeypatch.setenv("HIKERAPI_TOKEN", "offline-windows-fixture")
    cli = Path(sys.executable).with_name("insto.exe" if os.name == "nt" else "insto")
    for args in (["--help"], ["setup", "--non-interactive"]):
        result = subprocess.run([str(cli), *args], capture_output=True, timeout=30)
        assert result.returncode == 0, (result.stdout, result.stderr)
    monkeypatch.delenv("HIKERAPI_TOKEN")
    assert load_config().hiker_token == "offline-windows-fixture"


def test_interactive_setup_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from insto.cli import _run_setup

    monkeypatch.setenv("INSTO_HOME", str(tmp_path))
    monkeypatch.setenv("INSTO_BACKEND", "hikerapi")
    monkeypatch.delenv("HIKERAPI_TOKEN", raising=False)
    answers = iter(["hikerapi", "offline-wizard-token", "", "", ""])
    assert _run_setup(prompt=lambda _: next(answers)) == 0
    assert load_config().hiker_token == "offline-wizard-token"


def test_competing_process_only_acquires_after_release(tmp_path: Path) -> None:
    db = tmp_path / "store.db"
    code = """
import sys
from pathlib import Path
from insto.service.watch_lock import WatchLockBusyError, WatchProcessLock
lock = WatchProcessLock(Path(sys.argv[1]))
try:
    lock.acquire()
except WatchLockBusyError:
    sys.exit(23)
"""
    command = [sys.executable, "-c", code, str(db)]
    lock = WatchProcessLock(db)
    lock.acquire()
    try:
        assert subprocess.run(command, timeout=15).returncode == 23
    finally:
        lock.release()
    # Child exits with the lock held. The OS releases it for the parent.
    subprocess.run(command, check=True, timeout=15)
    lock.acquire()
    lock.release()


async def test_usage_initialization_and_budget(tmp_path: Path) -> None:
    ledger = UsageLedger(tmp_path / "usage.db")
    await asyncio.gather(*(ledger.reserve() for _ in range(6)))
    assert (await ledger.configure(6))["used"] == 6
    with pytest.raises(DailyBudgetReached):
        await ledger.reserve()


def test_setup_config_refuses_broad_acl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "win32":
        pytest.skip("NTFS access control")
    import win32security  # type: ignore[import-untyped]

    from insto.config import write_config

    monkeypatch.setenv("INSTO_HOME", str(tmp_path))
    path = write_config({"hikerapi": {"token": "offline-fixture"}})
    sd = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor("D:P(A;;FA;;;WD)", 1)
    win32security.SetNamedSecurityInfo(
        str(path),
        win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION,
        None,
        None,
        sd.GetSecurityDescriptorDacl(),
        None,
    )
    with pytest.raises(BackendError, match="non-private config"):
        load_config()
