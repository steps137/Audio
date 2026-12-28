"""Qt window and queued delivery of worker state, with no audio in the UI."""

from threading import Event, Thread
from time import perf_counter_ns

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QMainWindow, QPlainTextEdit,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from .session import Status, run_session
from .wasapi import available_outputs


PHASES = {'loading': 'Загрузка модели…', 'waiting': 'Ожидание звука', 'listening': 'Распознавание · есть сигнал',
          'finishing': 'Завершение…', 'stopped': 'Остановлено', 'lost': 'Потеря выхода', 'error': 'Ошибка'}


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
        self.compact = None
        self.setWindowTitle('Английские субтитры')
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumSize(290, 200)

        panel = QWidget()
        self.setCentralWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)
        self.toolbar = QGridLayout()
        self.toolbar.setHorizontalSpacing(6)
        self.toolbar.setVerticalSpacing(5)
        layout.addLayout(self.toolbar)

        self.output = QComboBox()
        self.output.setAccessibleName('Выход воспроизведения')
        self.output.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.output.setMinimumContentsLength(12)
        self.output.setToolTip('Субтитры включают звук всех приложений на выбранном выходе.')
        self.refresh = QPushButton('Обновить')
        self.refresh.clicked.connect(self.refresh_outputs)
        self.toggle = QPushButton('Старт')
        self.toggle.setMinimumWidth(self.toggle.fontMetrics().horizontalAdvance('Старт') + 28)
        self.toggle.clicked.connect(self.toggle_capture)
        self.status = QLabel('Остановлено')
        self.status.setAccessibleName('Состояние захвата')
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.history = QPlainTextEdit(readOnly=True)
        self.history.setAccessibleName('Подтверждённые субтитры')
        self.history.setPlaceholderText('Здесь появятся подтверждённые субтитры.')
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.history.setTabChangesFocus(True)
        layout.addWidget(self.history, 1)

        draft_row = QHBoxLayout()
        draft_row.setSpacing(6)
        draft_label = QLabel('Гипотеза')
        draft_row.addWidget(draft_label, 0, Qt.AlignmentFlag.AlignTop)
        self.draft = QPlainTextEdit(readOnly=True)
        self.draft.setAccessibleName('Текущая гипотеза')
        self.draft.setPlaceholderText('—')
        self.draft.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.draft.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.draft.setFixedHeight(2 * self.draft.fontMetrics().lineSpacing() + 13)
        self.draft.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        draft_row.addWidget(self.draft, 1)
        layout.addLayout(draft_row)

        self.setTabOrder(self.output, self.refresh)
        self.setTabOrder(self.refresh, self.toggle)
        self.setTabOrder(self.toggle, self.history)
        self.worker_status.connect(self.on_status, Qt.ConnectionType.QueuedConnection)
        self.worker_text.connect(self.on_text, Qt.ConnectionType.QueuedConnection)
        self.worker_done.connect(self.on_done, Qt.ConnectionType.QueuedConnection)
        self.resize(560, 230)
        self._layout_toolbar(self.width())
        self.refresh_outputs()

    def _layout_toolbar(self, width):
        compact = width < 24 + self.output.sizeHint().width() + self.refresh.sizeHint().width() + \
            self.toggle.sizeHint().width() + self.status.fontMetrics().horizontalAdvance(PHASES['listening']) + 18
        if compact == self.compact:
            return
        self.compact = compact
        for widget in (self.output, self.refresh, self.toggle, self.status):
            self.toolbar.removeWidget(widget)
        self.toolbar.addWidget(self.output, 0, 0)
        self.toolbar.addWidget(self.refresh, 0, 1)
        if compact:
            self.toolbar.addWidget(self.toggle, 1, 1)
            self.toolbar.addWidget(self.status, 1, 0)
            self.toolbar.setColumnStretch(3, 0)
        else:
            self.toolbar.addWidget(self.toggle, 0, 2)
            self.toolbar.addWidget(self.status, 0, 3)
            self.toolbar.setColumnStretch(3, 2)
        self.toolbar.setColumnStretch(0, 3)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'toolbar'):
            self._layout_toolbar(event.size().width())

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
        self.toggle.setEnabled(bool(outputs))
        if outputs:
            self.on_status(Status('stopped'))

    @Slot()
    def toggle_capture(self):
        if self.stop is not None:
            self.stop_capture()
        elif (selected := self.output.currentData()) is not None:
            self.start_capture(selected)

    def start_capture(self, output, **test_options):
        """Start a fresh session; test sources and observers are explicit injections."""
        if self.stop is not None:
            raise RuntimeError('Захват уже запущен.')
        self.stop = Event()
        self.draft.clear()
        self.toggle.setText('Стоп')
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
        self.status.setText(message)
        self.status.setAccessibleDescription(message)
        self.status.setToolTip(f'{message}\nОчередь: {status.pending} блоков · старейший {status.oldest_ms:.0f} мс')
        if status.phase in ('finishing', 'lost', 'error') and self.stop is not None:
            self.toggle.setEnabled(False)

    @Slot(object)
    def on_text(self, update):
        """Append in a separate cursor and restore the reader's selection and scroll."""
        if update.confirmed:
            scrollbar = self.history.verticalScrollBar()
            position = scrollbar.value()
            selection = self.history.textCursor()
            anchor, cursor_position = selection.anchor(), selection.position()
            follow = position == scrollbar.maximum() and not selection.hasSelection()
            tail = QTextCursor(self.history.document())
            tail.movePosition(QTextCursor.MoveOperation.End)
            tail.beginEditBlock()
            for line in update.confirmed:
                if not self.history.document().isEmpty():
                    tail.insertBlock()
                tail.insertText(line)
            tail.endEditBlock()
            if not follow:
                selection.setPosition(anchor)
                selection.setPosition(cursor_position, QTextCursor.MoveMode.KeepAnchor)
                self.history.setTextCursor(selection)
            scrollbar.setValue(scrollbar.maximum() if follow else position)
        if self.draft.toPlainText() != update.provisional:
            self.draft.setPlainText(update.provisional)
            self.draft.verticalScrollBar().setValue(self.draft.verticalScrollBar().maximum())
        self.widget_updated.emit(update, perf_counter_ns())

    @Slot()
    def on_done(self):
        self.stop = None
        self.toggle.setText('Старт')
        self.toggle.setEnabled(self.output.count() > 0)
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
