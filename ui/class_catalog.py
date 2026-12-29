"""Editable model-number/class mapping shared by settings and annotation loading."""
from app.i18n import tr
from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QWidget, QHBoxLayout, QVBoxLayout, QTableWidgetItem, QAbstractItemView, QMessageBox, QSizePolicy, QApplication
from ui.widgets import QPushButton
from ui.widgets import QTableWidget
from core.class_catalog import load_class_catalog, validate_classes


def set_class_choice_tips(window,combo):
    for index in range(combo.count()):
        combo.setItemData(index,window.class_tips.get(combo.itemText(index),''),Qt.ItemDataRole.ToolTipRole)


def class_palette(settings):
    from urllib.parse import unquote
    palette = {}
    for key in settings.allKeys():
        if key.startswith('class_colors/'):
            color = QColor(str(settings.value(key)))
            if color.isValid():
                palette[unquote(key.split('/',1)[1]).casefold()] = color.getRgb()[:3]
    return palette


def apply_classes(window, classes, tips=None, colors=None):
    classes = validate_classes(classes.items())
    if tips is None:
        tips={number:window.class_tips.get(name,'') for number,name in window.model_class_names.items()}
    renamed = {name.casefold():classes[number] for number,name in window.model_class_names.items() if number in classes}
    names = {name.casefold():name for name in classes.values()}
    groups = []
    for _key, group in window.id_class_groups:
        kept = tuple(dict.fromkeys(renamed.get(name.casefold(),name) for name in group
                    if renamed.get(name.casefold(),name).casefold() in names))
        if kept:groups.append(kept)
    used = {name.casefold() for group in groups for name in group}
    groups.extend((name,) for name in classes.values() if name.casefold() not in used)
    window.settings.remove('classes');window.settings.remove('id_groups');window.settings.remove('class_tips')
    for number,name in classes.items():window.settings.setValue(f'classes/{number}',name)
    for number in classes:
        if str(tips.get(number,'')).strip():window.settings.setValue(f'class_tips/{number}',str(tips[number]).strip())
    for number,group in enumerate(groups,1):window.settings.setValue(f'id_groups/{number}',','.join(group))
    if colors is not None:
        from urllib.parse import quote
        for number,name in classes.items():
            window.settings.setValue('class_colors/'+quote(name.casefold(),safe=''),colors[number])
    window.settings.sync()
    window.class_colors = class_palette(window.settings)
    window.model_class_names,window.id_class_groups = load_class_catalog(window.settings.fileName())
    window.class_names = tuple(window.model_class_names.values())
    window.class_tips={name:str(tips.get(number,'')) for number,name in window.model_class_names.items()}
    controls = [window.class_combo,window.add_class_combo,window.tracking_controller.panel.class_name]
    for combo in controls:
        previous=combo.currentText()
        with QSignalBlocker(combo):
            combo.clear();combo.addItems(window.class_names)
            set_class_choice_tips(window,combo)
            if previous in window.class_names:combo.setCurrentText(previous)
            elif combo.isEditable():combo.setEditText('')
    window.rebuild_ids_class_tables()
    window.class_catalog_editor.reload()
    window.update_selected_info()
    window.refresh_display()


class ClassCatalogEditor(QWidget):
    def __init__(self, window):
        super().__init__(window);self.host=window
        layout=QHBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(4)
        self.table=QTableWidget(4,0)
        self.table.horizontalHeader().hide()
        self.table.setVerticalHeaderLabels([tr('Model ID'),tr('Class'),tr('Tip'),tr('Color')])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectColumns)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setMinimumWidth(0);self.table.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        height=self.table.fontMetrics().height()+10
        self.table.verticalHeader().setDefaultSectionSize(height)
        self.table.setFixedHeight(4*height+self.table.horizontalScrollBar().sizeHint().height()+4)
        layout.addWidget(self.table,1)
        controls=QVBoxLayout();controls.setSpacing(2);layout.addLayout(controls)
        self.edit=QPushButton(tr('Edit'));self.edit.setCheckable(True);self.edit.clicked.connect(self.edit_clicked)
        self.add=QPushButton(tr('Add'));self.add.clicked.connect(self.add_column)
        self.remove=QPushButton(tr('Remove'));self.remove.clicked.connect(self.remove_columns)
        controls.addWidget(self.edit);controls.addWidget(self.add);controls.addWidget(self.remove)
        self.reload()

    def color_cell(self, column, name):
        button = QPushButton()
        def show_color(color):
            button.setProperty('classColor',color.name())
            button.setToolTip(color.name())
            button.setStyleSheet('QPushButton { background-color: '+color.name()+'; border: 1px solid #888; }')
        def choose():
            color = QColorDialog.getColor(QColor(button.property('classColor')),self,tr('Color'))
            if color.isValid():
                show_color(color)
        show_color(QColor(*self.host.class_colors.get(name.casefold(),(255,255,255))))
        button.clicked.connect(choose)
        self.table.setCellWidget(3,column,button)

    def reload(self):
        self.table.setColumnCount(len(self.host.model_class_names))
        for column,(number,name) in enumerate(self.host.model_class_names.items()):
            self.table.setItem(0,column,QTableWidgetItem(str(number)))
            self.table.setItem(1,column,QTableWidgetItem(name))
            tip=self.host.class_tips.get(name,'')
            self.table.setItem(2,column,QTableWidgetItem(tip))
            for row in (1,2):self.table.item(row,column).setToolTip(tip or name)
            self.color_cell(column,name)
            self.table.setColumnWidth(column,90)
        self.edit.setChecked(False);self.set_editing(False)

    def set_editing(self, active):
        self.edit.setText(tr('Apply' if active else 'Edit'))
        for column in range(self.table.columnCount()):
            self.table.cellWidget(3,column).setEnabled(active)
        self.add.setEnabled(active);self.remove.setEnabled(active)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked|QAbstractItemView.EditTrigger.EditKeyPressed
                                  if active else QAbstractItemView.EditTrigger.NoEditTriggers)

    def edit_clicked(self, active):
        if active:self.set_editing(True);return
        editor=QApplication.focusWidget()
        if self.table.state()==QAbstractItemView.State.EditingState and editor is not None and self.table.isAncestorOf(editor):
            self.table.commitData(editor)
        try:
            items=[(self.table.item(0,i).text(),self.table.item(1,i).text()) for i in range(self.table.columnCount())]
            tips={int(self.table.item(0,i).text()):self.table.item(2,i).text() for i in range(self.table.columnCount())}
            colors = {int(self.table.item(0,i).text()):self.table.cellWidget(3,i).property('classColor')
                      for i in range(self.table.columnCount())}
            apply_classes(self.host,validate_classes(items),tips,colors)
        except ValueError as exc:
            self.edit.setChecked(True);QMessageBox.warning(self,tr('Classes'),tr(str(exc)))

    def add_column(self):
        used={self.table.item(0,i).text() for i in range(self.table.columnCount())}
        number=next(n for n in range(len(used)+1) if str(n) not in used)
        column=self.table.columnCount();self.table.insertColumn(column)
        self.table.setItem(0,column,QTableWidgetItem(str(number)))
        self.table.setItem(1,column,QTableWidgetItem(f'class{number}'))
        self.table.setItem(2,column,QTableWidgetItem(''))
        self.color_cell(column,f'class{number}')
        self.table.setCurrentCell(1,column)

    def remove_columns(self):
        for column in sorted({index.column() for index in self.table.selectedIndexes()},reverse=True):
            self.table.removeColumn(column)
