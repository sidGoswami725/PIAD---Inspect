"""One long-lived thread per process that executes every GPU inference call.

Why: PyTorch / CUDA keep per-thread state (library handles, workspaces) that is not released when a thread exits.
Inference called from short-lived threads - per-session acquisition workers, or web-server worker threads that expire
when idle - therefore grew the process memory by about 0.6 MiB per new thread (measured, Phase 6.3; one persistent
thread: no growth). Callers hand their call to this thread and wait for the result. Calls were already serialised
(one GPU model instance per process), so throughput and results are unchanged; ``wait_ms`` reports the time a call
waited for the GPU thread.
"""
from __future__ import annotations

import concurrent.futures as cf
import queue
import threading
import time


class GpuThread:
    def __init__(self, name: str = "gpu-inference"):
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._loop, name=name, daemon=True)
        self._thread.start()
        self.calls = 0

    @property
    def ident(self) -> int | None:
        return self._thread.ident

    def run_timed(self, fn, *args, **kwargs):
        """(result, wait_ms). Exceptions raised by ``fn`` propagate to the caller. Re-entrant: a call made from the
        GPU thread itself runs directly."""
        if threading.current_thread() is self._thread:
            return fn(*args, **kwargs), 0.0
        fut: cf.Future = cf.Future()
        self._q.put((fut, fn, args, kwargs, time.perf_counter()))
        return fut.result()

    def run(self, fn, *args, **kwargs):
        return self.run_timed(fn, *args, **kwargs)[0]

    def _loop(self) -> None:
        while True:
            job = self._q.get()
            if job is None:
                return
            fut, fn, args, kwargs, t_submit = job
            if not fut.set_running_or_notify_cancel():
                continue
            wait = (time.perf_counter() - t_submit) * 1e3
            self.calls += 1
            try:
                fut.set_result((fn(*args, **kwargs), wait))
            except BaseException as e:  # noqa: BLE001 - delivered to the caller
                fut.set_exception(e)


_shared: GpuThread | None = None
_shared_lock = threading.Lock()


def gpu_thread() -> GpuThread:
    """The process-wide GPU thread (created on first use)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = GpuThread()
        return _shared
