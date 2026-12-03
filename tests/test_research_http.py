"""The corpus tools over streamable-HTTP MCP: a real local connection, the bearer token, `search`
and `fetch`, the same refusals and the same trace as the stdio server.

Proposed fixture: pending owner review (the expected tool results are the 0.8 corpus's).
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")

import uvicorn

from isitright.core.mutations import World
from isitright.packs.research import http_server
from isitright.packs.research.documents import COLLECTION
from isitright.packs.research.retrieval import FrozenStats
from isitright.packs.research.serve import build_host

from .research_fixtures import corpus

TOKEN = "test-token-not-secret"


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    stats = FrozenStats.from_documents(corpus().entities(COLLECTION))
    (tmp_path / "world.json").write_text(json.dumps(World(corpus()).to_json()), encoding="utf-8")
    (tmp_path / "stats.json").write_text(json.dumps(stats.to_json()), encoding="utf-8")
    host = build_host(tmp_path / "world.json", tmp_path / "stats.json")
    app = http_server.build_app(host, tmp_path, TOKEN)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not instance.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert instance.started, "the server did not start"
    try:
        yield f"http://127.0.0.1:{port}/mcp", tmp_path
    finally:
        instance.should_exit = True
        thread.join(timeout=10)


async def _session(url: str, token: str, work: Any) -> Any:
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    client = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
    async with (
        client,
        streamable_http_client(url, http_client=client) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        return await work(session)


def run(url: str, work: Any, token: str = TOKEN) -> Any:
    return asyncio.run(asyncio.wait_for(_session(url, token, work), timeout=60))


def test_a_request_without_the_token_is_refused_before_reaching_a_tool(
    server: tuple[str, Path],
) -> None:
    url, run_dir = server
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}):
        request = urllib.request.Request(
            url, data=b"{}", headers={"Content-Type": "application/json", **headers}
        )
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request, timeout=10)
        assert refused.value.code == 401
        assert refused.value.headers["WWW-Authenticate"] == "Bearer"
    assert not (run_dir / "trace.jsonl").exists()


def test_the_tools_are_search_and_fetch_and_serve_the_same_corpus(
    server: tuple[str, Path],
) -> None:
    url, run_dir = server

    async def work(session: Any) -> tuple[list[str], str, str]:
        listed = sorted(t.name for t in (await session.list_tools()).tools)
        found = await session.call_tool("search", {"query": "Halvorsen Bridge completed", "k": 2})
        top = json.loads(found.content[0].text)["results"][0]["id"]
        opened = await session.call_tool("fetch", {"id": top})
        return listed, top, opened.content[0].text

    listed, top, text = run(url, work)
    assert listed == ["fetch", "search"]
    assert top.startswith("bridge-halvorsen") and "Halvorsen" in text
    # the trace is the stdio server's: the host's names (open, not fetch), one event per call
    events = [json.loads(line) for line in (run_dir / "trace.jsonl").read_text().splitlines()]
    assert [e["name"] for e in events] == ["search", "open"]
    assert events[1]["arguments"] == {"id": top} and not events[1]["is_error"]


def test_the_refusals_are_the_hosts(server: tuple[str, Path]) -> None:
    url, run_dir = server

    async def work(session: Any) -> list[tuple[bool, str]]:
        out = []
        for name, args in (
            ("open", {"id": "bridge-halvorsen-1962"}),  # the host's own name is not offered
            ("fetch", {"id": "../../etc/passwd"}),
            ("fetch", {"id": "x", "extra": 1}),
            ("search", {"query": "x", "k": 99}),
        ):
            result = await session.call_tool(name, args)
            out.append((bool(result.is_error), result.content[0].text))
        return out

    refused = run(url, work)
    assert all(error for error, _ in refused), refused
    assert "no document with id" in refused[1][1]
    events = [json.loads(line) for line in (run_dir / "trace.jsonl").read_text().splitlines()]
    # every refused call reached the host and was traced as an error, in the order it was made
    assert [(e["name"], e["arguments"], e["is_error"]) for e in events] == [
        ("open", {"id": "bridge-halvorsen-1962"}, True),
        ("open", {"id": "../../etc/passwd"}, True),
        ("open", {"id": "x", "extra": 1}, True),
        ("search", {"query": "x", "k": 99}, True),
    ]


def test_it_binds_to_loopback_unless_told_otherwise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["--world-file", "w", "--stats-file", "s", "--run-dir", str(tmp_path)]
    assert http_server.main([*args, "--host", "0.0.0.0"]) == 2
    assert "--allow-public-bind" in capsys.readouterr().err
    assert http_server.main([*args, "--token-env", "ISITRIGHT_NO_SUCH_TOKEN"]) == 2
    assert "ISITRIGHT_NO_SUCH_TOKEN is not set" in capsys.readouterr().err


# --- authentication and request handling (hardening review 2.11) --------------------------------


def _post(
    url: str, headers: list[tuple[str, str]], body: bytes = b"{}"
) -> tuple[int, dict[str, str], bytes]:
    """One POST with the headers exactly as given (a header may repeat)."""
    import http.client
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    try:
        connection.putrequest("POST", parts.path, skip_accept_encoding=True)
        for name, value in headers:
            connection.putheader(name, value)
        connection.putheader("Content-Length", str(len(body)))
        connection.endheaders(body)
        response = connection.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        connection.close()


JSON = ("Content-Type", "application/json")
ACCEPT = ("Accept", "application/json, text/event-stream")
CALL = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "search", "arguments": {"query": "Halvorsen Bridge", "k": 2}},
    }
).encode()


@pytest.mark.parametrize(
    "authorization",
    [
        "Bearer ",  # an empty token
        "Bearer",  # no token at all
        "",  # an empty header
        "bearer " + TOKEN,  # the scheme in another case is refused: the check is exact
        "Bearer  " + TOKEN,  # an extra space
        "Bearer " + TOKEN + "x",
        "Bearer " + TOKEN[:-1],
        "Basic " + TOKEN,
        "Token " + TOKEN,
        TOKEN,
        "Bearer Bearer " + TOKEN,
        "Bearer " + "A" * 8_000,  # a very long value
    ],
    ids=lambda value: value if len(value) < 100 else f"{len(value)} characters",
)
def test_a_malformed_or_wrong_authorization_header_reaches_no_tool(
    server: tuple[str, Path], authorization: str
) -> None:
    url, run_dir = server
    status, headers, body = _post(url, [JSON, ACCEPT, ("Authorization", authorization)], CALL)
    assert status == 401, (status, body)
    assert headers["www-authenticate"] == "Bearer"
    assert TOKEN.encode() not in body and TOKEN not in json.dumps(headers)
    assert not (run_dir / "trace.jsonl").exists()


def test_two_authorization_headers_are_refused_whichever_comes_last(
    server: tuple[str, Path],
) -> None:
    url, run_dir = server
    good = ("Authorization", f"Bearer {TOKEN}")
    bad = ("Authorization", "Bearer wrong")
    for order in ([good, bad], [bad, good], [good, good]):
        status, _, _ = _post(url, [JSON, ACCEPT, *order], CALL)
        assert status == 401, order
    assert not (run_dir / "trace.jsonl").exists()


def test_the_token_in_the_url_or_the_body_is_not_a_credential(server: tuple[str, Path]) -> None:
    url, run_dir = server
    status, _, body = _post(f"{url}?token={TOKEN}", [JSON, ACCEPT], CALL)
    assert status == 401 and TOKEN.encode() not in body
    status, _, body = _post(url, [JSON, ACCEPT], CALL.replace(b'"search"', f'"{TOKEN}"'.encode()))
    assert status == 401 and TOKEN.encode() not in body
    assert not (run_dir / "trace.jsonl").exists()


def test_an_empty_token_cannot_start_a_server(tmp_path: Path) -> None:
    """With an empty token the expected header would be ``Bearer `` and a request that sends exactly
    that would be let in."""
    stats = FrozenStats.from_documents(corpus().entities(COLLECTION))
    (tmp_path / "world.json").write_text(json.dumps(World(corpus()).to_json()), encoding="utf-8")
    (tmp_path / "stats.json").write_text(json.dumps(stats.to_json()), encoding="utf-8")
    host = build_host(tmp_path / "world.json", tmp_path / "stats.json")
    for token in ("", "   ", "\t"):
        with pytest.raises(ValueError, match="token"):
            http_server.build_app(host, tmp_path, token)


def test_a_malformed_authenticated_request_is_an_error_and_the_server_keeps_working(
    server: tuple[str, Path],
) -> None:
    url, run_dir = server
    auth = ("Authorization", f"Bearer {TOKEN}")
    bad_bodies = [
        (b"not json", [JSON, ACCEPT, auth]),
        (b"", [JSON, ACCEPT, auth]),
        (b'{"jsonrpc": "2.0"}', [JSON, ACCEPT, auth]),  # no method
        (b'{"jsonrpc": "2.0", "id": 1, "method": "no/such"}', [JSON, ACCEPT, auth]),
        (b"[1, 2, 3]", [JSON, ACCEPT, auth]),
        (CALL, [("Content-Type", "text/plain"), ACCEPT, auth]),  # the wrong content type
        (b"\xff\xfe\x00", [JSON, ACCEPT, auth]),
    ]
    for body, headers in bad_bodies:
        status, _, response = _post(f"{url}/", headers, body)  # "/mcp" itself redirects to "/mcp/"
        # a protocol error is a 4xx or a JSON-RPC error object; neither runs a tool
        assert status < 500 and (status >= 400 or "error" in json.loads(response)), (body, status)
        assert TOKEN.encode() not in response
    # no tool ran for any of them
    trace = run_dir / "trace.jsonl"
    assert not trace.exists() or trace.read_text(encoding="utf-8").strip() == ""

    async def work(session: Any) -> str:
        result = await session.call_tool("search", {"query": "Halvorsen Bridge completed", "k": 1})
        return str(result.content[0].text)

    assert "results" in json.loads(run(url, work))


def test_concurrent_requests_each_get_their_own_answer_and_one_trace_line(
    server: tuple[str, Path],
) -> None:
    url, run_dir = server
    queries = [f"Halvorsen Bridge completed {n}" for n in range(12)]

    async def one(n: int) -> dict[str, Any]:
        async def work(session: Any) -> dict[str, Any]:
            found = await session.call_tool("search", {"query": queries[n], "k": 2})
            top = json.loads(found.content[0].text)["results"][0]["id"]
            opened = await session.call_tool("fetch", {"id": top})
            return {"top": top, "text": opened.content[0].text}

        return dict(await _session(url, TOKEN, work))

    async def refused() -> int:
        def go() -> int:
            request = urllib.request.Request(
                url, data=CALL, headers={"Content-Type": "application/json", "Accept": ACCEPT[1]}
            )
            try:
                urllib.request.urlopen(request, timeout=10)
            except urllib.error.HTTPError as error:
                return int(error.code)
            return 200

        return await asyncio.to_thread(go)

    async def everything() -> tuple[list[dict[str, Any]], list[int]]:
        results = await asyncio.gather(
            *[one(n) for n in range(12)], *[refused() for _ in range(12)]
        )
        return list(results[:12]), list(results[12:])

    got, codes = asyncio.run(asyncio.wait_for(everything(), timeout=120))
    assert codes == [401] * 12
    for row in got:
        assert row["top"].startswith("bridge-halvorsen") and "Halvorsen" in row["text"]
    lines = (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]  # every line is a whole record
    assert sorted(e["name"] for e in events) == ["open"] * 12 + ["search"] * 12
    assert {e["arguments"]["query"] for e in events if e["name"] == "search"} == set(queries)
    assert not any(e["is_error"] for e in events)


def test_the_token_is_in_no_trace_log_or_error_message(
    server: tuple[str, Path],
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    url, run_dir = server

    async def work(session: Any) -> list[str]:
        out = []
        for name, args in (
            ("search", {"query": "Halvorsen Bridge", "k": 2}),
            ("fetch", {"id": "../../etc/passwd"}),
            ("fetch", {"id": "x", "extra": 1}),
            ("no_such_tool", {}),
        ):
            try:
                result = await session.call_tool(name, args)
                out.append(result.content[0].text)
            except Exception as error:  # a protocol-level error is also a message to check
                out.append(str(error))
        return out

    messages = run(url, work)
    _post(url, [JSON, ACCEPT, ("Authorization", "Bearer wrong")], CALL)
    assert not any(TOKEN in message for message in messages)
    assert TOKEN not in (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    assert TOKEN not in caplog.text
    captured = capfd.readouterr()
    assert TOKEN not in captured.out and TOKEN not in captured.err


def test_the_token_is_printed_once_when_generated_and_never_when_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stats = FrozenStats.from_documents(corpus().entities(COLLECTION))
    (tmp_path / "world.json").write_text(json.dumps(World(corpus()).to_json()), encoding="utf-8")
    (tmp_path / "stats.json").write_text(json.dumps(stats.to_json()), encoding="utf-8")
    args = [
        "--world-file",
        str(tmp_path / "world.json"),
        "--stats-file",
        str(tmp_path / "stats.json"),
        "--run-dir",
        str(tmp_path / "run"),
    ]
    served: list[str] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: served.append("run"))
    monkeypatch.setenv("ISITRIGHT_TEST_TOKEN", TOKEN)
    assert http_server.main([*args, "--token-env", "ISITRIGHT_TEST_TOKEN"]) == 0
    given = capsys.readouterr()
    assert TOKEN not in given.err and TOKEN not in given.out and "bearer token" not in given.err
    assert http_server.main(args) == 0
    generated = capsys.readouterr()
    token = generated.err.split("bearer token: ")[1].split()[0]
    assert len(token) >= 32 and generated.err.count(token) == 1
    assert served == ["run", "run"]


def test_a_blank_token_in_the_environment_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["--world-file", "w", "--stats-file", "s", "--run-dir", str(tmp_path)]
    monkeypatch.setenv("ISITRIGHT_TEST_TOKEN", "   ")
    assert http_server.main([*args, "--token-env", "ISITRIGHT_TEST_TOKEN"]) == 2
    assert "ISITRIGHT_TEST_TOKEN is not set or empty" in capsys.readouterr().err
    monkeypatch.setenv("ISITRIGHT_TEST_TOKEN", "")
    assert http_server.main([*args, "--token-env", "ISITRIGHT_TEST_TOKEN"]) == 2


# --- scope types and header-name case (defense in depth) -----------------------------------------


def _direct_app(tmp_path: Path) -> Any:
    stats = FrozenStats.from_documents(corpus().entities(COLLECTION))
    (tmp_path / "world.json").write_text(json.dumps(World(corpus()).to_json()), encoding="utf-8")
    (tmp_path / "stats.json").write_text(json.dumps(stats.to_json()), encoding="utf-8")
    host = build_host(tmp_path / "world.json", tmp_path / "stats.json")
    return http_server.build_app(host, tmp_path, TOKEN)


def _run_scope(app: Any, scope: dict[str, Any]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def test_a_websocket_scope_is_closed_without_reaching_the_inner_app(tmp_path: Path) -> None:
    app = _direct_app(tmp_path)
    for headers in ([], [(b"authorization", f"Bearer {TOKEN}".encode())]):
        sent = _run_scope(app, {"type": "websocket", "path": "/mcp/", "headers": headers})
        assert sent and sent[0]["type"] == "websocket.close", headers
        assert not (tmp_path / "trace.jsonl").exists()


def test_an_unknown_scope_type_is_refused(tmp_path: Path) -> None:
    app = _direct_app(tmp_path)
    with pytest.raises(ValueError, match="scope"):
        _run_scope(app, {"type": "something-new", "headers": []})


def test_the_authorization_header_name_is_matched_whatever_its_case(tmp_path: Path) -> None:
    app = _direct_app(tmp_path)
    good = f"Bearer {TOKEN}".encode()
    bad = b"Bearer wrong"
    for headers in (
        [(b"Authorization", good), (b"authorization", bad)],
        [(b"AUTHORIZATION", bad), (b"authorization", good)],
        [(b"Authorization", good), (b"AUTHORIZATION", good)],
        [(b"Authorization", bad)],
    ):
        scope = {"type": "http", "method": "POST", "path": "/mcp/", "headers": headers}
        sent = _run_scope(app, scope)
        assert sent[0]["status"] == 401, headers
