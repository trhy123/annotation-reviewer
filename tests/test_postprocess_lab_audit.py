import unittest

from inference.postprocess_lab_audit import choose_clips


class ClipSelectionTests(unittest.TestCase):
    def records(self):
        return [dict(video=f'video-{i}', raw_cache=f'raw-{i}', csv=f'csv-{i}',
                     session=f'session-{i//2}', condition=('A', 'B')[i % 2],
                     fps=(25, 50)[i % 2], density=i+1, last_frame=3000,
                     config={'preset': 'Legacy'},
                     events=[{'kind': 'long_gap_identity', 'frame': 2999}])
                for i in range(48)]

    def test_seeded_balanced_session_disjoint_and_bounded(self):
        records = self.records()
        clips = choose_clips(records)
        self.assertEqual(clips, choose_clips(records))
        self.assertEqual(len(clips), 24)
        self.assertEqual(len({c['video'] for c in clips}), 24)
        tune = [c for c in clips if c['split'] == 'tune']
        holdout = [c for c in clips if c['split'] == 'holdout']
        self.assertEqual((len(tune), len(holdout)), (12, 12))
        self.assertFalse({c['session'] for c in tune} & {c['session'] for c in holdout})
        for clip in clips:
            self.assertGreaterEqual(clip['start'], 1)
            self.assertLessEqual(clip['end'], 3000)
            self.assertEqual(clip['end']-clip['start']+1, 10*clip['fps'])
            self.assertEqual(clip['review_state'], 'unreviewed')
        self.assertEqual({c['selection'] for c in clips}, {'anomaly', 'seeded_normal'})

    def test_invalid_or_too_short_cache_not_selected(self):
        records = self.records()
        records[0]['error'] = 'identity mismatch'
        records[1]['last_frame'] = 2
        clips = choose_clips(records)
        self.assertNotIn('video-0', {c['video'] for c in clips})
        self.assertNotIn('video-1', {c['video'] for c in clips})
        self.assertEqual(choose_clips([]), [])


if __name__ == '__main__':
    unittest.main()
