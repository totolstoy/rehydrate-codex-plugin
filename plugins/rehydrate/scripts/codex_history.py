"""Bounded local Codex App Server v2 reads. No turn start, resume or experimental APIs."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Iterator


class NativeUnavailable(Exception):
    """Safe reason code only. Never pass through server output or stderr."""


MAX_FRAME = 2 * 1024 * 1024
MAX_REQUESTS = 48
TIMEOUT = 5.0


def local_cli() -> str:
    path = os.environ.get("CODEX_APP_RUNTIME_CLI_PATH") or shutil.which("codex")
    if not path or not Path(path).is_absolute():
        raise NativeUnavailable("cli_unavailable")
    binary = Path(path).resolve()
    if (not binary.is_file() or not os.access(binary, os.X_OK)
            or binary.parent == Path.cwd().resolve() or binary.suffix.lower() in {".bat", ".cmd"}):
        raise NativeUnavailable("cli_unavailable")
    return str(binary)


class LocalServer:
    """Use a private stdio connection for a single lookup, bounded even on a stuck host."""

    def __init__(self, home: Path):
        self.deadline = time.monotonic() + TIMEOUT
        self.serial = 0
        self.inbox: queue.Queue[bytes | None] = queue.Queue(maxsize=8)
        self.proc = subprocess.Popen(
            [local_cli(), "app-server", "--listen", "stdio://", "-c", "features.plugins=false",
             "-c", "features.apps=false", "-c", "analytics.enabled=false"],
            cwd=home, env={**os.environ, "CODEX_HOME": str(home)},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self.pump = threading.Thread(target=self._read, daemon=True)
        self.pump.start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        try:
            while True:
                frame = self.proc.stdout.readline(MAX_FRAME + 1)
                if not frame or len(frame) > MAX_FRAME:
                    self.inbox.put_nowait(None)
                    return
                self.inbox.put_nowait(frame)
        except (queue.Full, OSError, ValueError):
            return

    def close(self) -> None:
        assert self.proc.stdin and self.proc.stdout
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=1)
        self.pump.join(timeout=0.5)
        self.proc.stdout.close()

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.proc.stdin.flush()

    def request(self, method: str, **params: Any) -> dict[str, Any]:
        self.serial += 1
        if self.serial > MAX_REQUESTS:
            raise NativeUnavailable("page_budget")
        self.send({"id": self.serial, "method": method, "params": params})
        while True:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise NativeUnavailable("timeout")
            try:
                frame = self.inbox.get(timeout=remaining)
            except queue.Empty:
                raise NativeUnavailable("timeout") from None
            if frame is None:
                raise NativeUnavailable("closed_or_oversize")
            reply = json.loads(frame)
            if not isinstance(reply, dict):
                raise NativeUnavailable("invalid_reply")
            if "id" not in reply:  # notifications are outside this read
                continue
            if reply["id"] != self.serial or "error" in reply or not isinstance(reply.get("result"), dict):
                raise NativeUnavailable("unsupported_or_rejected")
            return reply["result"]

    def pages(self, method: str, **params: Any) -> Iterator[dict[str, Any]]:
        seen: set[str] = set()
        while True:
            result = self.request(method, **params)
            data = result.get("data")
            if not isinstance(data, list) or len(data) > params["limit"]:
                raise NativeUnavailable("invalid_page")
            for entry in data:
                if not isinstance(entry, dict):
                    raise NativeUnavailable("invalid_entry")
                yield entry
            cursor = result.get("nextCursor")
            if cursor is None:
                return
            if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in seen:
                raise NativeUnavailable("invalid_cursor")
            seen.add(cursor)
            params["cursor"] = cursor


def read_turn(home: Path, thread: str, turn: str, boundary_count: int) -> list[dict[str, Any]]:
    """Return a selected turn, stopping at the requested marker for prior-only recovery.

    Only turn metadata is requested across the thread. In a split turn the first
    page beyond the marker belongs to the current window, so stop at the marker
    itself. A large or unverifiable turn falls back to the local reader.
    """
    server = LocalServer(home)
    try:
        server.request("initialize", clientInfo={"name": "rehydrate", "version": "0.5.1"},
                       capabilities={"experimentalApi": False})
        server.send({"method": "initialized", "params": {}})
        turns = server.pages("thread/turns/list", threadId=thread, itemsView="notLoaded",
                             sortDirection="desc", limit=64)
        if not any(t.get("id") == turn for t in turns):
            raise NativeUnavailable("turn_unavailable")
        entries = server.pages("thread/items/list", threadId=thread, turnId=turn,
                               sortDirection="asc", limit=1 if boundary_count else 32)
        items: list[dict[str, Any]] = []
        for entry in entries:
            item = entry.get("item")
            if entry.get("turnId") != turn or not isinstance(item, dict):
                raise NativeUnavailable("turn_mismatch")
            if item.get("type") == "contextCompaction" and boundary_count:
                boundary_count -= 1
                if not boundary_count:
                    return items
            if item.get("type") in ("userMessage", "agentMessage", "commandExecution", "fileChange"):
                items.append(item)
        if boundary_count:
            raise NativeUnavailable("boundary_unavailable")
        return items
    finally:
        server.close()
