"""Choose points by their model names. A projection edit never rewrites the skeleton."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QListWidget

from app.i18n import tr
from core.pose import decode
from ui.widgets import QComboBox, QDialog, QLabel, QPushButton


def node_choice(names):
    combo = QComboBox()
    combo.setProperty('translateChoices', False)
    for raw, label in names.items():
        combo.addItem(label, raw)
    return combo


class SwapPointsDialog(QDialog):
    def __init__(self, panel, row):
        super().__init__(panel)
        self.setWindowTitle(tr('Swap two points'))
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.panel = panel
        self.nodes = decode(row['pose_json'])['nodes']
        self.uid = str(row['_review_uid'])
        self.revision = panel.w.reviewer_api.revision()
        labels = panel.labels(decode(row['pose_json']))
        self.first = node_choice(labels)
        self.second = node_choice(labels)
        self.first.setCurrentIndex(self.first.findData(panel.node.currentData()))
        self.second.setPlaceholderText(tr('Choose another point'))
        self.second.setCurrentIndex(-1)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.swap = QPushButton(tr('Swap points'))
        self.cancel = QPushButton(tr('Cancel'))
        self.cancel.clicked.connect(self.reject)
        self.swap.clicked.connect(self.accept)
        self.first.currentIndexChanged.connect(self.preview)
        self.second.currentIndexChanged.connect(self.preview)
        self.finished.connect(self.finish)
        grid = QGridLayout(self)
        grid.setColumnStretch(1, 1)
        grid.addWidget(QLabel('A'), 0, 0)
        grid.addWidget(self.first, 0, 1)
        grid.addWidget(QLabel('B'), 1, 0)
        grid.addWidget(self.second, 1, 1)
        grid.addWidget(self.hint, 2, 0, 1, 3)
        grid.addWidget(self.cancel, 0, 2)
        grid.addWidget(self.swap, 1, 2)
        self.resize(400, 140)
        self.preview()

    def preview(self):
        a, b = self.first.currentData(), self.second.currentData()
        self.panel.highlight = (self.uid, a, b)
        self.panel.w.canvas.update()
        valid = False
        if not b or a == b:
            text = tr('Choose two different points on the same instance.')
        elif self.nodes[a].get('locked') or self.nodes[b].get('locked'):
            text = tr('Unlock both points before swapping.')
        elif self.nodes[a]['x'] is None and self.nodes[b]['x'] is None:
            text = tr('Both points are missing.')
        else:
            valid = True
            text = tr('Exchange positions and visibility on this frame. Names, styles and connections stay fixed.')
            if self.nodes[a]['x'] is None or self.nodes[b]['x'] is None:
                text = tr('One point is missing. Its partner will become missing after the swap.')
        self.hint.setText(text)
        self.swap.setEnabled(valid)

    def finish(self, result):
        self.panel.highlight = None
        self.panel.w.canvas.update()
        if result == QDialog.Accepted:
            self.panel.submit(self.uid, self.first.currentData(), 'swap', self.revision,
                              other_node=self.second.currentData())


class PoseLinksDialog(QDialog):
    """Display-only edges and optional direction for this set of keypoint names."""
    def __init__(self, panel, pose):
        super().__init__(panel.w)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(tr('Skeleton and direction'))
        self.panel, self.pose = panel, pose
        self.labels = panel.labels(pose)
        self.first = node_choice(self.labels)
        self.second = node_choice(self.labels)
        self.second.setCurrentIndex(1)
        self.edges = QListWidget()
        self.arrow = QLabel()
        self.add = QPushButton(tr('Add link'))
        self.remove = QPushButton(tr('Remove link'))
        self.set_arrow = QPushButton(tr('Set direction'))
        self.clear_arrow = QPushButton(tr('No direction'))
        self.reset = QPushButton(tr('Model defaults'))
        self.save = QPushButton(tr('Apply'))
        self.cancel = QPushButton(tr('Cancel'))
        self.add.clicked.connect(self.add_link)
        self.remove.clicked.connect(self.remove_link)
        self.set_arrow.clicked.connect(self.set_direction)
        self.clear_arrow.clicked.connect(lambda: self.direction([]))
        self.reset.clicked.connect(lambda: self.populate(*panel.default_links(pose)))
        self.cancel.clicked.connect(self.reject)
        self.save.clicked.connect(self.apply)
        grid = QGridLayout(self)
        hint = QLabel(tr('Display only. Add links in any order. Select the start and end of the direction arrow.'))
        hint.setWordWrap(True)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        grid.addWidget(hint, 0, 0, 1, 3)
        grid.addWidget(self.first, 1, 0)
        grid.addWidget(QLabel('→'), 1, 1)
        grid.addWidget(self.second, 1, 2)
        grid.addWidget(self.add, 2, 0)
        grid.addWidget(self.remove, 2, 2)
        grid.addWidget(self.edges, 3, 0, 1, 3)
        grid.addWidget(self.set_arrow, 4, 0)
        grid.addWidget(self.clear_arrow, 4, 2)
        grid.addWidget(self.arrow, 5, 0, 1, 3)
        grid.addWidget(self.reset, 6, 0, 1, 3)
        grid.addWidget(self.cancel, 7, 0)
        grid.addWidget(self.save, 7, 2)
        self.first.currentIndexChanged.connect(self.update_buttons)
        self.second.currentIndexChanged.connect(self.update_buttons)
        self.edges.currentRowChanged.connect(self.update_buttons)
        self.populate(*panel.links_for(pose))
        if self.axis:
            self.first.setCurrentIndex(self.first.findData(self.axis[0]))
            self.second.setCurrentIndex(self.second.findData(self.axis[1]))
        self.resize(430, 370)

    def pair(self):
        return [self.first.currentData(), self.second.currentData()]

    def populate(self, edges, arrow):
        self.links = list(map(list, edges))
        self.edges.clear()
        self.edges.addItems(['  —  '.join(self.labels.get(k,k) for k in edge) for edge in self.links])
        self.direction(arrow)
        self.update_buttons()

    def direction(self, arrow):
        self.axis = list(arrow)
        self.arrow.setText(tr('Direction')+'    '+' → '.join(self.labels[k] for k in arrow) if arrow else tr('No direction'))

    def update_buttons(self):
        pair = self.pair()
        self.set_arrow.setEnabled(pair[0] != pair[1])
        self.add.setEnabled(pair[0] != pair[1] and pair not in self.links and pair[::-1] not in self.links)
        self.remove.setEnabled(self.edges.currentRow() >= 0)

    def add_link(self):
        self.populate([*self.links, self.pair()], self.axis)

    def remove_link(self):
        self.links.pop(self.edges.currentRow())
        self.populate(self.links, self.axis)

    def set_direction(self):
        self.direction(self.pair())

    def apply(self):
        self.panel.save_links(self.pose, self.links, self.axis)
        self.accept()
