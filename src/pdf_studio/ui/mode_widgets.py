from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QListWidget, QListWidgetItem, QSplitter, QVBoxLayout, QWidget

from .search_bar import SearchBar
from .viewer_widget import PdfViewerWidget

CORAL = "#da7756"  # 1차 추정치 — 실제 화면 확인 후 최종 확정 (PRD §3-1, design-system 로그 참조)


class ReadModeWidget(QWidget):
    """읽기 모드 — 크롬 최소, 페이지가 화면 대부분(PRD §3-1). 실제 렌더 뷰(M1)를 그대로 채운다."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.viewer = PdfViewerWidget(self)

        self._empty_label = QLabel("Ctrl+O로 PDF 열기", self)
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.search_bar = SearchBar(self)
        self.search_bar.hide()
        self.search_bar.search_requested.connect(self._on_search_requested)
        self.search_bar.next_requested.connect(self.viewer.next_match)
        self.search_bar.previous_requested.connect(self.viewer.previous_match)
        self.search_bar.closed.connect(self.close_search)
        self.viewer.search_changed.connect(self.search_bar.set_match_status)

        layout.addWidget(self.search_bar)
        layout.addWidget(self._empty_label)
        layout.addWidget(self.viewer)
        self.viewer.hide()
        self.viewer.document_opened.connect(self._on_document_opened)
        self.viewer.open_failed.connect(self._on_open_failed)

    def _on_document_opened(self, _page_count: int) -> None:
        self._empty_label.setText("Ctrl+O로 PDF 열기")
        self._empty_label.hide()
        self.viewer.show()
        self.close_search()

    def _on_open_failed(self, message: str) -> None:
        self._empty_label.setText(f"{message}\n\nCtrl+O로 다시 열기")
        self._empty_label.show()
        self.viewer.hide()
        self.close_search()

    def open_document(self, path: Path) -> None:
        self.viewer.open_document(path)

    def open_search(self) -> None:
        self.search_bar.show()
        self.search_bar.focus_input()

    def close_search(self) -> None:
        self.viewer.clear_search()
        self.search_bar.clear_input()
        self.search_bar.hide()

    def _on_search_requested(self, query: str) -> None:
        self.viewer.search(query)


class AnnotateModeWidget(QWidget):
    """주석 모드 — 좌측 주석 목록 패널(PRD §3-1). 실제 목록·주석 도구는 M4에서 붙인다."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)

        panel = QListWidget(splitter)
        panel.addItem(QListWidgetItem("주석 목록 (M4에서 구현)"))
        splitter.addWidget(panel)

        canvas = QLabel("주석 캔버스", splitter)
        canvas.setAlignment(Qt.AlignmentFlag.AlignCenter)
        splitter.addWidget(canvas)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([220, 600])
        layout.addWidget(splitter)


class ComposeModeWidget(QWidget):
    """페이지 구성 모드 — 좌측 세로 리스트(폭 가변) + 메인 캔버스 확대 미리보기.

    PRD §3-3 확정 골격(2026-09-08 베이크오프). 드롭존 삽입·순서변경·우클릭 회전/삭제
    메뉴는 M3 범위이므로 여기서는 확정된 레이아웃(QSplitter + 체크박스 리스트)만 세운다.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)

        self.page_list = QListWidget(splitter)
        self.page_list.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        for i in range(1, 4):
            item = QListWidgetItem(f"페이지 {i}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.page_list.addItem(item)
        splitter.addWidget(self.page_list)

        self.preview = QLabel("선택한 페이지 확대 미리보기 (M3에서 구현)", splitter)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        splitter.addWidget(self.preview)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([220, 600])
        layout.addWidget(splitter)
