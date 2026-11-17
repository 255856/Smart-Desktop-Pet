import sys
import threading
import time

from app.infra.mcp import voice_server as vs
from app.modules.voice.job_control import request_cancel


def test_cancel_running_process_has_no_published_audio(tmp_path):
    cfg = {"output_dir": str(tmp_path)}
    entered = threading.Event()

    def worker():
        entered.set()
        vs._run_proc([sys.executable, "-c", "import time; time.sleep(30)"], timeout=40)
        out = tmp_path / "cancel_test.wav"
        out.write_bytes(b"audio")
        return True, {"path": str(out)}

    job_id = vs._start_job(cfg, "speak", "mcp_voice_speak", worker, job_id="cancel_test")
    assert entered.wait(3)
    request_cancel(vs.voice_job_path(job_id, cfg))
    job = vs.wait_voice_job(job_id, cfg, timeout=5)
    assert job["state"] == "cancelled"
    assert not job["path"]
    assert not (tmp_path / "cancel_test.wav").exists()


def test_cancel_queued_job_does_not_run(tmp_path):
    cfg = {"output_dir": str(tmp_path)}
    lock = vs._job_lock("sing")
    lock.acquire()
    ran = threading.Event()
    try:
        job_id = vs._start_job(cfg, "sing", "mcp_voice_sing", lambda: ran.set())
        request_cancel(vs.voice_job_path(job_id, cfg))
        time.sleep(0.1)
    finally:
        lock.release()
    job = vs.wait_voice_job(job_id, cfg, timeout=4)
    assert job["state"] == "cancelled"
    assert not ran.is_set()
