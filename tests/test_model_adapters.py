"""Small, local fixtures for exported models, SLEAP decoding and imported poses."""
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from core.pose import decode, names_for
from inference.model_adapters import load_model
from inference.model_info import model_identity
from inference.sleap_bridge import pack_model, payload


class ModelAdapterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_static_export_pads_last_batch_and_keeps_original_shape_metadata(self):
        info = dict(task='pose', names={'0': 'bee'}, imgsz=[96, 64], batch=4, kpt_shape=[3, 3])
        path = self.root/'model.engine'
        path.write_bytes(b'bad header')
        with self.assertRaisesRegex(ValueError, 'metadata header'):
            load_model(path, None)
        header = json.dumps(info).encode()
        path.write_bytes(len(header).to_bytes(4, 'little') + header)
        yolo = Mock()
        model = load_model(path, yolo)
        self.assertEqual(names_for(model), {'0': ['0', '1', '2']})
        with self.assertRaisesRegex(ValueError, 'NVIDIA GPU'):
            list(model.predict([np.zeros((12, 12, 3))]))
        with patch.dict('sys.modules', tensorrt=Mock()):
            yolo.return_value.predict.return_value = [1, 2, 3, 3]
            self.assertEqual(list(model.predict([1, 2, 3], device='cuda:0')), [1, 2, 3])
        args, kwargs = yolo.return_value.predict.call_args
        self.assertEqual(args[0], [1, 2, 3, 3])
        self.assertEqual(kwargs['imgsz'], [96, 64])

    def test_occluded_missing_and_wholly_missing_instance_have_distinct_states(self):
        item = dict(names=['tip', 'base'], edges=[['base', 'tip']], score=.8, centroid=[7, 3],
                    points=[[2, 3, .9], [np.nan, np.nan, .1]], visible=[False, False])
        data = payload([item, dict(item, points=np.full((2, 3), np.nan))])
        nodes = decode(data['pose_json'][0])['nodes']
        self.assertEqual(nodes['tip']['state'], 'occluded')
        self.assertEqual(nodes['tip']['x'], 2)
        self.assertEqual(nodes['base']['state'], 'missing')
        self.assertEqual(data['xywh'][1].tolist(), [7, 3, 8, 8])

    @unittest.skipUnless(find_spec('h5py'), 'SLP reader requires h5py')
    def test_slp_sparse_frames_and_original_model_links(self):
        import h5py
        from inference.pose_import import labels
        source = self.root/'result.slp'
        with h5py.File(source, 'w') as f:
            meta = f.create_group('metadata')
            meta.attrs['format_id'] = 1.2
            meta.attrs['json'] = json.dumps(dict(videos=[{}], nodes=[dict(name='a'), dict(name='b')],
                skeletons=[dict(nodes=[dict(id=0), dict(id=1)], links=[
                    dict(source=0, target=1, edge_insert_idx=0), dict(source=1, target=0)])]))
            f['tracks_json'] = [b'[1,"track42"]']
            f['frames'] = np.array([(18, 0, 1)], dtype=[(k, 'i4') for k in
                ('frame_idx', 'instance_id_start', 'instance_id_end')])
            f['instances'] = np.array([(0, 0, 0, 2, 0)], dtype=[(k, 'i4') for k in
                ('instance_type', 'skeleton', 'point_id_start', 'point_id_end', 'track')])
            f['points'] = np.array([(8., 7., True), (4., 7., False)],
                                   dtype=[('x', 'f4'), ('y', 'f4'), ('visible', '?')])
        named = {}
        (frame, rows), = labels(source, pose_names=named)
        self.assertEqual(named, {'0': ['a', 'b']})
        self.assertEqual(frame, 19)
        pose = decode(rows[0][2])
        self.assertEqual(pose['track'], 'track42')
        self.assertEqual(pose['nodes']['b']['state'], 'occluded')
        self.assertEqual(pose['edges'], [['a', 'b']])

    @unittest.skipUnless(find_spec('torchvision'), 'R-CNN worker requires torchvision')
    def test_custom_rcnn_without_names_has_numbered_points(self):
        import torch
        state = {'module.roi_heads.box_predictor.cls_score.weight': torch.zeros((2, 2)),
                 'module.roi_heads.keypoint_predictor.kps_score_lowres.bias': torch.zeros(4)}
        path = self.root/'custom.pth'
        torch.save({'state_dict': state}, path)
        with patch('torchvision.models.detection.keypointrcnn_resnet50_fpn') as build:
            model = load_model(path, None)
            self.assertEqual(names_for(model), {'1': ['0', '1', '2', '3']})
            self.assertEqual(build.call_args.kwargs['num_keypoints'], 4)
            build.return_value.load_state_dict.assert_called_once()
        torch.save({'state_dict': {}}, path)
        with self.assertRaisesRegex(ValueError, 'Faster R-CNN'):
            load_model(path, None)

    def stage(self, kind):
        import torch
        directory = self.root/kind
        directory.mkdir()
        data = dict(skeletons=[dict(nodes=[dict(name='tip')])],
                    preprocessing=dict(max_height=16, max_width=16, crop_size=8, scale=1.))
        model = dict(backbone_config=dict(unet=dict(max_stride=2, up_interpolate=True)),
                     head_configs={kind: dict(confmaps=dict(output_stride=1))})
        (directory/'training_config.yaml').write_text(json.dumps(dict(data_config=data, model_config=model)))
        weights = {}
        for name, channels in [('backbone.encoders.0.encoder_stack.0.blocks.0', 3),
                               ('backbone.decoders.0.decoder_stack.0.blocks.0', 2),
                               ('head_layers.0.ConfmapsHead', 1)]:
            weight = torch.zeros((1, channels, 1, 1))
            weight[0, 0] = 1
            weights['model.'+name+'.weight'] = weight
            weights['model.'+name+'.bias'] = torch.zeros(1)
        path = directory/'best.ckpt'
        torch.save({'state_dict': weights, 'optimizer_states': [1234]}, path)
        return path

    @unittest.skipUnless(find_spec('torchvision') and find_spec('yaml'), 'SLEAP worker dependencies')
    def test_sleap_folder_prefers_best_and_rejects_mismatched_skeletons(self):
        from inference.sleap_bridge import selected_checkpoints
        centered = self.stage('centered_instance')
        centroid = self.stage('centroid')
        centered.with_name('last.ckpt').touch()
        self.assertEqual(selected_checkpoints([self.root]), [centroid, centered])
        config = centered.with_name('training_config.yaml')
        config.write_text(config.read_text().replace('"tip"', '"unrelated"'))
        with self.assertRaisesRegex(ValueError, 'skeleton'):
            selected_checkpoints([centered, centroid])

    @unittest.skipUnless(find_spec('torchvision') and find_spec('yaml'), 'SLEAP worker dependencies')
    def test_unet_single_pair_and_portable_package(self):
        import torch
        image = np.zeros((16, 16, 3), np.uint8)
        image[5, 6, 2] = 255
        one = load_model(self.stage('single_instance'), None)
        detected, blank = one.predict([image, image * 0])
        self.assertEqual(len(blank.boxes), 0)
        np.testing.assert_allclose(detected.boxes.xywh.numpy()[0, :2], [6, 5])
        centered = self.stage('centered_instance')
        with self.assertRaisesRegex(ValueError, 'matching centroid'):
            load_model(centered, None)
        centroid = self.stage('centroid')
        from inference.sleap_bridge import selected_checkpoints
        for paths in ([centered, centroid], [centroid.with_name('training_config.yaml')]):
            self.assertEqual(selected_checkpoints(paths), [centroid, centered])
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            selected_checkpoints([centroid, centroid])
        key = model_identity(centered)['pose_model_id']
        self.assertEqual(model_identity(centroid)['pose_model_id'], key)
        package = self.root/'bee.arpose'
        pack_model(centroid, package)
        with self.assertRaises(FileExistsError):
            pack_model(centered, package)
        stages = torch.load(package, weights_only=True)['stages']
        self.assertTrue(all('optimizer_states' not in stage for stage in stages))
        direct = load_model(centered, None).predict(image)[0]
        config = centered.with_name('training_config.yaml')
        config.write_text(config.read_text() + '\n')
        self.assertNotEqual(model_identity(centroid)['pose_model_id'], key)
        centered.unlink()
        self.assertEqual(names_for(load_model(centroid, None)), {'0': ['centroid']})
        packed = load_model(package, None).predict(image)[0]
        self.assertEqual(len(packed.boxes), 1)
        self.assertEqual(packed.pose_json, direct.pose_json)
        self.assertEqual(decode(packed.pose_json[0])['centroid'], [6., 5.])

    def test_model_release_and_invalid_roi_cleanup(self):
        from inference.inference_engine import BeeBehaviorAnalyzer
        engine = BeeBehaviorAnalyzer('', {}, load_model=False)
        engine.model = type('NativeModel', (), {'max_batch': 4})()
        engine.inference_roi = dict(enabled=True, video=dict(width=3, height=5))
        with patch('inference.inference_engine.cv2.VideoCapture') as capture:
            with self.assertRaises(ValueError):
                engine.process_video('test.mp4')
            capture.return_value.release.assert_called_once()
        engine.close()
        self.assertIsNone(engine.model)
