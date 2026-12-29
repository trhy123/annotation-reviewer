"""Language changes affect presentation, never stored values or user data."""
import json
import os
from pathlib import Path
import string
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtCore import Qt,QEvent,QPoint,QCoreApplication,QSettings
from PySide6.QtGui import QHelpEvent
from PySide6.QtWidgets import QApplication,QLabel,QPushButton,QCheckBox,QDialog
from app.i18n import install,tr
from ui.widgets import QComboBox,QTableWidget
import test_settings_roundtrip as fixtures


class LanguageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def tearDown(self):install(self.app,'en')

    def test_widget_refresh_skips_closed_windows_and_nonwidget_wrappers(self):
        from PySide6.QtWidgets import QSpacerItem
        from app.i18n import refresh_translations
        from app.settings import refresh_ui_theme_widgets

        active = QPushButton()
        closing = QPushButton()
        closing._closing = True
        spacer = QSpacerItem(1, 1)
        app = self.app
        with patch.object(app, 'allWidgets', return_value=[spacer, closing, active]), \
                patch.object(active, 'update') as active_update, \
                patch.object(closing, 'update') as closed_update:
            refresh_translations(app)
            refresh_ui_theme_widgets(app)
        self.assertEqual(active_update.call_count, 2)
        closed_update.assert_not_called()

    def test_external_catalogue_preserves_format_fields(self):
        description,messages=json.loads((Path(__file__).parents[1]/'translations/zh_CN.json').read_text(encoding='utf-8-sig'))
        self.assertEqual(description['name'],'简体中文')
        def fields(text):
            return sorted((name,spec,conv) for _,name,spec,conv in string.Formatter().parse(text) if name is not None)
        for source,translation in messages.items():
            self.assertTrue(translation,source);self.assertEqual(fields(source),fields(translation),source)

    def test_language_is_explicit_and_combobox_values_stay_canonical(self):
        install(self.app,'en');self.assertEqual(tr('Preview'),'Preview')
        install(self.app,'zh_CN');self.assertEqual(tr('Preview'),'预览')
        self.assertEqual(tr('Fixed'),'固定');self.assertEqual(tr('Fixed',context='Review'),'已修正')
        combo=QComboBox();combo.addItems(['Forward','Reverse']);combo.setCurrentText('Reverse')
        self.assertEqual(combo.currentText(),'Reverse');self.assertEqual(combo.displayText(combo.currentText()),'倒放')
        combo.setProperty('translateChoices',False);combo.setCurrentText('Forward')
        self.assertEqual(combo.displayText(combo.currentText()),'Forward')
        table=QTableWidget(0,1);table.setHorizontalHeaderLabels(['class'])
        self.assertEqual(table.horizontalHeaderItem(0).text(),'class')
        table.show();combo.show();self.app.processEvents();table.grab();combo.grab()
        table.close();combo.close()

    def test_external_language_choices_cycle_in_dropdown_order_with_alt_l(self):
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            translations = root / 'translations'
            translations.mkdir()
            (translations/'fr_FR.json').write_text('[{},{"Preview":"Aperçu","Save {v0}":"Enregistrer {wrong}"}]', encoding='utf-8')
            (translations/'zh_CN.json').write_text('[{"name":"中文测试"},{"Preview":"预览"}]', encoding='utf-8-sig')
            (translations/'broken.json').write_text('{', encoding='utf-8')
            (translations/'languages.json').write_text('{"order":["zh_CN","fr_FR","en"]}', encoding='utf-8')
            internal = root / '_internal' / 'translations'
            internal.mkdir(parents=True)
            (internal/'de_DE.json').write_text('[{},{"Preview":"Vorschau"}]', encoding='utf-8')
            install(self.app, 'en')
            with patch('app.i18n.bundled_binary_root', return_value=root), \
                 fixtures.SettingsRoundtripTests.window(self, root/'settings.ini') as w:
                self.assertEqual(w.language_combo.count(), 1)
                w.show()
                self.app.setActiveWindow(w)
                self.app.processEvents()
                w.language_combo.showPopup()
                w.language_combo.hidePopup()
                self.assertEqual([w.language_combo.itemData(i) for i in range(w.language_combo.count())],
                                 ['zh_CN','fr_FR','en'])
                self.assertEqual(w.language_combo.itemText(0), '中文测试')
                for code, text in [('zh_CN','预览'), ('fr_FR','Aperçu'), ('en','Preview')]:
                    QTest.keyClick(w, Qt.Key_L, Qt.AltModifier)
                    self.assertEqual(w.language_combo.currentData(), code)
                    self.assertEqual(w.swap_preview_btn.text(), text)
                    self.assertEqual(tr('Save {v0}', v0=3), 'Save 3')

    def test_language_order_appends_new_catalogues_and_reuses_persisted_validation(self):
        from app.i18n import available_languages
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            translations = root/'translations'
            translations.mkdir()
            index = translations/'languages.json'
            index.write_text('{"order":["zh_CN","en"]}', encoding='utf-8')
            catalogue = translations/'zh_CN.json'
            catalogue.write_text('[{"name":"中文","translator":{"team":["A"]}},{"Preview":"预览"}]', encoding='utf-8')
            (translations/'fr_FR.json').write_text('[{},{"Preview":"Aperçu"}]', encoding='utf-8')
            (translations/'bad.json').write_text('{"Preview":"Flat catalogue"}', encoding='utf-8')
            with patch('app.i18n.bundled_binary_root', return_value=root):
                first = available_languages()
                self.assertEqual([code for code, _ in first], ['zh_CN','en','fr_FR'])
                self.assertEqual(first[0], ('zh_CN','中文'))
                saved = json.loads(index.read_text(encoding='utf-8-sig'))
                self.assertEqual(saved['validation_version'], 1)
                self.assertFalse(saved['validation']['bad']['valid'])
                saved['order'] = ['fr_FR','zh_CN','en','bad']
                index.write_text(json.dumps(saved), encoding='utf-8-sig')
                with patch('app.i18n._read_catalogue', side_effect=AssertionError('Unchanged catalogue revalidated')):
                    self.assertEqual(available_languages(), [first[2],first[0],first[1]])
                catalogue.write_text('[{"name":"新的中文名称"},{"Preview":"预览"}]', encoding='utf-8')
                self.assertEqual(available_languages()[1], ('zh_CN','新的中文名称'))
                refreshed = json.loads(index.read_text(encoding='utf-8-sig'))
                self.assertNotEqual(refreshed['validation']['zh_CN']['sha256'], saved['validation']['zh_CN']['sha256'])

    def test_startup_loads_only_configured_language_and_caches_validation(self):
        from app.i18n import parse_catalogue
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            languages = root/'translations'
            languages.mkdir()
            (languages/'fr_FR.json').write_text('[{},{"Preview":"Aperçu"}]', encoding='utf-8')
            (languages/'bad.json').write_text('{', encoding='utf-8')
            settings = QSettings(str(root/'settings.ini'), QSettings.IniFormat)
            with patch('app.config.SETTINGS_INI_PATH', root/'settings.ini'), \
                 patch('app.i18n.bundled_binary_root', return_value=root), \
                 patch('app.i18n.catalogue_paths', side_effect=AssertionError('Startup scanned the language folder')), \
                 patch('app.i18n.parse_catalogue', wraps=parse_catalogue) as parse:
                install(self.app)
                parse.assert_not_called()
                settings.setValue('ui/language', 'fr_FR')
                settings.sync()
                install(self.app)
                self.assertEqual(tr('Preview'), 'Aperçu')
                install(self.app)
                parse.assert_called_once()
                for language in ('bad', 'missing'):
                    settings.setValue('ui/language', language)
                    settings.sync()
                    install(self.app)
                    self.assertEqual(self.app._reviewer_language, 'en')
                    self.assertIn(language, self.app._reviewer_language_error)
                    self.assertEqual(tr('Preview'), 'Preview')

    def test_browse_copies_and_selects_valid_language_and_rejects_invalid_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'fr_FR.json'
            destination = root / 'translations' / source.name
            source.write_text('[{},{"Preview":"Aperçu","Save {v0}":"Enregistrer {wrong}"}]', encoding='utf-8')
            with patch('app.i18n.bundled_binary_root', return_value=root), \
                 fixtures.SettingsRoundtripTests.window(self, root/'settings.ini') as window, \
                 patch('ui.data.display.get_open_file_name', return_value=(str(source), '')) as choose, \
                 patch('ui.data.display.QMessageBox.warning') as warn:
                window.language_browse_btn.click()
                choose.assert_called_once()
                self.assertEqual(destination.read_bytes(), source.read_bytes())
                self.assertEqual(window.language_combo.currentData(), 'fr_FR')
                self.assertEqual(window.swap_preview_btn.text(), 'Aperçu')
                self.assertEqual(tr('Save {v0}', v0=3), 'Save 3')
                warn.assert_not_called()

                installed = destination.read_bytes()
                source.write_text('[{},{"Preview":" "}]', encoding='utf-8')
                window.language_browse_btn.click()
                warn.assert_called_once()
                self.assertEqual(destination.read_bytes(), installed)
                self.assertEqual(window.language_combo.currentData(), 'fr_FR')

                destination.write_text('{', encoding='utf-8')
                window.apply_ui_language()
                self.assertEqual(window.language_combo.currentData(), 'en')
                self.assertEqual(window.language_combo.count(), 1)
                self.assertEqual(window.swap_preview_btn.text(), 'Preview')

    def test_chinese_pages_saved_language_and_timeline_tooltip(self):
        install(self.app,'zh_CN')
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            self.assertIn('显示设置',[w.tabs.tabText(i) for i in range(w.tabs.count())])
            self.assertEqual(w.swap_preview_btn.text(),'预览')
            self.assertEqual(w.hud_settings()['frame']['text'].format(frame=2,total=5),'帧 2/5')
            self.assertEqual(w.tracking_controller.panel.class_name.itemText(0),w.class_names[0])
            w.language_combo.setCurrentIndex(w.language_combo.findData('zh_CN'))
            w.settings_scope_combo.setCurrentText('Others');w.save_display_settings()
            self.assertEqual(w.settings.value('ui/language'),'zh_CN')
            w.language_combo.setCurrentIndex(0);w.load_display_settings_from_ini()
            self.assertEqual(w.language_combo.currentData(),'zh_CN')
            event=QHelpEvent(QEvent.Type.ToolTip,QPoint(5,5),QPoint(5,5))
            self.assertTrue(w.slider.event(event))
            w.show();self.app.processEvents();w.grab()

    def test_translated_review_status_and_preview_tabs_preserve_identity(self):
        from ui.review_queue import ReviewQueue
        from core.reviewer_core import EditCommand
        install(self.app,'zh_CN')
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            source=Path(folder)/'data.sqlite';source.touch()
            target=dict(annotation_file=str(source),start_frame=1,end_frame=2,track_id=1,status='corrected',phase='baseline')
            queue=ReviewQueue(w,None,target=target);queue.initial_jump.stop()
            self.assertEqual(queue.table.item(0,4).text(),'已修正')
            self.assertEqual(queue.rows[0]['status'],'corrected');queue.close()
            text=w.session.preview_command(EditCommand('set_window',dict(start_frame=2)),translate=tr)
            self.assertIn('分析窗口',text)
            lab=w.inference_ui.lab;lab.view='Raw'
            labels=[w.tabs.tabText(i) for i in range(w.tabs.count())]
            with patch.object(lab,'active',return_value=True):lab.sync_preview_ui()
            self.assertEqual(w.tabs.tabText(4),'显示设置')
            self.assertFalse(w.tabs.isTabEnabled(3))
            self.assertNotIn('(Review)',w.tabs.tabText(0))
            with patch.object(lab,'active',return_value=False):lab.sync_preview_ui()
            self.assertEqual([w.tabs.tabText(i) for i in range(w.tabs.count())],labels)
            self.assertTrue(w.tabs.isTabEnabled(3))

    def test_chinese_ui_never_rewrites_user_values_or_setting_tokens(self):
        import pandas as pd
        from ui.class_catalog import apply_classes
        install(self.app,'zh_CN')
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            self.assertEqual(w.before_style_edit.currentText(),'solid')
            w.session.working_info_points={'review_notes':'Forward'}
            w.update_marker_table()
            self.assertEqual(w.marker_table.item(0, w._marker_columns.index('review_notes')).text(),'Forward')
            apply_classes(w,{0:'Forward',1:'Fixed'})
            self.assertEqual(w.class_combo.itemText(0),'Forward')
            self.assertEqual(w.class_combo.displayText('Fixed'),'Fixed')
            w.session.base_df=pd.DataFrame([dict(frame=1,track_id=7,x=10,y=20,w=4,h=6,**{'class':'Forward'})])
            w.session.rebuild();w.update_ids_table()
            self.assertEqual(w.ids_tables['forward'].item(0,0).text(),w.session.working_df['class'].iloc[0])
            w.settings_scope_combo.setCurrentText('All');w.save_display_settings()
            self.assertEqual(w.settings.value('display/trail_before_style'),'solid')
            self.assertEqual(w.settings.value('classes/1'),'Fixed')

    def test_user_event_names_and_verification_questions_stay_untranslated(self):
        install(self.app,'zh_CN')
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            w.event_types[0]['name']='Preview'
            w.refresh_event_type_controls()
            self.assertEqual(w.info_event_type_combo.currentText(),'Preview')
            self.assertEqual(w.info_event_type_combo.displayText('Preview'),'Preview')
            self.assertEqual(w.info_event_type_combo.toolTip(),'Preview')
            w.verification_types=[dict(key='custom_check',question='Preview',enabled=True,column='',sync=False)]
            def reject(dialog):
                checks=dialog.findChildren(QCheckBox)
                self.assertEqual(len(checks),1)
                labels=[label for label in dialog.findChildren(QLabel) if label.accessibleName()=='Preview']
                self.assertEqual(len(labels),1)
                self.assertEqual(labels[0].toolTip(),'Preview')
                return QDialog.DialogCode.Rejected
            with patch.object(QDialog,'exec',new=reject):
                self.assertFalse(w.show_review_verification_dialog())
            item=w.verify_types_table.item(0,2)
            item.setText('Preview')
            self.assertEqual(item.toolTip(),'Preview')

    def test_color_and_gpu_choices_return_to_english_and_show_resolved_auto(self):
        from ui.color_settings import ColorControls
        from types import SimpleNamespace
        from PySide6.QtWidgets import QLineEdit
        install(self.app,'zh_CN')
        main=SimpleNamespace(session=SimpleNamespace(video_path=Path('video.mp4')),
            decoder_ffprobe_edit=QLineEdit(),decoder_ffmpeg_edit=QLineEdit())
        controls=ColorControls(main)
        controls.applied_values=controls.values()
        with patch('media.decoding.video_color_metadata',return_value=dict(width=1920,height=1080,pix_fmt='yuv420p')):
            controls.refresh_info()
        install(self.app,'en')
        self.assertEqual(controls.source.displayText(controls.source.currentText()),'Auto (BT.709)')
        self.assertEqual(controls.levels.displayText(controls.levels.currentText()),'Auto (Limited)')
        self.assertEqual(controls.hdr.displayText(controls.hdr.currentText()),'Auto → SDR (SDR)')
        self.assertIn('inferred',controls.info.toolTip())
        self.assertFalse(any('\u4e00'<=c<='\u9fff' for c in controls.info.text()+controls.info.toolTip()))
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            for language in ('zh_CN','en'):
                install(self.app,language);w.refresh_auto_choices()
            self.assertEqual(w.render_gpu_combo.itemText(0),'Auto')
            self.assertTrue(w.render_gpu_combo.displayText('Auto').startswith('Auto ('))
            for combo in (w.color_controls.source,w.color_controls.levels,w.color_controls.hdr,w.render_gpu_combo):
                for i in range(combo.count()):
                    self.assertFalse(any('\u4e00'<=c<='\u9fff' for c in combo.displayText(combo.itemText(i))))
        controls.deleteLater()

    def test_domain_terms_and_dynamic_scale_status(self):
        install(self.app,'zh_CN')
        for source,chinese in [('Profiler','性能'),('Camera','视野'),('Display','显示设置'),
                ('Annotation:','标注文件：'),('Inference','推理'),('Demonstrate:','演示视频：'),('Trail','拖尾'),
                ('Trail before','轨迹（已经过）'),('Trail after','轨迹（将来）'),
                ('Metric grid','定标网格'),('Manual traj','手工轨迹'),('Compact bindings','合并连续相同匹配')]:
            self.assertEqual(tr(source),chinese)
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            w.update_scale_status_labels()
            self.assertTrue(w.scale_rank_label.text().startswith('证据：绝对尺度'))
            combo = w.scale_role_combo
            for language, expected in [('zh_CN', '方向尺'), ('en', 'Direction'), ('zh_CN', '方向尺')]:
                install(self.app, language)
                self.assertEqual(combo.displayText(combo.itemText(1)), expected)
            self.assertEqual(w.marker_table.rowCount(), 3)
            self.assertEqual(tr(w.marker_table.verticalHeaderItem(2).text()), '备注')
            self.assertEqual(tr('Direction'), '方向')
            self.assertIn('x_positive', w._marker_columns)
            self.assertIn('y_positive', w._marker_columns)
            self.assertEqual(w.scale_guide_btn.text(), '标定建议')

    def test_verification_type_labels_and_all_header_tips_are_chinese(self):
        install(self.app,'zh_CN')
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            table=w.verify_types_table
            self.assertEqual(tr(table.horizontalHeaderItem(5).text()),'输入类型')
            self.assertEqual(table.cellWidget(0,5).displayText('dropdown'),'下拉框')
            self.assertEqual(tr('Not reviewed'),'未核验')
            for i in range(table.columnCount()):
                tip=table.horizontalHeaderItem(i).toolTip()
                self.assertTrue(any('\u4e00'<=c<='\u9fff' for c in tip),tip)

    def test_live_language_switch_preserves_document_drafts_modes_and_user_values(self):
        import pandas as pd
        from PySide6.QtTest import QSignalSpy
        from ui.class_catalog import apply_classes
        install(self.app,'en')
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            apply_classes(w,{0:'Forward',1:'Fixed'})
            w.session.base_df=pd.DataFrame([dict(frame=f,track_id=7,x=10,y=20,w=4,h=6,**{'class':'Forward'}) for f in range(1,4)])
            w.session.rebuild();w.refresh_bounds()
            w.current_frame=2;w.frame_spin.setValue(2)
            w.selected_track_ids={7};w.active_track_id=7
            w.id_edit.setText('7');w.range_edit.setText('1-3')
            w.merge_target_edit.setText('7');w.merge_source_edit.setText('8, 9')
            w.session.working_info_points={'review_notes':'Forward'};w.update_marker_table()
            w.event_types[0]['name']='Preview';w.refresh_event_type_controls()
            w.edit_tabs.setCurrentWidget(w.markers_tab_widget)
            session,df=w.session,w.session.working_df
            tab=w.edit_tabs.currentWidget()
            spy=QSignalSpy(w.id_edit.textChanged)
            path=Path(w.settings.fileName());w.settings.sync();before=path.read_bytes()
            w.reload_language_choices('en')
            for locale,preview,compact,target in [('zh_CN','预览','精简保存','仅目标段'),('en','Preview','Compact save','Target only')]:
                index=w.language_combo.findData(locale)
                w.language_combo.setCurrentIndex(index);w.language_combo.activated.emit(index)
                self.app.processEvents()
                self.assertEqual(w.swap_preview_btn.text(),preview)
                self.assertEqual(w.compact_save_check.text(),compact)
                self.assertEqual(w.save_target_only_check.text(),target)
                self.assertIs(w.session,session);self.assertIs(w.session.working_df,df)
                self.assertIs(w.edit_tabs.currentWidget(),tab)
                self.assertEqual(w.current_frame,2);self.assertEqual(w.frame_spin.value(),2)
                self.assertEqual(w.selected_track_ids,{7})
                self.assertEqual((w.id_edit.text(),w.range_edit.text(),w.merge_target_edit.text(),w.merge_source_edit.text()),('7','1-3','7','8, 9'))
                self.assertEqual(w.marker_table.item(0, w._marker_columns.index('review_notes')).text(),'Forward')
                self.assertEqual(w.class_combo.itemText(0),'Forward')
                self.assertEqual(w.info_event_type_combo.displayText('Preview'),'Preview')
                self.assertEqual(w.before_style_edit.currentText(),'solid')
            self.assertEqual(spy.count(),0)
            w.settings.sync();self.assertEqual(path.read_bytes(),before,'Language applies without silently saving the other drafts')

    def test_open_export_dialog_refreshes_labels_and_actions(self):
        from PySide6.QtWidgets import QFormLayout
        from ui.file_dialogs import ExportSettingsDialog
        with tempfile.TemporaryDirectory() as folder:
            install(self.app,'en')
            dialog=ExportSettingsDialog(QSettings(str(Path(folder)/'settings.ini'),QSettings.IniFormat))
            dialog.show()
            form=dialog.findChild(QFormLayout)
            dialog.range_edit.insert('1-2，4')
            dialog.ffmpeg_edit.setText('D:/文件，路径')
            for language in ('zh_CN','en','zh_CN'):
                install(self.app,language)
                self.app.processEvents()
                self.assertEqual(form.labelForField(dialog.quality_spin).text(), tr('Quality:'))
                self.assertEqual(form.labelForField(dialog.output_fps).text(), tr('Output FPS'))
                self.assertEqual(dialog.time_policy.itemText(1),tr('Constant frame rate'))
                self.assertEqual(dialog.scan_mode.itemText(0),tr('Progressive'))
                self.assertEqual(dialog.windowTitle(),tr('Export settings'))
                self.assertIn(tr('Export'),[b.text() for b in dialog.buttons.buttons()])
                self.assertEqual(dialog.save_btn.text(),tr('Save'))
                self.assertEqual(dialog.range_edit.text(),'1-2, 4')
                self.assertEqual(dialog.ffmpeg_edit.text(),'D:/文件，路径')
            dialog.close()

    def test_export_summary_updates_its_nested_overlay_names(self):
        with tempfile.TemporaryDirectory() as folder, fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            install(self.app,'en')
            w.trail_before_check.setChecked(True)
            w.before_trail_simple_check.setChecked(True)
            w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
            self.assertIn('Trail Before (simple)',w.file_demo_info_label.text())
            install(self.app,'zh_CN')
            self.assertIn('叠加层：',w.file_demo_info_label.text())
            self.assertIn('轨迹（已经过，单色）',w.file_demo_info_label.text())
            install(self.app,'en')
            self.assertIn('Trail Before (simple)',w.file_demo_info_label.text())

    def test_live_review_queue_status_context_and_dock_title(self):
        from ui.review_queue import ReviewQueue
        install(self.app,'en')
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            source=Path(folder)/'data.sqlite';source.touch()
            target=dict(annotation_file=str(source),start_frame=1,end_frame=2,track_id=1,status='corrected',phase='baseline')
            queue=ReviewQueue(w,None,target=target);queue.initial_jump.stop();queue.select_current_row()
            for locale,status,title in [('zh_CN','已修正','核验列表'),('en','Fixed','Review queue')]:
                install(self.app,locale)
                self.assertEqual(queue.table.item(0,4).text(),status)
                self.assertEqual(queue.table.item(0,4).toolTip(),status)
                self.assertEqual(queue.windowTitle(),title)
                self.assertEqual(queue.rows[0]['status'],'corrected')
                self.assertEqual(queue.table.currentRow(),0)
            queue.close()

    def test_live_bindings_survive_replaced_headers_and_do_not_restore_expired_status(self):
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QTableWidgetItem
        from ui.widgets import QLabel as LiveLabel,QLineEdit,QStatusBar,QTabWidget
        install(self.app,'en')
        table=QTableWidget(0,1);table.setHorizontalHeaderLabels([tr('Preview')])
        field=QLineEdit();field.setText('user text');field.setPlaceholderText(tr('Optional review notes'))
        status=QStatusBar();status.showMessage(tr('Preview'),1)
        tabs=QTabWidget();page=QLabel();tabs.addTab(page,tr('Display'));saved=tabs.tabText(0)
        table.setHorizontalHeaderItem(0,QTableWidgetItem('User header'))
        QTest.qWait(30)
        install(self.app,'zh_CN')
        self.assertEqual(field.text(),'user text')
        self.assertEqual(field.placeholderText(),tr('Optional review notes'))
        self.assertEqual(table.horizontalHeaderItem(0).text(),'User header')
        self.assertEqual(status.currentMessage(),'')
        tabs.setTabText(0,saved);self.assertEqual(tabs.tabText(0),'显示设置')
        label=LiveLabel(saved);self.assertEqual(label.text(),'显示设置','Cached UI text uses the active language when reused')
        tabs.removeTab(0);page.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        install(self.app,'en')
        for widget in (table,field,status,tabs,label):widget.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)

    def test_translated_text_serializes_as_snapshot_for_history_and_render_workers(self):
        import copy,pickle
        text=tr('Frames {v0}',v0=2)
        self.assertIs(type(copy.deepcopy(text)),str)
        self.assertIs(type(pickle.loads(pickle.dumps(text))),str)


if __name__=='__main__':unittest.main()
