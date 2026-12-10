import json
import sqlite3
from contextlib import closing

import numpy as np
import pandas as pd
import pytest

from core.annotation_store import ResultStore
from core.camera_geometry import CAMERA_ENGINE_V2
from examples.analysis_example.utils.readers import read_sqlite
from scripts.write_scale_migration import main, write_migration_copy


def test_writer_preserves_rows_and_freezes_camera_with_wal(tmp_path):
    source = tmp_path / 'source.sqlite'
    camera = dict(enabled=True, model='translation', geometry_engine_version=CAMERA_ENGINE_V2,
                  anchor_count=1, keyframes={'1':[[0.,0.]], '4':[[1.5,.5]]})
    raw = pd.DataFrame(dict(frame=[1,2,3,4],track_id=[1]*4,x=[15.,25.,35.,45.],y=[50.]*4))
    with ResultStore(source) as store:
        store.save(raw,metadata_values=dict(info_video=dict(total_frames=4,width=80,height=80,fps=25.),
                                            scale_calibration=10., camera_anchor_keyframes=camera))
    with closing(sqlite3.connect(source)) as active:
        active.execute('pragma journal_mode=wal')
        active.execute("UPDATE reviewed_detections SET x=26 WHERE frame=2")
        active.commit()
        before = source.read_bytes()
        wal = source.with_name(source.name+'-wal')
        before_wal = wal.read_bytes()
        project = dict(source=str(source), bout_id='synthetic')
        result = write_migration_copy(project, tmp_path/'revision', apply=True)
        assert result['classification']=='automatic' and result['published']
        assert result['source_identity']['wal_bytes'] == len(before_wal)
        again = write_migration_copy(project, tmp_path/'revision', apply=True)
        assert result['published']==again['published']
        assert source.read_bytes()==before and wal.read_bytes()==before_wal
    read=read_sqlite(result['published'])
    assert read.metric_status.eq('valid').all()
    assert read.attrs['metadata']['camera_anchor_keyframes']['resolved_motion']['frame_count']==4
    assert read.attrs['metadata']['geometry_revision']['previous']['camera_anchor_keyframes']==camera
    with closing(sqlite3.connect(result['published'])) as new:
        np.testing.assert_allclose([x[0] for x in new.execute('SELECT x FROM reviewed_detections ORDER BY frame')],
                                   [15.,26.,35.,45.])


def test_batch_cli_reuses_its_receipt_when_inputs_match(tmp_path):
    source = tmp_path / 'complete.sqlite'
    rows = pd.DataFrame(dict(frame=[1, 2], track_id=1, x=25., y=25.))
    with ResultStore(source) as store:
        store.save(rows, metadata_values=dict(info_video=dict(width=80, height=80, fps=25., total_frames=2),
                                               scale_calibration=10.))
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps([dict(source=str(source))]), encoding='utf-8')
    output = tmp_path / 'revisions'
    argv = ['--manifest', str(manifest), '--out', str(output), '--apply']
    # Geometry can be saved, but an unverified nominal FPS is not analysis-ready.
    assert main(argv) == 1
    files = {path.name: path.read_bytes() for path in output.iterdir()}
    assert main(argv) == 1
    assert {path.name: path.read_bytes() for path in output.iterdir()} == files


def test_batch_cli_reports_incomplete_publication_even_without_corrupt_inputs(tmp_path):
    source = tmp_path / 'conditional.sqlite'
    rows = pd.DataFrame(dict(frame=[1, 2], track_id=1, x=25., y=25.))
    with ResultStore(source) as store:
        store.save(rows, metadata_values=dict(info_video=dict(width=80, height=80, fps=25., total_frames=2),
            scale_calibration=dict(type='uniform', mean=10., lines=[
                dict(id='L1', points=[[10., 10.], [40., 10.]], segments_cm=[3.], reference_frame=1),
                dict(id='L2', points=[[10., 10.], [10., 40.]], segments_cm=[3.], reference_frame=1),
                dict(id='L3', points=[[10., 10.], [34., 42.]], segments_cm=[4.], reference_frame=1)])))
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps([dict(source=str(source), target_model='affine')]), encoding='utf-8')
    output = tmp_path / 'revisions'
    argv = ['--manifest', str(manifest), '--out', str(output), '--apply']
    assert main(argv) == 1
    evidence = json.loads((output / 'written-revisions.json').read_text(encoding='utf-8'))
    assert evidence['summary'] == {'needs_review': 1}
    assert not list(output.glob('*.sqlite'))


def test_writer_blocks_wrong_source_revision_and_bad_explicit_scale(tmp_path):
    source = tmp_path/'project.sqlite'
    rows = pd.DataFrame(dict(frame=[1,2],track_id=[1,1],x=[30.,40.],y=[30.,40.]))
    with ResultStore(source) as store:
        store.save(rows,metadata_values=dict(info_video=dict(total_frames=2,width=80,height=80,fps=25.),
            scale_calibration=dict(type='homography',mean=10.,matrix_px_to_cm=[[0,0,0]]*3)))
    destination=tmp_path/'revisions'
    wrong=write_migration_copy(dict(source=str(source), source_sha256='wrong'),destination,apply=True)
    assert wrong['classification']=='blocked' and not wrong.get('published')
    bad=write_migration_copy(dict(source=str(source), scale_px_per_cm=10.),destination,apply=True)
    assert bad['classification']=='blocked' and not bad.get('published')
    assert not list(destination.glob('*.sqlite'))


def test_plan_for_explicit_target_uses_same_evidence_and_never_falls_back(tmp_path):
    source=tmp_path/'plane.sqlite'
    ticks=[dict(id='L1',points=[[10,10],[30,10]],segments_cm=[2.],reference_frame=1),
           dict(id='L2',points=[[10,10],[10,30]],segments_cm=[2.],reference_frame=1)]
    rows=pd.DataFrame(dict(frame=[1,2],track_id=[1,1],x=[40.,55.],y=[40.,50.]))
    with ResultStore(source) as store:
        store.save(rows,metadata_values=dict(info_video=dict(total_frames=2,width=80,height=80,fps=25.),
            scale_calibration=dict(type='uniform',mean=10.,range=[10.,10.],lines=ticks)))
    result=write_migration_copy(dict(source=str(source),target_model='homography'),tmp_path/'revisions',apply=True)
    assert result['classification'] in ('needs_review','blocked')
    assert not result.get('published')
    assert result['target_model']=='homography'
    assert result['candidate_scale'] is None


def test_camera_freeze_and_explicit_scale_approval_can_share_one_revision(tmp_path):
    source=tmp_path/'conditional.sqlite'
    rows=pd.DataFrame(dict(frame=[1,2],track_id=[1,1],x=[30.,40.],y=[30.,40.]))
    bars=[dict(id=f'L{i}',points=[[10,10],end],lengths_cm=[dict(segment=0,cm=cm)],reference_frame=1)
          for i,(end,cm) in enumerate([([50,10],4.),([10,50],4.),([40,50],5.)],1)]
    with ResultStore(source) as store:
        store.save(rows,metadata_values=dict(info_video=dict(total_frames=2,width=80,height=80,fps=25.),
            camera_anchor_keyframes=dict(enabled=True,model='translation',anchor_count=1,
                                         keyframes={'1':[[0,0]],'2':[[2,0]]}),
            scale_calibration=dict(type='uniform',mean=10.,range=[10.,10.],lines=bars)))
    project=dict(source=str(source),target_model='affine')
    dest=tmp_path/'copies'
    pending=write_migration_copy(project,dest,apply=True)
    assert pending['classification']=='needs_review' and not pending.get('published')
    assert 'save_final_camera_solution_once' in pending['reasons']
    wrong=write_migration_copy(dict(project,approval_id='stale'),dest,apply=True)
    assert not wrong.get('published')
    applied=write_migration_copy(dict(project,approval_id=pending['approval_id']),dest,apply=True)
    assert applied['published'] and applied['explicitly_approved']
    saved=read_sqlite(applied['published']).attrs['metadata']
    assert saved['scale_calibration']['type']=='affine'
    assert saved['geometry_revision']['previous']['scale_calibration']['type']=='uniform'
