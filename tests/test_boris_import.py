import json
import tempfile
import unittest
from pathlib import Path

from core.boris import point_pairs, new_events, matched_events, load_project, media_name, read_events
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

    def test_split_only_state_transitions_and_skip_prior_matches(self):
        from core.boris import split_states
        ref,_ = self.read()
        ref[1]['end'] = ref[1]['start']
        pairs = list(split_states(ref, 'r*n', False, 'on', 'off'))
        self.assertEqual(len(pairs), 2)
        a,b = pairs[0][1]
        self.assertEqual((a['type'],b['type'],a['start'],b['end']), ('on','off',4,4))
        self.assertEqual(new_events([a,b], [a]), [b])
        self.assertEqual(list(split_states(ref,'LED_.*', True, 'on','off')), [])
        self.assertNotIn('boris',a)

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
        self.assertEqual(event_label(events[0],{}),'LED_on')
        self.assertTrue(events[0]['type'].startswith('BORIS'))
        self.assertEqual(self.read(True)[0][1]['start'],3)

    def test_event_only_sqlite(self):
        from core.reviewer_core import V5AnnotationSession
        session=V5AnnotationSession()
        session.working_info_events=matched_events(self.read()[0], {'BORIS · LED_on':'light'}, [])
        self.assertEqual(len(session.working_info_events),1)
        self.assertEqual(session.working_info_events[0]['type'],'light')
        self.assertNotIn('boris',session.working_info_events[0])
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'events.sqlite'
            session.save_edited_as(path)
            other=V5AnnotationSession()
            other.load_annotation(path)
            self.assertTrue(other.working_df.empty)
            self.assertIn('frame',other.working_df.columns)
            self.assertEqual(other.working_info_events,session.working_info_events)

    def test_same_frame_state_and_point_survive_reopen(self):
        refs,_=self.read()
        state=next(e for e in refs if e['boris']['kind'].startswith('State'))
        state['end']=state['start']
        single=dict(type='light', start=state['start'], end=state['end'], note=state['note'])
        mapped=matched_events([state], {state['type']:'light'}, [single])
        self.assertEqual(mapped,[dict(single,event_kind='interval')])
        from core.reviewer_core import V5AnnotationSession
        session=V5AnnotationSession()
        session.working_info_events=[single,*mapped]
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'events.sqlite'
            session.save_edited_as(path)
            other=V5AnnotationSession()
            other.load_annotation(path)
            self.assertEqual(other.working_info_events,session.working_info_events)

    def test_manual_edits_and_equal_records(self):
        mapping={'BORIS · LED_on':'light'}
        before=matched_events(self.read()[0],mapping,[])
        self.obs['events'].insert(1,self.obs['events'][0])
        incoming,_ = self.read()
        self.assertEqual(matched_events(incoming,mapping,before),before)
        self.assertFalse(matched_events(incoming,mapping,before*2))
        self.assertFalse(matched_events(incoming,{},before))

    def test_pair_numbered_points_and_ignore_states(self):
        for code in ('T1-1','T2-1','T1-2','T2-2'):
            self.project['behaviors_conf'][code]=dict(code=code,type='Point event')
        self.obs['events']=[[5+i/10,'A',code,'','note' if i==0 else '',i]
                            for i,code in enumerate(('T1-1','T2-1','T2-2','T1-2'))]
        ref,_=self.read(True)
        for start,end,regex in [(r'T(\d+)-1',r'T(\d+)-2',True),('T*-1','T*-2',False)]:
            pairs,skipped=point_pairs(ref,start,end,regex)
            self.assertFalse(skipped)
            self.assertEqual(sorted((a['start'],b['start']) for a,b in pairs),[(1,4),(2,3)])
        with self.assertRaises(ValueError):
            point_pairs(ref,'T*','T*-1',False)
        with self.assertRaises(ValueError):
            point_pairs(ref,r'T(\d+)-1',r'T\d+-2',True)
        ref[2]['boris']['kind']='State event'
        pairs,skipped=point_pairs(ref,'T*-1','T*-2',False)
        self.assertEqual((len(pairs),len(skipped)),(1,1))
        self.assertEqual(skipped[0]['start'],2)

    def test_ambiguous_unpaired_and_different_subject(self):
        def event(i,k,s='A',m=''):
            return dict(type=k,start=i,end=i,boris=dict(behavior=k,kind='Point event',subject=s,modifier=m))
        events=[event(1,'off'),event(2,'on'),event(3,'on'),event(4,'off'),event(5,'on'),
                event(6,'off','B'),event(7,'off','A','left'),event(8,'off'),event(9,'on')]
        pairs,skipped=point_pairs(events,'on','off',True)
        self.assertEqual(pairs,[(events[4],events[7])])
        self.assertEqual(sorted(r['start'] for r in skipped),[1,2,3,4,6,7,9])
        native=dict(type='light',start=5,end=8)
        self.assertEqual(new_events([native,native],[native]),[native])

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
