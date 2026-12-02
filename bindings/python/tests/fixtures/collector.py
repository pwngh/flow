"""A stand-in for the recorder: accepts the socket protocol and keeps every
message it receives, in order."""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
from pathlib import Path

from flowd.session import wire


def short_socket_dir() -> Path:
    # A Unix socket path must stay under about 100 bytes, which pytest's
    # tmp_path can pass on macOS.
    return Path(tempfile.mkdtemp(prefix="flow-"))


class Collector:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.messages: list[tuple[dict, bytes]] = []
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self._loop)

        async def handle(reader, writer):
            try:
                while (m := await wire.read_message(reader)) is not None:
                    self.messages.append(m)
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            writer.close()

        async def main():
            self._server = await asyncio.start_unix_server(handle, str(self.path))
            self._ready.set()
            await self._server.serve_forever()

        try:
            self._loop.run_until_complete(main())
        except asyncio.CancelledError:
            pass

    def __enter__(self):
        self._thread.start()
        self._ready.wait(10)
        return self

    def __exit__(self, *exc):
        self._loop.call_soon_threadsafe(self._server.close)
        for task in asyncio.all_tasks(self._loop):
            self._loop.call_soon_threadsafe(task.cancel)
        self._thread.join(10)
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass

    def of(self, kind: str) -> list[tuple[dict, bytes]]:
        return [m for m in self.messages if m[0]["type"] == kind]

    def wait_for(self, predicate, timeout=10.0):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out; got {[h for h, _ in self.messages]}")
            time.sleep(0.01)
