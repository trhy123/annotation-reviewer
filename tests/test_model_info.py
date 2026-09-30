import unittest
from types import SimpleNamespace
from unittest.mock import patch

from detection.model_info import checkpoint_metadata, prediction_options, rounded_imgsz


class ModelInfoTests(unittest.TestCase):
    def network(self, end2end=False):
        head = SimpleNamespace(end2end=end2end)
        return SimpleNamespace(model=[head], end2end=end2end,
                               yaml={'yaml_file': 'yolo26.yaml', 'scale': 's'})

    def test_metadata_uses_architecture_and_training_args_not_renamed_file(self):
        result = checkpoint_metadata({'date': '2026-01-01', 'epoch': -1,
            'train_args': {'model': 'renamed.pt', 'imgsz': 1920},
            'train_results': {'epoch': [1, 2, 3], 'time': [60, 120, 7260]}}, self.network(True))
        self.assertEqual(result['family'], 'YOLO26s')
        self.assertEqual(result['training_imgsz'], 1920)
        self.assertEqual(result['training_time'], '2 h 1 min')
        self.assertIsNone(result['checkpoint_epoch'])
        self.assertEqual(result['logged_epoch'], 3)
        self.assertTrue(result['supports_nms_free'])

    def test_missing_training_time_is_omitted_and_resumed_cumulative_time_is_not_subtracted(self):
        self.assertIsNone(checkpoint_metadata({}, self.network())['training_time'])
        result = checkpoint_metadata({'train_results': {'time': [60, 120, 30, 90]}}, self.network())
        self.assertEqual(result['training_time'], '0 h 3 min')

    def test_round_size_nearest_stride_without_bankers_rounding(self):
        self.assertEqual([rounded_imgsz(x) for x in [1921, 1936, 1919, 31, 8199]], [1920, 1952, 1920, 32, 8192])

    def test_old_and_new_nms_api_mapping(self):
        model = SimpleNamespace(model=self.network(True))
        with patch('ultralytics.cfg.DEFAULT_CFG_DICT', {'end2end': None, 'nms': False}):
            self.assertEqual(prediction_options(model, False)['end2end'], True)
            self.assertEqual(prediction_options(model, True)['end2end'], False)
            self.assertNotIn('end2end', prediction_options(model, None))
        with patch('ultralytics.cfg.DEFAULT_CFG_DICT', {'nms': None}):
            self.assertEqual(prediction_options(model, False)['nms'], False)
        options = prediction_options(model, None, True, True)
        self.assertTrue(all(options[k] for k in ['rect', 'augment', 'agnostic_nms']))

    def test_plain_detector_cannot_silently_disable_nms(self):
        with self.assertRaisesRegex(ValueError, 'native NMS-free'):
            prediction_options(SimpleNamespace(model=self.network(False)), False)
