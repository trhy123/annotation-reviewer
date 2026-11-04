from __future__ import annotations

import unittest
from unittest.mock import patch
from types import SimpleNamespace

import pandas as pd

from rendering.overlay_data_store import (
    FLAG_MATCHED,
    FLAG_MERGE_FINAL,
    OverlayDataStore,
    OverlayStyle,
    PacketLruCache,
    records_to_arrays,
)


class OverlayBindingStateTests(unittest.TestCase):
    def test_frame_counts_include_all_classes_and_only_kept_rows_in_that_frame(self) -> None:
        rows = [dict(frame=fid, track_id=index, analysis_keep=keep, **{'class': name})
                for index, (fid, name, keep) in enumerate(((9, 'Bee', 1), (4, 'Wasp', 1),
                    (4, ' wasp ', 1), (4, '蚂蚁', 1), (4, None, 1), (4, 'bee', 0), (20, 'Bee', 1)))]
        store = OverlayDataStore()
        self.assertEqual(store.frame_class_counts(4), {})
        store.rebuild(pd.DataFrame(rows), revision=1)
        self.assertEqual(store.frame_class_counts(4), {'wasp': 2, '蚂蚁': 1})
        for frame in (0, 3, 5, 21):
            self.assertEqual(store.frame_class_counts(frame), {})
        self.assertEqual(store.frame_class_counts(9), {'bee': 1})
        rows[0]['class'] = 'new class'
        store.rebuild(pd.DataFrame(rows), revision=2)
        self.assertEqual(store.frame_class_counts(9), {'new class': 1})
        store.rebuild(pd.DataFrame(), revision=3)
        self.assertEqual(store.frame_class_counts(9), {})
        store.rebuild(pd.DataFrame([dict(frame=1, analysis_keep=0, **{'class': 'bee'})]), revision=4)
        self.assertEqual(store.frame_class_counts(1), {})

    def test_frame_invalidation_uses_the_frame_field_for_composite_packet_keys(self) -> None:
        cache = PacketLruCache(1024)
        packet_4_key = ("packet", 7, ("edit", 3), 4, ("style",))
        packet_5_key = ("packet", 7, ("edit", 3), 5, ("style",))
        auto_4_key = ("auto-base", 7, 4, ("style",))
        unrelated_key = ("trail", 7, (3, 4))
        for key in (packet_4_key, packet_5_key, auto_4_key, unrelated_key):
            cache.put(key, SimpleNamespace(cache_bytes=1))

        cache.invalidate_frames([4])

        self.assertIsNone(cache.get(packet_4_key))
        self.assertIsNone(cache.get(auto_4_key))
        self.assertIsNotNone(cache.get(packet_5_key))
        self.assertIsNotNone(cache.get(unrelated_key))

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
            "rendering.overlay_data_store.records_to_arrays",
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
