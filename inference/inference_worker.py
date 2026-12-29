from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
from importlib import metadata as package_metadata
import json
import math
import multiprocessing as mp
import os
import subprocess
import sys
import time
import threading
import uuid
from pathlib import Path

# Direct package-script and frozen entry; dependencies live at the application root.
if not __package__ and not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.paths import WORKER_NAMES, application_data_root, macos_bundle
from app.constants import PERFORMANCE_DEFAULTS
from inference.inference_artifacts import clean_video_stem
from typing import Any

import pandas as pd
import numpy as np


try:
    import torch
except Exception:  # pragma: no cover - optional runtime dependency
    torch = None


def application_directory() -> Path:
    if macos_bundle() is not None:
        return application_data_root()
    if bool(getattr(sys, "frozen", False)) or "__compiled__" in globals():
        executable = Path(sys.executable).resolve()
        if (
            sys.platform == "darwin"
            and executable.parent.name == "MacOS"
            and executable.parent.parent.name == "Contents"
            and executable.parent.parent.parent.suffix == ".app"
        ):
            return executable.parent.parent.parent.parent
        return executable.parent
    return Path(__file__).resolve().parent.parent


PROJECT_DIR = application_directory()
# Optional export runtimes may be installed beside a source checkout, isolated from other Python applications.
if not getattr(sys, 'frozen', False):
    extras = PROJECT_DIR / '.worker-packages'
    if extras.is_dir():
        sys.path.append(str(extras))
os.environ.setdefault('YOLO_AUTOINSTALL', 'false')
SUITE_ROOT_DIR = PROJECT_DIR.parent if PROJECT_DIR.name in WORKER_NAMES else PROJECT_DIR
GUI_ROOT_DIR = SUITE_ROOT_DIR
SCRIPT_DIR = SUITE_ROOT_DIR.parent
SETTINGS_INI_PATH = next(
    (candidate for candidate in (PROJECT_DIR / "settings.ini", SUITE_ROOT_DIR / "settings.ini") if candidate.exists()),
    SUITE_ROOT_DIR / "settings.ini",
)


def default_model_path() -> Path:
    try:
        import configparser

        config = configparser.ConfigParser()
        config.read(SETTINGS_INI_PATH, encoding="utf-8-sig")
        value = config.get("inference", "model_path", fallback=None)
        if value is None:
            value = config.get("detection", "model_path", fallback="")
        if value:
            path = Path(value)
            return path if path.is_absolute() else (SETTINGS_INI_PATH.parent / path).resolve()
    except Exception:
        pass
    return SUITE_ROOT_DIR / "models" / "model.pt"


_emit_lock = threading.Lock()


def emit(event: str, **payload: Any) -> None:
    payload["event"] = event
    with _emit_lock:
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
        raise RuntimeError("PyTorch could not be imported by the inference worker.")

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


def worker_runtime_info() -> dict[str, Any]:
    return {
        "source": str(Path(__file__).resolve()),
        "compiled": "__compiled__" in globals(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "python_version": sys.version,
    }


def collect_provenance(model: Path | None) -> dict[str, Any]:
    def git(*arguments: str) -> str | None:
        try:
            result = subprocess.run(
                ["git", "-c", f"safe.directory={PROJECT_DIR.as_posix()}", "-C", str(PROJECT_DIR), *arguments],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return result.stdout.strip() if result.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    versions = {}
    for name in ("ultralytics", "torch", "numpy", "opencv-python"):
        try:
            versions[name] = package_metadata.version(name)
        except package_metadata.PackageNotFoundError:
            versions[name] = None
    model_info: dict[str, Any] = {"path": str(model) if model else None}
    if model is not None:
        from inference.model_info import model_identity
        model_info.update(model_identity(model))
    sources = {}
    for name in ("inference/inference_worker.py", "inference/inference_engine.py", "inference/raw_inference_cache.py", "inference/inference_config.py", "presets_inference/postprocess_schema.json", "inference/model_info.py", "inference/model_adapters.py", "inference/sleap_bridge.py", "core/inference_roi.py", "core/pose.py", "inference/postprocess_lab.py", "media/video_frame_reader.py"):
        source = (SUITE_ROOT_DIR if name.startswith("presets_inference/") else PROJECT_DIR) / name
        if source.is_file():
            sources[name] = hashlib.sha256(source.read_bytes()).hexdigest()
    for source in sorted((PROJECT_DIR / 'inference/postprocess').glob('*.py')):
        sources['inference/postprocess/'+source.name] = hashlib.sha256(source.read_bytes()).hexdigest()
    return {
        "worker": worker_runtime_info(),
        "code": {"commit": git("rev-parse", "HEAD"), "upstream": git("remote", "get-url", "origin"),
                 "working_tree": git("status", "--porcelain"), "source_sha256": sources},
        "packages": versions,
        "model": model_info,
    }


def run_once(args: argparse.Namespace, device: str, half: bool) -> Path:
    # Keep the device probe lightweight; import the full Ultralytics/scientific
    # stack only when inference actually starts.
    from inference.inference_engine import BeeBehaviorAnalyzer, CSV_COLUMN_ORDER, _csv_dataframe
    from inference.inference_config import load_config
    from inference.raw_inference_cache import RawCacheWriter, read_replay_metadata

    from core.annotation_store import ResultStore

    mode = getattr(args, "mode", "raw-postprocess")
    raw_only = mode == "raw-only"
    replay = mode == "replay"
    source_metadata, defaults = read_replay_metadata(args.raw_cache) if replay else ({}, {})
    overrides = None
    if getattr(args, "postprocess_config", None):
        overrides = json.loads(Path(args.postprocess_config).read_text(encoding="utf-8-sig"))
    from core.pose import validate_profiles
    image_group = (overrides or {}).pop('image_group',None)
    expected_model = (overrides or {}).pop('pose_model_id', None)
    profiles = validate_profiles((overrides or {}).pop('pose_profiles', defaults.get('pose_profiles') or {}))
    roi = (overrides or {}).pop('inference_roi', defaults.get('inference_roi'))
    if getattr(args, 'batch_roi', None):
        import cv2
        from media.analysis_clock import source_video_fingerprint
        from core.inference_roi import fit_arenas, find_shapes
        from media.still import IMAGE_EXTENSIONS, ImageCapture
        cap = (ImageCapture(args.video) if Path(args.video).suffix.lower() in IMAGE_EXTENSIONS
               else cv2.VideoCapture(str(args.video)))
        try:
            width, height = (int(cap.get(k)) for k in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT))
        finally:
            cap.release()
        fit = args.batch_roi == 'fit'
        options = (overrides or {}).pop('roi_search', None)
        if fit and options:
            shapes = find_shapes(args.video, **options['search'])
            apply = options['apply']
        else:
            # Preserve legacy command lines that supplied --batch-roi fit alone.
            shapes = fit_arenas(args.video) if fit else []
            apply = dict(input='original', filter='thorax', max_per_include=1 if fit else 0)
        roi = dict(schema='annotation-reviewer.roi', version=1, enabled=fit,
                   video=dict(name=Path(args.video).name, width=width, height=height,
                              video_sample_sha256=source_video_fingerprint(args.video)),
                   shapes=shapes, apply=apply)
    effective_config = load_config(preset=getattr(args, "preset", None), overrides=overrides)
    settings_names = (
        "decode_backend", "ffmpeg_path", "ffprobe_path", "ffmpeg_hwaccel", "ffmpeg_video_codec",
        "ffmpeg_threads", "motion_max_dim", "reid", "scale", "pipeline", "yolo_batch_size",
        "batch_wait", "predict_workers",
    )
    settings = {name: getattr(args, name) for name in settings_names}
    settings.update({key: getattr(args, key, value) for key, value in
        (("yolo_conf", .10), ("yolo_iou", .45), ("yolo_imgsz", 640), ("yolo_max_det", 300),
         ("yolo_augment", False), ("yolo_nms", "auto"), ("yolo_agnostic_nms", False))})
    if replay:
        recorded = source_metadata.get("worker_settings", {})
        for name in settings:
            if name in recorded:
                settings[name] = recorded[name]
        # Engine metadata describes the settings actually used for decoding.
        for name in settings_names[:8]:
            if name in source_metadata:
                settings[name] = source_metadata[name]
        if "has_scale" in source_metadata:
            settings["scale"] = source_metadata["scale"] if source_metadata["has_scale"] else None
    os.environ["INFERENCE_MOTION_MAX_DIM"] = str(int(settings["motion_max_dim"] or 0))
    os.environ["INFERENCE_REID"] = "1" if str(settings["reid"]).strip().lower() in {"1", "true", "yes", "on"} else "0"
    if torch is not None and not replay:
        try:
            allow_tf32 = str(os.environ.get("ANNOTATION_REVIEWER_ALLOW_TF32", "1")).strip().lower() not in {"0", "false", "no", "off"}
            from media.still import IMAGE_EXTENSIONS
            torch.backends.cudnn.benchmark = Path(args.video).suffix.lower() not in IMAGE_EXTENSIONS
            torch.backends.cuda.matmul.allow_tf32 = allow_tf32
            torch.backends.cudnn.allow_tf32 = allow_tf32
            if allow_tf32:
                torch.set_float32_matmul_precision("high")
        except Exception:
            pass
    analyzer = None
    raw_writer = None
    last_emit = 0.0
    from inference.resources import worker_resources
    resource_peak = worker_resources(device, torch)
    initial_gpu_free = resource_peak.get('gpu_free')
    resource_sample_at = 0.
    resource_snapshot = {}
    resource_warmup_frame = 0
    resource_warmup_at = time.perf_counter()
    resource_warmed = False
    provenance = collect_provenance(None if replay else Path(args.model))
    identity = provenance.get('model') or {}
    if expected_model and expected_model != (identity.get('pose_model_id') or identity.get('sha256')):
        raise ValueError('The model changed. Reopen keypoint definitions.')
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f") + "_" + uuid.uuid4().hex[:8]
    run_name = getattr(args, "run_name", None)
    if run_name and (Path(run_name).name != run_name or run_name != output_dir.name):
        raise ValueError("Run name must equal the output directory name.")
    stub = output_dir / (run_name or f"{clean_video_stem(args.video)[:60]}_inference_{stamp}")
    out_csv = Path(str(stub) + ".sqlite")
    raw_cache = out_csv
    if image_group:
        from inference.inference_engine import process_images_to_projects
        if mode!='raw-postprocess':
            raise ValueError('Image groups require raw-postprocess mode.')
        jobs = [(args.video,out_csv,roi)]
        for image,folder,region in image_group:
            dest = Path(folder)/f'{clean_video_stem(image)[:60]}_inference_{uuid.uuid4().hex}.sqlite'
            jobs.append((image,dest,region))
        analyzer = BeeBehaviorAnalyzer(str(args.model),{},postprocess_config=effective_config,
            class_names=json.loads(getattr(args,'class_names','') or 'null'))
        analyzer.pose_profiles = profiles
        options = {k:v for k,v in settings.items() if k.startswith('yolo_')}
        options['yolo_nms'] = {'auto':None,'true':True,'false':False}[str(settings['yolo_nms']).lower()]
        try:
            emit('started',video=str(args.video),device=device)
            outputs = process_images_to_projects(analyzer,jobs,device=device,half=half,
                scale_value=settings['scale'],show_progress=False,**options)
            for offset,path in enumerate(outputs):
                with ResultStore(path) as store,store.db:
                    store.set_metadata(jsonable(dict(provenance=provenance,worker_settings=settings,
                        mode=mode,device=device,half=half,pose_profiles=profiles,postprocess_config=effective_config)))
                emit('image_done',offset=offset,result=str(path))
                if read_control(args.control_file)=='pause':
                    emit('paused')
                    while read_control(args.control_file)=='pause':
                        time.sleep(.1)
                if read_control(args.control_file)=='stop':
                    raise KeyboardInterrupt('Inference stopped by user')
            emit('done',result=str(out_csv))
            return out_csv
        finally:
            analyzer.close()
    result_store = ResultStore(out_csv, exclusive=True)
    run_metadata = {
        "inference_roi": roi, "pose_profiles": profiles,
        "mode": mode, "state": "running", "video": str(Path(args.video).resolve()),
        "raw_cache": str(raw_cache), "postprocess_config": effective_config,
        "worker_settings": settings, "device": device, "half": half,
        "preview_end": int(getattr(args, "preview_end", 0)), "worker": worker_runtime_info(),
        "frame_numbering": "decoded_order_1_based", "format": "annotation-reviewer",
        "confidence_scale": "0..100", "coordinate_format": "xywh_center_pixels",
        "has_reviewed": not raw_only,
    }
    last_seen_frame = 0
    rows_written = 0
    pending_rows = []
    last_result_flush = time.monotonic()
    preview_frames = []
    processing_started_at = time.perf_counter()
    paused_seconds = 0.0

    def artifacts() -> dict[str, Any]:
        raw_metadata = raw_writer.metadata if raw_writer is not None else source_metadata
        return {
            "result": str(out_csv) if not raw_only else "",
            "partial_result": str(out_csv) if not raw_only and run_metadata["state"] != 'complete' else "",
            "raw_cache": str(raw_cache), "metadata": str(raw_cache if raw_only else out_csv),
            "raw_state": raw_metadata.get("state"),
            "raw_complete": bool(raw_metadata.get("complete", False)), "mode": mode,
            "raw_frames": int(raw_metadata.get("frame_count", 0)),
            "raw_detections": int(raw_metadata.get("detection_count", 0)),
        }

    def flush_result():
        nonlocal last_result_flush
        if result_store is not None and pending_rows:
            if raw_writer is not None:
                raw_writer.flush()
            batch = pd.DataFrame(pending_rows)
            batch = batch.reindex(columns=list(dict.fromkeys([*CSV_COLUMN_ORDER, *batch.columns])))
            result_store.save(batch, metadata_values={'last_processed_frame': last_seen_frame}, replace=False, kind='postprocess', audit=False)
            pending_rows.clear()
        last_result_flush = time.monotonic()

    def save_metadata(state: str, **values: Any) -> None:
        flush_result()
        if raw_writer is not None: raw_writer.flush()
        run_metadata.update(state=state, last_processed_frame=last_seen_frame, **values)
        run_metadata.update(artifacts())
        raw_metadata = dict(raw_writer.metadata) if raw_writer is not None else source_metadata
        if result_store is not None:
            with result_store.db:
                result_store.set_metadata(jsonable(run_metadata))
                result_store.raw_source(raw_cache, raw_metadata)
        elif raw_writer is not None:
            raw_writer.update_metadata({'run_metadata': jsonable(run_metadata)})
            raw_writer.flush()
        args._worker_artifacts = artifacts()

    def flush_raw(state: str) -> None:
        if raw_writer is not None and raw_writer.metadata.get("state") != "complete":
            raw_writer.flush(state)

    def append_inference_rows(rows: list[dict[str, Any]]) -> None:
        nonlocal rows_written
        if raw_only or not rows:
            return
        pending_rows.extend(rows)
        rows_written += len(rows)
        if len(pending_rows) >= 2000 or time.monotonic() - last_result_flush >= 0.5:
            flush_result()

    def should_stop() -> bool:
        return read_control(args.control_file) == "stop"

    def progress(frame_id: int, total_frames: int, rows: list[dict[str, Any]], camera_motion: dict[str, Any]) -> None:
        nonlocal last_emit, last_seen_frame, paused_seconds, resource_sample_at, resource_snapshot, resource_peak, resource_warmed
        last_seen_frame = int(frame_id)
        if rows:
            append_inference_rows(rows)
        if bool(args.emit_progress_rows) and not raw_only:
            preview_frames.append({"frame": int(frame_id), "rows": rows})
        state = read_control(args.control_file)
        if state == "pause":
            pause_started = time.perf_counter()
            flush_raw("paused")
            save_metadata("paused")
            emit("paused", frame=frame_id, total=total_frames, rows=rows_written,
                 preview_frames=list(preview_frames), **artifacts())
            preview_frames.clear()
        while state == "pause":
            time.sleep(0.15)
            state = read_control(args.control_file)
        if run_metadata["state"] == "paused":
            paused_seconds += time.perf_counter() - pause_started
        if state == "stop":
            raise KeyboardInterrupt("Inference stopped by user")
        if run_metadata["state"] == "paused":
            flush_raw("running")
            save_metadata("running")
            emit("resumed", frame=frame_id, total=total_frames, **artifacts())
        now = time.perf_counter()
        raw_metadata = raw_writer.metadata if raw_writer is not None else source_metadata
        fps = float(raw_metadata.get("source_fps") or raw_metadata.get("fps") or 25.0)
        elapsed = max(1e-6, now - processing_started_at - paused_seconds)
        if now-resource_sample_at >= 1. or frame_id >= total_frames:
            resource_snapshot = worker_resources(device, torch, peak_ram=resource_peak.get('ram_peak', 0))
            if not resource_warmed and str(settings['pipeline']) in ('process_integrator', 'process_predict') and initial_gpu_free is not None and resource_snapshot.get('gpu_free') is not None:
                resource_snapshot['gpu_peak'] = max(resource_snapshot['gpu_peak'], initial_gpu_free-resource_snapshot['gpu_free']+(384<<20))
            resource_snapshot['gpu_peak'] = max(resource_snapshot['gpu_peak'], resource_peak.get('gpu_peak',0))
            resource_peak = resource_snapshot
            resource_sample_at = now
        resource_warmed = frame_id-resource_warmup_frame >= max(1,int(settings['yolo_batch_size']))*2 and now-resource_warmup_at >= 2.
        interval = float(args.progress_interval)
        if interval <= 0 or now - last_emit >= interval or frame_id >= total_frames:
            emit(
                "progress",
                frame=frame_id,
                total=total_frames,
                rows=(rows if bool(args.emit_progress_rows) and not raw_only else []),
                preview_frames=list(preview_frames),
                rate=float(frame_id) / max(1.0, fps) / elapsed,
                camera_motion=camera_motion,
                video=str(args.video),
                device=device,
                resources=resource_snapshot,
                warmed=resource_warmed,
                **artifacts(),
            )
            last_emit = now
            preview_frames.clear()

    def diagnostic(event):
        nonlocal resource_peak, resource_sample_at, resource_warmup_frame, resource_warmup_at, resource_warmed
        if event.get("event") != "batch_reduced":
            return
        size = max(1,min(int(settings["yolo_batch_size"]),int(event["batch"])))
        settings["yolo_batch_size"] = size
        resource_warmup_frame = last_seen_frame
        resource_warmup_at = time.perf_counter()
        resource_warmed = False
        if str(device).startswith("cuda") and torch is not None:
            torch.cuda.reset_peak_memory_stats(device)
        resource_peak = worker_resources(device, torch, peak_ram=resource_peak.get("ram_peak",0))
        resource_sample_at = 0.
        emit("batch_reduced", batch=size)

    try:
        run_metadata["provenance"] = provenance
        if replay:
            run_metadata["source_metadata"] = source_metadata
            with result_store.db:
                result_store.raw_source(args.raw_cache, source_metadata)
        else:
            raw_writer = RawCacheWriter(raw_cache, metadata={
                "worker_settings": settings, "provenance": provenance,
                "postprocess_config": effective_config,
            }, connection=result_store.db)
        if result_store is not None:
            result_store.save(pd.DataFrame(columns=CSV_COLUMN_ORDER), audit=False, kind='postprocess')
        save_metadata("running")
        emit("started", video=str(args.video), model="" if replay else str(args.model),
             output_dir=str(output_dir), device=device, half=half,
             worker=worker_runtime_info(), **artifacts())
        analyzer = BeeBehaviorAnalyzer(model_path="" if replay else str(args.model), scale_dict={},
                                       load_model=not replay, postprocess_config=effective_config,
                                       class_names=source_metadata.get('class_names') if replay else json.loads(getattr(args,'class_names','') or 'null'),
                                       bee_class_id=source_metadata.get("bee_class_id"),
                                       hornet_class_id=source_metadata.get("hornet_class_id"))
        analyzer.inference_roi = roi
        analyzer.pose_profiles = profiles
        processing_started_at = time.perf_counter()
        resource_warmup_at = processing_started_at
        all_data, _frame_details, video_info = analyzer.process_video(
            str(args.video),
            scale_value=settings["scale"],
            job_tag="[GUI]",
            show_progress=False,
            device=device,
            half=half,
            yolo_batch_size=max(1, int(settings["yolo_batch_size"])),
            yolo_batch_wait_s=max(0.0, float(settings["batch_wait"])),
            yolo_predict_workers=max(1, int(settings["predict_workers"])),
            yolo_pipeline=str(settings["pipeline"]),
            yolo_conf=float(settings["yolo_conf"]), yolo_iou=float(settings["yolo_iou"]),
            yolo_imgsz=int(settings["yolo_imgsz"]), yolo_max_det=int(settings["yolo_max_det"]),
            yolo_augment=bool(settings["yolo_augment"]), yolo_agnostic_nms=bool(settings["yolo_agnostic_nms"]),
            yolo_nms={"auto": None, "true": True, "false": False}[str(settings["yolo_nms"]).lower()],
            decode_backend=str(settings["decode_backend"]),
            ffmpeg_path=str(settings["ffmpeg_path"]),
            ffprobe_path=str(settings["ffprobe_path"]),
            ffmpeg_hwaccel=str(settings["ffmpeg_hwaccel"]),
            ffmpeg_video_codec=str(settings["ffmpeg_video_codec"]),
            ffmpeg_threads=max(0, int(settings["ffmpeg_threads"])),
            raw_cache_writer=raw_writer,
            replay_cache=str(raw_cache) if replay else None,
            raw_only=raw_only,
            preview_end=int(getattr(args, "preview_end", 0)),
            progress_callback=progress,
            diagnostic_callback=diagnostic,
            stop_callback=should_stop,
        )
        if should_stop():
            raise KeyboardInterrupt("Inference stopped by user")
        if raw_writer is not None and raw_writer.metadata.get("state") in {"running", "paused"}:
            raw_writer.finish("complete")
        if not raw_only:
            flush_result()
            result_store.save(_csv_dataframe(all_data, include_diagnostics=True),
                metadata_values=dict(video_info=video_info), kind='postprocess_finalize', audit=False)
        final_rows = int(raw_writer.metadata["detection_count"]) if raw_only else len(all_data)
        save_metadata("complete", rows=final_rows, video_info=video_info)
        emit("done", rows=final_rows, video_info=video_info, device=device, **artifacts())
        return raw_cache if raw_only else out_csv
    except KeyboardInterrupt:
        flush_raw("interrupted")
        save_metadata("interrupted", rows=rows_written)
        emit("stopped", rows=rows_written, frame=int(last_seen_frame),
             preview_frames=list(preview_frames),
             error="Inference stopped by user", **artifacts())
        return out_csv if result_store is not None else raw_cache
    except Exception as exc:
        flush_raw("failed")
        save_metadata("failed", error=f"{type(exc).__name__}: {exc}", rows=rows_written)
        raise
    finally:
        try:
            if analyzer is not None:
                analyzer.close()
        except Exception:
            pass
        finally:
            if raw_writer is not None:
                raw_writer.close()
            if result_store is not None:
                result_store.close()


def main() -> int:
    if '--lab-serve' in sys.argv:
        from inference.postprocess_lab import serve
        return serve()
    try:
        mp.freeze_support()
    except Exception:
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-info", action="store_true")
    parser.add_argument("--yolo-augment", action="store_true")
    parser.add_argument("--yolo-agnostic-nms", action="store_true")
    parser.add_argument("--yolo-nms", choices=["auto", "true", "false"], default="auto")
    parser.add_argument("--probe-device", action="store_true", help="Report worker device availability as JSON and exit.")
    parser.add_argument("--roi-server", action="store_true", help="Keep one model loaded for Track ROI requests on stdin.")
    parser.add_argument("--import-pose", type=Path)
    parser.add_argument("--pose-format", choices=('slp', 'npz', 'csv'))
    parser.add_argument("--sleap-partner", type=Path)
    parser.add_argument("--pack-sleap", type=Path, metavar="OUTPUT")
    parser.add_argument("--pose-output", type=Path)
    parser.add_argument("--two-arenas", action="store_true")
    parser.add_argument("--batch-roi", choices=("fit", "off"))
    parser.add_argument("--video", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--model", type=Path, default=default_model_path())
    parser.add_argument("--mode", choices=["raw-only", "raw-postprocess", "replay"], default="raw-postprocess")
    parser.add_argument("--run-name", help="Use the enclosing run directory name for all output artifacts")
    parser.add_argument("--raw-cache", type=Path, help="Existing upstream cache to replay.")
    parser.add_argument("--preset", help="Preset identifier from the presets directory.")
    parser.add_argument("--yolo-conf", type=float, default=.10)
    parser.add_argument("--yolo-iou", type=float, default=.45)
    parser.add_argument("--yolo-imgsz", type=int, default=640)
    parser.add_argument("--yolo-max-det", type=int, default=300)
    parser.add_argument("--class-names", default="", help="JSON model-ID to annotation-class mapping.")
    parser.add_argument("--postprocess-config", type=Path, help="JSON postprocessing overrides.")
    parser.add_argument("--preview-end", type=int, default=0, help="Last frame to process (0 means all).")
    parser.add_argument("--scale", type=float, default=None)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--half", action="store_true")
    parser.add_argument("--control-file", default="")
    parser.add_argument("--progress-interval", type=float, default=0.25)
    parser.add_argument("--yolo-batch-size", type=int, default=PERFORMANCE_DEFAULTS["inference/yolo_batch_size"])
    parser.add_argument("--batch-wait", type=float, default=0.35)
    parser.add_argument("--predict-workers", type=int, default=PERFORMANCE_DEFAULTS["inference/predict_workers"])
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
    parser.add_argument("--ffmpeg-threads", type=int, default=PERFORMANCE_DEFAULTS["inference/ffmpeg_threads"])
    parser.add_argument("--motion-max-dim", type=int, default=480)
    parser.add_argument("--reid", default="0")
    parser.add_argument("--emit-progress-rows", action="store_true")
    args = parser.parse_args()

    if args.pack_sleap:
        from inference.sleap_bridge import pack_model
        try:
            pack_model([args.model, args.sleap_partner] if args.sleap_partner else args.model, args.pack_sleap)
            emit("done", file=str(args.pack_sleap))
            return 0
        except Exception as exc:
            emit("error", error=str(exc))
            return 2
    if args.import_pose:
        from inference.pose_import import import_project
        try:
            count = import_project(args.import_pose,args.video,args.pose_output,args.two_arenas,
                                   format_hint=args.pose_format)
            emit("done",rows=count)
            return 0
        except Exception as exc:
            emit("error",error=str(exc))
            return 1
    if args.model_info:
        try:
            from inference.model_info import read_model_metadata
            emit("model_info", **read_model_metadata(args.model))
            return 0
        except Exception as exc:
            emit("model_info", error=str(exc))
            return 2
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

            from inference.model_adapters import load_model
            model = load_model(str(args.model), YOLO)
            from core.class_catalog import load_class_catalog
            names = json.loads(args.class_names) if args.class_names else load_class_catalog()[0]
            from inference.model_info import inference_class_names
            serve_roi(model, sys.stdin, emit, device=device, half=bool(args.half and half_supported),
                      class_names=inference_class_names(model, names))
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
    if args.preview_end < 0:
        emit("error", error="--preview-end must be nonnegative")
        return 2
    if args.mode == "replay" and (args.raw_cache is None or not args.raw_cache.is_file()):
        emit("error", error="--raw-cache must name an existing cache in replay mode")
        return 2
    if args.mode != "replay" and args.raw_cache is not None:
        emit("error", error="--raw-cache is an input for replay mode only")
        return 2
    if args.mode != "replay" and not args.model.is_file():
        emit("error", error=f"model not found: {args.model}")
        return 2

    try:
        device, half_supported = ("cpu", False) if args.mode == "replay" else resolve_device(args.device)
    except Exception as exc:
        emit("error", error=str(exc), requested_device=str(args.device))
        return 2
    half = bool(args.half and half_supported)
    try:
        run_once(args, device, half)
        return 0
    except KeyboardInterrupt as exc:
        emit("stopped", error=str(exc))
        return 130
    except Exception as exc:
        emit("error", error=str(exc), **getattr(args, "_worker_artifacts", {}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
