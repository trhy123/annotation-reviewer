from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import media.video_pts_index as video_pts_index
from media.video_pts_index import VideoPtsIndex


class VideoPtsIndexTests(unittest.TestCase):
    def test_frame_and_pts_mapping_supports_variable_frame_intervals(self) -> None:
        index = VideoPtsIndex(
            "video.mp4",
            (0.0, 0.040, 0.083, 0.121, 0.170),
            25.0,
            True,
        )
        self.assertAlmostEqual(index.frame_to_pts(4), 0.121)
        self.assertGreater(index.frame_to_seek_pts(4), index.frame_to_pts(4))
        self.assertLess(index.frame_to_seek_pts(4), index.frame_to_pts(5))
        self.assertEqual(index.pts_to_frame(0.120), 3)
        self.assertEqual(index.pts_to_frame(0.120, nearest=True), 4)
        self.assertEqual(index.pts_to_frame(99.0), 5)

    def test_seek_pts_stays_inside_last_frame_interval(self) -> None:
        index = VideoPtsIndex(
            "video.mp4",
            (0.0, 0.040, 0.080),
            25.0,
            True,
        )
        self.assertGreater(index.frame_to_seek_pts(3), 0.080)
        self.assertLess(index.frame_to_seek_pts(3), 0.120)

    def test_normalise_pts_fills_missing_values_and_removes_start_offset(self) -> None:
        pts = video_pts_index._normalise_pts(
            (4.0, None, 4.08),
            nominal_fps=25.0,
            expected_frames=4,
        )
        self.assertEqual(len(pts), 3)  # Estimated duration must not create pictures.
        self.assertAlmostEqual(pts[0], 0.0)
        self.assertAlmostEqual(pts[1], 0.04)
        self.assertAlmostEqual(pts[2], 0.08)

    def test_ffprobe_blank_separator_lines_are_not_frames(self) -> None:
        raw = video_pts_index._parse_ffprobe_pts(
            "0.000000\n0.040000\n\n0.080000,\n\nnot-a-frame\n0.120000\n"
        )

        self.assertEqual(raw, [0.0, 0.04, 0.08, 0.12])
        pts = video_pts_index._normalise_pts(
            raw,
            nominal_fps=25.0,
            expected_frames=4,
        )
        self.assertEqual(len(pts), 4)
        self.assertAlmostEqual(pts[-1], 0.12)

    def test_cache_key_changes_when_source_file_changes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "video.mp4"
            path.write_bytes(b"one")
            first = video_pts_index._source_signature(path, 0)
            path.write_bytes(b"a different payload")
            second = video_pts_index._source_signature(path, 0)
        self.assertNotEqual(first["size"], second["size"])
        self.assertNotEqual(
            video_pts_index._cache_path(first),
            video_pts_index._cache_path(second),
        )

    def test_regular_mp4_uses_sample_table_without_full_frame_decode(self):
        payload = {'streams': [{'codec_name': 'h264', 'nb_frames': '3', 'field_order': 'progressive'}],
                   'packets': [{'pts_time': '2.000', 'flags': 'K_'},
                               {'pts_time': '2.080', 'flags': '__'},
                               {'pts_time': '2.040', 'flags': '__'}]}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'regular.mp4'
            path.write_bytes(b'video')
            with patch.object(video_pts_index, '_cache_root', return_value=Path(folder)), patch.object(
                    video_pts_index, '_run_probe', return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), '')) as run:
                index = video_pts_index.load_or_build_video_pts_index(path, ffprobe_path='ffprobe', nominal_fps=25, expected_frames=3)
                self.assertEqual(index.frame_count, 3)
                self.assertEqual(index.raw_pts, (2., 2.04, 2.08))
                self.assertEqual(run.call_count, 1)

    def test_gap_or_damaged_packet_table_is_not_accepted_as_ordinal_index(self):
        payload = {'streams': [{'codec_name': 'h264', 'nb_frames': '3', 'field_order': 'progressive'}],
                   'packets': [{'pts_time': '0.000', 'flags': 'K_'},
                               {'pts_time': '0.040', 'flags': '__'},
                               {'pts_time': '0.840', 'flags': '__'}]}
        with patch.object(video_pts_index, '_run_probe', return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), '')):
            self.assertIsNone(video_pts_index._packet_frame_index(Path('gap.mp4'), 'ffprobe', 25, 0))
        payload['packets'][-1] = {'pts_time': '0.080', 'flags': '_C'}
        with patch.object(video_pts_index, '_run_probe', return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), '')):
            self.assertIsNone(video_pts_index._packet_frame_index(Path('damaged.mp4'), 'ffprobe', 25, 0))

    def test_ffprobe_result_is_cached(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "video.mp4"
            path.write_bytes(b"video")
            cache_dir = Path(folder) / "cache"
            cache_dir.mkdir()
            completed = type(
                "Completed",
                (),
                {"returncode": 0, "stdout": "2.000000\n2.040000\n", "stderr": ""},
            )()
            with (
                patch.object(video_pts_index, "_cache_root", return_value=cache_dir),
                patch.object(video_pts_index, "_run_probe", return_value=completed) as run,
            ):
                first = video_pts_index.load_or_build_video_pts_index(
                    path,
                    ffprobe_path="ffprobe",
                    nominal_fps=25.0,
                    expected_frames=2,
                )
                second = video_pts_index.load_or_build_video_pts_index(
                    path,
                    ffprobe_path="ffprobe",
                    nominal_fps=25.0,
                    expected_frames=2,
                )
        self.assertAlmostEqual(first.pts[0], 0.0)
        self.assertAlmostEqual(first.pts[1], 0.04)
        self.assertEqual(first.pts, second.pts)
        self.assertEqual(run.call_count, 2)  # Packet check, then decoded-frame fallback; shared on reuse.


if __name__ == "__main__":
    unittest.main()
