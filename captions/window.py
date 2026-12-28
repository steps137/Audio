"""Qt window and queued delivery of worker state, with no audio in the UI."""

from threading import Event, Thread
from time import perf_counter_ns

from PySide6.QtCore import QEvent, QIODevice, QPoint, QRect, QSaveFile, Qt, Signal, Slot
from PySide6.QtGui import QPainter, QPalette, QRegion, QTextCursor
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QMainWindow,
                               QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QSplitterHandle,
                               QToolButton, QVBoxLayout, QWidget)

from .session import Status, run_session
from .wasapi import available_outputs


PHASES = {'loading': 'Загрузка модели…', 'waiting': 'Ожидание звука', 'listening': 'Есть сигнал',
          'finishing': 'Завершение…', 'stopped': 'Остановлено', 'lost': 'Потеря выхода', 'error': 'Ошибка'}
MARGIN_X = 6
MARGIN_Y = 5
RESIZE_MARGIN = 12
DIVIDER_HEIGHT = 10
FAULT_STYLE = '''QPushButton { background: #b42318; color: white; border: 1px solid #8a1c13; border-radius: 4px; }
                 QPushButton:focus { border: 2px solid #ffffff; }
                 QPushButton:hover:enabled { background: #9e2118; }'''


class _DragTitle(QLabel):
    """Use the spare width of the header as the system window-move target."""

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.window().windowHandle().startSystemMove():
            event.accept()
        else:
            super().mousePressEvent(event)


class _ResizeBorder(QWidget):
    """Expand the input ring while leaving buttons and scrollbars interactive."""

    def __init__(self, parent, controls):
        super().__init__(parent)
        self.controls = controls
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setMouseTracking(True)
        for control in controls:
            control.installEventFilter(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_mask()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide):
            self.update_mask()
        return super().eventFilter(watched, event)

    def update_mask(self):
        panel = self.parentWidget()
        inside = self.rect().adjusted(RESIZE_MARGIN, RESIZE_MARGIN, -RESIZE_MARGIN, -RESIZE_MARGIN)
        region = QRegion(self.rect()).subtracted(QRegion(inside))
        for control in self.controls:
            if control.isVisibleTo(panel):
                rect = QRect(control.mapTo(panel, QPoint()), control.size())
                region -= QRegion(rect)
        self.setMask(region)

    def _edges(self, position):
        edges = Qt.Edge(0)
        if position.x() < RESIZE_MARGIN:
            edges |= Qt.Edge.LeftEdge
        elif position.x() >= self.width() - RESIZE_MARGIN:
            edges |= Qt.Edge.RightEdge
        if position.y() < RESIZE_MARGIN:
            edges |= Qt.Edge.TopEdge
        elif position.y() >= self.height() - RESIZE_MARGIN:
            edges |= Qt.Edge.BottomEdge
        return edges

    def mouseMoveEvent(self, event):
        edges = self._edges(event.position())
        if edges in (Qt.Edge.TopEdge | Qt.Edge.LeftEdge, Qt.Edge.BottomEdge | Qt.Edge.RightEdge):
            shape = Qt.CursorShape.SizeFDiagCursor
        elif edges in (Qt.Edge.TopEdge | Qt.Edge.RightEdge, Qt.Edge.BottomEdge | Qt.Edge.LeftEdge):
            shape = Qt.CursorShape.SizeBDiagCursor
        elif edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
            shape = Qt.CursorShape.SizeHorCursor
        else:
            shape = Qt.CursorShape.SizeVerCursor
        self.setCursor(shape)

    def mousePressEvent(self, event):
        edges = self._edges(event.position())
        if (event.button() == Qt.MouseButton.LeftButton and edges
                and self.window().windowHandle().startSystemResize(edges)):
            event.accept()
        else:
            super().mousePressEvent(event)


class _Transcript(QPlainTextEdit):
    """Keep the newest line in view when resizing a live, bottom-scrolled transcript."""

    def resizeEvent(self, event):
        scrollbar = self.verticalScrollBar()
        at_bottom = scrollbar.value() == scrollbar.maximum()
        super().resizeEvent(event)
        if at_bottom:
            scrollbar.setValue(scrollbar.maximum())


class _TextDivider(QSplitterHandle):
    """Draw a compact grip and support Up and Down when focused."""

    def paintEvent(self, event):
        center = self.rect().center()
        role = QPalette.ColorRole.Highlight if self.hasFocus() or self.underMouse() else QPalette.ColorRole.Mid
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self.palette().color(role))
            painter.drawRoundedRect(center.x() - 14, center.y() - 1, 28, 3, 1.5, 1.5)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Up:
            self.moveSplitter(self.y() - DIVIDER_HEIGHT)
        elif event.key() == Qt.Key.Key_Down:
            self.moveSplitter(self.y() + DIVIDER_HEIGHT)
        else:
            super().keyPressEvent(event)


class _TextSplitter(QSplitter):
    def createHandle(self):
        return _TextDivider(self.orientation(), self)


class CaptionWindow(QMainWindow):
    """Manage a single capture, keeping history and provisional text independent."""

    worker_status = Signal(object)
    worker_text = Signal(object)
    worker_done = Signal()
    widget_updated = Signal(object, object)

    def __init__(self, weights, *, enumerate_outputs=available_outputs):
        super().__init__()
        self.weights = weights
        self.enumerate_outputs = enumerate_outputs
        self.stop = None
        self.closing = False
        self.phase = 'stopped'
        self.fault = ''
        self.setWindowTitle('Английские субтитры')
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.FramelessWindowHint)
        self.setMinimumSize(230, 120)

        panel = QWidget()
        self.setCentralWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(MARGIN_X, MARGIN_Y, MARGIN_X, MARGIN_Y)
        layout.setSpacing(4)

        header = QHBoxLayout()
        header.setSpacing(4)
        layout.addLayout(header)
        self.menu_button = QToolButton(text='☰')
        self.menu_button.setAccessibleName('Меню')
        self.menu_button.setToolTip('Меню')
        self.menu_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_button.setStyleSheet('QToolButton::menu-indicator { image: none; }')
        self.menu = QMenu(self.menu_button)
        self.menu.addAction('Настройки…', self.open_settings)
        self.export_action = self.menu.addAction('Экспорт…', self.export_transcript)
        self.reset_action = self.menu.addAction('Сброс', self.reset_transcript)
        self.menu.aboutToShow.connect(self._prepare_menu)
        self.menu_button.setMenu(self.menu)
        header.addWidget(self.menu_button)

        title = _DragTitle('Субтитры')
        title.setContentsMargins(3, 0, 0, 0)
        header.addWidget(title, 1)
        self.toggle = QPushButton('Старт')
        self.toggle.setMinimumWidth(self.toggle.fontMetrics().horizontalAdvance('Старт') + 28)
        self.toggle.clicked.connect(self.toggle_capture)
        header.addWidget(self.toggle)
        self.close_button = QPushButton('×')
        self.close_button.setAccessibleName('Закрыть окно')
        self.close_button.setToolTip('Закрыть окно')
        self.close_button.clicked.connect(self.close)
        header.addWidget(self.close_button)
        control_height = max(24, self.toggle.sizeHint().height())
        self.menu_button.setFixedSize(control_height, control_height)
        self.close_button.setFixedSize(control_height, control_height)
        self.toggle.setFixedHeight(control_height)

        self._build_settings()

        self.history = _Transcript(readOnly=True)
        self.history.setAccessibleName('Подтверждённые субтитры')
        self.history.setPlaceholderText('Здесь появятся подтверждённые субтитры.')
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.history.setTabChangesFocus(True)

        self.draft = _Transcript(readOnly=True)
        self.draft.setAccessibleName('Текущая гипотеза')
        self.draft.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.draft.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.splitter = _TextSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(DIVIDER_HEIGHT)
        for text_area in (self.history, self.draft):
            text_area.setMinimumHeight(text_area.fontMetrics().lineSpacing() + 12)
            self.splitter.addWidget(text_area)
        layout.addWidget(self.splitter, 1)
        divider = self.splitter.handle(1)
        divider.setAccessibleName('Высота полей субтитров')
        divider.setToolTip('Потяните вверх или вниз, чтобы изменить высоту полей')
        divider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.border = _ResizeBorder(panel, (self.menu_button, self.toggle, self.close_button, divider,
                                           self.history.verticalScrollBar(), self.draft.verticalScrollBar()))
        self.splitter.splitterMoved.connect(self.border.update_mask)

        self.setTabOrder(self.menu_button, self.toggle)
        self.setTabOrder(self.toggle, self.close_button)
        self.setTabOrder(self.close_button, self.history)
        self.setTabOrder(self.history, divider)
        self.worker_status.connect(self.on_status, Qt.ConnectionType.QueuedConnection)
        self.worker_text.connect(self.on_text, Qt.ConnectionType.QueuedConnection)
        self.worker_done.connect(self.on_done, Qt.ConnectionType.QueuedConnection)
        self.resize(560, 230)
        self.splitter.setSizes([145, 2 * self.draft.fontMetrics().lineSpacing() + 13])
        self.border.setGeometry(panel.rect())
        self.refresh_outputs()

    def _build_settings(self):
        self.settings = QDialog(self)
        self.settings.setWindowTitle('Настройки субтитров')
        settings_layout = QVBoxLayout(self.settings)
        output_label = QLabel('Выход &воспроизведения')
        settings_layout.addWidget(output_label)
        output_row = QHBoxLayout()
        settings_layout.addLayout(output_row)
        self.output = QComboBox()
        self.output.setAccessibleName('Выход воспроизведения')
        self.output.setMinimumContentsLength(24)
        self.output.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.output.setToolTip('Субтитры включают звук всех приложений на выбранном выходе.')
        output_label.setBuddy(self.output)
        output_row.addWidget(self.output, 1)
        self.refresh = QPushButton('Обновить')
        self.refresh.clicked.connect(self.refresh_outputs)
        output_row.addWidget(self.refresh)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.settings.reject)
        settings_layout.addWidget(buttons)

    @Slot()
    def open_settings(self):
        self.settings.exec()

    @Slot()
    def _prepare_menu(self):
        self.export_action.setEnabled(not self.history.document().isEmpty())
        self.reset_action.setEnabled(self.export_action.isEnabled() or not self.draft.document().isEmpty())

    @Slot()
    def export_transcript(self):
        """Save a snapshot of the confirmed text to a user-selected UTF-8 file."""
        transcript = self.history.toPlainText()
        if not transcript:
            return
        destination, _ = QFileDialog.getSaveFileName(self, 'Экспорт расшифровки', 'transcript.txt',
                                                     'Текстовые файлы (*.txt)')
        if not destination:
            return
        data = (transcript + '\n').encode('utf-8')
        file = QSaveFile(destination)
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
            QMessageBox.warning(self, 'Ошибка экспорта', file.errorString())

    @Slot()
    def reset_transcript(self):
        """Clear both display fields. New recognition events can still arrive."""
        self.history.clear()
        self.draft.clear()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'border'):
            self.border.setGeometry(self.centralWidget().rect())
            self.border.update_mask()

    @Slot()
    def refresh_outputs(self):
        """Re-enumerate after a device change; preserve an unambiguous selection."""
        previous = self.output.currentData()
        self.output.clear()
        try:
            outputs = self.enumerate_outputs()
        except (OSError, ValueError) as error:
            self.on_status(Status('error', str(error)))
            outputs = []
        else:
            if not outputs:
                self.on_status(Status('lost', 'Доступные выходы WASAPI не найдены.'))
        selected = next((i for i, item in enumerate(outputs) if previous and item.name == previous.name), None)
        for item in outputs:
            label = item.name
            self.output.addItem(label, item)
            hint = f'{label} · выход Windows по умолчанию' if item.default else label
            self.output.setItemData(self.output.count() - 1, hint, Qt.ItemDataRole.ToolTipRole)
        self.output.setCurrentIndex(selected if selected is not None else next(
            (i for i, item in enumerate(outputs) if item.default), 0))
        if outputs:
            self.fault = ''
            self.on_status(Status('stopped'))

    @Slot()
    def toggle_capture(self):
        if self.stop is not None:
            self.stop_capture()
        elif self.fault:
            if self.output.count():
                self.fault = ''
                self.on_status(Status('stopped'))
            else:
                self.open_settings()
        elif (selected := self.output.currentData()) is not None:
            self.start_capture(selected)

    def start_capture(self, output, **test_options):
        """Start a fresh session; test sources and observers are explicit injections."""
        if self.stop is not None:
            raise RuntimeError('Захват уже запущен.')
        self.stop = Event()
        self.fault = ''
        self.draft.clear()
        self.output.setEnabled(False)
        self.refresh.setEnabled(False)
        self.on_status(Status('loading'))
        Thread(target=self._run_capture, args=(output, self.stop, test_options), name='captions').start()

    def _run_capture(self, output, stop, test_options):
        try:
            run_session(output, self.weights, stop, self.worker_status.emit, self.worker_text.emit, **test_options)
        except Exception as error:
            self.worker_status.emit(Status('error', str(error)))
        finally:
            self.worker_done.emit()

    def stop_capture(self):
        """Signal the worker; final text continues to arrive until it closes."""
        if self.stop is not None and not self.stop.is_set():
            self.stop.set()
            self.on_status(Status('finishing'))

    @Slot(object)
    def on_status(self, status):
        if self.stop is not None and self.stop.is_set() and status.phase in ('loading', 'waiting', 'listening'):
            return
        message = PHASES[status.phase]
        if status.gap:
            message = f'Разрыв аудио. {status.detail}'
        elif status.detail:
            message = f'{message}. {status.detail}'
        self.phase = status.phase
        if status.gap or status.phase in ('lost', 'error'):
            self.fault = message
        message = self.fault or message
        self.toggle.setAccessibleDescription(message)
        self.toggle.setToolTip(f'{message}\nОчередь: {status.pending} блоков · старейший {status.oldest_ms:.0f} мс')
        self._update_toggle()

    def _update_toggle(self):
        running = self.stop is not None
        self.toggle.setText('Стоп' if running or self.fault else 'Старт')
        desired_style = FAULT_STYLE if self.fault else ''
        if self.toggle.styleSheet() != desired_style:
            self.toggle.setStyleSheet(desired_style)
        if running:
            self.toggle.setEnabled(self.phase not in ('finishing', 'lost', 'error'))
        else:
            self.toggle.setEnabled(bool(self.output.count() or self.fault))

    @Slot(object)
    def on_text(self, update):
        """Preserve selection and scroll to new confirmed text without taking focus."""
        if update.confirmed:
            scrollbar = self.history.verticalScrollBar()
            selection = self.history.textCursor()
            anchor, cursor_position = selection.anchor(), selection.position()
            has_selection = selection.hasSelection()
            tail = QTextCursor(self.history.document())
            tail.movePosition(QTextCursor.MoveOperation.End)
            tail.beginEditBlock()
            for line in update.confirmed:
                if not self.history.document().isEmpty():
                    tail.insertBlock()
                tail.insertText(line)
            tail.endEditBlock()
            if has_selection:
                selection.setPosition(anchor)
                selection.setPosition(cursor_position, QTextCursor.MoveMode.KeepAnchor)
                self.history.setTextCursor(selection)
            scrollbar.setValue(scrollbar.maximum())
        if self.draft.toPlainText() != update.provisional:
            self.draft.setPlainText(update.provisional)
            self.draft.verticalScrollBar().setValue(self.draft.verticalScrollBar().maximum())
        self.widget_updated.emit(update, perf_counter_ns())

    @Slot()
    def on_done(self):
        self.stop = None
        self._update_toggle()
        self.output.setEnabled(True)
        self.refresh.setEnabled(True)
        if self.closing:
            self.close()

    def closeEvent(self, event):
        if self.stop is None:
            super().closeEvent(event)
        else:
            self.closing = True
            self.stop_capture()
            event.ignore()
