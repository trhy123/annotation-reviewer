from __future__ import annotations

import json
import io
import threading
from concurrent.futures import Future
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import media.video_pts_index as video_pts_index
from media.video_pts_index import VideoPtsIndex


class VideoPtsIndexTests(unittest.TestCase):
    def test_explicit_sidecar_shared_with_player(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'clip.mp4'
            path.write_bytes(b'video')
            target = video_pts_index.sidecar_index_path(path)
            with patch.object(video_pts_index,'_scan_probe_index',return_value=([0.,.04],[1],{})) as scan:
                args = dict(ffprobe_path=str(Path(tmp)/'probe'),nominal_fps=25.,expected_frames=2)
                future = video_pts_index.request_video_pts_index(path,index_path=target,background=True,**args)
                self.assertEqual(future.result(5).frame_count,2)
                video_pts_index.release_background_index(future)
                self.assertTrue(json.loads(target.read_text())['verified_decoded'])
                self.assertEqual(video_pts_index.request_video_pts_index(path,**args).result(5).frame_count,2)
                self.assertEqual(scan.call_count,1)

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

    def test_mp4_counts_decoded_pictures_instead_of_estimated_or_packet_frames(self):
        payload = {'streams': [{'time_base': '1/25'}], 'frames': [{'best_effort_timestamp_time': '2.000', 'key_frame': 1},
                              {'best_effort_timestamp_time': '2.040'},
                              {'best_effort_timestamp_time': '2.080'}]}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'regular.mp4'
            path.write_bytes(b'video')
            with patch.object(video_pts_index, '_cache_root', return_value=Path(folder)), patch.object(
                    video_pts_index, '_run_probe', return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), '')) as run:
                index = video_pts_index.load_or_build_video_pts_index(path, ffprobe_path='ffprobe', nominal_fps=25, expected_frames=4)
                self.assertEqual(index.frame_count, 3)
                self.assertEqual(index.raw_pts, (2., 2.04, 2.08))
                self.assertEqual(run.call_count, 1)
                command = run.call_args.args[0]
                self.assertEqual(command[command.index('-show_entries')+1], 'frame=best_effort_timestamp_time,key_frame:' + video_pts_index._STREAM_ENTRIES)
                cached = video_pts_index._load_or_build_video_pts_index(path, ffprobe_path='ffprobe', nominal_fps=25, expected_frames=4)
                self.assertEqual(cached.stream_clock, {'time_base': '1/25'})
                run.assert_called_once()

    def test_old_mp4_family_caches_are_revalidated_by_decoding(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(video_pts_index, '_cache_root', return_value=Path(folder)):
            for suffix in ('.mp4', '.MOV', '.m4v'):
                with self.subTest(suffix=suffix):
                    path = Path(folder)/('video'+suffix)
                    path.write_bytes(b'video')
                    cache = video_pts_index._cache_path(video_pts_index._source_signature(path, 0))
                    cache.write_text(json.dumps({'signature': video_pts_index._source_signature(path, 0),
                        'pts': [0., .04, .08, .12], 'raw_pts': [2., 2.04, 2.08, 2.12], 'keyframes': [1]}), encoding='utf8')
                    frames = {'frames': [{'best_effort_timestamp_time': t} for t in (2., 2.04, 2.12)]}
                    with patch.object(video_pts_index, '_run_probe', return_value=subprocess.CompletedProcess([], 0, json.dumps(frames), '')) as run:
                        index = video_pts_index._load_or_build_video_pts_index(path, ffprobe_path='ffprobe', nominal_fps=25, expected_frames=4)
                    self.assertEqual(index.frame_count, 3)
                    self.assertEqual(index.raw_pts, (2., 2.04, 2.12))
                    self.assertTrue(json.loads(cache.read_text(encoding='utf8'))['verified_decoded'])
                    run.assert_called_once()

    def test_old_transport_stream_decoded_cache_is_reused(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(video_pts_index, '_cache_root', return_value=Path(folder)):
            path = Path(folder)/'video.MTS'
            path.write_bytes(b'video')
            signature = video_pts_index._source_signature(path, 0)
            video_pts_index._cache_path(signature).write_text(json.dumps({'signature': signature,
                'pts': [0., .04, .08], 'raw_pts': [2., 2.04, 2.08], 'keyframes': [1]}), encoding='utf8')
            with patch.object(video_pts_index, '_run_probe') as run:
                index = video_pts_index._load_or_build_video_pts_index(path, ffprobe_path='ffprobe', nominal_fps=25, expected_frames=4)
                self.assertEqual(index.frame_count, 3)
                run.assert_not_called()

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
                first = video_pts_index._load_or_build_video_pts_index(
                    path,
                    ffprobe_path="ffprobe",
                    nominal_fps=25.0,
                    expected_frames=2,
                )
                second = video_pts_index._load_or_build_video_pts_index(
                    path,
                    ffprobe_path="ffprobe",
                    nominal_fps=25.0,
                    expected_frames=2,
                )
        self.assertAlmostEqual(first.pts[0], 0.0)
        self.assertAlmostEqual(first.pts[1], 0.04)
        self.assertEqual(first.pts, second.pts)
        self.assertEqual(run.call_count, 1)  # A new decoded-picture disk cache skips the second scan.


    def test_nominal_index_for_a_very_long_video_does_not_allocate_per_frame(self):
        index = VideoPtsIndex.fallback(Path("long.MTS"), nominal_fps=25, frame_count=90_000_000)
        self.assertEqual(index.pts, ())
        self.assertEqual(index.frame_count, 90_000_000)
        self.assertEqual(index.frame_to_pts(90_000_001), 3_599_999.96)
        self.assertEqual(index.pts_to_frame(9_000_000), 90_000_000)
        self.assertEqual(index.pts_to_frame(.021, nearest=True), 2)
        self.assertEqual(index.pts_to_frame(.02, nearest=True), 1)

    def test_streaming_index_keeps_each_picture_timestamp_and_keyframe(self):
        process = Mock()
        process.stderr = io.StringIO(
            "[showinfo] config in time_base: 1/1000, frame_rate: 25/1\n"
            "[showinfo] n: 0 pts: 1440 pts_time:1.44 iskey:1 type:I\n"
            "[showinfo] n: 1 pts: 1480 pts_time:1.48 iskey:0 type:B\n"
            "[showinfo] n: 2 pts: NOPTS pts_time:NOPTS iskey:0 type:P\n")
        process.wait.return_value = process.poll.return_value = 0
        progress = Mock()
        # Isolate the decoder spawn. Lazy imports may run Windows "ver" through subprocess.
        start = Mock(return_value=process)
        child = SimpleNamespace(**vars(subprocess))
        child.Popen = start
        with patch.object(video_pts_index, 'subprocess', child):
            raw, keys = video_pts_index._scan_picture_index("long.MTS", "ffmpeg",
                hwaccel="none", threads=4, progress=progress)
        self.assertEqual(raw, [1.44, 1.48, None])
        self.assertEqual(keys, [1])
        progress.assert_any_call("scanning", 1, 1.44)
        command = start.call_args.args[0]
        self.assertIn("showinfo=checksum=0", command)
        self.assertEqual(command[command.index("-threads")+1], "4")
        process.kill.assert_not_called()

    def test_cancelled_index_does_not_launch_a_decoder(self):
        future = Future()
        future.cancel_requested = threading.Event()
        future.cancel_requested.set()
        child = SimpleNamespace(**vars(subprocess))
        child.Popen = start = Mock()
        with patch.object(video_pts_index, 'subprocess', child):
            with self.assertRaises(InterruptedError):
                video_pts_index._scan_picture_index("long.MTS", "ffmpeg", job=future)
        start.assert_not_called()

    def test_hardware_index_failure_retries_software_then_reuses_the_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"video.MTS"
            ffmpeg = Path(folder)/"ffmpeg"
            path.write_bytes(b"video")
            ffmpeg.touch()
            with patch.object(video_pts_index, "_cache_root", return_value=Path(folder)), \
                 patch.object(video_pts_index, "_scan_picture_index",
                     side_effect=[RuntimeError("unsupported hardware"), ([1.44, 1.48], [1])]) as scan:
                first = video_pts_index._load_or_build_video_pts_index(path,
                    ffprobe_path="ffprobe", ffmpeg_path=ffmpeg, nominal_fps=25, expected_frames=3)
                second = video_pts_index._load_or_build_video_pts_index(path,
                    ffprobe_path="ffprobe", ffmpeg_path=ffmpeg, nominal_fps=25, expected_frames=3)
            self.assertEqual([call.kwargs["hwaccel"] for call in scan.call_args_list], ["auto", "none"])
            self.assertEqual(first, second)
            self.assertEqual(first.frame_count, 2)

    def test_cancel_index_stops_only_its_owned_scan(self):
        future = Future()
        future.set_running_or_notify_cancel()
        future.cancel_requested = threading.Event()
        future.index_process = Mock()
        future.index_process.poll.return_value = None
        other = Mock()
        other.poll.return_value = None
        future.index_processes = {other}
        video_pts_index.cancel_video_pts_index(future)
        other.kill.assert_called_once()
        self.assertTrue(future.cancel_requested.is_set())
        future.index_process.kill.assert_called_once()


    def test_custom_ffmpeg_without_index_output_still_uses_ffprobe(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"video.MTS"
            ffmpeg = Path(folder)/"ffmpeg"
            path.write_bytes(b"video")
            ffmpeg.touch()
            with patch.object(video_pts_index, "_cache_root", return_value=Path(folder)), \
                 patch.object(video_pts_index, "_scan_picture_index", side_effect=RuntimeError("missing null muxer")), \
                 patch.object(video_pts_index, "_scan_probe_index", return_value=([1.44, 1.48], [1], {})) as probe:
                index = video_pts_index._load_or_build_video_pts_index(path,
                    ffprobe_path="ffprobe", ffmpeg_path=ffmpeg, nominal_fps=25, expected_frames=2)
            self.assertTrue(index.exact)
            probe.assert_called_once()


    def test_parallel_scan_checks_and_deduplicates_the_decoded_overlap(self):
        layout = json.dumps({"streams":[{"width":100,"height":100,"duration":"20","start_time":"0"}]})
        def scan(path, ffmpeg, **kw):
            return ([float(i) for i in range(13)], [1,11]) if kw["start_seconds"] == 0 else ([float(i) for i in range(10,20)], [1])
        with patch.object(video_pts_index, "_run_probe", return_value=subprocess.CompletedProcess([],0,layout,"")), \
             patch.object(video_pts_index, "_scan_picture_index", side_effect=scan):
            raw, keys = video_pts_index._scan_parallel_index("movie","ffmpeg",ffprobe_path="ffprobe",workers=2)
        self.assertEqual(raw, list(map(float, range(20))))
        self.assertEqual(keys, [1,11])
        def wrong(path, ffmpeg, **kw):
            values, keys = scan(path,ffmpeg,**kw)
            if kw["start_seconds"]:values[1] += .1
            return values,keys
        with patch.object(video_pts_index, "_run_probe", return_value=subprocess.CompletedProcess([],0,layout,"")), \
             patch.object(video_pts_index, "_scan_picture_index", side_effect=wrong):
            with self.assertRaisesRegex(RuntimeError,"same pictures"):
                video_pts_index._scan_parallel_index("movie","ffmpeg",ffprobe_path="ffprobe",workers=2)

    def test_pts_cache_directory_roundtrips_unicode_from_qsettings(self):
        from PySide6.QtCore import QSettings
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            cache=root/"索引缓存"
            settings=QSettings(str(root/"settings.ini"),QSettings.IniFormat)
            settings.setValue("paths/pts_cache_dir",str(cache))
            settings.sync()
            with patch.object(video_pts_index,"application_data_root",return_value=root):
                self.assertEqual(video_pts_index._cache_root(),cache)

    def test_auto_index_capacity_tracks_current_ram_and_throughput(self):
        from media.resources import IndexConcurrency
        with patch("media.resources.os.cpu_count",return_value=24), patch("media.resources.memory_status",return_value=(32<<30,24<<30)):
            control=IndexConcurrency(0,3840*2160)
            self.assertEqual(control.capacity(0),1)
            control.completed(100)
            self.assertEqual(control.capacity(0),2)
            control.completed(190)
            self.assertEqual(control.capacity(0),3)
            control.completed(120)
            self.assertEqual(control.capacity(0),2)
        with patch("media.resources.memory_status",return_value=(32<<30,1<<30)):
            self.assertEqual(control.capacity(0),0)
        with patch("media.resources.memory_status",return_value=(32<<30,24<<30)):
            self.assertEqual(control.capacity(0),2)

    def test_reverse_budget_samples_current_pressure_and_leaves_reserve(self):
        from media.resources import reverse_budget
        with patch("media.resources.memory_status",return_value=(32<<30,24<<30)):
            generous=reverse_budget()
            self.assertLess(generous,3<<30)
        with patch("media.resources.memory_status",return_value=(32<<30,4<<30)):
            self.assertLess(reverse_budget(),generous)
            self.assertLess(reverse_budget(16384),1<<30)

    def test_index_parallelism_is_reduced_when_memory_is_limited(self):
        from types import SimpleNamespace
        layout = json.dumps({"streams":[{"width":5376,"height":3024,"duration":"20"}]})
        with patch.object(video_pts_index, "_run_probe", return_value=subprocess.CompletedProcess([],0,layout,"")), \
             patch("psutil.virtual_memory",return_value=SimpleNamespace(available=128*1024*1024)), \
             patch.object(video_pts_index, "_scan_picture_index", return_value=([0.,.04],[1])) as scan:
            video_pts_index._scan_parallel_index("movie","ffmpeg",ffprobe_path="ffprobe",workers=8)
        scan.assert_called_once()



if __name__ == "__main__":
    unittest.main()
