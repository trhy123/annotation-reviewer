"""Shared single-frame image decoding for GUI and inference workers."""
import cv2

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".jpe", ".png", ".bmp", ".tif", ".tiff", ".webp",
                    ".ppm", ".pgm", ".pbm", ".jp2", ".avif"}


class ImageCapture:
    """Expose a still image as one frame without probing a video stream."""
    def __init__(self, path):
        import numpy as np
        data = np.fromfile(path, dtype=np.uint8)
        self.image = cv2.imdecode(data, cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION) if data.size else None
        self.position = 0

    def isOpened(self):
        return self.image is not None

    def get(self, prop):
        return {cv2.CAP_PROP_FPS: 1, cv2.CAP_PROP_FRAME_COUNT: 1,
                cv2.CAP_PROP_FRAME_WIDTH: self.image.shape[1], cv2.CAP_PROP_FRAME_HEIGHT: self.image.shape[0],
                cv2.CAP_PROP_POS_FRAMES: self.position}.get(prop, 0)

    def set(self, prop, value):
        if prop != cv2.CAP_PROP_POS_FRAMES:
            return False
        self.position = int(value)
        return True

    def read(self):
        if self.position != 0 or self.image is None:
            return False, None
        self.position = 1
        return True, self.image.copy()

    def release(self):
        self.image = None
