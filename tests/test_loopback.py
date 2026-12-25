"""Waiting for the browser: only Google's answer to this sign-in ends the wait."""

from __future__ import annotations

import http.client
import signal
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

from google_health_mcp.loopback import HOST, Listener

ANSWER = "state=the-state&code=the-code"


def get(port: int, path: str) -> tuple[int, str]:
    """What a browser that opens this address gets to see."""
    browser = http.client.HTTPConnection(HOST, port, timeout=10)
    try:
        browser.request("GET", path)
        answer = browser.getresponse()
        return answer.status, answer.read().decode()
    finally:
        browser.close()


@pytest.fixture
def listener() -> Iterator[Listener]:
    with Listener(0) as listening:
        yield listening


@pytest.fixture
def waiting(listener: Listener) -> Iterator[Future[str | None]]:
    """The result of a wait that is going on in another thread."""
    with ThreadPoolExecutor() as threads:
        yield threads.submit(listener.wait, "the-state", 20)


def test_the_answer_ends_the_wait(listener: Listener, waiting: Future[str | None]) -> None:
    status, text = get(listener.port, f"/?{ANSWER}")
    assert status == 200
    assert "Go back to the terminal" in text
    assert waiting.result(10) == ANSWER


def test_a_refusal_is_an_answer_too(listener: Listener, waiting: Future[str | None]) -> None:
    get(listener.port, "/?error=access_denied&state=the-state")
    assert waiting.result(10) == "error=access_denied&state=the-state"


def close_at_once(port: int) -> None:
    socket.create_connection((HOST, port)).close()


def send_nonsense(port: int) -> None:
    with socket.create_connection((HOST, port)) as connection:
        connection.sendall(b"\x16\x03\x01 this is not HTTP\r\n\r\n")


@pytest.mark.parametrize(
    "stray",
    [
        close_at_once,
        send_nonsense,
        lambda port: get(port, "/favicon.ico"),
        lambda port: get(port, "/"),
        lambda port: get(port, "/?state=the-state"),
        lambda port: get(port, "/?state=of-another-sign-in&code=the-code"),
        lambda port: get(port, "/?state=the-state&state=other&code=the-code"),
        lambda port: get(port, "/?code=the-code"),
    ],
    ids=["closed", "nonsense", "icon", "no arguments", "no code", "wrong state", "two states", "no state"],
)
def test_other_connections_do_not_end_the_wait(
    listener: Listener, waiting: Future[str | None], stray: Callable[[int], object]
) -> None:
    stray(listener.port)
    assert not waiting.done()
    get(listener.port, f"/?{ANSWER}")
    assert waiting.result(10) == ANSWER


def test_a_silent_connection_does_not_block_the_answer(
    listener: Listener, waiting: Future[str | None]
) -> None:
    """Browsers open connections ahead of time."""
    with socket.create_connection((HOST, listener.port)):
        time.sleep(0.1)  # so that this one is served first
        assert get(listener.port, f"/?{ANSWER}")[0] == 200
    assert waiting.result(10) == ANSWER


def test_the_wait_has_an_end(listener: Listener) -> None:
    assert listener.wait("the-state", 0.1) is None


@pytest.fixture
def ctrl_c() -> Iterator[None]:
    """Switches Ctrl+C on: it is off when a Linux shell runs the tests in the background."""
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, before)


@pytest.mark.usefixtures("ctrl_c")
def test_ctrl_c_ends_the_wait(listener: Listener) -> None:
    """Windows does not interrupt a wait for the network. Here another thread gets the signal instead."""
    timer = threading.Timer(0.2, signal.raise_signal, [signal.SIGINT])
    timer.start()
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        listener.wait("the-state", 20)
    assert time.monotonic() - started < 5
    timer.join()


def test_the_code_is_not_printed(
    listener: Listener, waiting: Future[str | None], capsys: pytest.CaptureFixture[str]
) -> None:
    send_nonsense(listener.port)
    get(listener.port, f"/?{ANSWER}")
    waiting.result(10)
    captured = capsys.readouterr()
    assert captured.out + captured.err == ""


def test_the_port_belongs_to_one_sign_in_and_is_free_afterwards() -> None:
    with Listener(0) as first:
        port = first.port
        with pytest.raises(OSError, match=r".+"):
            Listener(port)
    with Listener(port) as second:
        assert second.port == port


def test_a_second_sign_in_can_follow_at_once() -> None:
    """For example after a box was not ticked. Systems hold a port for a while after a connection."""
    with Listener(0) as first, ThreadPoolExecutor() as threads:
        port = first.port
        waiting = threads.submit(first.wait, "the-state", 20)
        get(port, f"/?{ANSWER}")
        assert waiting.result(10) == ANSWER
    with Listener(port) as second:
        assert second.port == port


def test_only_this_machine_can_connect(listener: Listener) -> None:
    assert listener.socket.getsockname()[0] == "127.0.0.1"
