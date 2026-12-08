"""Idempotent cancellation signalling and child-process termination."""

from __future__ import annotations

import subprocess
import threading


class CancellationController:
    """Signal cancellation and terminate registered child processes.

    Phase 3 registers the Git clone process. Later phases register agent
    subprocesses through the same interface. Cancellation never touches
    processes that were not explicitly registered.
    """

    def __init__(self, *, terminate_timeout_seconds: float = 5.0) -> None:
        self._event = threading.Event()
        self._processes: list[subprocess.Popen[str]] = []
        self._lock = threading.Lock()
        self._terminate_timeout = terminate_timeout_seconds

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def register_process(self, process: subprocess.Popen[str]) -> None:
        with self._lock:
            already_cancelled = self._event.is_set()
            if not already_cancelled:
                self._processes.append(process)
        if already_cancelled:
            self._terminate(process)

    def request_cancel(self) -> bool:
        """Request cancellation. Returns False if it was already requested."""
        newly_requested = not self._event.is_set()
        self._event.set()
        with self._lock:
            processes = list(self._processes)
        for process in processes:
            self._terminate(process)
        return newly_requested

    def _terminate(self, process: subprocess.Popen[str]) -> None:
        if process.poll() is not None:
            return
        try:
            process.terminate()
        except OSError:
            return
        try:
            process.wait(timeout=self._terminate_timeout)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            process.kill()
        except OSError:
            return
        try:
            process.wait(timeout=self._terminate_timeout)
        except subprocess.TimeoutExpired:
            pass
