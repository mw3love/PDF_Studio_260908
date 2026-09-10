from __future__ import annotations

import json
import os
from pathlib import Path

from .ui.theme import DEFAULT_THEME_ID, THEMES


def _settings_file_path() -> Path:
    """저장 위치: %APPDATA%\\PDF Studio\\settings.json — view_state.py(문서별 상태)와
    달리 앱 전역 설정(현재는 테마 하나). 위치·원자적 교체 패턴은 view_state.py와 동일."""
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / ".pdf_studio"
    return base / "PDF Studio" / "settings.json"


class AppSettingsStore:
    def __init__(self, path: Path | None = None):
        self._path = path or _settings_file_path()

    def load_theme(self) -> str:
        theme_id = self._read_all().get("theme")
        return theme_id if theme_id in THEMES else DEFAULT_THEME_ID

    def save_theme(self, theme_id: str) -> None:
        data = self._read_all()
        data["theme"] = theme_id
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # view_state.py와 같은 이유로 임시파일 + os.replace(원자적 교체).
        tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, self._path)

    def _read_all(self) -> dict:
        if not self._path.exists():
            return {}
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
