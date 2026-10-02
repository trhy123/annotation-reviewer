from datetime import date
from detection.detection_config import load_config
import os
import time
os.environ['KMP_DUPLICATE_LIB_OK'] = 'TRUE'
import gc
import traceback
import atexit
import signal
import csv
import sys
import pickle
import multiprocessing as mp
import threading
import shutil
import subprocess
from detection.raw_detection_cache import RawCacheReader
from queue import Empty, Full, Queue
import cv2
import numpy as np
import pandas as pd
from ultralytics import YOLO
from skimage.metrics import structural_similarity as ssim
import random
try:
    import torch
except Exception:
    torch = None
try:
    from scipy.optimize import linear_sum_assignment
except Exception:
    linear_sum_assignment = None


def _hidden_subprocess_kwargs():
    if os.name != "nt":
        return {}
    kwargs = {}
    creation_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if creation_flag:
        kwargs["creationflags"] = creation_flag
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kwargs["startupinfo"] = startupinfo
    except Exception:
        pass
    return kwargs


def _resolve_ffprobe_executable(ffprobe_path_text="", ffmpeg_path_text="ffmpeg"):
    probe_text = str(ffprobe_path_text or "").strip()
    if probe_text:
        if os.path.exists(probe_text):
            return os.path.abspath(probe_text)
        found = shutil.which(probe_text)
        if found:
            return found
    ffmpeg_text = str(ffmpeg_path_text or "").strip() or "ffmpeg"
    ffmpeg_path = os.path.abspath(ffmpeg_text) if os.path.exists(ffmpeg_text) else ""
    if ffmpeg_path:
        candidate = os.path.join(os.path.dirname(ffmpeg_path), "ffprobe.exe" if os.name == "nt" else "ffprobe")
        if os.path.exists(candidate):
            return candidate
    return shutil.which("ffprobe")


def _probe_video_codec_name(video_path, ffmpeg_path_text="ffmpeg", ffprobe_path_text=""):
    ffprobe = _resolve_ffprobe_executable(ffprobe_path_text, ffmpeg_path_text)
    if not ffprobe:
        return ""
    cmd = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=5.0,
            **_hidden_subprocess_kwargs(),
        )
        lines = (result.stdout or "").strip().splitlines()
        return lines[0].strip().lower() if lines else ""
    except Exception:
        pass
    try:
        cap = cv2.VideoCapture(str(video_path))
        if cap.isOpened():
            fourcc_int = int(cap.get(cv2.CAP_PROP_FOURCC))
            fourcc = "".join(chr((fourcc_int >> (8 * i)) & 0xFF) for i in range(4)).strip().lower()
            cap.release()
            fourcc_map = {
                "avc1": "h264",
                "h264": "h264",
                "x264": "h264",
                "hev1": "hevc",
                "hvc1": "hevc",
                "hevc": "hevc",
                "h265": "hevc",
                "mp4v": "mpeg4",
                "xvid": "mpeg4",
                "divx": "mpeg4",
                "mjpg": "mjpeg",
            }
            return fourcc_map.get(fourcc, fourcc)
        cap.release()
    except Exception:
        pass
    return ""


def _auto_ffmpeg_codec(video_path, requested_codec, hwaccel, ffmpeg_path_text="ffmpeg", ffprobe_path_text=""):
    requested = str(requested_codec or "auto").strip().lower()
    hw = str(hwaccel or "none").strip().lower()
    source_codec = _probe_video_codec_name(video_path, ffmpeg_path_text, ffprobe_path_text)
    cuvid_map = {
        "h264": "h264_cuvid",
        "avc1": "h264_cuvid",
        "hevc": "hevc_cuvid",
        "h265": "hevc_cuvid",
        "av1": "av1_cuvid",
        "vp8": "vp8_cuvid",
        "vp9": "vp9_cuvid",
    }
    qsv_map = {
        "h264": "h264_qsv",
        "avc1": "h264_qsv",
        "hevc": "hevc_qsv",
        "h265": "hevc_qsv",
        "mpeg2video": "mpeg2_qsv",
        "mpeg2": "mpeg2_qsv",
        "vp9": "vp9_qsv",
    }
    if requested in {"", "auto"}:
        return "", source_codec
    if requested in {"cuda_auto", "cuvid_auto", "auto_cuvid"}:
        return cuvid_map.get(source_codec, requested), source_codec
    if requested in {"qsv_auto", "auto_qsv"}:
        return qsv_map.get(source_codec, requested), source_codec
    if requested.endswith("_cuvid"):
        expected = requested.replace("_cuvid", "")
        if expected == "hevc":
            compatible = source_codec in {"hevc", "h265"}
        elif expected == "h264":
            compatible = source_codec in {"h264", "avc1"}
        else:
            compatible = (not source_codec) or source_codec == expected
        return requested, source_codec
    return requested, source_codec


def _auto_ffmpeg_hwaccel(requested_hwaccel, source_codec):
    hw = str(requested_hwaccel or "none").strip().lower()
    return hw


def _ffmpeg_hwaccel_args(hwaccel):
    hw = str(hwaccel or "none").strip().lower()
    if hw not in {"auto", "cuda", "d3d11va", "dxva2", "qsv", "videotoolbox", "vaapi"}:
        return []
    args = ["-hwaccel", hw]
    if hw in {"cuda", "d3d11va", "qsv", "vaapi"}:
        args += ["-hwaccel_output_format", hw if hw != "cuda" else "cuda"]
    return args


def _ffmpeg_rawvideo_format_args(hwaccel):
    hw = str(hwaccel or "none").strip().lower()
    if hw in {"cuda", "d3d11va", "qsv", "vaapi"}:
        return ["-vf", "hwdownload,format=nv12,format=bgr24"]
    return ["-pix_fmt", "bgr24"]


# basic
ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT_DIR = os.path.dirname(os.path.dirname(ENGINE_DIR))
MODEL_NAME = os.path.join("models", "yolo26s_20260616.pt")
OUTPUT_FOLDER_NAME = "detection_results"
SCALE_FILE = os.path.join("models", "videoscale.csv")

# YOLO inference
TRACKER_TYPE = "bytetrack.yaml"
YOLO_INPUT_CONF_THRESHOLD = 0.10
MAIN_DET_CONF_THRESHOLD = 0.25
CONF_THRESHOLD = MAIN_DET_CONF_THRESHOLD
IOU_THRESHOLD = 0.45


class _ArrayProxy:
    def __init__(self, array):
        self._array = np.asarray(array)

    def cpu(self):
        return self

    def numpy(self):
        return self._array


class _BoxesProxy:
    def __init__(self, payload):
        self.xywh = _ArrayProxy(payload.get("xywh", np.zeros((0, 4), dtype=np.float32)))
        ids = payload.get("id", None)
        self.id = None if ids is None else _ArrayProxy(ids)
        self.cls = _ArrayProxy(payload.get("cls", np.zeros((0,), dtype=np.float32)))
        self.conf = _ArrayProxy(payload.get("conf", np.zeros((0,), dtype=np.float32)))

    def __len__(self):
        return int(len(self.conf._array))


class _ResultProxy:
    def __init__(self, payload):
        self.boxes = _BoxesProxy(payload)


def _result_to_payload(result):
    if result.boxes is None or len(result.boxes) <= 0:
        return {
            "xywh": np.zeros((0, 4), dtype=np.float32),
            "id": None,
            "cls": np.zeros((0,), dtype=np.float32),
            "conf": np.zeros((0,), dtype=np.float32),
        }
    ids = None
    if result.boxes.id is not None:
        ids = result.boxes.id.cpu().numpy().astype(np.int64)
    return {
        "xywh": result.boxes.xywh.cpu().numpy().astype(np.float32),
        "id": ids,
        "cls": result.boxes.cls.cpu().numpy().astype(np.float32),
        "conf": result.boxes.conf.cpu().numpy().astype(np.float32),
    }


def _predict_process_worker_main(worker_idx, model_path, predict_kwargs, work_queue, result_queue):
    try:
        model = YOLO(model_path)
        try:
            if torch is not None:
                allow_tf32 = str(os.environ.get("ANNOTATION_REVIEWER_ALLOW_TF32", "1")).strip().lower() not in {"0", "false", "no", "off"}
                torch.backends.cudnn.benchmark = True
                torch.backends.cuda.matmul.allow_tf32 = allow_tf32
                torch.backends.cudnn.allow_tf32 = allow_tf32
                if allow_tf32:
                    torch.set_float32_matmul_precision("high")
        except Exception:
            pass
        while True:
            item = work_queue.get()
            if item is None:
                break
            batch_idx, task_batch = item
            try:
                frames = [entry[1] for entry in task_batch]
                batch_arg = max(1, len(frames))
                source = frames[0] if len(frames) == 1 else frames
                results = model.predict(source, batch=batch_arg, **predict_kwargs)
                payloads = [(int(fid), _result_to_payload(result)) for (fid, _frame), result in zip(task_batch, results)]
                result_queue.put((int(batch_idx), payloads, None))
            except Exception as exc:
                result_queue.put((int(batch_idx), None, f"{type(exc).__name__}: {exc}"))
    except Exception as exc:
        result_queue.put((-1, None, f"worker {worker_idx} init failed: {type(exc).__name__}: {exc}"))

# detection and relink
CUSTOM_NMS_IOU = 0.60
SIZE_RELAX_AREA_MULT = 2.5
REID_ROI_EXPANSION = 20
REID_SIMILARITY_THRESH = 0.35
SHORT_DUP_IOU = 0.75
TENTATIVE_MIN_HITS = 2
STABLE_MATCH_DIST_FACTOR = 1.65
STABLE_MATCH_IOU_MIN = 0.03
STABLE_SIZE_RATIO_BASE = 2.6
STABLE_SIZE_RATIO_RELAXED = 3.4
STABLE_SIZE_RELAX_FRAMES = 3
STABLE_SIZE_RELAX_TRIGGER = 1.9
GENERAL_RELINK_SIM_THRESH = 0.18
GENERAL_RELINK_DIST_FACTOR = 2.4
EDGE_MARGIN_PX = 60
CONSERVE_RELINK_MIN_SCORE = 0.15
DROP_RELINK_SIM_THRESH = 0.10
ENABLE_RELINK_ROI_SIM = False
NEVER_SUPPRESS_BEE_BY_HORNET = True
HORNET_OVERRIDE_MIN_CONF = 0.82
HORNET_OVERRIDE_CONF_MARGIN = 0.25
GENERAL_RELINK_SCORE_GATE_NO_APP = -0.22
DROP_RELINK_SCORE_GATE_NO_APP = -0.30
CONSERVE_RELINK_SCORE_GATE_NO_APP = -0.22
REID_HSV_BINS = (8, 8)
REID_GRAY_BINS = 16
REID_SIM_GATE = -0.20
MATCH_COST_GATE = 2.8

# time windows
MAX_LOST_SECONDS = 0.24
RETRIEVAL_WINDOW_SECONDS = 2.0
MAX_DROP_INTERP_SECONDS = RETRIEVAL_WINDOW_SECONDS
MIN_REAPPEAR_DELAY_SECONDS = 0.04
PENDING_EMPTY_CONFIRM_SECONDS = 0.08
HORNET_OCCLUSION_HOLD_SECONDS = 12.0

ENABLE_VIDEO_EXPORT = True
PROGRESS_BAR_WIDTH = 30
ENABLE_RELINK_DEBUG = False

# pending / drop geometry
PENDING_DROP_HINT_MIN_DY_FACTOR = 0.30
PENDING_DROP_HINT_MIN_DY_PX = 4.0
PENDING_DROP_HINT_MAX_DX_FACTOR = 5.8
PENDING_DROP_HINT_MAX_AREA_RATIO = 3.6
DROP_OCCUPANCY_LOOKBACK_FRAMES = 4
DROP_OCCUPANCY_RADIUS_FACTOR = 0.9
DROP_OCCUPANCY_STRONG_COUNT = 3
DROP_OCCUPANCY_MIN_DY_FACTOR = 1.1
DROP_OCCUPANCY_DIST_FACTOR = 0.9
NEW_TRACK_SUPPRESS_IOU = 0.65
NEW_TRACK_SUPPRESS_DX_FACTOR = 0.25
NEW_TRACK_SUPPRESS_DY_FACTOR = 0.50
DROP_RELINK_STRICTNESS = 1.08
DROP_SPEED_MIN_CM_S = 7.5
DROP_SPEED_MAX_CM_S = 120.0
DROP_SPEED_MIN_H_PER_FRAME_FALLBACK = 0.03
DROP_SPEED_MAX_H_PER_FRAME_FALLBACK = 1.15
DROP_EMPTY_PRIOR_BONUS = 2.0
HORNET_CLASS_SWITCH_MIN_CONF = 0.78
BEE_CLASS_SWITCH_MIN_CONF = 0.78
LIVE_PROGRESS_WHEN_PARALLEL = True
DROP_RELINK_ID_LOCK_FRAMES = 8
TENTATIVE_MAX_MISS_FRAMES = 1
TENTATIVE_CONFIRM_EXTRA_HITS = 1
LOW_CONF_SMOOTH_CONF = 0.45
LOW_CONF_SMOOTH_MAX_SHIFT_H = 0.85
DUPLICATE_RECENT_FRAMES = 3
GLOBAL_RELINK_ENABLE = True
GLOBAL_RELINK_COST_GATE = 2.85
GLOBAL_RELINK_DROP_BONUS = 0.16
ENABLE_LOW_CONF_HINTS = True
LOW_CONF_HINT_WEIGHT = 0.22
LOW_CONF_HINT_MAX_DIST = 5.0
RELINK_COMPETE_MARGIN = 0.55
EDGE_EXIT_HISTORY_FRAMES = 5
EDGE_EXIT_MONO_TOL_PX = 1.5
EDGE_EXIT_MIN_TOTAL_DROP_PX = 6.0
CAMERA_MOTION_MIN_MAG_PX = 4.0
CAMERA_MOTION_MIN_SUPPORT = 4
CAMERA_MOTION_SUPPORT_RATIO = 0.65
CAMERA_MOTION_MATCH_DIST_FACTOR = 1.25
CAMERA_MOTION_RESIDUAL_FACTOR = 0.60
CAMERA_MOTION_PHASE_ALIGN_COS = 0.75
ENABLE_POST_IGNORE_MODULE = False
POST_DUP_IOU = 0.65
POST_DUP_CONTAIN = 0.82
ENABLE_GHOST_ROLLBACK = True
GHOST_ROLLBACK_MAX_DETECTED_FRAMES = 5
GHOST_ROLLBACK_OVERLAP_RATIO = 0.75
GHOST_ROLLBACK_HOST_EXTRA_FRAMES = 2
POST_SPLIT_MERGE_PAIR_IOU = 0.32
POST_SPLIT_MERGE_PAIR_DIST_FACTOR = 0.85
POST_SPLIT_MERGE_MIN_PAIR_FRAMES = 2
POST_SPLIT_MERGE_MIN_SEG_FRAMES = 4
POST_SPLIT_MERGE_MAX_GAP_FRAMES = 1
POST_SPLIT_MERGE_TWO_RATIO_THRESHOLD = 0.60
POST_SPLIT_MERGE_MAX_FILL_GAP_FRAMES = 6
ENABLE_QUALITY_STATS = False

# pipeline
ENABLE_PIPELINE_PARALLEL = True
ANALYZE_WORKERS = 8
EXPORT_WORKERS = 6
QUEUE_MAXSIZE = 4
MP_START_METHOD = "spawn"
DEBUG_FRAME_START = int(os.environ.get("DEBUG_FRAME_START", "1"))
DEBUG_FRAME_END = int(os.environ.get("DEBUG_FRAME_END", "0"))

CSV_COLUMN_ORDER = [
    'frame', 'bee_count', 'hornet_count',
    'camera_motion_dx', 'camera_motion_dy',
    'track_id', 'raw_track_id', 'class', 'detected', 'source', 'state', 'confidence',
    'is_first_frame', 'is_last_frame', 'area',
    'review_large_area', 'review_class_conflict', 'review_duplicate_conflict',
    'x', 'y', 'w', 'h',
    'x1', 'y1', 'x2', 'y2'
]

# ===================================================================================================================================


def compute_iou(box1, box2):
    x1_min, y1_min = box1[0] - box1[2] / 2, box1[1] - box1[3] / 2
    x1_max, y1_max = box1[0] + box1[2] / 2, box1[1] + box1[3] / 2
    x2_min, y2_min = box2[0] - box2[2] / 2, box2[1] - box2[3] / 2
    x2_max, y2_max = box2[0] + box2[2] / 2, box2[1] + box2[3] / 2

    inter_x_min = max(x1_min, x2_min)
    inter_y_min = max(y1_min, y2_min)
    inter_x_max = min(x1_max, x2_max)
    inter_y_max = min(y1_max, y2_max)
    if inter_x_max <= inter_x_min or inter_y_max <= inter_y_min:
        return 0.0

    inter_area = (inter_x_max - inter_x_min) * (inter_y_max - inter_y_min)
    area1 = box1[2] * box1[3]
    area2 = box2[2] * box2[3]
    union = area1 + area2 - inter_area
    if union <= 0:
        return 0.0
    return inter_area / union


def bbox_distance(box1, box2):
    return float(np.hypot(box1[0] - box2[0], box1[1] - box2[1]))

class BeeBehaviorAnalyzer:
    def _class_label(self, cls):
        if self.modules['species_rules']:
            return 'bee' if int(cls) == self.bee_class_id else 'hornet'
        names = getattr(self, 'class_names', {})
        if isinstance(names, (list, tuple)):
            return str(names[int(cls)]) if 0 <= int(cls) < len(names) else str(int(cls))
        return str(names.get(int(cls), names.get(str(int(cls)), str(int(cls)))))

    def __init__(self, model_path, scale_dict, bee_class_id=0, hornet_class_id=1, load_model=True, postprocess_config=None):
        config = postprocess_config
        self.postprocess_config = load_config() if config is None else load_config(
            config.get('preset'), overrides=config
        )
        self.parameters = self.postprocess_config['parameters']
        self.modules = self.postprocess_config['modules']
        self.model = None
        self.model_path = model_path
        if load_model:
            print(f"Loading model from {model_path}...")
            self.model = YOLO(model_path)
        self.class_names = getattr(self.model, 'names', {})
        self.scale_dict = scale_dict
        self.bee_class_id = bee_class_id
        self.hornet_class_id = hornet_class_id
        self.track_colors = {}
        self.enable_relink_debug = bool(self.parameters["ENABLE_RELINK_DEBUG"])
        self.reset_video_state()

    def reset_video_state(self):
        self.track_memory = {}
        self.dormant_tracks = {}
        self.slip_candidates = {}
        self.raw_to_stable = {}
        self.next_stable_id = 1
        self.prev_bee_centroid = None
        self.edge_track_history = {}
        self.prev_gray_for_cam = None
        self.max_lost_frames = 1
        self.retrieval_window = 1
        self.max_drop_interp_frames = 1
        self.min_reappear_delay_frames = 1
        self.pending_empty_confirm_frames = 1
        self.hornet_occlusion_hold_frames = 1
        self.recent_bee_centers = []
        self.prev_frame_bee_centers = []
        self.frame_width = 0
        self.frame_height = 0
        self.current_edge_margin = float(self.parameters["EDGE_MARGIN_PX"])
        self.current_median_bee_w = 40.0
        self.current_fps = 25.0
        self.current_scale_px_per_cm = 0.0
        self.current_camera_motion = {
            "active": False,
            "dx": 0.0,
            "dy": 0.0,
            "support": 0,
        }

    def _configure_temporal_windows(self, fps):
        fps_use = max(1.0, float(fps) if fps else 25.0)
        self.max_lost_frames = max(1, int(np.ceil(self.parameters["MAX_LOST_SECONDS"] * fps_use)))
        self.retrieval_window = max(1, int(np.ceil(self.parameters["RETRIEVAL_WINDOW_SECONDS"] * fps_use)))
        self.max_drop_interp_frames = max(1, int(np.ceil(self.parameters["MAX_DROP_INTERP_SECONDS"] * fps_use)))
        self.min_reappear_delay_frames = max(1, int(np.ceil(self.parameters["MIN_REAPPEAR_DELAY_SECONDS"] * fps_use)))
        self.pending_empty_confirm_frames = max(1, int(np.ceil(self.parameters["PENDING_EMPTY_CONFIRM_SECONDS"] * fps_use)))
        self.hornet_occlusion_hold_frames = max(1, int(np.ceil(self.parameters["HORNET_OCCLUSION_HOLD_SECONDS"] * fps_use)))
        self.current_fps = float(fps_use)

    def close(self):
        try:
            self.reset_video_state()
            self.track_colors.clear()
            self.model = None
            cv2.destroyAllWindows()
        except Exception:
            pass
        try:
            if torch is not None and torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
        gc.collect()

    def generate_color(self, track_id):
        if track_id not in self.track_colors:
            self.track_colors[track_id] = (
                random.randint(100, 255),
                random.randint(100, 255),
                random.randint(100, 255)
            )
        return self.track_colors[track_id]

    # ---------------------- ROI Utilities ----------------------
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

    def _is_hornet_occluding(self, box, detections, iou_thresh=0.15):
        if not self.modules['species_rules']:
            return False
        bx, by, bw, bh = box
        diag_ref = max(1.0, float(np.hypot(bw, bh)))
        for det in detections:
            if det.get("cls") != self.hornet_class_id:
                continue
            hbox = det["box"]
            if compute_iou(box, hbox) >= iou_thresh:
                return True
            dx = float(hbox[0] - bx)
            dy = float(hbox[1] - by)
            if np.hypot(dx, dy) <= 0.9 * diag_ref:
                return True
        return False

    def _valid_relink_timing(self, frames_diff, min_delay_override=None):
        min_delay = self.min_reappear_delay_frames if min_delay_override is None else max(1, int(min_delay_override))
        return min_delay <= int(frames_diff) <= self.retrieval_window

    def _drop_max_dx_px(self):
        return max(1.0, 5.0 * max(1.0, float(self.current_median_bee_w)))

    def _relink_roi_similarity(self, roi_old, roi_new):
        if not self.modules["roi_similarity"]:
            return 0.0
        return self.compare_roi(roi_old, roi_new)

    def _relink_score_gate(self, gate_with_appearance, gate_without_appearance):
        return gate_with_appearance if self.modules["roi_similarity"] else gate_without_appearance

    def _memory_ref_cls(self, mem):
        return int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id)))

    def _effective_det_cls(self, det, ref_cls):
        if not self.modules['species_rules']:
            return int(det.get('cls', -1))
        det_cls = int(det.get("cls", -1))
        det_conf = float(det.get("conf", 0.0))
        ref_cls_i = int(ref_cls)
        if ref_cls_i == int(self.bee_class_id) and det_cls == int(self.hornet_class_id):
            if det_conf < float(self.parameters["HORNET_CLASS_SWITCH_MIN_CONF"]):
                return int(self.bee_class_id)
        if ref_cls_i == int(self.hornet_class_id) and det_cls == int(self.bee_class_id):
            if det_conf < float(self.parameters["BEE_CLASS_SWITCH_MIN_CONF"]):
                return int(self.hornet_class_id)
        return det_cls

    def _is_disappear_near_edge(self, box):
        if self.frame_width <= 0 or self.frame_height <= 0:
            return False
        return self._is_near_edge(box, self.frame_width, self.frame_height, self.current_edge_margin)

    def _is_edge_exit_track(self, mem):
        history = list(mem.get("history", []))
        hist_need = max(4, int(self.parameters["EDGE_EXIT_HISTORY_FRAMES"]))
        if len(history) < hist_need:
            return False
        boxes = [np.array(box, dtype=float) for _, box in history[-hist_need:]]
        distances = [
            self._distance_to_nearest_edge(box, self.frame_width, self.frame_height)
            for box in boxes
        ]
        if not distances or distances[-1] > float(self.current_edge_margin):
            return False
        tol = float(self.parameters["EDGE_EXIT_MONO_TOL_PX"])
        deltas = [float(distances[idx] - distances[idx - 1]) for idx in range(1, len(distances))]
        inward_steps = sum(1 for dv in deltas if dv <= tol)
        min_inward = max(2, int(np.ceil(0.65 * len(deltas))))
        if inward_steps < min_inward:
            return False
        total_drop = float(distances[0] - distances[-1])
        min_drop = max(float(self.parameters["EDGE_EXIT_MIN_TOTAL_DROP_PX"]), 0.20 * float(self.current_edge_margin))
        return total_drop >= min_drop

    def _overlap_det_priority(self, det):
        raw_id = int(det.get("raw_track_id", -1))
        sid = self.raw_to_stable.get(raw_id, None)
        if sid is not None and sid in self.track_memory:
            mem = self.track_memory[sid]
            confirmed = 1 if mem.get("confirmed", False) else 0
            detected_count = int(mem.get("detected_count", 0))
            hits = int(mem.get("hits", 0))
            return (confirmed, detected_count, hits, float(det.get("conf", 0.0)))
        return (0, 0, 0, float(det.get("conf", 0.0)))

    def _drop_speed_cm_s(self, old_x, old_y, new_x, new_y, frames_diff):
        if self.current_scale_px_per_cm <= 0 or self.current_fps <= 0:
            return None
        dt = max(1e-6, float(frames_diff) / float(self.current_fps))
        dist_px = float(np.hypot(float(new_x) - float(old_x), float(new_y) - float(old_y)))
        return float(dist_px / float(self.current_scale_px_per_cm) / dt)

    def _drop_speed_ok(self, old_x, old_y, new_x, new_y, frames_diff, ref_h=1.0):
        if not self.modules['drop_relink'] or not self.modules['species_rules']:
            return False
        speed_cm_s = self._drop_speed_cm_s(old_x, old_y, new_x, new_y, frames_diff)
        if speed_cm_s is not None:
            return float(self.parameters["DROP_SPEED_MIN_CM_S"]) <= speed_cm_s <= float(self.parameters["DROP_SPEED_MAX_CM_S"])
        dy = float(new_y) - float(old_y)
        h_ref = max(1.0, float(ref_h))
        speed_h = dy / max(1.0, float(frames_diff) * h_ref)
        return float(self.parameters["DROP_SPEED_MIN_H_PER_FRAME_FALLBACK"]) <= speed_h <= float(self.parameters["DROP_SPEED_MAX_H_PER_FRAME_FALLBACK"])

    def _is_likely_duplicate_new_detection(self, det, active_stable_ids, frame_id):
        if not self.modules['duplicate_suppression']:
            return False
        dbox = det["box"]
        dcls = int(det.get("cls", -1))
        for sid, mem in self.track_memory.items():
            if (self.modules['conservative_assignment'] or self.modules['guard_missing_owners']) and sid not in active_stable_ids:
                continue  # A rejected old identity must not erase a new observation.
            if not mem.get("confirmed", False):
                continue
            if sid not in active_stable_ids and (frame_id - int(mem.get("last_frame", frame_id))) > int(self.parameters["DUPLICATE_RECENT_FRAMES"]):
                continue
            mem_cls = int(mem.get("dominant_cls", mem["cls"]))
            if mem_cls != dcls:
                continue
            mbox = mem["bbox"]
            iou = compute_iou(mbox, dbox)
            dx = abs(float(mbox[0]) - float(dbox[0]))
            dy = abs(float(mbox[1]) - float(dbox[1]))
            w_ref = max(1.0, min(float(mbox[2]), float(dbox[2])))
            h_ref = max(1.0, min(float(mbox[3]), float(dbox[3])))
            ox1, oy1 = float(mbox[0] - mbox[2] / 2), float(mbox[1] - mbox[3] / 2)
            ox2, oy2 = float(mbox[0] + mbox[2] / 2), float(mbox[1] + mbox[3] / 2)
            nx1, ny1 = float(dbox[0] - dbox[2] / 2), float(dbox[1] - dbox[3] / 2)
            nx2, ny2 = float(dbox[0] + dbox[2] / 2), float(dbox[1] + dbox[3] / 2)
            inter_w = max(0.0, min(ox2, nx2) - max(ox1, nx1))
            inter_h = max(0.0, min(oy2, ny2) - max(oy1, ny1))
            contain = (inter_w * inter_h) / max(1.0, float(dbox[2] * dbox[3]))
            if iou >= float(self.parameters["NEW_TRACK_SUPPRESS_IOU"]) or contain >= 0.82:
                return True
            if dx <= 0.28 * w_ref and dy <= 0.55 * h_ref:
                return True
        return False

    def _is_cross_class_conflict_new_detection(self, det, active_stable_ids, frame_id):
        if not self.modules['duplicate_suppression'] or not self.modules['species_rules']:
            return False
        dbox = det["box"]
        dcls = int(det.get("cls", -1))
        dconf = float(det.get("conf", 0.0))
        for sid, mem in self.track_memory.items():
            if (self.modules['conservative_assignment'] or self.modules['guard_missing_owners']) and sid not in active_stable_ids:
                continue  # Missing hosts cannot erase observations of another class.
            if not mem.get("confirmed", False):
                continue
            if sid not in active_stable_ids and (frame_id - int(mem.get("last_frame", frame_id))) > int(self.parameters["DUPLICATE_RECENT_FRAMES"]):
                continue
            mem_cls = int(mem.get("dominant_cls", mem["cls"]))
            if mem_cls == dcls:
                continue
            if int(self._effective_det_cls(det, mem_cls)) != mem_cls:
                continue
            mbox = mem["bbox"]
            if not self._is_duplicate_overlap(mbox, dbox):
                continue
            recent_host = (
                int(frame_id - int(mem.get("last_frame", frame_id))) <= max(1, int(self.max_lost_frames) + 1)
                or int(mem.get("id_lock_until", 0)) >= int(frame_id)
            )
            if not recent_host:
                continue
            host_conf = float(mem.get("conf", 0.0))
            switch_conf = float(self.parameters["BEE_CLASS_SWITCH_MIN_CONF"]) if mem_cls == int(self.hornet_class_id) else float(self.parameters["HORNET_CLASS_SWITCH_MIN_CONF"])
            overlap_iou = compute_iou(mbox, dbox)
            decisive_conf = max(switch_conf + 0.08, host_conf + 0.16)
            if dconf < decisive_conf:
                return True
            if overlap_iou >= 0.55 and dconf < host_conf + 0.24:
                return True
        return False

    def _best_hornet_occlusion_anchor(self, box, detections, frame_id):
        if not self.modules['species_rules']:
            return None
        bx, by, bw, bh = [float(v) for v in box]
        diag_ref = max(1.0, float(np.hypot(bw, bh)))
        best_rank = None
        best_box = None

        for det in detections:
            if int(det.get("cls", -1)) != int(self.hornet_class_id):
                continue
            hbox = np.array(det["box"], dtype=float)
            iou = float(compute_iou(box, hbox))
            dist = float(bbox_distance(box, hbox))
            if iou < 0.15 and dist > 0.9 * diag_ref:
                continue
            rank = (-iou, dist)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_box = hbox

        target_cls_i = int(self.bee_class_id)
        for sid, mem in self.track_memory.items():
            if not mem.get("confirmed", False):
                continue
            if mem.get("state") == "dead":
                continue
            mem_cls = int(mem.get("dominant_cls", mem.get("cls", -1)))
            if mem_cls == target_cls_i:
                continue
            recent = (
                int(frame_id - int(mem.get("last_frame", frame_id))) <= max(1, int(self.max_lost_frames) + 1)
                or int(mem.get("id_lock_until", 0)) >= int(frame_id)
            )
            if not recent:
                continue
            mbox = np.array(mem.get("bbox", box), dtype=float)
            iou = float(compute_iou(box, mbox))
            dist = float(bbox_distance(box, mbox))
            if iou < 0.15 and dist > 0.9 * diag_ref:
                continue
            rank = (-iou, dist)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_box = mbox
        return best_box

    def _overlaps_recent_locked_opposite(self, det, target_cls, frame_id):
        if not self.modules['species_rules']:
            return False
        dbox = det["box"]
        target_cls_i = int(target_cls)
        for sid, mem in self.track_memory.items():
            if not mem.get("confirmed", False):
                continue
            if mem.get("state") == "dead":
                continue
            mem_cls = int(mem.get("dominant_cls", mem.get("cls", -1)))
            if mem_cls == target_cls_i:
                continue
            recent = (
                int(frame_id - int(mem.get("last_frame", frame_id))) <= max(1, int(self.max_lost_frames) + 1)
                or int(mem.get("id_lock_until", 0)) >= int(frame_id)
            )
            if not recent:
                continue
            mbox = np.array(mem.get("bbox", dbox), dtype=float)
            if self._is_duplicate_overlap(mbox, dbox):
                return True
            if mem_cls == int(self.hornet_class_id) and target_cls_i == int(self.bee_class_id):
                dist = float(bbox_distance(mbox, dbox))
                area_ref = max(1.0, float(mbox[2] * mbox[3]))
                if dist <= 0.85 * np.sqrt(area_ref):
                    return True
        return False

    def estimate_blur(self, frame):
        cache = getattr(self, '_frame_features', None)
        if cache is not None:
            return cache.blur(self._processing_frame, frame)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        return float(cv2.Laplacian(gray, cv2.CV_64F).var())

    def adaptive_nms_iou(self, frame):
        blur = self.estimate_blur(frame)
        if blur < 20:
            return max(0.45, self.parameters["CUSTOM_NMS_IOU"] - 0.12)
        if blur < 40:
            return max(0.50, self.parameters["CUSTOM_NMS_IOU"] - 0.08)
        if blur > 120:
            return min(0.72, self.parameters["CUSTOM_NMS_IOU"] + 0.05)
        return self.parameters["CUSTOM_NMS_IOU"]

    def custom_nms(self, boxes, track_ids, classes, confidences, nms_iou):
        detections = []
        for det_index, (box, tid, cls, conf) in enumerate(zip(boxes, track_ids, classes, confidences)):
            detections.append({
                "box": np.array(box, dtype=float),
                "observed_box": np.array(box, dtype=float),
                "det_index": det_index,
                "raw_track_id": int(tid),
                "cls": int(cls),
                "conf": float(conf),
                "review_duplicate_conflict": 0
            })
        detections.sort(key=lambda d: d["conf"], reverse=True)

        if not self.modules['duplicate_suppression']:
            return detections
        keep = []
        for det in detections:
            replaced = False
            dropped = False
            for i, k in enumerate(keep):
                if not self.modules['species_rules'] and k['cls'] != det['cls']:
                    continue
                iou = compute_iou(det["box"], k["box"])
                if iou <= nms_iou:
                    continue
                if k["cls"] == self.bee_class_id and det["cls"] == self.hornet_class_id:
                    det["review_duplicate_conflict"] = 1
                    keep[i]["review_duplicate_conflict"] = 1
                    allow_override = (
                        (not self.parameters["NEVER_SUPPRESS_BEE_BY_HORNET"])
                        and det["conf"] >= float(self.parameters["HORNET_OVERRIDE_MIN_CONF"])
                        and (det["conf"] - k["conf"]) >= float(self.parameters["HORNET_OVERRIDE_CONF_MARGIN"])
                    )
                    if allow_override:
                        keep[i] = det
                        replaced = True
                    else:
                        dropped = True
                else:
                    k["review_duplicate_conflict"] = 1
                    det["review_duplicate_conflict"] = 1
                    pri_keep = self._overlap_det_priority(k)
                    pri_new = self._overlap_det_priority(det)
                    if pri_new > pri_keep:
                        keep[i] = det
                        replaced = True
                    else:
                        dropped = True
                break
            if not dropped and not replaced:
                keep.append(det)
        return keep

    def _main_confidence_threshold(self):
        if self.postprocess_config.get('confidence_policy') == 'dual_stream_v1' and not self.modules['dual_confidence']:
            return float(self.parameters['LOW_DET_CONF_THRESHOLD'])
        return float(self.parameters['MAIN_DET_CONF_THRESHOLD'])

    def _split_main_and_low_conf_detections(self, detections):
        main = []
        low = []
        main_thr = self._main_confidence_threshold()
        low_thr = float(self.parameters["LOW_DET_CONF_THRESHOLD"])
        for det in detections:
            c = float(det.get("conf", 0.0))
            if c >= main_thr:
                main.append(det)
            elif c >= low_thr:
                low.append(det)
        return main, low

    def _continue_low_confidence(self, low, main, frame, frame_id, active, all_data, frame_details, video_name, scale):
        """Second pass: weak observations may support, but never create, identities."""
        if not self.modules['dual_confidence']:
            return
        margin = float(self.parameters['ASSIGNMENT_AMBIGUITY_MARGIN'])
        limit = float(self.parameters['LOW_CONF_MAX_SECONDS']) * self.current_fps
        proposals = []
        for det in low:
            sid = self.raw_to_stable.get(det['raw_track_id'])
            mem = self.track_memory.get(sid)
            if not mem or not mem.get('confirmed') or mem.get('state') == 'dead' or sid in active:
                continue
            if mem.get('raw_track_id') != det['raw_track_id']:
                continue
            gap = frame_id - int(mem['last_frame'])
            if gap < 1 or gap > self.max_lost_frames or (gap > 1 and not self.modules['gap_recovery']):
                continue
            if frame_id - mem.get('last_main_frame', mem['last_frame']) > limit:
                continue
            if int(det['cls']) != int(self._memory_ref_cls(mem)):
                continue
            ref = self._predict_track_box(mem, frame_id)
            size = max(1., float(np.sqrt(max(1., ref[2]*ref[3]))))
            cost = float(bbox_distance(ref, det['box'])) / size
            area = max(1., float(det['box'][2]*det['box'][3]))
            ratio = max(area, size*size) / min(area, size*size)
            if cost > self.parameters['ADJACENT_RESIDUAL_FACTOR'] or ratio > self.parameters['STABLE_SIZE_RATIO_BASE']:
                continue
            rivals = [float(bbox_distance(ref, other['box'])) / size for other in main + low
                      if other is not det and int(other['cls']) == int(det['cls'])]
            for other_sid, other in self.track_memory.items():
                if other_sid == sid or other.get('state') == 'dead' or self._memory_ref_cls(other) != int(det['cls']):
                    continue
                if 0 <= frame_id-int(other['last_frame']) <= self.max_lost_frames:
                    other_ref = self._predict_track_box(other, frame_id)
                    rivals.append(float(bbox_distance(other_ref, det['box'])) /
                                  max(1., float(np.sqrt(max(1., other_ref[2]*other_ref[3])))))
            if rivals and min(rivals) - cost < margin:
                callback = getattr(self, '_diagnostic_callback', None)
                if callback:
                    callback(dict(frame=frame_id, track_id=sid, det_index=det.get('det_index', -1),
                                  raw_track_id=int(det['raw_track_id']), route='rejected_candidate',
                                  rejection_reason='ambiguous_low_confidence'))
                continue
            proposals.append((sid, det))
        # Reject duplicate ownership rather than choosing whichever detection came first.
        for sid, det in proposals:
            if sum(owner == sid for owner, _ in proposals) != 1:
                continue
            if not self._association_allowed(sid, det, frame_id, active):
                continue
            mem = self.track_memory[sid]
            det['_association_route'] = 'low_conf_support'
            det['_low_conf_support'] = True
            self._retrofit_interpolation_sequence(all_data, frame_details, video_name, scale, sid,
                self._class_label(self._memory_ref_cls(mem)), mem['last_frame'], mem['bbox'],
                frame_id, det['box'], 'interp')
            self._update_track(sid, det, frame, frame_id)
            active.add(sid)
            self.slip_candidates.pop(sid, None)

    def _low_conf_hint_score(self, slip_info, low_conf_detections):
        if not bool(self.modules["low_conf_hints"]) or not low_conf_detections:
            return 0.0
        cls_id = int(slip_info.get("cls", self.bee_class_id))
        ref_raw_id = int(slip_info.get("raw_track_id", -1))
        old_box = np.array(slip_info.get("last_position", [0.0, 0.0, 1.0, 1.0]), dtype=float)
        old_x, old_y = float(old_box[0]), float(old_box[1])
        max_dist = max(8.0, float(self.parameters["LOW_CONF_HINT_MAX_DIST"]) * max(1.0, float(self.current_median_bee_w)))
        best = 0.0
        for det in low_conf_detections:
            if int(self._effective_det_cls(det, cls_id)) != cls_id:
                continue
            dbox = np.array(det["box"], dtype=float)
            dist = float(bbox_distance(old_box, dbox))
            if dist > max_dist:
                continue
            conf = float(det.get("conf", 0.0))
            conf_norm = max(0.0, min(1.0, conf / max(1e-6, float(self.parameters["MAIN_DET_CONF_THRESHOLD"]))))
            dist_norm = 1.0 - (dist / max(1e-6, max_dist))
            dy = float(dbox[1] - old_y)
            dy_bonus = 0.10 if dy > 0.0 else -0.05
            det_raw_id = int(det.get("raw_track_id", -999999))
            same_raw = (ref_raw_id >= 0) and (det_raw_id == ref_raw_id)
            raw_bonus = 0.30 if same_raw else 0.0
            raw_penalty = 0.18 if (ref_raw_id >= 0 and not same_raw) else 0.0
            score = conf_norm * dist_norm + dy_bonus + raw_bonus - raw_penalty
            if score > best:
                best = score
        return max(0.0, min(1.0, best))

    def _soft_compete_penalty(self, det_box, relink_sid, frame_id, relink_dist):
        det_box = np.array(det_box, dtype=float)
        penalty = 0.0
        for sid, mem in self.track_memory.items():
            if int(sid) == int(relink_sid):
                continue
            if not mem.get("confirmed", False):
                continue
            if mem.get("state") == "dead":
                continue
            if (int(frame_id) - int(mem.get("last_frame", frame_id))) > max(1, int(self.max_lost_frames)):
                continue
            comp_box = np.array(mem.get("bbox", det_box), dtype=float)
            comp_dist = float(bbox_distance(det_box, comp_box))
            margin_px = float(self.parameters["RELINK_COMPETE_MARGIN"]) * max(1.0, min(float(det_box[2]), float(comp_box[2])))
            if comp_dist + margin_px < float(relink_dist):
                gap = (float(relink_dist) - float(comp_dist)) / max(1.0, margin_px)
                penalty = max(penalty, min(0.35, 0.12 + 0.10 * max(0.0, gap)))
        return penalty

    def _is_duplicate_overlap(self, box_a, box_b):
        iou = compute_iou(box_a, box_b)
        if iou >= float(self.parameters["NEW_TRACK_SUPPRESS_IOU"]):
            return True
        dx = abs(float(box_a[0]) - float(box_b[0]))
        dy = abs(float(box_a[1]) - float(box_b[1]))
        w_ref = max(1.0, min(float(box_a[2]), float(box_b[2])))
        h_ref = max(1.0, min(float(box_a[3]), float(box_b[3])))
        if dx <= float(self.parameters["NEW_TRACK_SUPPRESS_DX_FACTOR"]) * w_ref and dy <= float(self.parameters["NEW_TRACK_SUPPRESS_DY_FACTOR"]) * h_ref:
            return True
        ax1, ay1 = float(box_a[0] - box_a[2] / 2), float(box_a[1] - box_a[3] / 2)
        ax2, ay2 = float(box_a[0] + box_a[2] / 2), float(box_a[1] + box_a[3] / 2)
        bx1, by1 = float(box_b[0] - box_b[2] / 2), float(box_b[1] - box_b[3] / 2)
        bx2, by2 = float(box_b[0] + box_b[2] / 2), float(box_b[1] + box_b[3] / 2)
        inter_w = max(0.0, min(ax2, bx2) - max(ax1, bx1))
        inter_h = max(0.0, min(ay2, by2) - max(ay1, by1))
        inter_area = inter_w * inter_h
        contain = inter_area / max(1.0, float(box_b[2] * box_b[3]))
        return contain >= 0.82

    def _try_overlap_first_reuse(self, frame_id, det, active_stable_ids):
        if not self.modules['overlap_id_reuse']:
            return None
        det_box = np.array(det["box"], dtype=float)
        det_cls = int(det.get("cls", -1))
        best_sid = None
        best_rank = None
        for sid, mem in self.track_memory.items():
            if sid in active_stable_ids:
                continue
            if mem.get("state") == "dead":
                continue
            if not mem.get("confirmed", False):
                continue
            frames_diff = int(frame_id - int(mem.get("last_frame", frame_id)))
            if frames_diff != 1:
                continue
            if mem.get("state") == "pending_lost":
                continue
            if self._is_edge_exit_track(mem):
                continue
            if self._raw_id_claim_conflict(det, sid, frame_id):
                continue
            mem_cls = int(mem.get("dominant_cls", mem.get("cls", -1)))
            if int(self._effective_det_cls(det, mem_cls)) != mem_cls or det_cls != mem_cls:
                continue
            mem_box = np.array(mem.get("bbox", det_box), dtype=float)
            if not self._is_duplicate_overlap(mem_box, det_box):
                continue

            dist = float(bbox_distance(mem_box, det_box))
            area_ref = max(1.0, float(mem_box[2] * mem_box[3]))
            dist_gate = 2.4 * np.sqrt(area_ref)
            dy = float(det_box[1] - mem_box[1])
            if dy < -0.35 * max(1.0, float(mem_box[3])):
                continue
            if dist > dist_gate and not (dy > 0.0 and self._drop_speed_ok(mem_box[0], mem_box[1], det_box[0], det_box[1], frames_diff, ref_h=mem_box[3])):
                continue

            iou = compute_iou(mem_box, det_box)
            rank = (-float(iou), float(dist), int(frames_diff), int(sid))
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_sid = int(sid)
        return best_sid

    def _stable_gate(self, det_box, mem, frame_id=None):
        mem_box = mem["bbox"] if isinstance(mem, dict) else mem
        area_ref = max(1.0, mem_box[2] * mem_box[3])
        dist_gate = self.parameters["STABLE_MATCH_DIST_FACTOR"] * np.sqrt(area_ref)
        size_ratio_w = max(det_box[2], mem_box[2]) / max(1.0, min(det_box[2], mem_box[2]))
        size_ratio_h = max(det_box[3], mem_box[3]) / max(1.0, min(det_box[3], mem_box[3]))
        size_gate = self.parameters["STABLE_SIZE_RATIO_BASE"]
        if isinstance(mem, dict):
            use_frame = int(mem.get("last_frame", 0) if frame_id is None else frame_id)
            if use_frame <= int(mem.get("size_relax_until", -1)):
                size_gate = self.parameters["STABLE_SIZE_RATIO_RELAXED"]
        size_ok = size_ratio_w < size_gate and size_ratio_h < size_gate
        iou = compute_iou(det_box, mem_box)
        dist = bbox_distance(det_box, mem_box)
        return (dist <= dist_gate or iou >= self.parameters["STABLE_MATCH_IOU_MIN"]) and size_ok

    def _coarse_match_candidate(self, mem, det, frame_id):
        """Cheap prefilter before expensive conflict/overlap checks."""
        if self._is_recent_hornet_occluded_bee(mem, frame_id):
            return True
        det_box = np.array(det["box"], dtype=float)
        mem_box = np.array(mem.get("bbox", det_box), dtype=float)
        area_ref = max(1.0, float(mem_box[2] * mem_box[3]), float(det_box[2] * det_box[3]))
        scale = float(np.sqrt(area_ref))
        frames_diff = max(1, int(frame_id - int(mem.get("last_frame", frame_id))))
        size_ratio_w = max(float(det_box[2]), float(mem_box[2])) / max(1.0, min(float(det_box[2]), float(mem_box[2])))
        size_ratio_h = max(float(det_box[3]), float(mem_box[3])) / max(1.0, min(float(det_box[3]), float(mem_box[3])))
        if size_ratio_w > 5.5 or size_ratio_h > 5.5:
            return False
        dx = abs(float(det_box[0] - mem_box[0]))
        dy = abs(float(det_box[1] - mem_box[1]))
        loose_x = max(80.0, scale * (3.0 + 0.45 * min(frames_diff, 12)))
        loose_y = max(100.0, scale * (4.2 + 0.60 * min(frames_diff, 12)))
        if dx <= loose_x and dy <= loose_y:
            return True
        return compute_iou(det_box, mem_box) >= max(0.003, float(self.parameters["STABLE_MATCH_IOU_MIN"]) * 0.15)

    def _allow_direct_track_match(self, mem, det, frame_id):
        if mem.get("state") in ("dead", "pending_lost"):
            return False
        frames_diff = int(frame_id - int(mem.get("last_frame", frame_id)))
        if frames_diff > 1 and not self.modules['gap_recovery']:
            return False
        direct_limit = int(self.max_lost_frames)
        if (
            int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id))) == int(self.bee_class_id)
            and self._is_recent_hornet_occluded_bee(mem, frame_id)
        ):
            direct_limit = max(direct_limit, int(self._hornet_occlusion_recovery_limit()))
        if frames_diff <= 0 or frames_diff > direct_limit:
            return False
        if self._is_edge_exit_track(mem):
            return False
        old_x, old_y, _, old_h = [float(v) for v in mem["bbox"]]
        new_x, new_y = [float(v) for v in det["box"][:2]]
        dy = float(new_y - old_y)
        dx = abs(float(new_x - old_x))
        min_dy = max(float(self.parameters["PENDING_DROP_HINT_MIN_DY_PX"]), float(self.parameters["PENDING_DROP_HINT_MIN_DY_FACTOR"]) * max(1.0, old_h))
        if (
            frames_diff >= 2
            and dy >= min_dy
            and dx <= self._drop_max_dx_px()
            and self._drop_speed_ok(old_x, old_y, new_x, new_y, frames_diff, ref_h=old_h)
        ):
            return False
        return True

    def _is_recent_hornet_occluded_bee(self, mem, frame_id):
        if not self.modules['hornet_occlusion'] or not self.modules['species_rules']:
            return False
        if int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id))) != int(self.bee_class_id):
            return False
        if not mem.get("confirmed", False):
            return False
        recover_until = int(mem.get("hornet_occl_until", -1))
        occl_start = mem.get("hornet_occl_start")
        if occl_start is None and recover_until < int(frame_id):
            return False
        frames_gap = int(frame_id - int(mem.get("last_frame", frame_id)))
        return 0 < frames_gap <= int(self._hornet_occlusion_recovery_limit())

    def _hornet_occlusion_recovery_limit(self):
        return max(1, int(self.max_lost_frames), min(int(self.hornet_occlusion_hold_frames), int(self.retrieval_window)))

    def _mark_hornet_occlusion_contact(self, mem, frame_id, detections):
        if not self.modules['hornet_occlusion'] or not self.modules['species_rules']:
            return False
        if int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id))) != int(self.bee_class_id):
            return False
        anchor_box = self._best_hornet_occlusion_anchor(mem.get("bbox", [0.0, 0.0, 1.0, 1.0]), detections, frame_id)
        if anchor_box is None:
            return False
        limit = int(self._hornet_occlusion_recovery_limit())
        mem["hornet_occl_until"] = max(int(mem.get("hornet_occl_until", -1)), int(frame_id + limit))
        mem["hornet_occl_anchor_box"] = np.array(anchor_box, dtype=float)
        mem["hornet_occl_anchor_frame"] = int(frame_id)
        return True

    def _hornet_occlusion_reference_boxes(self, mem, frame_id, det_box):
        refs = [("bbox", np.array(mem.get("bbox", det_box), dtype=float))]
        anchor_box = mem.get("hornet_occl_anchor_box", None)
        anchor_frame = int(mem.get("hornet_occl_anchor_frame", -1))
        if anchor_box is not None and 0 <= anchor_frame and int(frame_id - anchor_frame) <= int(self._hornet_occlusion_recovery_limit()):
            refs.append(("anchor", np.array(anchor_box, dtype=float)))
        return refs

    def _should_hold_bee_occlusion(self, mem, frame_id, detections):
        if not self.modules['hornet_occlusion'] or not self.modules['species_rules']:
            return False
        if (self.modules['separate_identity_memory']
                and frame_id - mem.get('last_frame', frame_id) >
                float(self.parameters['HORNET_IDENTITY_MEMORY_SECONDS']) * self.current_fps):
            return False
        if int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id))) != int(self.bee_class_id):
            return False
        box = np.array(mem.get("bbox", [0.0, 0.0, 1.0, 1.0]), dtype=float)
        if self._is_hornet_occluding(box, detections):
            return True
        pseudo_det = {"box": box}
        if self._overlaps_recent_locked_opposite(pseudo_det, self.bee_class_id, frame_id):
            return True
        occl_start = mem.get("hornet_occl_start")
        if occl_start is None:
            return False
        occl_age = int(frame_id - int(occl_start))
        return 0 <= occl_age <= int(self._hornet_occlusion_recovery_limit())

    def _hornet_occlusion_resume_gate(self, det_box, mem, frame_id):
        if not self._is_recent_hornet_occluded_bee(mem, frame_id):
            return False
        det_box = np.array(det_box, dtype=float)
        base_box = np.array(mem.get("bbox", det_box), dtype=float)
        area_ref = max(1.0, float(base_box[2] * base_box[3]))
        dist_gate = 3.2 * np.sqrt(area_ref)
        for _, ref_box in self._hornet_occlusion_reference_boxes(mem, frame_id, det_box):
            dist = float(bbox_distance(ref_box, det_box))
            iou = float(compute_iou(ref_box, det_box))
            size_ratio_w = max(float(det_box[2]), float(base_box[2])) / max(1.0, min(float(det_box[2]), float(base_box[2])))
            size_ratio_h = max(float(det_box[3]), float(base_box[3])) / max(1.0, min(float(det_box[3]), float(base_box[3])))
            size_ok = size_ratio_w < max(float(self.parameters["STABLE_SIZE_RATIO_RELAXED"]), 4.2) and size_ratio_h < max(float(self.parameters["STABLE_SIZE_RATIO_RELAXED"]), 4.2)
            if size_ok and (dist <= dist_gate or iou >= 0.01):
                return True
        return False

    def _matches_recent_hornet_occluded_bee(self, det, frame_id, active_stable_ids=None):
        det_cls = int(det.get("cls", -1))
        if det_cls != int(self.bee_class_id):
            return False
        active_stable_ids = set(active_stable_ids or [])
        for sid, mem in self.track_memory.items():
            if sid in active_stable_ids:
                continue
            if mem.get("state") == "dead":
                continue
            if not self._is_recent_hornet_occluded_bee(mem, frame_id):
                continue
            if int(self._effective_det_cls(det, self._memory_ref_cls(mem))) != int(self.bee_class_id):
                continue
            if self._hornet_occlusion_resume_gate(det["box"], mem, frame_id):
                return True
        return False

    def _raw_id_claim_conflict(self, det, candidate_sid, frame_id):
        raw_id = int(det.get("raw_track_id", -1))
        if raw_id < 0:
            return False
        owner_sid = self.raw_to_stable.get(raw_id, None)
        if owner_sid is None or int(owner_sid) == int(candidate_sid):
            return False
        owner = self.track_memory.get(int(owner_sid), None)
        if owner is None or owner.get("state") == "dead":
            return False
        owner_cls = int(owner.get("dominant_cls", owner.get("cls", -1)))
        det_cls_eff = int(self._effective_det_cls(det, owner_cls))
        if (self.modules['species_rules'] and not self.modules['conservative_assignment']
                and owner_cls == int(self.bee_class_id) and det_cls_eff == int(self.bee_class_id)):
            return False
        recent_limit = max(int(self._hornet_occlusion_recovery_limit()), 2)
        owner_recent = (
            owner.get("confirmed", False)
            and (
                int(frame_id - int(owner.get("last_frame", frame_id))) <= recent_limit
                or owner.get("state") == "pending_lost"
                or int(owner.get("id_lock_until", 0)) >= int(frame_id)
            )
        )
        return bool(owner_recent)

    def _try_hornet_occlusion_resume(self, frame_id, det, active_stable_ids):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules['hornet_occlusion'] or not self.modules['species_rules']:
            return None
        if int(det.get("cls", -1)) != int(self.bee_class_id):
            return None
        best_sid = None
        best_rank = None
        for sid, mem in self.track_memory.items():
            if sid in active_stable_ids:
                continue
            if mem.get("state") == "dead":
                continue
            if not self._is_recent_hornet_occluded_bee(mem, frame_id):
                continue
            if int(self._effective_det_cls(det, self._memory_ref_cls(mem))) != int(self.bee_class_id):
                continue
            if self._raw_id_claim_conflict(det, sid, frame_id):
                continue
            if not self._hornet_occlusion_resume_gate(det["box"], mem, frame_id):
                continue
            det_box = np.array(det["box"], dtype=float)
            best_geom = None
            for ref_tag, ref_box in self._hornet_occlusion_reference_boxes(mem, frame_id, det_box):
                dist = float(bbox_distance(ref_box, det_box))
                iou = float(compute_iou(ref_box, det_box))
                geom_rank = (0 if ref_tag == "anchor" else 1, dist, -iou)
                if best_geom is None or geom_rank < best_geom:
                    best_geom = geom_rank
            app_sim = float(self._embedding_similarity(mem.get("reid"), det.get("reid")))
            same_raw = int(det.get("raw_track_id", -999999)) == int(mem.get("raw_track_id", -1))
            rank = (
                0 if same_raw else 1,
                best_geom[0] if best_geom is not None else 1,
                best_geom[1] if best_geom is not None else 1e9,
                -app_sim,
                best_geom[2] if best_geom is not None else 0.0,
                int(sid)
            )
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_sid = int(sid)
        return best_sid

    def _relink_diag_hit(self, diag, key):
        if self.enable_relink_debug and diag is not None and key in diag:
            diag[key] += 1

    def _has_downward_reappear_hint(self, mem, detections):
        if not self.modules['drop_relink'] or not self.modules['species_rules']:
            return False
        if int(self._memory_ref_cls(mem)) != int(self.bee_class_id):
            return False
        last_box = mem["bbox"]
        cls_id = self._memory_ref_cls(mem)
        ref_raw_id = int(mem.get("raw_track_id", -1))
        old_x, old_y, old_w, old_h = [float(v) for v in last_box]
        min_dy = max(1.0, min(float(self.parameters["PENDING_DROP_HINT_MIN_DY_PX"]), float(self.parameters["PENDING_DROP_HINT_MIN_DY_FACTOR"]) * max(1.0, old_h)))
        max_dx = self._drop_max_dx_px()
        for det in detections:
            if int(self._effective_det_cls(det, cls_id)) != int(cls_id):
                continue
            x, y, w, h = [float(v) for v in det["box"]]
            dy = y - old_y
            if dy < min_dy:
                continue
            dx = abs(x - old_x)
            if dx > max_dx:
                continue
            area_ratio = max(
                max(1.0, float(old_w * old_h)),
                max(1.0, float(w * h))
            ) / max(1.0, min(float(old_w * old_h), float(w * h)))
            if area_ratio > float(self.parameters["PENDING_DROP_HINT_MAX_AREA_RATIO"]):
                continue
            if not self._drop_speed_ok(old_x, old_y, x, y, 1, ref_h=old_h):
                continue
            if ref_raw_id >= 0 and int(det.get("raw_track_id", -999999)) == ref_raw_id:
                return True
            if self._is_recent_region_sparse(x, y, min(old_w, w)):
                return True
        return False

    def _update_recent_bee_history(self, frame_id, detections):
        if not self.modules['species_rules']:
            return
        centers = []
        for det in detections:
            if int(det.get("cls", -1)) != int(self.bee_class_id):
                continue
            x, y, w, h = [float(v) for v in det["box"]]
            centers.append((x, y, max(1.0, min(w, h))))
        self.recent_bee_centers.append((int(frame_id), centers))
        keep = max(1, int(self.parameters["DROP_OCCUPANCY_LOOKBACK_FRAMES"]))
        if len(self.recent_bee_centers) > keep:
            self.recent_bee_centers = self.recent_bee_centers[-keep:]

    def _estimate_camera_motion(self, frame):
        cache = getattr(self, '_frame_features', None)
        if cache is not None:
            return cache.motion(self._processing_frame, frame)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        max_dim = max(int(os.environ.get("DETECTION_MOTION_MAX_DIM", "480") or 480), 120)
        scale = min(1.0, float(max_dim) / float(max(1, max(w, h))))
        if scale < 1.0:
            gray_small = cv2.resize(gray, (max(1, int(round(w * scale))), max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
        else:
            gray_small = gray
        blur = cv2.GaussianBlur(gray_small, (5, 5), 0)
        if self.prev_gray_for_cam is None:
            self.prev_gray_for_cam = blur
            return {"valid": False, "dx": 0.0, "dy": 0.0, "mag": 0.0}
        try:
            shift_xy, _ = cv2.phaseCorrelate(np.float32(self.prev_gray_for_cam), np.float32(blur))
            inv_scale = 1.0 / max(1e-6, float(scale))
            dx = float(shift_xy[0]) * inv_scale
            dy = float(shift_xy[1]) * inv_scale
            motion = {"valid": True, "dx": dx, "dy": dy, "mag": float(np.hypot(dx, dy))}
        except Exception:
            motion = {"valid": False, "dx": 0.0, "dy": 0.0, "mag": 0.0}
        self.prev_gray_for_cam = blur
        return motion

    def _detect_camera_motion_from_bees(self, detections, phase_motion):
        if not self.modules['species_rules']:
            self.current_camera_motion = {'active': False, 'dx': 0.0, 'dy': 0.0, 'support': 0}
            return dict(self.current_camera_motion)
        bee_points = []
        for det in detections:
            if int(det.get("cls", -1)) != int(self.bee_class_id):
                continue
            x, y = [float(v) for v in det["box"][:2]]
            bee_points.append((x, y))

        result = {"active": False, "dx": 0.0, "dy": 0.0, "support": 0}
        prev_points = list(self.prev_frame_bee_centers)
        self.prev_frame_bee_centers = list(bee_points)
        if (
            len(prev_points) < int(self.parameters["CAMERA_MOTION_MIN_SUPPORT"])
            or len(bee_points) < int(self.parameters["CAMERA_MOTION_MIN_SUPPORT"])
            or not bool(phase_motion.get("valid", False))
        ):
            self.current_camera_motion = dict(result)
            return result

        phase_dx = float(phase_motion.get("dx", 0.0))
        phase_dy = float(phase_motion.get("dy", 0.0))
        phase_mag = float(phase_motion.get("mag", 0.0))
        if phase_mag < float(self.parameters["CAMERA_MOTION_MIN_MAG_PX"]):
            self.current_camera_motion = dict(result)
            return result

        match_gate = max(
            6.0,
            float(self.parameters["CAMERA_MOTION_MATCH_DIST_FACTOR"]) * max(1.0, float(self.current_median_bee_w)) + 0.5 * phase_mag,
        )
        used_curr = set()
        displacements = []
        for px, py in prev_points:
            best_idx = None
            best_dist = None
            target_x = float(px + phase_dx)
            target_y = float(py + phase_dy)
            for idx, (cx, cy) in enumerate(bee_points):
                if idx in used_curr:
                    continue
                dist = float(np.hypot(cx - target_x, cy - target_y))
                if dist > match_gate:
                    continue
                if best_dist is None or dist < best_dist:
                    best_dist = dist
                    best_idx = idx
            if best_idx is None:
                continue
            used_curr.add(best_idx)
            cx, cy = bee_points[best_idx]
            displacements.append((float(cx - px), float(cy - py)))

        if len(displacements) < int(self.parameters["CAMERA_MOTION_MIN_SUPPORT"]):
            self.current_camera_motion = dict(result)
            return result

        dx_vals = np.array([d[0] for d in displacements], dtype=np.float32)
        dy_vals = np.array([d[1] for d in displacements], dtype=np.float32)
        med_dx = float(np.median(dx_vals))
        med_dy = float(np.median(dy_vals))
        residual_gate = max(3.0, float(self.parameters["CAMERA_MOTION_RESIDUAL_FACTOR"]) * max(1.0, float(self.current_median_bee_w)))
        support = 0
        for dx, dy in displacements:
            if float(np.hypot(dx - med_dx, dy - med_dy)) <= residual_gate:
                support += 1
        if support < max(int(self.parameters["CAMERA_MOTION_MIN_SUPPORT"]), int(np.ceil(float(self.parameters["CAMERA_MOTION_SUPPORT_RATIO"]) * len(displacements)))):
            self.current_camera_motion = dict(result)
            return result

        med_mag = float(np.hypot(med_dx, med_dy))
        if med_mag < float(self.parameters["CAMERA_MOTION_MIN_MAG_PX"]):
            self.current_camera_motion = dict(result)
            return result

        align_cos = ((med_dx * phase_dx) + (med_dy * phase_dy)) / max(1e-6, med_mag * phase_mag)
        if align_cos < float(self.parameters["CAMERA_MOTION_PHASE_ALIGN_COS"]):
            self.current_camera_motion = dict(result)
            return result

        if abs(med_mag - phase_mag) > max(3.0, 0.75 * phase_mag):
            self.current_camera_motion = dict(result)
            return result

        result = {
            "active": True,
            "dx": -med_dx,
            "dy": -med_dy,
            "support": int(support),
        }
        self.current_camera_motion = dict(result)
        return result

    def _recent_bee_presence_count(self, x, y, ref_size):
        r = max(6.0, float(ref_size) * float(self.parameters["DROP_OCCUPANCY_RADIUS_FACTOR"]))
        rr = r * r
        cnt = 0
        for _, centers in self.recent_bee_centers:
            for cx, cy, _ in centers:
                dx = float(x) - float(cx)
                dy = float(y) - float(cy)
                if dx * dx + dy * dy <= rr:
                    cnt += 1
        return cnt

    def _is_recent_region_sparse(self, x, y, ref_size):
        return self._recent_bee_presence_count(x, y, ref_size) <= 1

    def _make_slip_candidate(self, mem, frame_id):
        vx = 0.0
        vy = 0.0
        hist = mem.get("history", [])
        if len(hist) >= 2:
            f1, b1 = hist[-2]
            f2, b2 = hist[-1]
            dt = max(1, int(f2 - f1))
            vx = float((b2[0] - b1[0]) / dt)
            vy = float((b2[1] - b1[1]) / dt)
        return {
            'disappeared_at': int(frame_id),
            'last_position': np.array(mem['bbox'], dtype=float),
            'last_roi': mem.get('roi'),
            'cls': int(mem.get("dominant_cls", mem['cls'])),
            'raw_track_id': int(mem.get("raw_track_id", -1)),
            'last_velocity': (vx, vy),
            'edge_disappear': bool(self._is_edge_exit_track(mem))
        }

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

    def _predict_track_box(self, mem, frame_id):
        history = mem.get("history", [])
        if len(history) < 2:
            return np.array(mem["bbox"], dtype=float)
        f1, b1 = history[-2]
        f2, b2 = history[-1]
        dt = max(1, f2 - f1)
        vx = (b2[0] - b1[0]) / dt
        vy = (b2[1] - b1[1]) / dt
        df = max(1, frame_id - f2)
        pred = np.array([b2[0] + vx * df, b2[1] + vy * df, b2[2], b2[3]], dtype=float)
        return pred

    def _build_match_cost(self, mem, det, frame_id):
        pred_box = self._predict_track_box(mem, frame_id)
        det_box = det["box"]
        area_ref = max(1.0, pred_box[2] * pred_box[3])
        s = np.sqrt(area_ref)
        dx = abs(det_box[0] - pred_box[0]) / max(1.0, 1.2 * s)
        dy = abs(det_box[1] - pred_box[1]) / max(1.0, 1.8 * s)
        size_cost = abs(det_box[2] - pred_box[2]) / max(1.0, pred_box[2]) + abs(det_box[3] - pred_box[3]) / max(1.0, pred_box[3])
        iou = compute_iou(det_box, pred_box)
        app_sim = self._embedding_similarity(mem.get("reid"), det.get("reid"))
        app_cost = 1.0 - max(0.0, app_sim)
        total = 0.50 * dx + 0.34 * dy + 0.08 * app_cost + 0.10 * size_cost - 0.18 * iou
        return float(total), float(app_sim)

    def _match_to_existing_tracks(self, detections, frame_id):
        self._association_detections = detections
        self._association_costs = {}
        self._association_cost_frame = frame_id
        self._association_recent = [(sid, mem) for sid, mem in self.track_memory.items()
            if mem.get('state') != 'dead' and 0 < frame_id-int(mem['last_frame']) <= self.max_lost_frames]
        assignments = {}
        used_stable = set()

        for i, det in enumerate(detections):
            raw_id = det["raw_track_id"]
            if raw_id not in self.raw_to_stable:
                continue
            stable_id = self.raw_to_stable[raw_id]
            if stable_id not in self.track_memory:
                continue
            if self.track_memory[stable_id].get("state") == "dead":
                continue
            if stable_id in used_stable:
                continue
            mem = self.track_memory[stable_id]
            if not self._association_allowed(stable_id, det, frame_id, used_stable):
                continue
            if not self._allow_direct_track_match(mem, det, frame_id):
                continue
            if self._raw_id_claim_conflict(det, stable_id, frame_id):
                continue
            mem_ref_cls = self._memory_ref_cls(mem)
            hornet_resume = self._is_recent_hornet_occluded_bee(mem, frame_id)
            if (
                int(mem_ref_cls) == int(self.bee_class_id)
                and self._overlaps_recent_locked_opposite(det, mem_ref_cls, frame_id)
                and not hornet_resume
            ):
                continue
            if int(self._effective_det_cls(det, mem_ref_cls)) != int(mem_ref_cls):
                continue
            area_ref = max(1.0, mem["bbox"][2] * mem["bbox"][3])
            lock_dist_gate = 2.2 * np.sqrt(area_ref)
            lock_iou_gate = 0.02
            is_locked = mem.get("id_lock_until", 0) >= frame_id
            if (
                (is_locked and (bbox_distance(det["box"], mem["bbox"]) <= lock_dist_gate or compute_iou(det["box"], mem["bbox"]) >= lock_iou_gate))
                or self._stable_gate(det["box"], mem, frame_id=frame_id)
                or self._hornet_occlusion_resume_gate(det["box"], mem, frame_id)
            ):
                assignments[i] = stable_id
                used_stable.add(stable_id)

        remain_det_idx = [i for i in range(len(detections)) if i not in assignments]
        remain_tracks = [
            sid for sid, mem in self.track_memory.items()
            if sid not in used_stable
            and mem.get("state") != "dead"
            and not bool(self._is_edge_exit_track(mem))
            and mem.get("state") != "pending_lost"
            and 0 < int(frame_id - int(mem.get("last_frame", frame_id))) <= (
                max(
                    int(self.max_lost_frames),
                    int(self._hornet_occlusion_recovery_limit())
                )
                if self._is_recent_hornet_occluded_bee(mem, frame_id)
                else int(self.max_lost_frames)
            )
        ]
        if remain_det_idx and remain_tracks:
            cost_mat = np.full((len(remain_tracks), len(remain_det_idx)), 1e6, dtype=np.float32)
            for r, sid in enumerate(remain_tracks):
                mem = self.track_memory[sid]
                mem_ref_cls = self._memory_ref_cls(mem)
                hornet_resume = self._is_recent_hornet_occluded_bee(mem, frame_id)
                for c, di in enumerate(remain_det_idx):
                    det = detections[di]
                    if not self._association_allowed(sid, det, frame_id, used_stable):
                        continue
                    if not self._allow_direct_track_match(mem, det, frame_id):
                        continue
                    if not self._coarse_match_candidate(mem, det, frame_id):
                        continue
                    if self._raw_id_claim_conflict(det, sid, frame_id):
                        continue
                    if (
                        int(mem_ref_cls) == int(self.bee_class_id)
                        and self._overlaps_recent_locked_opposite(det, mem_ref_cls, frame_id)
                        and not hornet_resume
                    ):
                        continue
                    if int(self._effective_det_cls(det, mem_ref_cls)) != int(mem_ref_cls):
                        continue
                    if not (
                        self._stable_gate(det["box"], mem, frame_id=frame_id)
                        or self._hornet_occlusion_resume_gate(det["box"], mem, frame_id)
                    ):
                        continue
                    cost, app_sim = self._build_match_cost(mem, det, frame_id)
                    if hornet_resume:
                        cost -= 0.28
                    cost_mat[r, c] = cost

            if linear_sum_assignment is not None:
                rows, cols = linear_sum_assignment(cost_mat)
                for r, c in zip(rows, cols):
                    if cost_mat[r, c] > self.parameters["MATCH_COST_GATE"]:
                        continue
                    sid = remain_tracks[r]
                    di = remain_det_idx[c]
                    assignments[di] = sid
                    used_stable.add(sid)
            else:
                pairs = []
                for r in range(cost_mat.shape[0]):
                    for c in range(cost_mat.shape[1]):
                        pairs.append((float(cost_mat[r, c]), r, c))
                pairs.sort(key=lambda x: x[0])
                used_r = set()
                used_c = set()
                for cost, r, c in pairs:
                    if r in used_r or c in used_c:
                        continue
                    if cost > self.parameters["MATCH_COST_GATE"]:
                        continue
                    sid = remain_tracks[r]
                    di = remain_det_idx[c]
                    assignments[di] = sid
                    used_r.add(r)
                    used_c.add(c)
                    used_stable.add(sid)

        return assignments

    def _association_allowed(self, sid, det, frame_id, used=()):
        def reject(reason):
            callback = getattr(self, '_diagnostic_callback', None)
            if callback is not None:
                callback(dict(frame=int(frame_id), track_id=int(sid), det_index=det.get('det_index', -1),
                    route='rejected_candidate', rejection_reason=reason, raw_track_id=int(det['raw_track_id'])))
            return False
        mem = self.track_memory.get(sid)
        if mem is None or sid in used or int(mem['last_frame']) >= frame_id:
            return reject('identity_already_occupied_or_unavailable')
        reserved = getattr(self, '_association_reservations', {})
        if sid in reserved and reserved[sid] is not det:
            return reject('identity_reserved_for_other_detection')
        gap = frame_id - int(mem['last_frame'])
        if gap > 1 and not self.modules['gap_recovery']:
            return reject('gap_recovery_disabled')
        risky = (gap > 1 and self.modules['guard_gap_assignment']) or (
            self.raw_to_stable.get(det['raw_track_id']) == sid and self.modules['guard_raw_continuation'])
        if not (self.modules['conservative_assignment'] or risky):
            return True
        cache = getattr(self, '_association_costs', {}) if getattr(self, '_association_cost_frame', None) == frame_id else {}
        def cost(memory, target):
            key = (id(memory), int(memory['last_frame']), tuple(float(v) for v in target['box']))
            if key in cache:
                return cache[key]
            ref = self._predict_track_box(memory, frame_id) if frame_id-int(memory['last_frame']) <= self.max_lost_frames else memory['bbox']
            size = max(1.0, float(np.sqrt(max(1.0, ref[2]*ref[3]))))
            value = float(bbox_distance(ref, target['box'])/size)
            cache[key] = value
            return value
        chosen = cost(mem, det)
        if gap <= self.max_lost_frames and chosen > float(self.parameters['ADJACENT_RESIDUAL_FACTOR']):
            return reject('prediction_residual')
        margin = float(self.parameters['ASSIGNMENT_AMBIGUITY_MARGIN'])
        recent = self._association_recent if getattr(self, '_association_cost_frame', None) == frame_id else self.track_memory.items()
        alternatives = [cost(other, det) for other_sid, other in recent
            if other_sid != sid and other_sid not in used and other.get('state') != 'dead'
            and self._memory_ref_cls(other) == self._memory_ref_cls(mem)
            and (self.modules['gap_recovery'] or frame_id-int(other['last_frame']) == 1)
            and 0 < frame_id-int(other['last_frame']) <= self.max_lost_frames]
        alternatives.extend(cost(mem, other) for other in getattr(self, '_association_detections', [])
            if other is not det and int(other['cls']) == int(det['cls']))
        if alternatives and min(alternatives)-chosen < margin:
            return reject('ambiguous_candidates')
        return True

    def _record_association(self, sid, det, frame_id, previous, box):
        callback = getattr(self, '_diagnostic_callback', None)
        if callback is None:
            return
        observed = det.get('observed_box', det['box'])
        shifted = float(np.linalg.norm(np.asarray(box)-np.asarray(observed)))
        gap = frame_id-int(previous['last_frame']) if previous else 0
        changed = previous is None or previous.get('raw_track_id') != det.get('raw_track_id')
        if changed or gap > 1 or shifted > 1e-6 or det.get('_low_conf_support'):
            callback(dict(frame=int(frame_id), track_id=int(sid), det_index=det.get('det_index', -1),
                route=det.get('_association_route', 'new' if previous is None else 'adjacent_match'),
                raw_track_id=int(det['raw_track_id']), previous_raw_id=previous.get('raw_track_id') if previous else None,
                gap_frames=max(0, gap-1), previous_frame=previous.get('last_frame') if previous else None,
                observed_box=[float(v) for v in observed], output_box=[float(v) for v in box],
                coordinate_adjustment=shifted, rejection_reason=None))

    def _geometry_hard_invalid(self, old_box, new_box, dist_factor):
        ox, oy, ow, oh = [float(v) for v in old_box]
        nx, ny, nw, nh = [float(v) for v in new_box]
        dy = float(ny - oy)
        dist = float(np.hypot(float(nx - ox), float(ny - oy)))
        dist_gate = float(dist_factor) * np.sqrt(max(1.0, float(ow * oh)))
        if dy < -1.2 * max(oh, nh):
            return True, dist, dy, dist_gate
        if dist > dist_gate:
            return True, dist, dy, dist_gate
        return False, dist, dy, dist_gate

    def _try_drop_relink(self, frame, frame_id, det, low_conf_detections=None, diag=None):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules['drop_relink'] or not self.modules['species_rules']:
            return None
        if int(det.get("cls", -1)) != int(self.bee_class_id):
            return None
        x, y, w, h = det["box"]
        roi_new = None
        if self.modules["roi_similarity"]:
            roi_new, _ = self.extract_roi(frame, x, y, w, h)
        score_gate = self._relink_score_gate(self.parameters["DROP_RELINK_SIM_THRESH"], self.parameters["DROP_RELINK_SCORE_GATE_NO_APP"])
        candidates = []

        for slip_id, slip_info in list(self.slip_candidates.items()):
            mem = self.track_memory.get(int(slip_id), None)
            if mem is None or mem.get("state") != "pending_lost":
                continue
            if bool(slip_info.get("edge_disappear", False)):
                continue
            if int(slip_info.get("cls", -1)) != int(self.bee_class_id):
                continue
            frames_diff = frame_id - int(slip_info['disappeared_at'])
            if frames_diff > self.retrieval_window:
                del self.slip_candidates[slip_id]
                continue
            if not self._valid_relink_timing(frames_diff, min_delay_override=1):
                self._relink_diag_hit(diag, "timing")
                continue
            if int(self._effective_det_cls(det, slip_info['cls'])) != int(slip_info['cls']):
                self._relink_diag_hit(diag, "class")
                continue
            if self._raw_id_claim_conflict(det, slip_id, frame_id):
                self._relink_diag_hit(diag, "class")
                continue

            old_box = np.array(slip_info['last_position'], dtype=float)
            old_x, old_y, old_w, old_h = [float(v) for v in old_box]
            dx = float(x - old_x)
            dy = float(y - old_y)
            dist = float(np.hypot(dx, dy))
            if dy <= 0.0:
                self._relink_diag_hit(diag, "dist")
                continue
            horizontal_shift = abs(float(x - old_x))
            max_horizontal = self._drop_max_dx_px()
            if horizontal_shift > max_horizontal:
                self._relink_diag_hit(diag, "dist")
                continue
            area_ratio = max(
                max(1.0, float(old_w * old_h)),
                max(1.0, float(w * h))
            ) / max(1.0, min(float(old_w * old_h), float(w * h)))
            if area_ratio > float(self.parameters["PENDING_DROP_HINT_MAX_AREA_RATIO"]):
                self._relink_diag_hit(diag, "size")
                continue
            occ_count = self._recent_bee_presence_count(x, y, min(old_w, float(w)))
            is_sparse_target = self._is_recent_region_sparse(x, y, min(old_w, float(w)))
            sim = self._relink_roi_similarity(slip_info.get('last_roi'), roi_new)
            if not self._drop_speed_ok(old_x, old_y, x, y, frames_diff, ref_h=old_h):
                self._relink_diag_hit(diag, "timing")
                continue
            if occ_count >= int(self.parameters["DROP_OCCUPANCY_STRONG_COUNT"]):
                min_dy = float(self.parameters["DROP_OCCUPANCY_MIN_DY_FACTOR"]) * max(1.0, old_h)
                min_dist = float(self.parameters["DROP_OCCUPANCY_DIST_FACTOR"]) * max(1.0, old_h)
                if dy < min_dy and dist < min_dist:
                    self._relink_diag_hit(diag, "dist")
                    continue

            occupy_pen = 0.07 * max(0.0, float(occ_count))
            compete_pen = self._soft_compete_penalty(det["box"], slip_id, frame_id, dist)
            low_conf_bonus = float(self.parameters["LOW_CONF_HINT_WEIGHT"]) * float(self._low_conf_hint_score(slip_info, low_conf_detections))
            same_raw_bonus = 0.24 if int(det.get("raw_track_id", -999999)) == int(slip_info.get("raw_track_id", -1)) and int(slip_info.get("raw_track_id", -1)) >= 0 else 0.0

            score = (
                -0.0018 * horizontal_shift
                -0.0004 * max(0.0, dy)
                +0.0016 * max(0.0, min(old_w, float(w)) * 2.0 - horizontal_shift)
                +0.0010 * min(frames_diff, 30.0)
                +(0.0025 * float(self.parameters["DROP_EMPTY_PRIOR_BONUS"]) if is_sparse_target else 0.0)
                +(0.55 * sim if self.modules["roi_similarity"] else 0.0)
                +low_conf_bonus
                +same_raw_bonus
                -occupy_pen
                -compete_pen
            )
            if score >= score_gate:
                candidates.append((
                    float(horizontal_shift),
                    float(dist),
                    int(frames_diff),
                    -float(score),
                    int(slip_info['disappeared_at']),
                    int(slip_id)
                ))
            else:
                self._relink_diag_hit(diag, "score")

        if not candidates:
            return None
        candidates.sort(key=lambda t: (t[0], t[1], t[2], t[3], t[4], t[5]))
        return int(candidates[0][5])

    def _try_general_relink(self, frame, frame_id, det, low_conf_detections=None, diag=None):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules['general_relink'] or not self.modules['species_rules']:
            return None
        if int(det.get("cls", -1)) != int(self.bee_class_id):
            return None
        x, y, w, h = det["box"]
        roi_new = None
        if self.modules["roi_similarity"]:
            roi_new, _ = self.extract_roi(frame, x, y, w, h)
        score_gate = self._relink_score_gate(self.parameters["GENERAL_RELINK_SIM_THRESH"], self.parameters["GENERAL_RELINK_SCORE_GATE_NO_APP"])
        candidates = []

        for slip_id, slip_info in list(self.slip_candidates.items()):
            mem = self.track_memory.get(int(slip_id), None)
            if mem is None or mem.get("state") != "pending_lost":
                continue
            if bool(slip_info.get("edge_disappear", False)):
                continue
            if int(slip_info.get("cls", -1)) != int(self.bee_class_id):
                continue
            frames_diff = frame_id - int(slip_info['disappeared_at'])
            if not self._valid_relink_timing(frames_diff, min_delay_override=None):
                self._relink_diag_hit(diag, "timing")
                continue
            if int(self._effective_det_cls(det, slip_info['cls'])) != int(slip_info['cls']):
                self._relink_diag_hit(diag, "class")
                continue
            if self._raw_id_claim_conflict(det, slip_id, frame_id):
                self._relink_diag_hit(diag, "class")
                continue

            old_box = np.array(slip_info['last_position'], dtype=float)
            invalid, dist, dy, dist_gate = self._geometry_hard_invalid(old_box, det["box"], dist_factor=float(self.parameters["GENERAL_RELINK_DIST_FACTOR"]) * 1.15)
            if invalid:
                self._relink_diag_hit(diag, "dist")
                continue

            old_x, old_y, old_w, old_h = [float(v) for v in old_box]
            if not self._drop_speed_ok(old_x, old_y, x, y, max(1, frames_diff), ref_h=old_h):
                self._relink_diag_hit(diag, "timing")
                continue
            occ_count = self._recent_bee_presence_count(x, y, min(old_w, w))
            is_sparse_target = self._is_recent_region_sparse(x, y, min(old_w, w))
            sim = self._relink_roi_similarity(slip_info.get('last_roi'), roi_new)
            occupy_pen = 0.05 * max(0.0, float(occ_count))
            compete_pen = self._soft_compete_penalty(det["box"], slip_id, frame_id, dist)
            low_conf_bonus = float(self.parameters["LOW_CONF_HINT_WEIGHT"]) * float(self._low_conf_hint_score(slip_info, low_conf_detections))
            same_raw_bonus = 0.18 if int(det.get("raw_track_id", -999999)) == int(slip_info.get("raw_track_id", -1)) and int(slip_info.get("raw_track_id", -1)) >= 0 else 0.0

            score = (
                -0.06 * (dist / max(1.0, dist_gate))
                +0.0010 * min(frames_diff, 30.0)
                +0.0011 * max(0.0, dy)
                -0.0016 * max(0.0, -dy)
                +(0.0020 * float(self.parameters["DROP_EMPTY_PRIOR_BONUS"]) if is_sparse_target else 0.0)
                +(0.70 * sim if self.modules["roi_similarity"] else 0.0)
                +low_conf_bonus
                +same_raw_bonus
                -occupy_pen
                -compete_pen
            )
            if score >= score_gate:
                candidates.append((
                    float(abs(x - old_x)),
                    float(dist),
                    int(frames_diff),
                    -float(score),
                    int(slip_info['disappeared_at']),
                    int(slip_id)
                ))
            else:
                self._relink_diag_hit(diag, "score")

        if not candidates:
            return None
        candidates.sort(key=lambda t: (t[0], t[1], t[2], t[3], t[4], t[5]))
        return int(candidates[0][5])

    def _try_relaxed_nearest_relink(self, frame_id, det, low_conf_detections=None, diag=None):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules['general_relink'] or not self.modules['species_rules']:
            return None
        x, y, w, h = det["box"]
        best_match_id = None
        best_rank = None

        for slip_id, slip_info in list(self.slip_candidates.items()):
            frames_diff = frame_id - int(slip_info['disappeared_at'])
            if not self._valid_relink_timing(frames_diff, min_delay_override=None):
                self._relink_diag_hit(diag, "timing")
                continue
            if int(self._effective_det_cls(det, slip_info['cls'])) != int(slip_info['cls']):
                self._relink_diag_hit(diag, "class")
                continue

            old_box = np.array(slip_info['last_position'], dtype=float)
            invalid, dist, dy, dist_gate = self._geometry_hard_invalid(old_box, det["box"], dist_factor=3.6)
            if invalid:
                self._relink_diag_hit(diag, "dist")
                continue

            old_x, old_y, old_w, old_h = [float(v) for v in old_box]
            occ_count = self._recent_bee_presence_count(x, y, min(old_w, w))
            speed_pen = 0.0 if self._drop_speed_ok(old_x, old_y, x, y, max(1, frames_diff), ref_h=old_h) else 0.08
            edge_pen = 0.08 if bool(slip_info.get("edge_disappear", False)) else 0.0
            compete_pen = self._soft_compete_penalty(det["box"], slip_id, frame_id, dist)
            low_conf_bonus = float(self.parameters["LOW_CONF_HINT_WEIGHT"]) * float(self._low_conf_hint_score(slip_info, low_conf_detections))

            score = (
                dist / max(1.0, dist_gate)
                +0.35 * max(0.0, -dy) / max(1.0, old_h)
                -0.12 * max(0.0, dy) / max(1.0, old_h)
                +0.03 * max(0.0, float(occ_count))
                +speed_pen
                +edge_pen
                +compete_pen
                -low_conf_bonus
                -0.03 * min(frames_diff, 30.0)
            )
            rank = (
                float(abs(x - old_x)),
                float(dist),
                float(score),
                int(slip_info['disappeared_at']),
                int(slip_id)
            )
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_match_id = int(slip_id)

        return best_match_id

    def _new_track(self, det, frame, frame_id, stable_id=None, start_confirmed=False, duplicate_suspect=False):
        if stable_id is None:
            stable_id = self.next_stable_id
            self.next_stable_id += 1
        x, y, w, h = det["box"]
        roi, _ = self.extract_roi(frame, x, y, w, h)
        cls = det["cls"]
        init_hits = int(self.parameters["TENTATIVE_MIN_HITS"]) if start_confirmed else 1
        self.track_memory[stable_id] = {
            "last_main_frame": frame_id,
            "last_frame": frame_id,
            "bbox": np.array(det["box"], dtype=float),
            "cls": cls,
            "roi": roi,
            "conf": float(det["conf"]),
            "state": "active",
            "pending_since": None,
            "hits": init_hits,
            "confirmed": bool(start_confirmed),
            "dominant_cls": cls,
            "cls_votes": {self.bee_class_id: 0, self.hornet_class_id: 0},
            "raw_track_id": det["raw_track_id"],
            "id_lock_until": frame_id + 1,
            "reid": det.get("reid"),
            "history": [(frame_id, np.array(det["box"], dtype=float))],
            "hornet_occl_start": None,
            "hornet_occl_until": -1,
            "hornet_occl_anchor_box": None,
            "hornet_occl_anchor_frame": -1,
            "hornet_streak": 1 if int(cls) == int(self.hornet_class_id) else 0,
            "bee_streak": 1 if int(cls) == int(self.bee_class_id) else 0,
            "size_relax_until": -1,
            "duplicate_suspect": bool(duplicate_suspect),
            "detected_count": 1,
            "first_frame": int(frame_id),
            "confirmed_at": int(frame_id) if start_confirmed else None,
        }
        self.track_memory[stable_id]["cls_votes"][cls] += 1
        self.track_memory[stable_id]['raw_det_index'] = det.get('det_index', -1)
        self.track_memory[stable_id]['association_route'] = 'new'
        self._record_association(stable_id, det, frame_id, None, det['box'])
        self.raw_to_stable[det["raw_track_id"]] = stable_id
        return stable_id

    def _update_track(self, stable_id, det, frame, frame_id):
        mem = self.track_memory[stable_id]
        prev_box = np.array(mem["bbox"], dtype=float)
        x, y, w, h = det["box"]
        roi, _ = self.extract_roi(frame, x, y, w, h)

        cls_raw = int(det["cls"])
        det_conf = float(det.get("conf", 0.0))
        hornet_streak = int(mem.get("hornet_streak", 0))
        bee_streak = int(mem.get("bee_streak", 0))
        if cls_raw == int(self.hornet_class_id):
            hornet_streak += 1
        else:
            hornet_streak = 0
        if cls_raw == int(self.bee_class_id):
            bee_streak += 1
        else:
            bee_streak = 0
        mem["hornet_streak"] = int(hornet_streak)
        mem["bee_streak"] = int(bee_streak)
        cls_now = int(cls_raw)
        if (
            self.modules['species_rules'] and mem.get("confirmed", False)
            and int(mem.get("dominant_cls", cls_raw)) == int(self.bee_class_id)
            and cls_raw == int(self.hornet_class_id)
            and det_conf < float(self.parameters["HORNET_CLASS_SWITCH_MIN_CONF"])
            and hornet_streak < 2
        ):
            cls_now = int(self.bee_class_id)
        if (
            self.modules['species_rules'] and mem.get("confirmed", False)
            and int(mem.get("dominant_cls", cls_raw)) == int(self.hornet_class_id)
            and cls_raw == int(self.bee_class_id)
        ):
            cls_now = int(self.hornet_class_id)

        det_box_use = np.array(det["box"], dtype=float)
        if (
            not self.modules['preserve_observed_boxes'] and not det.get('_low_conf_support')
            and
            self.modules['species_rules'] and int(mem.get("dominant_cls", cls_now)) == int(self.bee_class_id)
            and det_conf < float(self.parameters["LOW_CONF_SMOOTH_CONF"])
        ):
            shift = float(np.hypot(float(det_box_use[0] - prev_box[0]), float(det_box_use[1] - prev_box[1])))
            max_shift = float(self.parameters["LOW_CONF_SMOOTH_MAX_SHIFT_H"]) * max(1.0, float(prev_box[3]))
            if shift <= max_shift:
                alpha = max(0.10, min(0.50, float(det_conf) / max(1e-6, float(self.parameters["LOW_CONF_SMOOTH_CONF"])) * 0.50))
                det_box_use = prev_box * (1.0 - alpha) + det_box_use * alpha
                x, y, w, h = [float(v) for v in det_box_use]
                roi, _ = self.extract_roi(frame, x, y, w, h)

        if self.modules['preserve_observed_boxes'] or det.get('_low_conf_support'):
            det_box_use = np.array(det.get('observed_box', det['box']), dtype=float)
            x, y, w, h = [float(v) for v in det_box_use]
            roi, _ = self.extract_roi(frame, x, y, w, h)
        self._record_association(stable_id, det, frame_id, mem, det_box_use)
        mem['raw_det_index'] = det.get('det_index', -1)
        mem['association_route'] = det.get('_association_route', 'adjacent_match')
        mem["last_frame"] = frame_id
        if not det.get('_low_conf_support'):
            mem['last_main_frame'] = frame_id
        mem["bbox"] = np.array(det_box_use, dtype=float)
        mem["roi"] = roi
        mem["conf"] = float(det["conf"])
        mem["state"] = "active"
        mem["pending_since"] = None
        mem["hornet_occl_start"] = None
        mem["hits"] += 1
        mem["detected_count"] = int(mem.get("detected_count", 0)) + 1
        mem["raw_track_id"] = det["raw_track_id"]
        if self.modules['conservative_assignment'] or self.modules['clear_raw_aliases']:
            for raw, owner in list(self.raw_to_stable.items()):
                if owner == stable_id and raw != det['raw_track_id']:
                    del self.raw_to_stable[raw]
        self.raw_to_stable[det["raw_track_id"]] = stable_id
        mem["reid"] = det.get("reid")
        mem["cls"] = int(cls_now)
        prev_area = max(1.0, float(prev_box[2] * prev_box[3]))
        new_area = max(1.0, float(w * h))
        area_ratio = max(prev_area, new_area) / min(prev_area, new_area)
        if area_ratio >= float(self.parameters["STABLE_SIZE_RELAX_TRIGGER"]):
            mem["size_relax_until"] = max(int(mem.get("size_relax_until", -1)), int(frame_id + self.parameters["STABLE_SIZE_RELAX_FRAMES"]))
        hist = mem.setdefault("history", [])
        hist.append((frame_id, np.array(det["box"], dtype=float)))
        if len(hist) > 8:
            del hist[0]

        mem["cls_votes"][cls_now] = mem["cls_votes"].get(cls_now, 0) + 1
        if mem["cls_votes"].get(cls_now, 0) >= mem["cls_votes"].get(mem["dominant_cls"], 0):
            mem["dominant_cls"] = cls_now

        need_hits = int(self.parameters["TENTATIVE_MIN_HITS"])
        if not mem["confirmed"] and mem["hits"] >= max(1, need_hits):
            mem["confirmed"] = True
            mem["confirmed_at"] = int(frame_id)

    def _is_static_track(self, mem):
        if self.modules['species_rules'] and self._memory_ref_cls(mem) != int(self.bee_class_id):
            return False
        history = mem.get("history", [])
        need = int(self.parameters["STATIC_HISTORY_MIN_HITS"])
        if not mem.get("confirmed", False) or len(history) < need or self._is_edge_exit_track(mem):
            return False
        boxes = np.asarray([box for _, box in history], dtype=float)
        span = float(np.hypot(np.ptp(boxes[:, 0]), np.ptp(boxes[:, 1])))
        size = max(1.0, min(float(mem["bbox"][2]), float(mem["bbox"][3])))
        return span <= float(self.parameters["STATIC_MAX_DISPLACEMENT_FACTOR"]) * size

    def _has_hornet_identity_memory(self, mem):
        anchor = int(mem.get('hornet_occl_anchor_frame', -1))
        return (self.modules['separate_identity_memory'] and self.modules['species_rules']
                and self.modules['hornet_occlusion'] and self._memory_ref_cls(mem) == int(self.bee_class_id)
                and anchor >= 0 and int(mem['last_frame']) - anchor <= self.retrieval_window)

    def _dormant_memory_limit(self, mem):
        seconds = float(self.parameters['DORMANT_STATIC_SECONDS']) if self.modules['dormant_static_relink'] else 0.0
        if self._has_hornet_identity_memory(mem):
            seconds = max(seconds, float(self.parameters['HORNET_IDENTITY_MEMORY_SECONDS']))
        return seconds * self.current_fps

    def _prune_dormant_tracks(self, frame_id):
        for sid, mem in list(self.dormant_tracks.items()):
            if frame_id - mem["last_frame"] > self._dormant_memory_limit(mem) or self.current_camera_motion.get("active", False):
                del self.dormant_tracks[sid]

    def _remember_dormant_track(self, stable_id, mem, frame_id):
        if not self._is_static_track(mem):
            return
        limit = self._dormant_memory_limit(mem)
        if frame_id - mem["last_frame"] > limit or self.current_camera_motion.get("active", False):
            return
        self.dormant_tracks[stable_id] = dict(mem, state="dormant")
        # Remove every historical raw-ID alias; dormant matching never trusts it.
        for raw_id, sid in list(self.raw_to_stable.items()):
            if sid == stable_id:
                del self.raw_to_stable[raw_id]

    def _try_dormant_static_relink(self, frame_id, det, active_stable_ids, detections=None):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules["dormant_static_relink"] and not (
                self.modules['separate_identity_memory'] and self.modules['hornet_occlusion']):
            return None
        self._prune_dormant_tracks(frame_id)
        if self.current_camera_motion.get("active", False):
            return None
        if float(det.get("conf", 0.0)) < self._main_confidence_threshold():
            return None
        for sid in active_stable_ids:
            active = self.track_memory.get(sid)
            if active is not None and self._memory_ref_cls(active) == int(det["cls"]) and self._is_duplicate_overlap(active["bbox"], det["box"]):
                return None
        # Include expiring tracks: assignment precedes retirement in this frame.
        candidates = dict(self.dormant_tracks)
        candidates.update({
            sid: mem for sid, mem in self.track_memory.items()
            if frame_id - mem["last_frame"] > self.max_lost_frames
        })
        matches = []
        for sid, mem in candidates.items():
            if sid in active_stable_ids or not self._is_static_track(mem):
                continue
            if not 0 < frame_id - mem["last_frame"] <= self._dormant_memory_limit(mem):
                continue
            if int(det["cls"]) != self._memory_ref_cls(mem) or self._raw_id_claim_conflict(det, sid, frame_id):
                continue
            old = mem["bbox"]
            new = det["box"]
            size_ratio = max(max(float(old[i]), float(new[i])) / max(1.0, min(float(old[i]), float(new[i]))) for i in (2, 3))
            size = max(1.0, min(float(old[2]), float(old[3]), float(new[2]), float(new[3])))
            if size_ratio > float(self.parameters["STATIC_RELINK_SIZE_RATIO"]):
                continue
            if bbox_distance(old, new) > float(self.parameters["STATIC_RELINK_DIST_FACTOR"]) * size:
                continue
            matches.append(sid)
        # Ambiguous stationary neighbours cannot establish identity.
        if len(matches) != 1:
            return None
        sid = matches[0]
        old = candidates[sid]['bbox']
        for other in detections or []:
            if other is det or int(other['cls']) != self._memory_ref_cls(candidates[sid]):
                continue
            box = other['box']
            size = max(1.0, min(float(old[2]), float(old[3]), float(box[2]), float(box[3])))
            ratio = max(max(float(old[i]), float(box[i])) / max(1.0, min(float(old[i]), float(box[i]))) for i in (2, 3))
            if (ratio <= float(self.parameters['STATIC_RELINK_SIZE_RATIO'])
                    and bbox_distance(old, box) <= float(self.parameters['STATIC_RELINK_DIST_FACTOR']) * size):
                return None
        self.track_memory[sid] = candidates[sid]
        self.dormant_tracks.pop(sid, None)
        self.slip_candidates.pop(sid, None)
        return sid

    def _cap_missing_interpolation(self, all_data, frame_details, current_rows, frame_id):
        if not self.modules["separate_identity_memory"]:
            return
        remove_ids = {
            sid for sid, mem in self.track_memory.items()
            if frame_id - mem["last_frame"] > (
                float(self.parameters['HORNET_POSITION_HOLD_SECONDS']) * self.current_fps
                if self._has_hornet_identity_memory(mem) else self.max_lost_frames)
        }
        current_rows[:] = [
            row for row in current_rows
            if row.get("detected", 0) or row["track_id"] not in remove_ids
        ]
        for sid in remove_ids:
            mem = self.track_memory[sid]
            last = int(mem['last_frame'])
            cleared_last, cleared_until = mem.get('_cleared_missing', (-1, -1))
            start = max(last + 1, cleared_until + 1) if cleared_last == last else last + 1
            self._remove_track_interp_in_range(
                all_data, frame_details, sid, start, frame_id - 1
            )
            mem['_cleared_missing'] = (last, frame_id - 1)

    def _clamp_drop_bbox(self, old_box, new_box):
        old_x, old_y, old_w, old_h = old_box
        new_x, new_y, new_w, new_h = new_box
        old_area = max(1.0, old_w * old_h)
        new_area = max(1.0, new_w * new_h)
        area_ratio = max(old_area, new_area) / min(old_area, new_area)
        if area_ratio > 2.4:
            return np.array([new_x, new_y, old_w, old_h], dtype=float)
        return np.array([new_x, new_y, new_w, new_h], dtype=float)

    def _is_near_edge(self, box, width, height, margin=None):
        if margin is None:
            margin = self.parameters['EDGE_MARGIN_PX']
        x, y, w, h = box
        return (x - w / 2 <= margin or x + w / 2 >= width - margin or
                y - h / 2 <= margin or y + h / 2 >= height - margin)

    def _distance_to_nearest_edge(self, box, width, height):
        x, y, w, h = box
        left = x - w / 2
        right = width - (x + w / 2)
        top = y - h / 2
        bottom = height - (y + h / 2)
        return float(min(left, right, top, bottom))

    def _update_edge_history(self, raw_track_id, frame_id, edge_distance):
        if raw_track_id is None or int(raw_track_id) < 0:
            return
        rid = int(raw_track_id)
        hist = self.edge_track_history.setdefault(rid, [])
        hist.append((int(frame_id), float(edge_distance)))
        if len(hist) > 6:
            del hist[0]

    def _edge_entry_priority(self, raw_track_id):
        if raw_track_id is None or int(raw_track_id) < 0:
            return True
        rid = int(raw_track_id)
        hist = self.edge_track_history.get(rid, [])
        if len(hist) < 3:
            return True
        dists = [v for _, v in hist[-3:]]
        return (dists[2] > dists[1] + 1.0) and (dists[1] > dists[0] + 1.0)

    def _prime_pending_candidates(self, frame, frame_id, active_stable_ids, detections):
        if not self.modules['species_rules']:
            return
        for stable_id, mem in list(self.track_memory.items()):
            if stable_id in active_stable_ids:
                continue
            if mem.get("state") in ("dead", "pending_lost"):
                continue
            if not mem.get("confirmed", False):
                continue
            if int(self._memory_ref_cls(mem)) != int(self.bee_class_id):
                continue
            frames_lost = frame_id - int(mem.get("last_frame", frame_id))
            if frames_lost <= 0 or frames_lost > self.max_lost_frames:
                continue

            x, y, w, h = mem["bbox"]
            roi_now, _ = self.extract_roi(frame, x, y, w, h)
            is_empty = self.roi_is_empty(mem.get("roi"), roi_now) if mem.get("roi") is not None else False
            has_drop_hint = self._has_downward_reappear_hint(mem, detections)
            if self._is_edge_exit_track(mem):
                continue
            hornet_cover_hold = self._should_hold_bee_occlusion(mem, frame_id, detections)
            if is_empty and hornet_cover_hold and not has_drop_hint:
                continue
            empty_confirmed = bool(is_empty) and int(frames_lost) >= int(self.pending_empty_confirm_frames)
            if not has_drop_hint and not empty_confirmed:
                continue

            mem["state"] = "pending_lost"
            if stable_id not in self.slip_candidates:
                slip = self._make_slip_candidate(mem, frame_id)
                self.slip_candidates[stable_id] = slip

    def _apply_conservation_relink(self, frame, frame_id, detections, unmatched_indices, width, height, camera_shift):
        if not self.modules['gap_recovery']:
            return {}
        if not self.modules['general_relink'] or not self.modules['species_rules']:
            return {}
        if camera_shift > 12.0:
            return {}

        bee_heights = [float(d["box"][3]) for d in detections if d["cls"] == self.bee_class_id]
        median_bee_h = float(np.median(bee_heights)) if bee_heights else 40.0
        edge_margin = max(1.0, 0.5 * median_bee_h)
        pending_ids = []
        for sid, info in self.slip_candidates.items():
            if sid not in self.track_memory:
                continue
            mem = self.track_memory[sid]
            if mem.get("state") == "dead":
                continue
            frames_diff = frame_id - int(info['disappeared_at'])
            if frames_diff > self.retrieval_window:
                continue
            if not self._valid_relink_timing(frames_diff, min_delay_override=1):
                continue
            pending_ids.append(sid)
        if not pending_ids or not unmatched_indices:
            return {}

        candidate_pairs = []
        score_gate = self._relink_score_gate(self.parameters["CONSERVE_RELINK_MIN_SCORE"], self.parameters["CONSERVE_RELINK_SCORE_GATE_NO_APP"])
        for i in unmatched_indices:
            det = detections[i]
            raw_id = det.get("raw_track_id", -1)
            edge_dist = self._distance_to_nearest_edge(det["box"], width, height)
            self._update_edge_history(raw_id, frame_id, edge_dist)
            if self._is_near_edge(det["box"], width, height, edge_margin) and self._edge_entry_priority(raw_id):
                continue

            roi_new = None
            if self.modules["roi_similarity"]:
                roi_new, _ = self.extract_roi(frame, det["box"][0], det["box"][1], det["box"][2], det["box"][3])

            for sid in pending_ids:
                slip = self.slip_candidates[sid]
                if int(self._effective_det_cls(det, slip['cls'])) != int(slip['cls']):
                    continue
                if self._is_near_edge(slip['last_position'], width, height, edge_margin):
                    continue

                old_x, old_y, old_w, old_h = slip['last_position']
                new_x, new_y, new_w, _ = det["box"]
                dx = float(new_x - old_x)
                dy = float(new_y - old_y)
                dist = float(np.hypot(dx, dy))
                if dist > self.parameters["GENERAL_RELINK_DIST_FACTOR"] * np.sqrt(max(1.0, float(old_w * old_h))):
                    continue
                if abs(dx) > min(float(old_w), float(new_w)) * 5.0:
                    continue

                sim = self._relink_roi_similarity(slip.get('last_roi'), roi_new)
                frames_diff = frame_id - int(slip['disappeared_at'])
                occ_count = self._recent_bee_presence_count(new_x, new_y, min(float(old_w), float(new_w)))
                sparse_target = self._is_recent_region_sparse(new_x, new_y, min(float(old_w), float(new_w)))
                score = (
                    -0.0020 * abs(dx)
                    -0.0010 * max(0.0, -dy)
                    +0.0015 * max(0.0, dy)
                    +0.0010 * min(frames_diff, 30.0)
                    -0.0010 * max(0.0, float(occ_count))
                    +(0.0020 * float(self.parameters["DROP_EMPTY_PRIOR_BONUS"]) if sparse_target else 0.0)
                    +(0.70 * sim if self.modules["roi_similarity"] else 0.0)
                )
                if score >= score_gate:
                    candidate_pairs.append((
                        float(abs(dx)),
                        float(dist),
                        0 if sparse_target else 1,
                        -float(score),
                        int(slip['disappeared_at']),
                        i,
                        sid
                    ))

        candidate_pairs.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
        assigned_det = set()
        assigned_sid = set()
        forced = {}
        for _, _, _, _, _, det_idx, sid in candidate_pairs:
            if det_idx in assigned_det or sid in assigned_sid:
                continue
            forced[det_idx] = sid
            assigned_det.add(det_idx)
            assigned_sid.add(sid)
        return forced

    def _global_pending_relink(self, frame, frame_id, detections, unmatched_indices, width, height, camera_shift, low_conf_detections=None, diag=None):
        if not self.modules['gap_recovery']:
            return {}
        if not self.modules['drop_relink'] or not self.modules['species_rules']:
            return {}
        if not self.modules["global_relink"]:
            return {}

        pending_ids = []
        for sid, info in list(self.slip_candidates.items()):
            if sid not in self.track_memory:
                del self.slip_candidates[sid]
                continue
            if bool(info.get("edge_disappear", False)):
                continue
            frames_diff = int(frame_id - int(info.get('disappeared_at', frame_id)))
            if frames_diff > int(self.retrieval_window):
                del self.slip_candidates[sid]
                continue
            if not self._valid_relink_timing(frames_diff, min_delay_override=1):
                continue
            mem = self.track_memory.get(sid, None)
            if mem is None or mem.get("state") in ("dead",) or mem.get("state") != "pending_lost":
                continue
            pending_ids.append(int(sid))

        det_list = [int(i) for i in unmatched_indices]
        if not pending_ids or not det_list:
            return {}

        cost_mat = np.full((len(pending_ids), len(det_list)), 1e6, dtype=np.float32)
        source_map = {}

        for r, sid in enumerate(pending_ids):
            slip = self.slip_candidates[sid]
            if int(slip.get('cls', -1)) != int(self.bee_class_id):
                continue
            old_x, old_y, old_w, old_h = [float(v) for v in slip['last_position']]
            old_area_root = np.sqrt(max(1.0, old_w * old_h))
            for c, di in enumerate(det_list):
                det = detections[di]
                if self._raw_id_claim_conflict(det, sid, frame_id):
                    self._relink_diag_hit(diag, "class")
                    continue
                if int(self._effective_det_cls(det, int(slip['cls']))) != int(slip['cls']):
                    self._relink_diag_hit(diag, "class")
                    continue
                frames_diff = int(frame_id - int(slip['disappeared_at']))
                if not self._valid_relink_timing(frames_diff, min_delay_override=1):
                    self._relink_diag_hit(diag, "timing")
                    continue

                x, y, w, h = [float(v) for v in det["box"]]
                dx = float(x - old_x)
                dy = float(y - old_y)
                if dy <= 0.0:
                    self._relink_diag_hit(diag, "dist")
                    continue
                max_dx = self._drop_max_dx_px()
                horizontal_shift = abs(dx)
                if horizontal_shift > max_dx:
                    self._relink_diag_hit(diag, "dist")
                    continue
                if not self._drop_speed_ok(old_x, old_y, x, y, max(1, frames_diff), ref_h=old_h):
                    self._relink_diag_hit(diag, "timing")
                    continue
                dist = float(np.hypot(dx, dy))
                occ_count = self._recent_bee_presence_count(x, y, min(old_w, w))
                sparse_target = self._is_recent_region_sparse(x, y, min(old_w, w))
                compete_pen = self._soft_compete_penalty(det["box"], sid, frame_id, dist)
                low_conf_bonus = float(self.parameters["LOW_CONF_HINT_WEIGHT"]) * float(self._low_conf_hint_score(slip, low_conf_detections))
                same_raw_bonus = 0.22 if int(det.get("raw_track_id", -999999)) == int(slip.get("raw_track_id", -1)) and int(slip.get("raw_track_id", -1)) >= 0 else 0.0
                speed_cm_s = self._drop_speed_cm_s(old_x, old_y, x, y, frames_diff)
                if speed_cm_s is not None:
                    speed_mid = 0.5 * (float(self.parameters["DROP_SPEED_MIN_CM_S"]) + float(self.parameters["DROP_SPEED_MAX_CM_S"]))
                    speed_dev = abs(speed_cm_s - speed_mid) / max(1.0, speed_mid)
                else:
                    speed_h_per_frame = dy / max(1.0, float(frames_diff) * max(1.0, old_h))
                    speed_mid_h = 0.5 * (float(self.parameters["DROP_SPEED_MIN_H_PER_FRAME_FALLBACK"]) + float(self.parameters["DROP_SPEED_MAX_H_PER_FRAME_FALLBACK"]))
                    speed_dev = abs(speed_h_per_frame - speed_mid_h) / max(1e-6, speed_mid_h)

                norm_dx = horizontal_shift / max(1.0, max_dx)
                norm_dist = dist / max(1.0, old_area_root)
                cost = (
                    1.80 * norm_dx
                    + 0.35 * norm_dist
                    + 0.35 * speed_dev
                    + 0.08 * max(0.0, float(occ_count))
                    + 0.05 * max(0.0, frames_diff - 1)
                    + compete_pen
                    - low_conf_bonus
                    - same_raw_bonus
                )
                if sparse_target:
                    cost -= 0.06 * float(self.parameters["DROP_EMPTY_PRIOR_BONUS"])

                if cost > float(self.parameters["GLOBAL_RELINK_COST_GATE"]):
                    self._relink_diag_hit(diag, "score")
                    continue

                cost_mat[r, c] = float(cost)
                source_map[(r, c)] = "drop_relink"

        results = {}
        if linear_sum_assignment is not None:
            rows, cols = linear_sum_assignment(cost_mat)
            for r, c in zip(rows, cols):
                v = float(cost_mat[r, c])
                if v >= 1e5:
                    continue
                di = det_list[c]
                sid = pending_ids[r]
                src = source_map.get((r, c), "general_relink")
                results[int(di)] = (int(sid), str(src))
        else:
            pairs = []
            for r in range(cost_mat.shape[0]):
                for c in range(cost_mat.shape[1]):
                    v = float(cost_mat[r, c])
                    if v < 1e5:
                        pairs.append((v, r, c))
            pairs.sort(key=lambda t: t[0])
            used_r, used_c = set(), set()
            for _, r, c in pairs:
                if r in used_r or c in used_c:
                    continue
                used_r.add(r)
                used_c.add(c)
                di = det_list[c]
                sid = pending_ids[r]
                src = source_map.get((r, c), "general_relink")
                results[int(di)] = (int(sid), str(src))
        return results

    def _build_track_item(self, video_name, scale, frame_id, track_id, raw_track_id, detected, confidence,
                          area, cls_name, source, state, x, y, w, h):
        return {
            'video': video_name, 'frame': frame_id, 'scale': scale,
            'track_id': track_id, 'raw_track_id': raw_track_id,
            'detected': detected, 'source': source, 'state': state, 'confidence': confidence, 'area': area,
            'class': cls_name,
            'review_large_area': 0, 'review_class_conflict': 0, 'review_duplicate_conflict': 0,
            'is_first_frame': False,
            'x': x, 'y': y, 'w': w, 'h': h,
            'x1': x - w / 2, 'y1': y - h / 2, 'x2': x + w / 2, 'y2': y + h / 2,
            'is_last_frame': False
        }

    def _remove_track_interp_in_range(self, all_data, frame_details, stable_id, start_f, end_f):
        if end_f < start_f:
            return
        for f in range(start_f, end_f + 1):
            if f in frame_details:
                frame_details[f]['data'] = [
                    d for d in frame_details[f]['data']
                    if not (d.get('track_id') == stable_id and d.get('detected') == 0)
                ]
        if all_data is not None:
            all_data[:] = [
                d for d in all_data
                if not (d.get('track_id') == stable_id and d.get('detected') == 0 and start_f <= int(d.get('frame', 0)) <= end_f)
            ]

    def _retrofit_interpolation_sequence(self, all_data, frame_details, video_name, scale, stable_id,
                                         cls_name, start_frame, start_box, end_frame, end_box, source):
        if not self.modules['gap_interpolation']:
            return
        if end_frame <= start_frame + 1:
            return

        gap_len = end_frame - start_frame - 1
        if self.modules['capped_interpolation']:
            cap_seconds = self.parameters['MAX_DROP_INTERP_SECONDS'] if source == 'drop_interp' else self.parameters['MAX_INTERP_SECONDS']
            max_gap = max(0, int(np.floor(float(cap_seconds) * self.current_fps)))
            if gap_len > max_gap:
                self._remove_track_interp_in_range(all_data, frame_details, stable_id, start_frame + 1, end_frame - 1)
                return
        if source == "drop_interp" and gap_len > self.max_drop_interp_frames:
            source = "interp"

        start_f = start_frame + 1
        end_f = end_frame - 1
        self._remove_track_interp_in_range(all_data, frame_details, stable_id, start_f, end_f)

        arrow_thickness = 2 if source == "drop_interp" else 1
        interp_state = "pending_lost" if source == "drop_interp" else "occluded"
        for f in range(start_f, end_f + 1):
            ratio = (f - start_frame) / max(1.0, (end_frame - start_frame))
            x_interp = start_box[0] + (end_box[0] - start_box[0]) * ratio
            y_interp = start_box[1] + (end_box[1] - start_box[1]) * ratio
            w_interp = start_box[2] + (end_box[2] - start_box[2]) * ratio
            h_interp = start_box[3] + (end_box[3] - start_box[3]) * ratio
            interp_item = self._build_track_item(
                video_name, scale, f, stable_id, -1, 0, np.nan, w_interp * h_interp, cls_name,
                source, interp_state, x_interp, y_interp, w_interp, h_interp
            )
            if all_data is not None:
                all_data.append(interp_item)
            if f in frame_details:
                frame_details[f]['data'].append(interp_item)
                frame_details[f]['motion_arrows'].append({
                    "track_id": stable_id,
                    "start": (float(start_box[0]), float(start_box[1])),
                    "end": (float(end_box[0]), float(end_box[1])),
                    "thickness": arrow_thickness
                })

    def _mark_last_detected_frame_as_last(self, frame_details, stable_id, fallback_frame):
        target_frame = int(max(1, fallback_frame))
        if target_frame in frame_details:
            for item in reversed(frame_details[target_frame]['data']):
                if item['track_id'] == stable_id and item.get('detected', 0) == 1:
                    item['is_last_frame'] = True
                    return
            for item in reversed(frame_details[target_frame]['data']):
                if item['track_id'] == stable_id:
                    item['is_last_frame'] = True
                    return

    def _remove_post_disappear_interp(self, all_data, frame_details, stable_id, last_detected_frame, until_frame):
        self._remove_track_interp_in_range(
            all_data, frame_details, stable_id, int(last_detected_frame) + 1, int(until_frame)
        )

    def _trim_terminal_interp_tails(self, all_data, frame_details):
        last_detected = {}
        last_any = {}
        tail_only_after_detect = {}
        for frame_id, details in frame_details.items():
            for row in details.get("data", []):
                sid = int(row.get("track_id", -1))
                if sid < 0:
                    continue
                f = int(frame_id)
                last_any[sid] = max(last_any.get(sid, -1), f)
                if int(row.get("detected", 0)) == 1:
                    last_detected[sid] = max(last_detected.get(sid, -1), f)
        for sid, last_det in last_detected.items():
            last_frame = last_any.get(sid, -1)
            if last_frame <= last_det:
                continue
            ok = True
            for f in range(int(last_det) + 1, int(last_frame) + 1):
                details = frame_details.get(f, {})
                rows = [row for row in details.get("data", []) if int(row.get("track_id", -1)) == sid]
                if not rows:
                    continue
                for row in rows:
                    if int(row.get("detected", 0)) == 1:
                        ok = False
                        break
                    if str(row.get("state", "")) not in ("occluded", "pending_lost"):
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                tail_only_after_detect[sid] = (int(last_det), int(last_frame))

        for sid, (last_det, last_frame) in tail_only_after_detect.items():
            self._remove_post_disappear_interp(all_data, frame_details, sid, last_det, last_frame)
            self._mark_last_detected_frame_as_last(frame_details, sid, last_det)

    def _remove_track_rows_in_range(self, all_data, frame_details, stable_id, start_frame, end_frame, remove_detected=True, remove_interp=True):
        if end_frame < start_frame:
            return
        sid = int(stable_id)
        s = int(start_frame)
        e = int(end_frame)

        def _keep_row(row):
            if int(row.get("track_id", -1)) != sid:
                return True
            row_is_detected = int(row.get("detected", 0)) == 1
            if row_is_detected and bool(remove_detected):
                return False
            if (not row_is_detected) and bool(remove_interp):
                return False
            return True

        for f in range(s, e + 1):
            details = frame_details.get(f, None)
            if details is None:
                continue
            details["data"] = [row for row in details.get("data", []) if _keep_row(row)]

        if all_data is None:
            return
        all_data[:] = [
            row for row in all_data
            if not (
                int(row.get("track_id", -1)) == sid
                and s <= int(row.get("frame", 0)) <= e
                and (
                    (int(row.get("detected", 0)) == 1 and bool(remove_detected))
                    or (int(row.get("detected", 0)) == 0 and bool(remove_interp))
                )
            )
        ]

    def _rollback_unconfirmed_track(self, all_data, frame_details, stable_id, first_frame, until_frame):
        self._remove_track_rows_in_range(
            all_data,
            frame_details,
            stable_id,
            int(first_frame),
            int(until_frame),
            remove_detected=True,
            remove_interp=True
        )

    def _box_contain_ratio(self, box_a, box_b):
        # Ratio of intersection area to box_b area.
        ax1 = float(box_a[0] - box_a[2] / 2.0)
        ay1 = float(box_a[1] - box_a[3] / 2.0)
        ax2 = float(box_a[0] + box_a[2] / 2.0)
        ay2 = float(box_a[1] + box_a[3] / 2.0)
        bx1 = float(box_b[0] - box_b[2] / 2.0)
        by1 = float(box_b[1] - box_b[3] / 2.0)
        bx2 = float(box_b[0] + box_b[2] / 2.0)
        by2 = float(box_b[1] + box_b[3] / 2.0)
        inter_w = max(0.0, min(ax2, bx2) - max(ax1, bx1))
        inter_h = max(0.0, min(ay2, by2) - max(ay1, by1))
        inter_area = inter_w * inter_h
        b_area = max(1.0, float(box_b[2] * box_b[3]))
        return float(inter_area / b_area)

    def _row_to_box(self, row):
        return np.array([
            float(row.get("x", 0.0)),
            float(row.get("y", 0.0)),
            float(row.get("w", 1.0)),
            float(row.get("h", 1.0)),
        ], dtype=float)

    def _append_ignored_from_row(self, details, row):
        details.setdefault("ignored", []).append({
            "x": float(row.get("x", 0.0)),
            "y": float(row.get("y", 0.0)),
            "w": float(row.get("w", 0.0)),
            "h": float(row.get("h", 0.0)),
            "confidence": float(row.get("confidence", np.nan))
        })

    def _post_ignore_short_overlaps(self, frame_details, emit_ignored=True):
        detect_rows_by_track = {}
        for frame_id, details in frame_details.items():
            for row in details.get("data", []):
                if int(row.get("detected", 0)) != 1:
                    continue
                tid = int(row.get("track_id", -1))
                if tid < 0:
                    continue
                detect_rows_by_track.setdefault(tid, []).append((int(frame_id), row))

        detect_counts = {tid: len(rows) for tid, rows in detect_rows_by_track.items()}
        ignored_track_ids = set()

        for tid, rows in detect_rows_by_track.items():
            if len(rows) <= 0 or len(rows) > int(self.parameters["GHOST_ROLLBACK_MAX_DETECTED_FRAMES"]):
                continue

            overlap_hits = 0
            host_ids = {}
            cls_name = str(rows[0][1].get("class", ""))
            for frame_id, row in rows:
                frame_rows = frame_details.get(frame_id, {}).get("data", [])
                box = self._row_to_box(row)
                best_host = None
                best_score = -1.0
                for other in frame_rows:
                    if other is row:
                        continue
                    if int(other.get("detected", 0)) != 1:
                        continue
                    if str(other.get("class", "")) != cls_name:
                        continue
                    other_tid = int(other.get("track_id", -1))
                    if other_tid == tid:
                        continue
                    other_box = self._row_to_box(other)
                    iou = compute_iou(box, other_box)
                    contain_ab = self._box_contain_ratio(box, other_box)
                    contain_ba = self._box_contain_ratio(other_box, box)
                    if (
                        iou >= float(self.parameters["POST_DUP_IOU"])
                        or contain_ab >= float(self.parameters["POST_DUP_CONTAIN"])
                        or contain_ba >= float(self.parameters["POST_DUP_CONTAIN"])
                    ):
                        score = max(iou, contain_ab, contain_ba)
                        if score > best_score:
                            best_score = score
                            best_host = other_tid
                if best_host is not None:
                    overlap_hits += 1
                    host_ids[best_host] = host_ids.get(best_host, 0) + 1

            need_hits = max(1, int(np.ceil(float(self.parameters["GHOST_ROLLBACK_OVERLAP_RATIO"]) * len(rows))))
            if overlap_hits < need_hits:
                continue
            # Require at least one clearly longer host to reduce false suppression.
            has_long_host = any(
                detect_counts.get(host_id, 0) >= (len(rows) + int(self.parameters["GHOST_ROLLBACK_HOST_EXTRA_FRAMES"]))
                for host_id in host_ids.keys()
            )
            if not has_long_host:
                continue
            ignored_track_ids.add(int(tid))

        if not ignored_track_ids:
            return set()

        for details in frame_details.values():
            new_rows = []
            for row in details.get("data", []):
                tid = int(row.get("track_id", -1))
                if tid in ignored_track_ids:
                    if bool(emit_ignored):
                        self._append_ignored_from_row(details, row)
                    continue
                new_rows.append(row)
            details["data"] = new_rows
        return ignored_track_ids

    def _post_split_merge_stabilize(self, frame_details, video_name, scale):
        # Segment-level stabilizer:
        # - detect pair conflict windows
        # - if >60% frames are dual-present, keep dual and fill short gaps
        # - else keep single winner and move loser rows to ignored
        conflict_frames = {}

        for frame_id, details in frame_details.items():
            rows = [r for r in details.get("data", []) if int(r.get("detected", 0)) == 1]
            n = len(rows)
            for i in range(n):
                ri = rows[i]
                ti = int(ri.get("track_id", -1))
                if ti < 0:
                    continue
                bi = self._row_to_box(ri)
                ci = str(ri.get("class", ""))
                for j in range(i + 1, n):
                    rj = rows[j]
                    tj = int(rj.get("track_id", -1))
                    if tj < 0 or tj == ti:
                        continue
                    if str(rj.get("class", "")) != ci:
                        continue
                    bj = self._row_to_box(rj)
                    iou = compute_iou(bi, bj)
                    dist = bbox_distance(bi, bj)
                    min_w = max(1.0, min(float(bi[2]), float(bj[2])))
                    if iou < float(self.parameters["POST_SPLIT_MERGE_PAIR_IOU"]) and dist > float(self.parameters["POST_SPLIT_MERGE_PAIR_DIST_FACTOR"]) * min_w:
                        continue
                    pair = (min(ti, tj), max(ti, tj), ci)
                    conflict_frames.setdefault(pair, set()).add(int(frame_id))

        if not conflict_frames:
            return

        def _detected_row(frame_id, tid, cls_name):
            details = frame_details.get(frame_id, {})
            for row in details.get("data", []):
                if int(row.get("detected", 0)) != 1:
                    continue
                if int(row.get("track_id", -1)) != int(tid):
                    continue
                if str(row.get("class", "")) != cls_name:
                    continue
                return row
            return None

        for (tid_a, tid_b, cls_name), fset in conflict_frames.items():
            if len(fset) < int(self.parameters["POST_SPLIT_MERGE_MIN_PAIR_FRAMES"]):
                continue
            frames = sorted(int(f) for f in fset)
            segments = []
            seg_start = frames[0]
            prev = frames[0]
            for f in frames[1:]:
                if (f - prev) <= (int(self.parameters["POST_SPLIT_MERGE_MAX_GAP_FRAMES"]) + 1):
                    prev = f
                    continue
                segments.append((seg_start, prev))
                seg_start = f
                prev = f
            segments.append((seg_start, prev))

            for seg_start, seg_end in segments:
                seg_len = int(seg_end - seg_start + 1)
                if seg_len < int(self.parameters["POST_SPLIT_MERGE_MIN_SEG_FRAMES"]):
                    continue
                seg_frames = list(range(int(seg_start), int(seg_end) + 1))

                a_rows = []
                b_rows = []
                two_count = 0
                for f in seg_frames:
                    ra = _detected_row(f, tid_a, cls_name)
                    rb = _detected_row(f, tid_b, cls_name)
                    if ra is not None:
                        a_rows.append((f, ra))
                    if rb is not None:
                        b_rows.append((f, rb))
                    if ra is not None and rb is not None:
                        two_count += 1

                two_ratio = float(two_count) / max(1.0, float(seg_len))
                if two_ratio >= float(self.parameters["POST_SPLIT_MERGE_TWO_RATIO_THRESHOLD"]):
                    # Dual-track segment: fill short missing gaps by interpolation.
                    for tid, observed in ((tid_a, a_rows), (tid_b, b_rows)):
                        if len(observed) < 2:
                            continue
                        for k in range(len(observed) - 1):
                            f1, r1 = observed[k]
                            f2, r2 = observed[k + 1]
                            gap = int(f2 - f1 - 1)
                            if gap <= 0 or gap > int(self.parameters["POST_SPLIT_MERGE_MAX_FILL_GAP_FRAMES"]):
                                continue
                            b1 = self._row_to_box(r1)
                            b2 = self._row_to_box(r2)
                            for f in range(int(f1) + 1, int(f2)):
                                if _detected_row(f, tid, cls_name) is not None:
                                    continue
                                details = frame_details.get(f, None)
                                if details is None:
                                    continue
                                if any(int(row.get("track_id", -1)) == int(tid) for row in details.get("data", [])):
                                    continue
                                ratio = float(f - f1) / max(1.0, float(f2 - f1))
                                x = float(b1[0] + (b2[0] - b1[0]) * ratio)
                                y = float(b1[1] + (b2[1] - b1[1]) * ratio)
                                w = float(b1[2] + (b2[2] - b1[2]) * ratio)
                                h = float(b1[3] + (b2[3] - b1[3]) * ratio)
                                details["data"].append(
                                    self._build_track_item(
                                        video_name, scale, int(f), int(tid), -1, 0, np.nan, w * h,
                                        cls_name, "interp", "occluded", x, y, w, h
                                    )
                                )
                else:
                    # Single-track segment: keep winner, move loser to ignored.
                    count_a = len(a_rows)
                    count_b = len(b_rows)
                    winner = int(tid_a) if (count_a > count_b or (count_a == count_b and int(tid_a) < int(tid_b))) else int(tid_b)
                    loser = int(tid_b) if winner == int(tid_a) else int(tid_a)
                    for f in seg_frames:
                        details = frame_details.get(f, None)
                        if details is None:
                            continue
                        new_rows = []
                        for row in details.get("data", []):
                            if int(row.get("track_id", -1)) == loser and str(row.get("class", "")) == cls_name:
                                self._append_ignored_from_row(details, row)
                                continue
                            new_rows.append(row)
                        details["data"] = new_rows

    def _run_post_ignore_module(self, frame_details, video_name, scale):
        # Fully decoupled from online tracker state: post-process only.
        if not bool(self.modules["post_ignore"]):
            return
        for details in frame_details.values():
            details.setdefault("ignored", [])
        self._post_split_merge_stabilize(frame_details, video_name, scale)

    def _dedupe_same_frame_detected(self, frame_details):
        for details in frame_details.values():
            rows = details.get('data', [])
            best_idx = {}
            best_conf = {}
            for idx, item in enumerate(rows):
                if int(item.get('detected', 0)) != 1:
                    continue
                tid = int(item.get('track_id', -1))
                conf = float(item.get('confidence')) if pd.notna(item.get('confidence')) else -1e9
                if tid not in best_idx or conf > best_conf[tid]:
                    best_idx[tid] = idx
                    best_conf[tid] = conf

            if not best_idx:
                continue
            keep_detected_index = set(best_idx.values())
            filtered = []
            for idx, item in enumerate(rows):
                if int(item.get('detected', 0)) == 1 and idx not in keep_detected_index:
                    continue
                filtered.append(item)
            details['data'] = filtered

    def _sort_frame_details_data(self, frame_details):
        for details in frame_details.values():
            details['data'].sort(
                key=lambda d: (
                    -int(d.get('detected', 0)),
                    int(d.get('track_id', -1)),
                    str(d.get('class', ''))
                )
            )

    def _mark_first_and_last_windows(self, frame_details):
        for details in frame_details.values():
            for item in details['data']:
                item['is_first_frame'] = False
                item['is_last_frame'] = False

        per_track_frames = {}
        for frame_id, details in frame_details.items():
            for item in details['data']:
                if int(item.get('detected', 0)) != 1:
                    continue
                per_track_frames.setdefault(item['track_id'], set()).add(frame_id)

        for track_id, frames in per_track_frames.items():
            if not frames:
                continue
            first_anchor = int(min(frames))
            last_anchor = int(max(frames))
            first_frames = {first_anchor, first_anchor + 1, first_anchor + 2}
            last_frames = {last_anchor - 2, last_anchor - 1, last_anchor}
            candidate_frames = sorted(first_frames.union(last_frames))
            for f in candidate_frames:
                if f not in frame_details:
                    continue
                for item in frame_details[f]['data']:
                    if item['track_id'] != track_id:
                        continue
                    if f in first_frames:
                        item['is_first_frame'] = True
                    if f in last_frames:
                        item['is_last_frame'] = True

    def _progress_bar(self, ratio, width=PROGRESS_BAR_WIDTH):
        r = min(1.0, max(0.0, float(ratio)))
        pct = f"{r * 100:4.1f}%"
        fill = int(round(r * width))
        bar = ["=" if i < fill else " " for i in range(width)]
        start = max(0, min(width - len(pct), width // 2 - len(pct) // 2))
        for i, ch in enumerate(pct):
            bar[start + i] = ch
        return "[" + "".join(bar) + "]"

    def process_video(
        self,
        video_path,
        scale_value=None,
        job_tag="",
        show_progress=True,
        device=None,
        half=False,
        yolo_batch_size=1,
        yolo_batch_wait_s=0.35,
        yolo_predict_workers=1,
        yolo_pipeline="track_batch",
        yolo_conf=YOLO_INPUT_CONF_THRESHOLD,
        yolo_iou=IOU_THRESHOLD,
        yolo_imgsz=640,
        yolo_max_det=300,
        yolo_augment=False,
        yolo_nms=None,
        yolo_agnostic_nms=False,
        decode_backend="opencv",
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        ffmpeg_hwaccel="none",
        ffmpeg_video_codec="auto",
        ffmpeg_threads=0,
        progress_callback=None,
        stop_callback=None,
        raw_cache_writer=None,
        replay_cache=None,
        raw_only=False,
        preview_end=0,
        replay_source=None,
        replay_start=1,
        diagnostic_callback=None,
    ):
        if self.model is None and replay_cache is None and replay_source is None:
            raise RuntimeError("Model not loaded; cannot run process_video.")
        if not (0 <= float(yolo_conf) <= 1 and 0 <= float(yolo_iou) <= 1):
            raise ValueError("YOLO confidence and IoU must be between 0 and 1.")
        if int(yolo_imgsz) < 32 or int(yolo_imgsz) % 32 or int(yolo_max_det) < 1:
            raise ValueError("YOLO image size must be a positive multiple of 32; max detections must be positive.")
        self.reset_video_state()
        self.track_colors.clear()
        try:
            self.model.predictor = None
        except Exception:
            pass
        from detection.model_info import prediction_options
        upstream_options = prediction_options(self.model, yolo_nms, yolo_augment, yolo_agnostic_nms) if replay_cache is None and replay_source is None else {}
        video_name = os.path.splitext(os.path.basename(video_path))[0]
        if scale_value is None:
            scale = self.scale_dict.get(video_name, 1.0)
            has_scale = video_name in self.scale_dict and float(scale) > 0
        else:
            try:
                scale = float(scale_value)
                has_scale = scale > 0
            except Exception:
                scale = 1.0
                has_scale = False

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open video: {video_path}")

        fps = int(cap.get(cv2.CAP_PROP_FPS))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        replay_reader = None
        self.class_names = getattr(self.model, 'names', {})
        if replay_cache is not None or replay_source is not None:
            try:
                replay_reader = replay_source if replay_source is not None else RawCacheReader(replay_cache)
                recorded = replay_reader.metadata
                self.class_names = recorded.get('class_names', {})
                for key, value in (("width", width), ("height", height), ("total_frames", total_frames)):
                    if key in recorded and int(recorded[key]) != value:
                        raise ValueError(f"Replay source video {key} differs from the cached source.")
                fingerprint = recorded.get("video_fingerprint", {})
                stat = os.stat(video_path)
                if fingerprint and (int(fingerprint["size"]) != stat.st_size or int(fingerprint["mtime_ns"]) != stat.st_mtime_ns):
                    raise ValueError("Replay source video changed since inference; use the original video.")
                if scale_value is None and recorded.get("has_scale"):
                    scale, has_scale = float(recorded["scale"]), True
                fps = int(recorded.get("fps", fps))
                total_frames = int(recorded["last_frame"])
                if int(preview_end) > 0:
                    total_frames = min(total_frames, int(preview_end))
            except BaseException:
                if replay_reader is not None:
                    replay_reader.close()
                cap.release()
                raise
        if raw_cache_writer is not None:
            stat = os.stat(video_path)
            raw_cache_writer.update_metadata({
                "video_path": os.path.abspath(video_path), "video_name": video_name,
                "video_fingerprint": {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns},
                "fps": fps, "source_fps": float(cap.get(cv2.CAP_PROP_FPS)),
                "width": width, "height": height, "total_frames": total_frames,
                "scale": float(scale), "has_scale": bool(has_scale),
                "bee_class_id": int(self.bee_class_id), "hornet_class_id": int(self.hornet_class_id),
                "tracker": TRACKER_TYPE, "upstream_conf": float(yolo_conf),
                "upstream_iou": float(yolo_iou), "upstream_imgsz": int(yolo_imgsz),
                "upstream_max_det": int(yolo_max_det), "pipeline": str(yolo_pipeline),
                "upstream_augment": bool(yolo_augment), "upstream_nms": yolo_nms,
                "upstream_agnostic_nms": bool(yolo_agnostic_nms), "upstream_rect": True,
                "upstream_prediction_options": dict(upstream_options),
                "device": str(device), "half": bool(half),
                "batch_size": int(yolo_batch_size), "predict_workers": int(yolo_predict_workers),
                "decode_backend": str(decode_backend), "ffmpeg_path": str(ffmpeg_path),
                "ffprobe_path": str(ffprobe_path), "ffmpeg_hwaccel": str(ffmpeg_hwaccel),
                "ffmpeg_video_codec": str(ffmpeg_video_codec), "ffmpeg_threads": int(ffmpeg_threads),
                "reid": os.environ.get("DETECTION_REID", "0"),
                "motion_max_dim": os.environ.get("DETECTION_MOTION_MAX_DIM", "480"),
            })
            raw_cache_writer.flush()
        self.frame_width = int(width)
        self.frame_height = int(height)
        self._configure_temporal_windows(fps)
        self._frame_features = getattr(replay_source, 'features', None)
        self._diagnostic_callback = diagnostic_callback
        self.current_scale_px_per_cm = float(scale) if bool(has_scale) and float(scale) > 0 else 0.0

        # frame_details owns the rows and is the source of final output. Keeping
        # a second flat history made each missing-track cleanup scan the video.
        # Helpers still accept a list for callers of their historical API.
        all_data = None
        frame_details = {}
        frame_id = 0
        scale_text = f"{scale:.4f} px/cm" if has_scale else "no scale"
        prefix = f"{job_tag} Analyzing data: {video_name} (FPS: {fps}, {width}x{height}, {total_frames} frames, scale: {scale_text})"
        if show_progress:
            print(f"{prefix} {self._progress_bar(0.0)}", end="", flush=True)
        else:
            print(f"{prefix} [started]")
        process_started_at = time.perf_counter()

        def should_stop_processing():
            if stop_callback is None:
                return False
            try:
                return bool(stop_callback())
            except Exception:
                return False

        def raise_if_stopped():
            if should_stop_processing():
                raise KeyboardInterrupt("Detection stopped by user")

        profile_enabled = str(os.environ.get("DETECTION_PROFILE", "")).strip().lower() in {"1", "true", "yes", "on"}
        reid_enabled = str(os.environ.get("DETECTION_REID", "0")).strip().lower() in {"1", "true", "yes", "on"}
        profile_last = [time.perf_counter()]

        def profile_mark(stage, fid=None):
            if not profile_enabled:
                return
            now = time.perf_counter()
            frame_text = "" if fid is None else f" frame={int(fid)}"
            print(
                f"[detect-profile]{frame_text} stage={stage} dt={now - profile_last[0]:.3f}s "
                f"tracks={len(self.track_memory)} slips={len(self.slip_candidates)}",
                file=sys.stderr,
                flush=True,
            )
            profile_last[0] = now

        try:
            last_progress_bucket = -1
            batch_size = max(1, int(yolo_batch_size or 1))
            batch_wait_s = max(0.0, float(yolo_batch_wait_s or 0.0))
            decode_mode = str(decode_backend or "opencv").strip().lower()
            ffmpeg_exe = str(ffmpeg_path or "ffmpeg")
            if not os.path.exists(ffmpeg_exe):
                ffmpeg_exe = shutil.which(ffmpeg_exe) or ffmpeg_exe
            ffmpeg_threads_use = max(0, int(ffmpeg_threads or 0))
            ffmpeg_hwaccel_use = str(ffmpeg_hwaccel or "none").strip().lower()
            requested_ffmpeg_video_codec = str(ffmpeg_video_codec or "auto").strip().lower()
            ffmpeg_video_codec_use, source_video_codec = _auto_ffmpeg_codec(
                video_path, requested_ffmpeg_video_codec, ffmpeg_hwaccel_use, ffmpeg_exe, ffprobe_path
            )
            effective_ffmpeg_hwaccel = _auto_ffmpeg_hwaccel(ffmpeg_hwaccel_use, source_video_codec)
            active_ffmpeg_process = [None]

            def stop_active_ffmpeg_process():
                process = active_ffmpeg_process[0]
                if process is None:
                    return
                try:
                    if process.poll() is None:
                        process.terminate()
                except Exception:
                    pass
                try:
                    if process.poll() is None:
                        process.kill()
                except Exception:
                    pass
            track_kwargs = {
                "persist": True,
                "tracker": TRACKER_TYPE,
                "conf": float(yolo_conf),
                "iou": float(yolo_iou),
                "imgsz": int(yolo_imgsz),
                "max_det": int(yolo_max_det),
                **upstream_options,
                "verbose": False,
            }
            if device is not None and str(device).strip():
                track_kwargs["device"] = device
            if bool(half):
                track_kwargs["half"] = True
            predict_kwargs = {
                "conf": float(yolo_conf),
                "iou": float(yolo_iou),
                "imgsz": int(yolo_imgsz),
                "max_det": int(yolo_max_det),
                **upstream_options,
                "verbose": False,
            }
            if device is not None and str(device).strip():
                predict_kwargs["device"] = device
            if bool(half):
                predict_kwargs["half"] = True
            pipeline_mode = str(yolo_pipeline or "track_batch").strip().lower()
            predict_workers = max(1, int(yolo_predict_workers or 1))
            parallel_predict = pipeline_mode in {"predict", "predict_integrator", "pure_predict"} and predict_workers > 1
            process_predict = pipeline_mode in {"process_integrator", "process_predict"} and predict_workers > 1

            def ffmpeg_frame_iter():
                if not ffmpeg_exe or not os.path.exists(ffmpeg_exe):
                    raise RuntimeError(f"ffmpeg executable not found: {ffmpeg_path}")
                frame_bytes = int(width) * int(height) * 3
                attempts = [(effective_ffmpeg_hwaccel, ffmpeg_video_codec_use, "primary")]
                attempt_errors = []
                for attempt_hw, attempt_codec, attempt_name in attempts:
                    raise_if_stopped()
                    cmd = [ffmpeg_exe, "-hide_banner", "-loglevel", "error"]
                    if ffmpeg_threads_use > 0:
                        cmd += ["-threads", str(ffmpeg_threads_use)]
                    cmd += _ffmpeg_hwaccel_args(attempt_hw)
                    if attempt_codec:
                        cmd += ["-c:v", attempt_codec]
                    cmd += ["-i", str(video_path), "-an", "-sn", "-dn"]
                    cmd += _ffmpeg_rawvideo_format_args(attempt_hw)
                    cmd += ["-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"]
                    process = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        stdin=subprocess.DEVNULL,
                        **_hidden_subprocess_kwargs(),
                    )
                    active_ffmpeg_process[0] = process
                    emitted_frames = 0
                    ffmpeg_error_text = ""
                    try:
                        if process.stdout is None:
                            raise RuntimeError("ffmpeg stdout pipe was not created.")
                        fid = 0
                        debug_end = DEBUG_FRAME_END
                        while True:
                            if should_stop_processing():
                                break
                            raw = process.stdout.read(frame_bytes)
                            if len(raw) != frame_bytes:
                                break
                            fid += 1
                            if fid < max(1, DEBUG_FRAME_START):
                                continue
                            if debug_end > 0 and fid > debug_end:
                                print(f"DEBUG mode stopped early at frame {debug_end}")
                                break
                            frame = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 3)).copy()
                            emitted_frames += 1
                            yield int(fid), frame
                    finally:
                        if active_ffmpeg_process[0] is process:
                            active_ffmpeg_process[0] = None
                        if process.poll() is None:
                            try:
                                process.terminate()
                            except Exception:
                                pass
                        try:
                            _stdout, stderr_bytes = process.communicate(timeout=1.0)
                            ffmpeg_error_text = (stderr_bytes or b"").decode("utf-8", errors="replace").strip()
                        except Exception:
                            try:
                                if process.poll() is None:
                                    process.kill()
                            except Exception:
                                pass
                    if emitted_frames > 0:
                        return
                    cmd_text = " ".join(str(part) for part in cmd)
                    detail = ffmpeg_error_text[-700:] if ffmpeg_error_text else "ffmpeg produced no raw frames."
                    attempt_errors.append(f"{attempt_name}: hwaccel={attempt_hw}, codec={attempt_codec or 'auto'}; {detail}; cmd={cmd_text}")
                raise RuntimeError(
                    "No frames decoded by ffmpeg. "
                    f"source_codec={source_video_codec or 'unknown'}, hwaccel={ffmpeg_hwaccel_use}, "
                    f"effective_hwaccel={effective_ffmpeg_hwaccel}, "
                    f"requested_codec={requested_ffmpeg_video_codec}, effective_codec={ffmpeg_video_codec_use or 'auto'}, "
                    f"threads={ffmpeg_threads_use}. "
                    + " | ".join(attempt_errors)
                )

            def run_yolo_batch(frames, model_obj=None):
                raise_if_stopped()
                model_for_call = model_obj if model_obj is not None else self.model
                if len(frames) == 1:
                    source = frames[0]
                    batch_arg = 1
                else:
                    source = frames
                    batch_arg = len(frames)
                if pipeline_mode in {"predict", "predict_integrator", "pure_predict", "process_integrator", "process_predict"}:
                    results = model_for_call.predict(source, batch=batch_arg, **predict_kwargs)
                    raise_if_stopped()
                    return results
                if len(frames) == 1:
                    results = model_for_call.track(source, **track_kwargs)
                    raise_if_stopped()
                    return results
                results = model_for_call.track(source, batch=batch_arg, **track_kwargs)
                raise_if_stopped()
                return results

            def tracked_frame_batches():
                stop_reader = threading.Event()
                prefetch_frames = max(8, min(256, max(batch_size * 2, batch_size + 8)))
                frame_queue: Queue = Queue(maxsize=prefetch_frames)
                sentinel = object()
                reader_errors = []

                def reader_loop():
                    debug_end = DEBUG_FRAME_END
                    try:
                        if decode_mode == "ffmpeg":
                            source_iter = ffmpeg_frame_iter()
                        else:
                            def opencv_iter():
                                decoded_frame_id = 0
                                while cap.isOpened() and not stop_reader.is_set() and not should_stop_processing():
                                    ret, frame = cap.read()
                                    if not ret:
                                        break
                                    decoded_frame_id += 1
                                    if decoded_frame_id < max(1, DEBUG_FRAME_START):
                                        continue
                                    if debug_end > 0 and decoded_frame_id > debug_end:
                                        print(f"DEBUG mode stopped early at frame {debug_end}")
                                        break
                                    yield int(decoded_frame_id), frame
                            source_iter = opencv_iter()

                        for fid, frame in source_iter:
                            if stop_reader.is_set() or should_stop_processing():
                                break
                            while not stop_reader.is_set():
                                if should_stop_processing():
                                    stop_reader.set()
                                    break
                                try:
                                    frame_queue.put((int(fid), frame), timeout=0.05)
                                    break
                                except Exception:
                                    continue
                    except Exception as exc:
                        reader_errors.append(exc)
                    finally:
                        for _ in range(20):
                            try:
                                frame_queue.put(sentinel, timeout=0.05)
                                break
                            except Exception:
                                if stop_reader.is_set() and frame_queue.empty():
                                    break

                reader = threading.Thread(target=reader_loop, name="detection-frame-reader", daemon=True)
                reader.start()
                batch = []
                batch_started_at = 0.0

                def flush_batch():
                    nonlocal batch, batch_started_at
                    if not batch:
                        return []
                    raise_if_stopped()
                    frames = [entry[1] for entry in batch]
                    current_batch = batch
                    batch = []
                    batch_started_at = 0.0
                    results_batch = run_yolo_batch(frames)
                    raise_if_stopped()
                    if len(results_batch) != len(current_batch):
                        raise RuntimeError(f"YOLO returned {len(results_batch)} result(s) for {len(current_batch)} frame(s)")
                    return list(zip(current_batch, results_batch))

                def tracked_frame_batches_parallel_predict():
                    nonlocal batch, batch_started_at
                    work_queue: Queue = Queue(maxsize=max(2, int(predict_workers) * 2))
                    result_queue: Queue = Queue()
                    work_sentinel = object()
                    worker_errors = []
                    workers = []

                    def predict_worker(worker_idx):
                        local_model = self.model if int(worker_idx) == 0 else None
                        try:
                            if local_model is None:
                                local_model = YOLO(self.model_path)
                            while True:
                                if should_stop_processing():
                                    break
                                task = work_queue.get()
                                if task is work_sentinel:
                                    break
                                batch_idx, task_batch = task
                                try:
                                    frames = [entry[1] for entry in task_batch]
                                    if should_stop_processing():
                                        break
                                    results_batch = run_yolo_batch(frames, model_obj=local_model)
                                    if len(results_batch) != len(task_batch):
                                        raise RuntimeError(
                                            f"YOLO returned {len(results_batch)} result(s) for {len(task_batch)} frame(s)"
                                        )
                                    result_queue.put((int(batch_idx), task_batch, results_batch, None))
                                except Exception as exc:
                                    result_queue.put((int(batch_idx), task_batch, None, exc))
                        except Exception as exc:
                            worker_errors.append(exc)

                    for worker_idx in range(int(predict_workers)):
                        worker = threading.Thread(
                            target=predict_worker,
                            args=(worker_idx,),
                            name=f"yolo-predict-worker-{worker_idx}",
                            daemon=True,
                        )
                        worker.start()
                        workers.append(worker)

                    pending_results = {}
                    next_submit_idx = 0
                    next_emit_idx = 0

                    def emit_ready(block=False):
                        nonlocal next_emit_idx
                        while True:
                            raise_if_stopped()
                            try:
                                item = result_queue.get(timeout=0.05 if block else 0)
                            except Empty:
                                break
                            batch_idx, task_batch, results_batch, exc = item
                            if exc is not None:
                                raise RuntimeError(f"YOLO predict worker failed: {exc}")
                            pending_results[int(batch_idx)] = (task_batch, results_batch)
                        while int(next_emit_idx) in pending_results:
                            task_batch, results_batch = pending_results.pop(int(next_emit_idx))
                            for (fid, src_frame), result in zip(task_batch, results_batch):
                                yield fid, src_frame, result
                            next_emit_idx += 1

                    def submit_batch():
                        nonlocal batch, batch_started_at, next_submit_idx
                        if not batch:
                            return
                        raise_if_stopped()
                        current_batch = batch
                        batch = []
                        batch_started_at = 0.0
                        while True:
                            raise_if_stopped()
                            try:
                                work_queue.put((int(next_submit_idx), current_batch), timeout=0.05)
                                next_submit_idx += 1
                                return
                            except Full:
                                for ready in emit_ready(block=False):
                                    yield ready

                    try:
                        while True:
                            raise_if_stopped()
                            try:
                                item = frame_queue.get(timeout=0.05)
                            except Empty:
                                if batch and batch_wait_s > 0 and (time.perf_counter() - batch_started_at) >= batch_wait_s:
                                    for ready in submit_batch():
                                        yield ready
                                for ready in emit_ready(block=False):
                                    yield ready
                                continue

                            if item is sentinel:
                                break
                            if not batch:
                                batch_started_at = time.perf_counter()
                            batch.append(item)
                            if len(batch) < batch_size and not (
                                batch_wait_s > 0 and (time.perf_counter() - batch_started_at) >= batch_wait_s
                            ):
                                for ready in emit_ready(block=False):
                                    yield ready
                                continue

                            for ready in submit_batch():
                                yield ready
                            for ready in emit_ready(block=False):
                                yield ready

                        if batch:
                            for ready in submit_batch():
                                yield ready
                        while next_emit_idx < next_submit_idx:
                            raise_if_stopped()
                            before_emit_idx = int(next_emit_idx)
                            for ready in emit_ready(block=True):
                                yield ready
                            if int(next_emit_idx) == before_emit_idx and worker_errors:
                                raise RuntimeError(f"YOLO worker failed: {worker_errors[0]}")
                        if reader_errors:
                            raise RuntimeError(f"Frame reader failed: {reader_errors[0]}")
                        if worker_errors:
                            raise RuntimeError(f"YOLO worker failed: {worker_errors[0]}")
                    finally:
                        for _ in workers:
                            for _try in range(20):
                                try:
                                    work_queue.put(work_sentinel, timeout=0.05)
                                    break
                                except Full:
                                    if should_stop_processing():
                                        break
                        for worker in workers:
                            worker.join(timeout=1.0)

                def tracked_frame_batches_process_predict():
                    nonlocal batch, batch_started_at
                    ctx = mp.get_context("spawn")
                    work_queue = ctx.Queue(maxsize=max(2, int(predict_workers) * 2))
                    result_queue = ctx.Queue()
                    workers = []
                    for worker_idx in range(int(predict_workers)):
                        proc = ctx.Process(
                            target=_predict_process_worker_main,
                            args=(int(worker_idx), self.model_path, predict_kwargs, work_queue, result_queue),
                            daemon=True,
                        )
                        proc.start()
                        workers.append(proc)

                    pending_results = {}
                    next_submit_idx = 0
                    next_emit_idx = 0
                    worker_error = [None]

                    def emit_ready(block=False):
                        nonlocal next_emit_idx
                        while True:
                            raise_if_stopped()
                            try:
                                item = result_queue.get(timeout=0.05 if block else 0)
                            except Empty:
                                break
                            batch_idx, payloads, exc = item
                            if exc is not None:
                                worker_error[0] = exc
                                raise RuntimeError(f"YOLO process worker failed: {exc}")
                            pending_results[int(batch_idx)] = payloads
                        while int(next_emit_idx) in pending_results:
                            payloads = pending_results.pop(int(next_emit_idx))
                            task_batch = submitted_batches.pop(int(next_emit_idx), [])
                            payload_map = {int(fid): payload for fid, payload in payloads}
                            for fid, src_frame in task_batch:
                                yield int(fid), src_frame, _ResultProxy(payload_map.get(int(fid), {}))
                            next_emit_idx += 1

                    submitted_batches = {}

                    def submit_batch():
                        nonlocal batch, batch_started_at, next_submit_idx
                        if not batch:
                            return
                        raise_if_stopped()
                        current_batch = batch
                        batch = []
                        batch_started_at = 0.0
                        batch_idx = int(next_submit_idx)
                        submitted_batches[batch_idx] = current_batch
                        while True:
                            raise_if_stopped()
                            try:
                                work_queue.put((batch_idx, current_batch), timeout=0.05)
                                next_submit_idx += 1
                                return
                            except Full:
                                for ready in emit_ready(block=False):
                                    yield ready

                    try:
                        while True:
                            raise_if_stopped()
                            try:
                                item = frame_queue.get(timeout=0.05)
                            except Empty:
                                if batch and batch_wait_s > 0 and (time.perf_counter() - batch_started_at) >= batch_wait_s:
                                    for ready in submit_batch():
                                        yield ready
                                for ready in emit_ready(block=False):
                                    yield ready
                                continue

                            if item is sentinel:
                                break
                            if not batch:
                                batch_started_at = time.perf_counter()
                            batch.append(item)
                            if len(batch) < batch_size and not (
                                batch_wait_s > 0 and (time.perf_counter() - batch_started_at) >= batch_wait_s
                            ):
                                for ready in emit_ready(block=False):
                                    yield ready
                                continue
                            for ready in submit_batch():
                                yield ready
                            for ready in emit_ready(block=False):
                                yield ready

                        if batch:
                            for ready in submit_batch():
                                yield ready
                        while next_emit_idx < next_submit_idx:
                            raise_if_stopped()
                            before_emit_idx = int(next_emit_idx)
                            for ready in emit_ready(block=True):
                                yield ready
                            if int(next_emit_idx) == before_emit_idx and worker_error[0]:
                                raise RuntimeError(f"YOLO process worker failed: {worker_error[0]}")
                        if reader_errors:
                            raise RuntimeError(f"Frame reader failed: {reader_errors[0]}")
                    finally:
                        for _ in workers:
                            try:
                                work_queue.put(None, timeout=0.05)
                            except Exception:
                                pass
                        for proc in workers:
                            proc.join(timeout=1.0)
                            if proc.is_alive():
                                try:
                                    proc.terminate()
                                except Exception:
                                    pass
                        try:
                            work_queue.close()
                            result_queue.close()
                        except Exception:
                            pass

                try:
                    if process_predict:
                        for fid, src_frame, result in tracked_frame_batches_process_predict():
                            raise_if_stopped()
                            yield fid, src_frame, result
                    elif parallel_predict:
                        for fid, src_frame, result in tracked_frame_batches_parallel_predict():
                            raise_if_stopped()
                            yield fid, src_frame, result
                    else:
                        while True:
                            raise_if_stopped()
                            try:
                                item = frame_queue.get(timeout=0.05)
                            except Empty:
                                if batch and batch_wait_s > 0 and (time.perf_counter() - batch_started_at) >= batch_wait_s:
                                    for (fid, src_frame), result in flush_batch():
                                        yield fid, src_frame, result
                                continue
                            if item is sentinel:
                                break
                            if not batch:
                                batch_started_at = time.perf_counter()
                            batch.append(item)
                            if len(batch) < batch_size and not (
                                batch_wait_s > 0 and (time.perf_counter() - batch_started_at) >= batch_wait_s
                            ):
                                continue

                            for (fid, src_frame), result in flush_batch():
                                yield fid, src_frame, result

                        if batch:
                            for (fid, src_frame), result in flush_batch():
                                yield fid, src_frame, result
                        if reader_errors:
                            raise RuntimeError(f"Frame reader failed: {reader_errors[0]}")
                finally:
                    stop_reader.set()
                    if should_stop_processing():
                        stop_active_ffmpeg_process()
                    reader.join(timeout=1.0)

            def replay_frames():
                if replay_source is not None:
                    for fid, image, payload in replay_source.frames_with_images(
                            max(1, int(replay_start)), total_frames, should_stop_processing):
                        raise_if_stopped()
                        for field in ("xywh", "cls", "conf"):
                            payload[field] = np.asarray(payload[field], dtype=np.float32)
                        yield fid, image, _ResultProxy(payload)
                    return
                if decode_mode == "ffmpeg":
                    source_frames = ffmpeg_frame_iter()
                else:
                    def read_frames():
                        for fid in range(1, total_frames + 1):
                            raise_if_stopped()
                            ok, image = cap.read()
                            if not ok:
                                raise RuntimeError(f"Replay could not decode source frame {fid}.")
                            yield fid, image
                    source_frames = read_frames()
                try:
                    for fid, payload in replay_reader.frames(total_frames):
                        raise_if_stopped()
                        try:
                            decoded_id, image = next(source_frames)
                        except StopIteration:
                            raise RuntimeError(f"Replay could not decode source frame {fid}.") from None
                        if decoded_id != fid:
                            raise RuntimeError("Replay decode frame does not match cache frame.")
                        for field in ("xywh", "cls", "conf"):
                            payload[field] = np.asarray(payload[field], dtype=np.float32)
                        yield fid, image, _ResultProxy(payload)
                finally:
                    source_frames.close()

            processed_frame_count = 0
            frame_stream = replay_frames() if replay_reader is not None else tracked_frame_batches()
            for frame_id, frame, yolo_result in frame_stream:
                raise_if_stopped()
                self._processing_frame = int(frame_id)
                processed_frame_count += 1
                profile_mark("frame_start", frame_id)
                if raw_cache_writer is not None:
                    if processed_frame_count == 1:
                        predictor_args = getattr(getattr(self.model, "predictor", None), "args", None)
                        effective_upstream = {}
                        for key in ("imgsz", "max_det", "agnostic_nms", "classes", "rect", "iou", "conf", "tracker", "vid_stride", "augment"):
                            value = getattr(predictor_args, key, None)
                            if value is None or isinstance(value, (str, int, float, bool, list, tuple)):
                                effective_upstream[key] = value
                        raw_cache_writer.update_metadata({"effective_upstream": effective_upstream,
                                                         "class_names": getattr(self.model, "names", {})})
                    raw_cache_writer.add_frame(frame_id, _result_to_payload(yolo_result))
                if raw_only:
                    if progress_callback is not None:
                        progress_callback(int(frame_id), int(total_frames), [], {})
                    continue

                current_frame_data = []
                ignored_frame_data = []
                active_stable_ids = set()
                bee_areas = []
                relink_diag = {"timing": 0, "size": 0, "dist": 0, "score": 0, "class": 0}
                nms_iou = self.adaptive_nms_iou(frame)

                detections_all = []
                if yolo_result.boxes is not None and len(yolo_result.boxes) > 0:
                    boxes = yolo_result.boxes.xywh.cpu().numpy()
                    if yolo_result.boxes.id is not None:
                        track_ids = yolo_result.boxes.id.cpu().numpy().astype(int)
                    else:
                        track_ids = np.arange(len(boxes), dtype=int) + int(frame_id) * 10000
                    classes = yolo_result.boxes.cls.cpu().numpy().astype(int)
                    confidences = yolo_result.boxes.conf.cpu().numpy()
                    detections_all = self.custom_nms(boxes, track_ids, classes, confidences, nms_iou)
                detections, low_conf_detections = self._split_main_and_low_conf_detections(detections_all)
                self._association_reservations = {}
                profile_mark(f"detections_ready n={len(detections)} low={len(low_conf_detections)}", frame_id)
                bee_heights = [float(d["box"][3]) for d in detections if int(d.get("cls", -1)) == int(self.bee_class_id)]
                bee_widths = [float(d["box"][2]) for d in detections if int(d.get("cls", -1)) == int(self.bee_class_id)]
                median_bee_h = float(np.median(bee_heights)) if bee_heights else 40.0
                self.current_edge_margin = max(1.0, 0.5 * median_bee_h)
                if bee_widths:
                    self.current_median_bee_w = max(1.0, float(np.median(bee_widths)))
                for det in detections:
                    edge_dist = self._distance_to_nearest_edge(det["box"], width, height)
                    self._update_edge_history(det.get("raw_track_id", -1), frame_id, edge_dist)
                    det["reid"] = self._extract_reid_embedding(frame, det["box"]) if reid_enabled else None
                profile_mark("reid_done", frame_id)
                phase_motion = self._estimate_camera_motion(frame)
                camera_shift = float(phase_motion.get("mag", 0.0))
                frame_camera_motion = self._detect_camera_motion_from_bees(detections, phase_motion)
                profile_mark("motion_done", frame_id)

                assignments = self._match_to_existing_tracks(detections, frame_id)
                self._prune_dormant_tracks(frame_id)
                matched_indices = set(assignments.keys())
                profile_mark(f"match_done assigned={len(assignments)}", frame_id)

                for i, stable_id in assignments.items():
                    det = detections[i]
                    det['_association_route'] = 'raw_id' if self.raw_to_stable.get(det['raw_track_id']) == stable_id else 'short_match'
                    start_frame = self.track_memory[stable_id]['last_frame']
                    start_box = np.array(self.track_memory[stable_id]['bbox'], dtype=float)
                    prev_cls = int(self.track_memory[stable_id].get("dominant_cls", self.track_memory[stable_id].get("cls", det["cls"])))
                    cls_name = self._class_label(prev_cls)
                    self._retrofit_interpolation_sequence(
                        all_data, frame_details, video_name, scale, stable_id, cls_name,
                        start_frame, start_box, frame_id, det["box"], "interp"
                    )
                    self._update_track(stable_id, det, frame, frame_id)
                    self.track_memory[stable_id]["id_lock_until"] = max(
                        self.track_memory[stable_id].get("id_lock_until", 0),
                        frame_id + 1
                    )
                    active_stable_ids.add(stable_id)

                self._prime_pending_candidates(frame, frame_id, active_stable_ids, detections)
                profile_mark("prime_done", frame_id)

                unmatched_indices = [i for i in range(len(detections)) if i not in matched_indices]
                global_relink_map = self._global_pending_relink(
                    frame, frame_id,
                    detections,
                    unmatched_indices,
                    width, height, camera_shift,
                    low_conf_detections=low_conf_detections, diag=relink_diag
                )
                global_relink_map = {int(di): (int(sid), str(src)) for di, (sid, src) in global_relink_map.items()}
                self._association_reservations = {sid: detections[di] for di, (sid, _) in global_relink_map.items()}
                profile_mark(f"global_relink_done n={len(global_relink_map)}", frame_id)

                for i, det in enumerate(detections):
                    if i in matched_indices:
                        continue
                    if i in global_relink_map:
                        relink_id, relink_source = global_relink_map[i]
                    else:
                        relink_id = self._try_hornet_occlusion_resume(frame_id, det, active_stable_ids)
                        relink_source = "hornet_resume"
                        if relink_id is None:
                            relink_id = self._try_general_relink(
                                frame, frame_id, det,
                                low_conf_detections=low_conf_detections, diag=relink_diag
                            )
                            relink_source = "general_relink"
                        if relink_id is None:
                            relink_id = self._try_drop_relink(
                                frame, frame_id, det,
                                low_conf_detections=low_conf_detections, diag=relink_diag
                            )
                            relink_source = "drop_relink"
                    if relink_id is None:
                        relink_id = self._try_dormant_static_relink(frame_id, det, active_stable_ids, detections)
                        if relink_id is not None:
                            relink_source = 'static_relink'
                    if relink_id is not None and not self._association_allowed(relink_id, det, frame_id, active_stable_ids):
                        relink_id = None
                    if relink_id is not None and relink_id in self.track_memory:
                        det['_association_route'] = relink_source
                        slip_info = self.slip_candidates.get(relink_id, None)
                        prev_cls = int(self.track_memory[relink_id].get("dominant_cls", self.track_memory[relink_id].get("cls", det["cls"])))
                        cls_name = self._class_label(prev_cls)
                        start_frame = self.track_memory[relink_id]['last_frame']
                        start_box = np.array(self.track_memory[relink_id]['bbox'], dtype=float)
                        if slip_info is not None and relink_source == "drop_relink" and not self.modules['preserve_observed_boxes']:
                            det["box"] = self._clamp_drop_bbox(slip_info['last_position'], det["box"])
                        is_downward = slip_info is not None and float(det["box"][1]) >= float(slip_info['last_position'][1])
                        is_bee_track = prev_cls == self.bee_class_id
                        interp_source = "drop_interp" if (is_bee_track and relink_source in ("drop_relink", "relaxed_relink") and is_downward) else "interp"
                        self._retrofit_interpolation_sequence(
                            all_data, frame_details, video_name, scale, relink_id, cls_name,
                            start_frame, start_box, frame_id, det["box"], interp_source
                        )

                        self._update_track(relink_id, det, frame, frame_id)
                        self.track_memory[relink_id]["id_lock_until"] = frame_id + int(self.parameters["DROP_RELINK_ID_LOCK_FRAMES"])
                        active_stable_ids.add(relink_id)
                        if relink_id in self.slip_candidates:
                            del self.slip_candidates[relink_id]
                        continue

                    overlap_reuse_id = self._try_overlap_first_reuse(frame_id, det, active_stable_ids)
                    if overlap_reuse_id is not None and not self._association_allowed(overlap_reuse_id, det, frame_id, active_stable_ids):
                        overlap_reuse_id = None
                    if overlap_reuse_id is not None and overlap_reuse_id in self.track_memory:
                        det['_association_route'] = 'overlap_reuse'
                        prev_cls = int(self.track_memory[overlap_reuse_id].get("dominant_cls", self.track_memory[overlap_reuse_id].get("cls", det["cls"])))
                        cls_name = self._class_label(prev_cls)
                        start_frame = self.track_memory[overlap_reuse_id]['last_frame']
                        start_box = np.array(self.track_memory[overlap_reuse_id]['bbox'], dtype=float)
                        is_downward = float(det["box"][1]) >= float(start_box[1])
                        interp_source = "drop_interp" if (self.modules['species_rules'] and self.modules['drop_relink'] and prev_cls == self.bee_class_id and is_downward) else "interp"
                        self._retrofit_interpolation_sequence(
                            all_data, frame_details, video_name, scale, overlap_reuse_id, cls_name,
                            start_frame, start_box, frame_id, det["box"], interp_source
                        )
                        self._update_track(overlap_reuse_id, det, frame, frame_id)
                        self.track_memory[overlap_reuse_id]["id_lock_until"] = max(
                            int(self.track_memory[overlap_reuse_id].get("id_lock_until", 0)),
                            int(frame_id + self.parameters["DROP_RELINK_ID_LOCK_FRAMES"])
                        )
                        active_stable_ids.add(overlap_reuse_id)
                        if overlap_reuse_id in self.slip_candidates:
                            del self.slip_candidates[overlap_reuse_id]
                        continue

                    suppress_duplicate = self._is_likely_duplicate_new_detection(det, active_stable_ids, frame_id)
                    suppress_cross_class = self._is_cross_class_conflict_new_detection(det, active_stable_ids, frame_id)
                    suppress_raw_owner = self.modules['duplicate_suppression'] and self._raw_id_claim_conflict(det, -1, frame_id)
                    if self.modules['conservative_assignment'] or self.modules['guard_missing_owners']:
                        owner = self.track_memory.get(self.raw_to_stable.get(det['raw_track_id']), {})
                        suppress_raw_owner = suppress_raw_owner and owner.get('last_frame') == frame_id
                    if suppress_duplicate or suppress_cross_class or suppress_raw_owner:
                        if diagnostic_callback is not None:
                            reasons = [name for name, enabled in (
                                ('duplicate_overlap', suppress_duplicate),
                                ('cross_class_conflict', suppress_cross_class),
                                ('raw_owner_conflict', suppress_raw_owner)) if enabled]
                            diagnostic_callback(dict(frame=int(frame_id), track_id=-1,
                                det_index=det.get('det_index', -1), route='suppressed_observation',
                                raw_track_id=int(det['raw_track_id']), rejection_reason=','.join(reasons)))
                        det["review_duplicate_conflict"] = 1
                        if suppress_cross_class:
                            det["review_class_conflict"] = 1
                        if bool(self.modules["post_ignore"]):
                            ignored_frame_data.append({
                                "x": int(round(float(det["box"][0]))),
                                "y": int(round(float(det["box"][1]))),
                                "w": int(round(float(det["box"][2]))),
                                "h": int(round(float(det["box"][3]))),
                                "confidence": float(det.get("conf", np.nan)) * 100.0,
                                "class": self._class_label(det.get("cls", -1)),
                            })
                        continue

                    stable_id = self._new_track(
                        det, frame, frame_id,
                        start_confirmed=False,
                        duplicate_suspect=False
                    )
                    active_stable_ids.add(stable_id)
                profile_mark(f"detection_assignment_done active={len(active_stable_ids)}", frame_id)

                self._continue_low_confidence(low_conf_detections, detections, frame, frame_id,
                    active_stable_ids, all_data, frame_details, video_name, scale)

                for stable_id in active_stable_ids:
                    mem = self.track_memory[stable_id]
                    is_confirmed = bool(mem.get("confirmed", False))
                    x, y, w, h = mem['bbox']
                    cls_num = int(mem.get("dominant_cls", mem['cls']))
                    cls_name = self._class_label(cls_num)
                    if cls_name == 'bee' and is_confirmed:
                        self._mark_hornet_occlusion_contact(mem, frame_id, detections)
                    area = w * h
                    if cls_name == 'bee':
                        bee_areas.append(area)

                    review_class_conflict = 1 if cls_num != mem.get("dominant_cls", cls_num) else 0
                    review_duplicate_conflict = 0
                    for det in detections:
                        sid = self.raw_to_stable.get(det["raw_track_id"], None)
                        if sid == stable_id:
                            review_duplicate_conflict = int(det.get("review_duplicate_conflict", 0))
                            break

                    item = self._build_track_item(
                        video_name, scale, frame_id, stable_id, mem.get("raw_track_id", -1), 1,
                        float(mem['conf']) * 100.0, area, cls_name, 'detect',
                        (mem["state"] if is_confirmed else "tentative"), x, y, w, h
                    )
                    item['review_class_conflict'] = review_class_conflict
                    item['review_duplicate_conflict'] = review_duplicate_conflict
                    if diagnostic_callback is not None:
                        item['raw_det_index'] = mem.get('raw_det_index', -1)
                        item['association_route'] = mem.get('association_route', 'unknown')
                    current_frame_data.append(item)
                profile_mark(f"active_rows_done rows={len(current_frame_data)}", frame_id)

                med_bee_area = np.median(bee_areas) if bee_areas else 0
                area_threshold = med_bee_area * self.parameters["SIZE_RELAX_AREA_MULT"] if med_bee_area > 0 else 0
                for item in current_frame_data:
                    if self.modules['species_rules'] and item['class'] == 'bee' and item['detected'] == 1 and area_threshold > 0 and item['area'] > area_threshold:
                        item['review_large_area'] = 1
                        sid = int(item['track_id'])
                        if sid in self.track_memory:
                            self.track_memory[sid]["size_relax_until"] = max(
                                int(self.track_memory[sid].get("size_relax_until", -1)),
                                int(frame_id + self.parameters["STABLE_SIZE_RELAX_FRAMES"])
                            )

                for stable_id, mem in list(self.track_memory.items()):
                    if stable_id in active_stable_ids:
                        continue
                    if mem["state"] == "dead":
                        continue
                    if not mem.get("confirmed", False):
                        frames_lost_tmp = frame_id - int(mem.get("last_frame", frame_id))
                        if frames_lost_tmp >= int(self.parameters["TENTATIVE_MAX_MISS_FRAMES"]):
                            first_frame_tmp = int(mem.get("first_frame", mem.get("last_frame", frame_id)))
                            last_frame_tmp = int(mem.get("last_frame", frame_id))
                            self._rollback_unconfirmed_track(
                                all_data, frame_details, stable_id, first_frame_tmp, max(first_frame_tmp, last_frame_tmp)
                            )
                            raw_id_tmp = mem.get("raw_track_id", None)
                            if raw_id_tmp in self.raw_to_stable and self.raw_to_stable[raw_id_tmp] == stable_id:
                                del self.raw_to_stable[raw_id_tmp]
                            if stable_id in self.slip_candidates:
                                del self.slip_candidates[stable_id]
                            del self.track_memory[stable_id]
                        continue

                    frames_lost = frame_id - mem['last_frame']
                    x, y, w, h = mem['bbox']
                    cls_name = self._class_label(mem.get("dominant_cls", mem['cls']))
                    hornet_cover_hold = self._should_hold_bee_occlusion(mem, frame_id, detections)
                    if hornet_cover_hold:
                        self._mark_hornet_occlusion_contact(mem, frame_id, detections)
                        if mem.get("hornet_occl_start") is None:
                            mem["hornet_occl_start"] = frame_id
                    else:
                        mem["hornet_occl_start"] = None
                    occl_start = mem.get("hornet_occl_start")
                    occl_age = (frame_id - occl_start) if occl_start is not None else 0
                    mem_cls_id = int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id)))
                    long_hornet_occlusion = (
                        mem_cls_id == int(self.bee_class_id)
                        and hornet_cover_hold
                        and occl_age <= self._hornet_occlusion_recovery_limit()
                    )

                    if mem["state"] == "pending_lost":
                        if long_hornet_occlusion:
                            mem["state"] = "active"
                            if stable_id in self.slip_candidates:
                                del self.slip_candidates[stable_id]
                            current_frame_data.append(
                                self._build_track_item(
                                    video_name, scale, frame_id, stable_id, -1, 0, np.nan, w * h,
                                    cls_name, 'interp', 'occluded', x, y, w, h
                                )
                            )
                            continue
                        if stable_id in self.slip_candidates:
                            frames_pending = frame_id - self.slip_candidates[stable_id]['disappeared_at']
                            if frames_pending <= self.max_lost_frames:
                                current_frame_data.append(
                                    self._build_track_item(
                                        video_name, scale, frame_id, stable_id, -1, 0, np.nan, w * h,
                                        cls_name, 'interp', 'occluded', x, y, w, h
                                    )
                                )
                                continue
                            if frames_pending <= self.retrieval_window:
                                continue
                        self._remove_post_disappear_interp(all_data, frame_details, stable_id, mem['last_frame'], frame_id - 1)
                        self._mark_last_detected_frame_as_last(frame_details, stable_id, mem['last_frame'])
                        self._remember_dormant_track(stable_id, mem, frame_id)
                        mem["state"] = "dead"
                        if stable_id in self.slip_candidates:
                            del self.slip_candidates[stable_id]
                        raw_id = mem.get("raw_track_id", None)
                        if raw_id in self.raw_to_stable and self.raw_to_stable[raw_id] == stable_id:
                            del self.raw_to_stable[raw_id]
                        del self.track_memory[stable_id]
                        continue

                    if long_hornet_occlusion:
                        current_frame_data.append(
                            self._build_track_item(
                                video_name, scale, frame_id, stable_id, -1, 0, np.nan, w * h,
                                cls_name, 'interp', 'occluded', x, y, w, h
                            )
                        )
                        continue

                    if frames_lost <= self.max_lost_frames:
                        if not self.modules['species_rules'] or int(mem.get("dominant_cls", mem['cls'])) != int(self.bee_class_id):
                            current_frame_data.append(
                                self._build_track_item(
                                    video_name, scale, frame_id, stable_id, -1, 0, np.nan, w * h,
                                    cls_name, 'interp', 'occluded', x, y, w, h
                                )
                            )
                            continue
                        roi_now, _ = self.extract_roi(frame, x, y, w, h)
                        is_empty = self.roi_is_empty(mem['roi'], roi_now) if mem.get('roi') is not None else False
                        has_drop_hint = self._has_downward_reappear_hint(mem, detections)
                        edge_exit = self._is_edge_exit_track(mem)
                        if is_empty and hornet_cover_hold and not has_drop_hint:
                            is_empty = False
                        empty_confirmed = bool(is_empty) and int(frames_lost) >= int(self.pending_empty_confirm_frames)

                        if edge_exit or (not has_drop_hint and not empty_confirmed):
                            current_frame_data.append(
                                self._build_track_item(
                                    video_name, scale, frame_id, stable_id, -1, 0, np.nan, w * h,
                                    cls_name, 'interp', 'occluded', x, y, w, h
                                )
                            )
                        else:
                            mem["state"] = "pending_lost"
                            if stable_id not in self.slip_candidates:
                                slip = self._make_slip_candidate(mem, frame_id)
                                self.slip_candidates[stable_id] = slip
                            current_frame_data.append(
                                self._build_track_item(
                                    video_name, scale, frame_id, stable_id, -1, 0, np.nan, w * h,
                                    cls_name, 'interp', 'occluded', x, y, w, h
                                )
                            )
                    else:
                        if stable_id in self.slip_candidates:
                            frames_pending = frame_id - self.slip_candidates[stable_id]['disappeared_at']
                            if frames_pending <= self.max_lost_frames:
                                current_frame_data.append(
                                    self._build_track_item(
                                        video_name, scale, frame_id, stable_id, -1, 0, np.nan, w * h,
                                        cls_name, 'interp', 'occluded', x, y, w, h
                                    )
                                )
                                continue
                            if frames_pending <= self.retrieval_window:
                                continue
                        self._remove_post_disappear_interp(all_data, frame_details, stable_id, mem['last_frame'], frame_id - 1)
                        self._mark_last_detected_frame_as_last(frame_details, stable_id, mem['last_frame'])
                        self._remember_dormant_track(stable_id, mem, frame_id)
                        mem["state"] = "dead"
                        if stable_id in self.slip_candidates:
                            del self.slip_candidates[stable_id]
                        raw_id = mem.get("raw_track_id", None)
                        if raw_id in self.raw_to_stable and self.raw_to_stable[raw_id] == stable_id:
                            del self.raw_to_stable[raw_id]
                        del self.track_memory[stable_id]

                self._cap_missing_interpolation(all_data, frame_details, current_frame_data, frame_id)
                if not self.modules['position_hold']:
                    current_frame_data[:] = [row for row in current_frame_data if row.get('detected')]
                profile_mark(f"lost_tracks_done rows={len(current_frame_data)}", frame_id)

                camera_motion_row = {
                    "camera_motion_dx": float(frame_camera_motion.get("dx", 0.0)),
                    "camera_motion_dy": float(frame_camera_motion.get("dy", 0.0)),
                }
                for item in current_frame_data:
                    item.update(camera_motion_row)
                bee_count = sum(1 for item in current_frame_data if item['class'] == 'bee')
                hornet_count = sum(1 for item in current_frame_data if item['class'] == 'hornet')
                frame_details[frame_id] = {
                    'data': current_frame_data,
                    'ignored': (ignored_frame_data if bool(self.modules["post_ignore"]) else []),
                    'motion_arrows': [],
                    'camera_motion': dict(frame_camera_motion),
                    'bee_count': bee_count,
                    'hornet_count': hornet_count
                }
                self._update_recent_bee_history(frame_id, detections)
                if self.enable_relink_debug:
                    frame_details[frame_id]['relink_diag'] = dict(relink_diag)
                if frame_id % 250 == 0:
                    gc.collect()

                progress = frame_id / max(1, total_frames)
                progress_bucket = int(progress * 100)
                if show_progress and (progress_bucket != last_progress_bucket or frame_id >= total_frames):
                    print(f"\r{prefix} {self._progress_bar(progress)}", end="", flush=True)
                    last_progress_bucket = progress_bucket
                if progress_callback is not None:
                    progress_callback(
                        int(frame_id),
                        int(total_frames),
                        list(current_frame_data),
                        dict(frame_camera_motion),
                    )
                profile_mark("progress_done", frame_id)
            raise_if_stopped()
            if raw_cache_writer is not None:
                raw_cache_writer.finish("complete")
        finally:
            if "frame_stream" in locals():
                frame_stream.close()
            if replay_reader is not None:
                replay_reader.close()
            if raw_cache_writer is not None and raw_cache_writer.metadata.get("state") not in ("complete", "incomplete"):
                raw_cache_writer.flush("interrupted")
            cap.release()
            gc.collect()

        if int(locals().get("processed_frame_count", 0)) <= 0:
            raise RuntimeError(
                "No frames were decoded for detection. "
                f"decode_backend={locals().get('decode_mode', decode_backend)}, "
                f"source_codec={locals().get('source_video_codec', '') or 'unknown'}, "
                f"ffmpeg_hwaccel={locals().get('ffmpeg_hwaccel_use', ffmpeg_hwaccel)}, "
                f"effective_ffmpeg_hwaccel={locals().get('effective_ffmpeg_hwaccel', locals().get('ffmpeg_hwaccel_use', ffmpeg_hwaccel))}, "
                f"requested_ffmpeg_video_codec={locals().get('requested_ffmpeg_video_codec', ffmpeg_video_codec)}, "
                f"effective_ffmpeg_video_codec={locals().get('ffmpeg_video_codec_use', '') or 'auto'}, "
                f"ffmpeg_threads={locals().get('ffmpeg_threads_use', ffmpeg_threads)}. "
                "Use codec=auto/cuda_auto for mixed H264/HEVC/AVI videos, or select h264_cuvid/hevc_cuvid only when the video codec matches."
            )

        profile_mark("post_counts_start")
        for frame_num, details in frame_details.items():
            bee_count = int(details.get('bee_count', 0))
            hornet_count = int(details.get('hornet_count', 0))
            camera_motion = details.get('camera_motion', {}) or {}
            for row in details.get('data', []):
                row['frame'] = int(frame_num)
                row['track_id'] = int(row.get('track_id', -1))
                row['bee_count'] = bee_count
                row['hornet_count'] = hornet_count
                row['camera_motion_dx'] = float(camera_motion.get('dx', 0.0))
                row['camera_motion_dy'] = float(camera_motion.get('dy', 0.0))

        profile_mark("post_counts_done")

        self._trim_terminal_interp_tails(all_data, frame_details)
        profile_mark("trim_terminal_done")

        if bool(self.modules["ghost_rollback"]):
            self._post_ignore_short_overlaps(
                frame_details,
                emit_ignored=bool(self.modules["post_ignore"])
            )
        profile_mark("post_ignore_short_overlaps_done")
        self._run_post_ignore_module(frame_details, video_name, scale)
        profile_mark("post_ignore_module_done")
        self._dedupe_same_frame_detected(frame_details)
        profile_mark("dedupe_done")
        self._mark_first_and_last_windows(frame_details)
        profile_mark("first_last_done")
        self._sort_frame_details_data(frame_details)
        profile_mark("sort_frame_details_done")
        for frame_num, details in frame_details.items():
            bee_count = sum(1 for row in details.get('data', []) if str(row.get('class', '')) == 'bee')
            hornet_count = sum(1 for row in details.get('data', []) if str(row.get('class', '')) == 'hornet')
            details['bee_count'] = int(bee_count)
            details['hornet_count'] = int(hornet_count)
            camera_motion = details.get('camera_motion', {}) or {}
            for row in details.get('data', []):
                row['frame'] = int(frame_num)
                row['track_id'] = int(row.get('track_id', -1))
                row['bee_count'] = int(bee_count)
                row['hornet_count'] = int(hornet_count)
                row['camera_motion_dx'] = float(camera_motion.get('dx', 0.0))
                row['camera_motion_dy'] = float(camera_motion.get('dy', 0.0))

        all_data_sorted = []
        for frame_num in sorted(frame_details.keys()):
            all_data_sorted.extend(frame_details[frame_num].get('data', []))
        profile_mark("all_data_sorted_done")

        elapsed_s = time.perf_counter() - process_started_at
        if show_progress:
            print(f"\r{prefix} {self._progress_bar(1.0)} done, rows={len(all_data_sorted)}, elapsed={elapsed_s:.2f}s")
        else:
            print(f"{prefix} [done, rows={len(all_data_sorted)}, elapsed={elapsed_s:.2f}s]")
        return all_data_sorted, frame_details, {
            'video_name': video_name,
            'video_path': video_path,
            'scale': float(scale),
            'has_scale': bool(has_scale),
            'fps': fps,
            'width': width,
            'height': height,
            'total_frames': total_frames
        }

def _export_annotated_video(frame_details, video_info, output_dir, job_tag="", output_stub=None, show_progress=True):
    from rendering.reviewer_render import export_annotated_video

    video_path = video_info.get("video_path")
    if not video_path:
        raise RuntimeError("Cannot export annotated video: video_info does not contain video_path.")
    rows = []
    for frame_id in sorted(frame_details):
        details = frame_details.get(frame_id, {})
        rows.extend(details.get("data", []))
    df = pd.DataFrame(rows)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = str(output_stub or Path(str(video_info.get("video_name") or video_path)).stem)
    if job_tag:
        stem = f"{stem}_{job_tag}"
    out_path = output_dir / f"{stem}_annotated.mp4"
    return export_annotated_video(
        video_path,
        df,
        video_info,
        out_path,
        encoder="libx264",
        quality=26,
        preset="medium",
        render_workers=max(1, min(8, os.cpu_count() or 1)),
    )


def _csv_dataframe(all_data, include_diagnostics=False):
    df = pd.DataFrame(all_data)
    for col in CSV_COLUMN_ORDER:
        if col not in df.columns:
            df[col] = np.nan

    if len(df) > 0:
        for col, default_v in (
            ("frame", -1),
            ("bee_count", 0),
            ("hornet_count", 0),
            ("track_id", -1),
            ("raw_track_id", -1),
            ("detected", 0),
            ("is_first_frame", 0),
            ("is_last_frame", 0),
            ("review_large_area", 0),
            ("review_class_conflict", 0),
            ("review_duplicate_conflict", 0),
        ):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(default_v).round().astype(np.int64)

        for col in ("area", "x", "y", "w", "h", "x1", "y1", "x2", "y2"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").round().astype("Int64")

        if "confidence" in df.columns:
            df["confidence"] = pd.to_numeric(df["confidence"], errors="coerce").round(2)
        for col in ("camera_motion_dx", "camera_motion_dy"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").round(2)

        df["class"] = df["class"].astype(str)
        df.sort_values(
            by=["frame", "detected", "track_id", "class"],
            ascending=[True, False, True, True],
            inplace=True,
            kind="mergesort"
        )
    return df if include_diagnostics else df[CSV_COLUMN_ORDER]


def _save_sorted_csv(all_data, csv_path):
    _csv_dataframe(all_data).to_csv(csv_path, index=False, encoding="utf-8-sig")


def _build_output_stub(job_index):
    return f"{date.today().strftime('%m%d')}-{time.strftime('%H%M')}-j{int(job_index):03d}"


def _analyze_worker_main(worker_idx, model_path, output_folder, jobs_queue, export_queue, report_queue, enable_video_export):
    analyzer = None
    try:
        analyzer = BeeBehaviorAnalyzer(model_path=model_path, scale_dict={}, load_model=True)
        while True:
            task = jobs_queue.get()
            if task is None:
                break
            idx, total, video_path, scale_value = task
            job_tag = f"[{idx}/{total}]"
            output_stub = _build_output_stub(idx)
            bout_started_at = time.perf_counter()
            try:
                if not os.path.exists(video_path):
                    raise FileNotFoundError(f"Video not found: {video_path}")

                all_data, frame_details, video_info = analyzer.process_video(
                    video_path, scale_value=scale_value, job_tag=job_tag, show_progress=bool(LIVE_PROGRESS_WHEN_PARALLEL)
                )
                csv_path = os.path.join(output_folder, f"{video_info['video_name']}_{output_stub}_detections.csv")
                _save_sorted_csv(all_data, csv_path)

                payload_path = None
                if enable_video_export and export_queue is not None:
                    payload_path = os.path.join(output_folder, f"{video_info['video_name']}_{output_stub}_export.pkl")
                    payload = {
                        "frame_details": frame_details,
                        "video_info": video_info,
                        "job_tag": job_tag,
                        "output_stub": output_stub,
                        "output_dir": output_folder,
                    }
                    with open(payload_path, "wb") as f:
                        pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
                    export_queue.put(payload_path)

                report_queue.put({
                    "stage": "analyze",
                    "status": "ok",
                    "index": int(idx),
                    "video": str(video_info["video_name"]),
                    "csv_path": csv_path,
                    "payload_path": payload_path,
                    "elapsed_s": float(time.perf_counter() - bout_started_at),
                })
            except Exception as e:
                report_queue.put({
                    "stage": "analyze",
                    "status": "fail",
                    "index": int(idx),
                    "video_path": video_path,
                    "error": str(e),
                    "traceback": traceback.format_exc(),
                    "elapsed_s": float(time.perf_counter() - bout_started_at),
                })
                gc.collect()
    finally:
        try:
            if analyzer is not None:
                analyzer.close()
        except Exception:
            pass
        gc.collect()


def _export_worker_main(worker_idx, model_path, export_queue, report_queue):
    analyzer = None
    try:
        analyzer = BeeBehaviorAnalyzer(model_path=model_path, scale_dict={}, load_model=False)
        while True:
            payload_path = export_queue.get()
            if payload_path is None:
                break

            export_started_at = time.perf_counter()
            try:
                with open(payload_path, "rb") as f:
                    payload = pickle.load(f)
                frame_details = payload["frame_details"]
                video_info = payload["video_info"]
                job_tag = payload.get("job_tag", "")
                output_stub = payload.get("output_stub", None)
                output_dir = payload.get("output_dir")
                _export_annotated_video(
                    frame_details,
                    video_info,
                    output_dir,
                    job_tag=job_tag,
                    output_stub=output_stub,
                    show_progress=bool(LIVE_PROGRESS_WHEN_PARALLEL),
                )
                report_queue.put({
                    "stage": "export",
                    "status": "ok",
                    "video": str(video_info.get("video_name", "")),
                    "payload_path": payload_path,
                    "elapsed_s": float(time.perf_counter() - export_started_at),
                })
            except Exception as e:
                report_queue.put({
                    "stage": "export",
                    "status": "fail",
                    "payload_path": payload_path,
                    "error": str(e),
                    "traceback": traceback.format_exc(),
                    "elapsed_s": float(time.perf_counter() - export_started_at),
                })
            finally:
                try:
                    if os.path.exists(payload_path):
                        os.remove(payload_path)
                except Exception:
                    pass
                gc.collect()
    finally:
        try:
            if analyzer is not None:
                analyzer.close()
        except Exception:
            pass
        gc.collect()
if __name__ == "__main__":
    BASE_DIR = PROJECT_DIR
    MODEL_PATH = os.path.join(BASE_DIR, MODEL_NAME)
    OUTPUT_FOLDER = os.path.join(BASE_DIR, OUTPUT_FOLDER_NAME)
    SCALE_FILE_PATH = os.path.join(BASE_DIR, SCALE_FILE)
    analyzer = None

    def _cleanup_all():
        try:
            cv2.destroyAllWindows()
        except Exception:
            pass
        try:
            if analyzer is not None:
                analyzer.close()
        except Exception:
            pass
        gc.collect()

    def _handle_stop_signal(signum, _frame):
        print(f"\nReceived stop signal {signum}; shutting down safely...")
        raise KeyboardInterrupt

    atexit.register(_cleanup_all)
    signal.signal(signal.SIGINT, _handle_stop_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handle_stop_signal)

    if not os.path.exists(MODEL_PATH):
        raise FileNotFoundError(f"Model file not found: {MODEL_PATH}")

    if not os.path.exists(SCALE_FILE_PATH):
        raise FileNotFoundError(f"Scale file not found: {SCALE_FILE_PATH}")

    def _load_jobs_from_scale_csv(scale_csv_path, base_dir):
        jobs = []
        with open(scale_csv_path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            for row in reader:
                if not row:
                    continue
                raw_path = str(row[0]).strip().lstrip("\ufeff")
                if not raw_path or raw_path.startswith("#"):
                    continue
                if raw_path.lower() in ("video", "path", "filepath", "file"):
                    continue
                video_path = raw_path
                if not os.path.isabs(video_path):
                    video_path = os.path.join(base_dir, video_path)

                scale_value = None
                if len(row) > 1:
                    raw_scale = str(row[1]).split("#", 1)[0].strip()
                    if raw_scale:
                        try:
                            scale_value = float(raw_scale)
                        except Exception:
                            scale_value = None
                jobs.append((video_path, scale_value))
        return jobs

    jobs = _load_jobs_from_scale_csv(SCALE_FILE_PATH, BASE_DIR)
    if not jobs:
        raise ValueError("videoscale.csv does not contain any runnable video rows.")

    print(
        "windows(sec): "
        f"lost={MAX_LOST_SECONDS:.2f}, "
        f"relink={RETRIEVAL_WINDOW_SECONDS:.2f}, "
        f"drop_interp={MAX_DROP_INTERP_SECONDS:.2f}, "
        f"min_reappear={MIN_REAPPEAR_DELAY_SECONDS:.2f}, "
        f"hornet_occlusion_hold={HORNET_OCCLUSION_HOLD_SECONDS:.1f}"
    , flush=True)

    os.makedirs(OUTPUT_FOLDER, exist_ok=True)
    print(f"Starting {len(jobs)} video jobs...", flush=True)
    failed_jobs = []
    finished_bouts = 0
    run_started_at = time.perf_counter()
    parallel_workers = []
    jobs_queue = None
    export_queue = None
    report_queue = None
    try:
        run_parallel = bool(ENABLE_PIPELINE_PARALLEL and len(jobs) > 1)
        if run_parallel:
            ctx = mp.get_context(MP_START_METHOD)
            analyze_workers_n = max(1, min(int(ANALYZE_WORKERS), len(jobs)))
            export_workers_n = max(0, int(EXPORT_WORKERS)) if ENABLE_VIDEO_EXPORT else 0
            qsize = max(1, int(QUEUE_MAXSIZE))
            jobs_queue = ctx.Queue(maxsize=qsize)
            export_queue = ctx.Queue(maxsize=qsize) if export_workers_n > 0 else None
            report_queue = ctx.Queue()
            analyze_workers = []
            export_workers = []

            if export_workers_n > 0:
                for widx in range(export_workers_n):
                    p = ctx.Process(
                        target=_export_worker_main,
                        args=(widx, MODEL_PATH, export_queue, report_queue),
                        daemon=False
                    )
                    p.start()
                    export_workers.append(p)
                    parallel_workers.append(p)

            for widx in range(analyze_workers_n):
                p = ctx.Process(
                    target=_analyze_worker_main,
                    args=(widx, MODEL_PATH, OUTPUT_FOLDER, jobs_queue, export_queue, report_queue, ENABLE_VIDEO_EXPORT),
                    daemon=False
                )
                p.start()
                analyze_workers.append(p)
                parallel_workers.append(p)

            for idx, (video_path, scale_value) in enumerate(jobs, 1):
                jobs_queue.put((idx, len(jobs), video_path, scale_value))
            for _ in range(analyze_workers_n):
                jobs_queue.put(None)

            for p in analyze_workers:
                p.join()

            if export_workers_n > 0:
                for _ in range(export_workers_n):
                    export_queue.put(None)
                for p in export_workers:
                    p.join()

            reports = []
            while True:
                try:
                    reports.append(report_queue.get_nowait())
                except Empty:
                    break

            for rep in reports:
                stage = rep.get("stage", "?")
                status = rep.get("status", "")
                if status == "ok" and stage == "analyze":
                    finished_bouts += 1
                if status == "fail":
                    failed_jobs.append(rep)
                    if stage == "analyze":
                        print(f"[FAIL][analyze] {rep.get('video_path', '')}: {rep.get('error', '')}")
                    else:
                        print(f"[FAIL][export] {rep.get('payload_path', '')}: {rep.get('error', '')}")
        else:
            analyzer = BeeBehaviorAnalyzer(model_path=MODEL_PATH, scale_dict={}, load_model=True)
            for idx, (video_path, scale_value) in enumerate(jobs, 1):
                if not os.path.exists(video_path):
                    msg = f"[{idx}/{len(jobs)}] Skipped, video not found: {video_path}"
                    print(msg)
                    failed_jobs.append({"stage": "analyze", "status": "fail", "video_path": video_path, "error": "file not found"})
                    continue
                job_tag = f"[{idx}/{len(jobs)}]"
                output_stub = _build_output_stub(idx)
                try:
                    all_data, frame_details, video_info = analyzer.process_video(
                        video_path, scale_value=scale_value, job_tag=job_tag
                    )
                    csv_path = os.path.join(OUTPUT_FOLDER, f"{video_info['video_name']}_{output_stub}_detections.csv")
                    _save_sorted_csv(all_data, csv_path)
                    if ENABLE_VIDEO_EXPORT:
                        _export_annotated_video(frame_details, video_info, OUTPUT_FOLDER, job_tag=job_tag, output_stub=output_stub)
                    finished_bouts += 1
                except Exception as e:
                    failed_jobs.append({
                        "stage": "analyze",
                        "status": "fail",
                        "video_path": video_path,
                        "error": str(e),
                        "traceback": traceback.format_exc()
                    })
                    print(f"[FAIL] {video_path}: {e}")
    except KeyboardInterrupt:
        print("\nInterrupted by user, releasing resources safely...")
        for p in parallel_workers:
            try:
                if p.is_alive():
                    p.terminate()
            except Exception:
                pass
        for p in parallel_workers:
            try:
                p.join(timeout=2.0)
            except Exception:
                pass
    except Exception as e:
        print(f"\nProcessing error: {e}")
        traceback.print_exc()
    finally:
        for q in (jobs_queue, export_queue, report_queue):
            try:
                if q is not None:
                    q.close()
            except Exception:
                pass
        _cleanup_all()
        print(f"[OK] Finished {finished_bouts} bouts in {time.perf_counter() - run_started_at:.2f} s.")
        print(f"\nAll work finished, resources cleaned up. Successful jobs: {len(jobs)-len(failed_jobs)}/{len(jobs)}")
    print("")
