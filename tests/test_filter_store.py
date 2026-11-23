from pathlib import Path
import tempfile
import unittest
import pandas as pd
from core.annotation_store import ResultStore,load_annotations
from core.reviewer_core import EditCommand,V5AnnotationSession


class FilterStoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/'result.sqlite'
        rows = [dict(_review_uid=f'{tid}:{frame}:{duplicate}',frame=frame,track_id=tid,x=20,y=30,w=9,h=9,
            source='detected',confidence=95,detected=1,bee_count=2,hornet_count=0,
            is_first_frame=int(frame==1),is_last_frame=int(frame==3),**{'class':'bee'})
            for tid in (1,2) for frame in (1,2,3) for duplicate in ([0,1] if (tid,frame)==(1,2) else [0])]
        with ResultStore(self.path) as store:
            store.save(pd.DataFrame(rows))
        self.session = V5AnnotationSession()
        self.session.load_annotation(self.path)

    def command(self,op):
        return EditCommand(op,dict(target_uids=['1:2:0','2:3:0'],ranges=[(1,3)],
            filter_query=dict(rows=dict(conditions=[])),**({'class':'hornet'} if op=='class' else {})))

    def test_uid_scope_incremental_and_full_replay_agree(self):
        for op in ('delete','class'):
            with self.subTest(op=op):
                session = V5AnnotationSession()
                session.load_annotation(self.path)
                command = self.command(op)
                self.assertEqual(set(session.working_df.loc[session.affected_index(command),'_review_uid']),{'1:2:0','2:3:0'})
                session.add_command(command)
                self.assertTrue(session.last_incremental)
                before = session.working_df.set_index('_review_uid')[['track_id','frame','class','x','y']].sort_index()
                session.rebuild()
                after = session.working_df.set_index('_review_uid')[before.columns].sort_index()
                pd.testing.assert_frame_equal(before,after,check_dtype=False)

    def test_sparse_class_save_and_sqlite_command_archive(self):
        self.session.add_command(self.command('class'))
        snapshot,_ = self.session.prepare_save(self.path)
        self.assertEqual(snapshot.save_mode,'delta')
        self.session.save_edited_as(self.path)
        result,_ = load_annotations(self.path)
        self.assertEqual(set(result.loc[result['class'].eq('hornet'),'_review_uid']),{'1:2:0','2:3:0'})
        self.assertEqual(result.loc[result._review_uid.eq('1:2:1'),'class'].iloc[0],'bee')
        with ResultStore(self.path) as store:
            records = store.db.execute('SELECT COUNT(*) FROM history_commands').fetchone()[0]
        self.assertEqual(records,1)

    def test_exact_delete_undo_redo_then_save_preserves_other_rows(self):
        session = self.session
        session.add_command(self.command('delete'))
        self.assertEqual(len(session.working_df),5)
        session.undo()
        self.assertEqual(len(session.working_df),7)
        session.redo()
        session.save_edited_as(self.path)
        result,_ = load_annotations(self.path)
        self.assertEqual(len(result),5)
        self.assertIn('1:2:1',set(result['_review_uid']))

    def test_uid_intersection_still_honors_frame_and_optional_id(self):
        command = self.command('class')
        command.params.update(ranges=[(2,2)],track_id=1)
        self.assertEqual(self.session.working_df.loc[self.session.affected_index(command),'_review_uid'].tolist(),['1:2:0'])
        self.session.add_command(command)
        self.assertEqual(set(self.session.working_df.loc[self.session.working_df['class'].eq('hornet'),'_review_uid']),{'1:2:0'})


if __name__ == '__main__':
    unittest.main()
