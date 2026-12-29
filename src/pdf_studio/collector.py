"""우클릭 다중 선택 모으기 — 실행마다 자기 파일에 경로를 적고, 잠금 파일을 먼저 만든 하나가 대표가 되어 모은다.

탐색기는 `MultiSelectModel=Player`여도 command가 `"%1"`이면 고른 파일 수만큼 프로그램을
따로 실행한다(2026-12-29 실측: 사진 7장 병합이 1쪽짜리 여러 개로 갈리고 `File exists`로 일부 빠짐).
`PDF_Maker_260406/src/collector.py`를 포팅한 것 — 공유 파일 하나에 같이 덧붙이면 줄이 유실되므로
프로세스마다 별도 파일에 쓴다. 화면·PDF 부품을 import하지 않는다(run.py가 그것들보다 먼저 부른다).
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

_IDLE_SECONDS = 0.6  # 새 경로가 이만큼 안 오면 다 모인 것으로 본다
_STALE_LOCK_SECONDS = 15
_STALE_ENTRY_SECONDS = 30


def _session_dir(mode: str) -> Path:
    return Path(tempfile.gettempdir()) / f"pdf_studio_{mode}_session"


def _lock_file(mode: str) -> Path:
    return Path(tempfile.gettempdir()) / f"pdf_studio_{mode}_lock.txt"


def _try_master(mode: str, file_path: str) -> bool:
    """자기 경로를 적은 뒤, 잠금 파일을 먼저 만들었으면 True(대표)."""
    session_dir = _session_dir(mode)
    session_dir.mkdir(exist_ok=True)
    entry = session_dir / f"{os.getpid()}_{time.time_ns()}.txt"
    entry.write_text(file_path + "\n", encoding="utf-8")

    lock = _lock_file(mode)
    try:
        if lock.stat().st_mtime < time.time() - _STALE_LOCK_SECONDS:
            lock.unlink(missing_ok=True)  # 이전 크래시 잔재
    except OSError:
        pass
    try:
        os.close(os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except OSError:
        return False


def _read_entries(session_dir: Path) -> list[tuple[Path, str]]:
    entries = []
    now = time.time()
    for f in session_dir.glob("*.txt"):
        try:
            if now - f.stat().st_mtime > _STALE_ENTRY_SECONDS:
                f.unlink(missing_ok=True)  # 이전 크래시 잔재
                continue
            line = f.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if line:
            entries.append((f, line))
    return entries


def _collect_master(mode: str) -> list[str]:
    """새 경로가 올 때마다 기한을 늘리며 기다렸다가 모두 모아 돌려준다."""
    session_dir = _session_dir(mode)
    entries: list[tuple[Path, str]] = []
    count = 0
    deadline = time.time() + _IDLE_SECONDS
    while time.time() < deadline:
        time.sleep(0.05)
        entries = _read_entries(session_dir)
        if len(entries) > count:
            count = len(entries)
            deadline = time.time() + _IDLE_SECONDS

    for f, _ in entries:
        try:
            f.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        _lock_file(mode).unlink(missing_ok=True)
    except OSError:
        pass
    return [p for _, p in entries]


def gather(args: list[str]) -> list[str] | None:
    """우클릭 실행(`convert|merge <파일 하나>`)이면 함께 실행된 것들의 경로를 모은 인자를 돌려준다.

    None이면 다른 실행이 대표이므로 바로 끝내면 된다. 그 밖의 인자는 그대로 돌려준다.
    모이는 순서는 매번 다르므로 파일명 순으로 맞춘다(PDF_Maker와 같은 기준).
    """
    if len(args) != 2 or args[0] not in ("convert", "merge"):
        return args
    mode, file_path = args
    try:
        if not _try_master(mode, file_path):
            return None
        paths = _collect_master(mode)
    except OSError:
        return args  # 임시 폴더를 못 쓰면 모으지 못해도 자기 파일은 처리한다
    return [mode, *sorted(paths, key=lambda p: Path(p).name)]
