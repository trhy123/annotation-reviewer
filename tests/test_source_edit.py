from pathlib import Path
import shutil
import tempfile
from concurrent.futures import CancelledError
import unittest

import cv2
import numpy as np
import pandas as pd

from core.annotation_store import ResultStore, load_annotations
from core.inference_roi import Region, input_mask
from core.roi_motion import follow, shape_at
from media.analysis_clock import experiment_seconds, resolve_analysis_timeline, source_video_fingerprint
from media.source_edit import align_annotations, edit_source, match_picture


class SourceEdits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder/'source.avi'
        writer = cv2.VideoWriter(str(self.path),cv2.VideoWriter_fourcc(*'MJPG'),10,(160,120))
        image = np.random.default_rng(14).integers(0,255,(120,160,3),dtype=np.uint8)
        for i in range(20):
            writer.write(np.roll(image,i,axis=1))
        writer.release()

    def test_align_only_creates_target_database(self):
        target = self.folder/'target.avi'
        shutil.copyfile(self.path,target)
        db = self.folder/'source.sqlite'
        meta = dict(info_video=dict(video_path=str(self.path),fps=10),
                    geometry_timeline=dict(video_sample_sha256=source_video_fingerprint(self.path)))
        with ResultStore(db,exclusive=True,finalize=True) as store:
            store.save(pd.DataFrame(dict(frame=[1,2,20],track_id=7,x=30,y=40,w=10,h=10)),
                       metadata_values=meta)
        before = {p:p.read_bytes() for p in self.folder.iterdir()}
        out = self.folder/'annotations.sqlite'
        align_annotations(self.path,target,db,out,4,cancel=lambda:False)
        rows,metadata = load_annotations(out)
        self.assertEqual(rows.frame.tolist(),[5,6])
        self.assertEqual(metadata['source_edit']['frame_offset'],4)
        self.assertEqual(metadata['info_video']['video_path'],str(target.resolve()))
        self.assertEqual(set(self.folder.iterdir()),set(before)|{out})
        for path,content in before.items():
            self.assertEqual(path.read_bytes(),content)
        with self.assertRaises(ValueError):
            align_annotations(self.path,target,db,out,4)
        with self.assertRaises(CancelledError):
            align_annotations(self.path,target,db,self.folder/'stop.sqlite',-3,cancel=lambda:True)
        self.assertFalse((self.folder/'stop.sqlite').exists())

    def test_transfer_interrupt_and_save_failure_leave_sources_unchanged(self):
        from threading import Event
        from unittest.mock import patch
        db = self.folder/'source.sqlite'
        with ResultStore(db,exclusive=True,finalize=True) as store:
            store.save(pd.DataFrame(dict(frame=range(1,21),track_id=7,x=30,y=40,w=10,h=10)),
                       metadata_values=dict(info_video=dict(video_path=str(self.path),fps=10)))
        before = {p:p.read_bytes() for p in self.folder.iterdir()}
        stop = Event()
        def load_and_stop(*args,**kwargs):
            data = load_annotations(*args,**kwargs)
            stop.set()
            return data
        with patch('core.source_edit.load_annotations',side_effect=load_and_stop):
            with self.assertRaises(CancelledError):
                align_annotations(self.path,self.path,db,self.folder/'stop.sqlite',0,cancel=stop.is_set)
        with patch.object(ResultStore,'save',side_effect=OSError(28,'No space left on device')):
            with self.assertRaises(OSError):
                edit_source(self.path,self.folder/'fail.mp4',1,4,annotation=db)
        self.assertEqual({p:p.read_bytes() for p in self.folder.iterdir()},before)

    def test_variable_length_segment_replacement_does_not_guess_annotations(self):
        db = self.folder/'source.sqlite'
        with ResultStore(db,exclusive=True,finalize=True) as store:
            store.save(pd.DataFrame(dict(frame=range(1,21),track_id=1,x=30,y=40,w=10,h=10)),
                       metadata_values=dict(info_video=dict(video_path=str(self.path),fps=10),
                                            scale_calibration=dict(lines=[dict(placement_frame=7)])))
        for n in (2,9):
            movie = self.folder/f'replace{n}.mp4'
            result = edit_source(self.path,movie,6,10,operation='replace',replacement=self.path,
                                 replacement_range=(1,n),annotation=db)
            self.assertEqual(result['old_frames'],[*range(1,6),*([None]*n),*range(11,21)])
            rows,meta = load_annotations(movie.with_suffix('.sqlite'))
            self.assertEqual(rows.frame.tolist(),[*range(1,6),*range(6+n,16+n)])
            self.assertIsNone(meta['scale_calibration']['lines'][0]['placement_frame'])
            self.assertTrue(any('placement_frame' in w for w in result['warnings']))

    def test_cancel_search_and_render(self):
        seen = []
        with self.assertRaises(CancelledError):
            match_picture(self.path,5,self.path,1,20,cancel=lambda:bool(seen),
                          progress=lambda i,n: seen.append((i,n)))
        self.assertEqual(seen[0],(0,20))
        with self.assertRaises(CancelledError):
            edit_source(self.path,self.folder/'none.mp4',2,4,cancel=lambda:True)
        self.assertEqual(list(self.folder.iterdir()),[self.path])

    def test_roi_export_and_palette(self):
        from rendering.reviewer_render import export_roi_overlay
        from rendering.overlay_data_store import deterministic_track_rgb
        config = {'video':dict(width=160,height=120),'version':1,'schema':'annotation-reviewer.roi',
                  'shapes':[dict(type='circle',op='include',center=[80,60],radius=35)]}
        src = np.full((120,160,3),200,np.uint8)
        self.assertIsNone(export_roi_overlay(None))
        for shade,mask,expected in [(False,False,200),(True,False,128),(True,True,0)]:
            dst = export_roi_overlay(dict(config=config,shade=shade,mask=mask,opacity=50))(1,src)
            self.assertLessEqual(abs(int(dst[0,0,0])-expected),1)
            self.assertTrue(np.all(dst[60,80]==200))
            self.assertTrue(np.any(dst!=src))
        first = list(map(deterministic_track_rgb,range(1,6)))
        self.assertEqual(first,[(255,240,0),(41,226,74),(64,194,255),(255,72,78),(255,144,20)])
        for i,color in enumerate(first):
            self.assertTrue(all(np.linalg.norm(np.subtract(color,other))>=90 for other in first[:i]))
        self.assertEqual(len(set(map(deterministic_track_rgb,range(1,101)))),100)

    def test_motion_sampling_and_total_limit(self):
        from core.roi_motion import sample_frames
        self.assertEqual(sample_frames(3),[1,2,3])
        self.assertEqual(sample_frames(101),[1,26,51,76,101])
        self.assertEqual(sample_frames(7,[0,1,2,4,6,7,8]),[1,3,4,5,7])
        from unittest.mock import patch
        with patch('core.roi_motion._motion', return_value=(np.zeros(2),0.,1.)) as measure:
            static = dict(type='circle',op='include',center=[60,60],radius=41)
            follow(self.path,[static])
            self.assertEqual(measure.call_count,4)
            self.assertEqual([k[0] for k in static['motion']],sample_frames(20))
        shapes = [dict(type='circle',op='include',center=[x,50],radius=15) for x in (40,100)]
        region = Region(dict(schema='annotation-reviewer.roi',version=1,shapes=shapes,
                       video=dict(width=160,height=120),apply=dict(max_total=2)),160,120)
        det = [dict(box=[x,50,10,10],det_index=i) for i,x in enumerate((40,44,100))]
        self.assertEqual(region.limit(det,{}),[det[0],det[2]])
        region.total = 3
        self.assertEqual(region.limit(det,{}),det)

    def test_multiple_positive_and_negative_selections(self):
        from media.source_edit import time_plan, area_plan
        spans = [('keep',8,18),('keep',1,9),('remove',4,6),('remove',11,12)]
        self.assertEqual(time_plan(20,spans),[(1,3),(7,10),(13,18)])
        self.assertEqual(time_plan(20,[('remove',1,7)]),[(8,20)])
        areas = [('keep',10,10,80,100),('keep',70,30,70,80),('exclude',20,25,25,30),
                 ('exclude',80,30,25,15)]
        crop,visible,hidden = area_plan((160,120),areas)
        self.assertEqual(crop,(10,10,130,100))
        self.assertEqual(area_plan((160,120),areas[2:])[0],None)
        edge = [('exclude',0,0,30,60),('exclude',0,60,30,60),('exclude',0,0,160,10)]
        self.assertEqual(area_plan((160,120),edge),((30,10,130,110),[(30,10,130,110)],[]))
        mask = np.zeros((120,160),np.int32)
        for rects,val in ((visible,1),(hidden,2)):
            for x,y,w,h in rects:
                mask[y:y+h,x:x+w]+=val
        self.assertTrue(np.isin(mask[10:110,10:140],[1,2]).all())
        self.assertEqual((mask[40,30],mask[20,130],mask[45,110],mask[31,95]),(2,2,1,2))
        with self.assertRaises(ValueError):
            time_plan(20,[('remove',1,20)])
        with self.assertRaises(ValueError):
            area_plan((160,120),[('exclude',0,0,160,120)])

    def test_motion_and_mask(self):
        shape = dict(type='circle',op='include',center=[60,60],radius=41)
        follow(self.path,[shape],1.)
        self.assertGreater(len(shape['motion']),3)
        self.assertAlmostEqual(shape_at(shape,8)['center'][0],67,delta=1)
        cfg = dict(schema='annotation-reviewer.roi',version=1,enabled=True,shapes=[shape],
                   video=dict(width=160,height=120),apply=dict(input='mask',mask=dict(fill='gray',feather=5)))
        region = Region(cfg,160,120)
        for f in (1,8,18):
            for x in (20,55,110):
                self.assertEqual(region.moving_group(f,(x,60),None),region.at(f).group((x,60)))
        self.assertTrue(region.at(1).group((20,60)))
        self.assertFalse(region.at(18).group((20,60)))
        pic = np.full((120,160,3),240,np.uint8)
        result = region.masked(pic)
        self.assertEqual(result[0,0,0],114)
        self.assertEqual(result[60,60,0],240)
        self.assertTrue(114<result[60,103,0]<240)
        cached = input_mask(cfg)
        cfg['apply']['mask'] = dict(fill='mean')
        self.assertNotEqual(cached,input_mask(cfg))
        self.assertTrue((Region(cfg,160,120).masked(pic)==240).all())
        for keys in (shape['motion'][::-1], [[1,0,0,0,0,0]], [[1,0,0]]):
            with self.assertRaises(ValueError):
                Region(dict(cfg, shapes=[dict(shape, motion=keys)]), 160, 120)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'requires FFmpeg')
    def test_edit_keeps_alignment(self):
        db = self.path.with_suffix('.sqlite')
        meta = dict(info_video=dict(video_path=str(self.path),fps=10),
                    geometry_timeline=dict(video_sample_sha256=source_video_fingerprint(self.path)),
                    info_events=[dict(start=2,end=18,type='wait',ids=[1])],
                    manual_binding_ignored_ranges={'honeybee':[[2,7],[17,18]],'hidden':[[9,10]]},
                    manual_binding_manual_only_ranges={'hornet':[[4,16]]},
                    camera_anchor_keyframes=dict(keyframes={'1':[[0,0]],'20':[[19,19]]}),
                    scale_calibration=dict(lines=[dict(placement_frame=18)]),
                    info_points=dict(markers=dict(startled=18),marker_types=[
                        dict(key=k,kind='frame') for k in ('startled','analysis_start_frame','analysis_end_frame')]),
                    analysis_start_frame=2,analysis_end_frame=18)
        with ResultStore(db,exclusive=True,finalize=True) as store:
            store.save(pd.DataFrame(dict(frame=range(1,21),track_id=1,x=30,y=40,w=10,h=10,pose_json='{}')),
                       metadata_values=meta)
        dst = self.folder/'new.mp4'
        before = db.read_bytes()
        edit_source(self.path,dst,6,15,operation='remove',annotation=db)
        rows,m = load_annotations(dst.with_suffix('.sqlite'))
        self.assertEqual(db.read_bytes(),before)
        self.assertEqual(rows.frame.tolist(),list(range(1,11)))
        self.assertEqual([(e['start'],e['end']) for e in m['info_events']],[(2,5),(6,8)])
        self.assertEqual(m['manual_binding_ignored_ranges'],{'honeybee':[[2,5],[7,8]]})
        self.assertEqual(m['manual_binding_manual_only_ranges'],{'hornet':[[4,5],[6,6]]})
        self.assertEqual(m['info_points']['markers']['startled'],8)
        self.assertEqual(m['info_points']['markers']['analysis_start_frame_2'],6)
        self.assertEqual(m['camera_anchor_keyframes']['keyframes']['6'],[[15,15]])
        self.assertEqual(m['scale_calibration']['lines'][0]['placement_frame'],8)
        self.assertTrue(rows.loc[rows.frame==6,'repair_no_link_before'].iloc[0])
        play,real = experiment_seconds(resolve_analysis_timeline(m),[5,6])
        np.testing.assert_allclose(play,[.4,.5],atol=.001)
        np.testing.assert_allclose(real,[.4,1.5])
        with self.assertRaises(FileExistsError):
            edit_source(self.path,dst,1,4)
        replace = self.folder/'other.mp4'
        edit_source(self.path,replace,2,19,operation='replace',replacement=self.path,
                    replacement_range=(2,6),annotation=db)
        rows,m = load_annotations(replace.with_suffix('.sqlite'))
        self.assertEqual(rows.frame.tolist(),[1,7])
        self.assertFalse(resolve_analysis_timeline(m)['experiment_available'])
        mixed = self.folder/'mixed.mp4'
        plan = edit_source(self.path,mixed,1,20,annotation=db,
            intervals=[('keep',1,9),('keep',12,19),('remove',4,6),('remove',8,9)],
            areas=[('keep',10,10,80,100),('keep',70,30,70,80),('exclude',20,25,25,30)])
        self.assertEqual(plan['old_frames'],[1,2,3,7,*range(12,20)])
        self.assertEqual(plan['size'],[130,100])
        masked,_ = load_annotations(mixed.with_suffix('.sqlite'))
        self.assertTrue(masked.empty)
        cap=cv2.VideoCapture(str(mixed))
        ok,image=cap.read()
        cap.release()
        self.assertTrue(ok)
        self.assertLess(image[24:33,16:25].mean(),8)
        self.assertGreater(image[68:79,97:110].mean(),60)
        partial=self.folder/'partial.mp4'
        edit_source(self.path,partial,1,3,annotation=db,areas=[('exclude',30,5,100,90)])
        rows,_ = load_annotations(partial.with_suffix('.sqlite'))
        self.assertEqual(rows.x.tolist(),[30]*3)
        copied = self.folder/'copy.avi'
        edit_source(self.path,copied,6,15,copy=True)
        self.assertEqual(match_picture(self.path,8,copied,1,10)['frame'],3)
        cropped = self.folder/'crop.mp4'
        edit_source(self.path,cropped,1,20,annotation=db,crop=(6,10,120,90))
        crop_rows,meta = load_annotations(cropped.with_suffix('.sqlite'))
        self.assertEqual((crop_rows.iloc[0].x,crop_rows.iloc[0].y),(24,30))
        self.assertEqual(meta['camera_anchor_keyframes']['keyframes']['20'],[[13,9]])
        for op in ('remove','keep'):
            target = self.folder/(op+'.mp4')
            data = edit_source(self.path,target,6,15,operation=op,annotation=db,crop=(30,5,100,100))
            self.assertEqual(data['operation'],op)
            clipped,_ = load_annotations(target.with_suffix('.sqlite'))
            self.assertEqual(len(clipped),10)
            self.assertTrue((clipped.x==0).all())
            self.assertTrue((clipped.w==10).all())
        with self.assertRaises(ValueError):
            edit_source(self.path,self.folder/'bad.mp4',1,20,crop=(80,90,130,65))
