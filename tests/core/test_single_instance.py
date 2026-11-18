import os
from pathlib import Path
import socket
import subprocess
import sys

from app.core.platform.single_instance import SingleInstance


def test_second_launch_activates_even_with_control_port_occupied(tmp_path):
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        first = SingleInstance(tmp_path, tmp_path / "locks")
        second = SingleInstance(tmp_path, tmp_path / "locks")
        assert first.acquire()
        try:
            assert not second.acquire()
            assert second.notify()
            assert first.activation.wait(1)
        finally:
            first.close()
        assert second.acquire()
        second.close()


def test_crashed_owner_releases_lock(tmp_path):
    source = (
        "import os, sys; from pathlib import Path; "
        "from app.core.platform.single_instance import SingleInstance; "
        "x=SingleInstance(Path(sys.argv[1]),Path(sys.argv[1])/'locks'); "
        "assert x.acquire(); os._exit(19)"
    )
    result = subprocess.run([sys.executable, "-c", source, str(tmp_path)],
                            cwd=Path(__file__).resolve().parents[2],
                            env=dict(os.environ), timeout=10)
    assert result.returncode == 19
    recovered = SingleInstance(tmp_path, tmp_path / "locks")
    assert recovered.acquire()
    recovered.close()
