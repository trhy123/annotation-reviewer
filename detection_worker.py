from __future__ import annotations

import argparse
import csv
import json
import math
import multiprocessing as mp
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np


try:
    import torch
except Exception:  # pragma: no cover - optional runtime dependency
    torch = None


def application_directory() -> Path:
    if bool(getattr(sys, "frozen", False)) or "__compiled__" in globals():
        executable = Path(sys.argv[0]).resolve()
        if (
            sys.platform == "darwin"
            and executable.parent.name == "MacOS"
            and executable.parent.parent.name == "Contents"
            and executable.parent.parent.parent.suffix == ".app"
        ):
            return executable.parent.parent.parent.parent
        return executable.parent
    return Path(__file__).resolve().parent


PROJECT_DIR = application_directory()
SUITE_ROOT_DIR = PROJECT_DIR.parent if PROJECT_DIR.name.lower() == "detectionworker" else PROJECT_DIR
GUI_ROOT_DIR = SUITE_ROOT_DIR
SCRIPT_DIR = SUITE_ROOT_DIR.parent
SETTINGS_INI_PATH = next(
    (candidate for candidate in (PROJECT_DIR / "settings.ini", SUITE_ROOT_DIR / "settings.ini") if candidate.exists()),
    SUITE_ROOT_DIR / "settings.ini",
)


def clean_video_stem_for_detection(path: Path) -> str:
    stem = Path(path).stem
    stem = re.sub(r"_gui(?:_\d{8}_\d{6})?", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"_detections?(_.*)?$", "", stem, flags=re.IGNORECASE)
    return stem or "annotations"


def default_model_path() -> Path:
    try:
        import configparser

        config = configparser.ConfigParser()
        config.read(SETTINGS_INI_PATH, encoding="utf-8")
        value = config.get("detection", "model_path", fallback="")
        if value:
            path = Path(value)
            return path if path.is_absolute() else (SETTINGS_INI_PATH.parent / path).resolve()
    except Exception:
        pass
    return SUITE_ROOT_DIR / "models" / "yolo26s_20260616.pt"


def emit(event: str, **payload: Any) -> None:
    payload["event"] = event
    sys.stdout.write(json.dumps(jsonable(payload), ensure_ascii=False) + "\n")
    sys.stdout.flush()


def jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return jsonable(value.tolist())
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        out = float(value)
        return out if math.isfinite(out) else None
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return value


def read_control(control_file: str | None) -> str:
    if not control_file:
        return "run"
    try:
        return Path(control_file).read_text(encoding="utf-8").strip().lower() or "run"
    except Exception:
        return "run"


def resolve_device(requested: str) -> tuple[str, bool]:
    """Resolve a portable PyTorch device.

    The CUDA build also supports CPU. macOS wheels can expose Metal through MPS.
    ``auto`` intentionally falls back to CPU so a compiled worker remains usable
    on machines without an accelerator.
    """
    req = str(requested or "auto").strip().lower()
    if req in {"cpu", "-1"}:
        return "cpu", False
    if torch is None:
        raise RuntimeError("PyTorch could not be imported by the detection worker.")

    def cuda_available() -> bool:
        try:
            return bool(torch.cuda.is_available())
        except Exception:
            return False

    def mps_available() -> bool:
        try:
            backend = getattr(torch.backends, "mps", None)
            return bool(backend is not None and backend.is_available())
        except Exception:
            return False

    if req == "auto":
        if cuda_available():
            return "cuda:0", True
        if mps_available():
            return "mps", False
        return "cpu", False
    if req in {"cuda", "gpu", "0", "cuda:0"} or req.startswith("cuda:"):
        if cuda_available():
            return requested if req.startswith("cuda:") else "cuda:0", True
        raise RuntimeError("CUDA was requested, but torch.cuda.is_available() is false.")
    if req in {"mps", "metal"}:
        if mps_available():
            return "mps", False
        raise RuntimeError("MPS was requested, but torch.backends.mps.is_available() is false.")
    return requested, False


def device_probe_payload(requested: str = "auto") -> dict[str, Any]:
    try:
        resolved, half_supported = resolve_device(requested)
        payload: dict[str, Any] = {
            "ok": True,
            "requested": str(requested),
            "device": resolved,
            "half_supported": bool(half_supported),
            "torch_version": str(getattr(torch, "__version__", "unknown")) if torch is not None else "unavailable",
            "cuda_build": str(getattr(getattr(torch, "version", None), "cuda", None)) if torch is not None else None,
        }
        if str(resolved).startswith("cuda") and torch is not None:
            try:
                payload["device_name"] = str(torch.cuda.get_device_name(0))
            except Exception:
                pass
        elif resolved == "mps":
            payload["device_name"] = "Apple Metal (MPS)"
        else:
            payload["device_name"] = "CPU"
        return payload
    except Exception as exc:
        return {
            "ok": False,
            "requested": str(requested),
            "error": f"{type(exc).__name__}: {exc}",
        }


def run_once(args: argparse.Namespace, device: str, half: bool) -> Path:
    # Keep the device probe lightweight; import the full Ultralytics/scientific
    # stack only when inference actually starts.
    from detection_engine import BeeBehaviorAnalyzer, CSV_COLUMN_ORDER, _save_sorted_csv

    if int(args.motion_max_dim or 0) > 0:
        os.environ["DETECTION_MOTION_MAX_DIM"] = str(int(args.motion_max_dim))
    os.environ["DETECTION_REID"] = "1" if str(args.reid).strip().lower() in {"1", "true", "yes", "on"} else "0"
    if torch is not None:
        try:
            allow_tf32 = str(os.environ.get("ANNOTATION_REVIEWER_ALLOW_TF32", "1")).strip().lower() not in {"0", "false", "no", "off"}
            torch.backends.cudnn.benchmark = True
            torch.backends.cuda.matmul.allow_tf32 = allow_tf32
            torch.backends.cudnn.allow_tf32 = allow_tf32
            if allow_tf32:
                torch.set_float32_matmul_precision("high")
        except Exception:
            pass
    analyzer = BeeBehaviorAnalyzer(model_path=str(args.model), scale_dict={}, load_model=True)
    last_emit = 0.0
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_csv = output_dir / f"{clean_video_stem_for_detection(args.video)}_detections_{stamp}.csv"
    last_seen_frame = 0
    rows_written = 0
    csv_header_written = False

    def csv_scalar(value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, (np.integer,)):
            return int(value)
        if isinstance(value, (np.floating,)):
            value = float(value)
        if isinstance(value, float):
            return value if math.isfinite(value) else ""
        return value

    def append_detection_rows(rows: list[dict[str, Any]]) -> None:
        nonlocal rows_written, csv_header_written
        if not rows:
            return
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        file_exists = out_csv.exists() and out_csv.stat().st_size > 0
        write_header = not csv_header_written and not file_exists
        encoding = "utf-8-sig" if write_header else "utf-8"
        with out_csv.open("a", encoding=encoding, newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMN_ORDER, extrasaction="ignore")
            if write_header:
                writer.writeheader()
            for row in rows:
                writer.writerow({col: csv_scalar(row.get(col, "")) for col in CSV_COLUMN_ORDER})
        csv_header_written = True
        rows_written += len(rows)

    def should_stop() -> bool:
        return read_control(args.control_file) == "stop"

    def progress(frame_id: int, total_frames: int, rows: list[dict[str, Any]], camera_motion: dict[str, Any]) -> None:
        nonlocal last_emit, last_seen_frame
        last_seen_frame = int(frame_id)
        if rows:
            append_detection_rows(rows)
        state = read_control(args.control_file)
        while state == "pause":
            emit("paused", frame=frame_id, total=total_frames, csv=str(out_csv) if rows_written else "", rows=rows_written)
            time.sleep(0.15)
            state = read_control(args.control_file)
        if state == "stop":
            raise KeyboardInterrupt("Detection stopped by user")
        now = time.perf_counter()
        interval = float(args.progress_interval)
        if interval <= 0 or now - last_emit >= interval or frame_id >= total_frames:
            emit(
                "progress",
                frame=frame_id,
                total=total_frames,
                rows=(rows if bool(args.emit_progress_rows) else []),
                camera_motion=camera_motion,
                video=str(args.video),
                device=device,
            )
            last_emit = now

    try:
        all_data, _frame_details, video_info = analyzer.process_video(
            str(args.video),
            scale_value=args.scale,
            job_tag="[GUI]",
            show_progress=False,
            device=device,
            half=half,
            yolo_batch_size=max(1, int(args.yolo_batch_size)),
            yolo_batch_wait_s=max(0.0, float(args.batch_wait)),
            yolo_predict_workers=max(1, int(args.predict_workers)),
            yolo_pipeline=str(args.pipeline),
            decode_backend=str(args.decode_backend),
            ffmpeg_path=str(args.ffmpeg_path),
            ffprobe_path=str(args.ffprobe_path),
            ffmpeg_hwaccel=str(args.ffmpeg_hwaccel),
            ffmpeg_video_codec=str(args.ffmpeg_video_codec),
            ffmpeg_threads=max(0, int(args.ffmpeg_threads)),
            progress_callback=progress,
            stop_callback=should_stop,
        )
        if rows_written <= 0 and all_data:
            _save_sorted_csv(all_data, str(out_csv))
            rows_written = len(all_data)
        emit("done", csv=str(out_csv), rows=len(all_data), video_info=video_info, device=device)
        return out_csv
    except KeyboardInterrupt:
        emit("stopped", csv=str(out_csv) if rows_written else "", rows=rows_written, frame=int(last_seen_frame), error="Detection stopped by user")
        return out_csv
    finally:
        try:
            analyzer.close()
        except Exception:
            pass


def main() -> int:
    try:
        mp.freeze_support()
    except Exception:
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe-device", action="store_true", help="Report worker device availability as JSON and exit.")
    parser.add_argument("--roi-server", action="store_true", help="Keep one model loaded for Track ROI requests on stdin.")
    parser.add_argument("--video", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--model", type=Path, default=default_model_path())
    parser.add_argument("--scale", type=float, default=None)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--half", action="store_true")
    parser.add_argument("--control-file", default="")
    parser.add_argument("--progress-interval", type=float, default=0.25)
    parser.add_argument("--yolo-batch-size", type=int, default=1)
    parser.add_argument("--batch-wait", type=float, default=0.35)
    parser.add_argument("--predict-workers", type=int, default=1)
    parser.add_argument("--pipeline", default="track_batch", choices=["track_batch", "predict_integrator", "process_integrator"])
    parser.add_argument("--partial-interval", type=float, default=2.0)
    parser.add_argument("--decode-backend", default="opencv", choices=["opencv", "ffmpeg"])
    parser.add_argument("--ffmpeg-path", default="ffmpeg")
    parser.add_argument("--ffprobe-path", default="ffprobe")
    parser.add_argument(
        "--ffmpeg-hwaccel",
        default="none",
        choices=["none", "auto", "cuda", "d3d11va", "dxva2", "qsv", "videotoolbox", "vaapi"],
    )
    parser.add_argument("--ffmpeg-video-codec", default="auto")
    parser.add_argument("--ffmpeg-threads", type=int, default=0)
    parser.add_argument("--motion-max-dim", type=int, default=480)
    parser.add_argument("--reid", default="0")
    parser.add_argument("--emit-progress-rows", action="store_true")
    args = parser.parse_args()

    if args.probe_device:
        payload = device_probe_payload(args.device)
        emit("device_probe", **payload)
        return 0 if payload.get("ok") else 2
    if args.roi_server:
        try:
            if not args.model.is_file():
                raise FileNotFoundError(f"model not found: {args.model}")
            device, half_supported = resolve_device(args.device)
            from ultralytics import YOLO
            from tracking.yolo_roi import serve_roi

            model = YOLO(str(args.model))
            serve_roi(model, sys.stdin, emit, device=device, half=bool(args.half and half_supported))
            return 0
        except Exception as exc:
            emit("error", error=str(exc))
            return 1
    if args.video is None or args.output_dir is None:
        emit("error", error="--video and --output-dir are required unless --probe-device is used")
        return 2
    if not args.video.exists():
        emit("error", error=f"video not found: {args.video}")
        return 2
    if not args.model.exists():
        emit("error", error=f"model not found: {args.model}")
        return 2

    try:
        device, half_supported = resolve_device(args.device)
    except Exception as exc:
        emit("error", error=str(exc), requested_device=str(args.device))
        return 2
    half = bool(args.half and half_supported)
    emit("started", video=str(args.video), model=str(args.model), output_dir=str(args.output_dir), device=device, half=half)
    try:
        run_once(args, device, half)
        return 0
    except KeyboardInterrupt as exc:
        emit("stopped", error=str(exc))
        return 130
    except Exception as exc:
        emit("error", error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
