from __future__ import annotations
from PySide6.QtGui import QImage
import cv2
import numpy as np


def bgr_to_qimage(frame_bgr: np.ndarray) -> QImage:
    h, w = frame_bgr.shape[:2]
    image = QImage(w, h, QImage.Format.Format_RGB888)
    rgb = np.ndarray((h, w, 3), dtype=np.uint8, buffer=image.bits(), strides=(image.bytesPerLine(), 3, 1))
    cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB, dst=rgb)
    return image
