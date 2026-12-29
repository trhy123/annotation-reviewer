import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import test_settings_roundtrip
from core.annotation_links import corresponding_videos


class CorrespondingVideoTests(unittest.TestCase):
    def test_generic_container_and_exact_stem_do_not_choose_unrelated_video(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);video=root/'sample.MTS';video.touch();(root/'sample2.MTS').touch()
            for suffix in ('.csv','.sqlite'):
                self.assertEqual(corresponding_videos(root/('sample_detections_123'+suffix)),[video.resolve()])
            self.assertEqual(corresponding_videos(root/'unknown.csv'),[])
            other=root/'sample.mp4';other.touch()
            self.assertEqual(set(corresponding_videos(root/'sample.csv')),{video.resolve(),other.resolve()})

    def test_source_paths_relative_boutlist_sidecar_and_moved_dataset(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);video=root/'original.MTS';video.touch();ann=root/'nested';ann.mkdir();path=ann/'renamed.csv'
            self.assertEqual(corresponding_videos(path,[({'origin_video_file':'original.MTS'},root)]),[video.resolve()])
            path.with_suffix('.metadata.json').write_text(json.dumps({'video':'../original.MTS'}))
            self.assertEqual(corresponding_videos(path),[video.resolve()])
            path.with_suffix('.metadata.json').unlink()
            self.assertEqual(corresponding_videos(path,[({'video_path':'Z:/obsolete/original.MTS'},root)]),[video.resolve()])


class CorrespondingVideoUiTests(unittest.TestCase):
    setUpClass=classmethod(test_settings_roundtrip.SettingsRoundtripTests.setUpClass.__func__)
    window=test_settings_roundtrip.SettingsRoundtripTests.window

    def test_still_image_is_one_frame_and_never_needs_video_indexing(self):
        import cv2
        import numpy as np
        from app.config import video_file_filter
        self.assertIn('*.mxf', video_file_filter())
        self.assertIn('*.png', video_file_filter(images=True))
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            source = Path(folder)/'练习图片.png'
            frame = np.full((60,80,3), 110, dtype=np.uint8)
            cv2.imencode('.png', frame)[1].tofile(source)
            w.load_video(source, auto_open_csv=False, replace_bout=True)
            self.assertFalse(w.video_index_pending())
            self.assertEqual(w.session.total_frames,1)
            self.assertEqual(w.frame_elapsed_seconds(1),0)
            np.testing.assert_array_equal(w.read_video_frame(1),frame)
            self.assertEqual(corresponding_videos(source.with_suffix('.sqlite')), [source.resolve()])
            w.build_indexes_btn.click()
            self.assertTrue(w.video_index_dialog.isVisible())
            w.video_index_dialog.close()
            w.close_current_video()

    def test_switch_is_opt_in_does_not_recurse_and_asks_on_multiple_matches(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            root=Path(folder);video=root/'sample.MTS';video.touch();ann=root/'sample.csv'
            w.default_boutlist_edit.setText('')
            with patch.object(w,'load_video') as load:
                w.auto_open_video_check.setChecked(False);w.auto_open_annotation_video(ann);load.assert_not_called()
                w.auto_open_video_check.setChecked(True);w.auto_open_annotation_video(ann)
                load.assert_called_once_with(video.resolve(),refresh=False,auto_open_csv=False)
                load.reset_mock();w.session.video_path=video;w.auto_open_annotation_video(ann);load.assert_not_called()
                second=root/'sample.mp4';second.touch();w.session.video_path=None
                with patch('ui.operations.file.QInputDialog.getItem',return_value=('',False)) as choose:
                    w.auto_open_annotation_video(ann);choose.assert_called_once();load.assert_not_called()

    def test_loaded_csv_uses_saved_boutlist_mapping_to_find_source(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            root=Path(folder);video=root/'different.MTS';video.touch();ann=root/'renamed.csv'
            ann.write_text('frame,track_id,x,y,w,h,class,confidence,detected\\n'.replace('\\n','\n')+'1,1,10,10,4,4,bee,90,1\n')
            bout=root/'bouts.csv';bout.write_text('Detection,Video\nrenamed.csv,different.MTS\n')
            w.default_boutlist_edit.setText(str(bout));w._boutlist_field_mapping.update(annotation_file='Detection',origin_video_file='Video')
            with patch.object(w,'load_video') as load,patch.object(w,'show_frame'),patch('ui.operations.file.QMessageBox.critical') as error:
                w.load_annotation(ann)
                error.assert_not_called()
                load.assert_called_once_with(video.resolve(),refresh=False,auto_open_csv=False)
