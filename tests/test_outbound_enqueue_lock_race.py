import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "outbound_queue_state", ROOT / "lib" / "outbound_queue_state.py"
)
queue_state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue_state)


class OutboundEnqueueLockRaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_stale_lock_recovery_never_has_two_holders(self):
        for trial in range(4):
            queue = self.root / f"queue-{trial}"
            queue.mkdir()
            stale_lock = queue / queue_state.LOCK_DIR
            stale_lock.mkdir()
            old = time.time() - 60
            os.utime(stale_lock, (old, old))

            barrier = threading.Barrier(12)
            holder_lock = threading.Lock()
            active = 0
            max_active = 0
            acquired = 0

            def worker():
                nonlocal active, max_active, acquired
                barrier.wait(timeout=5)
                handle = queue_state._acquire_enqueue_lock(queue)
                if handle is None:
                    return
                with holder_lock:
                    active += 1
                    acquired += 1
                    max_active = max(max_active, active)
                time.sleep(0.03)
                with holder_lock:
                    active -= 1
                queue_state._release_enqueue_lock(handle)

            threads = [threading.Thread(target=worker) for _ in range(12)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertGreater(acquired, 0)
            self.assertEqual(max_active, 1)


    def test_concurrent_stale_recovery_preserves_capacity_limit(self):
        queue = self.root / "queue"
        queue.mkdir()
        stale_lock = queue / queue_state.LOCK_DIR
        stale_lock.mkdir()
        old = time.time() - 60
        os.utime(stale_lock, (old, old))

        env = os.environ.copy()
        for key in list(env):
            if key.startswith("OUTBOUND_CHAT_"):
                env.pop(key)
        env.update(
            OUTBOUND_CHAT_ENQUEUE_DEDUP_TTL_SEC="30",
            OUTBOUND_CHAT_ITEM_TTL_SEC="3600",
            OUTBOUND_CHAT_MAX_COUNT="1",
            OUTBOUND_CHAT_MAX_BYTES=str(256 * 1024),
            OUTBOUND_CHAT_HIGH_WATERMARK_PCT="100",
            OUTBOUND_CHAT_LOW_WATERMARK_PCT="0",
        )
        helper = Path(queue_state.__file__).resolve()
        children = []
        for index in range(8):
            children.append(subprocess.Popen(
                [
                    sys.executable, str(helper), "enqueue",
                    "--queue-dir", queue,
                    "--message", f"message-{index}",
                    "--source", "race-test",
                    "--priority", "5",
                    "--delivery-key", f"race-{index}",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ))
        results = []
        for child in children:
            stdout, stderr = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, stderr)
            results.append(stdout.strip())
        self.assertEqual(results.count("accepted"), 1)
        self.assertLessEqual(set(results), {"accepted", "deferred"})
        self.assertEqual(len(list((queue / "pending").glob("*.msg"))), 1)

    def test_stale_tokenized_lock_is_recovered_and_reacquired(self):
        queue = self.root / "queue"
        queue.mkdir()
        lock = queue / queue_state.LOCK_DIR
        lock.mkdir()
        token = queue_state._new_lock_owner_token()
        self.assertTrue(queue_state._write_lock_owner_token(lock, token))
        old = time.time() - 60
        os.utime(lock / token, (old, old))
        os.utime(lock, (old, old))

        handle = queue_state._acquire_enqueue_lock(queue)
        self.assertIsNotNone(handle)
        self.assertEqual(handle[0], lock)
        self.assertNotEqual(handle[1], token)
        queue_state._release_enqueue_lock(handle)
        self.assertFalse(lock.exists())

    def test_fresh_tokenless_lock_is_not_stale_recovered(self):
        queue = self.root / "queue"
        queue.mkdir()
        lock = queue / queue_state.LOCK_DIR
        lock.mkdir()

        with mock.patch.object(queue_state, "_LOCK_TIMEOUT_SEC", 0.12):
            self.assertIsNone(queue_state._acquire_enqueue_lock(queue))
        self.assertTrue(lock.is_dir())

    def test_recovery_leaves_a_fresh_owner_token_lock_in_place(self):
        queue = self.root / "queue"
        queue.mkdir()
        lock = queue / queue_state.LOCK_DIR
        lock.mkdir()
        token = queue_state._new_lock_owner_token()
        self.assertTrue(queue_state._write_lock_owner_token(lock, token))
        old = time.time() - 60
        os.utime(lock, (old, old))

        queue_state._recover_stale_enqueue_lock(queue, lock, time.time())
        self.assertTrue((lock / token).is_file())

    def test_release_after_token_loss_does_not_remove_recreated_lock(self):
        queue = self.root / "queue"
        queue.mkdir()
        handle = queue_state._acquire_enqueue_lock(queue)
        self.assertIsNotNone(handle)
        lock, token, _identity = handle

        (lock / token).unlink()
        lock.rmdir()
        lock.mkdir()
        queue_state._release_enqueue_lock(handle)
        self.assertTrue(lock.is_dir())
        lock.rmdir()


if __name__ == "__main__":
    unittest.main()
