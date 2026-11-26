"""Detection postprocessing: appearance; uses the analyzer's shared per-video state."""
import numpy as np
import cv2
from skimage.metrics import structural_similarity as ssim


class AppearanceMixin:
    def extract_roi(self, frame, x, y, w, h, expand=None):
        if expand is None:
            expand = self.parameters['REID_ROI_EXPANSION']
        cache = getattr(self, '_frame_features', None)
        if cache is not None:
            return cache.roi(self._processing_frame, x, y, w, h, expand)
        h_frame, w_frame = frame.shape[:2]
        x1 = max(0, int(x - w / 2 - expand))
        y1 = max(0, int(y - h / 2 - expand))
        x2 = min(w_frame, int(x + w / 2 + expand))
        y2 = min(h_frame, int(y + h / 2 + expand))
        if x2 <= x1 or y2 <= y1:
            return None, (x1, y1, x2, y2)
        return frame[y1:y2, x1:x2], (x1, y1, x2, y2)


    def compare_roi(self, roi1, roi2):
        if roi1 is None or roi2 is None or roi1.size == 0 or roi2.size == 0:
            return 0.0
        try:
            roi1_rs = cv2.resize(roi1, (32, 32))
            roi2_rs = cv2.resize(roi2, (32, 32))
            gray1 = cv2.cvtColor(roi1_rs, cv2.COLOR_BGR2GRAY)
            gray2 = cv2.cvtColor(roi2_rs, cv2.COLOR_BGR2GRAY)
            score_ssim = max(0.0, float(ssim(gray1, gray2)))

            hist1 = cv2.calcHist([roi1_rs], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
            hist2 = cv2.calcHist([roi2_rs], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
            cv2.normalize(hist1, hist1)
            cv2.normalize(hist2, hist2)
            score_hist = max(0.0, float(cv2.compareHist(hist1, hist2, cv2.HISTCMP_CORREL)))
            return (score_ssim + score_hist) / 2.0
        except Exception:
            return 0.0


    def roi_is_empty(self, roi_old, roi_now):
        sim = self.compare_roi(roi_old, roi_now)
        return sim < self.parameters["REID_SIMILARITY_THRESH"]


    def _relink_roi_similarity(self, roi_old, roi_new):
        if not self.modules["roi_similarity"]:
            return 0.0
        return self.compare_roi(roi_old, roi_new)


    def _extract_reid_embedding(self, frame, box):
        x, y, w, h = box
        roi, _ = self.extract_roi(frame, x, y, w, h, expand=6)
        if roi is None or roi.size == 0:
            return None
        try:
            rs = cv2.resize(roi, (48, 48))
            hsv = cv2.cvtColor(rs, cv2.COLOR_BGR2HSV)
            hist_hs = cv2.calcHist([hsv], [0, 1], None, [self.parameters["REID_HSV_BINS"][0], self.parameters["REID_HSV_BINS"][1]], [0, 180, 0, 256]).flatten()
            hist_hs = hist_hs / (np.linalg.norm(hist_hs) + 1e-6)
            gray = cv2.cvtColor(rs, cv2.COLOR_BGR2GRAY)
            hist_g = cv2.calcHist([gray], [0], None, [self.parameters["REID_GRAY_BINS"]], [0, 256]).flatten()
            hist_g = hist_g / (np.linalg.norm(hist_g) + 1e-6)
            gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
            mag, ang = cv2.cartToPolar(gx, gy, angleInDegrees=True)
            orient = np.histogram(ang, bins=8, range=(0, 360), weights=mag)[0].astype(np.float32)
            orient = orient / (np.linalg.norm(orient) + 1e-6)
            emb = np.concatenate([hist_hs.astype(np.float32), hist_g.astype(np.float32), orient], axis=0)
            emb = emb / (np.linalg.norm(emb) + 1e-6)
            return emb
        except Exception:
            return None


    def _embedding_similarity(self, emb1, emb2):
        if emb1 is None or emb2 is None:
            return 0.0
        return float(np.dot(emb1, emb2) / ((np.linalg.norm(emb1) + 1e-6) * (np.linalg.norm(emb2) + 1e-6)))


