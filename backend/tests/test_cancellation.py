"""Cancellation signalling and child-process termination interface tests."""

from __future__ import annotations

import subprocess

from code_factory.execution.cancellation import CancellationController


class FakeProcess:
    def __init__(self, *, running: bool = True, ignore_terminate: bool = False) -> None:
        self.running = running
        self.ignore_terminate = ignore_terminate
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_calls = 0

    def poll(self) -> int | None:
        return None if self.running else 0

    def terminate(self) -> None:
        self.terminate_calls += 1
        if not self.ignore_terminate:
            self.running = False

    def kill(self) -> None:
        self.kill_calls += 1
        self.running = False

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        if self.running:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout or 0)
        return 0


def test_cancel_is_idempotent_and_terminates_registered_processes() -> None:
    controller = CancellationController(terminate_timeout_seconds=0.01)
    process = FakeProcess()
    controller.register_process(process)  # type: ignore[arg-type]

    assert controller.request_cancel() is True
    assert controller.is_cancelled is True
    assert process.terminate_calls == 1

    assert controller.request_cancel() is False
    assert process.terminate_calls == 1


def test_process_registered_after_cancel_is_terminated_immediately() -> None:
    controller = CancellationController(terminate_timeout_seconds=0.01)
    assert controller.request_cancel() is True

    process = FakeProcess()
    controller.register_process(process)  # type: ignore[arg-type]

    assert process.terminate_calls == 1


def test_kill_is_used_when_terminate_times_out() -> None:
    controller = CancellationController(terminate_timeout_seconds=0.01)
    process = FakeProcess(ignore_terminate=True)
    controller.register_process(process)  # type: ignore[arg-type]

    controller.request_cancel()

    assert process.terminate_calls == 1
    assert process.kill_calls == 1
    assert process.running is False


def test_already_exited_process_is_not_touched() -> None:
    controller = CancellationController()
    process = FakeProcess(running=False)
    controller.register_process(process)  # type: ignore[arg-type]

    controller.request_cancel()

    assert process.terminate_calls == 0
    assert process.kill_calls == 0
