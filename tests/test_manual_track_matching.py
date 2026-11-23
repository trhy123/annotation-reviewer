from __future__ import annotations

import unittest

import pandas as pd

from matching.manual_track_matching import ManualAlignment, match_manual_tracks


class ManualTrackMatchingTests(unittest.TestCase):
    def test_video_calibration_uses_a_literal_or_frame_marker(self):
        from matching.manual_track_matching import resolve_video_alignment_frame

        metadata = {
            'capture_frame': 80, 'analysis_start_frame': 10,
            'marker_types': [{'key': 'reference', 'kind': 'frame'}],
            'markers': {'reference': 26},
        }
        for expression, expected in (('', 80), ('34', 34), ('${analysis_start_frame}', 10), ('${reference}', 26)):
            with self.subTest(expression=expression):
                self.assertEqual(resolve_video_alignment_frame({**metadata, 'trk_video_reference': expression}), expected)
        with self.assertRaisesRegex(ValueError, 'Frame marker'):
            resolve_video_alignment_frame({**metadata, 'trk_video_reference': '${origin}'})
        with self.assertRaisesRegex(ValueError, 'not set'):
            resolve_video_alignment_frame({**metadata, 'trk_video_reference': '${analysis_end_frame}'})

        from pathlib import Path
        from unittest.mock import patch
        from matching.manual_track_matching import prepare_manual_tracks
        with patch('matching.manual_track_matching.load_manual_tracks_csv', return_value=self.manual_point()):
            prepared = prepare_manual_tracks(Path('track.csv'), pd.DataFrame(),
                {**metadata, 'trk_video_reference': '${reference}', 'trk_capture_frame': 10},
                scale_px_per_cm=0, detection_fps=25)
        self.assertEqual(prepared.tracks[0]['manual_frame_in_video'].tolist(), [26])

    def test_matching_honors_cancellation_before_and_during_lookup(self):
        from concurrent.futures import CancelledError
        from matching.manual_track_matching import build_class_frame_lookup
        detections = pd.DataFrame([dict(frame=f, track_id=1, x=100., y=120., w=20., h=24., **{'class':'bee'})
                                   for f in range(1,130)])
        with self.assertRaises(CancelledError):
            match_manual_tracks(detections,[self.manual_point()],ManualAlignment(),50.,cancelled=lambda:True)
        calls = []
        def cancelled():
            calls.append(1)
            return len(calls) == 2
        with self.assertRaises(CancelledError):
            build_class_frame_lookup(detections,'bee',cancelled=cancelled)
        self.assertEqual(len(calls),2)

    def test_matching_process_returns_expected_rows_and_rejects_cancelled_results(self):
        from concurrent.futures import CancelledError
        from pathlib import Path
        from threading import Timer
        from matching.manual_track_matching import ManualTrackBundle
        from workers.matching import ManualTaskWorker, _match_manual_tracks_in_process
        detections = pd.DataFrame([dict(frame=10,track_id=7,_review_uid='source',x=100.,y=120.,w=20.,h=24.,**{'class':'bee'})])
        alignment = ManualAlignment()
        bundle = ManualTrackBundle(Path('manual.csv'),pd.DataFrame(),[self.manual_point()],alignment,pd.DataFrame(),pd.DataFrame(),{})
        args = ('manual.csv',detections,{},50.,25.,alignment,bundle)
        worker = ManualTaskWorker()
        _,result,points = worker.run_process(_match_manual_tracks_in_process,args)
        self.assertEqual(result.iloc[0]['source_uid'],'source')
        self.assertIn(10,points)
        worker = ManualTaskWorker()
        timer = Timer(.05,worker.cancel)
        timer.start()
        try:
            with self.assertRaises(CancelledError):
                worker.run_process(_match_manual_tracks_in_process,args)
        finally:
            timer.join()
        self.assertTrue(worker._process_cancel.is_set())

    def test_reversed_flag_survives_numeric_dataframe_coercion(self):
        from matching.manual_track_matching import parse_bool_flag
        for value in (1,1.0,'1.0',True,'reversed'):
            self.assertTrue(parse_bool_flag(value))
        for value in (0,0.0,'0.0',False,'false',None):
            self.assertFalse(parse_bool_flag(value))

    @staticmethod
    def manual_point(name: str = "bee-target") -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "manual_track_name": name,
                    "manual_track_role": "victim_bee_manual",
                    "manual_detection_class": "bee",
                    "manual_track_index": 0,
                    "point_order": 0,
                    "manual_frame_in_video": 10,
                    "frame_reverse_abs": 10,
                    "x_px": 100.0,
                    "y_px": 120.0,
                    "manual_input_interpolated": 0,
                }
            ]
        )

    def test_match_carries_stable_source_uid_after_detection_filtering(self) -> None:
        detections = pd.DataFrame(
            [
                {
                    "_review_uid": "keep-this-source",
                    "frame": 10,
                    "track_id": 7,
                    "raw_track_id": 70,
                    "class": "bee",
                    "confidence": 0.9,
                    "x": 100.0,
                    "y": 120.0,
                    "w": 20.0,
                    "h": 24.0,
                }
            ],
            index=[42],
        )
        manual = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-target",
                    "manual_track_role": "victim_bee_manual",
                    "manual_detection_class": "bee",
                    "manual_track_index": 0,
                    "point_order": 0,
                    "manual_frame_in_video": 10,
                    "frame_reverse_abs": 10,
                    "x_px": 100.0,
                    "y_px": 120.0,
                    "manual_input_interpolated": 0,
                }
            ]
        )

        result = match_manual_tracks(
            detections,
            [manual],
            ManualAlignment(),
            scale_px_per_cm=50.0,
        )

        self.assertEqual(result.iloc[0]["source_uid"], "keep-this-source")
        self.assertEqual(int(result.iloc[0]["detection_track_id"]), 7)

    def test_match_never_crosses_manual_and_detection_class(self) -> None:
        detections = pd.DataFrame(
            [
                {
                    "_review_uid": "hornet-source",
                    "frame": 10,
                    "track_id": 2,
                    "raw_track_id": 20,
                    "class": "hornet",
                    "confidence": 0.95,
                    "x": 100.0,
                    "y": 120.0,
                    "w": 30.0,
                    "h": 40.0,
                }
            ]
        )
        manual = pd.DataFrame(
            [
                {
                    "manual_track_name": "bee-target",
                    "manual_track_role": "victim_bee_manual",
                    "manual_detection_class": "bee",
                    "manual_track_index": 0,
                    "point_order": 0,
                    "manual_frame_in_video": 10,
                    "frame_reverse_abs": 10,
                    "x_px": 100.0,
                    "y_px": 120.0,
                    "manual_input_interpolated": 0,
                }
            ]
        )

        result = match_manual_tracks(
            detections,
            [manual],
            ManualAlignment(),
            scale_px_per_cm=50.0,
        )

        self.assertEqual(result.iloc[0]["match_status"], "manual_fill")
        self.assertEqual(str(result.iloc[0]["source_uid"]), "")
        self.assertTrue(pd.isna(result.iloc[0]["detection_track_id"]))

    def test_match_prefers_own_existing_final_id_within_reasonable_distance(self) -> None:
        detections = pd.DataFrame(
            [
                {
                    "_review_uid": "ordinary",
                    "frame": 10,
                    "track_id": 7,
                    "class": "bee",
                    "x": 102.0,
                    "y": 120.0,
                    "w": 20.0,
                    "h": 24.0,
                },
                {
                    "_review_uid": "own-final",
                    "frame": 10,
                    "track_id": 99,
                    "class": "bee",
                    "x": 110.0,
                    "y": 120.0,
                    "w": 20.0,
                    "h": 24.0,
                    "_bind_derived": True,
                    "_bind_manual_track": "bee-target",
                },
            ]
        )

        result = match_manual_tracks(
            detections,
            [self.manual_point()],
            ManualAlignment(),
            scale_px_per_cm=50.0,
        )

        self.assertEqual(str(result.iloc[0]["source_uid"]), "own-final")
        self.assertEqual(int(result.iloc[0]["detection_track_id"]), 99)

    def test_match_excludes_final_id_owned_by_another_manual_track(self) -> None:
        detections = pd.DataFrame(
            [
                {
                    "_review_uid": "other-final",
                    "frame": 10,
                    "track_id": 99,
                    "class": "bee",
                    "x": 100.0,
                    "y": 120.0,
                    "w": 20.0,
                    "h": 24.0,
                    "_bind_derived": True,
                    "_bind_manual_track": "bee-other",
                },
                {
                    "_review_uid": "ordinary",
                    "frame": 10,
                    "track_id": 7,
                    "class": "bee",
                    "x": 106.0,
                    "y": 120.0,
                    "w": 20.0,
                    "h": 24.0,
                },
            ]
        )

        result = match_manual_tracks(
            detections,
            [self.manual_point()],
            ManualAlignment(),
            scale_px_per_cm=50.0,
        )

        self.assertEqual(str(result.iloc[0]["source_uid"]), "ordinary")
        self.assertEqual(int(result.iloc[0]["detection_track_id"]), 7)


if __name__ == "__main__":
    unittest.main()
