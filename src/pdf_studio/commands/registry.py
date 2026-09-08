from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtGui import QKeySequence, QShortcut, QUndoStack
from PySide6.QtWidgets import QWidget

from .command import Command


class CommandNotFoundError(KeyError):
    pass


class CommandRegistry:
    """단일 진실원. 메뉴·툴바·단축키·컨텍스트 메뉴·명령 팔레트가 전부 command_id로 여기를 참조한다."""

    def __init__(self, undo_stack: QUndoStack):
        self._commands: dict[str, Command] = {}
        self._default_shortcuts: dict[str, str] = {}
        self._undo_stack = undo_stack

    def register(self, command: Command) -> None:
        if command.id in self._commands:
            raise ValueError(f"이미 등록된 커맨드 id: {command.id}")
        self._commands[command.id] = command
        self._default_shortcuts[command.id] = command.shortcut

    def get(self, command_id: str) -> Command:
        try:
            return self._commands[command_id]
        except KeyError as exc:
            raise CommandNotFoundError(command_id) from exc

    def all(self) -> list[Command]:
        return list(self._commands.values())

    def search(self, query: str) -> list[Command]:
        """팔레트(Ctrl+K)가 쓰는 검색. 한글 포함 대소문자 무시 부분일치."""
        q = query.strip().lower()
        if not q:
            return self.all()
        return [
            cmd
            for cmd in self._commands.values()
            if q in cmd.id.lower() or q in cmd.title.lower()
        ]

    def execute(self, command_id: str) -> None:
        command = self.get(command_id)
        if not command.is_enabled():
            return
        result = command.callback()
        if command.undoable:
            if result is None:
                raise RuntimeError(
                    f"커맨드 '{command_id}'는 undoable=True인데 QUndoCommand를 반환하지 않음"
                )
            self._undo_stack.push(result)

    def bind_shortcuts(self, parent: QWidget) -> list[QShortcut]:
        """등록된 shortcut 문자열로 QShortcut을 만들어 위젯에 건다. 위젯에 단축키를 직접 박지 않기 위한 유일한 경로."""
        shortcuts: list[QShortcut] = []
        for command in self._commands.values():
            if not command.shortcut:
                continue
            sc = QShortcut(QKeySequence(command.shortcut), parent)
            sc.activated.connect(lambda cid=command.id: self.execute(cid))
            shortcuts.append(sc)
        return shortcuts

    def find_conflicts(self) -> dict[str, list[str]]:
        by_shortcut: dict[str, list[str]] = {}
        for command in self._commands.values():
            if not command.shortcut:
                continue
            by_shortcut.setdefault(command.shortcut, []).append(command.id)
        return {sc: ids for sc, ids in by_shortcut.items() if len(ids) > 1}

    def load_keybindings(self, path: Path) -> dict[str, list[str]]:
        """JSON에서 단축키를 덮어쓴다. 반환값은 로드 후 남은 충돌(있다면)."""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for command_id, shortcut in data.items():
            if command_id in self._commands:
                self._commands[command_id].shortcut = shortcut
        return self.find_conflicts()

    def save_keybindings(self, path: Path) -> None:
        data = {cmd.id: cmd.shortcut for cmd in self._commands.values() if cmd.shortcut}
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def reset_to_defaults(self) -> None:
        for command_id, shortcut in self._default_shortcuts.items():
            self._commands[command_id].shortcut = shortcut
