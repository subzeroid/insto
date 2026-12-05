"""Exercise /resolve with a saved curl session and the installed SDK."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import AsyncMock, Mock

import pytest

from insto.cli import main


def test_resolve_uses_saved_curl_transport(tmp_path, monkeypatch, capsys):
    sdk = pytest.importorskip("aiograpi")
    monkeypatch.setenv("INSTO_HOME", str(tmp_path))
    monkeypatch.setenv("INSTO_BACKEND", "aiograpi")
    monkeypatch.setenv("AIOGRAPI_USERNAME", "fixture")
    monkeypatch.setenv("AIOGRAPI_PASSWORD", "fixture")
    monkeypatch.delenv("HIKERAPI_PROXY", raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    (tmp_path / "aiograpi.session.json").write_text(json.dumps({"public_transport": "curl"}))
    close_session = Mock()

    async def accept_test_session(client):
        assert client.public_transport == "curl"
        session = client.public._client
        close_session.side_effect = session.close
        monkeypatch.setattr(session, "close", close_session)

    monkeypatch.setattr(sdk.Client, "account_info", accept_test_session)
    login = AsyncMock(side_effect=AssertionError("unexpected login"))
    monkeypatch.setattr(sdk.Client, "login", login)
    calls = []

    class Redirect(BaseHTTPRequestHandler):
        def do_HEAD(self):
            calls.append((self.command, self.path))
            self.send_response(302)
            self.send_header("Location", canonical)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as server:
        canonical = f"http://127.0.0.1:{server.server_port}/p/fixture/"
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            rc = main(["-c", "resolve", f"http://127.0.0.1:{server.server_port}/share/fixture"])
        finally:
            server.shutdown()
            thread.join()
    assert rc == 0
    assert canonical in capsys.readouterr().out
    assert calls == [("HEAD", "/share/fixture")]
    login.assert_not_awaited()
    close_session.assert_called_once_with()
