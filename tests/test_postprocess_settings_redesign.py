import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_inference_ui as ui
import test_inference_lifecycle as lifecycle
from inference.inference_config import load_config
from inference.inference_engine import BeeBehaviorAnalyzer
from PySide6.QtWidgets import QApplication, QLabel


class SettingsRedesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.main = ui.InferenceHarness(Path(self.temp.name))
        self.controller = self.main.inference_ui

    def tearDown(self):
        self.controller.close()
        self.main.close()
        self.main.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_sort_bilingual_draft_without_losing_reference_or_cell_widgets(self):
        from app.i18n import install
        from PySide6.QtCore import Qt
        install(self.app, 'en')
        self.addCleanup(install, self.app, 'en')
        dialog = ui.InferenceSettingsDialog(self.controller)
        self.addCleanup(dialog.reject)
        dialog.show()
        self.app.processEvents()
        table = dialog.table
        selectors = list(dialog.editors)
        self.assertEqual(selectors[0], ('modules', 'dual_confidence'))
        self.assertEqual(selectors[1], ('parameters', 'MAIN_DET_CONF_THRESHOLD'))
        key = ('parameters', 'POSE_GAP_MS')
        dialog.editors[key][0].setValue(2)
        dialog.reference_editors[key].setValue(4)
        expected = dialog.effective_config()
        before = [table.item(i, 0).text() for i in range(table.rowCount())]
        header = table.horizontalHeader()
        for column in (0, 1, 2, 3, 4, 0):
            for reverse in (False, True):
                header.sectionDoubleClicked.emit(column)
                self.app.processEvents()
                self.assertEqual(header.sortIndicatorSection(), column)
                self.assertEqual(header.sortIndicatorOrder(), Qt.DescendingOrder if reverse else Qt.AscendingOrder)
                values = []
                for row in range(table.rowCount()):
                    k = table.item(row, 0).key
                    editor, original, current_row = dialog.editors[k]
                    self.assertEqual(current_row, row)
                    self.assertIs(table.cellWidget(row, 2), editor)
                    ref = dialog.reference_editors[k]
                    self.assertIn(table.cellWidget(row, 3), [ref, ref.parentWidget()])
                    if column in (2, 3):
                        field = editor if column == 2 else ref
                        values.append(field.isChecked() if isinstance(original, bool) else field.value())
                    else:
                        values.append(table.item(row, column).text().casefold())
                self.assertEqual(values, sorted(values, reverse=reverse))
                self.assertEqual(dialog.effective_config(), expected)
                self.assertEqual(dialog.scheme[key[0]][key[1]], 4)
        install(self.app, 'zh_CN')
        self.app.processEvents()
        self.assertEqual(table.horizontalHeaderItem(0).text(), '参数')
        row = dialog.editors[key][2]
        self.assertEqual(table.item(row, 1).text(), '姿态')
        self.assertNotIn(table.item(row, 0).text(), before)
        header.sectionDoubleClicked.emit(1)
        install(self.app, 'en')
        self.app.processEvents()
        self.assertEqual(table.horizontalHeaderItem(0).text(), 'Parameter')
        for (_, name), (editor, _, row) in dialog.editors.items():
            self.assertEqual(table.item(row, 0).text(), name.replace('_', ' ').title())
        self.assertEqual(dialog.effective_config(), expected)
        self.assertEqual(dialog.scheme[key[0]][key[1]], 4)

    def test_cross_discards_entire_draft_and_range(self):
        settings = self.main.settings
        before = {key: settings.value(key) for key in settings.allKeys()}
        config = self.controller.effective_config()
        dialog = ui.InferenceSettingsDialog(self.controller)
        dialog.editors['modules', 'position_hold'][0].setChecked(not config['modules']['position_hold'])
        dialog.before_spin.setValue(85)
        dialog.loop_check.setChecked(True)
        self.assertEqual(self.controller.effective_config(), config)
        dialog.show()
        dialog.close()  # QDialog close/X dispatches reject.
        self.assertIsNone(self.controller.draft_config)
        self.assertEqual(self.controller.effective_config(), config)
        self.assertEqual(self.controller.lab.before_seconds, 30)
        self.assertTrue(self.controller.lab.loop)
        before['playback/loop'] = 1
        self.assertEqual({key: settings.value(key) for key in settings.allKeys()}, before)

    def test_arena_option_is_specific_to_the_stacked_circle_preset(self):
        from PySide6.QtCore import Qt
        dialog = ui.InferenceSettingsDialog(self.controller)
        self.addCleanup(dialog.reject)
        key = 'modules', 'pose_two_arenas'
        dual = load_config('Circular bumblebee')
        self.assertEqual(dual['preset'], 'Bumblebee (upper and lower circles)')
        self.assertTrue(dual['modules'][key[1]])
        def hidden():
            return dialog.table.isRowHidden(dialog.editors[key][2])
        for _, name, path, data in dialog.presets:
            if name == dual['preset']:
                self.assertEqual(path.stem, 'Bumblebee_upper_and_lower_circles')
                continue
            self.assertNotIn(key[1], data['modules'])
            self.assertNotIn(key[1], data.get('tips', {}))
            dialog.scheme_combo.setCurrentIndex(dialog.scheme_combo.findData(name))
            dialog.compare_scheme()
            self.assertTrue(hidden())
        dialog.sort_parameters(0, Qt.DescendingOrder)
        self.assertTrue(hidden())
        dialog.scheme_combo.setCurrentIndex(dialog.scheme_combo.findData(dual['preset']))
        dialog.compare_scheme()
        self.assertFalse(hidden())
        dialog.use_scheme()
        self.assertTrue(dialog.effective_config()['modules'][key[1]])
        dialog.scheme_combo.setCurrentIndex(dialog.scheme_combo.findData('Bumblebee (individual tracks)'))
        dialog.compare_scheme()
        self.assertFalse(hidden())
        dialog.use_scheme()
        self.assertTrue(hidden())
        self.assertFalse(dialog.effective_config()['modules'][key[1]])

    def test_scheme_selection_does_not_edit_until_use(self):
        dialog = ui.InferenceSettingsDialog(self.controller)
        before = dialog.effective_config()
        dialog.scheme_combo.setCurrentIndex(1)
        dialog.compare_scheme()
        self.assertEqual(dialog.effective_config(), before)
        self.assertEqual(dialog.table.columnCount(), 5)
        dialog.use_scheme()
        self.assertEqual(dialog.effective_config(), dialog.scheme)
        dialog.use_settings()
        self.assertEqual(self.controller.effective_config(), dialog.scheme)

    def test_two_tabs_and_yolo_persistence(self):
        tabs = self.main.inference_tabs
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], ['Control', 'Model'])
        for key, value in [('conf', .23), ('iou', .67), ('imgsz', 960), ('max_det', 750)]:
            getattr(self.main, 'inference_yolo_' + key).setValue(value)
            self.assertEqual(float(self.main.settings.value('inference/yolo_' + key)), value)

    def test_dual_confidence_controls_apply_cancel_and_thresholds(self):
        old = self.controller.effective_config()
        dialog = ui.InferenceSettingsDialog(self.controller)
        self.assertFalse(self.main.inference_main_conf.isEnabled())
        dialog.editors['modules', 'dual_confidence'][0].setChecked(True)
        self.assertTrue(self.main.inference_main_conf.isEnabled())
        dialog.reject()
        self.assertEqual(self.controller.effective_config(), old)
        self.assertFalse(self.main.inference_main_conf.isEnabled())
        dialog = ui.InferenceSettingsDialog(self.controller)
        dialog.editors['modules', 'dual_confidence'][0].setChecked(True)
        dialog.use_settings()
        self.assertTrue(self.controller.effective_config()['modules']['dual_confidence'])
        self.main.inference_yolo_conf.setValue(.18)
        self.main.inference_main_conf.setValue(.4)
        cfg = self.controller.effective_config()
        self.assertEqual(cfg['parameters']['LOW_DET_CONF_THRESHOLD'], .18)
        self.assertEqual(cfg['parameters']['MAIN_DET_CONF_THRESHOLD'], .4)
        self.assertEqual(cfg['confidence_policy'], 'dual_stream_v1')

    def test_hover_values_and_preset_explanations(self):
        from ui.inference_controller import update_value_tip
        dialog = ui.InferenceSettingsDialog(self.controller)
        editor, _, row = dialog.editors['modules', 'dual_confidence']
        self.assertIn('confirmed', dialog.table.item(row, 0).toolTip())
        editor.setChecked(True)
        update_value_tip(editor)
        self.assertEqual('True', editor.toolTip())
        self.assertNotIn('confirmed', editor.toolTip())
        self.main.inference_yolo_conf.setValue(.12)
        update_value_tip(self.main.inference_yolo_conf)
        self.assertEqual('0.12', self.main.inference_yolo_conf.toolTip())
        labels = self.main.panel.findChildren(QLabel)
        self.assertTrue(any(label.text() == 'Conf floor:' and 'retain' in label.toolTip().lower() for label in labels))
        self.assertTrue(any(label.text() == 'Preview range:' for label in dialog.findChildren(QLabel)))
        dialog.reject()

    def test_reference_checkbox_highlight_is_on_container_only(self):
        dialog = ui.InferenceSettingsDialog(self.controller)
        key = ('modules', 'position_hold')
        editor, _, row = dialog.editors[key]
        reference = dialog.reference_editors[key]
        editor.setChecked(False)
        reference.setChecked(True)
        cell = dialog.table.cellWidget(row, 3)
        self.assertIs(reference.parentWidget(), cell)
        self.assertEqual(reference.styleSheet(), '')
        self.assertTrue(reference.isChecked())
        self.assertIn('QWidget#referenceBackground', cell.styleSheet())
        self.assertIn('#ffefaa', cell.styleSheet())
        editor.setChecked(True)
        self.assertEqual(cell.styleSheet(), '')
        dialog.close()

    def test_showing_and_reference_compare_to_current_independently(self):
        dialog = ui.InferenceSettingsDialog(self.controller)
        self.controller.lab.enabled = True
        self.controller.lab.view = 'Mixed'
        self.controller.raw_cache = Path(self.temp.name) / 'raw.sqlite'
        self.controller.raw_video = self.main.session.video_path
        self.controller.lab.last = 10
        showing = copy.deepcopy(dialog.effective_config())
        showing['parameters']['MAX_INTERP_SECONDS'] = .7
        self.controller.lab.b = Mock(path=Path(self.temp.name)/'result.sqlite', result={'config': showing,
            'start': 1, 'end': 10, 'video': str(self.main.session.video_path), 'request_id': 1})
        self.controller.lab.source.install(self.controller.lab.b)
        row = dialog.editors['parameters', 'MAX_INTERP_SECONDS'][2]
        dialog.reference_editors['parameters', 'MAX_INTERP_SECONDS'].setValue(.8)
        dialog.render_scheme()
        self.assertEqual(dialog.table.item(row, 4).text(), '0.7')
        self.assertEqual(dialog.table.item(row, 4).background().color().getRgb()[:3], (255, 215, 215))
        self.assertIn('#ffefaa', dialog.reference_editors['parameters', 'MAX_INTERP_SECONDS'].styleSheet())
        self.assertNotEqual(dialog.effective_config()['parameters']['MAX_INTERP_SECONDS'], .8)
        dialog.editors['parameters', 'MAX_INTERP_SECONDS'][0].setValue(.7)
        self.assertNotEqual(dialog.table.item(row, 4).background().color().getRgb()[:3], (255, 215, 215))
        dialog.close()

    def test_nms_auto_and_explicit_false_disable_iou_without_changing_value(self):
        old = self.main.inference_yolo_iou.value()
        self.controller.model_info = {'end2end': True}
        self.controller.sync_nms_ui()
        self.assertFalse(self.main.inference_yolo_iou.isEnabled())
        self.main.inference_yolo_nms.setCurrentIndex(1)
        self.assertTrue(self.main.inference_yolo_iou.isEnabled())
        self.main.inference_yolo_nms.setCurrentIndex(2)
        self.assertFalse(self.main.inference_yolo_iou.isEnabled())
        self.assertEqual(self.main.inference_yolo_iou.value(), old)

    def test_compact_numbers_and_size_rounding(self):
        self.main.inference_yolo_conf.setValue(.25)
        self.assertEqual(self.main.inference_yolo_conf.text(), '0.25')
        self.main.inference_yolo_imgsz.setValue(1921)
        self.main.inference_yolo_imgsz.snap()
        self.assertEqual(self.main.inference_yolo_imgsz.value(), 1920)
        dialog = ui.InferenceSettingsDialog(self.controller)
        self.assertEqual(dialog.before_spin.text(), '30')
        dialog.close()

    def test_preview_progress_uses_shared_status_area_and_cancel_clears_it(self):
        self.main.set_background_progress = Mock()
        lab = self.controller.lab
        lab.loading_notice('Updating preview… 50%')
        self.main.set_background_progress.assert_called_once_with('inference-preview','Updating preview… 50%')
        lab.cancel()
        self.main.set_background_progress.assert_called_with('inference-preview',None)

    def test_before_after_uses_fixed_anchor_and_clamps(self):
        lab = self.controller.lab
        lab.metadata, lab.last = {'fps': 25}, 4000
        lab.anchor_frame = 2000
        lab.before_seconds, lab.after_seconds = 10, 20
        lab.update_interval()
        self.assertEqual((lab.start, lab.end), (1750, 2500))
        self.main.current_frame = 3900
        lab.update_interval()
        self.assertEqual((lab.start, lab.end), (1750, 2500))
        lab.center()
        self.assertEqual((lab.start, lab.end), (3650, 4000))

    def test_keep_trials_does_not_apply_their_parameters(self):
        lab = self.controller.lab
        original = self.controller.effective_config()
        for index in range(7):
            lab.b = Mock(result={'request_id': index, 'config': copy.deepcopy(original)})
            lab.keep_trial()
        self.assertEqual([r['request_id'] for r in lab.trials], list(range(2, 7)))
        lab.select_view('Off')
        self.assertFalse(lab.enabled)
        lab.select_view('B')
        self.assertTrue(lab.enabled)
        self.assertEqual(self.controller.effective_config(), original)


class SplitGuardTests(unittest.TestCase):
    def test_saved_legacy_snapshot_independent_of_current_default(self):
        cfg = json.loads((Path(__file__).parent / 'fixtures/legacy_postprocess.json').read_text(encoding='utf-8'))
        old = load_config(overrides=cfg)
        self.assertTrue(old['modules']['drop_relink'])
        self.assertFalse(old['modules']['preserve_observed_boxes'])
        self.assertFalse(load_config()['modules']['species_rules'])
        cfg['preset'] = 'removed_old_preset'
        self.assertEqual(load_config(overrides=cfg)['parameters'], old['parameters'])

    def test_guards_are_independent_from_strict_all_assignment(self):
        cfg = load_config('revised')
        cfg['modules']['conservative_assignment'] = False
        a = BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=cfg)
        a._configure_temporal_windows(25)
        frame = lifecycle.Capture(1).frame
        sid = a._new_track(lifecycle.detection(), frame, 1)
        a._update_track(sid, lifecycle.detection(raw=20), frame, 2)
        self.assertNotIn(10, a.raw_to_stable)
        a._update_track(sid, lifecycle.detection(x=205, raw=20, conf=.3), frame, 3)
        self.assertEqual(list(a.track_memory[sid]['bbox']), [205, 120, 40, 40])

    def test_generic_labels_preserve_model_classes(self):
        a = BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=load_config())
        a.class_names = {'0': 'ant', '1': 'bird', '2': 'fish'}
        self.assertEqual(a._class_label(2), 'fish')
        self.assertEqual(a._class_label(17), '17')

    def test_invalid_override_types_rejected(self):
        for value in ([], {'modules': []}, {'parameters': None}):
            with self.assertRaises(ValueError):
                load_config(overrides=value)
