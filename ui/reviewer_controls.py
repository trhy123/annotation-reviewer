"""Discover and operate Reviewer widgets without moving the desktop pointer."""
import math
import secrets

from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QAction, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QLabel, QScrollArea, QAbstractButton, QSlider, QAbstractSpinBox, QApplication, QComboBox,
    QDialogButtonBox, QDoubleSpinBox, QFileDialog, QInputDialog, QLineEdit,
    QMessageBox, QPlainTextEdit, QSpinBox, QTabBar, QTableView, QTabWidget, QListWidget, QTreeWidget,
    QTextEdit, QWidget, QTableWidget, QCheckBox, QMenu, QDialog, QStackedWidget,
)
from shiboken6 import isValid

from ui.tracking_widgets import TemplatePreview
from ui.tables import DropVideoTableWidget

_WIDGETS = (QAction, QAbstractButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox,
            QSlider, QTabWidget, QTableView, QPlainTextEdit, QTextEdit, TemplatePreview, QListWidget, QTreeWidget)
_PRIVATE = (QFileDialog, QInputDialog, QMessageBox, QDialogButtonBox)


def review_question(window, title, text):
    """Explicitly expose only project workflow prompts to the local bridge."""
    box = QMessageBox(QMessageBox.Question, title, text, QMessageBox.Yes | QMessageBox.No, window)
    box.setProperty('reviewerPrompt', True)
    return box.exec()


def _detached_dialogs(window):
    # These Reviewer dialogs intentionally have no Qt parent on Windows.
    dialogs = (('clip', getattr(window,'clip_dialog',None)),
               ('script', getattr(window,'script_dialog',None)),
               ('postprocess', getattr(getattr(window, 'inference_ui', None), 'dialog', None)),
               ('export_progress', getattr(window, 'export_progress_dialog', None)))
    return {d: name for name, d in dialogs if d is not None and isValid(d)
            and d.isVisible() and not d.property('reviewerPrivate')}


def _prompt(window, dialog):
    if dialog.property('reviewerPrompt'):
        return True
    # A save receipt only has an acknowledgement. Other system prompts stay private.
    from app.i18n import tr
    return (isinstance(dialog,QMessageBox) and dialog.parentWidget() is window
            and dialog.icon()==QMessageBox.Information and dialog.standardButtons()==QMessageBox.Ok
            and dialog.windowTitle()==tr('Saved'))


def review_surface(window, layer, target=None):
    if layer == 'window':
        return window
    dialog = QApplication.activeModalWidget()
    if target is not None:
        if not isinstance(target,QWidget) or not target.isVisible() or dialog and target.window() is not dialog:
            raise ValueError('Choose an available dialog control.')
        dialog = target.window()
    if dialog is None:
        dialog = QApplication.activeWindow()
        if dialog is None or dialog is window:
            available = [d for d in window.findChildren(QDialog) if d.isVisible() and d.isWindow()]
            available.extend(_detached_dialogs(window))
            if len(available)==1:
                dialog = available[0]
    if (not isinstance(dialog, QDialog) or dialog is window
            or not dialog.isVisible() or isinstance(dialog, (QFileDialog, QInputDialog))
            or isinstance(dialog, QMessageBox) and not _prompt(window,dialog)):
        raise ValueError('No available Reviewer dialog.')
    check_surface(window, dialog)
    return dialog


def check_surface(window, widget):
    """Keep protected UI out of screenshots, including nested pages and editors."""
    if not isinstance(widget, QWidget) or not widget.isVisible():
        raise ValueError('Choose a visible widget.')
    node = widget
    while node is not window:
        if node is None or node.property('reviewerPrivate') or isinstance(node, (QFileDialog, QInputDialog)):
            raise PermissionError('Private window.')
        if node.isWindow() and node in _detached_dialogs(window):
            break
        node = node.parentWidget()
    hidden = []
    for child in widget.findChildren(QWidget):
        if child.window() is widget.window() and child.isVisible() and (
                child.property('reviewerPrivate') or
                isinstance(child, QLineEdit) and child.echoMode() != QLineEdit.Normal and child.text()):
            hidden.append(child.rect().translated(child.mapTo(widget,QPoint())))
    return hidden


def window_info(window, layer, target=None):
    if layer not in ('window', 'dialog'):
        raise ValueError('Choose window or dialog.')
    surface = review_surface(window, layer, target)
    if layer=='window':
        check_surface(window, surface)
    info = dict(title=surface.windowTitle(), size=[surface.width(),surface.height()],
                labels=[label.text()[:512] for label in surface.findChildren(QLabel)
                        if label.isVisible() and label.window() is surface and label.text() and _public(label,window)][:100])
    if layer == 'dialog' and _prompt(window,surface):
        buttons = [button for button in surface.findChildren(QAbstractButton) if button.isVisible() and button.isEnabled()]
        text = ([surface.text(),surface.informativeText()] if isinstance(surface,QMessageBox)
                else info['labels']+[w.toPlainText() for w in surface.findChildren(QPlainTextEdit) if w.isVisible() and _public(w,window)])
        options = [button.text() for button in buttons]
        signature = (surface.windowTitle(),text,options)
        if getattr(surface,'_review_signature',None)!=signature:
            surface._review_signature = signature
            surface._review_token = secrets.token_hex(12)
        info.update(prompt=surface._review_token,message='\n'.join(text),choices=options)
    return info


def dialog_choice(window, prompt, choice):
    info = window_info(window,'dialog')
    if not prompt or info.get('prompt')!=prompt or info.get('choices',[]).count(choice)!=1:
        raise ValueError('Dialog changed or unavailable. Read window_info again.')
    box = review_surface(window,'dialog')
    button, = [b for b in box.findChildren(QAbstractButton) if b.isVisible() and b.isEnabled() and b.text()==choice]
    box._review_signature = None
    button.click()


def _control_path(widget, window, names):
    """Keep unnamed widgets independent of discovery order, UI language and unrelated dialogs."""
    parts = []
    while widget is not window and widget is not None:
        if widget in names:
            parts.append(names[widget])
            break
        parent = widget.parent()
        kind = type(widget).__name__
        siblings = [c for c in parent.children() if type(c).__name__ == kind] if parent else [widget]
        # Qt changes QObject child order when a tab is raised or a sibling closes.
        if isinstance(parent, QStackedWidget) and isinstance(widget, QWidget):
            index = parent.indexOf(widget)
        else:
            index = widget.property('reviewerPathIndex')
            if index is None:
                used = {other.property('reviewerPathIndex') for other in siblings}
                index = siblings.index(widget)
                while index in used:
                    index += 1
                widget.setProperty('reviewerPathIndex', index)
        parts.append(kind + str(index))
        widget = parent
    return 'ui.' + '.'.join(reversed(parts))


def _public(widget, window):
    if isinstance(widget, QLineEdit) and widget.echoMode() != QLineEdit.EchoMode.Normal:
        return False
    node = widget
    if widget.window() is not window and widget.window() in _detached_dialogs(window):
        window = widget.window()
    while node is not None and node is not window:
        # Expose individual workflow choices without enabling generic confirmations.
        if isinstance(node, QDialogButtonBox) and node.property('reviewerChoices'):
            node = node.parentWidget()
            continue
        if isinstance(node, _PRIVATE) or node.property('reviewerPrivate') or node.property('reviewerLocalOnly'):
            return False
        if node is not widget and isinstance(node, (QComboBox, QAbstractSpinBox, QTabBar, QTableView)):
            return False
        node = node.parentWidget()
    return node is window


def _names(namespace, prefix='', depth=0):
    for key, value in namespace.items():
        if str(key).startswith('_'):
            continue
        name = prefix + str(key)
        if isinstance(value, _WIDGETS) and isValid(value):
            yield value, name
        elif depth < 2 and isinstance(value, (dict, list, tuple)) and len(value) <= 100:
            values = value if isinstance(value, dict) else dict(enumerate(value))
            yield from _names(values, name + '.', depth + 1)


def discover(window):
    """Prefer window attributes. Use a stable parent path for anonymous controls."""
    names = dict(_names(vars(window)))
    detached = _detached_dialogs(window)
    for dialog, prefix in detached.items():
        names[dialog] = prefix
        names.update(_names(vars(dialog), prefix + '.'))
    for prefix, obj in (('tracking', window.tracking_controller.panel),
                        ('inference.details', getattr(window, 'inference_details', None)),
                        ('roi', getattr(window, 'region_panel', None)),
                        ('roi.search', getattr(getattr(window, 'region_panel', None), 'search_dialog', None)),
                        ('roi.mask_settings', getattr(getattr(window,'region_panel',None),'mask_dialog',None)),
                        ('roi.shape', getattr(getattr(window, 'region_panel', None), 'shape_dialog', None)),
                        ('events.types', getattr(window,'event_types_dialog',None)),
                        ('events.boris', getattr(window,'boris_match_dialog',None)),
                        ('pose', getattr(window, 'pose_panel', None)),
                        ('pose.style', getattr(getattr(window,'pose_panel',None),'style_dialog',None)),
                        ('pose.options', getattr(getattr(window,'pose_panel',None),'edit_options',None)),
                        ('pose.pair', getattr(getattr(window,'pose_panel',None),'swap_dialog',None)),
                        ('pose.links', getattr(getattr(window,'pose_panel',None),'links_dialog',None)),
                        ('pose.setup', getattr(getattr(window,'pose_panel',None),'names_dialog',None)),
                        ('pose.arrow_style', getattr(getattr(window,'pose_panel',None),'arrow_dialog',None)),
                        ('trajectory', window.trajectory_panel),
                        ('filter.rows', window.filter_rows_editor), ('filter.ids', window.filter_ids_editor),
                        ('clip', getattr(window,'clip_dialog',None)),
                        ('indexes',getattr(window,'video_index_dialog',None)),
                        ('script', window.script_dialog),
                        ('script.replay', getattr(window.script_dialog, 'replay', None)),
                        ('batch', getattr(window, 'batch_dialog', None)),
                        ('export', getattr(window, 'export_settings_dialog', None))):
        if obj is not None and isValid(obj):
            for widget, name in _names(vars(obj), prefix + '.'):
                names.setdefault(widget, name)
    modal = QApplication.activeModalWidget()
    widgets = window.findChildren(QObject)
    for dialog in detached:
        widgets.extend([dialog, *dialog.findChildren(QObject)])
    for widget in widgets:
        popup = widget in detached or isinstance(widget, (QMenu, QDialog)) and widget.isVisible() and widget.property('reviewerChoices')
        if widget is getattr(window,'performance_monitor',None) and widget.isVisible():
            names[widget] = 'performance_monitor'
            popup = True
        if not popup and not isinstance(widget, _WIDGETS):
            continue
        owner = widget
        if isinstance(widget, QAction):
            if widget not in names and widget not in window.actions():
                continue
            owner = widget.parent()
        if not isinstance(owner, QWidget) or not _public(owner, window):
            continue
        if modal and owner.window() is not modal and not (popup and modal.isAncestorOf(owner)):
            continue
        name = names.get(widget)
        if not name:
            name = _control_path(widget, window, names)
        yield name, widget


def describe(widget):
    owner = widget.parent() if isinstance(widget, QAction) else widget
    item = dict(type=type(widget).__name__, enabled=widget.isEnabled() and owner.isEnabled(),
                visible=widget.isVisible() and owner.isVisible(), window=owner.window().windowTitle(), verbs=[])
    if isinstance(widget,QWidget) and item['visible']:
        pos = widget.mapTo(widget.window(),QPoint())
        item['rect'] = [pos.x(),pos.y(),widget.width(),widget.height()]
    if hint := widget.property('helpText'):
        item['help'] = str(hint)[:512]
    path = tab_path(owner)
    if path:
        item['tabs'] = [tab.tabText(index) for tab, index in path]
    verbs = item['verbs']
    if isinstance(widget, QAction):
        item.update(label=widget.text(), shortcut=widget.shortcut().toString())
        verbs.append('trigger')
    elif isinstance(widget, QDialog):
        verbs.append('dismiss')
    elif isinstance(widget, QMenu):
        item['menu'] = {str(i): action.text() for i, action in enumerate(widget.actions())
                        if menu_available(action)}
        verbs.extend(['menu', 'dismiss'])
    elif isinstance(widget, QAbstractButton):
        item.update(label=widget.text(), checked=widget.isChecked())
        if isinstance(widget, QCheckBox) and widget.isTristate():
            item['check_state'] = widget.checkState().value
        menu = widget.menu() if hasattr(widget, 'menu') else None
        if menu is not None:
            item['menu'] = {str(i): action.text() for i, action in enumerate(menu.actions())
                            if menu_available(action)}
            checked = {str(i): action.isChecked() for i, action in enumerate(menu.actions())
                       if action.isCheckable() and menu_available(action)}
            if checked:
                item['menu_checked'] = checked
            verbs.append('menu')
        else:
            verbs.append('click')
        if type(widget).mouseDoubleClickEvent != QAbstractButton.mouseDoubleClickEvent:
            verbs.append('double')
        if widget.isCheckable():
            verbs.append('check')
    elif isinstance(widget, (QTabWidget, QComboBox)):
        tab = isinstance(widget, QTabWidget)
        label = widget.tabText if tab else widget.itemText
        item.update(index=widget.currentIndex(), count=widget.count(),
                    choices=[label(i) for i in range(min(widget.count(), 100))])
        verbs.append('index')
        if not tab and widget.isEditable() and not widget.lineEdit().isReadOnly():
            item['text'] = widget.currentText()
            verbs.append('text')
    elif isinstance(widget, (QSpinBox, QDoubleSpinBox, QSlider)):
        item.update(value=widget.value(), minimum=widget.minimum(), maximum=widget.maximum())
        if not isinstance(widget, QAbstractSpinBox) or not widget.isReadOnly():
            verbs.append('value')
    elif isinstance(widget, (QPlainTextEdit, QTextEdit, QLineEdit)):
        line = isinstance(widget, QLineEdit)
        item.update(text=(widget.text() if line else widget.toPlainText())[:4096],
                    placeholder=widget.placeholderText())
        if not widget.isReadOnly():
            verbs.extend(['text', 'submit'] if line else ['text'])
    elif isinstance(widget, QTableView) and widget.model() is not None:
        item.update(rows=widget.model().rowCount(), columns=widget.model().columnCount())
        verbs.extend(['select', 'activate', 'select_many', 'set_cell', 'check_cell'])
        item['headers'] = {}
        for key, header in [('horizontal', widget.horizontalHeader()), ('vertical', widget.verticalHeader())]:
            if header.isVisible():
                item['headers'][key] = [header.viewport().width(), header.viewport().height()]
        if item['headers']:
            verbs.append('header')
        if isinstance(widget, QTableWidget):
            verbs.append('cell_control')
    elif isinstance(widget, (QListWidget, QTreeWidget)):
        item['count'] = widget.model().rowCount()
        verbs.extend(['choose', 'activate_item', 'check_item'])
        if isinstance(widget, QTreeWidget):
            verbs.append('expand')
    if isinstance(widget, DropVideoTableWidget) and widget.acceptDrops():
        verbs.append('drop_videos')
    if isinstance(widget, (TemplatePreview, QSlider, QTableView, QListWidget, QTreeWidget)):
        surface = widget.viewport() if isinstance(widget, (QTableView, QListWidget, QTreeWidget)) else widget
        item['surface_size'] = [surface.width(), surface.height()]
        verbs.append('pointer')
    if not item['visible'] or not item['enabled']:
        item['verbs'] = []
    return item


def _item(widget, path):
    from PySide6.QtCore import QModelIndex
    if (not isinstance(widget, (QListWidget, QTreeWidget)) or not isinstance(path, list)
            or len(path) > 64 or any(type(i) is not int or i < 0 for i in path)):
        raise ValueError('Choose a list or tree and a zero-based row path.')
    index = QModelIndex()
    for i in path:
        index = widget.model().index(i, 0, index)
        if not index.isValid() or widget.itemFromIndex(index).isHidden():
            raise ValueError('Unavailable item.')
    return index


def item_page(widget, path, offset, limit):
    parent = _item(widget, path)
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError('Invalid item page.')
    model = widget.model()
    count = model.rowCount(parent)
    rows = []
    for i in range(offset, min(offset + limit, count)):
        index = model.index(i, 0, parent)
        item = widget.itemFromIndex(index)
        if item.isHidden():
            continue
        check = index.data(Qt.CheckStateRole)
        entry = dict(path=path + [i], label=index.data(), selected=item.isSelected(),
                     enabled=bool(index.flags() & Qt.ItemIsEnabled), check=getattr(check, 'value', check))
        if isinstance(widget, QTreeWidget):
            entry.update(expanded=item.isExpanded(), children=item.childCount(),
                         cells=[item.text(j) for j in range(widget.columnCount())])
        rows.append(entry)
    return dict(total=count, items=rows)


_EDITOR_VERBS = ('index', 'value', 'check', 'text', 'submit')


def _cell_editor(table, index):
    editor = table.indexWidget(index)
    if type(editor) is QWidget:
        # Reference switches in the inference settings have a background wrapper.
        editor = editor.findChild(QCheckBox, options=Qt.FindDirectChildrenOnly)
    if isinstance(editor, (QCheckBox, QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit)) and _public(editor, table):
        return editor


def table_page(widget, offset, limit):
    if not isinstance(widget, QTableView) or widget.model() is None:
        raise ValueError('Select a table from controls.')
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError('Use a non-negative offset and a page size of 1–200.')
    model = widget.model()
    columns = [j for j in range(model.columnCount()) if not widget.isColumnHidden(j)]
    headers = [model.headerData(j, Qt.Orientation.Horizontal) for j in columns]
    rows = [{'row': i, 'cells': [model.index(i, j).data() for j in columns]}
            for i in range(offset, min(offset + limit, model.rowCount())) if not widget.isRowHidden(i)]
    for row in rows:
        state = {}
        for j in columns:
            index = model.index(row['row'], j)
            if isinstance(widget, QTableWidget) and (editor := _cell_editor(widget, index)) is not None:
                info = describe(editor)
                info['verbs'] = [verb for verb in info['verbs'] if verb in _EDITOR_VERBS]
                row.setdefault('editors', {})[str(j)] = info
            value = index.data(Qt.ItemDataRole.CheckStateRole)
            if value is not None:
                state[str(j)] = getattr(value, 'value', value)
        if state:
            row['checks'] = state
    return dict(total=model.rowCount(), columns=columns, headers=headers, rows=rows)


def _cell(widget, value):
    if not isinstance(value, list) or len(value) != 2 or any(type(n) is not int for n in value):
        raise ValueError('Use [row, column].')
    index = widget.model().index(*value)
    if (not index.isValid() or not index.flags() & Qt.ItemFlag.ItemIsEnabled
            or widget.isRowHidden(value[0]) or widget.isColumnHidden(value[1])):
        raise ValueError('Unavailable cell.')
    return index


def menu_available(action):
    return (action.isEnabled() and action.isVisible() and not action.isSeparator()
            and not action.property('reviewerPrivate') and action.menu() is None)


def tab_path(owner):
    node = owner.parentWidget()
    path = []
    while node is not None:
        if isinstance(node, QTabWidget):
            for index in range(node.count()):
                page = node.widget(index)
                if page is owner or page.isAncestorOf(owner):
                    path.append((node, index))
                    break
        node = node.parentWidget()
    return path[::-1]


def reveal(widget):
    # Never force a hidden or disabled control on.
    owner = widget.parent() if isinstance(widget, QAction) else widget
    for tab, index in tab_path(owner):
        if not isValid(tab) or not tab.isVisible() or not tab.isEnabled() or not tab.isTabEnabled(index) or not tab.isTabVisible(index):
            break
        tab.setCurrentIndex(index)
    if isValid(owner) and owner.isVisible():
        parent = owner.parentWidget()
        while parent is not None:
            if isinstance(parent,QScrollArea):
                parent.ensureWidgetVisible(owner)
            parent = parent.parentWidget()
    return describe(widget) if isValid(widget) else None


def operate(widget, verb, value):
    target = widget
    if verb == 'reveal':
        return reveal(widget)
    if verb not in describe(widget)['verbs']:
        raise ValueError('Unavailable operation. Read controls again.')
    if verb == 'trigger':
        widget.trigger()
    elif verb == 'dismiss':
        widget.close()
    elif verb == 'menu':
        popup = isinstance(widget, QMenu)
        items = widget.actions() if popup else widget.menu().actions()
        if type(value) is not int or not 0 <= value < len(items) or not menu_available(items[value]):
            raise ValueError('Unavailable menu item.')
        if popup:
            # QMenu.exec() needs an actual selection to return the chosen QAction.
            pos = widget.actionGeometry(items[value]).center()
            _pointer(widget, [[pos.x(), pos.y()]], 'widget')
        else:
            items[value].trigger()
    elif verb == 'click':
        widget.click()
    elif verb == 'header':
        if not isinstance(value, dict) or value.get('axis') not in describe(widget)['headers']:
            raise ValueError('Choose a visible horizontal or vertical header.')
        header = widget.horizontalHeader() if value['axis'] == 'horizontal' else widget.verticalHeader()
        _pointer(header.viewport(), value['points'], 'widget', double=bool(value.get('double')))
    elif verb == 'pointer':
        if not isinstance(value, dict) or set(value) - {'button', 'points', 'double', 'modifiers'}:
            raise ValueError('Use points and optional button, double, modifiers.')
        surface = widget.viewport() if isinstance(widget, (QTableView, QListWidget, QTreeWidget)) else widget
        _pointer(surface, space='widget', **value)
    elif verb == 'double':
        point = QPointF(widget.rect().center())
        QApplication.sendEvent(widget, QMouseEvent(QEvent.MouseButtonDblClick, point, widget.mapToGlobal(point),
                                                  Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    elif verb == 'check':
        if not isinstance(value, bool):
            raise TypeError('Use a boolean.')
        if isinstance(widget, QCheckBox) and widget.isTristate():
            widget.setCheckState(Qt.Checked if value else Qt.Unchecked)
        elif widget.isChecked() != value:
            widget.click()
    elif verb == 'index':
        if type(value) is not int or not 0 <= value < widget.count():
            raise ValueError('Invalid index.')
        if isinstance(widget, QTabWidget):
            if not widget.isTabEnabled(value) or not widget.isTabVisible(value):
                raise ValueError('Unavailable tab.')
        else:
            option = widget.model().index(value, widget.modelColumn(), widget.rootModelIndex())
            if not option.flags() & Qt.ItemFlag.ItemIsEnabled:
                raise ValueError('Disabled option.')
        widget.setCurrentIndex(value)
        if isValid(widget) and isinstance(widget, QComboBox):
            widget.activated.emit(value)
    elif verb == 'value':
        if (type(value) not in (int, float) or not widget.minimum() <= value <= widget.maximum()
                or (not isinstance(widget, QDoubleSpinBox) and type(value) is not int)):
            raise ValueError('Invalid numeric value.')
        widget.setValue(value)
    elif verb == 'text':
        if not isinstance(value, str):
            raise TypeError('Use a string.')
        if isinstance(widget, QComboBox):
            widget = widget.lineEdit()
        if isinstance(widget, QLineEdit):
            if len(value) > widget.maxLength():
                raise ValueError('Text too long.')
            validator = widget.validator()
            if validator and validator.validate(value, 0)[0] == validator.State.Invalid:
                raise ValueError('Invalid input.')
            widget.setText(value)
            widget.textEdited.emit(widget.text())
        else:
            widget.setPlainText(value)
    elif verb == 'submit':
        if not widget.hasAcceptableInput():
            raise ValueError('Incomplete input.')
        widget.returnPressed.emit()
        if isValid(widget):
            widget.editingFinished.emit()
    elif verb in ('choose', 'activate_item', 'check_item', 'expand'):
        toggle = verb in ('expand', 'check_item')
        if toggle and (not isinstance(value, list) or len(value) != 2 or type(value[1]) is not bool):
            raise ValueError('Use [path, boolean].')
        index = _item(widget, value[0] if toggle else value)
        if not index.isValid() or not index.flags() & Qt.ItemIsEnabled:
            raise ValueError('Select an enabled item.')
        if verb == 'expand':
            widget.setExpanded(index, value[1])
        elif verb == 'check_item':
            if (not index.flags() & Qt.ItemIsUserCheckable or index.data(Qt.CheckStateRole) is None
                    or not widget.model().setData(index, Qt.Checked if value[1] else Qt.Unchecked, Qt.CheckStateRole)):
                raise ValueError('Item cannot be checked.')
        else:
            widget.setCurrentIndex(index)
            (widget.clicked if verb == 'choose' else widget.doubleClicked).emit(index)
    elif verb == 'drop_videos':
        from pathlib import Path
        if (not isinstance(value, list) or not 1 <= len(value) <= 1000
                or any(not isinstance(p, str) or not Path(p).is_absolute()
                       or Path(p).drive.startswith(chr(92) * 2) or not Path(p).is_file() for p in value)):
            raise ValueError('Provide existing local video paths.')
        widget.filesDropped.emit(value)
    elif verb == 'select_many':
        if not isinstance(value, list) or not 1 <= len(value) <= 5000:
            raise ValueError('Use a list of cells.')
        if widget.selectionMode() in (widget.SelectionMode.NoSelection, widget.SelectionMode.SingleSelection):
            raise ValueError('Table does not allow multiple selections.')
        cells = [_cell(widget, pos) for pos in value]
        flags = QItemSelectionModel.SelectionFlag.Select
        if widget.selectionBehavior() == widget.SelectionBehavior.SelectRows:
            flags |= QItemSelectionModel.SelectionFlag.Rows
        selection = widget.selectionModel()
        selection.clearSelection()
        for index in cells:
            selection.select(index, flags)
    elif verb == 'cell_control':
        if not isinstance(value, list) or len(value) != 4 or value[2] not in _EDITOR_VERBS:
            raise ValueError('Use [row, column, editor verb, value].')
        editor = _cell_editor(widget, _cell(widget, value[:2]))
        if editor is None:
            raise ValueError('No accessible cell editor.')
        return operate(editor, value[2], value[3])
    elif verb in ('set_cell', 'check_cell'):
        if not isinstance(value, list) or len(value) != 3:
            raise ValueError('Use [row, column, value].')
        index = _cell(widget, value[:2])
        data = value[2]
        if verb == 'check_cell':
            if type(data) is not bool or not index.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                raise ValueError('Use a boolean for a checkable cell.')
            role = Qt.ItemDataRole.CheckStateRole
            data = Qt.CheckState.Checked if data else Qt.CheckState.Unchecked
        else:
            if (not index.flags() & Qt.ItemFlag.ItemIsEditable or widget.indexWidget(index)
                    or widget.editTriggers() == widget.EditTrigger.NoEditTriggers or not isinstance(data, (str, float, int))):
                raise ValueError('Cell does not support direct editing.')
            role = Qt.ItemDataRole.EditRole
        if not widget.model().setData(index, data, role):
            raise ValueError('Cell rejected the change.')
    elif verb in ('select', 'activate'):
        index = _cell(widget, value)
        widget.setCurrentIndex(index)
        if verb == 'activate':
            widget.doubleClicked.emit(index)
        else:
            widget.clicked.emit(index)
    return describe(target) if isValid(target) else None


def gesture(window, frame, points, space, button, modifiers, double):
    canvas = window.canvas
    if window.playback_is_running() or frame != window.current_frame or canvas.overlay_frame_id not in (None, frame):
        raise ValueError('Pause playback and check the current frame and overlay.')
    if canvas.picture_size is None:
        raise ValueError('Display a frame before using the canvas.')
    _pointer(canvas, points, space, button, modifiers, double)


def _pointer(canvas, points, space, button='left', modifiers=(), double=False):
    if double and len(points) != 1:
        raise ValueError('Double-click takes a single point.')
    if not canvas.isVisible() or not canvas.isEnabled() or not 1 <= len(points) <= 1024:
        raise ValueError('Show the canvas and provide 1–1024 points.')
    buttons = {'left': Qt.LeftButton, 'right': Qt.RightButton, 'middle': Qt.MiddleButton}
    keys = {'ctrl': Qt.ControlModifier, 'shift': Qt.ShiftModifier, 'alt': Qt.AltModifier}
    mods = Qt.NoModifier
    for key in modifiers:
        mods |= keys[key]
    if button in ('hover', 'wheel_up', 'wheel_down') and (double or len(points) != 1):
        raise ValueError('Hover and wheel require one point.')
    btn = buttons.get(button)
    if btn is None and button not in ('hover', 'wheel_up', 'wheel_down'):
        raise ValueError('Invalid pointer action.')
    path = []
    for x, y in points:
        if not math.isfinite(x) or not math.isfinite(y):
            raise ValueError('Invalid coordinates.')
        if space == 'source':
            pos = QPointF(canvas.video_to_widget_float(*canvas.source_to_display_float(x, y)))
        elif space == 'widget':
            pos = QPointF(x, y)
        else:
            raise ValueError('Use source or widget coordinates.')
        if not canvas.rect().contains(pos.toPoint()):
            raise ValueError('Point outside the displayed canvas.')
        path.append(pos)

    def send(kind, pos, changed, held):
        event = QMouseEvent(kind, pos, canvas.mapToGlobal(pos), changed, held, mods)
        QApplication.sendEvent(canvas, event)

    pos = path[0]
    if button == 'hover':
        send(QEvent.MouseMove, pos, Qt.NoButton, Qt.NoButton)
        return
    if button.startswith('wheel'):
        delta = 120 if button == 'wheel_up' else -120
        QApplication.sendEvent(canvas, QWheelEvent(pos, canvas.mapToGlobal(pos), QPoint(), QPoint(0, delta),
                                                 Qt.NoButton, mods, Qt.ScrollPhase.NoScrollPhase, False))
        return
    try:
        send(QEvent.MouseButtonPress, pos, btn, btn)
        if double:
            send(QEvent.MouseButtonRelease, pos, btn, Qt.NoButton)
            send(QEvent.MouseButtonDblClick, pos, btn, btn)
        for pos in path[1:]:
            send(QEvent.MouseMove, pos, Qt.NoButton, btn)
    finally:
        if isValid(canvas):
            send(QEvent.MouseButtonRelease, pos, btn, Qt.NoButton)
