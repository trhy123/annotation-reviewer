"""State-machine regression tests without a Qt/OpenGL installation.

Compile the actual state methods, without importing Qt widgets or constructing
an application. These tests verify publication/cancellation outcomes; hardware
painting and Qt event ordering still require the application's GUI tests.
"""
from __future__ import annotations

import ast
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


def extract_class(path: str, name: str, methods: tuple[str, ...], namespace=None):
    source = ast.parse((ROOT / path).read_text(encoding="utf-8-sig"))
    original = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == name)
    selected = [node for node in original.body if isinstance(node, ast.FunctionDef) and node.name in methods]
    if {node.name for node in selected} != set(methods):
        raise AssertionError(f"Missing source methods in {path}: {methods}")
    for node in selected:
        node.decorator_list = []
    compiled = ast.Module(body=[
        ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
        ast.ClassDef(name=name, bases=[], keywords=[], body=selected, decorator_list=[]),
    ], type_ignores=[])
    values = {} if namespace is None else dict(namespace)
    exec(compile(ast.fix_missing_locations(compiled), path, "exec"), values)
    return values[name]


def composite_state_type():
    tree = ast.parse((ROOT / "rendering/frame_state.py").read_text(encoding="utf-8-sig"))
    state = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "CompositeFrameState")
    module = ast.Module(body=[
        ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), state,
    ], type_ignores=[])
    values = {"dataclass": dataclass}
    exec(compile(ast.fix_missing_locations(module), "rendering/frame_state.py", "exec"), values)
    return values["CompositeFrameState"]


class Renderer:
    def __init__(self, packet=None):
        self.packet = packet

    def set_packet(self, packet):
        self.packet = packet


Canvas = extract_class("ui/video_canvas.py", "_VideoCanvasMixin", (
    "set_gl_overlay_packet", "set_gl_overlay_frame", "clear_gl_overlay",
    "set_composite_seek_generation", "begin_composite_commit", "cancel_composite_commit",
    "commit_composite_state", "set_defer_mpv_repaint", "reset_overlay_presentation",
), {"CompositeFrameState": composite_state_type()})


def new_canvas():
    canvas = Canvas()
    packet = SimpleNamespace(frame_id=10, generation=5)
    canvas.presentation_epoch = 1
    canvas.gl_overlay_epoch = 1
    canvas._composite_seek_generation = 2
    canvas._last_composite_request = None
    canvas.gl_overlay_packet = packet
    canvas.gl_overlay_enabled = True
    canvas.gl_overlay_expected_frame = 10
    canvas.gl_overlay_renderer = Renderer(packet)
    canvas.gl_tracking_renderer = Renderer(SimpleNamespace(frame_id=10, generation=77))
    canvas.gl_overlay_draw_geometry = True
    canvas.gl_overlay_draw_trails = True
    canvas.gl_overlay_draw_text = True
    canvas._pending_composite_state = None
    canvas._composite_commit_active = False
    canvas.defer_mpv_repaint = False
    canvas.mpv_stage_render_token = 100
    canvas.mpv_stage_render_epoch = 1
    canvas.overlay_frame_id = 10
    canvas.exact_paused_video_active = False
    canvas.overlay_geometry_rasterized = False
    canvas.overlay_items = ["old box"]
    canvas.overlay_trails = ["old trail"]
    canvas.overlay_manual_points = ["old point"]
    canvas._qt_trail_source_cache = object()
    canvas._qt_trail_raster_cache = object()
    canvas.paints = 0
    canvas.prepared_video = []
    canvas.update = lambda: setattr(canvas, "paints", canvas.paints + 1)
    canvas._prepare_frame_bgr = lambda value, **kwargs: canvas.prepared_video.append(value)
    canvas.promote_mpv_staging = lambda *args, **kwargs: True
    return canvas


class CompositeLifecycleTests(unittest.TestCase):
    def test_clear_during_staging_then_cancel_cannot_restore_old_overlay(self):
        canvas = new_canvas()
        self.assertTrue(canvas.begin_composite_commit(11, 100, presentation_epoch=1, seek_generation=2))
        canvas.clear_gl_overlay()
        self.assertFalse(canvas.gl_overlay_enabled)
        self.assertIsNone(canvas.gl_overlay_packet)
        self.assertIsNone(canvas.gl_overlay_renderer.packet)
        self.assertIsNone(canvas.gl_tracking_renderer.packet)
        self.assertIsNotNone(canvas._pending_composite_state)
        self.assertTrue(canvas.cancel_composite_commit(11, 100, presentation_epoch=1, seek_generation=2))
        self.assertFalse(canvas.gl_overlay_enabled)
        self.assertIsNone(canvas.gl_overlay_renderer.packet)

    def test_late_begin_commit_and_cancel_cannot_destroy_newer_request(self):
        canvas = new_canvas()
        self.assertTrue(canvas.begin_composite_commit(11, 100, presentation_epoch=1, seek_generation=2))
        canvas.set_composite_seek_generation(3)
        canvas.mpv_stage_render_token = 101
        self.assertTrue(canvas.begin_composite_commit(12, 101, presentation_epoch=1, seek_generation=3))
        packet = SimpleNamespace(frame_id=12, generation=8)
        self.assertTrue(canvas.set_gl_overlay_packet(packet, enabled=True, presentation_epoch=1))
        pending = canvas._pending_composite_state
        self.assertFalse(canvas.begin_composite_commit(11, 100, presentation_epoch=1, seek_generation=2))
        self.assertFalse(canvas.commit_composite_state(11, 100, presentation_epoch=1, seek_generation=2))
        self.assertFalse(canvas.cancel_composite_commit(11, 100, presentation_epoch=1, seek_generation=2))
        self.assertIs(canvas._pending_composite_state, pending)
        self.assertTrue(canvas.defer_mpv_repaint)
        self.assertTrue(canvas.commit_composite_state(12, 101, presentation_epoch=1, seek_generation=3))
        self.assertIs(canvas.gl_overlay_packet, packet)
        self.assertEqual(canvas.gl_overlay_expected_frame, 12)

    def test_same_generation_older_stage_cannot_begin_again(self):
        canvas = new_canvas()
        self.assertTrue(canvas.begin_composite_commit(11, 100))
        canvas.mpv_stage_render_token = 101
        self.assertTrue(canvas.begin_composite_commit(12, 101))
        pending = canvas._pending_composite_state
        self.assertFalse(canvas.begin_composite_commit(11, 100))
        self.assertIs(canvas._pending_composite_state, pending)

    def test_staged_packet_for_wrong_frame_is_rejected_without_relabelling(self):
        canvas = new_canvas()
        self.assertTrue(canvas.begin_composite_commit(11, 100))
        pending = canvas._pending_composite_state
        self.assertFalse(canvas.set_gl_overlay_frame(
            SimpleNamespace(frame_id=12, generation=7), frame_bgr="wrong video", presentation_epoch=1,
        ))
        self.assertIs(canvas._pending_composite_state, pending)
        self.assertEqual(canvas.prepared_video, [])

    def test_backend_reset_rejects_old_epoch_and_clears_both_renderers(self):
        canvas = new_canvas()
        self.assertTrue(canvas.begin_composite_commit(11, 100))
        epoch = canvas.reset_overlay_presentation()
        self.assertEqual(epoch, 2)
        self.assertIsNone(canvas._pending_composite_state)
        self.assertFalse(canvas.gl_overlay_enabled)
        self.assertEqual(canvas.overlay_trails, [])
        self.assertIsNone(canvas._qt_trail_raster_cache)
        self.assertIsNone(canvas.gl_tracking_renderer.packet)
        self.assertFalse(canvas.set_gl_overlay_frame(
            SimpleNamespace(frame_id=11, generation=5), frame_bgr="old video", presentation_epoch=1,
        ))
        self.assertFalse(canvas.begin_composite_commit(11, 100, presentation_epoch=1, seek_generation=2))
        self.assertEqual(canvas.prepared_video, [])

    def test_replayed_begin_does_not_erase_staged_packet(self):
        canvas = new_canvas()
        self.assertTrue(canvas.begin_composite_commit(11, 100))
        packet = SimpleNamespace(frame_id=11, generation=7)
        canvas.set_gl_overlay_packet(packet, enabled=True)
        pending = canvas._pending_composite_state
        self.assertTrue(canvas.begin_composite_commit(11, 100))
        self.assertIs(canvas._pending_composite_state, pending)

    def test_qt_only_native_stage_can_commit_after_immediate_clear(self):
        canvas = new_canvas()
        self.assertTrue(canvas.begin_composite_commit(11, 100))
        canvas.clear_gl_overlay()
        self.assertTrue(canvas.commit_composite_state(11, 100))
        self.assertEqual(canvas.gl_overlay_expected_frame, 11)
        self.assertFalse(canvas.gl_overlay_enabled)


Playback = extract_class("ui/playback_seek.py", "Playback_SeekMixin", (
    "commit_mpv_gl_frame",
), {"time": time})


class PlaybackPublicationTests(unittest.TestCase):
    def make_player(self):
        player = Playback()
        player.canvas = new_canvas()
        player.mpv_gl_seek_generation = 2
        player.mpv_gl_committed_frame = 10
        player.overlay_packet_generation = 8
        player.navigation_frame = int
        player.opengl_overlay_requested = lambda: True
        player.profiler_enabled = lambda: False
        player.show_frame = lambda frame, **kwargs: player.canvas.set_gl_overlay_packet(
            SimpleNamespace(frame_id=frame, generation=8), enabled=True, presentation_epoch=1,
        )
        return player

    def test_matching_native_request_publishes_complete_frame(self):
        player = self.make_player()
        self.assertTrue(player.commit_mpv_gl_frame(11, update_panels=False, source="test", staged_token=100))
        self.assertEqual(player.mpv_gl_committed_frame, 11)
        self.assertEqual(player.canvas.gl_overlay_packet.frame_id, 11)

    def test_reentrant_new_request_is_not_cancelled_by_old_commit(self):
        player = self.make_player()

        def switch_during_show(frame, **kwargs):
            player.canvas.reset_overlay_presentation()
            player.mpv_gl_seek_generation = 3
            player.canvas.set_composite_seek_generation(3)
            player.canvas.mpv_stage_render_token = 101
            player.canvas.mpv_stage_render_epoch = 2
            player.canvas.begin_composite_commit(12, 101, presentation_epoch=2, seek_generation=3)

        player.show_frame = switch_during_show
        self.assertFalse(player.commit_mpv_gl_frame(11, update_panels=False, source="test", staged_token=100))
        self.assertEqual(player.mpv_gl_committed_frame, 10)
        self.assertEqual(player.canvas._pending_composite_state.key, (2, 12, 101, 3))
        self.assertTrue(player.canvas.defer_mpv_repaint)


Overlay = extract_class("ui/overlay.py", "OverlayMixin", (
    "opengl_overlay_requested", "opengl_video_requested",
))


class BackendTransitionTests(unittest.TestCase):
    def test_transition_gate_is_scoped_to_its_own_epoch(self):
        window = Overlay()
        window.canvas = SimpleNamespace(presentation_epoch=2)
        window.overlay_gl_disabled_for_session = False
        window.preview_overlay_backend = lambda: "opengl"
        window._overlay_backend_transition_active = True
        window._overlay_backend_transition_epoch = 2
        self.assertFalse(window.opengl_overlay_requested())
        self.assertFalse(window.opengl_video_requested())
        # A session reset interrupts the earlier probe. Its active flag must
        # not disable GL indefinitely in the new presentation epoch.
        window.canvas.presentation_epoch = 3
        self.assertTrue(window.opengl_overlay_requested())
        self.assertTrue(window.opengl_video_requested())


Recovery = extract_class("ui/recovery.py", "RecoveryMixin", (
    "cancel_idle_layer_cache", "schedule_idle_layer_cache", "process_idle_layer_cache",
), {"tr": lambda message, **kwargs: message})


class IdleCacheLifecycleTests(unittest.TestCase):
    def make_recovery(self, job_context, current_context=(4, 2), error=False):
        obj = Recovery()
        obj._idle_layer_generation, epoch = current_context
        obj.canvas = SimpleNamespace(presentation_epoch=epoch)
        obj._closing = False
        obj._idle_layer_queue = []
        obj._idle_layer_future_context = job_context
        obj._idle_layer_future = Future()
        if error:
            obj._idle_layer_future.set_exception(RuntimeError("old job"))
        else:
            obj._idle_layer_future.set_result(("key", ["layers"]))
        obj.writes, obj.messages = [], []
        obj.idle_layer_cache = SimpleNamespace(put=lambda *a, **k: obj.writes.append(a))
        obj.idle_layer_timer = SimpleNamespace(stop=lambda: None)
        obj.playback_is_running = lambda: False
        obj.idle_layer_cache_enabled = lambda: False
        obj.statusBar = lambda: SimpleNamespace(showMessage=lambda *a: obj.messages.append(a))
        return obj

    def test_cancelled_generation_does_not_repopulate_cache(self):
        obj = self.make_recovery((3, 2))
        obj.process_idle_layer_cache()
        self.assertEqual(obj.writes, [])

    def test_previous_backend_epoch_does_not_repopulate_cache(self):
        obj = self.make_recovery((4, 1))
        obj.process_idle_layer_cache()
        self.assertEqual(obj.writes, [])

    def test_matching_context_may_publish_completed_legacy_result(self):
        obj = self.make_recovery((4, 2))
        obj.process_idle_layer_cache()
        self.assertEqual(obj.writes, [("key", ["layers"])])

    def test_stale_failure_is_silent(self):
        obj = self.make_recovery((3, 2), error=True)
        obj.process_idle_layer_cache()
        self.assertEqual(obj.messages, [])

    def test_viewport_renderer_does_not_enqueue_source_frame_warming(self):
        obj = self.make_recovery((4, 2))
        obj._idle_layer_queue = [10, 11, 12]
        obj.schedule_idle_layer_cache(10)
        self.assertEqual(obj._idle_layer_queue, [])
        self.assertIsNone(obj._idle_layer_future)
        self.assertEqual(obj._idle_layer_generation, 5)


if __name__ == "__main__":
    unittest.main()
