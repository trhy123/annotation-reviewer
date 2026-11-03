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
from PySide6.QtWidgets import QApplication,QLabel,QPushButton
from app.i18n import install,tr
from ui.widgets import QComboBox,QTableWidget
import test_settings_roundtrip as fixtures


class LanguageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def tearDown(self):install(self.app,'en')

    def test_external_catalogue_preserves_format_fields(self):
        messages=json.loads((Path(__file__).parents[1]/'translations/zh_CN.json').read_text(encoding='utf-8'))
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

    def test_chinese_pages_restart_setting_and_timeline_tooltip(self):
        install(self.app,'zh_CN')
        with tempfile.TemporaryDirectory() as folder,fixtures.SettingsRoundtripTests.window(self,Path(folder)/'settings.ini') as w:
            self.assertIn('显示',[w.tabs.tabText(i) for i in range(w.tabs.count())])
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
            target=dict(detection_file='data.sqlite',start_frame=1,end_frame=2,track_id=1,status='corrected',phase='baseline')
            queue=ReviewQueue(w,None,target=target);queue.initial_jump.stop()
            self.assertEqual(queue.table.item(0,4).text(),'已修正')
            self.assertEqual(queue.rows[0]['status'],'corrected');queue.close()
            text=w.session.preview_command(EditCommand('set_window',dict(start_frame=2)),translate=tr)
            self.assertIn('分析窗口',text)
            lab=w.detection_ui.lab;lab.view='Raw'
            labels=[w.tabs.tabText(i) for i in range(w.tabs.count())]
            with patch.object(lab,'active',return_value=True):lab.sync_preview_ui()
            self.assertEqual(w.tabs.tabText(4),'显示')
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
            w.update_point_buttons()
            self.assertEqual(w.review_notes_edit.text(),'Forward')
            apply_classes(w,{0:'Forward',1:'Fixed'})
            self.assertEqual(w.class_combo.itemText(0),'Forward')
            self.assertEqual(w.class_combo.displayText('Fixed'),'Fixed')
            w.session.base_df=pd.DataFrame([dict(frame=1,track_id=7,x=10,y=20,w=4,h=6,**{'class':'Forward'})])
            w.session.rebuild();w.update_ids_table()
            self.assertEqual(w.ids_tables['forward'].item(0,0).text(),w.session.working_df['class'].iloc[0])
            w.settings_scope_combo.setCurrentText('All');w.save_display_settings()
            self.assertEqual(w.settings.value('display/trail_before_style'),'solid')
            self.assertEqual(w.settings.value('classes/1'),'Fixed')


if __name__=='__main__':unittest.main()
