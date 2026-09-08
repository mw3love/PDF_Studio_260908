from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from ..commands import CommandRegistry


class CommandPalette(QDialog):
    """Ctrl+K — 레지스트리를 검색하는 유일한 실행 경로(PRD §3-2)."""

    def __init__(self, registry: CommandRegistry, parent: QWidget | None = None):
        super().__init__(parent)
        self._registry = registry
        self.setWindowTitle("명령 팔레트")
        self.setModal(True)
        self.resize(480, 320)

        layout = QVBoxLayout(self)
        self._input = QLineEdit(self)
        self._input.setPlaceholderText("명령 검색…")
        self._input.textChanged.connect(self._refresh)
        layout.addWidget(self._input)

        self._list = QListWidget(self)
        self._list.itemActivated.connect(self._execute_item)
        layout.addWidget(self._list)

        self._refresh("")
        self._input.setFocus()

    def _refresh(self, query: str) -> None:
        self._list.clear()
        for command in self._registry.search(query):
            item = QListWidgetItem(f"{command.title}  ({command.id})")
            item.setData(Qt.ItemDataRole.UserRole, command.id)
            if not command.is_enabled():
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self._list.addItem(item)
        if self._list.count() > 0:
            self._list.setCurrentRow(0)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            item = self._list.currentItem()
            if item is not None:
                self._execute_item(item)
            return
        super().keyPressEvent(event)

    def _execute_item(self, item: QListWidgetItem) -> None:
        command_id = item.data(Qt.ItemDataRole.UserRole)
        if command_id is None:
            return
        self.accept()
        self._registry.execute(command_id)
