"""Qt window and queued delivery of worker state, with no audio in the UI."""

from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from time import perf_counter_ns

from PySide6.QtCore import QEvent, QLineF, QPoint, QRect, QRectF, QSettings, Qt, Signal, Slot
from PySide6.QtGui import QIcon, QPainter, QPalette, QPen, QPixmap, QRegion, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                              QDoubleSpinBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox,
                              QPlainTextEdit, QPushButton, QRadioButton, QSizePolicy, QSpinBox, QSplitter,
                              QSplitterHandle, QTextEdit, QToolButton, QVBoxLayout, QWidget)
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
LANGUAGES = {'EN': 'Английские субтитры', 'RU': 'Русские субтитры', 'EN+RU': 'Английские и русские субтитры'}
LANGUAGE_PREFERENCE = 'translation-display'
DEFAULT_PAIRED_SCALE = 0.83
MAIN_FONT_PREFERENCE = 'caption-font-size-pt'
SUBTITLE_FONT_PREFERENCE = 'caption-subtitle-size-pt'
PAIR_GAP = 6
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


class _ElidedLabel(QLabel):
    """Keep the full accessible text while eliding the visible label at narrow widths."""

    def __init__(self, text):
        super().__init__(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(22)
        self.set_caption(text)

    def set_caption(self, text):
        self.full_text = text
        self.setAccessibleName(text)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self.full_text, Qt.TextElideMode.ElideRight,
                                                   self.contentsRect().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()


class _DragTitle(_ElidedLabel):
    """Use the spare width of the header as the system window-move target."""

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.window().windowHandle().startSystemMove():
            event.accept()
        else:
            super().mousePressEvent(event)


class _CloseButton(QPushButton):
    """Draw a centered cross over the button's native surface and focus state."""

    def paintEvent(self, event):
        super().paintEvent(event)
        side = min(self.width(), self.height())
        center = QRectF(self.rect()).center()
        x, y = center.x(), center.y()
        arm = side * 0.20
        pen = QPen(self.palette().color(QPalette.ColorRole.ButtonText))
        pen.setWidthF(side * 0.10)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(pen)
            painter.drawLine(QLineF(x - arm, y - arm, x + arm, y + arm))
            painter.drawLine(QLineF(x - arm, y + arm, x + arm, y - arm))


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

    def set_caption_size(self, points):
        """Resize the hypothesis text and keep following its end when already at the bottom."""
        font = self.font()
        if font.pointSizeF() == points:
            return
        scroll = self.verticalScrollBar()
        following = scroll.value() == scroll.maximum()
        font.setPointSizeF(points)
        self.setFont(font)
        self.setMinimumHeight(self.fontMetrics().lineSpacing() + 12)
        if following:
            scroll.setValue(scroll.maximum())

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
        start, end = _text_change(previous, current)
        # Python indexes code points. Qt positions count UTF-16 units.
        start_qt = _qt_length(previous[:start])
        end_qt = _qt_length(previous[:len(previous) - end])
        replacement = current[start:len(current) - end]
        replacement_end = start_qt + _qt_length(replacement)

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


@dataclass(frozen=True)
class _Paragraph:
    """A displayed paragraph identified by session, source line, offset and language."""

    key: tuple[int, int, int, str]
    text: str
    state: str = 'ready'
    paired: bool = False
    gap: bool = False
    source_map: tuple[tuple[int, int, int, int], ...] = ()

    def source_ranges(self):
        """The source-line slices and their Python offsets in the English version."""
        _, line, offset, _ = self.key
        return self.source_map or ((line, offset, offset + len(self.text), 0),)


def _qt_length(text):
    return len(text.encode('utf-16-le')) // 2


def _in_block(text):
    # Caption-internal newlines still wrap visibly without introducing a new identity in the document.
    return text.translate({10: 0x2028, 13: 0x2028, 0x2029: 0x2028})


def _default_translator():
    # Keep the native dependencies and file I/O in the translation worker.
    from .quickmt import DEFAULT_MODEL, QuickMT

    return QuickMT(DEFAULT_MODEL)


def _text_change(before, after):
    """Return the common prefix and suffix lengths in Python characters."""
    prefix = 0
    for left, right in zip(before, after):
        if left != right:
            break
        prefix += 1
    suffix = 0
    for left, right in zip(reversed(before[prefix:]), reversed(after[prefix:])):
        if left != right:
            break
        suffix += 1
    return prefix, suffix


class _UpperTranscript(QTextEdit):
    """Render selectable paragraphs with stable history and independently styled translations."""

    painted = Signal()
    background_alpha = 255

    def __init__(self):
        super().__init__(readOnly=True, acceptRichText=False, undoRedoEnabled=False)
        self._paragraphs = ()
        self._mode = 'EN'
        self._viewport_anchor = None
        self._subtitle_points = self.font().pointSizeF() * DEFAULT_PAIRED_SCALE
        self.viewport().setAutoFillBackground(False)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def paintEvent(self, event):
        _paint_background(self.viewport(), event.rect(), QPalette.ColorRole.Base, self.background_alpha)
        super().paintEvent(event)
        self.painted.emit()

    def resizeEvent(self, event):
        scroll = self.verticalScrollBar()
        following = scroll.value() == scroll.maximum()
        super().resizeEvent(event)
        if following:
            scroll.setValue(scroll.maximum())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, '_paragraphs'):
            for number, paragraph in enumerate(self._paragraphs):
                self._format(number, paragraph)

    def set_caption_sizes(self, main_points, subtitle_points):
        """Apply point sizes to existing text while keeping follow mode or the reading position."""
        scroll = self.verticalScrollBar()
        following = scroll.value() == scroll.maximum()
        anchor = self.cursorForPosition(QPoint(1, 1))
        top = self.cursorRect(anchor).top()
        self._viewport_anchor = None
        self._subtitle_points = subtitle_points
        font = self.font()
        if font.pointSizeF() != main_points:
            font.setPointSizeF(main_points)
            self.setFont(font)
            self.setMinimumHeight(self.fontMetrics().lineSpacing() + 12)
        else:
            for number, paragraph in enumerate(self._paragraphs):
                if paragraph.paired:
                    self._format(number, paragraph)
        if following:
            scroll.setValue(scroll.maximum())
        else:
            scroll.setValue(scroll.value() + self.cursorRect(anchor).top() - top)

    def _format(self, number, paragraph):
        cursor = QTextCursor(self.document().findBlockByNumber(number))
        block_format = QTextBlockFormat()
        block_format.setTopMargin(PAIR_GAP if number and paragraph.gap else 0)
        cursor.setBlockFormat(block_format)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        style = QTextCharFormat()
        if paragraph.paired:
            style.setFontPointSize(self._subtitle_points)
        style.setFontItalic(paragraph.state != 'ready')
        cursor.setCharFormat(style)
        cursor.setBlockCharFormat(style)

    def _rewrite(self, number, previous, current):
        """Change text inside an existing paragraph without replacing its neighbors."""
        if previous.text != current.text:
            prefix, suffix = _text_change(previous.text, current.text)
            cursor = QTextCursor(self.document().findBlockByNumber(number))
            position = cursor.position()
            cursor.setPosition(position + _qt_length(previous.text[:prefix]))
            cursor.setPosition(position + _qt_length(previous.text[:len(previous.text) - suffix]),
                               QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(_in_block(current.text[prefix:len(current.text) - suffix]))
        self._format(number, current)

    def _splice(self, start, stop, paragraphs):
        """Replace a contiguous set of paragraph identities, retaining adjacent document blocks."""
        document = self.document()
        insert = '\n'.join(_in_block(paragraph.text) for paragraph in paragraphs)
        end_of_document = document.characterCount() - 1
        start_position = document.findBlockByNumber(start).position() if start < len(self._paragraphs) else end_of_document
        if stop < len(self._paragraphs):
            stop_position = document.findBlockByNumber(stop).position()
            if paragraphs:
                insert += '\n'
        else:
            stop_position = end_of_document
            if start and start == stop:
                insert = '\n' + insert
            elif start and not paragraphs:
                start_position -= 1
        cursor = QTextCursor(document)
        cursor.setPosition(start_position)
        cursor.setPosition(stop_position, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(insert)

    def _capture_point(self, position):
        block = self.document().findBlock(position)
        number = block.blockNumber()
        if 0 <= number < len(self._paragraphs):
            return self._paragraphs[number], position - block.position()
        return None

    @staticmethod
    def _source_location(previous, column, *, trailing):
        """Convert a native caret to the source line that supplied that part of a paragraph."""
        ranges = previous.source_ranges()
        if previous.key[3] == 'ru':
            line, start, _, _ = ranges[0]
            return line, start
        text = previous.text.encode('utf-16-le')[:column * 2].decode('utf-16-le', errors='ignore')
        offset = len(text)
        for line, start, end, paragraph_start in reversed(ranges):
            if paragraph_start < offset or (not trailing and paragraph_start == offset):
                return line, min(end, start + offset - paragraph_start)
        return ranges[0][0], ranges[0][1]

    def _find_source(self, previous, column, positions, *, viewport, trailing):
        session, _, _, language = previous.key
        line, offset = self._source_location(previous, column, trailing=trailing)
        candidates = []
        for number, paragraph in enumerate(self._paragraphs):
            same_language = paragraph.key[3] == language
            if paragraph.key[0] != session or (not viewport and not same_language):
                continue
            for source_line, start, end, paragraph_start in paragraph.source_ranges():
                if source_line != line:
                    continue
                point = max(start, min(end, offset))
                boundary = point == (start if trailing else end)
                index = paragraph_start + point - start if paragraph.key[3] == 'en' else 0
                candidates.append((abs(point - offset), not same_language, boundary, number, index))
        if candidates:
            _, _, _, number, index = min(candidates)
            return number, _qt_length(self._paragraphs[number].text[:index])
        if viewport and positions:
            key = (session, line, offset, language)
            nearest = max((candidate for candidate in positions if candidate < key), default=min(positions))
            return positions[nearest], 0
        return None

    def _restore_point(self, point, positions, *, viewport=False, moved_source=False, trailing=False):
        """Map UTF-16 positions across local corrections or a change of display language."""
        if point is None:
            return None
        previous, column = point
        language = previous.key[3]
        number = None if moved_source and language == 'en' else positions.get(previous.key)
        if number is None and not viewport and language != 'en':
            return None
        same_paragraph = number is not None
        if not same_paragraph:
            match = self._find_source(previous, column, positions, viewport=viewport, trailing=trailing)
            if match is None:
                return None
            number, column = match
        current = self._paragraphs[number]
        if same_paragraph and previous.text != current.text:
            prefix, suffix = _text_change(previous.text, current.text)
            before_end = _qt_length(previous.text[:len(previous.text) - suffix])
            after_end = _qt_length(current.text[:len(current.text) - suffix])
            if column > _qt_length(previous.text[:prefix]):
                column = column + after_end - before_end if column >= before_end else after_end
        return self.document().findBlockByNumber(number).position() + min(column, _qt_length(current.text))

    def show_paragraphs(self, paragraphs, mode):
        """Patch the edited blocks and preserve the visible source anchor and selection."""
        moved_source = (mode == 'EN') != (self._mode == 'EN')
        self._mode = mode
        if paragraphs == self._paragraphs:
            return False
        previous = self._paragraphs
        scroll = self.verticalScrollBar()
        following = scroll.value() == scroll.maximum()
        first_visible = self.cursorForPosition(QPoint(1, 1))
        view_geometry = (scroll.value(), self.viewport().width())
        if self._viewport_anchor is not None and self._viewport_anchor[1:] == view_geometry:
            # A wrapped line can span two source lines. Keep the mapped logical caret
            # until the reader scrolls instead of snapping to that visual line's left edge.
            first_visible.setPosition(self._viewport_anchor[0])
        self._viewport_anchor = None
        top = self.cursorRect(first_visible).top()
        viewport = self._capture_point(first_visible.position())
        selection = self.textCursor()
        reverse_selection = selection.anchor() > selection.position()
        forward_selection = selection.position() > selection.anchor()
        anchor = self._capture_point(selection.anchor())
        caret = self._capture_point(selection.position())

        start = 0
        for left, right in zip(previous, paragraphs):
            if left.key != right.key:
                break
            start += 1
        suffix = 0
        for left, right in zip(reversed(previous[start:]), reversed(paragraphs[start:])):
            if left.key != right.key:
                break
            suffix += 1
        old_stop, stop = len(previous) - suffix, len(paragraphs) - suffix

        edit = QTextCursor(self.document())
        edit.beginEditBlock()
        changed_structure = start != old_stop or start != stop
        if changed_structure:
            self._splice(start, old_stop, paragraphs[start:stop])
            # A merge at the splice boundary can inherit the preceding paragraph's format.
            for number in range(start, min(stop + 1, len(paragraphs))):
                self._format(number, paragraphs[number])
        for number in range(start):
            if previous[number] != paragraphs[number]:
                self._rewrite(number, previous[number], paragraphs[number])
        for offset in range(suffix):
            if previous[old_stop + offset] != paragraphs[stop + offset]:
                self._rewrite(stop + offset, previous[old_stop + offset], paragraphs[stop + offset])
        edit.endEditBlock()
        self._paragraphs = paragraphs

        positions = {paragraph.key: index for index, paragraph in enumerate(paragraphs)}
        anchor = self._restore_point(anchor, positions, moved_source=moved_source, trailing=reverse_selection)
        caret = self._restore_point(caret, positions, moved_source=moved_source, trailing=forward_selection)
        if caret is not None:
            selection.setPosition(caret if anchor is None else anchor)
            selection.setPosition(caret, QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(selection)
        elif selection.hasSelection():
            selection.clearSelection()
            self.setTextCursor(selection)
        if following:
            scroll.setValue(scroll.maximum())
        elif (position := self._restore_point(viewport, positions, viewport=True, moved_source=moved_source)) is not None:
            first_visible.setPosition(position)
            scroll.setValue(scroll.value() + self.cursorRect(first_visible).top() - top)
            self._viewport_anchor = (position, scroll.value(), self.viewport().width())
        return True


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
    """Manage capture and recording, with queued translation delivery to the upper pane."""

    worker_status = Signal(object)
    worker_text = Signal(object)
    worker_done = Signal()
    widget_updated = Signal(object, object)
    recording_done = Signal(str)
    worker_translation = Signal(object)
    translation_computed = Signal(object)
    translation_rendered = Signal(object, object)

    def __init__(self, weights, *, enumerate_outputs=available_outputs, preferences=None,
                 translator_factory=None, translation_policy='early'):
        """Use an optional local translator factory. Policy selects S+F, only F, or English without translation."""
        super().__init__()
        if translation_policy not in ('early', 'final', 'off'):
            raise ValueError(f'Неизвестный режим перевода: {translation_policy}')
        self.weights = weights
        self.enumerate_outputs = enumerate_outputs
        self.preferences = preferences if preferences is not None else QSettings('Audio', 'Captions')
        self.translation = None
        self._waiting_for_translation = False
        self._toggle_description = ''
        self._toggle_hint = ''
        self._archived_translations = {}
        self.translation_mode = 'EN'
        if translation_policy != 'off':
            from .translation import TranslationController

            self.worker_translation.connect(self._on_translation, Qt.ConnectionType.QueuedConnection)
            self.translation = TranslationController(
                _default_translator if translator_factory is None else translator_factory,
                self.worker_translation.emit, final_only=translation_policy == 'final')
            remembered = self.preferences.value(LANGUAGE_PREFERENCE, 'EN+RU', type=str)
            self.translation_mode = remembered if remembered in LANGUAGES else 'EN+RU'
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
        self.setWindowTitle('Субтитры')
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumSize(230, 120)

        panel = _CaptionPanel()
        self.setCentralWidget(panel)
        panel.refresh_foreground(self.palette())
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(MARGIN_X, MARGIN_Y, MARGIN_X, MARGIN_Y)
        layout.setSpacing(4)

        header = QGridLayout()
        header.setSpacing(4)
        header.setColumnStretch(1, 1)
        self._header = header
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
        header.addWidget(self.menu_button, 0, 0)

        self._title = _DragTitle('Субтитры')
        self._title.setContentsMargins(3, 0, 0, 0)
        header.addWidget(self._title, 0, 1)
        self.language_buttons = {}
        self._language_bar = None
        self._language_wraps = False
        if self.translation is not None:
            language_bar = QWidget()
            self._language_bar = language_bar
            language_bar.setAccessibleName('Язык верхних субтитров')
            languages = QHBoxLayout(language_bar)
            languages.setContentsMargins(0, 0, 0, 0)
            languages.setSpacing(1)
            self.language_group = QButtonGroup(language_bar)
            for label, description in LANGUAGES.items():
                button = QRadioButton(label)
                button.setAccessibleName(description)
                button.setToolTip(description)
                button.setStyleSheet(
                    'QRadioButton { spacing: 0; padding: 0 3px; border: 1px solid palette(mid); border-radius: 3px; }'
                    'QRadioButton::indicator { image: none; width: 0; height: 0; }'
                    'QRadioButton:checked { background: palette(highlight); color: palette(highlighted-text); }'
                    'QRadioButton:focus { border: 2px solid palette(text); }')
                self.language_group.addButton(button)
                self.language_buttons[label] = button
                languages.addWidget(button)
                button.clicked.connect(lambda checked, mode=label: self.set_translation_mode(mode) if checked else None)
            self.language_buttons[self.translation_mode].setChecked(True)
            header.addWidget(language_bar, 0, 2)
        self.record_button = QPushButton('● REC')
        self.record_button.setAccessibleName('Остановить запись аудио')
        self.record_button.setToolTip('Идёт запись MP3. Нажмите, чтобы остановить запись.')
        self.record_button.setStyleSheet(FAULT_STYLE)
        self.record_button.clicked.connect(self.stop_recording)
        self.record_button.hide()
        header.addWidget(self.record_button, 0, 3)
        self.toggle = QPushButton('Старт')
        self.toggle.clicked.connect(self.toggle_capture)
        header.addWidget(self.toggle, 0, 4)
        self.close_button = _CloseButton()
        self.close_button.setAccessibleName('Закрыть окно')
        self.close_button.setToolTip('Закрыть окно')
        self.close_button.clicked.connect(self.close)
        header.addWidget(self.close_button, 0, 5)
        self._size_header_controls()

        if self.translation is not None:
            self.translation_status = QWidget()
            diagnostic = QHBoxLayout(self.translation_status)
            diagnostic.setContentsMargins(0, 0, 0, 0)
            diagnostic.setSpacing(4)
            self.translation_error = _ElidedLabel('Перевод недоступен')
            self.translation_error.setTextFormat(Qt.TextFormat.PlainText)
            diagnostic.addWidget(self.translation_error, 1)
            self.retry_translation = QPushButton('Повторить')
            self.retry_translation.setAccessibleName('Повторить загрузку переводчика')
            self.retry_translation.clicked.connect(self._retry_translation)
            diagnostic.addWidget(self.retry_translation)
            self.translation_status.hide()
            layout.addWidget(self.translation_status)

        self._build_settings()

        self.history = _UpperTranscript()
        self.history.setAccessibleName('Текст субтитров')
        self.history.setPlaceholderText('Здесь появятся субтитры.')
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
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
        translation_controls = (self._language_bar, self.retry_translation) if self.translation else ()
        self.border = _ResizeBorder(panel, (self.menu_button, *translation_controls, self.record_button, self.toggle,
                                           self.close_button, divider, self.history.verticalScrollBar(),
                                           self.draft.verticalScrollBar()))
        self.splitter.splitterMoved.connect(self.border.update_mask)

        error_actions = (self.retry_translation,) if self.translation else ()
        tab_order = (self.menu_button, *self.language_buttons.values(), self.record_button,
                     self.toggle, self.close_button, *error_actions, self.history, divider)
        for previous, following in zip(tab_order, tab_order[1:]):
            self.setTabOrder(previous, following)
        self.worker_status.connect(self.on_status, Qt.ConnectionType.QueuedConnection)
        self.worker_text.connect(self.on_text, Qt.ConnectionType.QueuedConnection)
        self.worker_done.connect(self.on_done, Qt.ConnectionType.QueuedConnection)
        self.recording_done.connect(self.on_recording_done, Qt.ConnectionType.QueuedConnection)
        self.history.painted.connect(self._count_paint)
        self.draft.painted.connect(self._count_paint)
        self.background_transparency.valueChanged.connect(self._apply_background_transparency)
        self._apply_background_transparency(self.background_transparency.value())
        self._apply_caption_font_sizes()
        self.statistics = StatisticsDialog(self)
        self.resize(560, 230)
        self._layout_header()
        self._draft_height = 2 * self.draft.fontMetrics().lineSpacing() + 13
        self.splitter.setSizes([145, self._draft_height])
        if not self.show_draft.isChecked():
            self.draft.hide()
        self.border.setGeometry(panel.rect())
        self.refresh_outputs()
        if self.translation is not None:
            self.translation.warmup()

    def _menu_icon(self):
        # Draw the menu glyph independently of font fallback in a narrow header.
        pixmap = QPixmap(16, 16)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            painter.setPen(self.palette().color(QPalette.ColorRole.ButtonText))
            for y in (4, 8, 12):
                painter.drawLine(3, y, 12, y)
        return QIcon(pixmap)

    def _size_header_controls(self):
        height = max(24, self.toggle.sizeHint().height() + 2)
        self.menu_button.setFixedSize(height, height)
        self.close_button.setFixedSize(height, height)
        self.toggle.setMinimumWidth(self.toggle.fontMetrics().horizontalAdvance('Старт') + 28)
        for button in (self.toggle, self.record_button, *self.language_buttons.values()):
            button.setFixedHeight(height)

    def _layout_header(self):
        """Wrap the language group as a unit if the title bar cannot fit its labels."""
        if self._language_bar is None:
            return
        controls = (self.menu_button, self.record_button, self.toggle, self.close_button)
        widths = [max(button.minimumWidth(), button.minimumSizeHint().width())
                  for button in controls if not button.isHidden()]
        spacing = self._header.spacing()
        actions_width = sum(widths) + self._title.minimumWidth() + spacing * len(widths)
        language_width = self._language_bar.sizeHint().width()
        margins = 2 * MARGIN_X
        self.setMinimumWidth(max(230, max(actions_width, language_width) + margins))
        wraps = self.width() < actions_width + spacing + language_width + margins
        if wraps != self._language_wraps:
            self._language_wraps = wraps
            self._header.removeWidget(self._language_bar)
            if wraps:
                self._header.addWidget(self._language_bar, 1, 0, 1, 6, Qt.AlignmentFlag.AlignRight)
            else:
                self._header.addWidget(self._language_bar, 0, 2)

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
        font = self.font()
        main_points = font.pointSizeF() if font.pointSizeF() > 0 else 72 * font.pixelSize() / self.logicalDpiY()
        self.main_font_size = self._font_size_control(MAIN_FONT_PREFERENCE, main_points)
        self.subtitle_font_size = self._font_size_control(SUBTITLE_FONT_PREFERENCE, main_points * DEFAULT_PAIRED_SCALE)
        appearance.addRow('Размер &основного текста', self.main_font_size)
        appearance.addRow('Размер &подстрочника (EN+RU)', self.subtitle_font_size)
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

    def _font_size_control(self, preference, default):
        control = QDoubleSpinBox()
        control.setRange(6, 72)
        control.setDecimals(1)
        control.setSuffix(' пт')
        control.setValue(self.preferences.value(preference, default, type=float))
        control.valueChanged.connect(lambda size: self.preferences.setValue(preference, size))
        control.valueChanged.connect(self._apply_caption_font_sizes)
        return control

    @Slot()
    def _apply_caption_font_sizes(self):
        main_points = self.main_font_size.value()
        self.history.set_caption_sizes(main_points, self.subtitle_font_size.value())
        self.draft.set_caption_size(main_points)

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
        transcript = '\n'.join(row.top for _, row in self._ordered_rows() if row.final and row.top)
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
        self._archived_translations.clear()
        if self.translation is not None:
            self.translation.reset()
            self._waiting_for_translation = False
            self._update_translation_status()
            self._update_toggle()
        self._render_upper()
        self.draft.clear()

    def set_translation_mode(self, mode):
        """Switch the upper projection for the current session and history without scheduling translations."""
        if mode not in LANGUAGES:
            raise ValueError(f'Неизвестный язык субтитров: {mode}')
        if self.translation is None or mode == self.translation_mode:
            return
        self.translation_mode = mode
        self.language_buttons[mode].setChecked(True)
        self.preferences.setValue(LANGUAGE_PREFERENCE, mode)
        self._render_upper()

    def _translation_paragraphs(self):
        paired = self.translation_mode == 'EN+RU'
        sessions = (*self._archived_translations.items(), (self._session_number, self.translation.blocks))
        for session, blocks in sessions:
            for block in blocks:
                key = (session, *block.key)
                if paired:
                    yield _Paragraph((*key, 'en'), block.english, gap=True, source_map=block.source_map)
                state = block.state
                if block.russian:
                    russian = block.russian
                elif session != self._session_number:
                    russian = 'Перевод не завершён'
                    if not paired:
                        russian += f' · {block.english}'
                elif state == 'error':
                    russian = 'Перевод недоступен' if paired else block.english
                else:
                    russian = 'Уточняется…' if state == 'updating' else 'Переводится…'
                yield _Paragraph((*key, 'ru'), russian, state, paired, gap=not paired, source_map=block.source_map)

    def _render_upper(self, ordered=None):
        if self.translation_mode == 'EN':
            if ordered is None:
                ordered = self._ordered_rows()
            paragraphs = tuple(_Paragraph((*key, 0, 'en'), row.top, source_map=((key[1], 0, len(row.top), 0),))
                               for key, row in ordered if row.top)
        else:
            paragraphs = tuple(self._translation_paragraphs())
        return self.history.show_paragraphs(paragraphs, self.translation_mode)

    def translation_queue_load(self):
        """Return the number waiting, worker activity, and oldest request age in milliseconds."""
        return self.translation.queue_load() if self.translation is not None else (0, False, 0.0)

    def _update_translation_status(self):
        reason = self.translation.error
        if reason:
            headline = ' '.join(reason.split())
            self.translation_error.set_caption(f'Перевод недоступен. {headline}')
            self.translation_error.setToolTip(reason)
            self.retry_translation.setToolTip(reason)
            self.translation_status.show()
        elif not self.translation_status.isHidden():
            if self.retry_translation.hasFocus():
                self.language_buttons[self.translation_mode].setFocus()
            self.translation_status.hide()

    @Slot()
    def _retry_translation(self):
        self.translation.retry()
        self._update_translation_status()
        self._render_upper()

    @Slot(object)
    def _on_translation(self, result):
        """Receive a worker result on the Qt thread and report changes to the visible document."""
        if self.closing:
            return
        self.translation_computed.emit(result)
        changed = self.translation.accept(result)
        self._update_translation_status()
        rendered = changed and self.translation_mode != 'EN' and self._render_upper()
        rendered_ns = perf_counter_ns() if rendered else None
        if self._waiting_for_translation and not self.translation.draining:
            self._waiting_for_translation = False
            self._update_toggle()
        if rendered_ns is not None:
            self.translation_rendered.emit(result, rendered_ns)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'border'):
            self._layout_header()
            self.border.setGeometry(self.centralWidget().rect())
            self.border.update_mask()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and self.centralWidget() is not None:
            self.centralWidget().refresh_foreground(self.palette())
        if event.type() == QEvent.Type.FontChange and hasattr(self, 'border'):
            self._size_header_controls()
            self._layout_header()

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
        elif self._waiting_for_translation:
            return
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
        if self._waiting_for_translation:
            raise RuntimeError('Завершается перевод предыдущего сеанса.')
        self.stop = Event()
        self.fault = ''
        if self.translation is not None:
            if self.translation.blocks:
                self._archived_translations[self._session_number] = self.translation.blocks
            self.translation.reset()
            self._update_translation_status()
        self._session_number += 1
        self._render_upper()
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
        self._layout_header()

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
            self._layout_header()

    @Slot(str)
    def on_recording_done(self, error):
        was_focused = self.record_button.hasFocus()
        self._recording_input = self._recording = None
        self.record_button.hide()
        self._layout_header()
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
        self._toggle_description = message
        self._toggle_hint = f'{message}\nОчередь: {status.pending} блоков · старейший {status.oldest_ms:.0f} мс'
        self._update_toggle()

    def _update_toggle(self):
        running = self.stop is not None
        self.toggle.setText('Стоп' if running or self.fault else 'Старт')
        drain = 'Завершается перевод предыдущего сеанса…' if self._waiting_for_translation else ''
        self.toggle.setAccessibleDescription(drain or self._toggle_description)
        self.toggle.setToolTip(drain or self._toggle_hint)
        desired_style = FAULT_STYLE if self.fault else ''
        if self.toggle.styleSheet() != desired_style:
            self.toggle.setStyleSheet(desired_style)
        if running:
            self.toggle.setEnabled(self.phase not in ('finishing', 'lost', 'error'))
        else:
            self.toggle.setEnabled(not self._waiting_for_translation and self._recording is None
                                   and bool(self.output.count() or self.fault))

    def _ordered_rows(self):
        return sorted(self._rows.items(), key=lambda item: (item[0][0], item[1].start_s, item[0][1]))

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
        if self.translation is not None:
            self.translation.update(update.lines, update.removed)
        upper = self._render_upper(ordered)
        lower = self.draft.show_text('\n'.join(row.tail for _, row in ordered if row.tail))
        if self.stats is not None and self.stats.ended is None:
            self.stats.observe_text(update)
            self.stats.upper_updates += upper
            self.stats.lower_updates += lower
        self.widget_updated.emit(update, perf_counter_ns())

    @Slot()
    def on_done(self):
        self.stop_recording()
        if self.translation is not None:
            self.translation.finish()
            self._waiting_for_translation = self.translation.draining
            self._render_upper()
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
        self.closing = True
        if self.stop is None and self._recording is None and self._recording_warning is None:
            if self.translation is not None:
                self.translation.close()
            super().closeEvent(event)
        else:
            self.stop_capture()
            self.stop_recording()
            event.ignore()
