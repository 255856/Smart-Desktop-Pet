"""OS-held project lock and authenticated loopback activation channel."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time


class SingleInstance:
    def __init__(self, root: Path, directory: Path | None = None):
        key = hashlib.sha256(os.path.normcase(str(root.resolve())).encode()).hexdigest()[:24]
        self.directory = directory or Path(tempfile.gettempdir()) / "desktop-pet-instance"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / key
        self._file = None
        self._socket = None
        self._stop = threading.Event()
        self.activation = threading.Event()

    def acquire(self) -> bool:
        handle = self.path.with_suffix(".lock").open("a+b")
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._file = handle
        try:
            self._socket = socket.socket()
            self._socket.bind(("127.0.0.1", 0))
            self._socket.listen(4)
            self._socket.settimeout(0.2)
            self._token = secrets.token_hex(32)
            metadata = {"port": self._socket.getsockname()[1], "token": self._token}
            target = self.path.with_suffix(".json")
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(metadata), encoding="utf-8")
            os.replace(temporary, target)
            self._thread = threading.Thread(target=self._listen, daemon=True)
            self._thread.start()
        except BaseException:
            self.close()
            raise
        return True

    def notify(self, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data = json.loads(self.path.with_suffix(".json").read_text(encoding="utf-8"))
                with socket.create_connection(("127.0.0.1", int(data["port"])), timeout=0.2) as conn:
                    conn.sendall((data["token"] + "\n").encode("ascii"))
                    return conn.recv(2) == b"OK"
            except (OSError, ValueError, KeyError):
                time.sleep(0.05)
        return False

    def _listen(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._socket.accept()
                with conn:
                    conn.settimeout(0.2)
                    if conn.recv(128).strip() == self._token.encode("ascii"):
                        self.activation.set()
                        conn.sendall(b"OK")
            except OSError:
                continue

    def close(self):
        self._stop.set()
        if self._socket:
            self._socket.close()
        if getattr(self, "_thread", None):
            self._thread.join(timeout=0.5)
        if self._file:
            self._file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            self._file.close()
            self._file = None
