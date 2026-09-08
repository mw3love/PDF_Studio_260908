from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget


class _SearchLineEdit(QLineEdit):
    """Enter=다음, Shift+Enter=이전. QLineEdit.returnPressed는 modifier를 안 넘겨줘서 오버라이드."""

    return_pressed = Signal(bool)  # True면 shift 눌림(이전 결과)

    def keyPressEvent(self, event) -> None:  # noqa: N802 — Qt 오버라이드 이름 규약
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.return_pressed.emit(bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            event.accept()
            return
        super().keyPressEvent(event)


class SearchBar(QWidget):
    """읽기 모드 상단 검색바(PRD §4-5 F4). Ctrl+F로 토글, 타이핑 즉시 검색.

    닫기는 커맨드 레지스트리의 search.close(Escape)가 담당 — 이 위젯은 클릭용
    닫기 버튼만 갖고 나머지 단축키 바인딩은 MainWindow가 registry를 통해 한다
    (CLAUDE.md 아키텍처 원칙: 위젯에 단축키를 직접 박지 않는다)."""

    search_requested = Signal(str)
    next_requested = Signal()
    previous_requested = Signal()
    closed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)

        self._input = _SearchLineEdit(self)
        self._input.setPlaceholderText("문서에서 찾기")
        self._input.textChanged.connect(self.search_requested)
        self._input.return_pressed.connect(self._on_return_pressed)
        layout.addWidget(self._input, 1)

        self._status = QLabel("", self)
        self._status.setMinimumWidth(56)
        self._status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._status)

        for text, signal, width in (
            ("◀", self.previous_requested, 28),  # ◀
            ("▶", self.next_requested, 28),  # ▶
        ):
            button = QPushButton(text, self)
            button.setFixedWidth(width)
            button.clicked.connect(signal)
            layout.addWidget(button)

        close_button = QPushButton("×", self)  # ×
        close_button.setFixedWidth(28)
        close_button.clicked.connect(self.closed)
        layout.addWidget(close_button)

    def focus_input(self) -> None:
        self._input.setFocus()
        self._input.selectAll()

    def query(self) -> str:
        return self._input.text()

    def clear_input(self) -> None:
        """닫을 때 호출 — QLineEdit.clear()가 textChanged("")를 발화해
        search_requested로 이어지므로 뷰어의 검색 상태도 같이 비워진다."""
        self._input.clear()

    def set_match_status(self, current: int, total: int) -> None:
        if total:
            self._status.setText(f"{current}/{total}")
        else:
            self._status.setText("결과 없음" if self._input.text() else "")

    def _on_return_pressed(self, shift: bool) -> None:
        if shift:
            self.previous_requested.emit()
        else:
            self.next_requested.emit()
