from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path


def _state_file_path() -> Path:
    """저장 위치: %APPDATA%\\PDF Studio\\view_state.json (PRD §9 M1, 위치 미정 항목 확정).

    APPDATA가 없는 환경(비Windows)에서는 홈 디렉터리 아래로 대체한다.
    """
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / ".pdf_studio"
    return base / "PDF Studio" / "view_state.json"


@dataclass
class ViewState:
    zoom: float
    page_index: int


class ViewStateStore:
    """문서(경로)별 마지막 줌·페이지 위치를 저장/복원한다 (PRD N2, "뷰어 체감 1위")."""

    def __init__(self, path: Path | None = None):
        self._path = path or _state_file_path()

    def load(self, document_path: Path) -> ViewState | None:
        data = self._read_all()
        entry = data.get(str(Path(document_path).resolve()))
        if entry is None:
            return None
        return ViewState(zoom=entry["zoom"], page_index=entry["page_index"])

    def save(self, document_path: Path, state: ViewState) -> None:
        data = self._read_all()
        data[str(Path(document_path).resolve())] = asdict(state)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # 임시파일 + os.replace = 원자적 교체. write_text로 원본을 직접 덮어쓰면 앱 종료
        # 시점(closeEvent)에 하필 죽었을 때 파일이 잘려 저장된 모든 문서의 상태가 한꺼번에
        # 날아간다 — self-review에서 발견.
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
