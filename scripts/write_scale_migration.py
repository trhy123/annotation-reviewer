"""Build and verify new Reviewer SQLite revisions from a registry of source projects."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import ExitStack, closing
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import camera_geometry, camera_solution, scale_calibration
from core.annotation_geometry import geometry_fingerprint, registered_annotation_rows
from core.annotation_store import packed
from core.metric_footprint import measurement_footprint
from media.analysis_clock import resolve_analysis_timeline, source_video_fingerprint
from media.export_clock import probe_source_timing
from scripts.plan_scale_migration import _identity, _json_safe, _snapshot_metadata_rows, _write_new_json, plan_metadata

POLICY = 'saved-geometry-revision-v2'


def _open_read(path):
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True, timeout=15)


def _verified_source_clock(video, metadata, ffmpeg):
    base, edges = probe_source_timing(ffmpeg, video)
    ffprobe = Path(ffmpeg).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe')
    command = [str(ffprobe),'-v','error','-select_streams','v:0','-show_entries','stream=width,height',
               '-of','json',str(video)]
    image = json.loads(subprocess.check_output(command,timeout=30))['streams'][0]
    times = [round((tick-edges[0])*base*1_000_000) for tick in edges]
    fps = 1e6*(len(times)-1)/times[-1]
    source = dict(pts_us=times[:-1],end_us=times[-1],decoded_picture_count=len(times)-1,
                  width=int(image['width']),height=int(image['height']),fps=fps,
                  video_sample_sha256=source_video_fingerprint(video))
    original = resolve_analysis_timeline(metadata,(metadata.get('camera_anchor_keyframes') or {}).get('review'))
    return resolve_analysis_timeline(dict(geometry_timeline=source,info_video=metadata.get('info_video')),
                                     registered_timeline=original)


def _rows(path):
    with closing(_open_read(path)) as db:
        db.execute('PRAGMA query_only=ON')
        cols = {row[1] for row in db.execute('PRAGMA table_info(reviewed_detections)')}
        names = [k for k in ('frame','x','y','class','track_id','camera_motion_dx','camera_motion_dy') if k in cols]
        return pd.read_sql_query('SELECT '+','.join(f'"{k}"' for k in names)+' FROM reviewed_detections ORDER BY rowid',db)


def _row_content_digest(path):
    with closing(_open_read(path)) as db:
        db.execute('PRAGMA query_only=ON')
        cursor=db.execute('SELECT * FROM reviewed_detections ORDER BY rowid')
        digest=hashlib.sha256(repr(cursor.description).encode())
        for group in iter(lambda:cursor.fetchmany(4096), []):
            digest.update(repr(group).encode('utf-8'))
        return digest.hexdigest()


def _scope(rows, project, count):
    """Keep every row, but bind acceptance to an explicit, reviewable source window."""
    frames=pd.to_numeric(rows.frame,errors='coerce').to_numpy(float)
    invalid=~np.isfinite(frames)|(frames<1)|(frames!=np.floor(frames))
    declared=project.get('analysis_range')
    if declared is None and invalid.any():
        raise ValueError('Malformed decoded picture IDs require an explicit analysis_range and exclusion record.')
    bounds=declared if declared is not None else (frames.min(),frames.max())
    if not isinstance(bounds,(list,tuple)) or len(bounds)!=2:
        raise ValueError('analysis_range must contain two positive integer source picture IDs.')
    numeric=np.asarray(bounds,dtype=float)
    if not np.isfinite(numeric).all() or np.any(numeric!=np.floor(numeric)):
        raise ValueError('analysis_range boundaries must be integer source picture IDs.')
    first,last=map(int,numeric)
    if first<1 or first>last or last>count:
        raise ValueError(f'Analysis requires pictures {first}–{last}, but the decoded source has {count}.')
    inside=np.isfinite(frames)&(frames>=first)&(frames<=last)
    if np.any(invalid&inside):
        raise ValueError('Malformed decoded picture IDs inside the analysis range must be repaired from source evidence.')
    exclusions=None
    if invalid.any():
        # A NaN/unknown ID cannot be placed outside a window; do not infer its time.
        outside=np.isfinite(frames)&((frames<first)|(frames>last))
        if np.any(invalid&~outside):
            raise ValueError('Rows with unknown source picture IDs cannot be assigned outside the analysis range.')
        reason=project.get('invalid_rows_reason')
        if project.get('invalid_rows_policy')!='preserve_exclude_outside_analysis' or not isinstance(reason,str) or not reason.strip():
            raise ValueError('Malformed picture IDs outside the window need invalid_rows_policy=preserve_exclude_outside_analysis and invalid_rows_reason.')
        selected=rows.loc[invalid,['frame','x','y']]
        exclusions=dict(policy='preserve_exclude_outside_analysis',reason=reason.strip(),
            count=int(invalid.sum()),source_row_positions_0_based=np.flatnonzero(invalid).tolist(),
            source_frames=selected.frame.tolist(),raw_evidence_sha256=geometry_fingerprint(_json_safe(selected.to_dict('records'))))
    return first,last,~invalid&(frames<=count),inside&~invalid,exclusions


def _motion_coverage(camera, first, last, width, height):
    motion=camera_solution.analysis_camera_motion(camera)
    matrices=motion.matrices(range(first,last+1))
    inverse=camera_geometry.inverse_camera_matrices(matrices,strict=True)
    roi=[[0.,0.],[width,0.],[width,height],[0.,height]]
    valid=camera_geometry.projection_domain_mask(inverse,roi)
    return motion, inverse, dict(valid=int(valid.sum()), invalid=int((~valid).sum()),first=first,last=last)


def _footprints(old, new, before, after, inverse, first, width, height):
    """Use the same physical footprint as v53, including the persisted metric ROI."""
    dimensions=(width,height)
    if min(dimensions)<=0:
        return {'status':'missing_image_dimensions'}
    source=np.array([[0,0],[width,0],[width,height],[0,height]],float)
    evidence=[]
    cache={}
    for i, inv in enumerate(inverse,first):
        areas=[]
        pair_status=[]
        for cal,contract in [(old,before),(new,after)]:
            origin=contract.get('origin_px_in_scale')
            ref=contract.get('scale_reference_frame')
            key=(contract['effective_scale_sha256'],str(origin),ref,inv.tobytes())
            if key not in cache:
                if cal is None or origin is None or not np.isfinite(inv).all():
                    cache[key]=(None,'unavailable')
                else:
                    # Each view is defined in the same fixed native space used by the mapper.
                    native=camera_geometry.transform_points_homography(source,inv)
                    motion=contract['_validation_motion']
                    if ref is not None:
                        native=camera_geometry.transform_points_homography(native,motion.matrix(ref))
                    f=measurement_footprint(cal,native,origin)
                    cache[key]=(f.measured.area if f.measured is not None else None,f.status)
            area,status=cache[key]
            areas.append(area)
            pair_status.append(status)
        evidence.append((i,*areas,*pair_status))
    deltas=np.array([abs(a-b) for _,a,b,*_ in evidence if a is not None and b is not None])
    return dict(frames=len(evidence),paired=len(deltas),before=dict(Counter(x[3] for x in evidence)),
                after=dict(Counter(x[4] for x in evidence)),
                max_area_difference_cm2=float(deltas.max()) if len(deltas) else None)


def _verify_published(snapshot, rows, expected_meta, expected_contract, expected_coords, expected_row_hash):
    with closing(_open_read(snapshot)) as db:
        assert db.execute('PRAGMA quick_check').fetchone()==('ok',)
    metadata, _, _ = _snapshot_metadata_rows(snapshot, 2)
    if _row_content_digest(snapshot)!=expected_row_hash:
        raise ValueError('Reviewed annotation records changed in the revision.')
    if any(metadata.get(key)!=_json_safe(value) for key,value in expected_meta.items()):
        raise ValueError('Existing revision metadata or historical provenance does not match the request.')
    message='Committed analysis geometry must never fit calibration data'
    # The final check runs in this migration worker, separate from GUI editing.
    with ExitStack() as guard:
        for module,names in ((camera_solution,('saved_camera_motion',)),
            (camera_geometry,('fit_camera_motion',)),
            (scale_calibration,('derive_calibration','fit_planar_calibration','fit_directional_scale',
                'fit_ruler_line','_fit_line_run','_lm_fit','ruler_line_calibration','fixed_local_field'))):
            for name in names:
                guard.enter_context(patch.object(module,name,side_effect=AssertionError(message)))
        coords, contract=registered_annotation_rows(rows,metadata,scale_mode='saved')
    if contract['id']!=expected_contract['id']:
        raise ValueError('Coordinate or time contract changed after SQLite round trip.')
    for key in ('registered_x_cm','registered_y_cm','registered_ruler_s_cm','geometry_time_us'):
        np.testing.assert_allclose(coords[key],expected_coords[key],rtol=0,atol=0,equal_nan=True)
    np.testing.assert_array_equal(coords['metric_status'],expected_coords['metric_status'])


def write_migration_copy(project, directory, *, apply=False):
    """Preflight all rows, then publish a new revision only after a validated round trip."""
    source=Path(project['source']).resolve()
    directory=Path(directory).resolve()
    directory.mkdir(parents=True,exist_ok=True)
    original=_identity(source)
    report=dict(policy=POLICY,source=str(source),source_identity=original,
                bout_id=project.get('bout_id'),target_model=project.get('target_model'),
                publication_scope=project.get('publication_scope','analysis_ready'),geometry_published=False,
                geometry_ready=False,metric_time_ready=False,analysis_ready=False)
    if report['publication_scope'] not in ('analysis_ready','geometry_only'):
        raise ValueError('publication_scope must be analysis_ready or geometry_only.')
    expected=project.get('source_sha256')
    if expected is not None and expected!=original['sha256']:
        return dict(report,classification='blocked',reasons=['source_revision_changed'])
    with TemporaryDirectory(prefix='.ar-revision-',dir=directory) as folder:
        snapshot=Path(folder)/'revision.sqlite'
        with closing(_open_read(source)) as incoming, closing(sqlite3.connect(snapshot)) as backup:
            incoming.backup(backup,pages=2048,sleep=.05)
        if _identity(source)!=original:
            return dict(report,classification='blocked',reasons=['source_changed_during_backup'])
        metadata, _, _ = _snapshot_metadata_rows(snapshot, 2)
        old_metadata=dict(metadata)
        rows=_rows(snapshot)
        if rows.empty:
            return dict(report,classification='blocked',reasons=['empty_reviewed_annotations'])
        video_info=dict(metadata.get('info_video') or {})
        declared_count=int(video_info.get('total_frames') or rows.frame.max())
        count=declared_count
        frame_count_source='declared_frame_count'
        if project.get('video'):
            video=Path(project['video']).resolve()
            video_stat=(video.stat().st_size,video.stat().st_mtime_ns)
            ffmpeg=shutil.which('ffmpeg')
            if ffmpeg is None:
                raise ValueError('FFmpeg and ffprobe are required to verify the registered source video.')
            clock=_verified_source_clock(video,metadata,ffmpeg)
            metadata['geometry_timeline']=clock
            count=clock['decoded_picture_count']
            video_info.update(total_frames=count,width=clock['width'],height=clock['height'])
            frame_count_source='verified_decoded_pictures'
            report['video']=str(video)
            report['timing']={k:v for k,v in clock.items() if k!='pts_us'}
        metadata['info_video']=video_info
        if project.get('confirmed_cfr_fps') is not None:
            evidence=project.get('timing_evidence')
            if not isinstance(evidence,str) or not evidence.strip():
                raise ValueError('confirmed_cfr_fps needs nonempty timing_evidence from source verification.')
            confirmed=resolve_analysis_timeline(metadata,(metadata.get('camera_anchor_keyframes') or {}).get('review'),
                                               confirmed_cfr_fps=project['confirmed_cfr_fps'])
            if confirmed['timestamp_source']!='pts':
                confirmed['cfr_confirmation']=dict(fps=confirmed['fps'],source='explicit_migration_manifest',
                                                   evidence=evidence.strip())
                metadata['geometry_timeline']=confirmed
                report['time_confirmation']=confirmed['cfr_confirmation']
        if not metadata.get('scale_calibration') and not metadata.get('scale_px_per_cm') and project.get('scale_px_per_cm'):
            scale=float(project['scale_px_per_cm'])
            if math.isfinite(scale) and scale>0:
                metadata['scale_px_per_cm']=scale
                report['scale_scalar_source']='registered_boutlist'
        first,last,decoded_rows,in_range,row_exclusions=_scope(rows,project,count)
        analysis_rows=rows.loc[in_range]
        if analysis_rows.empty:
            return dict(report,classification='blocked',reasons=['empty_analysis_range'])
        report['analysis_range']=[first,last]
        report['row_exclusions']=row_exclusions
        report.update(rows=len(rows), outside_decoded_pictures=int((~decoded_rows).sum()),
                      declared_picture_count=declared_count, decoded_picture_count=count)
        plan=plan_metadata(metadata,analysis_rows,target_model=report['target_model'],frame_count_source=frame_count_source,
                           persist_missing_coefficients=True,click_sigma_px=project.get('click_sigma_px'))
        report.update({key:plan[key] for key in ('classification','scale_classification','reasons','candidate_scale',
            'resolution','target_diagnostics','candidate_registration_issues','camera','sample_comparison','click_uncertainty',
            'nonblocking_warnings','manual_review_reasons',
            'original_scale_sha256','candidate_scale_sha256','time')
                       if key in plan})
        comparison=report.get('sample_comparison')
        if comparison is not None:
            comparison['note']='Every reviewed row in the declared analysis range; all rows retained and classified separately.'
        if 'after' not in plan.get('contracts',{}):
            return report
        candidate=plan['candidate_scale']
        if candidate is None and report['target_model'] is None:
            candidate=scale_calibration.load_saved_calibration(None, metadata.get('scale_px_per_cm'))
        if candidate is not None:
            candidate=scale_calibration.calibration_to_json_value(candidate)
        updated=dict(metadata,scale_calibration=candidate,camera_anchor_keyframes=plan['candidate_camera'])
        after=plan['contracts']['after']
        before=plan['contracts']['before']
        width,height=(int(video_info.get(k) or 0) for k in ('width','height'))
        motion,inverse,coverage=_motion_coverage(plan['candidate_camera'],first,last,width,height)
        report['camera_coverage']=coverage
        coords,final_contract=registered_annotation_rows(rows,updated,scale_mode='saved')
        report['all_row_status']=dict(Counter(coords['metric_status']))
        report['status_in_analysis_range']=dict(Counter(coords['metric_status'][in_range]))
        allowed_status={'valid','extrapolated'}
        if final_contract.get('unit')=='cm_along_ruler':
            allowed_status.add('valid_1d')
        status_issues=set(report['status_in_analysis_range'])-allowed_status
        report['geometry_ready']=bool(not status_issues and coverage['valid'] and not coverage['invalid']
                                      and final_contract.get('scale_status')=='available')
        report['metric_time_ready']=bool(final_contract.get('timeline',{}).get('rate_verified'))
        report['analysis_ready']=report['geometry_ready'] and report['metric_time_ready']
        report['analysis_ready_scope']='geometry_and_verified_source_time; study-specific filters still apply'
        if not report['metric_time_ready']:
            report['time']['publication_limit']='geometry_only_until_source_timing_is_verified'
        report['coordinate_contract_id']=final_contract['id']
        report['prior_coordinate_contract_id']=before['id']
        report['camera_solution_id']=motion.solution_sha256
        report['scale_assumptions']=final_contract['scale']['assumptions']
        if report['classification']=='unchanged' and (candidate != old_metadata.get('scale_calibration')
                or metadata.get('geometry_timeline') != old_metadata.get('geometry_timeline')):
            report['classification']='automatic'
            report['reasons'].append('persist_final_parameters_and_source_clock')
        if candidate is not None and after.get('unit')=='cm':
            old_scale=scale_calibration.load_saved_calibration(old_metadata.get('scale_calibration'),metadata.get('scale_px_per_cm'))
            new_scale=scale_calibration.load_saved_calibration(candidate)
            if coverage['invalid'] or not coverage['valid']:
                report['reasons'].append('invalid_camera_frames_excluded')
            if before['effective_scale_sha256']==after['effective_scale_sha256']:
                report['footprint']=dict(status='same_mapping_domain_and_camera',frames=last-first+1)
            elif old_scale is not None and new_scale is not None:
                old_basis=dict(before,_validation_motion=motion)
                new_basis=dict(after,_validation_motion=motion)
                report['footprint']=_footprints(old_scale,new_scale,old_basis,new_basis,inverse,first,width,height)
        clock_id=geometry_fingerprint(metadata.get('geometry_timeline'))
        review_id=geometry_fingerprint(dict(policy=POLICY,source=original,scale=scale_calibration.scale_definition_fingerprint(candidate),
            camera=motion.solution_sha256,clock=clock_id,target=report['target_model'],contract=final_contract['id'],
            analysis_range=[first,last],publication_scope=report['publication_scope'],row_exclusions=row_exclusions,
            click_uncertainty=report.get('click_uncertainty')))
        report['approval_id']=review_id
        approval_reasons={'explicit_model_requires_review','conditional_fit_requires_review',
                          'save_final_camera_solution_once'}
        geometry_only=(report['publication_scope']=='geometry_only' and status_issues=={'unregistered_origin'}
            and coverage['valid'] and not coverage['invalid'] and after.get('scale_status')=='available')
        reasons=set(report['reasons'])
        if geometry_only:
            approval_reasons.add('candidate_coordinate_registration_needs_review')
        approved=(report['classification']=='needs_review' and bool(reasons&{
                'explicit_model_requires_review','conditional_fit_requires_review'})
            and reasons<=approval_reasons and candidate is not None and project.get('approval_id')==review_id
            and (report['geometry_ready'] or geometry_only))
        preserve_geometry_only=(geometry_only and report['scale_classification'] in ('automatic','unchanged')
            and reasons <= {'saved_complete_model_preserved','save_final_camera_solution_once',
                'candidate_coordinate_registration_needs_review','algebraically_equivalent_uniform',
                'persist_complete_legacy_scale','persist_final_parameters_and_source_clock',
                'complete_longitudinal_evidence_default_first_tick_cross_axis'})
        eligible=(report['classification'] in ('automatic','unchanged') or approved or preserve_geometry_only)
        if not apply or not eligible:
            return report
        if not report['geometry_ready'] and not geometry_only:
            return dict(report,classification='needs_review',reasons=[*report['reasons'],'unusable_saved_geometry'])
        row_hash=_row_content_digest(snapshot)
        previous={k:old_metadata.get(k) for k in ('scale_calibration','scale_px_per_cm','camera_anchor_keyframes',
                 'info_video','info_points','geometry_timeline','geometry_revision','metric_coordinate_contract')}
        updates={k:updated.get(k) for k in ('info_video','scale_calibration','camera_anchor_keyframes','geometry_timeline')}
        if candidate is not None:
            updates['scale_px_per_cm']=scale_calibration.calibration_mean_scale(candidate)
        updates['geometry_revision']=_json_safe(dict(id=review_id,policy=POLICY,previous=previous,
            source_identity=original,reviewed_rows_sha256=row_hash,coordinate_contract=final_contract,
            reasons=report['reasons'],approval='explicit_project_approval' if approved else None,
            validation_scope=dict(analysis_range=[first,last],publication_scope=report['publication_scope'],
                                  geometry_ready=report['geometry_ready'],metric_time_ready=report['metric_time_ready'],
                                  analysis_ready=report['analysis_ready'],row_exclusions=row_exclusions),
            click_uncertainty=report.get('click_uncertainty')))
        updates['metric_coordinate_contract']=dict(version=1,space='legacy_source_derived')
        with closing(sqlite3.connect(snapshot)) as db:
            db.execute('PRAGMA journal_mode=DELETE')
            with db:
                db.executemany('INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                               [(k,packed(v)) for k,v in updates.items()])
        name=project.get('bout_id') or source.stem
        if Path(name).name!=name or name in ('.','..'):
            raise ValueError('Invalid revision name.')
        destination=directory/f'{name}-{review_id[:12]}.sqlite'
        if destination.exists():
            _verify_published(destination,rows,updates,final_contract,coords,row_hash)
        else:
            _verify_published(snapshot,rows,updates,final_contract,coords,row_hash)
            if _identity(source)!=original:
                raise ValueError('Source changed before publication.')
            if project.get('video') and (video.stat().st_size,video.stat().st_mtime_ns)!=video_stat:
                raise ValueError('Source video changed during validation.')
            try:
                os.link(snapshot,destination)
            except FileExistsError:
                _verify_published(destination,rows,updates,final_contract,coords,row_hash)
        return dict(report,published=str(destination),geometry_published=True,published_sha256=_identity(destination)['sha256'],
                    source_unchanged=_identity(source)==original,reviewed_rows_sha256=row_hash,explicitly_approved=bool(approved))


def _run(project, directory, apply):
    try:
        result=write_migration_copy(project, directory, apply=apply)
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError,AssertionError,sqlite3.Error,subprocess.SubprocessError) as error:
        result=dict(source=str(project.get('source')),bout_id=project.get('bout_id'),
                    classification='blocked',reasons=['validation_failed'],error=str(error))
    return _json_safe(result)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True,help='JSON projects: source; optional video/bout_id/analysis_range/target_model/click_sigma_px/approval_id; publication_scope; invalid_rows_policy/reason; confirmed_cfr_fps/timing_evidence.')
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--workers',type=int,default=1)
    parser.add_argument('--apply',action='store_true',help='Publish new validated copies in the output directory.')
    args=parser.parse_args(argv)
    projects=json.loads(args.manifest.read_text(encoding='utf-8-sig'))
    if not isinstance(projects,list) or not projects or args.workers<1:
        parser.error('Use a nonempty project list and at least one worker.')
    args.out.mkdir(parents=True,exist_ok=True)
    records=[]
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        batch=[executor.submit(_run,p,args.out,args.apply) for p in projects]
        for future in as_completed(batch):
            result=future.result()
            records.append(result)
            print(result.get('bout_id'),result['classification'],result.get('published'),result.get('error',''),flush=True)
    ordered=sorted(records,key=lambda r:str(r.get('bout_id') or r.get('source')))
    manifest=dict(policy=POLICY,apply=args.apply,summary=dict(Counter(r['classification'] for r in ordered)),
        publication_summary=dict(geometry_published=sum(bool(r.get('geometry_published')) for r in ordered),
            analysis_ready_published=sum(bool(r.get('geometry_published') and r.get('analysis_ready')) for r in ordered),
            geometry_only_published=sum(bool(r.get('geometry_published') and not r.get('analysis_ready')) for r in ordered),
            unverified_time_published=sum(bool(r.get('geometry_published') and not r.get('metric_time_ready')) for r in ordered),
            unpublished=sum(not bool(r.get('geometry_published')) for r in ordered)),projects=ordered)
    _write_new_json(args.out/('written-revisions.json' if args.apply else 'review-plan.json'),manifest)
    if args.apply:
        if any(r['classification']=='blocked' for r in ordered):
            return 2
        return int(any(not r.get('published') or not r.get('source_unchanged') or not r.get('analysis_ready') for r in ordered))
    return int(any(r['classification'] == 'blocked' for r in ordered))


if __name__ == '__main__':
    raise SystemExit(main())
