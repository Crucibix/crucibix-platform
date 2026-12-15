"""Query strings carry names, emails and phone numbers, so none may reach a service's logs.

The first tests start a real server with the command of the Dockerfile template, the one every
service's image runs: uvicorn sets up its own loggers, which a test inside this process would miss.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from crucibix_platform.observability.query_strings import URL_LOGGERS, QueryStringFilter, drop_query_strings

ROOT = Path(__file__).parents[1]
EMAIL = "jane.o'brien@example.com"
PERSON = {"email": EMAIL, "name": "Jane Brien", "phone": "+447700900123"}
#: What would name the person, however the URL was encoded.
TRACES = ("jane", "brien", "example.com", "7700900123")

SERVICE = '''
import os

import httpx
from fastapi import APIRouter

from crucibix_platform import PlatformSettings, create_app

router = APIRouter()
SELF = f"http://127.0.0.1:{os.environ['PORT']}/v1"


@router.get("/contacts")
def contacts(email: str) -> dict[str, int]:
    return {"total": 0}


@router.get("/calls-another-service")
def calls(email: str, name: str, phone: str) -> dict[str, int]:
    params = {"email": email, "name": name, "phone": phone}
    return {"status": httpx.get(f"{SELF}/contacts", params=params).status_code}


@router.get("/fails-on-another-service")
def fails(email: str, name: str, phone: str) -> None:
    params = {"email": email, "name": name, "phone": phone}
    httpx.get(f"{SELF}/no-such-page", params=params).raise_for_status()


app = create_app(PlatformSettings(service_name="probe"), routers=[router])
'''


def _dockerfile_command() -> list[str]:
    cmd = re.search(r"^CMD (\[.*\])$", (ROOT / "templates/Dockerfile").read_text(), re.MULTILINE)
    assert cmd
    command: list[str] = json.loads(cmd.group(1))
    assert command[:4] == ["python", "-m", "uvicorn", "app.main:app"]
    return command


def _free_port() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


@pytest.fixture(scope="module")
def log(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Everything a service writes while it answers three requests that name a person."""
    home = tmp_path_factory.mktemp("service")
    (home / "app").mkdir()
    (home / "app/main.py").write_text(textwrap.dedent(SERVICE))
    port = _free_port()
    swaps = {"python": sys.executable, "0.0.0.0": "127.0.0.1", "8000": port}
    command = [swaps.get(part, part) for part in _dockerfile_command()]
    written = home / "log"
    env = {**os.environ, "PORT": port, "PYTHONPATH": f"{ROOT / 'src'}:{home}"}
    with written.open("w") as out:
        server = subprocess.Popen(command, cwd=home, env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
            for _ in range(100):
                try:
                    client.get("/healthz")
                    break
                except httpx.ConnectError:
                    assert server.poll() is None, written.read_text()
                    time.sleep(0.1)
            assert client.get("/v1/contacts", params=PERSON).status_code == 200
            assert client.get("/v1/calls-another-service", params=PERSON).json() == {"status": 200}
            assert client.get("/v1/fails-on-another-service", params=PERSON).status_code == 500
    finally:
        server.terminate()
        server.wait(timeout=10)
    yield written.read_text()


def test_no_line_names_the_person(log: str) -> None:
    naming = [line for line in log.splitlines() if any(trace in line.lower() for trace in TRACES)]
    assert naming == []


def test_the_access_line_keeps_method_path_and_status(log: str) -> None:
    assert re.search(r'INFO: +127\.0\.0\.1:\d+ - "GET /v1/contacts HTTP/1\.1" 200 OK', log)
    assert re.search(r'"GET /v1/fails-on-another-service HTTP/1\.1" 500 Internal Server Error', log)


def test_the_outgoing_call_line_keeps_method_url_and_status(log: str) -> None:
    assert re.search(r'HTTP Request: GET http://127\.0\.0\.1:\d+/v1/contacts "HTTP/1\.1 200 OK"', log)


def test_the_traceback_keeps_everything_but_the_query(log: str) -> None:
    assert "Exception in ASGI application" in log
    error = r"HTTPStatusError: Client error '404 Not Found' for url 'http://\S+/v1/no-such-page'\n"
    assert re.search(error, log)


def test_the_structured_request_line_keeps_path_status_and_timing(log: str) -> None:
    lines = [json.loads(line) for line in log.splitlines() if line.startswith("{")]
    [line] = [x for x in lines if x.get("path") == "/v1/calls-another-service"]
    assert (line["method"], line["status"]) == ("GET", 200)
    assert line["duration_ms"] > 0


# ── the filter by itself ─────────────────────────────────────────────────────


def _record(name: str, msg: str, *args: object) -> logging.LogRecord:
    return logging.LogRecord(name, logging.INFO, __file__, 1, msg, args, None)


def test_a_websocket_url_loses_its_query() -> None:
    record = _record("uvicorn.error", '%s - "WebSocket %s" [accepted]', "127.0.0.1:1", "/v1/live?email=jane")
    assert QueryStringFilter().filter(record)
    assert record.getMessage() == '127.0.0.1:1 - "WebSocket /v1/live" [accepted]'


def test_a_record_without_a_query_is_left_as_it_is() -> None:
    url = httpx.URL("http://crm-api:8000/v1/contacts")
    record = _record("httpx", 'HTTP Request: %s %s "%s %d %s"', "GET", url, "HTTP/1.1", 200, "OK")
    assert QueryStringFilter().filter(record)
    assert record.args == ("GET", url, "HTTP/1.1", 200, "OK")
    assert QueryStringFilter().filter(_record("uvicorn.error", "Application startup complete."))


def test_adding_the_filter_twice_adds_it_once() -> None:
    drop_query_strings()
    drop_query_strings()
    for name in URL_LOGGERS:
        assert sum(isinstance(f, QueryStringFilter) for f in logging.getLogger(name).filters) == 1
