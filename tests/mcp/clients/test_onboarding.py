"""按接入指南演练：CLI 预登录、首次连接、停服更换令牌、恢复 CLI。"""

import asyncio
import json
import socket
import sys
from pathlib import Path
from unittest.mock import Mock

import httpx2
from rich.prompt import Prompt

from kmdr.kmoe.client import KmoeClient
from kmdr.main import entry_point
from tests.mcp.support import call, connect, running


def test_login_first_contact_rotation_and_cli(service_args, download_site, monkeypatch, capsys):
    args, listener = service_args
    config = download_site.config
    config.unlink()
    books = Path(args.dest) / "books"
    books.mkdir()
    args.dest = str(books)
    prompt = Mock(return_value="fictional-passphrase")
    monkeypatch.setattr(Prompt, "ask", prompt)

    async def login(self, username, password):
        assert username == "alpha" and password == prompt.return_value
        return {"sid": "alpha"}

    monkeypatch.setattr(KmoeClient, "login", login)

    def cli(*arguments):
        with monkeypatch.context() as patch:
            patch.setattr(sys, "argv", ["kmdr", *arguments])
            patch.setattr(sys.stdin, "isatty", lambda: True)
            patch.setattr(sys.stdout, "isatty", lambda: True)
            try:
                entry_point()
            except SystemExit as exc:
                assert exc.code == 0
        output = capsys.readouterr()
        assert prompt.return_value not in output.out + output.err
        return output.out

    assert "--dest" in cli("mcp", "serve", "--help") and not config.exists()
    cli("login", "-u", "alpha")
    assert prompt.call_count == 1 and prompt.call_args.kwargs["password"]
    cli("status")
    cli("config", "-l")
    assert "mcp" not in json.loads(config.read_bytes())

    async def exercise(sock, previous=None):
        async with running(args, sock) as url:
            token = json.loads(config.read_bytes())["mcp"]["access_token"]
            output = capsys.readouterr()
            assert token not in output.out + output.err
            if previous is None:
                assert "kmdr mcp token show" in output.err
            else:
                assert previous != token
                async with httpx2.AsyncClient(trust_env=False) as http:
                    response = await http.post(url, headers={"Authorization": "Bearer " + previous})
                    assert response.status_code == 401
            async with connect(url, token=token) as client:
                assert len((await client.list_tools()).tools) == 8
                assert (await call(client, "get_quota", {}))["data"]["available_mb"] == 200
            return token

    with monkeypatch.context() as patch:
        patch.setattr(sys.stdin, "isatty", lambda: False)
        first = asyncio.run(asyncio.wait_for(exercise(listener), 12))
    assert first in cli("mcp", "token", "show")
    notice = cli("mcp", "token", "reset")
    second = json.loads(config.read_bytes())["mcp"]["access_token"]
    assert first not in notice and second not in notice and second in cli("mcp", "token", "show")
    with socket.socket() as fresh:
        fresh.bind((args.host, 0))
        args.port = fresh.getsockname()[1]
        assert asyncio.run(asyncio.wait_for(exercise(fresh, first), 12)) == second
    output = cli("config", "-l")
    assert second not in output and first not in output and prompt.call_count == 1
