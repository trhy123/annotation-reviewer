import json
import tempfile
import unittest
from pathlib import Path

from core.boris import additions, load_project, media_name, read_events
from core.type_catalog import event_label
from inference.pose_import import source_format


class BorisTests(unittest.TestCase):
    def setUp(self):
        self.obs = {'type':'MEDIA', 'file':{'1':['old/path/clip.mp4'], '2':[]},
                    'time offset':5, 'events':[
            [5,'A','LED_on','','start',0], [5.1,'A','run','left','a',2],
            [5.2,'A','run','right','',6], [5.3,'A','run','left','b',9],
            [5.4,'A','run','right','',12]]}
        self.project = {'observations':{'clip':self.obs}, 'behaviors_conf':{
            '0':{'code':'LED_on','type':'Point event'}, '1':{'code':'run','type':'State event'}}}

    def read(self, by_frame=False):
        return read_events(self.project,'clip','test.boris',total=30,duration=1,
                           to_frame=lambda s:round(s*30)+1,by_frame=by_frame)

    def test_load_and_pair_by_modifier(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'clip.boris'
            path.write_text(json.dumps(self.project),encoding='utf-8-sig')
            self.assertEqual(source_format(str(path)), 'boris')
            self.assertEqual(load_project(path),self.project)
        self.assertEqual(media_name(self.obs),'clip.mp4')
        events, diff = self.read()
        self.assertEqual(diff,1)
        self.assertEqual([(e['start'],e['end']) for e in events],[(1,1),(4,10),(7,13)])
        self.assertEqual(events[1]['boris']['indices'],[1,3])
        self.assertEqual(events[1]['note'],'A · left · a · b')
        self.assertEqual(event_label(events[0],{}),'BORIS · LED_on')
        self.assertEqual(self.read(True)[0][1]['start'],3)

    def test_event_only_sqlite(self):
        from core.reviewer_core import V5AnnotationSession
        session=V5AnnotationSession()
        session.working_info_events=self.read()[0]
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'events.sqlite'
            session.save_edited_as(path)
            other=V5AnnotationSession()
            other.load_annotation(path)
            self.assertTrue(other.working_df.empty)
            self.assertIn('frame',other.working_df.columns)
            self.assertEqual(other.working_info_events,session.working_info_events)

    def test_manual_edits_and_equal_records(self):
        before,_ = self.read()
        before[0]['start']=8
        self.obs['events'].insert(1,self.obs['events'][0])
        incoming,_ = self.read()
        self.assertEqual(additions(before,incoming),[incoming[1]])
        self.assertFalse(additions(incoming,incoming))

    def test_reject_ambiguous_or_incomplete_mapping(self):
        self.obs['file']['2']=['second.mp4']
        with self.assertRaisesRegex(ValueError,'single-video'):
            self.read()
        self.obs['file']['2']=[]
        self.obs['events'].pop()
        with self.assertRaisesRegex(ValueError,'Unpaired'):
            self.read()
        self.obs['events'][0][0]=1
        with self.assertRaisesRegex(ValueError,'outside'):
            self.read()
