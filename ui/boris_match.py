"""Preview read-only BORIS behavior mappings and commit native events."""
from collections import Counter
from PySide6.QtCore import QItemSelection, QItemSelectionModel, QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidgetItem, QHeaderView, QAbstractItemView, QHBoxLayout, QVBoxLayout, QWidget

from app.i18n import tr
from core.boris import name_pattern, point_pairs, interval_event, new_events, matched_events
from ui.widgets import QComboBox, QDialog, QLabel, QLineEdit, QPushButton, QTableWidget, QTabWidget


class BorisMatchDialog(QDialog):
    def __init__(self,window):
        super().__init__(window)
        self.setWindowTitle(tr('Match BORIS'))
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.reviewer=window
        self.reference=window.boris_events()
        counts=Counter(e['type'] for e in self.reference)
        self.targets={}
        main=QVBoxLayout(self)
        self.tabs=QTabWidget()
        main.addWidget(self.tabs)
        direct=QWidget()
        self.tabs.addTab(direct,tr('By type'))
        self.tabs.addTab(self.pairing_page(),tr('Pair points'))
        layout=QVBoxLayout(direct)
        pattern_row=QHBoxLayout()
        self.mode=QComboBox()
        self.mode.add_translated_item(tr('Wildcard'),'glob')
        self.mode.add_translated_item(tr('Regular expression'),'regex')
        self.pattern=QLineEdit()
        self.pattern.setClearButtonEnabled(True)
        self.hits=QLabel()
        pattern_row.addWidget(QLabel(tr('Select by:')))
        pattern_row.addWidget(self.mode)
        pattern_row.addWidget(self.pattern,1)
        pattern_row.addWidget(self.hits)
        layout.addLayout(pattern_row)
        self.table=QTableWidget(len(counts),4)
        self.table.setHorizontalHeaderLabels([tr('BORIS behavior'),tr('Kind'),tr('Count'),tr('Event type')])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table)
        for event in self.reference:
            key=event['type']
            if key in self.targets:
                continue
            row=len(self.targets)
            kind=tr('Point event') if event['boris']['kind'].startswith('Point') else tr('State event')
            for col,value in enumerate((event['boris']['behavior'],kind,str(counts[key]))):
                self.table.setItem(row,col,QTableWidgetItem(value))
            combo=self.target_combo()
            self.targets[key]=combo
            self.table.setCellWidget(row,3,combo)
            combo.currentIndexChanged.connect(self.preview)
        tools=QHBoxLayout()
        self.target=self.target_combo()
        self.assign=QPushButton(tr('Assign to selected rows'))
        self.assign.clicked.connect(self.assign_rows)
        self.unload=QPushButton(tr('Unload reference'))
        self.unload.clicked.connect(self.unload_reference)
        tools.addWidget(self.target,1)
        tools.addWidget(self.assign)
        layout.addLayout(tools)
        controls=QHBoxLayout()
        self.summary=QLabel()
        self.apply=QPushButton(tr('Apply'))
        self.apply.clicked.connect(self.accept)
        cancel=QPushButton(tr('Cancel'))
        cancel.clicked.connect(self.reject)
        controls.addWidget(self.summary,1)
        controls.addWidget(self.unload)
        controls.addWidget(self.apply)
        controls.addWidget(cancel)
        main.addLayout(controls)
        self.tabs.currentChanged.connect(self.preview)
        self.resize(680,420)
        self.pattern.textChanged.connect(self.select_pattern)
        self.mode.currentIndexChanged.connect(self.select_pattern)
        self.invalid_pattern=False
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.select_pattern()

    def pairing_page(self):
        page=QWidget()
        layout=QVBoxLayout(page)
        setup=QHBoxLayout()
        self.pair_mode=QComboBox()
        self.pair_mode.add_translated_item(tr('Wildcard'),'glob')
        self.pair_mode.add_translated_item(tr('Regular expression'),'regex')
        self.pair_target=self.target_combo()
        setup.addWidget(QLabel(tr('Match by:')))
        setup.addWidget(self.pair_mode)
        setup.addWidget(QLabel(tr('Event type:')))
        setup.addWidget(self.pair_target,1)
        layout.addLayout(setup)
        fields=QHBoxLayout()
        self.start_pattern=QLineEdit()
        self.end_pattern=QLineEdit()
        for title,edit in ((tr('Start:'),self.start_pattern),(tr('End:'),self.end_pattern)):
            fields.addWidget(QLabel(title))
            fields.addWidget(edit,1)
            edit.textChanged.connect(self.preview)
        layout.addLayout(fields)
        hint=QLabel(tr('Pair point events with the same subject, modifier and captured values. Without captures, pair in time order.'))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.pair_table=QTableWidget(0,5)
        self.pair_table.setHorizontalHeaderLabels([tr('Subject'),tr('Modifier'),tr('Start event'),tr('End event'),tr('Frame range')])
        self.pair_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.pair_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.pair_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.pair_table)
        self.pair_mode.currentIndexChanged.connect(self.preview)
        self.pair_target.currentIndexChanged.connect(self.preview)
        return page

    def pair_preview(self):
        regex=self.pair_mode.currentData()=='regex'
        self.start_pattern.setPlaceholderText(r'T(\d+)-1' if regex else 'T*-1')
        self.end_pattern.setPlaceholderText(r'T(\d+)-2' if regex else 'T*-2')
        self.pair_table.setRowCount(0)
        start,end=self.start_pattern.text(),self.end_pattern.text()
        if not start or not end:
            self.summary.setText(tr('Enter both point event patterns.'))
            return []
        try:
            pairs,skipped=point_pairs(self.reference,start,end,regex)
        except ValueError as exc:
            self.summary.setText(tr(str(exc)))
            return []
        self.pair_table.setRowCount(len(pairs)+len(skipped))
        begins=name_pattern(start,regex)
        for i,(first,last) in enumerate(pairs+[(e,None) for e in skipped]):
            src=first['boris']
            if last:
                names=src['behavior'],last['boris']['behavior']
                span=f"{first['start']}–{last['end']}"
            else:
                names=(src['behavior'],'') if begins.fullmatch(src['behavior']) else ('',src['behavior'])
                span=tr('Skipped · {v0}',v0=first['start'])
            for j,text in enumerate((src['subject'],src['modifier'],*names,span)):
                item=QTableWidgetItem(str(text))
                if not last:
                    item.setForeground(QColor('#C56028'))
                self.pair_table.setItem(i,j,item)
        target=self.pair_target.currentData()
        intervals=[interval_event(a,b,target) for a,b in pairs] if target else []
        new=new_events(intervals,self.reviewer.normalized_info_events())
        self.summary.setText(tr('{v0} pairs · {v1} skipped points · {v2} new events',
                                v0=len(pairs),v1=len(skipped),v2=len(new)))
        return new

    def select_pattern(self):
        regex=self.mode.currentData()=='regex'
        self.pattern.setPlaceholderText(tr(r'Full name, e.g. T\d+-1') if regex else tr('Full name, e.g. T*-1'))
        text=self.pattern.text()
        self.table.clearSelection()
        self.invalid_pattern=False
        try:
            expression=name_pattern(text,regex)
        except ValueError:
            self.invalid_pattern=True
        if text and not self.invalid_pattern:
            selection=QItemSelection()
            model=self.table.model()
            for row in range(self.table.rowCount()):
                name=self.table.item(row,0).text()
                if expression.fullmatch(name):
                    selection.select(model.index(row,0),model.index(row,3))
            self.table.selectionModel().select(selection,QItemSelectionModel.Select)
            rows=self.table.selectionModel().selectedRows()
            if rows:
                self.table.scrollTo(rows[0])
        self.selection_changed()
        self.preview()

    def selection_changed(self):
        rows=self.table.selectionModel().selectedRows()
        n=sum(int(self.table.item(i.row(),2).text()) for i in rows)
        self.hits.setText(tr('Invalid regex') if self.invalid_pattern else
                          tr('{v0} types · {v1} events',v0=len(rows),v1=n))
        self.assign.setEnabled(bool(rows) and not self.invalid_pattern)

    def target_combo(self):
        combo=QComboBox()
        combo.setProperty('translateChoices',False)
        combo.addItem(tr('Skip'),'')
        for row in self.reviewer.event_types:
            if row['enabled']:
                combo.addItem(row['name']+' ('+row['key']+')',row['key'])
        return combo

    def assign_rows(self):
        targets=list(self.targets.values())
        for index in self.table.selectionModel().selectedRows():
            combo=targets[index.row()]
            with QSignalBlocker(combo):
                combo.setCurrentIndex(self.target.currentIndex())
        self.preview()

    def preview(self):
        if self.tabs.currentIndex()==1:
            new=self.pair_preview()
            self.apply.setEnabled(bool(new))
            return new
        mapping={k:combo.currentData() for k,combo in self.targets.items()}
        new=matched_events(self.reference,mapping,self.reviewer.normalized_info_events())
        self.summary.setText(tr('New events: {v0} / {v1}',v0=len(new),v1=len(self.reference)))
        self.apply.setEnabled(bool(new) and not self.invalid_pattern)
        return [] if self.invalid_pattern else new

    def unload_reference(self):
        if self.reference is self.reviewer.boris_events():
            self.reviewer.set_boris_reference([])
        self.reject()

    def accept(self):
        w=self.reviewer
        if self.reference is not w.boris_events():
            self.reject()
            return
        new=self.preview()
        if new and w.commit_info_events(w.normalized_info_events()+new,note='Match events'):
            w.info_events_table.clearSelection()
            super().accept()
