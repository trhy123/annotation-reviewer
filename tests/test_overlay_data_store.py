from __future__ import annotations

import unittest
from unittest.mock import patch

import pandas as pd

from overlay_data_store import (
    FLAG_MATCHED,
    FLAG_MERGE_FINAL,
    OverlayDataStore,
    OverlayStyle,
    records_to_arrays,
)


class OverlayBindingStateTests(unittest.TestCase):
    def test_jit_packet_is_reused_within_one_revision_generation(self) -> None:
        store = OverlayDataStore(packet_cache_bytes=8 * 1024 * 1024)
        row = {
            "frame": 4,
            "track_id": 7,
            "class": "bee",
            "x": 10.0,
            "y": 20.0,
            "w": 30.0,
            "h": 40.0,
            "_review_uid": "orig:4:7",
        }

        with patch(
            "overlay_data_store.records_to_arrays",
            wraps=records_to_arrays,
        ) as convert:
            first = store.build_packet(
                4,
                generation=3,
                image_size=(1920, 1080),
                style=OverlayStyle(),
                dynamic_items=[row],
                use_snapshot=False,
                cache_token=(7, 3),
            )
            second = store.build_packet(
                4,
                generation=3,
                image_size=(1920, 1080),
                style=OverlayStyle(),
                dynamic_items=[row],
                use_snapshot=False,
                cache_token=(7, 3),
            )

        self.assertEqual(convert.call_count, 1)
        self.assertEqual(first.revision, 7)
        self.assertEqual(second.revision, 7)
        self.assertEqual(second.frame_id, 4)

    def test_historical_manual_merge_is_not_a_reviewed_final(self) -> None:
        row = {
            "frame": 3974,
            "track_id": 746,
            "class": "hornet",
            "x": 100.0,
            "y": 200.0,
            "w": 30.0,
            "h": 40.0,
            "detected": 1,
            "source": "manual_merge",
            "position_source": "matched_transition",
            "manual_match_status": "matched",
            "manual_binding_state": "",
            "_review_uid": "orig:3974:746",
        }

        snapshot = OverlayDataStore.compile_dataframe(
            pd.DataFrame([row]),
            revision=1,
        )
        record_flags = int(records_to_arrays([row])["flags"][0])

        self.assertFalse(int(snapshot.flags[0]) & FLAG_MATCHED)
        self.assertFalse(int(snapshot.flags[0]) & FLAG_MERGE_FINAL)
        self.assertFalse(record_flags & FLAG_MATCHED)
        self.assertFalse(record_flags & FLAG_MERGE_FINAL)

    def test_explicit_persisted_final_keeps_final_style(self) -> None:
        row = {
            "frame": 3975,
            "track_id": 747,
            "class": "hornet",
            "x": 100.0,
            "y": 200.0,
            "w": 30.0,
            "h": 40.0,
            "detected": 1,
            "source": "manual_merge",
            "position_source": "manual",
            "manual_match_status": "matched_final",
            "manual_binding_state": "final",
            "_review_uid": "orig:3975:747",
        }

        snapshot = OverlayDataStore.compile_dataframe(
            pd.DataFrame([row]),
            revision=1,
        )
        record_flags = int(records_to_arrays([row])["flags"][0])

        self.assertTrue(int(snapshot.flags[0]) & FLAG_MATCHED)
        self.assertTrue(int(snapshot.flags[0]) & FLAG_MERGE_FINAL)
        self.assertTrue(record_flags & FLAG_MATCHED)
        self.assertTrue(record_flags & FLAG_MERGE_FINAL)


if __name__ == "__main__":
    unittest.main()
