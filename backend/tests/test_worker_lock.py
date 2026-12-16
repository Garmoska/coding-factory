"""Cross-process global Worker lock, crash release, and in-process race tests."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from code_factory.execution.worker_lock import WorkerClaim, WorkerLock
from tests.fakes import build_execution_harness

BACKEND_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = BACKEND_ROOT / "src"

_CHILD_SCRIPT = r"""
import os
import sys
import time
from pathlib import Path

from code_factory.execution.worker_lock import WorkerLock

lock_path, barrier_path, result_path, release_path, mode = sys.argv[1:6]
while not os.path.exists(barrier_path):
    time.sleep(0.005)
lock = WorkerLock(lock_path)
acquired = lock.try_acquire()
Path(result_path).write_text("acquired" if acquired else "busy", encoding="utf-8")
if acquired:
    if mode == "crash":
        os._exit(7)
    deadline = time.time() + 20
    while not os.path.exists(release_path) and time.time() < deadline:
        time.sleep(0.01)
    lock.release()
"""


def _spawn(
    *,
    lock_path: Path,
    barrier: Path,
    result: Path,
    release: Path,
    mode: str,
) -> subprocess.Popen[str]:
    environment = {**os.environ, "PYTHONPATH": str(SOURCE_ROOT)}
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            _CHILD_SCRIPT,
            str(lock_path),
            str(barrier),
            str(result),
            str(release),
            mode,
        ],
        cwd=str(BACKEND_ROOT),
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_files(paths: list[Path], timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if all(path.exists() for path in paths):
            return True
        time.sleep(0.02)
    return False


def _stop(processes: list[subprocess.Popen[str]]) -> None:
    for process in processes:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)


def test_only_one_process_can_hold_the_lock(tmp_path: Path) -> None:
    lock_path = tmp_path / "worker.lock"
    barrier = tmp_path / "barrier"
    release = tmp_path / "release"
    results = [tmp_path / f"result-{index}" for index in range(8)]
    processes = [
        _spawn(
            lock_path=lock_path,
            barrier=barrier,
            result=result,
            release=release,
            mode="hold",
        )
        for result in results
    ]
    try:
        barrier.write_text("go", encoding="utf-8")
        assert _wait_for_files(results), "child processes did not report a result"
        outcomes = [path.read_text(encoding="utf-8") for path in results]
        assert outcomes.count("acquired") == 1
        assert outcomes.count("busy") == 7
    finally:
        release.write_text("release", encoding="utf-8")
        _stop(processes)

    assert all(process.returncode is not None for process in processes)


def test_os_lock_is_released_when_holder_crashes(tmp_path: Path) -> None:
    lock_path = tmp_path / "worker.lock"
    barrier = tmp_path / "barrier"
    result = tmp_path / "result"
    process = _spawn(
        lock_path=lock_path,
        barrier=barrier,
        result=result,
        release=tmp_path / "release",
        mode="crash",
    )
    try:
        barrier.write_text("go", encoding="utf-8")
        assert _wait_for_files([result])
        process.wait(timeout=30)
        assert result.read_text(encoding="utf-8") == "acquired"
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    recovered = WorkerLock(lock_path)
    assert recovered.try_acquire() is True
    recovered.release()


def test_release_allows_reacquisition(tmp_path: Path) -> None:
    lock = WorkerLock(tmp_path / "worker.lock")

    assert lock.try_acquire() is True
    lock.release()

    again = WorkerLock(tmp_path / "worker.lock")
    assert again.try_acquire() is True
    again.release()


def test_in_process_threads_race_for_one_claim(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    barrier = threading.Barrier(16)
    results: list[bool] = []
    results_lock = threading.Lock()

    def contend() -> None:
        barrier.wait()
        claim = WorkerClaim(
            execution_id=str(uuid.uuid4()),
            owner_key="alice",
            jira_issue_key="ABC-1",
            repository_full_name="org/repo",
            phase="provisioning",
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        acquired = harness.worker.try_claim(claim)
        with results_lock:
            results.append(acquired)

    threads = [threading.Thread(target=contend) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert results.count(True) == 1
    assert results.count(False) == 15
    harness.worker.release()


def test_observe_returns_active_claim_and_idle_after_release(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    claim = WorkerClaim(
        execution_id=str(uuid.uuid4()),
        owner_key="alice",
        jira_issue_key="ABC-1",
        repository_full_name="org/repo",
        phase="provisioning",
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    assert harness.worker.try_claim(claim) is True
    assert harness.worker.observe() == claim

    harness.worker.release()
    assert harness.worker.observe() is None


def test_lock_file_is_never_deleted(tmp_path: Path) -> None:
    path = tmp_path / "worker.lock"
    lock = WorkerLock(path)

    assert lock.try_acquire() is True
    lock.release()

    assert path.exists()
