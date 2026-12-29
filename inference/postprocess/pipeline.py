"""Validated phase order; all algorithms share one analyzer and one frame context."""
from dataclasses import dataclass


@dataclass
class FrameContext:
    frame_id: object
    frame: object
    yolo_result: object
    all_data: object
    frame_details: object
    video_name: object
    scale: object
    width: object
    height: object
    reid_enabled: object
    diagnostic_callback: object
    profile_mark: object
    current_frame_data: object = None
    ignored_frame_data: object = None
    active_stable_ids: object = None
    bee_areas: object = None
    relink_diag: object = None
    detections: object = None
    low_conf_detections: object = None
    phase_motion: object = None
    camera_shift: object = None
    frame_camera_motion: object = None


PHASES = {
    'frame': ('prepare', 'camera_motion', 'association', 'low_confidence', 'observed_rows', 'lost_tracks', 'publish'),
    'relink': ('hornet_resume', 'general_relink', 'drop_relink', 'static_relink'),
    'finalize': ('trim_terminal', 'ghost_rollback', 'post_ignore', 'dedupe', 'first_last', 'sort'),
}


def validate_pipeline(value):
    if not isinstance(value, dict) or set(value) != set(PHASES):
        raise ValueError('Pipeline must define frame, relink and finalize orders.')
    result = {}
    for name, required in PHASES.items():
        order = value[name]
        if not isinstance(order, list) or not all(isinstance(step, str) for step in order):
            raise ValueError(f'Pipeline {name} must be a list of stage names.')
        if len(order) != len(required) or set(order) != set(required):
            raise ValueError(f'Pipeline {name} must contain each stage exactly once: {required}')
        # Frame state producers precede their consumers. Final cleanup similarly
        # requires removal -> deduplication -> endpoint marking -> sorting.
        if name != 'relink' and tuple(order) != required:
            raise ValueError(f'Pipeline {name} violates stage dependencies; required order: {required}')
        result[name] = list(order)
    return result


def run_image(analyzer,ctx):
    """Use ordinary candidate filtering and Pose checks without temporal association."""
    analyzer._stage_prepare(ctx)
    ctx.frame_camera_motion = {}
    for i,det in enumerate(ctx.detections,1):
        x,y,w,h = map(float,det['box'])
        item = analyzer._build_track_item(ctx.video_name,ctx.scale,1,i,det['raw_track_id'],1,
            det['conf']*100,w*h,analyzer._class_label(det['cls']),'detect','active',x,y,w,h)
        item.update(is_first_frame=True,is_last_frame=True,raw_det_index=det['det_index'])
        pose = ctx.pose_by_index.get(det['det_index'])
        if pose:
            item['pose_json'] = pose
        if analyzer.region:
            analyzer.region.at(1).constrain(item)
        ctx.current_frame_data.append(item)
    analyzer._stage_publish(ctx)
    if analyzer.modules['pose_checks']:
        from inference.postprocess.pose import finalize_poses
        finalize_poses(analyzer,ctx.frame_details)


def run_frame(analyzer, ctx):
    for stage in analyzer.postprocess_config['pipeline']['frame']:
        getattr(analyzer, '_stage_'+stage)(ctx)


def run_finalize(analyzer, all_data, frame_details, video_name, scale, profile_mark):
    for stage in analyzer.postprocess_config['pipeline']['finalize']:
        if stage == 'trim_terminal':
            analyzer._trim_terminal_interp_tails(all_data, frame_details)
            mark = 'trim_terminal_done'
        elif stage == 'ghost_rollback':
            if analyzer.modules['ghost_rollback']:
                analyzer._post_ignore_short_overlaps(frame_details, emit_ignored=bool(analyzer.modules['post_ignore']))
            mark = 'post_ignore_short_overlaps_done'
        elif stage == 'post_ignore':
            analyzer._run_post_ignore_module(frame_details, video_name, scale)
            mark = 'post_ignore_module_done'
        elif stage == 'dedupe':
            analyzer._dedupe_same_frame_detected(frame_details)
            mark = 'dedupe_done'
        elif stage == 'first_last':
            if analyzer.region or any(analyzer.modules.get(k) for k in ('pose_checks','pose_interpolation','pose_reselect')):
                from inference.postprocess.pose import finalize_poses
                finalize_poses(analyzer, frame_details)
                if analyzer.region and analyzer.region.anchor == 'fit_box':
                    for fid,frame in frame_details.items():
                        region = analyzer.region.at(fid)
                        for row in frame['data']:
                            region.constrain(row)
            analyzer._mark_first_and_last_windows(frame_details)
            mark = 'first_last_done'
        else:
            analyzer._sort_frame_details_data(frame_details)
            mark = 'sort_frame_details_done'
        profile_mark(mark)
