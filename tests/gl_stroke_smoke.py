"""Opt-in real OpenGL framebuffer check: python tests/gl_stroke_smoke.py."""
import math
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QOpenGLContext, QOffscreenSurface
from PySide6.QtOpenGL import QOpenGLFramebufferObject
from rendering.overlay_data_store import OverlayDataStore, OverlayStyle
from rendering.gl_overlay_renderer import GlOverlayRenderer

app = QApplication([])
context = QOpenGLContext()
assert context.create(), 'A real OpenGL context is required'
surface = QOffscreenSurface()
surface.setFormat(context.format())
surface.create()
assert context.makeCurrent(surface)
fbo = QOpenGLFramebufferObject(128, 128)
assert fbo.isValid()
renderer = GlOverlayRenderer()
store = OverlayDataStore()
packet = store.build_packet(1, generation=1, image_size=(100, 100), style=OverlayStyle(box_width=1),
    dynamic_items=[{'frame': 1, 'track_id': 1, 'class': 'bee', 'x': 48, 'y': 45,
                    'w': 35, 'h': 20, 'detected': 1}], use_snapshot=False)
renderer.set_packet(packet)
gl = context.extraFunctions()
checks = 0
for zoom in (.63, 1, 1.37):
    for pan in (0, .2, .5, .8):
        fbo.bind()
        gl.glViewport(0, 0, 128, 128)
        gl.glClearColor(0, 0, 0, 0)
        gl.glClear(0x4000)
        renderer.render(draw_rect=(pan, pan, 100 * zoom, 100 * zoom), viewport=(128, 128),
                        framebuffer=fbo.handle(), draw_trails=False, draw_text=False)
        image = fbo.toImage()
        left, right = pan + 30.5 * zoom, pan + 65.5 * zoom
        top, bottom = pan + 35 * zoom, pan + 55 * zoom
        def lit(x, y):
            pixel = image.pixelColor(x, y)
            return max(pixel.red(), pixel.green(), pixel.blue()) > 0
        for x in range(math.ceil(left) + 2, math.floor(right) - 1):
            for edge in (top, bottom):
                assert any(lit(x, y) for y in range(math.floor(edge) - 1, math.floor(edge) + 2)), (zoom, pan, x, edge)
                checks += 1
        for y in range(math.ceil(top) + 2, math.floor(bottom) - 1):
            for edge in (left, right):
                assert any(lit(x, y) for x in range(math.floor(edge) - 1, math.floor(edge) + 2)), (zoom, pan, edge, y)
                checks += 1
renderer.destroy()
fbo.release()
del fbo
context.doneCurrent()
print(f'PASS: {checks} edge samples across 12 fractional zoom/pan combinations, width=1.')

from rendering.gl_export_renderer import OffscreenFrameRequest, OffscreenGlCompositor

size = (96, 64)
backgrounds = []
requests = []
for frame_id in range(1, 5):
    frame = np.full((size[1], size[0], 3), (20 * frame_id, 80, 180), dtype=np.uint8)
    frame[:20, :35] = (170, 34, 90 + frame_id)
    packet = store.build_packet(frame_id, generation=2, image_size=size, style=OverlayStyle(), use_snapshot=False)
    backgrounds.append(frame)
    requests.append(OffscreenFrameRequest(frame_id, frame, packet))
with OffscreenGlCompositor(size) as compositor:
    frames = compositor.render_batch(requests)
    assert [frame_id for frame_id, _frame in frames] == [1, 2, 3, 4]
    for expected, (_, actual) in zip(backgrounds, frames):
        np.testing.assert_allclose(actual.astype(int), expected.astype(int), atol=1)
print("PASS: offscreen OpenGL export retained the full video background and orientation for four frames.")
