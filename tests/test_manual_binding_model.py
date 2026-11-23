from __future__ import annotations

import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from matching.manual_binding_model import (
    INTERNAL_BIND_COLUMNS,
    ManualBindingModel,
    decode_ignored_frame_ranges,
    encode_ignored_frame_ranges,
)
from core.reviewer_core import (
    dataframe_uid_delta,
    EditCommand,
    IndexedAnnotationSession,
    restore_persisted_binding_markers,
)


def working_rows() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"frame": 1, "track_id": 1, "class": "bee", "x": 10, "y": 20, "w": 8, "h": 10, "_review_uid": "a1"},
            {"frame": 2, "track_id": 1, "class": "bee", "x": 12, "y": 22, "w": 8, "h": 10, "_review_uid": "a2"},
            {"frame": 3, "track_id": 2, "class": "hornet", "x": 50, "y": 60, "w": 14, "h": 16, "_review_uid": "h3"},
            {"frame": 5, "track_id": 9, "class": "bee", "x": 40, "y": 42, "w": 9, "h": 11, "_review_uid": "a5"},
        ]
    )


def candidates() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "manual_track_name": "bee-target",
                "manual_frame_aligned": 1,
                "manual_x_aligned_px": 11,
                "manual_y_aligned_px": 21,
                "class": "bee",
                "det_row_id": 0,
                "detection_track_id": 1,
                "match_status": "matched",
            },
            {
                "manual_track_name": "bee-target",
                "manual_frame_aligned": 2,
                "manual_x_aligned_px": 13,
                "manual_y_aligned_px": 23,
                "class": "bee",
                "det_row_id": 1,
                "detection_track_id": 1,
                "match_status": "matched",
            },
            {
                "manual_track_name": "bee-target",
                "manual_frame_aligned": 3,
                "manual_x_aligned_px": 15,
                "manual_y_aligned_px": 25,
                "class": "bee",
                "det_row_id": None,
                "detection_track_id": None,
                "match_status": "manual_fill",
            },
        ]
    )


class ManualBindingModelTests(unittest.TestCase):
    def test_set_candidates_commits_candidate_view_snapshot_immediately(self) -> None:
        model = ManualBindingModel()
        work = working_rows()

        model.set_candidates(candidates(), work)

        state = model.view_snapshot.state("bee-target", 1)
        self.assertIsNotNone(state)
        self.assertEqual(state.review_state, "Candidate")
        self.assertEqual(state.mode, "candidate")
        self.assertEqual(state.candidate_auto_id, 1)

    def test_bind_consumes_sources_and_creates_stable_final_id(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        first = model.bind(work, "bee-target", [1, 2])
        final_id = first.transaction.final_track_id
        self.assertEqual(final_id, 10)
        self.assertTrue(set(first.working_df["_review_uid"]).isdisjoint({"a1", "a2"}))
        created = first.working_df[first.working_df["_bind_transaction_id"].eq(first.transaction.transaction_id)]
        self.assertEqual(set(created["track_id"]), {final_id})
        self.assertEqual(set(created["frame"]), {1, 2})
        self.assertEqual(len(model.consumed_sources), 2)

        second = model.bind(first.working_df, "bee-target", [3])
        self.assertEqual(second.transaction.final_track_id, final_id)
        manual_only = second.working_df[second.working_df["_bind_manual_only"].fillna(False)]
        self.assertEqual(manual_only.iloc[0]["w"], 8)
        self.assertEqual(manual_only.iloc[0]["h"], 10)

    def test_cross_class_candidate_is_conflict_and_not_consumed(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        bad = candidates().iloc[[0]].copy()
        bad["det_row_id"] = 2
        bad["detection_track_id"] = 2
        model.set_candidates(bad, work)
        with self.assertRaisesRegex(ValueError, "No bindable"):
            model.bind(work, "bee-target", [1])
        self.assertIn("h3", set(work["_review_uid"]))
        self.assertEqual(model.candidates.iloc[0]["review_state"], "Conflict")

    def test_partial_unbind_restores_source_and_preserves_other_final_rows(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2, 3])
        result = model.unbind(bound.working_df, "bee-target", [2])
        self.assertIn("a2", set(result.working_df["_review_uid"]))
        final_rows = result.working_df[
            pd.to_numeric(result.working_df["track_id"]).eq(bound.transaction.final_track_id)
        ]
        self.assertEqual(set(final_rows["frame"]), {1, 3})
        self.assertEqual(
            model.transactions[bound.transaction.transaction_id].frame_ranges,
            [(1, 1), (3, 3)],
        )
        unbound_candidate = model.candidates.loc[
            pd.to_numeric(
                model.candidates["manual_frame_aligned"], errors="coerce"
            ).eq(2)
        ].iloc[0]
        self.assertEqual(unbound_candidate["review_state"], "")
        self.assertEqual(unbound_candidate["match_status"], "manual_only")
        self.assertTrue(pd.isna(unbound_candidate["detection_track_id"]))
        self.assertEqual(str(unbound_candidate.get("source_uid", "")), "")

    def test_confirmed_detected_unbind_can_restore_candidate(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2])

        result = model.unbind(
            bound.working_df,
            "bee-target",
            [1],
            restore_candidate=True,
        )

        self.assertIn("a1", set(result.working_df["_review_uid"]))
        self.assertEqual(
            model.confirmed_frames(result.working_df, "bee-target", [1, 2]),
            {2},
        )
        restored = model.view_snapshot.state("bee-target", 1)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.review_state, "Candidate")
        self.assertEqual(restored.mode, "candidate")
        self.assertEqual(restored.candidate_auto_id, 1)

    def test_confirmed_manual_only_unbind_stays_manual_only(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [3])

        result = model.unbind(
            bound.working_df,
            "bee-target",
            [3],
            restore_candidate=True,
        )

        self.assertEqual(
            model.confirmed_frames(result.working_df, "bee-target", [3]),
            set(),
        )
        restored = model.view_snapshot.state("bee-target", 3)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.review_state, "")
        self.assertEqual(restored.mode, "manual_only")
        self.assertIn(3, model.manual_only_frames["bee-target"])

    def test_ignore_clears_old_automatic_candidate_reference(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        model.ignore("bee-target", [1])
        ignored = model.candidates.loc[
            pd.to_numeric(
                model.candidates["manual_frame_aligned"], errors="coerce"
            ).eq(1)
        ].iloc[0]
        self.assertEqual(ignored["review_state"], "Ignored")
        self.assertEqual(ignored["match_status"], "manual_ignore")
        self.assertTrue(pd.isna(ignored["detection_track_id"]))
        self.assertEqual(str(ignored.get("source_uid", "")), "")
        untouched = model.candidates.loc[
            pd.to_numeric(
                model.candidates["manual_frame_aligned"], errors="coerce"
            ).eq(2)
        ].iloc[0]
        self.assertEqual(untouched["review_state"], "Candidate")
        self.assertEqual(int(untouched["detection_track_id"]), 1)

    def test_deleted_source_invalidates_candidate_but_preserves_confirmed_frame(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [2])

        names, frames = model.invalidate_candidate_sources(
            source_uids={"a1", "a2"},
            auto_track_ids={1},
            frames={1, 2},
        )

        self.assertEqual(names, {"bee-target"})
        self.assertEqual(frames, {1})
        unresolved = model.candidates.loc[
            pd.to_numeric(
                model.candidates["manual_frame_aligned"], errors="coerce"
            ).eq(1)
        ].iloc[0]
        confirmed = model.candidates.loc[
            pd.to_numeric(
                model.candidates["manual_frame_aligned"], errors="coerce"
            ).eq(2)
        ].iloc[0]
        self.assertEqual(unresolved["review_state"], "")
        self.assertEqual(unresolved["match_status"], "manual_fill")
        self.assertTrue(pd.isna(unresolved["detection_track_id"]))
        self.assertEqual(str(unresolved.get("source_uid", "")), "")
        self.assertEqual(confirmed["review_state"], "Confirmed")
        self.assertEqual(int(confirmed["detection_track_id"]), 1)
        self.assertIn(
            bound.transaction.transaction_id,
            model.transactions,
        )

    def test_unbind_and_ignore_preserve_other_manual_tracks(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        all_candidates = pd.concat(
            [
                candidates(),
                pd.DataFrame(
                    [
                        {
                            "manual_track_name": "bee-other",
                            "manual_frame_aligned": 5,
                            "manual_x_aligned_px": 40,
                            "manual_y_aligned_px": 42,
                            "class": "bee",
                            "det_row_id": 3,
                            "detection_track_id": 9,
                            "match_status": "matched",
                        }
                    ]
                ),
            ],
            ignore_index=True,
        )
        model.set_candidates(all_candidates, work)
        bound = model.bind(work, "bee-target", [1])
        model.unbind(bound.working_df, "bee-target", [1])
        model.ignore("bee-target", [2])

        other = model.candidates.loc[
            model.candidates["manual_track_name"].astype(str).eq("bee-other")
        ]
        self.assertEqual(len(other), 1)
        self.assertEqual(other.iloc[0]["review_state"], "Candidate")
        self.assertEqual(int(other.iloc[0]["detection_track_id"]), 9)
        self.assertEqual(str(other.iloc[0]["source_uid"]), "a5")

    def test_unbind_removes_modified_derived_rows_by_provenance(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1])
        created_uid = bound.transaction.created_uids[0]
        modified = model.mark_working_rows_modified(bound.working_df, uids=[created_uid])
        modified.loc[modified["_review_uid"].eq(created_uid), "track_id"] = 999
        result = model.unbind(modified, "bee-target", [1])
        self.assertNotIn(created_uid, set(result.working_df["_review_uid"]))
        self.assertIn("a1", set(result.working_df["_review_uid"]))
        self.assertEqual(result.modified_rows_removed, 1)

    def test_binding_state_round_trip_includes_candidates_sources_and_transactions(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2])
        restored = ManualBindingModel.from_state(model.to_state())
        self.assertEqual(restored.final_id_by_manual, model.final_id_by_manual)
        self.assertEqual(set(restored.transactions), set(model.transactions))
        self.assertEqual(set(restored.consumed_sources["_review_uid"]), {"a1", "a2"})
        self.assertEqual(len(restored.candidates), len(model.candidates))
        self.assertEqual(
            restored.transactions[bound.transaction.transaction_id].frames,
            [1, 2],
        )

    def test_finalize_locks_structural_changes_and_reopen_preserves_bindings(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2, 3])
        model.candidates.loc[:, "review_state"] = "Confirmed"
        self.assertEqual(model.finalize(bound.working_df, "bee-target"), [])
        with self.assertRaisesRegex(RuntimeError, "finalized"):
            model.unbind(bound.working_df, "bee-target", [1])
        model.reopen("bee-target")
        result = model.unbind(bound.working_df, "bee-target", [1])
        self.assertEqual(result.restored_count, 1)

    def test_low_rate_regular_samples_form_one_candidate_segment(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        low_rate = pd.DataFrame(
            [
                {
                    "manual_track_name": "slow",
                    "manual_frame_aligned": frame,
                    "manual_x_aligned_px": frame,
                    "manual_y_aligned_px": frame,
                    "class": "bee",
                    "match_status": "manual_fill",
                }
                for frame in [2, 4, 6, 8, 10, 32, 34, 36]
            ]
        )
        model.set_candidates(low_rate, work)
        self.assertEqual(model.candidate_segment_frames("slow", 7), [2, 4, 6, 8, 10])
        self.assertEqual(model.candidate_segment_frames("slow", 33), [32, 34, 36])

    def test_binding_delta_replays_through_normal_edit_undo_redo(self) -> None:
        session = IndexedAnnotationSession()
        session.base_df = working_rows()
        session.original_columns = list(session.base_df.columns)
        session.rebuild()
        session.add_command(
            EditCommand(
                "binding_delta",
                {
                    "remove_uids": ["a1"],
                    "add_rows": [
                        {
                            "frame": 1,
                            "track_id": 10,
                            "class": "bee",
                            "x": 11,
                            "y": 21,
                            "w": 8,
                            "h": 10,
                            "_review_uid": "final:1",
                            "_bind_transaction_id": "bind:1",
                            "_bind_derived": True,
                        }
                    ],
                },
            )
        )
        self.assertTrue(session.last_incremental)
        self.assertNotIn("a1", set(session.working_df["_review_uid"]))
        self.assertIn("final:1", set(session.working_df["_review_uid"]))
        session.add_command(
            EditCommand(
                "update_box",
                {
                    "track_id": 10,
                    "uid": "final:1",
                    "ranges": [(1, 1)],
                    "box": {"x": 99},
                },
            )
        )
        self.assertEqual(
            float(session.working_df.loc[session.working_df["_review_uid"].eq("final:1"), "x"].iloc[0]),
            99,
        )
        session.undo()
        self.assertEqual(
            float(session.working_df.loc[session.working_df["_review_uid"].eq("final:1"), "x"].iloc[0]),
            11,
        )
        session.undo()
        self.assertIn("a1", set(session.working_df["_review_uid"]))
        session.redo()
        self.assertIn("final:1", set(session.working_df["_review_uid"]))

    def test_materialized_batch_edit_undo_redo(self) -> None:
        session = IndexedAnnotationSession()
        session.base_df = working_rows()
        session.original_columns = list(session.base_df.columns)
        session.rebuild()
        children = [
            EditCommand(
                "update_box",
                {
                    "track_id": 1,
                    "ranges": [(1, 1)],
                    "box": {"x": 101},
                },
            ),
            EditCommand(
                "update_box",
                {
                    "track_id": 1,
                    "ranges": [(2, 2)],
                    "box": {"x": 202},
                },
            ),
        ]
        for child in children:
            self.assertTrue(session.apply_incremental(child))
        session.commit_materialized_command(
            EditCommand(
                "batch_edit",
                {
                    "commands": [
                        {
                            "op": child.op,
                            "params": child.params,
                            "created_at": child.created_at,
                            "note": child.note,
                        }
                        for child in children
                    ],
                    "ranges": [(1, 2)],
                    "track_ids": [1],
                },
            )
        )
        self.assertEqual(
            list(
                pd.to_numeric(
                    session.track_rows(1)["x"],
                    errors="coerce",
                ).iloc[:2]
            ),
            [101.0, 202.0],
        )
        session.undo()
        self.assertEqual(
            list(
                pd.to_numeric(
                    session.track_rows(1)["x"],
                    errors="coerce",
                ).iloc[:2]
            ),
            [10.0, 12.0],
        )
        session.redo()
        self.assertEqual(
            list(
                pd.to_numeric(
                    session.track_rows(1)["x"],
                    errors="coerce",
                ).iloc[:2]
            ),
            [101.0, 202.0],
        )

    def test_staged_position_defers_review_and_derived_work_until_finalize(self) -> None:
        session = IndexedAnnotationSession()
        session.base_df = working_rows()
        session.original_columns = list(session.base_df.columns)
        session.rebuild()
        command = EditCommand(
            "update_box",
            {
                "track_id": 1,
                "ranges": [(1, 1)],
                "box": {"x": 123.0},
            },
            note="staged position",
        )

        self.assertTrue(session.stage_position_command(command))
        staged = session.working_df.loc[
            session.working_df["_review_uid"].eq("a1")
        ].iloc[0]
        self.assertEqual(float(staged["x"]), 123.0)
        self.assertNotEqual(str(staged.get("review_edit_op", "")), "update_box")

        session.finalize_staged_position_commands([command])
        finalized = session.working_df.loc[
            session.working_df["_review_uid"].eq("a1")
        ].iloc[0]
        self.assertEqual(str(finalized["review_edit_op"]), "update_box")

    def test_staged_position_can_reuse_precomputed_index(self) -> None:
        session = IndexedAnnotationSession()
        session.base_df = working_rows()
        session.original_columns = list(session.base_df.columns)
        session.rebuild()
        index = session.affected_index(
            EditCommand(
                "update_box",
                {
                    "track_id": 1,
                    "ranges": [(2, 2)],
                    "box": {},
                },
            )
        )

        self.assertTrue(session.stage_position_index(index, {"x": 222.0}))

        row = session.working_df.loc[
            session.working_df["_review_uid"].eq("a2")
        ].iloc[0]
        self.assertEqual(float(row["x"]), 222.0)

    def test_binding_delta_replaces_changed_row_with_same_uid(self) -> None:
        session = IndexedAnnotationSession()
        session.base_df = working_rows()
        session.original_columns = list(session.base_df.columns)
        session.rebuild()
        before = session.working_df.copy(deep=True)
        after = before.copy(deep=True)
        after.loc[after["_review_uid"].eq("a1"), "x"] = 321.0
        remove_uids, add_rows = dataframe_uid_delta(
            before,
            after,
        )
        self.assertEqual(remove_uids, ["a1"])
        self.assertEqual(
            [row["_review_uid"] for row in add_rows],
            ["a1"],
        )
        session.add_command(
            EditCommand(
                "binding_delta",
                {
                    "remove_uids": remove_uids,
                    "add_rows": add_rows,
                },
            )
        )
        changed = session.working_df.loc[
            session.working_df["_review_uid"].eq("a1")
        ]
        self.assertEqual(len(changed), 1)
        self.assertEqual(float(changed.iloc[0]["x"]), 321.0)
        session.undo()
        restored = session.working_df.loc[
            session.working_df["_review_uid"].eq("a1")
        ]
        self.assertEqual(float(restored.iloc[0]["x"]), 10.0)

    def test_match_candidates_do_not_mutate_formal_rows(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        before = work.copy(deep=True)
        model.set_candidates(candidates(), work)
        pd.testing.assert_frame_equal(work, before)
        self.assertEqual(len(model.candidates), 3)
        self.assertTrue(model.consumed_sources.empty)
        self.assertFalse(model.transactions)

    def test_rebinding_an_already_bound_frame_does_not_duplicate_final_row(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        first = model.bind(work, "bee-target", [1])
        with self.assertRaisesRegex(ValueError, "already bound"):
            model.bind(first.working_df, "bee-target", [1])
        final_rows = first.working_df[
            pd.to_numeric(first.working_df["track_id"], errors="coerce").eq(
                first.transaction.final_track_id
            )
            & pd.to_numeric(first.working_df["frame"], errors="coerce").eq(1)
        ]
        self.assertEqual(len(final_rows), 1)

    def test_candidate_segment_stops_when_automatic_identity_changes(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-target",
                    "manual_frame_aligned": frame,
                    "manual_x_aligned_px": frame,
                    "manual_y_aligned_px": frame,
                    "class": "bee",
                    "detection_track_id": 1 if frame <= 3 else 9,
                    "match_status": "matched",
                }
                for frame in range(1, 7)
            ]
        )
        model.set_candidates(rows, work)
        self.assertEqual(model.candidate_segment_frames("bee-target", 2), [1, 2, 3])
        self.assertEqual(model.candidate_segment_frames("bee-target", 5), [4, 5, 6])

    def test_consumed_source_cannot_be_bound_to_another_manual_track(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        rows = pd.concat(
            [
                candidates().iloc[[0]],
                candidates().iloc[[0]].assign(manual_track_name="bee-other"),
            ],
            ignore_index=True,
        )
        model.set_candidates(rows, work)
        first = model.bind(work, "bee-target", [1])
        with self.assertRaisesRegex(ValueError, "No bindable"):
            model.bind(first.working_df, "bee-other", [1])
        other = model.candidate_rows("bee-other", [1])
        self.assertEqual(other.iloc[0]["review_state"], "Conflict")

    def test_finalize_fingerprint_only_marks_real_post_finalize_changes(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2, 3])
        model.candidates.loc[:, "review_state"] = "Confirmed"
        self.assertEqual(model.finalize(bound.working_df, "bee-target"), [])
        model.synchronize_working_state(bound.working_df)
        self.assertFalse(model.finalized_modified)

        changed = bound.working_df.copy()
        mask = changed["_bind_derived"].fillna(False).astype(bool)
        changed.loc[mask, "x"] = pd.to_numeric(changed.loc[mask, "x"]) + 1
        model.synchronize_working_state(changed)
        self.assertTrue(model.finalized_modified)

        self.assertEqual(model.finalize(changed, "bee-target"), [])
        model.synchronize_working_state(changed)
        self.assertFalse(model.finalized_modified)
        restored = ManualBindingModel.from_state(model.to_state())
        restored.synchronize_working_state(changed)
        self.assertFalse(restored.finalized_modified)

    def test_added_final_row_keeps_provenance_and_unbind_removes_it(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1])
        session = IndexedAnnotationSession()
        session.base_df = bound.working_df
        session.original_columns = list(session.base_df.columns)
        session.rebuild()
        session.add_command(
            EditCommand(
                "add",
                {
                    "track_id": bound.transaction.final_track_id,
                    "class": "bee",
                    "ranges": [(4, 4)],
                    "box": {"x": 20, "y": 30, "w": 8, "h": 10},
                },
            )
        )
        added = session.working_df[
            pd.to_numeric(session.working_df["track_id"], errors="coerce").eq(
                bound.transaction.final_track_id
            )
            & pd.to_numeric(session.working_df["frame"], errors="coerce").eq(4)
        ]
        self.assertEqual(
            set(added["_bind_transaction_id"]),
            {bound.transaction.transaction_id},
        )
        result = model.unbind(session.working_df, "bee-target", [4])
        remaining = result.working_df[
            pd.to_numeric(result.working_df["track_id"], errors="coerce").eq(
                bound.transaction.final_track_id
            )
            & pd.to_numeric(result.working_df["frame"], errors="coerce").eq(4)
        ]
        self.assertTrue(remaining.empty)

    def test_saved_csv_contains_formal_rows_but_not_internal_binding_state(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2])
        session = IndexedAnnotationSession()
        session.base_df = bound.working_df
        session.working_df = bound.working_df.copy()
        frame_values = pd.to_numeric(session.working_df["frame"], errors="coerce")
        final_values = (
            session.working_df["manual_binding_state"]
            .fillna("")
            .astype(str)
            .eq("final")
        )
        session.working_df.loc[
            final_values & frame_values.eq(1), ["x", "y", "w", "h"]
        ] = [77.0, 88.0, 12.0, 14.0]
        for column, value in {
            "manual_binding_source_x": 10.0,
            "manual_binding_source_y": 20.0,
            "manual_binding_source_w": 8.0,
            "manual_binding_source_h": 10.0,
            "manual_binding_source_confidence": 0.8,
            "manual_binding_source_detected": 1,
        }.items():
            session.working_df[column] = value
        session.original_columns = [
            column
            for column in session.working_df.columns
            if column not in INTERNAL_BIND_COLUMNS
        ]
        with TemporaryDirectory() as directory:
            session.annotation_path = Path(directory) / "source.csv"
            output = Path(directory) / "saved.sqlite"
            session.save_edited_as(output)
            saved = load_annotations(output)[0]
        self.assertFalse(set(INTERNAL_BIND_COLUMNS).intersection(saved.columns))
        self.assertEqual(set(saved["_review_uid"]), set(session.working_df["_review_uid"]))
        self.assertEqual(set(saved["manual_binding_state"].dropna()), {"final"})
        self.assertEqual(set(saved["manual_match_status"].dropna()), {"matched_final"})
        saved_frame_one = saved.loc[
            pd.to_numeric(saved["frame"], errors="coerce").eq(1)
            & saved["manual_binding_state"].fillna("").astype(str).eq("final")
        ].iloc[0]
        self.assertFalse(
            {
                "manual_binding_source_x",
                "manual_binding_source_y",
                "manual_binding_source_w",
                "manual_binding_source_h",
                "manual_binding_source_confidence",
                "manual_binding_source_detected",
            }.intersection(saved.columns)
        )
        self.assertEqual(float(saved_frame_one["x"]), 77.0)
        self.assertEqual(float(saved_frame_one["y"]), 88.0)
        self.assertEqual(float(saved_frame_one["w"]), 12.0)
        self.assertEqual(float(saved_frame_one["h"]), 14.0)
        restored = restore_persisted_binding_markers(saved)
        final_rows = restored.loc[
            restored["manual_binding_state"].fillna("").astype(str).eq("final")
        ]
        self.assertTrue(final_rows["_bind_derived"].fillna(False).astype(bool).all())
        self.assertEqual(set(final_rows["_bind_manual_track"]), {"bee-target"})
        self.assertTrue(
            final_rows["_bind_transaction_id"]
            .fillna("")
            .astype(str)
            .str.startswith("persisted:")
            .all()
        )
        recovered_model = ManualBindingModel()
        recovered_snapshot = recovered_model.reconcile_working_state(restored)
        recovered_state = recovered_snapshot.state("bee-target", 1)
        self.assertIsNotNone(recovered_state)
        self.assertEqual(recovered_state.review_state, "Confirmed")
        self.assertEqual(
            recovered_model.final_id_by_manual["bee-target"],
            bound.transaction.final_track_id,
        )
        self.assertIn(
            bound.transaction.final_track_id,
            set(pd.to_numeric(saved["track_id"], errors="coerce").dropna().astype(int)),
        )

        # The consumed automatic rows and their geometry are intentionally
        # absent from the CSV. Releasing a reopened Final segment recreates an
        # editable automatic trajectory from the Final geometry under a fresh
        # non-conflicting ID.
        released = recovered_model.unbind(
            restored,
            "bee-target",
            [1, 2],
            restore_candidate=True,
        )
        released_sources = released.working_df.loc[
            pd.to_numeric(released.working_df["frame"], errors="coerce").isin([1, 2])
            & ~released.working_df["_bind_derived"].fillna(False).astype(bool)
        ].copy()
        restored_ids = set(
            pd.to_numeric(released_sources["track_id"], errors="coerce")
            .dropna()
            .round()
            .astype(int)
        )
        self.assertEqual(len(restored_ids), 1)
        restored_id = next(iter(restored_ids))
        self.assertNotIn(restored_id, {1, bound.transaction.final_track_id})
        restored_frame_one = released_sources.loc[
            pd.to_numeric(released_sources["frame"], errors="coerce").eq(1)
        ].iloc[0]
        self.assertEqual(float(restored_frame_one["x"]), 77.0)
        self.assertEqual(float(restored_frame_one["y"]), 88.0)
        self.assertEqual(float(restored_frame_one["w"]), 12.0)
        self.assertEqual(float(restored_frame_one["h"]), 14.0)
        self.assertTrue(str(restored_frame_one["_review_uid"]).startswith("restored-source:"))

    def test_merge_interpolate_between_derives_gap_anchors_during_replay(self) -> None:
        rows = pd.DataFrame(
            [
                {
                    "frame": 1,
                    "track_id": 1,
                    "class": "bee",
                    "x": 0.0,
                    "y": 10.0,
                    "w": 8.0,
                    "h": 12.0,
                    "detected": 1,
                    "confidence": 0.9,
                },
                {
                    "frame": 2,
                    "track_id": 1,
                    "class": "bee",
                    "x": 2.0,
                    "y": 10.0,
                    "w": 8.0,
                    "h": 12.0,
                    "detected": 1,
                    "confidence": 0.9,
                },
                {
                    "frame": 5,
                    "track_id": 2,
                    "class": "bee",
                    "x": 8.0,
                    "y": 10.0,
                    "w": 8.0,
                    "h": 12.0,
                    "detected": 1,
                    "confidence": 0.9,
                },
                {
                    "frame": 6,
                    "track_id": 2,
                    "class": "bee",
                    "x": 10.0,
                    "y": 10.0,
                    "w": 8.0,
                    "h": 12.0,
                    "detected": 1,
                    "confidence": 0.9,
                },
            ]
        )
        session = IndexedAnnotationSession()
        session.base_df = rows.copy()
        session.working_df = rows.copy()
        session.original_columns = list(rows.columns)
        session.rebuild_indexes()

        session.add_command(
            EditCommand(
                "merge",
                {
                    "target_id": 1,
                    "source_id": 2,
                    "ranges": [(5, 6)],
                    "interpolate_between": True,
                },
            )
        )

        merged = session.working_df.loc[
            pd.to_numeric(session.working_df["track_id"], errors="coerce").eq(1)
        ].copy()
        self.assertEqual(
            set(pd.to_numeric(merged["frame"], errors="coerce").astype(int)),
            {1, 2, 3, 4, 5, 6},
        )
        gap = merged.loc[
            pd.to_numeric(merged["frame"], errors="coerce").isin([3, 4])
        ].sort_values("frame")
        self.assertEqual(gap["x"].astype(float).tolist(), [4.0, 6.0])
        self.assertEqual(gap["source"].astype(str).tolist(), ["manual_interp", "manual_interp"])

    def test_save_log_writes_supplied_history_without_session_metadata(self) -> None:
        session = IndexedAnnotationSession()
        session.base_df = working_rows()
        session.working_df = working_rows().copy()
        session.original_columns = list(session.working_df.columns)
        history = [
            {
                "time": "20260803_120000",
                "op": "delete",
                "ids": "1",
                "frames": "2",
                "details": "Deleted one annotation.",
                "undone": False,
            }
        ]
        with TemporaryDirectory() as directory:
            session.annotation_path = Path(directory) / "source.csv"
            output = Path(directory) / "saved.sqlite"
            _csv_path, log_path, _patch_path = session.save_edited_as(
                output,
                history_entries=history,
            )
            self.assertIsNone(log_path)
            saved_history = read_history(output)
        self.assertEqual(saved_history, history)
        self.assertNotIn('analysis_start_frame', saved_history[0])
        self.assertNotIn('capture_frame', saved_history[0])
        self.assertNotIn('hive_x_px', saved_history[0])

    def test_restore_ignored_returns_to_unreviewed_manual_only(self) -> None:
        model = ManualBindingModel()
        model.set_candidates(candidates(), working_rows())

        model.ignore("bee-target", [1])
        ignored = model.candidate_rows("bee-target", [1]).iloc[0]
        self.assertEqual(ignored["review_state"], "Ignored")
        self.assertEqual(ignored["match_status"], "manual_ignore")
        self.assertTrue(pd.isna(ignored["detection_track_id"]))

        model.restore_ignored("bee-target", [1])
        restored = model.candidate_rows("bee-target", [1]).iloc[0]
        self.assertEqual(restored["review_state"], "")
        self.assertEqual(restored["match_status"], "manual_only")
        self.assertNotIn(1, model.ignored_frames.get("bee-target", set()))

    def test_local_candidate_refresh_preserves_bound_rows(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1])
        incoming = candidates().copy()
        incoming["manual_x_aligned_px"] = 99
        refreshed = model.replace_unbound_candidates(
            incoming,
            bound.working_df,
            manual_track_names={"bee-target"},
            frames={1, 2, 3},
        )
        frame_values = pd.to_numeric(
            refreshed["manual_frame_aligned"],
            errors="coerce",
        ).round().astype("Int64")
        frame_one = refreshed.loc[frame_values.eq(1)].iloc[0]
        frame_two = refreshed.loc[frame_values.eq(2)].iloc[0]
        self.assertEqual(frame_one["review_state"], "Confirmed")
        self.assertEqual(float(frame_one["manual_x_aligned_px"]), 11)
        self.assertEqual(float(frame_two["manual_x_aligned_px"]), 99)

    def test_manual_only_transition_blends_away_from_detected_anchor(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(
            work,
            "bee-target",
            [1, 2, 3],
            position_source="detected",
            transition_frames=2,
        )
        final_rows = bound.working_df[
            pd.to_numeric(bound.working_df["track_id"], errors="coerce").eq(
                bound.transaction.final_track_id
            )
        ].sort_values("frame")
        frame_two_x = float(final_rows.loc[final_rows["frame"].eq(2), "x"].iloc[0])
        frame_three_x = float(final_rows.loc[final_rows["frame"].eq(3), "x"].iloc[0])
        self.assertEqual(frame_two_x, 12)
        self.assertGreater(frame_three_x, 12)
        self.assertLess(frame_three_x, 15)

    def test_source_uid_is_authoritative_when_dataframe_order_changes(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        row = candidates().iloc[[0]].copy()
        row["source_uid"] = "a5"
        row["det_row_id"] = 0
        row["manual_frame_aligned"] = 5
        model.set_candidates(row, work)
        result = model.bind(work, "bee-target", [5])
        self.assertNotIn("a5", set(result.working_df["_review_uid"]))
        self.assertIn("a1", set(result.working_df["_review_uid"]))
        self.assertEqual(result.transaction.source_uids, ["a5"])

    def test_det_row_id_fallback_is_disabled_after_final_rows_exist(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1])
        incoming = candidates().iloc[[1]].copy()
        incoming["source_uid"] = ""
        incoming["det_row_id"] = 0
        model.set_candidates(incoming, bound.working_df)
        self.assertEqual(str(model.candidates.iloc[0]["source_uid"]), "")

    def test_recovered_state_can_unbind_and_restore_exact_source(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2])
        restored_model = ManualBindingModel.from_state(model.to_state())
        unbound = restored_model.unbind(bound.working_df, "bee-target", [1, 2])
        self.assertTrue({"a1", "a2"}.issubset(set(unbound.working_df["_review_uid"])))
        self.assertFalse(
            unbound.working_df["_bind_derived"].fillna(False).astype(bool).any()
        )

    def test_finalize_never_locks_when_audit_contains_errors(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        issues = model.finalize(work, "bee-target", allow_warnings=True)
        self.assertTrue(any(issue.severity == "error" for issue in issues))
        self.assertFalse(model.review_locked)

    def test_synchronize_clears_modified_flag_after_reverted_rows(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1])
        transaction = bound.transaction
        modified = model.mark_working_rows_modified(
            bound.working_df,
            transaction_ids=[transaction.transaction_id],
        )
        model.synchronize_working_state(modified)
        self.assertTrue(transaction.modified)
        reverted = modified.copy()
        reverted.loc[
            reverted["_bind_transaction_id"].eq(transaction.transaction_id),
            "_bind_modified",
        ] = False
        model.synchronize_working_state(reverted)
        self.assertFalse(transaction.modified)

    def test_manual_only_binding_round_trip_unbinds_without_source(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        manual_only = candidates().iloc[[2]].copy()
        model.set_candidates(manual_only, work)
        bound = model.bind(work, "bee-target", [3])
        self.assertEqual(bound.consumed_count, 0)
        self.assertEqual(bound.manual_only_count, 1)
        unbound = model.unbind(bound.working_df, "bee-target", [3])
        self.assertEqual(unbound.restored_count, 0)
        self.assertEqual(unbound.removed_count, 1)

    def test_explicit_auto_id_binds_when_manual_point_is_missing(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(pd.DataFrame(), work)

        bound = model.bind(
            work,
            "bee-target",
            [5],
            source_track_id=9,
            manual_class="bee",
        )

        created = bound.working_df.loc[
            bound.working_df["_bind_transaction_id"].eq(
                bound.transaction.transaction_id
            )
        ]
        self.assertEqual(bound.consumed_count, 1)
        self.assertEqual(bound.manual_only_count, 0)
        self.assertEqual(set(created["frame"]), {5})
        self.assertEqual(set(created["_bind_source_uid"]), {"a5"})

    def test_same_manual_track_can_resolve_its_consumed_candidate_source(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        extension = candidates().iloc[[0]].copy()
        extension["manual_frame_aligned"] = 4
        extension["manual_x_aligned_px"] = float("nan")
        extension["manual_y_aligned_px"] = float("nan")
        extension["det_row_id"] = 0
        extension["detection_track_id"] = 1
        model.set_candidates(extension, work)
        source = model.ensure_working_columns(
            work.loc[work["_review_uid"].eq("a1")]
        )
        source["_consumed_manual_track"] = "bee-target"
        source["_consumed_transaction_id"] = "prior"
        source["_consumed_frame"] = 4
        model.consumed_sources = source.copy()
        without_source = work.loc[~work["_review_uid"].eq("a1")].copy()

        result = model.bind(
            without_source,
            "bee-target",
            [4],
            source_track_id=1,
        )

        created = result.working_df.loc[
            result.working_df["_bind_transaction_id"].eq(
                result.transaction.transaction_id
            )
        ]
        self.assertEqual(len(created), 1)
        self.assertEqual(str(created.iloc[0]["_bind_source_uid"]), "a1")
        self.assertFalse(bool(created.iloc[0]["_bind_manual_only"]))

    def test_explicit_displayed_candidate_recovers_consumed_source_without_candidate_row(
        self,
    ) -> None:
        model = ManualBindingModel()
        work = working_rows()
        source = model.ensure_working_columns(
            work.loc[work["_review_uid"].eq("a1")]
        )
        source["_consumed_manual_track"] = "bee-target"
        source["_consumed_transaction_id"] = "prior"
        source["_consumed_frame"] = 4
        model.consumed_sources = source.copy()
        model.set_candidates(pd.DataFrame(), work)
        without_source = work.loc[~work["_review_uid"].eq("a1")].copy()

        result = model.bind(
            without_source,
            "bee-target",
            [4],
            source_track_id=1,
            manual_class="bee",
        )

        created = result.working_df.loc[
            result.working_df["_bind_transaction_id"].eq(
                result.transaction.transaction_id
            )
        ]
        self.assertEqual(len(created), 1)
        self.assertEqual(str(created.iloc[0]["_bind_source_uid"]), "a1")
        self.assertEqual(result.consumed_count, 1)

    def test_manual_point_map_creates_manual_only_without_candidate_row(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(pd.DataFrame(), work)

        bound = model.bind(
            work,
            "bee-target",
            [4],
            manual_points={4: {"x": 21.0, "y": 31.0, "class": "bee"}},
            manual_class="bee",
        )

        created = bound.working_df.loc[
            bound.working_df["_bind_transaction_id"].eq(
                bound.transaction.transaction_id
            )
        ]
        self.assertEqual(bound.consumed_count, 0)
        self.assertEqual(bound.manual_only_count, 1)
        self.assertEqual(float(created.iloc[0]["x"]), 21.0)
        self.assertEqual(float(created.iloc[0]["y"]), 31.0)

    def test_unbind_candidate_becomes_persistent_manual_only(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0]], work)

        result = model.unbind(work, "bee-target", [1])

        self.assertEqual(result.removed_count, 0)
        row = model.candidate_rows("bee-target", [1]).iloc[0]
        self.assertEqual(row["review_state"], "")
        self.assertEqual(row["match_status"], "manual_only")
        self.assertTrue(pd.isna(row["detection_track_id"]))
        self.assertIsNone(model._candidate_for_frame("bee-target", 1))

        restored = ManualBindingModel.from_state(model.to_state())
        restored.set_candidates(candidates().iloc[[0]], work)
        restored_row = restored.candidate_rows("bee-target", [1]).iloc[0]
        self.assertEqual(restored_row["match_status"], "manual_only")
        self.assertIsNone(restored._candidate_for_frame("bee-target", 1))

    def test_missing_final_row_does_not_leave_phantom_already_bound_frame(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0]], work)
        first = model.bind(work, "bee-target", [1])
        missing_final = first.working_df.loc[
            ~first.working_df["_bind_transaction_id"].eq(
                first.transaction.transaction_id
            )
        ].copy()

        rebound = model.bind(
            missing_final,
            "bee-target",
            [1],
            manual_points={1: {"x": 11.0, "y": 21.0, "class": "bee"}},
            manual_class="bee",
        )

        self.assertEqual(rebound.created_count, 1)

    def test_manual_only_final_row_recovers_class_from_manual_identity(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        manual_only = candidates().iloc[[2]].copy()
        manual_only["manual_track_name"] = "hornet"
        manual_only["class"] = ""
        manual_only["manual_class"] = ""
        model.set_candidates(manual_only, work)

        bound = model.bind(work, "hornet", [3])
        created = bound.working_df.loc[
            bound.working_df["_bind_transaction_id"].eq(
                bound.transaction.transaction_id
            )
        ]

        self.assertEqual(created.iloc[0]["class"], "hornet")

    def test_candidate_and_manual_only_have_distinct_review_states(self) -> None:
        model = ManualBindingModel()
        model.set_candidates(candidates(), working_rows())
        frames = pd.to_numeric(
            model.candidates["manual_frame_aligned"],
            errors="coerce",
        ).round().astype("Int64")
        self.assertEqual(
            model.candidates.loc[frames.eq(1), "review_state"].iloc[0],
            "Candidate",
        )
        self.assertEqual(
            model.candidates.loc[frames.eq(3), "review_state"].iloc[0],
            "",
        )

    def test_finalize_requires_manual_only_frames_to_be_reviewed(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        manual_only = candidates().iloc[[2]].copy()
        model.set_candidates(manual_only, work)

        issues = model.finalize(work, "bee-target")

        self.assertIn(
            "manual_only_unreviewed",
            {issue.code for issue in issues},
        )
        self.assertFalse(model.is_track_finalized("bee-target"))

    def test_audit_lists_each_pending_candidate_and_manual_only_segment(self) -> None:
        model = ManualBindingModel()
        rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-target",
                    "manual_frame_aligned": frame,
                    "manual_x_aligned_px": 10 + frame,
                    "manual_y_aligned_px": 20 + frame,
                    "class": "bee",
                    "source_uid": f"a{frame}" if matched else "",
                    "detection_track_id": 1 if matched else pd.NA,
                    "match_status": "matched" if matched else "manual_fill",
                }
                for frame, matched in (
                    (1, True),
                    (2, True),
                    (4, True),
                    (6, False),
                    (7, False),
                )
            ]
        )
        model.set_candidates(rows, working_rows())

        issues = model.audit(working_rows(), "bee-target")
        candidate_issues = [issue for issue in issues if issue.code == "candidate"]
        manual_only_issues = [
            issue for issue in issues if issue.code == "manual_only_unreviewed"
        ]

        self.assertEqual(
            [issue.frame_ranges for issue in candidate_issues],
            [[(1, 2)], [(4, 4)]],
        )
        self.assertTrue(all(issue.auto_track_id == 1 for issue in candidate_issues))
        self.assertEqual(
            [issue.frame_ranges for issue in manual_only_issues],
            [[(6, 7)]],
        )

    def test_reject_turns_range_manual_only_and_round_trips(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-target",
                    "manual_frame_aligned": 1,
                    "manual_x_aligned_px": 11,
                    "manual_y_aligned_px": 21,
                    "class": "bee",
                    "source_uid": "a1",
                    "detection_track_id": 1,
                    "match_status": "matched",
                    "candidate_score": 1.0,
                },
                {
                    "manual_track_name": "bee-target",
                    "manual_frame_aligned": 1,
                    "manual_x_aligned_px": 11,
                    "manual_y_aligned_px": 21,
                    "class": "bee",
                    "source_uid": "a2",
                    "detection_track_id": 1,
                    "match_status": "matched",
                    "candidate_score": 2.0,
                },
            ]
        )
        model.set_candidates(rows, work)
        model.reject("bee-target", [1])
        self.assertIsNone(model._candidate_for_frame("bee-target", 1))
        self.assertIn(1, model.manual_only_frames["bee-target"])
        restored = ManualBindingModel.from_state(model.to_state())
        self.assertEqual(restored.rejected_for("bee-target", 1), {"a1"})
        self.assertIsNone(restored._candidate_for_frame("bee-target", 1))

    def test_reject_auto_id_applies_to_every_requested_frame_and_round_trips(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-target",
                    "manual_frame_aligned": frame,
                    "manual_x_aligned_px": 10 + frame,
                    "manual_y_aligned_px": 20 + frame,
                    "class": "bee",
                    "source_uid": f"source-{frame}-{auto_id}",
                    "detection_track_id": auto_id,
                    "match_status": "matched",
                    "candidate_score": score,
                }
                for frame in (1, 2, 3)
                for auto_id, score in ((1, 1.0), (9, 2.0))
            ]
        )
        model.set_candidates(rows, work)

        model.reject("bee-target", [1, 2, 3], auto_track_id=1)

        for frame in (1, 2, 3):
            self.assertIsNone(model._candidate_for_frame("bee-target", frame))
            self.assertEqual(model.rejected_auto_ids_for("bee-target", frame), {1})
            self.assertIn(frame, model.manual_only_frames["bee-target"])
        restored = ManualBindingModel.from_state(model.to_state())
        self.assertEqual(restored.rejected_auto_ids_for("bee-target", 2), {1})

    def test_finalize_is_independent_per_manual_track(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        rows = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-target",
                    "manual_frame_aligned": 1,
                    "manual_x_aligned_px": 11,
                    "manual_y_aligned_px": 21,
                    "class": "bee",
                    "source_uid": "a1",
                    "detection_track_id": 1,
                    "match_status": "matched",
                },
                {
                    "manual_track_name": "bee-other",
                    "manual_frame_aligned": 2,
                    "manual_x_aligned_px": 13,
                    "manual_y_aligned_px": 23,
                    "class": "bee",
                    "source_uid": "a2",
                    "detection_track_id": 1,
                    "match_status": "matched",
                },
            ]
        )
        model.set_candidates(rows, work)
        first = model.bind(work, "bee-target", [1])
        second = model.bind(first.working_df, "bee-other", [2])
        self.assertEqual(
            model.finalize(second.working_df, "bee-target"),
            [],
        )
        self.assertTrue(model.is_track_finalized("bee-target"))
        self.assertFalse(model.is_track_finalized("bee-other"))
        with self.assertRaisesRegex(RuntimeError, "finalized"):
            model.unbind(second.working_df, "bee-target", [1])
        result = model.unbind(second.working_df, "bee-other", [2])
        self.assertEqual(result.restored_count, 1)

    def test_audit_rejects_missing_consumed_source_snapshot(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2, 3])
        model.consumed_sources = model.consumed_sources.iloc[1:].copy()
        issues = model.audit(bound.working_df)
        self.assertIn("missing_consumed_source", {issue.code for issue in issues})

    def test_audit_rejects_unknown_consumed_source_transaction(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2, 3])
        model.consumed_sources.loc[
            model.consumed_sources.index[0],
            "_consumed_transaction_id",
        ] = "bind:unknown"
        issues = model.audit(bound.working_df)
        self.assertIn(
            "invalid_consumed_transaction",
            {issue.code for issue in issues},
        )

    def test_audit_required_frames_excludes_optional_before_after_frames(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        pending = candidates().iloc[[0, 1]].copy()
        pending.loc[pending.index[0], "manual_frame_aligned"] = 1
        pending.loc[pending.index[1], "manual_frame_aligned"] = 2
        pending["det_row_id"] = pd.NA
        pending["detection_track_id"] = pd.NA
        pending["source_uid"] = ""
        pending["match_status"] = "manual_fill"
        model.set_candidates(pending, work)

        issues = model.audit(
            work,
            "bee-target",
            required_frames={2},
        )

        self.assertEqual(
            [
                issue.frame_ranges
                for issue in issues
                if issue.code == "manual_only_unreviewed"
            ],
            [[(2, 2)]],
        )

    def test_reconcile_reconstructs_missing_transaction_from_saved_final_rows(
        self,
    ) -> None:
        source_model = ManualBindingModel()
        work = working_rows()
        source_model.set_candidates(candidates().iloc[[0]], work)
        bound = source_model.bind(work, "bee-target", [1])

        recovered = ManualBindingModel()
        snapshot = recovered.reconcile_working_state(bound.working_df)

        state = snapshot.state("bee-target", 1)
        self.assertIsNotNone(state)
        self.assertEqual(state.review_state, "Confirmed")
        self.assertEqual(len(recovered.transactions), 1)
        self.assertNotIn(
            "invalid_transaction",
            {
                issue.code
                for issue in recovered.audit(bound.working_df, "bee-target")
            },
        )

    def test_reconcile_uses_actual_final_rows_as_authoritative_ranges(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        bound = model.bind(work, "bee-target", [1, 2])
        frame_values = pd.to_numeric(bound.working_df["frame"], errors="coerce")
        edited = bound.working_df.loc[
            ~(
                bound.working_df["_bind_transaction_id"].astype(str).eq(
                    bound.transaction.transaction_id
                )
                & frame_values.eq(2)
            )
        ].copy()

        snapshot = model.reconcile_working_state(edited)

        transaction = model.transactions[bound.transaction.transaction_id]
        self.assertEqual(transaction.frame_ranges, [(1, 1)])
        self.assertEqual(snapshot.state("bee-target", 1).review_state, "Confirmed")
        self.assertNotEqual(
            snapshot.state("bee-target", 2).review_state,
            "Confirmed",
        )
        released = model.candidates.loc[
            pd.to_numeric(
                model.candidates["manual_frame_aligned"], errors="coerce"
            ).eq(2)
        ].iloc[0]
        self.assertEqual(released["review_state"], "Candidate")
        self.assertEqual(released["match_status"], "matched")
        self.assertEqual(str(released["source_uid"]), "a2")
        self.assertEqual(int(released["detection_track_id"]), 1)

    def test_rebinding_own_final_id_reuses_uid_without_duplicate_rows(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates(), work)
        first = model.bind(work, "bee-target", [1])
        final_id = first.transaction.final_track_id
        first_final = first.working_df.loc[
            pd.to_numeric(first.working_df["track_id"], errors="coerce").eq(
                final_id
            )
            & pd.to_numeric(first.working_df["frame"], errors="coerce").eq(1)
        ]
        original_uid = str(first_final.iloc[0]["_review_uid"])

        second = model.bind(
            first.working_df,
            "bee-target",
            [1],
            source_track_id=final_id,
        )
        final_rows = second.working_df.loc[
            pd.to_numeric(second.working_df["track_id"], errors="coerce").eq(
                final_id
            )
            & pd.to_numeric(second.working_df["frame"], errors="coerce").eq(1)
        ]

        self.assertEqual(len(final_rows), 1)
        self.assertEqual(str(final_rows.iloc[0]["_review_uid"]), original_uid)
        self.assertEqual(
            str(final_rows.iloc[0]["_bind_transaction_id"]),
            second.transaction.transaction_id,
        )
        self.assertFalse(
            model.transactions[first.transaction.transaction_id].effective
        )

    def test_bind_repairs_candidate_uid_replaced_by_edit(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0]], work)
        model.candidates.loc[:, "source_uid"] = "removed-by-edit"
        edited = work.copy()
        edited.loc[edited["_review_uid"].eq("a1"), "_review_uid"] = "a1-edited"

        result = model.bind(edited, "bee-target", [1])

        final_row = result.working_df.loc[
            result.working_df["_bind_derived"].fillna(False).astype(bool)
        ].iloc[0]
        self.assertEqual(str(final_row["_bind_source_uid"]), "a1-edited")
        self.assertEqual(
            str(model.candidates.iloc[0]["source_uid"]),
            "a1-edited",
        )

    def test_bind_repairs_stale_uid_from_same_owner_consumed_source(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        candidate = candidates().iloc[[1]].copy()
        candidate["manual_x_aligned_px"] = pd.Series(
            [float("nan")],
            index=candidate.index,
            dtype=float,
        )
        candidate["manual_y_aligned_px"] = pd.Series(
            [float("nan")],
            index=candidate.index,
            dtype=float,
        )
        candidate.loc[:, "detection_frame"] = 1
        current = work.loc[~work["_review_uid"].isin(["a1", "a2"])].copy()
        model.set_candidates(candidate, current)
        model.candidates.loc[:, "source_uid"] = "stale-after-bind"
        consumed = work.loc[work["_review_uid"].eq("a1")].copy()
        consumed["_consumed_frame"] = 2
        consumed["_consumed_manual_track"] = "bee-target"
        consumed["_consumed_transaction_id"] = "bind:previous"
        model.consumed_sources = consumed

        result = model.bind(
            current,
            "bee-target",
            [2],
            source_track_id=1,
        )

        final_row = result.working_df.loc[
            result.working_df["_bind_derived"].fillna(False).astype(bool)
        ].iloc[0]
        self.assertEqual(str(final_row["_bind_source_uid"]), "a1")
        self.assertEqual(int(final_row["frame"]), 2)

    def test_bind_uses_visible_candidate_snapshot_after_source_is_gone(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        candidate = candidates().iloc[[0]].copy()
        candidate["source_uid"] = "source-replaced-after-edit"
        candidate["matched_frame"] = 1
        candidate["matched_x_px"] = 10.0
        candidate["matched_y_px"] = 20.0
        candidate["matched_detection_class"] = "bee"
        candidate["manual_x_aligned_px"] = float("nan")
        candidate["manual_y_aligned_px"] = float("nan")
        current = work.loc[~work["_review_uid"].eq("a1")].copy()
        model.set_candidates(candidate, current)

        result = model.bind(
            current,
            "bee-target",
            [1],
            source_track_id=1,
            candidate_hints={1: model.candidates.iloc[0].to_dict()},
        )

        final_row = result.working_df.loc[
            result.working_df["_bind_derived"].fillna(False).astype(bool)
        ].iloc[0]
        self.assertEqual(int(final_row["frame"]), 1)
        self.assertEqual(float(final_row["x"]), 10.0)
        self.assertEqual(float(final_row["y"]), 20.0)
        self.assertFalse(bool(final_row["_bind_manual_only"]))
        self.assertEqual(str(final_row["_bind_source_uid"]), "")

    def test_explicit_candidate_snapshot_survives_source_consumed_by_other(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        candidate = candidates().iloc[[0]].copy()
        model.set_candidates(candidate, work)
        visible = model.candidates.iloc[0].to_dict()
        current = work.loc[~work["_review_uid"].eq("a1")].copy()
        consumed = work.loc[work["_review_uid"].eq("a1")].copy()
        consumed["_consumed_frame"] = 1
        consumed["_consumed_manual_track"] = "another-manual-track"
        consumed["_consumed_transaction_id"] = "bind:other"
        model.consumed_sources = consumed

        result = model.bind(
            current,
            "bee-target",
            [1],
            source_track_id=1,
            candidate_hints={1: visible},
        )

        final_row = result.working_df.loc[
            result.working_df["_bind_derived"].fillna(False).astype(bool)
        ].iloc[0]
        self.assertEqual(int(final_row["frame"]), 1)
        self.assertEqual(int(final_row["_bind_source_track_id"]), 1)
        self.assertEqual(int(final_row["manual_binding_source_track_id"]), 1)
        self.assertEqual(str(final_row["_bind_source_uid"]), "")

    def test_explicit_table_hint_ignores_stale_candidate_review_fields(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        candidate = candidates().iloc[[0]].copy()
        model.set_candidates(candidate, work)
        visible = model.candidates.iloc[0].to_dict()
        visible["source_uid"] = "source-removed-by-neighbouring-bind"
        visible["review_state"] = ""
        visible["match_status"] = "manual_only"
        current = work.loc[~work["_review_uid"].eq("a1")].copy()

        result = model.bind(
            current,
            "bee-target",
            [1],
            source_track_id=1,
            candidate_hints={1: visible},
        )

        final_row = result.working_df.loc[
            result.working_df["_bind_derived"].fillna(False).astype(bool)
        ].iloc[0]
        self.assertEqual(int(final_row["frame"]), 1)
        self.assertEqual(int(final_row["_bind_source_track_id"]), 1)
        self.assertFalse(bool(final_row["_bind_manual_only"]))

    def test_explicit_hint_falls_back_to_matched_geometry_when_snapshot_is_nan(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0]], work)
        visible = model.candidates.iloc[0].to_dict()
        current = work.loc[~work["_review_uid"].eq("a1")].copy()
        for key in (
            "_candidate_source_x",
            "_candidate_source_y",
            "_candidate_source_w",
            "_candidate_source_h",
        ):
            visible[key] = float("nan")
        visible["matched_x_px"] = 17.0
        visible["matched_y_px"] = 27.0
        visible["source_uid"] = "source-replaced-after-table-render"

        result = model.bind(
            current,
            "bee-target",
            [1],
            source_track_id=1,
            candidate_hints={1: visible},
        )

        final_row = result.working_df.loc[
            result.working_df["_bind_derived"].fillna(False).astype(bool)
        ].iloc[0]
        self.assertEqual(float(final_row["x"]), 17.0)
        self.assertEqual(float(final_row["y"]), 27.0)
        self.assertFalse(bool(final_row["_bind_manual_only"]))

    def test_explicit_candidate_with_missing_source_uses_current_manual_point(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0]], work)
        visible = model.candidates.iloc[0].to_dict()
        current = work.loc[~work["_review_uid"].eq("a1")].copy()
        for key in (
            "_candidate_source_x",
            "_candidate_source_y",
            "matched_x_px",
            "matched_y_px",
            "manual_x_aligned_px",
            "manual_y_aligned_px",
        ):
            visible[key] = float("nan")
        visible["source_uid"] = "source-no-longer-exists"

        result = model.bind(
            current,
            "bee-target",
            [1],
            source_track_id=1,
            candidate_hints={1: visible},
            manual_points={1: {"x": 31.0, "y": 41.0, "class": "bee"}},
        )

        final_row = result.working_df.loc[
            result.working_df["_bind_derived"].fillna(False).astype(bool)
        ].iloc[0]
        self.assertEqual(float(final_row["x"]), 31.0)
        self.assertEqual(float(final_row["y"]), 41.0)
        self.assertTrue(bool(final_row["_bind_manual_only"]))

    def test_ignored_frame_ranges_round_trip_compactly(self) -> None:
        encoded = encode_ignored_frame_ranges(
            {
                "bee-target": {1, 2, 3, 8},
                "hornet": {11, 12},
            }
        )
        self.assertEqual(
            decode_ignored_frame_ranges(encoded),
            {
                "bee-target": {1, 2, 3, 8},
                "hornet": {11, 12},
            },
        )
        self.assertIn('"bee-target":[[1,3],[8,8]]', encoded)

    def test_local_match_omission_preserves_resolution_gap_candidate(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        current = candidates().iloc[[0, 1]].copy()
        current.loc[current.index[1], "match_status"] = "matched_auto_extension"
        model.set_candidates(current, work)
        model.mark_candidates_stale(frames=[1, 2])
        incoming = candidates().iloc[[0]].copy()

        refreshed = model.replace_unbound_candidates(
            incoming,
            work,
            manual_track_names={"bee-target"},
            frames={1, 2},
        )

        refreshed_frames = set(
            pd.to_numeric(
                refreshed["manual_frame_aligned"], errors="coerce"
            ).dropna().astype(int)
        )
        self.assertEqual(refreshed_frames, {1, 2})
        preserved = refreshed.loc[
            pd.to_numeric(
                refreshed["manual_frame_aligned"], errors="coerce"
            ).eq(2)
        ].iloc[0]
        self.assertEqual(str(preserved["review_state"]), "Stale")
        self.assertEqual(
            model.view_snapshot.state("bee-target", 2).candidate_auto_id,
            1,
        )

    def test_confirmed_range_can_rebind_directly_to_another_auto_id(self) -> None:
        model = ManualBindingModel()
        work = pd.concat(
            [
                working_rows(),
                pd.DataFrame(
                    [
                        {
                            "frame": 1,
                            "track_id": 7,
                            "class": "bee",
                            "x": 30,
                            "y": 40,
                            "w": 9,
                            "h": 11,
                            "_review_uid": "b1",
                        }
                    ]
                ),
            ],
            ignore_index=True,
        )
        model.set_candidates(candidates().iloc[[0]], work)
        first = model.bind(work, "bee-target", [1])

        rebound = model.bind(
            first.working_df,
            "bee-target",
            [1],
            source_track_id=7,
            replace_existing=True,
        )

        final_rows = rebound.working_df.loc[
            rebound.working_df["_bind_derived"].fillna(False).astype(bool)
            & pd.to_numeric(
                rebound.working_df["frame"], errors="coerce"
            ).eq(1)
        ]
        self.assertEqual(len(final_rows), 1)
        self.assertEqual(str(final_rows.iloc[0]["_bind_source_uid"]), "b1")
        self.assertEqual(int(final_rows.iloc[0]["_bind_source_track_id"]), 7)
        self.assertEqual(
            int(final_rows.iloc[0]["manual_binding_source_track_id"]),
            7,
        )
        rebound_state = model.view_snapshot.state("bee-target", 1)
        self.assertIsNotNone(rebound_state)
        self.assertEqual(rebound_state.review_state, "Confirmed")
        self.assertEqual(rebound_state.candidate_auto_id, 7)
        self.assertIn("a1", set(rebound.working_df["_review_uid"].astype(str)))

    def test_force_manual_only_ignores_stale_candidate(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0]], work)

        result = model.bind(
            work,
            "bee-target",
            [1],
            manual_points={
                1: {"x": 80.0, "y": 90.0, "class": "bee"}
            },
            force_manual_only_frames=[1],
        )

        final_row = result.working_df.loc[
            result.working_df["_bind_derived"].fillna(False).astype(bool)
        ].iloc[0]
        self.assertTrue(bool(final_row["_bind_manual_only"]))
        self.assertTrue(pd.isna(final_row["_bind_source_track_id"]))
        self.assertAlmostEqual(float(final_row["x"]), 80.0)
        self.assertAlmostEqual(float(final_row["y"]), 90.0)

    def test_fresh_candidate_refresh_cannot_downgrade_existing_final_row(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0]], work)
        bound = model.bind(work, "bee-target", [1])

        incoming = candidates().iloc[[0]].copy()
        incoming["detection_track_id"] = 9
        incoming["source_uid"] = "a5"
        model.set_candidates(incoming, bound.working_df)

        state = model.view_snapshot.state("bee-target", 1)
        self.assertIsNotNone(state)
        self.assertEqual(state.review_state, "Confirmed")
        self.assertEqual(
            state.candidate_auto_id,
            int(
                bound.working_df.loc[
                    bound.working_df["_bind_derived"].fillna(False).astype(bool),
                    "_bind_source_track_id",
                ].iloc[0]
            ),
        )

    def test_stale_manual_only_override_cannot_hide_existing_final_row(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0]], work)
        bound = model.bind(work, "bee-target", [1])
        model.manual_only_frames.setdefault("bee-target", set()).add(1)

        model.set_candidates(
            candidates().iloc[[0]].assign(detection_track_id=9),
            bound.working_df,
        )

        state = model.view_snapshot.state("bee-target", 1)
        self.assertIsNotNone(state)
        self.assertEqual(state.review_state, "Confirmed")
        self.assertEqual(state.mode, "detected")
        self.assertNotIn(1, model.manual_only_frames.get("bee-target", set()))

    def test_scoped_later_bind_preserves_earlier_confirmed_state(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0, 1]], work)
        first = model.bind(work, "bee-target", [1])

        second = model.bind(first.working_df, "bee-target", [2])

        first_state = model.view_snapshot.state("bee-target", 1)
        second_state = model.view_snapshot.state("bee-target", 2)
        self.assertIsNotNone(first_state)
        self.assertIsNotNone(second_state)
        self.assertEqual(first_state.review_state, "Confirmed")
        self.assertEqual(first_state.mode, "detected")
        self.assertEqual(second_state.review_state, "Confirmed")
        self.assertEqual(second_state.mode, "detected")

    def test_scoped_unbind_does_not_downgrade_other_confirmed_frames(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        model.set_candidates(candidates().iloc[[0, 1]], work)
        bound = model.bind(work, "bee-target", [1, 2])

        result = model.unbind(bound.working_df, "bee-target", [2])

        first_state = model.view_snapshot.state("bee-target", 1)
        second_state = model.view_snapshot.state("bee-target", 2)
        self.assertIsNotNone(first_state)
        self.assertIsNotNone(second_state)
        self.assertEqual(first_state.review_state, "Confirmed")
        self.assertEqual(first_state.mode, "detected")
        self.assertEqual(second_state.review_state, "")
        self.assertEqual(second_state.mode, "manual_only")
        remaining_final_frames = set(
            pd.to_numeric(
                result.working_df.loc[
                    result.working_df["_bind_derived"].fillna(False).astype(bool),
                    "frame",
                ],
                errors="coerce",
            )
            .dropna()
            .round()
            .astype(int)
            .tolist()
        )
        self.assertEqual(remaining_final_frames, {1})

    def test_manual_only_actual_position_does_not_change_policy_to_manual(self) -> None:
        model = ManualBindingModel()
        work = working_rows()
        manual_only = candidates().iloc[[2]].copy()
        manual_only["position_source_policy"] = "detected"
        model.set_candidates(manual_only, work)

        result = model.bind(
            work,
            "bee-target",
            [3],
            position_source="detected",
        )
        state = model.view_snapshot.state("bee-target", 3)

        self.assertIsNotNone(state)
        self.assertEqual(state.mode, "manual_only")
        self.assertIsNone(state.candidate_auto_id)
        self.assertEqual(state.position_source, "detected")
        self.assertEqual(result.transaction.position_source, "detected")

    def test_legacy_bound_states_migrate_to_confirmed_states(self) -> None:
        model = ManualBindingModel()
        model.set_candidates(candidates(), working_rows())
        state = model.to_state()
        state["candidates"].loc[
            state["candidates"].index[0], "review_state"
        ] = "Bound"
        state["candidates"].loc[
            state["candidates"].index[1], "review_state"
        ] = "Bound · Modified"

        restored = ManualBindingModel.from_state(state)

        self.assertEqual(
            restored.candidates.loc[0, "review_state"],
            "Confirmed",
        )
        self.assertEqual(
            restored.candidates.loc[1, "review_state"],
            "Confirmed · Modified",
        )


    def test_atomic_candidate_range_rejects_partial_geometry(self) -> None:
        model = ManualBindingModel()
        work = model.ensure_working_columns(
            pd.DataFrame(
                [
                    {
                        "frame": 1,
                        "track_id": 7,
                        "class": "bee",
                        "x": 10.0,
                        "y": 20.0,
                        "w": 30.0,
                        "h": 40.0,
                    }
                ]
            )
        )
        source_uid = str(work.iloc[0]["_review_uid"])
        hints = {
            1: {
                "manual_track_name": "bee-target",
                "manual_frame_aligned": 1,
                "detection_track_id": 7,
                "source_uid": source_uid,
                "class": "bee",
                "matched_x_px": 10.0,
                "matched_y_px": 20.0,
                "matched_w_px": 30.0,
                "matched_h_px": 40.0,
            },
            2: {
                "manual_track_name": "bee-target",
                "manual_frame_aligned": 2,
                "detection_track_id": 7,
                "source_uid": "missing",
                "class": "bee",
            },
        }

        with self.assertRaisesRegex(ValueError, "complete range"):
            model.bind(
                work,
                "bee-target",
                [1, 2],
                candidate_hints=hints,
                atomic_candidate_frames=[1, 2],
            )


if __name__ == "__main__":
    unittest.main()
