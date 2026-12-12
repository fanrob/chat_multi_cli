"""Проверки главного окна на живом AppContext с фейковым сервером.

Всё, что умеет окно, гоняем в offscreen: списки, навигация, действия (они идут
через TaskRunner(inline=True) — синхронно, чтобы тест видел результат сразу),
геометрия пузырей, реакции на обновление данных.
"""

from __future__ import annotations

import os
from functools import partial
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QRect, Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import chat_multi_cli.ui.main_window as main_window
from chat_multi_cli.models import Attachment, Message
from chat_multi_cli.services import AppContext
from chat_multi_cli.storage.writer import upsert_message
from chat_multi_cli.ui.attachments import write_temp_file
from chat_multi_cli.ui.chat_view import (
    AttachmentTile,
    MessageBubble,
    SystemBubble,
    is_photo_attachment,
)
from chat_multi_cli.ui.main_window import MainWindow
from chat_multi_cli.ui.style import QSS
from chat_multi_cli.ui.tasks import TaskRunner
from chat_multi_cli.ui.ticket_list import INCOMING_ROLE, TICKET_ROLE
from tests.conftest import message_payload
from tests.fake_server import FakeServer


@pytest.fixture(scope="module")
def app() -> QApplication:
    instance = QApplication.instance() or QApplication([])
    instance.setStyle("Fusion")
    instance.setStyleSheet(QSS)
    return instance


@pytest.fixture
def window(app: QApplication, app_ctx: AppContext) -> MainWindow:
    win = MainWindow(app_ctx, tasks=TaskRunner(inline=True))
    win.show()
    app.processEvents()
    yield win
    win.close()
    app.processEvents()


def _bubbles(window: MainWindow) -> list[tuple[int, int]]:
    """Возвращает (x, ширина) рамки каждого обычного пузыря."""
    result: list[tuple[int, int]] = []
    for bubble in window.chat.findChildren(MessageBubble):
        frames = [
            bubble.layout().itemAt(i).widget()
            for i in range(bubble.layout().count())
            if isinstance(bubble.layout().itemAt(i).widget(), QFrame)
        ]
        if frames:
            rect: QRect = frames[0].geometry()
            result.append((rect.x(), rect.width()))
    return result


def test_list_shows_incoming_first(window: MainWindow) -> None:
    assert window.panel.list.count() == 1 + len(window.tickets)
    assert window.panel.list.item(0).data(INCOMING_ROLE) == len(window.incoming)
    assert window.panel.list.item(0).data(TICKET_ROLE) is None
    assert window.panel.is_incoming_selected()


def test_closed_tickets_are_last(window: MainWindow) -> None:
    statuses = [
        window.panel.list.item(row).data(TICKET_ROLE).status
        for row in range(1, window.panel.list.count())
    ]
    first_closed = statuses.index("closed")
    assert "in_progress" not in statuses[first_closed:]


def test_opening_ticket_marks_read(window: MainWindow) -> None:
    assert window.ctx.repo.unread_count("t1") == 1
    window._open_ticket("t1")
    assert window.stack.currentWidget() is window.chat_page
    assert window.chat.ticket is not None
    assert window.chat.ticket.id == "t1"
    assert window.ctx.repo.unread_count("t1") == 0


def test_own_messages_right_client_messages_left(window: MainWindow) -> None:
    window._open_ticket("t1")
    QApplication.processEvents()
    host_width = window.chat.bubble_host.width()
    assert host_width > 300

    x_positions = [x for x, _ in _bubbles(window)]
    assert x_positions, "нет отрендеренных пузырей"
    assert min(x_positions) < host_width * 0.25, "сообщения клиента должны быть слева"
    assert max(x_positions) > host_width * 0.25, "свои сообщения должны быть справа"


def test_system_message_is_a_system_bubble(window: MainWindow) -> None:
    window._open_ticket("t1")
    QApplication.processEvents()
    assert len(window.chat.findChildren(SystemBubble)) == 1


def test_accept_moves_ticket_into_list(window: MainWindow) -> None:
    before_incoming = len(window.incoming)
    window._accept("t2")

    assert len(window.incoming) == before_incoming - 1
    assert window.stack.currentWidget() is window.chat_page
    assert window.chat.ticket is not None
    assert window.chat.ticket.status == "in_progress"
    assert window.chat.ticket.id == "t2"


def test_send_appends_own_message(window: MainWindow) -> None:
    window._open_ticket("t1")
    count = len(window.chat.messages)
    window._send("Проверка связи")

    assert len(window.chat.messages) == count + 1
    last = window.chat.messages[-1]
    assert last.sender == "master"
    assert last.text == "Проверка связи"


def test_send_attachment_without_text(window: MainWindow, tmp_path: Path) -> None:
    """Файл без подписи — нормальный сценарий: отправляется и попадает в диалог."""
    window._open_ticket("t1")
    doc = tmp_path / "чек.pdf"
    doc.write_bytes(b"%PDF-1.4")
    window.chat.composer.attachments.set_files([str(doc)])

    window.chat.composer.send_message()

    assert window.chat.composer.input.toPlainText() == ""
    assert window.chat.composer.attachments.paths == [], "лента подготовки должна опустеть"
    last = window.chat.messages[-1]
    assert last.text == ""
    assert [item.filename for item in last.attachments] == ["чек.pdf"]


def test_empty_composer_sends_nothing(window: MainWindow) -> None:
    """Ни текста, ни файлов — отправлять нечего, сообщение не создаётся."""
    window._open_ticket("t1")
    count = len(window.chat.messages)

    window.chat.composer.send_message()

    assert len(window.chat.messages) == count


class _FakeDrop:
    """Подмена QDropEvent: Qt не даёт создать событие напрямую."""

    def __init__(self, mime: QMimeData) -> None:
        self._mime = mime
        self.accepted = False

    def mimeData(self) -> QMimeData:
        return self._mime

    def acceptProposedAction(self) -> None:
        self.accepted = True


def test_dropped_files_are_attached(window: MainWindow, tmp_path: Path) -> None:
    """Файл из проводника, уроненный в чат, попадает в ленту подготовки."""
    window._open_ticket("t1")
    doc = tmp_path / "scan.png"
    doc.write_bytes(b"\x89PNG\r\n")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(doc))])
    event = _FakeDrop(mime)

    window.chat.dropEvent(event)  # type: ignore[arg-type]

    assert event.accepted
    assert window.chat.composer.attachments.paths == [str(doc)]

    # В закрытую заявку файлы не прикрепляются: кнопка 📎 там выключена,
    # а drop приходит мимо неё.
    window.chat.composer.attachments.set_files([])
    window._close_ticket()
    window.chat.dropEvent(_FakeDrop(mime))  # type: ignore[arg-type]
    assert window.chat.composer.attachments.paths == []


def test_non_file_drop_is_ignored(window: MainWindow) -> None:
    """Перетаскивание текста или картинки без файла на диске не считается вложением."""
    window._open_ticket("t1")
    mime = QMimeData()
    mime.setText("просто текст")
    event = _FakeDrop(mime)

    window.chat.dropEvent(event)  # type: ignore[arg-type]

    assert not event.accepted
    assert window.chat.composer.attachments.paths == []


class _DeferredRunner(TaskRunner):
    """TaskRunner, который держит действие, пока тест само его не выполнит."""

    def __init__(self) -> None:
        super().__init__(inline=True)
        self.held: list[tuple] = []

    def submit(self, fn, *, on_done=None, on_error=None):  # type: ignore[no-untyped-def]
        self.held.append((fn, on_done, on_error))

    def run_held(self) -> None:
        while self.held:
            fn, on_done, on_error = self.held.pop(0)
            super().submit(fn, on_done=on_done, on_error=on_error)


@pytest.fixture
def deferred_window(app: QApplication, app_ctx: AppContext) -> MainWindow:
    win = MainWindow(app_ctx, tasks=_DeferredRunner())
    win.show()
    app.processEvents()
    yield win
    win.close()
    app.processEvents()


def test_send_shows_message_before_server_answers(deferred_window: MainWindow) -> None:
    window = deferred_window
    window._open_ticket("t1")
    count = len(window.chat.visible_messages())

    window._send("Сразу в диалоге")

    visible = window.chat.visible_messages()
    assert len(visible) == count + 1
    assert visible[-1].text == "Сразу в диалоге"
    assert visible[-1].delivery == "sending"
    assert len(window.chat.pending) == 1


def test_pending_survives_reload_until_confirmed(deferred_window: MainWindow) -> None:
    window = deferred_window
    window._open_ticket("t1")
    window._send("До ответа сервера")
    assert len(window.chat.pending) == 1

    window._on_batch(None)
    QApplication.processEvents()
    texts = [m.text for m in window.chat.visible_messages()]
    assert texts.count("До ответа сервера") == 1, "reload не должен дублировать или терять"

    tasks = window.tasks
    assert isinstance(tasks, _DeferredRunner)
    tasks.run_held()
    QApplication.processEvents()

    assert window.chat.pending == []
    texts = [m.text for m in window.chat.visible_messages()]
    assert texts.count("До ответа сервера") == 1, "после подтверждения — одна копия"
    assert window.chat.messages[-1].text == "До ответа сервера"


def test_pending_removed_on_error_and_text_restored(
    deferred_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = deferred_window
    window._open_ticket("t1")
    assert isinstance(window.tasks, _DeferredRunner)
    window.tasks.held.clear()  # mark_read после открытия заявки не мешаем
    window._send("Не уйдёт")
    assert len(window.chat.pending) == 1

    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: None)
    tasks = window.tasks
    assert isinstance(tasks, _DeferredRunner)

    def failing():  # type: ignore[no-untyped-def]
        raise RuntimeError("сеть лежит")

    tasks.held[0] = (failing, tasks.held[0][1], tasks.held[0][2])
    tasks.run_held()
    QApplication.processEvents()

    assert window.chat.pending == []
    assert [m.text for m in window.chat.visible_messages()].count("Не уйдёт") == 0
    assert window.chat.composer.input.toPlainText() == "Не уйдёт"


def test_close_ticket_locks_composer(window: MainWindow) -> None:
    window._open_ticket("t1")
    window._close_ticket()

    composer = window.chat.composer
    assert composer.input.isEnabled() is False
    assert composer.close_button.isVisible() is False
    assert composer.reopen_button.isVisible() is True


def test_reopen_ticket_unlocks_composer(window: MainWindow) -> None:
    window._open_ticket("t3")
    assert window.chat.composer.input.isEnabled() is False

    window._reopen_ticket()
    assert window.chat.ticket.status == "in_progress"
    assert window.chat.composer.input.isEnabled() is True


def test_add_and_remove_master(window: MainWindow) -> None:
    window._open_ticket("t1")
    before = len(window.masters)
    window._connect_master("m2")
    assert len(window.masters) == before + 1
    assert "Пётр Кузнецов" in {name for _, name in window.masters}

    window._remove_master("m2")
    assert "Пётр Кузнецов" not in {name for _, name in window.masters}


def test_reload_keeps_chat_open(window: MainWindow) -> None:
    window._open_ticket("t1")
    window._on_batch(None)
    QApplication.processEvents()
    assert window.stack.currentWidget() is window.chat_page
    assert window.panel.current_ticket_id() == "t1"
    assert window.chat.ticket.id == "t1"


def test_ticket_text_shown_as_first_dialog_message(window: MainWindow) -> None:
    """Текст клиента, создавший заявку, виден первым пузырём диалога."""
    window._open_ticket("t1")
    visible = window.chat.visible_messages()
    assert visible[0].text == window.chat.ticket.text
    assert visible[0].sender == "client"


def test_ticket_text_not_duplicated_when_already_a_message(window: MainWindow) -> None:
    """Если переписка уже начинается с текста заявки, вводный пузырь не нужен."""
    window._open_ticket("t2")
    visible = window.chat.visible_messages()
    assert [message.text for message in visible].count(window.chat.ticket.text) == 1


def test_incoming_message_appears_after_reload(
    window: MainWindow, fake_server: FakeServer
) -> None:
    window._open_ticket("t1")
    assert len(window.chat.messages) == 3

    fake_server.add_message(
        "t1",
        message_payload("m-new", seq=4, ticket_id="t1", sender="client", text="Вечером ждём"),
    )
    # Воркер применил бы событие message.created так же: запись в кэш + сигнал.
    payload = fake_server.messages["t1"][-1]
    window.ctx.writer.run_sync(partial(upsert_message, message=Message.from_payload(payload)))
    window._on_batch(None)
    QApplication.processEvents()

    assert len(window.chat.messages) == 4
    assert window.chat.messages[-1].text == "Вечером ждём"
    assert window.ctx.repo.unread_count("t1") == 1
    assert window.tickets[0].unread_count == 1


def test_search_filters_rows(window: MainWindow) -> None:
    window.panel.search.setText("стук")
    QApplication.processEvents()
    subjects = [
        window.panel.list.item(row).data(TICKET_ROLE).subject
        for row in range(1, window.panel.list.count())
    ]
    assert subjects == ["Стук при повороте"]

    window.panel.search.setText("")
    QApplication.processEvents()
    assert window.panel.list.count() == 1 + len(window.tickets)


def test_incoming_preview_prefers_last_message_then_ticket_text() -> None:
    """Превью входящей заявки: последнее сообщение, иначе текст самой заявки."""
    from chat_multi_cli.models import LastMessage, TicketBrief
    from chat_multi_cli.ui.incoming_view import _preview

    fresh = TicketBrief(
        id="t1",
        status="new",
        subject="Не закрывается багажник",
        created_at="2026-02-01T10:00:00+00:00",
        updated_at="2026-02-01T10:00:00+00:00",
        text="После аварии багажник не закрывается",
    )
    assert _preview(fresh) == "После аварии багажник не закрывается"

    with_reply = TicketBrief(
        id="t1",
        status="new",
        subject="Не закрывается багажник",
        created_at="2026-02-01T10:00:00+00:00",
        updated_at="2026-02-01T10:05:00+00:00",
        text="После аварии багажник не закрывается",
        last_message=LastMessage(seq=2, sender="client", preview="Ещё дергается ручка"),
    )
    assert _preview(with_reply) == "Ещё дергается ручка"

    no_text = TicketBrief(
        id="t1",
        status="new",
        subject="Не закрывается багажник",
        created_at="2026-02-01T10:00:00+00:00",
        updated_at="2026-02-01T10:00:00+00:00",
    )
    assert _preview(no_text) == "Не закрывается багажник"


def test_ticket_row_lines_client_message_and_responder() -> None:
    """Строка чата: имя клиента, последнее сообщение, кто ответил и время."""
    from dataclasses import replace

    from chat_multi_cli.models import ClientBrief, LastMessage, TicketBrief
    from chat_multi_cli.ui.ticket_list import row_lines
    from chat_multi_cli.ui.viewmodels import format_time

    ticket = TicketBrief(
        id="t1",
        status="in_progress",
        subject="Не открывается дверь",
        created_at="2026-02-01T10:00:00+00:00",
        updated_at="2026-02-01T10:05:00+00:00",
        text="Дверь не открывается",
        client=ClientBrief(id="c1", display_name="Пётр"),
        last_message=LastMessage(
            seq=2,
            sender="master",
            preview="Запишитесь\nна завтра",
            sender_name="Иванов Иван",
        ),
    )

    name, preview, meta = row_lines(ticket)
    assert name == "Пётр"
    assert preview == "Запишитесь на завтра", "переносы строк схлопываются в одну"
    assert meta == f"Иванов Иван · {format_time(ticket.updated_at)}"

    # Клиент в серой строке не повторяется — там роль.
    from_client = replace(
        ticket,
        last_message=LastMessage(seq=3, sender="client", preview="Да, жду", sender_name="Пётр"),
    )
    assert row_lines(from_client)[2].startswith("Клиент ·")

    # Новой заявки переписки ещё нет: превью — её текст, серая строка — время.
    fresh = replace(ticket, last_message=None)
    _, fresh_preview, fresh_meta = row_lines(fresh)
    assert fresh_preview == "Дверь не открывается"
    assert fresh_meta == format_time(ticket.updated_at)


def _long_dialog(window: MainWindow) -> None:
    """Дописать в t1 столько сообщений, чтобы переписка была длиннее окна."""
    for seq in range(4, 40):
        payload = message_payload(
            f"m{seq}",
            seq=seq,
            ticket_id="t1",
            text=f"Сообщение номер {seq}: " + "багажник всё ещё заклинило, нужен ремонт. " * 3,
        )
        window.ctx.writer.run_sync(partial(upsert_message, message=Message.from_payload(payload)))


def _settle(app: QApplication) -> None:
    """Дать event loop'у отработать отложенные layout и таймеры прокрутки."""
    for _ in range(3):
        app.processEvents()


def test_opening_ticket_scrolls_dialog_to_bottom(window: MainWindow) -> None:
    """Чат открывается доскролленным вниз, даже когда стек стоял на «Входящих»."""
    assert window.stack.currentWidget() is window.incoming_view, "чат должен быть скрыт"
    _long_dialog(window)

    window._open_ticket("t1")
    _settle(QApplication)

    bar = window.chat.scroll_area.verticalScrollBar()
    assert bar.maximum() > 0, "переписка должна быть длиннее окна"
    assert bar.value() == bar.maximum(), "диалог должен быть доскроллен до низа"
    # Запрос «вниз» остаётся в силе: контент ещё может вырасти (layout,
    # дозагрузка), и любой рост должен снова вести диалог вниз.
    assert window.chat._scroll_request is not None
    assert window.chat._scroll_request.to_bottom


def test_dialog_follows_bottom_when_content_grows(window: MainWindow) -> None:
    """Дозагрузка истории после открытия не оставляет диалог в середине."""
    _long_dialog(window)
    window._open_ticket("t1")
    _settle(QApplication)

    bar = window.chat.scroll_area.verticalScrollBar()
    assert bar.maximum() > 0
    assert bar.value() == bar.maximum()

    # Контент доехал позже (отложенный layout / новые сообщения).
    for seq in range(40, 46):
        payload = message_payload(
            f"m{seq}",
            seq=seq,
            ticket_id="t1",
            text=f"Ещё сообщение {seq}: " + "и оно тоже длинное. " * 4,
        )
        window.ctx.writer.run_sync(partial(upsert_message, message=Message.from_payload(payload)))
    window.chat.messages = window.ctx.messages("t1")
    window.chat.redraw()
    _settle(QApplication)

    assert bar.value() == bar.maximum(), "диалог должен снова быть внизу"


def test_reload_before_scroll_settles_keeps_bottom(window: MainWindow) -> None:
    """Обновление списка раньше, чем отработала прокрутка открытия, не держит диалог вверху.

    Так бывает в живом приложении: open_ticket ставит прокрутку вниз, а
    mark_read отвечает раньше, чем отложенный flush её применил — и
    show_ticket(scroll_to_bottom=False) с перерисовкой затирает запрос.
    """
    _long_dialog(window)
    bar = window.chat.scroll_area.verticalScrollBar()
    # Диалог уже разложен (maximum > 0), но сигналы rangeChanged не доходят —
    # как будто прокрутка ещё не отработала.
    bar.blockSignals(True)

    window._open_ticket("t1")
    assert bar.maximum() > 0, "переписка должна быть разложена до обновления списка"
    assert bar.value() == 0, "прокрутка ещё не применялась"

    window._on_batch(None)

    bar.blockSignals(False)
    _settle(QApplication)

    assert bar.value() == bar.maximum(), "диалог должен быть доскроллен до низа"


def test_reload_keeps_reading_position(window: MainWindow) -> None:
    """Обновление списка не дёргает диалог, который читают вверх."""
    _long_dialog(window)
    window._open_ticket("t1")
    _settle(QApplication)

    bar = window.chat.scroll_area.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() - 500)
    read_position = bar.value()

    window._on_batch(None)
    _settle(QApplication)

    assert bar.value() == read_position, "позиция чтения должна сохраниться"


def _tile_for_kind(window: MainWindow, kind: str) -> AttachmentTile:
    window._open_ticket("t1")
    QApplication.processEvents()
    for tile in window.chat.findChildren(AttachmentTile):
        if tile.attachment.kind == kind:
            return tile
    raise AssertionError(f"в диалоге нет вложения kind={kind}")


def test_attachment_tile_click_asks_to_open(window: MainWindow) -> None:
    tile = _tile_for_kind(window, "photo")
    requested: list[Attachment] = []
    window.chat.attachment_requested.disconnect()
    window.chat.attachment_requested.connect(requested.append)

    QTest.mouseClick(tile, Qt.MouseButton.LeftButton)

    assert requested == [tile.attachment]


def test_photo_attachment_opens_in_app_viewer(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    tile = _tile_for_kind(window, "photo")
    shown: dict[str, object] = {}

    class FakeViewer:
        def __init__(self, parent: object, filename: str, data: bytes) -> None:
            shown["filename"] = filename
            shown["data"] = data

        def exec(self) -> None:
            shown["exec"] = True

    monkeypatch.setattr(main_window, "PhotoViewer", FakeViewer)
    monkeypatch.setattr(window.ctx, "download_attachment", lambda _aid: b"photo-bytes")

    window._open_attachment(tile.attachment)

    assert shown == {"filename": "photo.jpg", "data": b"photo-bytes", "exec": True}


def test_file_attachment_opens_in_system(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    tile = _tile_for_kind(window, "file")
    opened: list[Path] = []
    monkeypatch.setattr(main_window, "open_in_system", lambda path: opened.append(path))
    monkeypatch.setattr(window.ctx, "download_attachment", lambda _aid: b"%PDF-1.4")

    window._open_attachment(tile.attachment)

    assert len(opened) == 1
    assert opened[0].read_bytes() == b"%PDF-1.4"


def test_local_attachment_skips_download(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(main_window, "open_in_system", lambda path: opened.append(path))
    monkeypatch.setattr(
        window.ctx,
        "download_attachment",
        lambda _aid: (_ for _ in ()).throw(AssertionError("локальный файл качать не надо")),
    )
    doc = tmp_path / "note.txt"
    doc.write_bytes(b"local-file")
    attachment = Attachment(
        attachment_id="local-1",
        kind="file",
        filename="note.txt",
        mime_type="text/plain",
        size=8,
        source=str(doc),
        created_at="",
    )

    window._open_attachment(attachment)

    assert opened == [doc]


def test_photo_detection_follows_mime_type() -> None:
    """Фото решается по mime-типу: типов файлов много, суффикс один врёт."""

    def make(filename: str, mime: str) -> Attachment:
        return Attachment(
            attachment_id="a_1",
            kind="file",
            filename=filename,
            mime_type=mime,
            size=1,
            source="client",
            created_at="",
        )

    assert is_photo_attachment(make("scan.tiff", "image/tiff"))
    assert is_photo_attachment(make("photo.heic", "image/heic"))
    assert not is_photo_attachment(make("doc.pdf", "application/pdf"))
    # mime неизвестен — решаем по расширению (старые записи сервера).
    assert is_photo_attachment(make("photo.jpg", "application/octet-stream"))
    assert is_photo_attachment(make("photo.jpg", ""))
    assert not is_photo_attachment(make("data.bin", "application/octet-stream"))


def test_write_temp_file_keeps_same_name_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Два скачанных файла с одинаковым именем не затирают друг друга."""
    import tempfile as tempfile_module

    monkeypatch.setattr(tempfile_module, "gettempdir", lambda: str(tmp_path))

    first = write_temp_file("photo.jpg", b"first")
    second = write_temp_file("photo.jpg", b"second")

    assert first != second
    assert first.read_bytes() == b"first"
    assert second.read_bytes() == b"second"
    assert second.name.startswith("photo-") and second.name.endswith(".jpg")
