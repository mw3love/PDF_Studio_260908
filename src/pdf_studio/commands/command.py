from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtGui import QUndoCommand


@dataclass
class Command:
    """모든 기능의 단일 진입점. 메뉴·툴바·단축키·팔레트는 이 id만 참조한다."""

    id: str
    title: str
    callback: Callable[[], Optional[QUndoCommand]]
    shortcut: str = ""
    category: str = ""
    undoable: bool = False
    is_enabled: Callable[[], bool] = lambda: True
