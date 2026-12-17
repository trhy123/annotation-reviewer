import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from contextlib import contextmanager
from pathlib import Path
import tempfile
import json
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QSignalBlocker, Qt
from PySide6.QtWidgets import QApplication
from ui.help_text import set_help
from ui.widgets import QComboBox
from ui.window import MainWindow
from app.config import DEFAULT_COMMAND_PANEL_HEIGHT


class SettingsRoundtripTests(unittest.TestCase):
    def test_color_and_device_settings_roundtrip_and_index_cancel_ownership(self):
        from concurrent.futures import Future
        import threading
        from media.color import color_settings
        with tempfile.TemporaryDirectory() as folder,self.window(Path(folder)/'settings.ini') as w:
            color=w.color_controls
            color.source.setCurrentIndex(color.source.findData("pq"))
            color.levels.setCurrentIndex(color.levels.findData("limited"))
            color.peak.setValue(1500)
            with patch.object(w,"reload_preview_decoders") as restart:
                color.apply()
                restart.assert_called_once()
            self.assertEqual(color_settings()["source"],"pq")
            w.settings_scope_combo.setCurrentText("Color")
            with patch.object(w,"reload_preview_decoders"):
                w.save_display_settings()
            self.assertEqual(w.settings.value("color/peak"),1500)
            color.peak.setValue(400)
            with patch.object(w,"reload_preview_decoders"):
                w.reset_display_settings()
            self.assertEqual(color.peak.value(),1500)
            w.native_hwaccel_combo.setCurrentText("auto")
            self.assertEqual(w.display_settings_values()["decoder/native_hwaccel"],"auto")
            w.decoder_device_combo.setEditText('/dev/dri/renderD129')
            self.assertEqual(w.decoder_device_value(),'/dev/dri/renderD129')
            w.open_video_indexes()
            dialog=w.video_index_dialog
            self.assertFalse(dialog.isModal())
            future=Future();future.foreground_requested=True
            job=dict(path="video.mp4",status="scanning",frames=5,total=10,cancel=threading.Event(),index=future)
            dialog.jobs=[job];dialog.active=job
            with patch("ui.video_index_dialog.cancel_video_pts_index") as cancel:
                dialog.cancel_current()
                cancel.assert_not_called()
            self.assertEqual(job["status"],"cancelled")
            job["cancel"]=threading.Event()
            future.foreground_requested=False
            dialog.active=job
            with patch("ui.video_index_dialog.cancel_video_pts_index") as cancel:
                dialog.cancel_current()
                cancel.assert_called_once_with(future)
            dialog.shutdown();dialog.close()

    def test_index_queue_cancel_restart_keeps_new_attempt(self):
        import threading
        from concurrent.futures import Future
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as folder,self.window(Path(folder)/"settings.ini") as w:
            w.open_video_indexes();dialog=w.video_index_dialog
            path=Path(folder)/"clip.mp4";path.touch()
            dialog.add_paths([str(path)])
            job=dialog.jobs[0];dialog.active=job
            first_started=threading.Event();release_first=threading.Event()
            calls=[]
            def probe(*args,**kwargs):
                calls.append(1)
                if len(calls)==1:
                    first_started.set();release_first.wait(3)
                return SimpleNamespace(returncode=0,stdout='{"streams":[{"avg_frame_rate":"30/1","nb_frames":"10"}]}',stderr="")
            child=Future();child.foreground_requested=False
            with patch("ui.video_index_dialog._run_probe",side_effect=probe),patch("ui.video_index_dialog.request_video_pts_index",return_value=child):
                dialog.launch(job);old=job["prepare"]
                self.assertTrue(first_started.wait(1))
                dialog.cancel_current()
                job.update(cancel=threading.Event(),status="probing")
                dialog.active=job
                dialog.launch(job);new=job["prepare"]
                self.assertIs(new.result(3),child)
                release_first.set()
                with self.assertRaises(InterruptedError):old.result(3)
                self.assertIs(job["prepare"],new)
                self.assertIs(job["index"],child)
            dialog.shutdown();dialog.close()

    def test_verification_input_types_options_validation_and_resizable_question(self):
        from core.type_catalog import validate_catalog
        from PySide6.QtWidgets import QHeaderView
        with tempfile.TemporaryDirectory() as folder,self.window(Path(folder)/'settings.ini') as w:
            table=w.verify_types_table
            self.assertEqual(table.horizontalHeader().sectionResizeMode(2),QHeaderView.ResizeMode.Interactive)
            table.horizontalHeader().resizeSection(2,340)
            self.assertEqual(table.columnWidth(2),340)
            kind=table.cellWidget(0,5);options=table.item(0,6)
            self.assertEqual(kind.currentText(),'dropdown')
            self.assertEqual(table.item(0,5).text(),'')
            options.setText('1|0');kind.setCurrentText('text')
            self.assertEqual(options.text(),'')
            self.assertFalse(options.flags() & Qt.ItemFlag.ItemIsEditable)
            self.assertEqual(table.definitions()[0]['kind'],'text')
            kind.setCurrentText('checkbox')
            self.assertFalse(options.flags() & Qt.ItemFlag.ItemIsEnabled)
            kind.setCurrentText('dropdown');self.assertTrue(options.flags() & Qt.ItemFlag.ItemIsEditable)
            self.assertEqual(options.text(),'1|0')
            options.setText('1||0')
            before=w.settings.value('verify_types/response_qc_pass/options')
            w.settings_scope_combo.setCurrentText('Boutlist fields')
            with patch('ui.data.display.QMessageBox.warning') as warning:
                w.save_display_settings()
                warning.assert_called_once()
            self.assertEqual(w.settings.value('verify_types/response_qc_pass/options'),before)
            options.setText('1|1')
            with self.assertRaises(ValueError):validate_catalog(table.definitions(),'verify_types')
            options.setText(' 1 | 0 ')
            self.assertEqual(validate_catalog(table.definitions(),'verify_types')[0]['options'],'1|0')
            row=table.definitions()[0];row.update(kind='text',options='ignored|values')
            self.assertEqual(validate_catalog([row],'verify_types')[0]['options'],'')

    def test_type_descriptions_class_tips_and_dropdown_labels_save_as_user_content(self):
        from PySide6.QtWidgets import QDialog,QComboBox as NativeCombo
        from core.type_catalog import validate_catalog
        from ui.type_settings import show_event_types
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with self.window(path) as w:
                editor=w.class_catalog_editor
                editor.table.item(1,0).setText('Preview')
                editor.table.item(2,0).setText('Tip for Preview')
                editor.edit_clicked(False)
                self.assertEqual(w.hud_settings()['counts']['classes'], list(w.class_names))
                self.assertEqual(w.hud_settings()['counts']['classes'][0], 'Preview')
                self.assertEqual(w.class_combo.itemData(w.class_combo.findText('Preview'),Qt.ItemDataRole.ToolTipRole),'Tip for Preview')
                self.assertEqual(w.tracking_controller.panel.class_name.itemData(0,Qt.ItemDataRole.ToolTipRole),'Tip for Preview')
                show_event_types(w)
                w.event_types_table.item(0,w.event_types_table.fields.index('tip')).setText('Event Preview')
                w.settings_scope_combo.setCurrentText('Event types');w.save_display_settings()
                self.assertEqual(w.info_event_type_combo.itemData(0,Qt.ItemDataRole.ToolTipRole),'Event Preview')
                w.event_types_dialog.close()
                table=w.verify_types_table
                for field,value in [('options','alpha|beta'),('option_labels','Preview|Forward'),('empty_label','Unseen'),('tip','Custom note')]:
                    table.item(0,table.fields.index(field)).setText(value)
                w.settings_scope_combo.setCurrentText('Boutlist fields');w.save_display_settings()
                row=w.verification_types[0]
                broken=dict(row,option_labels='one')
                with self.assertRaises(ValueError):validate_catalog([broken],'verify_types')
                def inspect(dialog):
                    combo=dialog.findChild(NativeCombo,'review_field_'+row['key'])
                    self.assertEqual([combo.itemText(i) for i in range(combo.count())],['Unseen','Preview','Forward'])
                    self.assertEqual([combo.itemData(i) for i in range(combo.count())],['','alpha','beta'])
                    self.assertEqual(combo.toolTip(),'Custom note')
                    return QDialog.DialogCode.Rejected
                with patch.object(QDialog,'exec',new=inspect):self.assertFalse(w.show_review_verification_dialog())
            with self.window(path) as w:
                self.assertEqual(w.class_tips['Preview'],'Tip for Preview')
                self.assertEqual(w.event_types[0]['tip'],'Event Preview')
                self.assertEqual(w.verification_types[0]['option_labels'],'Preview|Forward')
                self.assertEqual(w.verification_types[0]['empty_label'],'Unseen')
                self.assertEqual(w.verification_types[0]['tip'],'Custom note')

    def test_review_dialog_defaults_blank_validation_and_current_reviewer(self):
        from datetime import date
        from PySide6.QtWidgets import QDialog,QDialogButtonBox,QLineEdit,QComboBox as NativeCombo
        from app.i18n import tr
        with tempfile.TemporaryDirectory() as folder,self.window(Path(folder)/'settings.ini') as w:
            # This scenario owns its catalog; platform templates are project-specific.
            w.verification_types=[dict(key=key,enabled=True,question=key,column=key,sync=True,
                kind='dropdown' if key.endswith('_pass') else 'text',
                options='1|0' if key.endswith('_pass') else '')
                for key in ('response_qc_pass','spatial_qc_pass','reviewer','review_date')]
            w._boutlist_field_mapping.update({row['key']:row['column'] for row in w.verification_types})
            w.settings.setValue('review/last_reviewer','WTY')
            path = Path(folder) / 'bouts.csv'
            path.write_text('trial_id,phase,analysis_start_frame,analysis_end_frame,response_qc_pass,spatial_qc_pass,reviewer,review_date\n'
                            'trial,stimulus,10,300,,,,\n', encoding='utf-8')
            w.selected_boutlist_path=path.resolve()
            w.selected_boutlist_row_index=0
            w.selected_boutlist_row_snapshot=w.read_mapped_boutlist(path).iloc[0].to_dict()
            def complete(dialog):
                dialog.show();self.app.processEvents()
                self.assertGreaterEqual(dialog.width(),520)
                self.assertLessEqual(dialog.width(),560)
                response=dialog.findChild(NativeCombo,'review_field_response_qc_pass')
                spatial=dialog.findChild(NativeCombo,'review_field_spatial_qc_pass')
                self.assertEqual(response.currentData(),'');self.assertEqual(spatial.currentData(),'')
                reviewer=dialog.findChild(QLineEdit,'review_field_reviewer')
                when=dialog.findChild(QLineEdit,'review_field_review_date')
                for field in (response,spatial,reviewer,when):
                    self.assertEqual(field.width(),160)
                self.assertEqual(reviewer.text(),'WTY');self.assertEqual(when.text(),date.today().isoformat())
                response.setCurrentIndex(response.findData('1'));spatial.setCurrentIndex(spatial.findData('0'))
                buttons=dialog.findChild(QDialogButtonBox)
                confirm=next(b for b in buttons.buttons() if b.text()==tr('Confirm review'))
                self.assertTrue(confirm.isDefault())
                with patch('ui.operations.metadata.QMessageBox.warning') as warning:
                    reviewer.clear();confirm.click();self.assertEqual(warning.call_count,1)
                    reviewer.setText('WTY');when.setText('2026-02-30');confirm.click();self.assertEqual(warning.call_count,2)
                    when.setText('20261104');confirm.click();self.assertEqual(warning.call_count,3)
                    when.setText('2026-11-04');confirm.click()
                return dialog.result()
            with patch.object(QDialog,'exec',new=complete):
                self.assertTrue(w.show_review_verification_dialog(after_save=True))
            self.assertEqual(w._review_submission[4],dict(response_qc_pass='1',spatial_qc_pass='0',reviewer='WTY',review_date='2026-11-04'))
            self.assertEqual(w.read_mapped_boutlist(path).at[0,'reviewer'],'')
            self.assertFalse(w.session.commands)
            self.assertEqual(w.settings.value('review/last_reviewer'),'WTY')

    def test_legacy_verification_values_are_removed_and_platform_templates_agree(self):
        from core.annotation_store import ResultStore, load_annotations, read_history
        from core.type_catalog import load_catalog
        from core.reviewer_core import V5AnnotationSession
        from test_annotation_store import rows
        templates=[QSettings(str(Path(__file__).parents[1]/('settings.'+platform+'.ini')),QSettings.IniFormat) for platform in ('windows','macos','linux')]
        catalogs=[load_catalog(settings,'verify_types',settings) for settings in templates]
        self.assertEqual(catalogs[0],catalogs[1]);self.assertEqual(catalogs[1],catalogs[2])
        with tempfile.TemporaryDirectory() as folder:
            values=dict(response_qc_pass='',spatial_qc_pass='0',reviewer='WTY',review_date='2026-11-04')
            points = {**values, 'review_notes': 'keep these notes'}
            legacy = dict(info_points=points, verify_types=catalogs[0], **values)
            path = Path(folder)/'review.sqlite'
            with ResultStore(path) as store:
                store.save(rows(), metadata_values=legacy, history=[
                    {'op':'set_info_points','details':f'values={values!r}'},
                    {'op':'delete','details':'Keep regular annotation history'},
                ])
            annotation_path = Path(folder)/'legacy.csv'
            rows().to_csv(annotation_path,index=False)
            annotation_path.with_suffix('.metadata.json').write_text(json.dumps(legacy),encoding='utf-8')
            for path in (path,annotation_path):
                with self.subTest(format=path.suffix):
                    restored=V5AnnotationSession();restored.load_annotation(path)
                    self.assertEqual(restored.working_info_points, {'review_notes':'keep these notes'})
                    if path.suffix == '.sqlite':
                        restored.save_edited_as(path)
                        meta = load_annotations(path)[1]
                        self.assertTrue(set(meta).isdisjoint(set(values) | {'verify_types'}))
                        self.assertEqual(meta['info_points']['review_notes'], 'keep these notes')
                        self.assertTrue(set(meta['info_points']).isdisjoint(values))
                        self.assertEqual([row['op'] for row in read_history(path)], ['delete'])
                    else:
                        _, _, sidecar = restored.export_legacy_csv(Path(folder)/'export.csv')
                        self.assertNotIn('WTY', sidecar.read_text(encoding='utf-8'))

    def test_auto_details_keep_canonical_settings_and_show_actual_runtime(self):
        from PySide6.QtTest import QSignalSpy
        from PySide6.QtWidgets import QGroupBox, QStyleOptionViewItem
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            combo=w.decoder_codec_combo
            w.set_widget_value_quietly(w.render_mode_combo,'cpu_frames')
            w.set_widget_value_quietly(w.decoder_backend_combo,'ffmpeg')
            w.session.video_path=Path('runtime.mp4')
            combo.setCurrentText('cuda_auto')
            spy=QSignalSpy(combo.currentTextChanged)
            w.decoder_runtime_info=((str(w.session.video_path),w.decoder_hwaccel_combo.currentText(),'cuda_auto'),dict(codec='h264_cuvid',hwaccel='cuda'))
            w.refresh_auto_choices()
            self.assertEqual(combo.currentText(),'cuda_auto')
            self.assertEqual(combo.displayText(combo.currentText()),'cuda_auto (h264_cuvid)')
            self.assertEqual(spy.count(),0)
            option=QStyleOptionViewItem()
            combo.itemDelegate().initStyleOption(option,combo.model().index(combo.currentIndex(),0))
            self.assertEqual(option.text,'cuda_auto (h264_cuvid)')
            self.assertIn('h264_cuvid',combo.toolTip())
            w.overlay_gl_disabled_for_session=True
            w.refresh_auto_choices()
            self.assertEqual(w.overlay_preview_backend_combo.displayText('Auto'),'Auto (Qt raster)')
            groups=w.display_tab_widget.findChildren(QGroupBox) if hasattr(w,'display_tab_widget') else w.decoder_backend_combo.window().findChildren(QGroupBox)
            decoder=next(group for group in groups if group.title()=='Decoder')
            layout=decoder.parentWidget().layout()
            titles=[layout.itemAt(i).widget().title() for i in range(layout.count()) if isinstance(layout.itemAt(i).widget(),QGroupBox)]
            self.assertEqual(titles[titles.index('Overlay renderer'):titles.index('Decoder')+1],['Overlay renderer','Playback','Decoder'])
            w.inference_device_combo.setCurrentText('auto')
            with patch.object(w,'probe_inference_worker_device',return_value=(True,'cpu','CPU')):
                self.assertEqual(w.resolve_inference_device_for_launch(),'cpu')
            self.assertEqual(w.inference_device_combo.currentText(),'auto')
            self.assertEqual(w.inference_device_combo.displayText('auto'),'auto (cpu)')

    def test_mpv_software_opengl_avoids_multipass_video(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / "settings.ini") as w:
            with patch('media.decoding.video_color_metadata', return_value={}):
                w.canvas.render_gpu_name = "llvmpipe (LLVM 3.6, 256 bits)"
                self.assertEqual(w.native_preview_options(Path('synthetic.avi'))['gpu-dumb-mode'], 'yes')
                w.canvas.render_gpu_name = "NVIDIA GeForce"
                self.assertNotIn('gpu-dumb-mode', w.native_preview_options(Path('synthetic.avi')))

    def test_mpv_fallback_reports_the_applied_decode_mode(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / "settings.ini") as w:
            w.session.video_path = Path(folder) / "video.mp4"
            renderer = Mock(dll_path="libmpv-test.dll")
            properties = {"hwdec": "no", "mpv-version": "test"}
            renderer.get_string_property.side_effect = lambda key: properties.get(key, "")
            w.mpv_gl_renderer = renderer
            renderer.active_video_decoder.return_value = "no"
            try:
                with patch.object(w, "native_playback_enabled", return_value=True), \
                        patch.object(w, "show_decode_fallback") as notice:
                    w.refresh_auto_choices()
                    notice.assert_not_called()
                    properties["hwdec"] = "auto-safe"
                    renderer.active_video_decoder.return_value = ""
                    w.refresh_auto_choices()
                    notice.assert_not_called()
                    renderer.active_video_decoder.return_value = "no"
                    w.refresh_auto_choices()
                    notice.assert_not_called()
                    self.assertEqual(w.native_hwaccel_combo.displayText("auto"), "auto (software)")
                    properties["hwdec"] = "d3d11va-copy"
                    w.refresh_auto_choices()
                    self.assertEqual(notice.call_args.args[:3], (w.session.video_path, "mpv", "d3d11va-copy"))
                    self.assertIn("libmpv-test.dll", notice.call_args.args[3])
            finally:
                w.mpv_gl_renderer = None
                w.session.video_path = None

    def test_decoder_audio_controls_can_be_saved_in_both_video_modes(self):
        from PySide6.QtCore import QSettings
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.ini"
            with self.window(path) as w:
                self.assertFalse(w.preview_volume_spin.isEnabled())
                w.decoder_backend_combo.setCurrentText("ffmpeg")
                for mode in ("cpu_frames", "mpv_gl"):
                    w.render_mode_combo.setCurrentText(mode)
                    w.preview_audio_check.setChecked(True)
                    self.assertTrue(w.preview_volume_spin.isEnabled())
                    self.assertTrue(w.libmpv_path_edit.isEnabled())
                    self.assertTrue(w.decoder_backend_combo.isEnabled())
                    self.assertTrue(w.decoder_threads_spin.isEnabled())
                    self.assertTrue(w.decoder_seek_combo.isEnabled())
                w.decoder_backend_combo.setCurrentText("opencv")
                self.assertFalse(w.decoder_threads_spin.isEnabled())
                self.assertFalse(w.decoder_hwaccel_combo.isEnabled())
                self.assertFalse(w.decoder_seek_combo.isEnabled())
                w.decoder_backend_combo.setCurrentText("ffmpeg")
                w.decoder_seek_combo.setCurrentText("accurate")
                self.assertEqual(w.preview_decoder_options()["ffmpeg_seek"], "accurate")
                w.preview_volume_spin.setValue(37)
                w.canvas.render_gpu_name = "NVIDIA GeForce RTX 5090/PCIe/SSE2"
                w.refresh_auto_choices()
                self.assertEqual(w.opengl_mode_combo.displayText("Hardware"),
                                 "Hardware (NVIDIA GeForce RTX 5090)")
                w.opengl_mode_combo.setCurrentText("Qt raster")
                w.save_display_settings(scope="Decoder")
            settings = QSettings(str(path), QSettings.IniFormat)
            self.assertEqual(int(settings.value("decoder/preview_audio")), 1)
            self.assertEqual(int(settings.value("decoder/volume_percent")), 37)
            self.assertEqual(settings.value("decoder/opengl_mode"), "qt raster")

    def test_events_preview_close_cancel_and_order_roundtrip(self):
        from ui.type_settings import show_event_types
        from PySide6.QtGui import QColor
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with self.window(path) as w:
                show_event_types(w);dialog=w.event_types_dialog;table=dialog.table
                original=[dict(row) for row in w.event_types]
                self.assertEqual([row['priority'] for row in original],list(range(1,len(original)+1)))
                table.item(0,2).setText('Preview name')
                table.item(0,3).setText('#112233')
                table.item(0,4).setText('3')
                table.item(0,table.fields.index('priority')).setText('0')
                self.assertEqual(w.event_types[0]['priority'],0)
                self.assertEqual(w.event_types[0]['name'],'Preview name')
                combo=w.info_event_type_combo;index=combo.findData(original[0]['key'])
                self.assertEqual(combo.itemText(index),'Preview name')
                self.assertEqual(combo.itemData(index,Qt.ForegroundRole),QColor('#112233'))
                self.assertEqual(w.settings.value('event_types/'+original[0]['key']+'/name'),original[0]['name'])
                dialog.reject();self.assertEqual(w.event_types,original)
                show_event_types(w);table.item(0,2).setText('Accepted')
                table.item(0,table.fields.index('priority')).setText('0')
                dialog.accept();self.assertEqual(w.event_types[0]['name'],'Accepted')
                show_event_types(w);table.selectRow(0);dialog.move(1)
                expected=[row['key'] for row in table.definitions()]
                w.save_type_settings();table.item(0,2).setText('Canceled after save');dialog.close()
                self.assertNotEqual(w.event_types[0]['name'],'Canceled after save')
            with self.window(path) as w:
                self.assertEqual([row['key'] for row in w.event_types],expected)
                accepted=next(row for row in w.event_types if row['key']==original[0]['key'])
                self.assertEqual(accepted['name'],'Accepted')
                self.assertEqual(accepted['priority'],0)

    def test_boutlist_save_persists_only_its_group_and_moves_the_current_row(self):
        from core.type_catalog import load_catalog
        from PySide6.QtCore import QItemSelectionModel
        from PySide6.QtWidgets import QPushButton
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            table, save = w.verify_types_table, w.review_fields_dialog.save_btn
            buttons = {button.text(): button for button in save.parentWidget().findChildren(QPushButton)}
            keys = [row['key'] for row in table.definitions()]
            self.assertFalse(save.isEnabled())
            w.settings_scope_combo.setCurrentText('Others')
            other = w.settings.value('ui/right_panel_width')
            w.ui_right_width_spin.setValue(w.ui_right_width_spin.value() + 30)
            self.app.processEvents()
            self.assertFalse(save.isEnabled())
            table.setCurrentCell(0, 2)
            table.selectionModel().select(table.model().index(1, 0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
            buttons['Down'].click()
            self.app.processEvents()
            self.assertEqual(table.currentRow(), 1)
            self.assertEqual([row['key'] for row in table.definitions()], [keys[1], keys[0], *keys[2:]])
            self.assertTrue(save.isEnabled())
            buttons['Up'].click()
            self.app.processEvents()
            self.assertFalse(save.isEnabled())
            buttons['Down'].click()
            self.app.processEvents()
            save.click()
            self.assertEqual([row['key'] for row in load_catalog(w.settings, 'verify_types', w.settings)],
                             [keys[1], keys[0], *keys[2:]])
            self.assertEqual(w.settings.value('ui/right_panel_width'), other)
            self.assertEqual(w.settings_scope_combo.currentText(), 'Others')
            self.assertFalse(save.isEnabled())

    def test_verify_has_no_ask_and_sync_requires_a_column(self):
        from core.type_catalog import validate_catalog
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            table=w.verify_types_table
            self.assertNotIn('Ask',[table.horizontalHeaderItem(i).text() for i in range(table.columnCount())])
            table.add_definition(dict(key='custom',enabled=True,question='Check this',column='',sync=True))
            index=table.rowCount()-1;sync=table.item(index,4)
            self.assertEqual(sync.checkState(),Qt.Unchecked)
            self.assertFalse(sync.flags() & Qt.ItemIsEnabled)
            table.item(index,3).setText('reviewed_custom')
            self.assertTrue(sync.flags() & Qt.ItemIsEnabled)
            sync.setCheckState(Qt.Checked);table.item(index,3).setText('')
            self.assertEqual(sync.checkState(),Qt.Unchecked)
            with self.assertRaises(ValueError):
                validate_catalog([dict(key='custom',enabled=True,question='Check',column='',sync=True)],'verify_types')

    def test_custom_type_drafts_are_scoped_and_reload_without_fixed_names(self):
        from ui.type_settings import show_event_types
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            event=dict(key='custom_motion',enabled=True,name='Custom motion',color='#1234AB',band=3,priority=17)
            review=dict(key='custom_review',enabled=True,question='Check the custom condition',column='reviewed_custom',sync=True)
            with self.window(path) as w:
                show_event_types(w)
                w.event_types_table.add_definition(event)
                w.verify_types_table.add_definition(review)
                self.assertIn('custom_motion',[row['key'] for row in w.event_types])
                self.assertNotIn('custom_review',w._boutlist_field_mapping)
                w.settings_scope_combo.setCurrentText('Playback');w.save_display_settings()
                self.assertFalse(w.settings.contains('event_types/custom_motion/name'))
                w.settings_scope_combo.setCurrentText('Event types');w.save_display_settings()
                self.assertEqual(w.info_event_type_combo.itemText(w.info_event_type_combo.findData('custom_motion')),'Custom motion')
                self.assertNotIn('custom_review',w._boutlist_field_mapping)
                w.settings_scope_combo.setCurrentText('Boutlist fields');w.save_display_settings()
                self.assertEqual(w._boutlist_field_mapping['custom_review'],'reviewed_custom')
                self.assertNotIn('Event types',w.unsaved_settings_groups)
                w.event_types_dialog.close()
            with self.window(path) as w:
                self.assertIn(event,w.event_types)
                self.assertIn(review,w.verification_types)
                self.assertEqual(w._boutlist_field_mapping['custom_review'],'reviewed_custom')

    def test_deleting_all_type_definitions_does_not_resurrect_defaults(self):
        from ui.type_settings import show_event_types
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with self.window(path) as w:
                show_event_types(w)
                w.event_types_table.setRowCount(0);w.verify_types_table.setRowCount(0)
                w.settings_scope_combo.setCurrentText('All');w.save_display_settings()
                self.assertEqual(w.event_types,[]);self.assertEqual(w.verification_types,[])
                w.event_types_dialog.close()
            with self.window(path) as w:
                self.assertEqual(w.event_types,[]);self.assertEqual(w.verification_types,[])
                self.assertEqual(w.info_event_type_combo.count(),0)

    def test_resaving_undefined_legacy_review_keeps_notes_and_events(self):
        from core.reviewer_core import EditCommand,V5AnnotationSession
        from core.annotation_store import ResultStore, load_annotations, read_commands, read_history
        from test_annotation_store import rows
        from core.type_catalog import event_label,validate_catalog
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old, path = root/'old.sqlite', root/'result.sqlite'
            old_points = {'retired_review': True, 'review_notes': 'keep notes'}
            with ResultStore(old) as store:
                store.save(rows(), metadata_values={'retired_review': True, 'info_points': old_points},
                           history=[{'op':'set_info_points','details':"values={'retired_review': True}"}],
                           commands=[{'op':'set_info_points','params':{'values':{'retired_review': True}}}])
            session = V5AnnotationSession()
            session.load_annotation(old)
            session.add_command(EditCommand('set_info_events',{'events':[dict(type='new_event',start=1,end=2)]}))
            session.save_edited_as(path)
            restored=V5AnnotationSession();restored.load_annotation(path)
            self.assertEqual(restored.working_info_points, {'review_notes':'keep notes'})
            saved_metadata = load_annotations(path)[1]
            self.assertNotIn('retired_review', saved_metadata)
            self.assertNotIn('retired_review', saved_metadata['info_points'])
            self.assertEqual([entry['op'] for entry in read_history(path)], ['set_info_events'])
            self.assertEqual([entry['op'] for entry in read_commands(path)], ['set_info_events'])
            self.assertIn('retired_review', load_annotations(old)[1])
            self.assertEqual(restored.working_info_events[0]['type'],'new_event')
            self.assertEqual(event_label(restored.working_info_events[0],{}),'new event')
            self.assertEqual(event_label(restored.working_info_events[0],{'event_types':{'new_event':dict(enabled=False,name='Hidden')}}),'')
            with self.assertRaises(ValueError):
                validate_catalog([dict(key='capture_frame',enabled=True,question='Collision',column='',sync=False)],'verify_types')

    def test_configured_verification_is_excluded_from_boutlist_points_metadata(self):
        from core.boutlist_fields import annotation_metadata_without_verification, verification_field_names
        fields = verification_field_names([{'key':'custom_review','column':'reviewed'}])
        metadata={'custom_review':'0', 'reviewed':'1', 'info_points':{'custom_review':True,'capture_frame':10}}
        result=annotation_metadata_without_verification(metadata,fields)
        self.assertEqual(result, {'info_points':{'capture_frame':10}})
        self.assertIs(metadata['info_points']['custom_review'],True)

    def test_seek_preview_controls_save_in_others_scope_and_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with self.window(path) as window:
                window.seek_preview_check.setChecked(False)
                window.seek_preview_width.setValue(320)
                window.settings_scope_combo.setCurrentText('Others')
                window.save_display_settings()
            settings=QSettings(str(path),QSettings.Format.IniFormat)
            self.assertEqual(str(settings.value('display/seek_preview_enabled')),'0')
            self.assertEqual(int(settings.value('display/seek_preview_width')),320)
            with self.window(path) as window:
                self.assertFalse(window.seek_preview_check.isChecked())
                self.assertEqual(window.seek_preview_width.value(),320)
                self.assertFalse(window.seek_preview_width.isEnabled())
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def window(self, path):
        with patch('ui.window.SETTINGS_INI_PATH', path), patch('app.config.SETTINGS_INI_PATH', path):
            window = MainWindow()
            window.operation_stash.directory=Path(path).parent/'operation_stash'
            try:
                yield window
            finally:
                window.remember_project_display_styles()
                window.session.dirty = False
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

    def test_label_help_leaves_qt_owned_combo_spacers_unwrapped(self):
        import shiboken6
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QSpacerItem, QWidget
        from ui.help_text import bind_label_help

        root = QWidget()
        layout = QHBoxLayout(root)
        label, combo = QLabel('Axis'), QComboBox()
        layout.addWidget(label)
        layout.addWidget(combo)
        combo.addItems(['x', 'y'])
        set_help(combo, 'Axis name.')
        def spacers():
            return {id(obj) for obj in shiboken6.getAllValidWrappers() if isinstance(obj, QSpacerItem)}
        before = spacers()
        bind_label_help(root)
        self.assertEqual(label.toolTip(), 'Axis name.')
        self.assertFalse(spacers() - before)

    def test_help_preserves_editable_text_and_emits_no_value_change(self):
        for editable, value in ((True, '1'), (True, '1.25'), (True, ''), (False, '1')):
            combo = QComboBox()
            combo.setEditable(editable)
            combo.addItems(['0.1', '1', '2'])
            combo.setCurrentText(value)
            before_index = combo.currentIndex()
            changes = []
            combo.currentTextChanged.connect(changes.append)
            set_help(combo, 'Playback speed multiplier.')
            self.assertEqual(combo.currentText(), value)
            self.assertEqual(combo.currentIndex(), before_index)
            self.assertEqual(combo.toolTip(), value)
            self.assertEqual(changes, [])
            if not editable:
                self.assertIsNone(combo.itemData(1, Qt.ItemDataRole.ToolTipRole))

    def test_ids_column_widths_link_all_custom_groups_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            path.write_text('[classes]\n0=ant\n1=wasp\n2=fly\n[id_groups]\n1=ant\n2=wasp, fly\n',encoding='utf-8')
            settings=QSettings(str(path),QSettings.Format.IniFormat)
            initial=[75,66,85,86,90,65,68,120,130]
            settings.setValue('tables/ids/column_widths',json.dumps(initial));settings.sync()
            with self.window(path) as window:
                window.update_ids_table();self.app.processEvents()
                self.assertEqual(list(window.ids_tables),['ant','group_2','other'])
                tables=list(window.ids_tables.values())
                for table in tables:
                    self.assertEqual([table.columnWidth(i) for i in range(9)],initial)
                for index,source in enumerate(tables):
                    source.setColumnWidth(2,150+index*20)
                    self.assertEqual([table.columnWidth(2) for table in tables],[150+index*20]*3)
                self.assertEqual(json.loads(window.settings.value('tables/ids/column_widths')),initial)
                label_column=tables[0].columnCount()-1
                tables[-1].setColumnWidth(label_column,157)
                self.assertEqual([table.columnWidth(label_column) for table in tables],[157]*3)
                expected=[tables[0].columnWidth(i) for i in range(tables[0].columnCount())]
                window.save_display_settings()
                keys=[key for key in window.settings.allKeys() if key.startswith('tables/ids') and key.endswith('/column_widths')]
                self.assertEqual(keys,['tables/ids/column_widths'])
                self.assertEqual(json.loads(window.settings.value(keys[0])),expected)
            with self.window(path) as window:
                window.update_ids_table();self.app.processEvents()
                for table in window.ids_tables.values():
                    self.assertEqual([table.columnWidth(i) for i in range(table.columnCount())],expected)

    def test_ids_legacy_width_keys_migrate_once_and_keep_shared_setting_precedence(self):
        for common in (None,[80,81,82,83,84,85,86,87,88]):
            with self.subTest(common=common),tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'settings.ini'
                path.write_text('[classes]\n0=ant\n1=wasp\n[id_groups]\n1=ant\n2=wasp\n',encoding='utf-8')
                settings=QSettings(str(path),QSettings.Format.IniFormat)
                legacy=[73,71,81,83,95,51,49,110,120]
                for key,value in (('ids_ant',legacy),('ids_wasp',[100]*9),('ids_other',[110]*9)):
                    settings.setValue('tables/'+key+'/column_widths',json.dumps(value))
                if common is not None: settings.setValue('tables/ids/column_widths',json.dumps(common))
                settings.sync()
                with self.window(path) as window:
                    window.update_ids_table();self.app.processEvents()
                    for table in window.ids_tables.values():
                        self.assertEqual([table.columnWidth(i) for i in range(9)],common or legacy)
                    self.assertFalse(any(key.startswith('tables/ids_') and key.endswith('/column_widths') for key in window.settings.allKeys()))

    def test_ids_shorter_empty_table_does_not_truncate_shared_widths(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with self.window(path) as window:
                window.update_ids_table();self.app.processEvents()
                source=next(iter(window.ids_tables.values()))
                source.setColumnWidth(8,173)
                window._table_updating=True
                try: source.setColumnCount(5)
                finally: window._table_updating=False
                window.capture_table_column_widths(source)
                self.assertEqual(window.table_column_widths('ids')[8],173)

    def test_ids_row_number_headers_share_largest_natural_width_and_shrink(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.window(Path(folder)/'settings.ini') as window:
                window.show();window.tabs.setCurrentWidget(window.ids_table_widget)
                tables=list(window.ids_tables.values())
                for table,count in zip(tables,(1,4321,3)):
                    table.setRowCount(count)
                self.app.processEvents()
                expected=max(table.verticalHeader().sizeHint().width() for table in tables)
                self.assertEqual([table.verticalHeader().width() for table in tables],[expected]*len(tables))
                tables[1].setRowCount(2)
                self.app.processEvents()
                smaller=max(table.verticalHeader().sizeHint().width() for table in tables)
                self.assertLess(smaller,expected)
                self.assertEqual([table.verticalHeader().width() for table in tables],[smaller]*len(tables))

    def test_missing_settings_start_at_one_and_existing_values_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            with self.window(path) as window:
                self.assertEqual(window.playback_speed(), 1.0)
                self.assertEqual(window.settings.value('playback/default_speed'), '1')
            for value in ('0.1', '0.75', '1', '1.25', '2'):
                settings = QSettings(str(path), QSettings.Format.IniFormat)
                settings.setValue('playback/default_speed', value)
                settings.setValue('custom/preserved', 'unchanged')
                settings.sync()
                with self.window(path) as window:
                    self.assertEqual(window.speed_combo.currentText(), value)
                    self.assertEqual(window.playback_speed(), float(value))
                    self.assertEqual(window.settings.value('custom/preserved'), 'unchanged')

    def test_save_reload_preserves_playback_and_display_choices(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            with self.window(path) as window:
                window.speed_combo.setCurrentText('1.25')
                window.loop_check.setChecked(False)
                # Persist the setting without asking the offscreen backend to switch renderers.
                with QSignalBlocker(window.reverse_play_check):
                    window.reverse_play_check.setChecked(True)
                window.box_thickness_spin.setValue(3)
                window.id_font_size_spin.setValue(17)
                window.decoder_index_workers_spin.setValue(2)
                window.decoder_reverse_cache_spin.setValue(512)
                window.save_display_settings()
            settings = QSettings(str(path), QSettings.Format.IniFormat)
            self.assertEqual(str(settings.value('playback/default_speed')), '1.25')
            with self.window(path) as window:
                self.assertEqual(window.speed_combo.currentText(), '1.25')
                self.assertFalse(window.loop_check.isChecked())
                self.assertTrue(window.reverse_play_check.isChecked())
                self.assertEqual(window.box_thickness_spin.value(), 3)
                self.assertEqual(window.id_font_size_spin.value(), 17)
                self.assertEqual(window.decoder_index_workers_spin.value(), 2)
                self.assertEqual(window.decoder_reverse_cache_spin.value(), 512)
                window.save_display_settings()
            settings.sync()
            self.assertEqual(str(settings.value('playback/default_speed')), '1.25')

    def test_each_platform_template_defaults_to_one(self):
        root = Path(__file__).resolve().parents[1]
        for platform in ('windows', 'macos', 'linux'):
            settings = QSettings(str(root/f'settings.{platform}.ini'), QSettings.Format.IniFormat)
            self.assertEqual(str(settings.value('playback/default_speed')), '1')
            self.assertEqual(int(settings.value('ui/command_panel_height')), DEFAULT_COMMAND_PANEL_HEIGHT)
            self.assertFalse(settings.contains('ui/command_panel_max_height'))

    def test_command_panel_has_one_fixed_height_setting_and_preserves_it_on_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            settings = QSettings(str(path),QSettings.Format.IniFormat)
            settings.setValue('ui/command_panel_max_height','999')
            settings.setValue('ui/command_panel_height','340')
            settings.sync()
            with self.window(path) as window:
                self.assertEqual(window.command_mode_tabs.minimumHeight(),340)
                self.assertEqual(window.command_mode_tabs.maximumHeight(),340)
                window.save_display_settings()
            settings.sync()
            self.assertFalse(settings.contains('ui/command_panel_max_height'))
            self.assertEqual(int(settings.value('ui/command_panel_height')),340)
            with self.window(path) as window:
                self.assertEqual(window.command_mode_tabs.minimumHeight(),340)
                self.assertEqual(window.command_mode_tabs.maximumHeight(),340)

    def test_command_panel_missing_or_invalid_height_falls_back_to_250(self):
        self.assertEqual(DEFAULT_COMMAND_PANEL_HEIGHT,250)
        for value in (None, '', 'bad', 'NaN', 'inf', '250.5', '0', '-1', '99999999999999999999'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as folder:
                path = Path(folder)/'settings.ini'
                if value is not None:
                    settings = QSettings(str(path),QSettings.Format.IniFormat)
                    settings.setValue('ui/command_panel_height',value)
                    settings.sync()
                with self.window(path) as window:
                    tabs = window.command_mode_tabs
                    window.show()
                    self.app.processEvents()
                    self.assertEqual((tabs.height(),tabs.minimumHeight(),tabs.maximumHeight()),(250,250,250))


if __name__ == '__main__':
    unittest.main()
