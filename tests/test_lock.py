from __future__ import annotations

from smm.lock import acquire_job_lock


def test_lock_prevents_second_acquire(tmp_path):
    lock_path = tmp_path / "job.lock"
    first = acquire_job_lock(lock_path, timeout_s=0.1, poll_s=0.01)
    assert first is not None
    second = acquire_job_lock(lock_path, timeout_s=0.1, poll_s=0.01)
    assert second is None
    first.release()


def test_lock_can_be_reacquired_after_release(tmp_path):
    lock_path = tmp_path / "job.lock"
    first = acquire_job_lock(lock_path, timeout_s=0.1, poll_s=0.01)
    assert first is not None
    first.release()
    second = acquire_job_lock(lock_path, timeout_s=0.1, poll_s=0.01)
    assert second is not None
    second.release()
