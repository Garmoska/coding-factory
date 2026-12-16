"""Idempotent cancellation signalling and child-process termination."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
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
            terminate_process_tree(process, self._terminate_timeout)

    def unregister_process(self, process: subprocess.Popen[str]) -> None:
        with self._lock:
            try:
                self._processes.remove(process)
            except ValueError:
                pass

    def request_cancel(self) -> bool:
        """Request cancellation. Returns False if it was already requested."""
        newly_requested = not self._event.is_set()
        self._event.set()
        with self._lock:
            processes = list(self._processes)
        for process in processes:
            terminate_process_tree(process, self._terminate_timeout)
        return newly_requested


def terminate_process_tree(
    process: subprocess.Popen[object],
    timeout_seconds: float,
) -> None:
    """Terminate a process group and reap its leader within a bounded wait."""
    process_id = getattr(process, "pid", None)
    grouped = os.name == "posix" and process_id is not None
    try:
        if grouped:
            os.killpg(process_id, signal.SIGTERM)
        elif process.poll() is None:
            sender = getattr(process, "send_signal", None)
            if sender is not None and sys.platform == "win32":
                sender(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
            else:
                process.terminate()
    except OSError:
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        pass

    if grouped:
        try:
            os.killpg(process_id, signal.SIGKILL)
        except OSError:
            pass
    elif sys.platform == "win32":
        if process_id is not None:
            system_root = os.environ.get("SystemRoot", r"C:\Windows")
            taskkill = os.path.join(system_root, "System32", "taskkill.exe")
            try:
                subprocess.run(
                    [taskkill, "/PID", str(process_id), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=max(timeout_seconds, 0.1),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
    elif process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        pass
