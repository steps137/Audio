"""Qt window and queued delivery of worker state, with no audio in the UI."""

from pathlib import Path
from threading import Event, Thread
from time import perf_counter_ns

from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, Qt, Signal, Slot
from PySide6.QtGui import QIcon, QPainter, QPalette, QPixmap, QRegion, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QMainWindow,
                               QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QSplitterHandle,
                               QToolButton, QVBoxLayout, QWidget)
from shiboken6 import isValid

from .recording import Recording
from .session import Status, run_session
from .session_stats import SessionStats
from .stabilizer import Settings
from .statistics_window import StatisticsDialog, choose_save, save_utf8
from .wasapi import available_outputs


PHASES = {'loading': 'Загрузка модели…', 'waiting': 'Ожидание звука', 'listening': 'Есть сигнал',
          'finishing': 'Завершение…', 'stopped': 'Остановлено', 'lost': 'Потеря выхода', 'error': 'Ошибка'}
MARGIN_X = 6
MARGIN_Y = 5
RESIZE_MARGIN = 12
DIVIDER_HEIGHT = 10
MAX_BACKGROUND_TRANSPARENCY = 50  # Keep a visible backing behind the captions.
FAULT_STYLE = '''QPushButton { background: #b42318; color: white; border: 1px solid #8a1c13; border-radius: 4px; }
                 QPushButton:focus { border: 2px solid #ffffff; }
                 QPushButton:hover:enabled { background: #9e2118; }'''


def _paint_background(widget, rect, role, alpha):
    color = widget.palette().color(role)
    color.setAlpha(alpha)
    with QPainter(widget) as painter:
        # Replace the underlying pixels so stacked backgrounds do not accumulate opacity.
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(rect, color)


class _CaptionPanel(QWidget):
    """Paint the window surface separately from its text and controls."""

    background_alpha = 255

    def refresh_foreground(self, theme):
        """Keep the theme's foreground colors at full opacity on the caption surface."""
        palette = QPalette()
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
            for role in (QPalette.ColorRole.Text, QPalette.ColorRole.HighlightedText, QPalette.ColorRole.WindowText):
                color = theme.color(group, role)
                color.setAlpha(255)
                palette.setColor(group, role, color)
        self.setPalette(palette)

    def paintEvent(self, event):
        _paint_background(self, event.rect(), QPalette.ColorRole.Window, self.background_alpha)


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
        if panel is None or not isValid(panel):
            return
        inside = self.rect().adjusted(RESIZE_MARGIN, RESIZE_MARGIN, -RESIZE_MARGIN, -RESIZE_MARGIN)
        region = QRegion(self.rect()).subtracted(QRegion(inside))
        for control in self.controls:
            if isValid(control) and control.isVisibleTo(panel):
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

    painted = Signal()
    background_alpha = 255

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.viewport().setAutoFillBackground(False)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def paintEvent(self, event):
        _paint_background(self.viewport(), event.rect(), QPalette.ColorRole.Base, self.background_alpha)
        super().paintEvent(event)
        self.painted.emit()

    def show_text(self, current):
        """Edit the changed range and retain the reading position and selection."""
        previous = self.toPlainText()
        if current == previous:
            return False
        scroll = self.verticalScrollBar()
        position = scroll.value()
        following = position == scroll.maximum()
        selection = self.textCursor()
        anchor, caret = selection.anchor(), selection.position()
        start = 0
        for left, right in zip(previous, current):
            if left != right:
                break
            start += 1
        end = 0
        for left, right in zip(reversed(previous[start:]), reversed(current[start:])):
            if left != right:
                break
            end += 1
        # Python indexes code points. Qt positions count UTF-16 units.
        start_qt = len(previous[:start].encode('utf-16-le')) // 2
        end_qt = len(previous[:len(previous) - end].encode('utf-16-le')) // 2
        replacement = current[start:len(current) - end]
        replacement_end = start_qt + len(replacement.encode('utf-16-le')) // 2

        def after_edit(index):
            if index <= start_qt:
                return index
            if index >= end_qt:
                return index + replacement_end - end_qt
            return replacement_end

        cursor = QTextCursor(self.document())
        cursor.setPosition(start_qt)
        cursor.setPosition(end_qt, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(replacement)
        selection.setPosition(after_edit(anchor))
        selection.setPosition(after_edit(caret), QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(selection)
        scroll.setValue(scroll.maximum() if following else position)
        return True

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
    """Manage capture and recording with one projection for both transcript panes."""

    worker_status = Signal(object)
    worker_text = Signal(object)
    worker_done = Signal()
    widget_updated = Signal(object, object)
    recording_done = Signal(str)

    def __init__(self, weights, *, enumerate_outputs=available_outputs, preferences=None):
        super().__init__()
        self.weights = weights
        self.enumerate_outputs = enumerate_outputs
        self.preferences = preferences if preferences is not None else QSettings('Audio', 'Captions')
        self.stop = None
        self.closing = False
        self.phase = 'stopped'
        self.fault = ''
        self.stats = None
        self._rows = {}
        self._session_number = 0
        self._draft_height = 0
        self._recording = self._recording_input = None
        self._recording_warning = None
        self.setWindowTitle('Английские субтитры')
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumSize(230, 120)

        panel = _CaptionPanel()
        self.setCentralWidget(panel)
        panel.refresh_foreground(self.palette())
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(MARGIN_X, MARGIN_Y, MARGIN_X, MARGIN_Y)
        layout.setSpacing(4)

        header = QHBoxLayout()
        header.setSpacing(4)
        layout.addLayout(header)
        self.menu_button = QToolButton()
        self.menu_button.setIcon(self._menu_icon())
        self.menu_button.setAccessibleName('Меню')
        self.menu_button.setToolTip('Меню')
        self.menu_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_button.setStyleSheet('QToolButton::menu-indicator { image: none; }')
        self.menu = QMenu(self.menu_button)
        self.menu.addAction('Настройки…', self.open_settings)
        self.menu.addAction('Статистика…', self.open_statistics)
        self.record_action = self.menu.addAction('Начать запись аудио…', self.toggle_recording)
        self.menu.addSeparator()
        self.export_action = self.menu.addAction('Экспорт…', self.export_transcript)
        self.reset_action = self.menu.addAction('Сброс', self.reset_transcript)
        self.menu.aboutToShow.connect(self._prepare_menu)
        self.menu_button.setMenu(self.menu)
        header.addWidget(self.menu_button)

        title = _DragTitle('Субтитры')
        title.setContentsMargins(3, 0, 0, 0)
        header.addWidget(title, 1)
        self.record_button = QPushButton('● REC')
        self.record_button.setAccessibleName('Остановить запись аудио')
        self.record_button.setToolTip('Идёт запись MP3. Нажмите, чтобы остановить запись.')
        self.record_button.setStyleSheet(FAULT_STYLE)
        self.record_button.clicked.connect(self.stop_recording)
        self.record_button.hide()
        header.addWidget(self.record_button)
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
        self.record_button.setFixedHeight(control_height)

        self._build_settings()

        self.history = _Transcript(readOnly=True)
        self.history.setAccessibleName('Текст субтитров')
        self.history.setPlaceholderText('Здесь появятся субтитры.')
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
        self.border = _ResizeBorder(panel, (self.menu_button, self.record_button, self.toggle, self.close_button, divider,
                                           self.history.verticalScrollBar(), self.draft.verticalScrollBar()))
        self.splitter.splitterMoved.connect(self.border.update_mask)

        self.setTabOrder(self.menu_button, self.record_button)
        self.setTabOrder(self.record_button, self.toggle)
        self.setTabOrder(self.toggle, self.close_button)
        self.setTabOrder(self.close_button, self.history)
        self.setTabOrder(self.history, divider)
        self.worker_status.connect(self.on_status, Qt.ConnectionType.QueuedConnection)
        self.worker_text.connect(self.on_text, Qt.ConnectionType.QueuedConnection)
        self.worker_done.connect(self.on_done, Qt.ConnectionType.QueuedConnection)
        self.recording_done.connect(self.on_recording_done, Qt.ConnectionType.QueuedConnection)
        self.history.painted.connect(self._count_paint)
        self.draft.painted.connect(self._count_paint)
        self.background_transparency.valueChanged.connect(self._apply_background_transparency)
        self._apply_background_transparency(self.background_transparency.value())
        self.statistics = StatisticsDialog(self)
        self.resize(560, 230)
        self._draft_height = 2 * self.draft.fontMetrics().lineSpacing() + 13
        self.splitter.setSizes([145, self._draft_height])
        if not self.show_draft.isChecked():
            self.draft.hide()
        self.border.setGeometry(panel.rect())
        self.refresh_outputs()

    def _menu_icon(self):
        # Draw the menu glyph independently of font fallback in a narrow header.
        pixmap = QPixmap(16, 16)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            painter.setPen(self.palette().color(QPalette.ColorRole.ButtonText))
            for y in (4, 8, 12):
                painter.drawLine(3, y, 12, y)
        return QIcon(pixmap)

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
        self.show_draft = QCheckBox('Показывать окно гипотез')
        self.show_draft.setChecked(self.preferences.value('draft-visible', True, type=bool))
        self.show_draft.toggled.connect(self._show_draft)
        settings_layout.addWidget(self.show_draft)
        appearance = QFormLayout()
        self.background_transparency = QSpinBox()
        self.background_transparency.setRange(0, MAX_BACKGROUND_TRANSPARENCY)
        self.background_transparency.setSingleStep(5)
        self.background_transparency.setSuffix(' %')
        self.background_transparency.setValue(self.preferences.value('background-transparency', 0, type=int))
        self.background_transparency.valueChanged.connect(
            lambda value: self.preferences.setValue('background-transparency', value))
        appearance.addRow('Прозрачность &фона', self.background_transparency)
        settings_layout.addLayout(appearance)
        self.experimental = QGroupBox('Экспериментальные настройки')
        form = QFormLayout(self.experimental)
        self.mode = QComboBox()
        self.mode.addItem('Мягкая стабилизация', False)
        self.mode.addItem('Ожидание финала', True)
        self.confirmations = QComboBox()
        self.portion = QComboBox()
        for number in (2, 3):
            self.confirmations.addItem(str(number), number)
        for number in (1, 2, 3):
            self.portion.addItem(str(number), number)
        for control, key, default in ((self.mode, 'final-only', False),
                                      (self.confirmations, 'confirmations', 2), (self.portion, 'portion', 3)):
            index = control.findData(self.preferences.value(key, default, type=type(default)))
            control.setCurrentIndex(index if index >= 0 else control.findData(default))
            control.currentIndexChanged.connect(lambda _, box=control, name=key:
                                                self.preferences.setValue(name, box.currentData()))
        self.timer = QCheckBox('Переносить неполную порцию через 1 с')
        self.timer.setChecked(self.preferences.value('portion-timer', True, type=bool))
        self.timer.toggled.connect(lambda value: self.preferences.setValue('portion-timer', value))
        form.addRow('&Режим', self.mode)
        form.addRow('&Подтверждения', self.confirmations)
        form.addRow('Слов в порции', self.portion)
        form.addRow(self.timer)
        self.mode.currentIndexChanged.connect(self._enable_soft_options)
        self._enable_soft_options()
        settings_layout.addWidget(self.experimental)
        settings_layout.addWidget(QLabel('Режим распознавания применяется при следующем запуске.'))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText('Закрыть')
        buttons.rejected.connect(self.settings.reject)
        settings_layout.addWidget(buttons)

    @Slot(int)
    def _apply_background_transparency(self, percent):
        """Update the painted surfaces, leaving text and control palettes intact."""
        alpha = round(255 * (100 - percent) / 100)
        panel = self.centralWidget()
        panel.background_alpha = alpha
        panel.update()
        for area in (self.history, self.draft):
            area.background_alpha = alpha
            area.viewport().update()

    def _enable_soft_options(self):
        for control in (self.confirmations, self.portion, self.timer):
            control.setEnabled(not self.mode.currentData())

    def _show_draft(self, shown):
        self.preferences.setValue('draft-visible', shown)
        if shown:
            self.draft.show()
            available = self.splitter.height() - DIVIDER_HEIGHT
            self.splitter.setSizes([max(self.history.minimumHeight(), available - self._draft_height),
                                    self._draft_height])
        else:
            self._draft_height = self.splitter.sizes()[1] or self._draft_height
            if self.splitter.handle(1).hasFocus():
                self.history.setFocus()
            self.draft.hide()
        self.border.update_mask()

    @Slot()
    def open_statistics(self):
        self.statistics.show()
        self.statistics.raise_()
        self.statistics.activateWindow()

    @Slot()
    def open_settings(self):
        self.settings.exec()

    @Slot()
    def _prepare_menu(self):
        self.export_action.setEnabled(any(row.final and row.top for row in self._rows.values()))
        self.reset_action.setEnabled(not self.history.document().isEmpty() or not self.draft.document().isEmpty())
        recording = self._recording_input is not None
        self.record_action.setText('Остановить запись' if recording else 'Начать запись аудио…')
        self.record_action.setEnabled(recording or (self._recording is None and self._can_record()))

    @Slot()
    def export_transcript(self):
        """Save a snapshot of the confirmed text to a user-selected UTF-8 file."""
        transcript = '\n'.join(row.top for row in self._ordered_rows() if row.final and row.top)
        if not transcript:
            return
        destination, _ = QFileDialog.getSaveFileName(self, 'Экспорт расшифровки', 'transcript.txt',
                                                     'Текстовые файлы (*.txt)')
        if not destination:
            return
        save_utf8(self, destination, transcript + '\n')

    @Slot()
    def reset_transcript(self):
        """Clear both display fields. New recognition events can still arrive."""
        self._rows.clear()
        self.history.clear()
        self.draft.clear()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'border'):
            self.border.setGeometry(self.centralWidget().rect())
            self.border.update_mask()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and self.centralWidget() is not None:
            self.centralWidget().refresh_foreground(self.palette())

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
        if self.stop is not None or self._recording is not None:
            raise RuntimeError('Захват уже запущен.')
        self.stop = Event()
        self.fault = ''
        self._session_number += 1
        self.capture_output = output
        settings = test_options.pop('settings', Settings(self.confirmations.currentData(), self.portion.currentData(),
                                                         self.timer.isChecked(), self.mode.currentData()))
        self.stats = SessionStats(settings, perf_counter_ns(), output)
        self.experimental.setEnabled(False)
        self.output.setEnabled(False)
        self.refresh.setEnabled(False)
        self.on_status(Status('loading'))
        Thread(target=self._run_capture, args=(output, self.stop, settings, test_options), name='captions').start()

    def _run_capture(self, output, stop, settings, test_options):
        try:
            run_session(output, self.weights, stop, self.worker_status.emit, self.worker_text.emit,
                        settings=settings, record_pcm=self._record_pcm, **test_options)
        except Exception as error:
            self.worker_status.emit(Status('error', str(error)))
        finally:
            self.worker_done.emit()

    def stop_capture(self):
        """Signal the worker; final text continues to arrive until it closes."""
        if self.stop is not None and not self.stop.is_set():
            self.stop.set()
            self.stop_recording()
            self.on_status(Status('finishing'))

    def _can_record(self):
        return (self.stop is not None and not self.stop.is_set() and not self.fault
                and self.phase in ('waiting', 'listening'))

    @Slot()
    def toggle_recording(self):
        if self._recording_input is not None:
            self.stop_recording()
            return
        if self._recording is not None or not self._can_record():
            return
        session = self.stop
        destination = choose_save(self, 'Записать звук выбранного выхода', 'captions.mp3', 'MP3 (*.mp3)', 'mp3')
        if not destination or self.stop is not session or not self._can_record():
            return
        if Path(destination).suffix.lower() != '.mp3':
            QMessageBox.warning(self, 'Запись MP3', 'Выберите имя файла с расширением .mp3.')
            return
        self._start_recording(Path(destination))

    def _start_recording(self, destination):
        output = self.capture_output
        sink = Recording(destination, output.rate, output.channels, self.recording_done.emit)
        sink.start()
        self._recording = sink
        self._recording_input = (sink, perf_counter_ns(), output.rate, output.channels * 2)
        self.record_button.setText('● REC')
        self.record_button.setAccessibleName('Остановить запись аудио')
        self.record_button.setEnabled(True)
        self.record_button.show()

    def _record_pcm(self, data, arrived):
        """Capture callback reads the current sink and rejects audio from before activation."""
        active = self._recording_input
        if active is not None and arrived >= active[1]:
            sink, started, rate, frame_bytes = active
            # The callback timestamp is the observed end of the PCM block. Slice
            # at the first complete frame at or after activation.
            after = (arrived - started) * rate // 1_000_000_000
            if after:
                sink.offer(data[-after * frame_bytes:])

    @Slot()
    def stop_recording(self):
        active = self._recording_input
        if active is not None:
            self._recording_input = None
            active[0].stop()
            if self.record_button.hasFocus():
                self.menu_button.setFocus()
            self.record_button.setText('MP3…')
            self.record_button.setAccessibleName('Завершение записи MP3')
            self.record_button.setEnabled(False)

    @Slot(str)
    def on_recording_done(self, error):
        was_focused = self.record_button.hasFocus()
        self._recording_input = self._recording = None
        self.record_button.hide()
        if was_focused:
            self.menu_button.setFocus()
        self._update_toggle()
        if error:
            message = QMessageBox(QMessageBox.Icon.Warning, 'Ошибка записи MP3', error,
                                  QMessageBox.StandardButton.Ok, self)
            message.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            if self.closing:
                self._recording_warning = message
                message.finished.connect(self._recording_warning_closed)
            message.show()
        if self.closing and self.stop is None:
            self.close()

    def _recording_warning_closed(self):
        self._recording_warning = None
        if self.closing and self.stop is None:
            self.close()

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
            self.stop_recording()
        if self.stats is not None and self.stats.ended is None:
            self.stats.observe_status(status)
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
            self.toggle.setEnabled(self._recording is None and bool(self.output.count() or self.fault))

    def _ordered_rows(self):
        return [self._rows[key] for key in sorted(self._rows,
                key=lambda key: (key[0], self._rows[key].start_s, key[1]))]

    def _count_paint(self):
        if self.stats is not None and self.stats.ended is None:
            self.stats.paints += 1

    @Slot(object)
    def on_text(self, update):
        """Apply both panes in one Qt event from the same ordered line states."""
        for key in update.removed:
            self._rows.pop((self._session_number, key), None)
        for row in update.lines:
            self._rows[self._session_number, row.line_id] = row
        ordered = self._ordered_rows()
        upper = self.history.show_text('\n'.join(row.top for row in ordered if row.top))
        lower = self.draft.show_text('\n'.join(row.tail for row in ordered if row.tail))
        if self.stats is not None and self.stats.ended is None:
            self.stats.observe_text(update)
            self.stats.upper_updates += upper
            self.stats.lower_updates += lower
        self.widget_updated.emit(update, perf_counter_ns())

    @Slot()
    def on_done(self):
        self.stop_recording()
        if self.stats is not None:
            self.stats.ended = perf_counter_ns()
        self.stop = None
        self._update_toggle()
        self.output.setEnabled(True)
        self.refresh.setEnabled(True)
        self.experimental.setEnabled(True)
        if self.closing:
            self.close()

    def closeEvent(self, event):
        if self.stop is None and self._recording is None and self._recording_warning is None:
            super().closeEvent(event)
        else:
            self.closing = True
            self.stop_capture()
            self.stop_recording()
            event.ignore()
