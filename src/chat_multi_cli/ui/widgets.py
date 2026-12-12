"""Пустые состояния и мелкие переиспользуемые виджеты."""

from __future__ import annotations

import os

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QColor, QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QLabel, QLayout, QVBoxLayout, QWidget


def local_file_paths(mime_data: QMimeData) -> list[str]:
    """Локальные файлы из перетаскивания; чужие буферы игнорируем.

    Из браузера или редактора тянут url без файла на диске — такие
    пропускаем: прикреплять нечего. Пути приводим к виду ОС: Qt отдаёт
    их с прямыми слешами, а файловый диалог — с обратными, и разные
    записи одного файла ломают сравнение и поиск по кэшу.
    """
    if not mime_data.hasUrls():
        return []
    paths = [url.toLocalFile() for url in mime_data.urls() if url.isLocalFile()]
    return [os.path.normpath(path) for path in paths if path]


class FileDropMixin:
    """Перетаскивание файлов из проводника в чат.

    Подмешивается к QWidget-потомку (миксин идёт первым в bases): виджет
    вызывает setAcceptDrops(True) и реализует _on_files_dropped(paths).
    Пустые перетаскивания (текст, картинки из буфера) не принимаются.
    """

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if local_file_paths(event.mimeData()):
            event.acceptProposedAction()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if local_file_paths(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = local_file_paths(event.mimeData())
        if paths:
            self._on_files_dropped(paths)
            event.acceptProposedAction()

    def _on_files_dropped(self, paths: list[str]) -> None:
        """Что делать с упавшими файлами — решает виджет-владелец."""
        raise NotImplementedError


def clear_layout(layout: QLayout) -> None:
    """Убирает все элементы layout, удаляя виджеты.

    Перед отцепкой виджет гасим: на Windows setParent(None) у видимого
    виджета превращает его в top-level окно, которое успевает мигнуть,
    пока deleteLater его не уничтожит (пересылка чата при отправке).
    """
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()


class Placeholder(QWidget):
    """Заглушка на пустое состояние."""

    def __init__(self, title: str, hint: str = "") -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(6)

        self.title = QLabel(title)
        self.title.setObjectName("placeholderTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title)

        self.hint = QLabel(hint)
        self.hint.setObjectName("placeholderHint")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setWordWrap(True)
        self.hint.setVisible(bool(hint))
        layout.addWidget(self.hint)


class StatusDot(QLabel):
    """Индикатор связи в шапке."""

    def __init__(self, text: str = "на связи", color: QColor | None = None) -> None:
        super().__init__(f"● {text}")
        self.setObjectName("statusDot")
        self.set_color(color or QColor("#2e9e5b"))

    def set_text(self, text: str) -> None:
        self.setText(f"● {text}")

    def set_color(self, color: QColor) -> None:
        self.setStyleSheet(f"color: {color.name()};")
