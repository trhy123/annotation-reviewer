from __future__ import annotations

import pickle
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from matching.manual_binding_model import ManualBindingModel
from core.session_recovery import RECOVERY_FORMAT, SessionRecoveryStore


class SessionRecoveryStoreTests(unittest.TestCase):
    def test_deleting_manual_snapshot_keeps_adjacent_results_and_directory(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            result = root / "review.sqlite"
            result.write_bytes(b"saved result")
            snapshot = root / "manual.pkl"
            snapshot.write_bytes(b"snapshot")
            store = SessionRecoveryStore(root / "recovery")
            store.delete_snapshot(snapshot)
            self.assertFalse(snapshot.exists())
            self.assertEqual(result.read_bytes(), b"saved result")
            with self.assertRaisesRegex(ValueError, "Only recovery"):
                store.delete_snapshot(result)
            store.discard_selected_session(result)
            self.assertEqual(result.read_bytes(), b"saved result")
            store.complete_clean_shutdown()

    def test_all_session_cleanup_paths_preserve_unexpected_result_files(self) -> None:
        with TemporaryDirectory() as directory:
            store = SessionRecoveryStore(Path(directory))
            store.begin_session()
            result = store.session_directory / "review.sqlite"
            result.write_bytes(b"saved result")
            stale = store.sessions_directory / "stale"
            stale.mkdir()
            other = stale / "review.sqlite-wal"
            other.write_bytes(b"committed transactions")
            store.list_restore_snapshots()
            snapshot = stale / "last_session.pkl"
            snapshot.write_bytes(b"snapshot")
            store.discard_selected_session(snapshot)
            store.complete_clean_shutdown()
            self.assertEqual(result.read_bytes(), b"saved result")
            self.assertEqual(other.read_bytes(), b"committed transactions")

    def test_incremental_round_trip_preserves_binding_state(self) -> None:
        with TemporaryDirectory() as directory:
            store = SessionRecoveryStore(Path(directory))
            store.begin_session()
            model = ManualBindingModel()
            model.final_id_by_manual["bee-target"] = 101
            payload = {
                "format": RECOVERY_FORMAT,
                "bout_id": "bout-1",
                "created_at": 1.0,
                "reason": "test",
                "session": {"working_df": pd.DataFrame([{"frame": 1}])},
                "manual_binding_model": model.to_state(),
                "manual_undo_stack": [],
                "manual_redo_stack": [],
            }
            store._write_incremental_snapshot(payload)
            first_written = int(store.last_write_stats["written_bytes"])
            restored = store.load(store.snapshot_path)
            self.assertEqual(
                restored["manual_binding_model"]["final_id_by_manual"],
                {"bee-target": 101},
            )

            store._write_incremental_snapshot(payload)
            self.assertLess(
                int(store.last_write_stats["written_bytes"]),
                first_written,
            )
            self.assertGreater(int(store.last_write_stats["reused_bytes"]), 0)
            store.complete_clean_shutdown()

    def test_legacy_pickle_format_is_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            target = Path(directory) / "legacy.pkl"
            target.write_bytes(pickle.dumps({"format": RECOVERY_FORMAT - 1}))
            store = SessionRecoveryStore(Path(directory))
            with self.assertRaisesRegex(RuntimeError, "unsupported format"):
                store.load(target)
            store.complete_clean_shutdown()


if __name__ == "__main__":
    unittest.main()
