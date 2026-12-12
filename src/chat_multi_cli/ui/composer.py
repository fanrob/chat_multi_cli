"""Область ввода сообщения с действиями по заявке."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from chat_multi_cli.ui.widgets import FileDropMixin, clear_layout


class ComposerInput(QTextEdit):
    """Многострочное поле: Enter — отправить, Shift+Enter — перенос строки."""

    send_pressed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("composerInput")
        self.setPlaceholderText("Сообщение клиенту…  (Enter — отправить)")
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.document().setDocumentMargin(8)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setMinimumHeight(44)
        self.setMaximumHeight(140)
        self.textChanged.connect(self._autosize)

    def _autosize(self) -> None:
        doc_height = self.document().size().height()
        self.setMaximumHeight(max(44, min(140, int(doc_height) + 16)))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        enter = Qt.Key.Key_Enter, Qt.Key.Key_Return
        if event.key() in enter and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send_pressed.emit()
            return
        super().keyPressEvent(event)


class AttachmentStrip(QWidget):
    """Превью файлов, приготовленных к отправке.

    Хранит полные пути (их потом загружает ApiClient.upload_attachment),
    а в чипе показывает только имя файла.
    """

    remove_requested = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("attachmentStrip")
        self.setVisible(False)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 0)
        layout.setSpacing(8)
        self._row = layout
        self._paths: list[str] = []

    def set_files(self, paths: list[str]) -> None:
        clear_layout(self._row)
        self._paths = list(paths)
        for index, path in enumerate(self._paths):
            chip = QPushButton(f"✕  {_basename(path)}")
            chip.setObjectName("attachmentChip")
            chip.setToolTip(path)
            chip.clicked.connect(lambda _=False, i=index: self._remove(i))
            self._row.addWidget(chip)
        self._row.addStretch(1)
        self.setVisible(bool(self._paths))

    @property
    def paths(self) -> list[str]:
        return list(self._paths)

    def _remove(self, index: int) -> None:
        if 0 <= index < len(self._paths):
            del self._paths[index]
            self.set_files(self._paths)


def _basename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


class Composer(FileDropMixin, QFrame):
    """Нижний блок: вложения, ввод, отправка и действия по заявке."""

    send_requested = Signal(str)
    attach_requested = Signal()
    files_dropped = Signal(list)
    close_requested = Signal()
    add_master_requested = Signal()
    back_requested = Signal()
    reopen_requested = Signal()
    more_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("composer")
        self.setAcceptDrops(True)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(0)

        self.attachments = AttachmentStrip()
        root.addWidget(self.attachments)

        row = QHBoxLayout()
        row.setContentsMargins(12, 8, 12, 12)
        row.setSpacing(8)

        self.attach_button = QPushButton("📎")
        self.attach_button.setObjectName("iconButton")
        self.attach_button.setToolTip("Прикрепить файл любого типа")
        self.attach_button.setFixedSize(40, 40)
        self.attach_button.clicked.connect(self.attach_requested.emit)
        row.addWidget(self.attach_button)

        self.input = ComposerInput()
        # Поле ввода не принимает перетаскивание: файлы из проводника
        # подхватывает ChatView и прикрепляет их, а не вставляет путь текстом.
        self.input.setAcceptDrops(False)
        self.input.send_pressed.connect(self.send_message)
        row.addWidget(self.input, 1)

        self.send_button = QPushButton("Отправить")
        self.send_button.setObjectName("primaryButton")
        self.send_button.setMinimumHeight(40)
        self.send_button.clicked.connect(self.send_message)
        row.addWidget(self.send_button)

        root.addLayout(row)

        self.action_bar = QFrame()
        self.action_bar.setObjectName("actionBar")
        actions_layout = QHBoxLayout(self.action_bar)
        actions_layout.setContentsMargins(12, 6, 12, 8)
        actions_layout.setSpacing(8)

        self.back_button = QPushButton("← К заявкам")
        self.back_button.setObjectName("linkButton")
        self.back_button.clicked.connect(self.back_requested.emit)
        actions_layout.addWidget(self.back_button)

        self.close_button = QPushButton("Закрыть заявку")
        self.close_button.setObjectName("dangerButton")
        self.close_button.clicked.connect(self.close_requested.emit)
        actions_layout.addWidget(self.close_button)

        self.reopen_button = QPushButton("Открыть заново")
        self.reopen_button.setObjectName("secondaryButton")
        self.reopen_button.clicked.connect(self.reopen_requested.emit)
        self.reopen_button.setVisible(False)
        actions_layout.addWidget(self.reopen_button)

        self.add_master_button = QPushButton("+ Мастер")
        self.add_master_button.setObjectName("secondaryButton")
        self.add_master_button.setToolTip("Подключить второго мастера к заявке")
        self.add_master_button.clicked.connect(self.add_master_requested.emit)
        actions_layout.addWidget(self.add_master_button)

        actions_layout.addStretch(1)

        self.more_button = QPushButton("Ещё ▾")
        self.more_button.setObjectName("linkButton")
        self.more_button.setToolTip("Действия с заявкой")
        self.more_button.clicked.connect(self.more_requested.emit)
        actions_layout.addWidget(self.more_button)

        root.addWidget(self.action_bar)

    def _on_files_dropped(self, paths: list[str]) -> None:
        """Файлы из проводника упали на поле ввода — отдаём на прикрепление."""
        if paths:
            self.files_dropped.emit(paths)

    def send_message(self) -> None:
        """Отправляет текст и/или прикреплённые файлы.

        Вложение без текста — нормальный сценарий (сервер принимает сообщение
        с файлами и пустым текстом), поэтому проверяем и то, и другое.
        """
        text = self.input.toPlainText().strip()
        if text or self.attachments.paths:
            self.send_requested.emit(text)
            self.input.clear()

    def set_enabled_state(self, is_closed: bool) -> None:
        """Закрытую заявку нельзя писать, но можно переоткрыть."""
        for widget in (self.input, self.send_button, self.attach_button):
            widget.setEnabled(not is_closed)
        self.input.setPlaceholderText(
            "Заявка закрыта" if is_closed else "Сообщение клиенту…  (Enter — отправить)"
        )
        self.close_button.setVisible(not is_closed)
        self.reopen_button.setVisible(is_closed)
        self.add_master_button.setEnabled(not is_closed)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
