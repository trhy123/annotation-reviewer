from datetime import date
from inference.inference_config import load_config
import os
import time
from pathlib import Path
os.environ['KMP_DUPLICATE_LIB_OK'] = 'TRUE'
from inference.postprocess.pipeline import FrameContext, run_frame, run_finalize
from inference.postprocess.geometry import compute_iou, bbox_distance
from inference.postprocess.appearance import AppearanceMixin
from inference.postprocess.filtering import FilteringMixin
from inference.postprocess.confidence import ConfidenceMixin
from inference.postprocess.occlusion import OcclusionMixin
from inference.postprocess.motion import MotionMixin
from inference.postprocess.identity import IdentityMixin
from inference.postprocess.relink import RelinkMixin
from inference.postprocess.interpolation import InterpolationMixin
from inference.postprocess.cleanup import CleanupMixin
import gc
import traceback
import atexit
import signal
import csv
import sys
from app.constants import PERFORMANCE_DEFAULTS
import pickle
import multiprocessing as mp
import threading
import shutil
import subprocess
from inference.raw_inference_cache import RawCacheReader
from queue import Empty, Full, Queue
import cv2
import numpy as np
import pandas as pd
from ultralytics import YOLO
from inference.model_adapters import keypoint_data, load_model as load_inference_model, result_poses
import random
try:
    import torch
except Exception:
    torch = None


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
OUTPUT_FOLDER_NAME = "inference_results"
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
        self.det_index = payload.get('det_index')
        self.xywh = _ArrayProxy(payload.get("xywh", np.zeros((0, 4), dtype=np.float32)))
        ids = payload.get("id", None)
        self.id = None if ids is None else _ArrayProxy(ids)
        self.cls = _ArrayProxy(payload.get("cls", np.zeros((0,), dtype=np.float32)))
        self.conf = _ArrayProxy(payload.get("conf", np.zeros((0,), dtype=np.float32)))

    @property
    def xyxy(self):
        boxes = self.xywh.numpy()
        center, half = boxes[:, :2], boxes[:, 2:] / 2
        return _ArrayProxy(np.column_stack((center - half, center + half)))

    def __len__(self):
        return int(len(self.conf._array))


class _ResultProxy:
    def __init__(self, payload):
        self.boxes = _BoxesProxy(payload)
        self.keypoint_data = payload.get('keypoints')
        self.pose_json = payload.get('pose_json')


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
    points = keypoint_data(result)
    return {
        **({'pose_json': result.pose_json} if getattr(result, 'pose_json', None) is not None else {}),
        **({'keypoints': points} if points is not None else {}),
        "xywh": result.boxes.xywh.cpu().numpy().astype(np.float32),
        "id": ids,
        "cls": result.boxes.cls.cpu().numpy().astype(np.float32),
        "conf": result.boxes.conf.cpu().numpy().astype(np.float32),
    }


def _predict_process_worker_main(worker_idx, model_path, predict_kwargs, work_queue, result_queue):
    try:
        model = load_inference_model(model_path, YOLO)
        batch_limit = None
        def resized(size):
            nonlocal batch_limit
            batch_limit = size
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
                from inference.resources import predict_batches
                results = predict_batches(model, "predict", frames, predict_kwargs, limit=batch_limit, resized=resized)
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


class BeeBehaviorAnalyzer(AppearanceMixin, FilteringMixin, ConfidenceMixin, OcclusionMixin, MotionMixin, IdentityMixin, RelinkMixin, InterpolationMixin, CleanupMixin):
    def _class_label(self, cls):
        names = getattr(self, 'class_names', {})
        if isinstance(names, (list, tuple)):
            return str(names[int(cls)]) if 0 <= int(cls) < len(names) else str(int(cls))
        return str(names.get(int(cls), names.get(str(int(cls)), str(int(cls)))))

    def __init__(self, model_path, scale_dict, bee_class_id=None, hornet_class_id=None, load_model=True, postprocess_config=None, class_names=None):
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
            self.model = load_inference_model(model_path, YOLO)
        if class_names is None:
            from core.class_catalog import load_class_catalog
            class_names = load_class_catalog()[0]
        from inference.model_info import inference_class_names
        class_names = inference_class_names(self.model, class_names)
        self.model_task = getattr(self.model, 'task', None)
        from core.pose import names_for
        self.pose_names = names_for(self.model) if self.model_task == 'pose' else {}
        self.pose_profiles = None
        self.inference_roi = None
        self.region = None
        self.class_names = {int(key):str(value) for key,value in (class_names.items() if isinstance(class_names,dict) else enumerate(class_names))}
        self.configured_class_names = dict(self.class_names)
        self.scale_dict = scale_dict
        self.bee_class_id = bee_class_id if bee_class_id is not None else next((key for key,name in self.class_names.items() if name.casefold() == 'bee'),-1)
        self.hornet_class_id = hornet_class_id if hornet_class_id is not None else next((key for key,name in self.class_names.items() if name.casefold() == 'hornet'),-2)
        self.track_colors = {}
        self.enable_relink_debug = bool(self.parameters["ENABLE_RELINK_DEBUG"])
        self.reset_video_state()

    def _poses(self, result, points=None):
        return result_poses(result, self.pose_names, points)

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
        yolo_batch_size=PERFORMANCE_DEFAULTS["inference/yolo_batch_size"],
        yolo_batch_wait_s=0.35,
        yolo_predict_workers=PERFORMANCE_DEFAULTS["inference/predict_workers"],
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
        ffmpeg_threads=PERFORMANCE_DEFAULTS["inference/ffmpeg_threads"],
        progress_callback=None,
        stop_callback=None,
        raw_cache_writer=None,
        replay_cache=None,
        raw_only=False,
        preview_end=0,
        replay_source=None,
        replay_start=1,
        diagnostic_callback=None,
        image_predictions=None,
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
        from inference.model_info import prediction_options
        if getattr(self.model, 'max_batch', None):
            yolo_pipeline, yolo_predict_workers, yolo_nms = 'predict', 1, None
            yolo_batch_size = min(yolo_batch_size, self.model.max_batch)
            yolo_augment = yolo_agnostic_nms = False
            half = bool(getattr(self.model, 'info', {}).get('args', {}).get('half', False))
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

        from media.still import IMAGE_EXTENSIONS, ImageCapture
        still = Path(video_path).suffix.lower() in IMAGE_EXTENSIONS
        if still:
            yolo_pipeline,yolo_predict_workers,decode_backend = 'predict',1,'opencv'
        cap = ImageCapture(video_path) if still else cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open video: {video_path}")

        fps = int(cap.get(cv2.CAP_PROP_FPS))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        replay_reader = None
        self.class_names = dict(self.configured_class_names)
        if replay_cache is not None or replay_source is not None:
            try:
                replay_reader = replay_source if replay_source is not None else RawCacheReader(replay_cache)
                recorded = replay_reader.metadata
                self.model_task = recorded.get('model_task')
                self.pose_names = recorded.get('pose_names', {})
                defaults = getattr(replay_reader, 'replay_metadata', recorded)
                if self.pose_profiles is None:
                    self.pose_profiles = defaults.get('pose_profiles')
                if self.inference_roi is None:
                    self.inference_roi = defaults.get('inference_roi')
                from core.inference_roi import input_mask
                if input_mask(self.inference_roi) != input_mask(recorded.get('inference_roi')):
                    raise ValueError('Changing the input mask requires running model inference again.')
                names = recorded.get('class_names') or self.configured_class_names
                self.class_names = {int(key):str(value) for key,value in (names.items() if isinstance(names,dict) else enumerate(names))}
                self.bee_class_id = recorded.get('bee_class_id',next((key for key,name in self.class_names.items() if name.casefold() == 'bee'),-1))
                self.hornet_class_id = recorded.get('hornet_class_id',next((key for key,name in self.class_names.items() if name.casefold() == 'hornet'),-2))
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
        from core.inference_roi import Region
        self.pose_height = height
        settings = self.inference_roi or {}
        try:
            digest = settings.get('video', {}).get('video_sample_sha256')
            if digest:
                from media.analysis_clock import source_video_fingerprint
                if source_video_fingerprint(video_path) != digest:
                    raise ValueError('ROI video fingerprint mismatch.')
            self.region = Region(settings, width, height, self.pose_profiles) if settings.get('enabled') else None
        except BaseException:
            cap.release()
            if replay_reader is not None:
                replay_reader.close()
            raise
        if self.region and yolo_pipeline == 'track_batch':
            yolo_pipeline = 'predict'
        if raw_cache_writer is not None:
            stat = os.stat(video_path)
            from inference.model_info import input_geometry
            geometry = input_geometry(self.model, height, width, yolo_imgsz)
            raw_cache_writer.update_metadata({
                "video_path": os.path.abspath(video_path), "video_name": video_name,
                "video_fingerprint": {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns},
                "fps": fps, "source_fps": float(cap.get(cv2.CAP_PROP_FPS)),
                "width": width, "height": height, "total_frames": total_frames,
                "scale": float(scale), "has_scale": bool(has_scale),
                "bee_class_id": int(self.bee_class_id), "hornet_class_id": int(self.hornet_class_id),
                "inference_roi": self.inference_roi,
                "model_task": self.model_task, "class_names": self.class_names,
                "pose_names": self.pose_names, "pose_profiles": self.pose_profiles, "model_backend": type(self.model).__name__,
                "tracker": TRACKER_TYPE, "upstream_conf": float(yolo_conf),
                "upstream_iou": float(yolo_iou), **geometry,
                "upstream_max_det": int(yolo_max_det), "pipeline": str(yolo_pipeline),
                "upstream_augment": bool(yolo_augment), "upstream_nms": yolo_nms,
                "upstream_agnostic_nms": bool(yolo_agnostic_nms),
                "upstream_prediction_options": dict(upstream_options),
                "device": str(device), "half": bool(half),
                "batch_size": int(yolo_batch_size), "predict_workers": int(yolo_predict_workers),
                "decode_backend": str(decode_backend), "ffmpeg_path": str(ffmpeg_path),
                "ffprobe_path": str(ffprobe_path), "ffmpeg_hwaccel": str(ffmpeg_hwaccel),
                "ffmpeg_video_codec": str(ffmpeg_video_codec), "ffmpeg_threads": int(ffmpeg_threads),
                "reid": os.environ.get("INFERENCE_REID", os.environ.get("DETECTION_REID", "0")),
                "motion_max_dim": os.environ.get("INFERENCE_MOTION_MAX_DIM", os.environ.get("DETECTION_MOTION_MAX_DIM", "480")),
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
                raise KeyboardInterrupt("Inference stopped by user")

        profile_enabled = str(os.environ.get("INFERENCE_PROFILE", os.environ.get("DETECTION_PROFILE", ""))).strip().lower() in {"1", "true", "yes", "on"}
        reid_enabled = str(os.environ.get("INFERENCE_REID", os.environ.get("DETECTION_REID", "0"))).strip().lower() in {"1", "true", "yes", "on"}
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
            ffmpeg_video_codec_use, source_video_codec = ('','') if still else _auto_ffmpeg_codec(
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

            decoder_end = {'verified_eof': False, 'frames': 0}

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
                    error_tail = bytearray()
                    def drain_stderr():
                        while True:
                            chunk = process.stderr.read(4096)
                            if not chunk:
                                return
                            error_tail.extend(chunk)
                            if len(error_tail) > 8192:
                                del error_tail[:-8192]
                    error_reader = threading.Thread(target=drain_stderr, daemon=True)
                    error_reader.start()
                    reached_eof = False
                    truncated = False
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
                                reached_eof = not raw
                                truncated = bool(raw)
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
                        if process.poll() is None and not reached_eof:
                            try:
                                process.terminate()
                            except Exception:
                                pass
                        try:
                            process.wait(timeout=10.0)
                        except Exception:
                            try:
                                if process.poll() is None:
                                    process.kill()
                                    process.wait(timeout=2.0)
                            except Exception:
                                pass
                        error_reader.join(timeout=2.0)
                        ffmpeg_error_text = bytes(error_tail).decode('utf-8', errors='replace').strip()
                        if process.stdout is not None:
                            process.stdout.close()
                        if not error_reader.is_alive() and process.stderr is not None:
                            process.stderr.close()
                    if not should_stop_processing() and (truncated or (reached_eof and process.returncode != 0)):
                        raise RuntimeError(f'FFmpeg decode failed after {emitted_frames} frames '
                                           f'(exit={process.returncode}, truncated={truncated}): {ffmpeg_error_text[-700:]}')
                    if reached_eof and process.returncode == 0:
                        decoder_end.update(verified_eof=True, frames=fid)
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

            def run_yolo_batch(frames, entries, model_obj=None):
                raise_if_stopped()
                model_for_call = model_obj if model_obj is not None else self.model
                from inference.resources import predict_batches
                def resized(size):
                    nonlocal batch_size
                    batch_size = min(batch_size, size)
                    if diagnostic_callback is not None:
                        diagnostic_callback(dict(event="batch_reduced", batch=size))
                predict = pipeline_mode in {"predict", "predict_integrator", "pure_predict", "process_integrator", "process_predict"}
                if self.region and self.region.mask_input:
                    frames = [self.region.at(fid).masked(image) for fid,image in entries]
                results = predict_batches(model_for_call, "predict" if predict else "track", frames,
                    predict_kwargs if predict else track_kwargs, limit=batch_size, resized=resized)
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
                        # A cold model can leave the queue full for seconds.
                        # The consumer needs EOF unless it has already stopped.
                        while not stop_reader.is_set():
                            try:
                                frame_queue.put(sentinel, timeout=0.05)
                                break
                            except Full:
                                continue

                reader = threading.Thread(target=reader_loop, name="inference-frame-reader", daemon=True)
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
                    results_batch = run_yolo_batch(frames,current_batch)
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
                                local_model = load_inference_model(self.model_path, YOLO)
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
                                    results_batch = run_yolo_batch(frames, task_batch, model_obj=local_model)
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
                        if self.region and self.region.mask_input:
                            current_batch = [(fid,self.region.at(fid).masked(src)) for fid,src in current_batch]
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
            def single_image():
                image = cap.image
                if image_predictions is not None:
                    result = image_predictions(image,predict_kwargs)
                else:
                    result = run_yolo_batch([image],[(1,image)])[0]
                yield 1,image,result
            frame_stream = (replay_frames() if replay_reader is not None else
                            single_image() if still else tracked_frame_batches())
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
                                                         "class_names": self.class_names})
                    payload = _result_to_payload(yolo_result)
                    if 'keypoints' in payload:
                        payload['pose_json'] = self._poses(yolo_result, payload.pop('keypoints'))
                    raw_cache_writer.add_frame(frame_id, payload)
                if raw_only:
                    if progress_callback is not None:
                        progress_callback(int(frame_id), int(total_frames), [], {})
                    continue

                ctx = FrameContext(frame_id, frame, yolo_result, all_data, frame_details, video_name, scale, width, height, reid_enabled, diagnostic_callback, profile_mark)
                if still:
                    from inference.postprocess.pipeline import run_image
                    run_image(self,ctx)
                else:
                    run_frame(self, ctx)
                current_frame_data = ctx.current_frame_data
                frame_camera_motion = ctx.frame_camera_motion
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
                if decoder_end['verified_eof'] and decoder_end['frames'] == processed_frame_count:
                    raw_cache_writer.update_metadata({
                        'estimated_total_frames': total_frames,
                        'total_frames': processed_frame_count,
                        'decoder_verified_eof': True,
                        'decoded_frame_count': processed_frame_count,
                    })
                    total_frames = processed_frame_count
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
                "No frames were decoded for inference. "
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

        if not still:
            run_finalize(self, all_data, frame_details, video_name, scale, profile_mark)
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
    from core.annotation_store import row_video_columns
    df = df.drop(columns=row_video_columns(df.columns))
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
    return df if include_diagnostics else df[CSV_COLUMN_ORDER + [
        key for key in ('pose_json','pose_review','raw_det_index') if 'pose_json' in df and key in df and key not in CSV_COLUMN_ORDER]]


def process_images_to_projects(analyzer, jobs, **options):
    """Predict independent (image, output SQLite, ROI) jobs in bounded batches."""
    from media.still import IMAGE_EXTENSIONS, ImageCapture
    from core.inference_roi import Region
    from inference.resources import predict_batches
    from itertools import islice
    size = min(max(1,int(options.get('yolo_batch_size',8))),getattr(analyzer.model,'max_batch',None) or 64)
    jobs = iter(jobs)
    original = analyzer.inference_roi
    try:
        while group := list(islice(jobs,size)):
            inputs = []
            for path,_,roi in group:
                if Path(path).suffix.lower() not in IMAGE_EXTENSIONS:
                    raise ValueError('Expected a still image.')
                image = ImageCapture(path).image
                if image is None:
                    raise ValueError(f'Cannot open image: {path}')
                if roi and roi.get('enabled'):
                    region = Region(roi,image.shape[1],image.shape[0],analyzer.pose_profiles)
                    if region.mask_input:
                        image = region.at(1).masked(image)
                inputs.append(image)
            results = None
            def predict(image,kwargs):
                nonlocal results
                if results is None:
                    results = iter(predict_batches(analyzer.model,'predict',inputs,kwargs,limit=size))
                return next(results)
            for path,out,roi in group:
                analyzer.inference_roi = roi
                process_video_to_project(analyzer,str(path),out,image_predictions=predict,**options)
                yield out
    finally:
        analyzer.inference_roi = original


def process_video_to_project(analyzer, video_path, output_path, **options):
    """Batch entry point: commit raw input and materialized results in one file."""
    from core.annotation_store import ResultStore
    from inference.raw_inference_cache import RawCacheWriter
    with ResultStore(output_path, exclusive=True) as store:
        raw = RawCacheWriter(output_path, connection=store.db)
        pending = []
        last_flush = time.monotonic()
        store.save(pd.DataFrame(columns=CSV_COLUMN_ORDER), audit=False,
                   metadata_values=dict(video=str(Path(video_path).resolve()), state='running', has_reviewed=True))

        def progress(frame, total, rows, motion):
            nonlocal last_flush
            pending.extend(rows)
            if len(pending) >= 2000 or time.monotonic() - last_flush >= .5:
                raw.flush()
                if pending:
                    store.save(_csv_dataframe(pending, include_diagnostics=True), replace=False, audit=False,
                               kind='postprocess', metadata_values={'last_processed_frame': frame})
                    pending.clear()
                last_flush = time.monotonic()
        try:
            data, details, info = analyzer.process_video(video_path, **options, raw_cache_writer=raw,
                progress_callback=progress, diagnostic_callback=lambda event: None)
            raw.flush()
            store.save(_csv_dataframe(data, include_diagnostics=True), raw_cache=output_path, audit=False,
                       kind='postprocess_finalize', metadata_values=dict(state='complete', video_info=info, inference_roi=analyzer.inference_roi))
            return data, details, info
        except BaseException:
            raw.flush(None if raw.metadata.get('complete') else 'interrupted')
            store.save(_csv_dataframe(pending, include_diagnostics=True), replace=False, raw_cache=output_path,
                       audit=False, metadata_values=dict(state='interrupted'))
            raise
        finally:
            raw.close()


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

                csv_path = os.path.join(output_folder, f"{Path(video_path).stem}_{output_stub}_annotations.sqlite")
                all_data, frame_details, video_info = process_video_to_project(analyzer,
                    video_path, csv_path, scale_value=scale_value, job_tag=job_tag, show_progress=bool(LIVE_PROGRESS_WHEN_PARALLEL))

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
                    csv_path = os.path.join(OUTPUT_FOLDER, f"{Path(video_path).stem}_{output_stub}_annotations.sqlite")
                    all_data, frame_details, video_info = process_video_to_project(analyzer,
                        video_path, csv_path, scale_value=scale_value, job_tag=job_tag)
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
