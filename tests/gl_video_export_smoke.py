"""Opt-in Windows/OpenGL check of the expanded-canvas video texture and orientation."""
import cv2
import numpy as np
from PySide6.QtGui import QGuiApplication

from rendering.gl_export_renderer import OffscreenFrameRequest, OffscreenGlCompositor
from rendering.overlay_data_store import OverlayDataStore, OverlayStyle


if __name__ == '__main__':
    app = QGuiApplication.instance() or QGuiApplication([])
    width, height = 100, 60
    video = np.empty((height, width, 3), dtype=np.uint8)
    video[:height // 2] = (15, 50, 95)
    video[height // 2:] = (210, 140, 120)
    packet = OverlayDataStore().build_packet(1, generation=1, image_size=(width, height),
        style=OverlayStyle(marker_mode='none'), dynamic_items=[], use_snapshot=False, cache_token=(0,))
    transform = np.array([[1., 0., 8.], [0., 1., 5.], [0., 0., 1.]])
    size = (160, 100)
    with OffscreenGlCompositor(size) as compositor:
        for frame_id, image in compositor.render_batch([OffscreenFrameRequest(1, video, packet, transform),
                                                         OffscreenFrameRequest(2, video[::-1].copy(), packet, transform)]):
            expected = cv2.warpPerspective(video if frame_id == 1 else video[::-1], transform, size)
            np.testing.assert_array_equal(image, expected)
    print('PASS: expanded-canvas OpenGL export preserves the source video and orientation in both readback slots.')
