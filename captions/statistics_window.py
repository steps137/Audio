"""Non-modal session measurements and explicit UTF-8 exports."""

from time import perf_counter_ns

from PySide6.QtCore import QIODevice, QSaveFile, QTimer
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFileDialog, QMessageBox, QPlainTextEdit, QVBoxLayout


def save_utf8(parent, destination, text):
    """Publish an entire UTF-8 snapshot, showing an error if Qt cannot save it."""
    data = text.encode('utf-8')
    file = QSaveFile(destination)
    if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
        QMessageBox.warning(parent, 'Ошибка экспорта', file.errorString())


def choose_save(parent, title, name, name_filter, suffix):
    """Resolve the extension in the save dialog, including overwrite confirmation."""
    picker = QFileDialog(parent, title, name, name_filter)
    picker.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
    picker.setDefaultSuffix(suffix)
    return picker.selectedFiles()[0] if picker.exec() else ''


class StatisticsDialog(QDialog):
    """Show current or last session counters without blocking the caption window."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('Статистика субтитров')
        self.resize(530, 415)
        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setAccessibleName('Показатели сеанса')
        self.text.setTabChangesFocus(True)
        layout.addWidget(self.text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText('Закрыть')
        buttons.rejected.connect(self.reject)
        self.save = buttons.addButton('Сохранить в Markdown…', QDialogButtonBox.ButtonRole.ActionRole)
        self.save.clicked.connect(self.export)
        layout.addWidget(buttons)
        self.refresh_timer = QTimer(self, interval=500)
        self.refresh_timer.timeout.connect(self.refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.refresh_timer.start()

    def hideEvent(self, event):
        self.refresh_timer.stop()
        super().hideEvent(event)

    def refresh(self):
        stats = self.parent().stats
        self.save.setEnabled(stats is not None)
        rows = stats.rows(perf_counter_ns()) if stats else []
        value = '\n'.join(f'{label} — {result}' for label, result in rows) if rows else 'Сеанс ещё не запускался.'
        if value != self.text.toPlainText():
            scroll = self.text.verticalScrollBar()
            position = scroll.value()
            self.text.setPlainText(value)
            scroll.setValue(position)

    def export(self):
        stats = self.parent().stats
        if stats is None:
            return
        rows = stats.rows(perf_counter_ns())
        destination = choose_save(self, 'Сохранить статистику', 'caption-statistics.md', 'Markdown (*.md)', 'md')
        if destination:
            body = '\n'.join(f'- {label} — {" ".join(value.splitlines())}' for label, value in rows)
            save_utf8(self, destination, f'# Статистика субтитров\n\n{body}\n')
