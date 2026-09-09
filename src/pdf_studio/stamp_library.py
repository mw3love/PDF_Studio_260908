from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path


def _library_dir() -> Path:
    """저장 위치: %APPDATA%\\PDF Studio\\stamps\\ (PRD §9 M5, 위치 미정 항목 확정 —
    view_state.py의 %APPDATA%\\PDF Studio\\ 자리를 그대로 따름). 등록된 사인·도장은
    어느 문서를 열든 공통으로 쓰는 앱 전역 보관함이라 문서별 저장(PdfDocument)이 아니라
    여기 둔다. APPDATA가 없는 환경(비Windows)에서는 홈 디렉터리 아래로 대체한다."""
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / ".pdf_studio"
    return base / "PDF Studio" / "stamps"


@dataclass
class StampAsset:
    id: str
    name: str
    file_name: str  # library_dir() 아래 PNG 파일명(상대) — id와 분리해 확장자·이동에 안전


class StampLibrary:
    """등록된 스탬프(사인·도장·검토필 등) PNG 보관함. index.json에 메타데이터, 실제
    PNG는 같은 폴더에 <id>.png로 저장한다(view_state.py의 원자적 교체 패턴을 그대로 따름)."""

    def __init__(self, directory: Path | None = None):
        self._dir = directory or _library_dir()

    def list_assets(self) -> list[StampAsset]:
        data = self._read_index()
        return [StampAsset(**entry) for entry in data.get("assets", [])]

    def read_png(self, asset: StampAsset) -> bytes:
        return (self._dir / asset.file_name).read_bytes()

    def add(self, name: str, png_bytes: bytes) -> StampAsset:
        self._dir.mkdir(parents=True, exist_ok=True)
        asset_id = uuid.uuid4().hex
        file_name = f"{asset_id}.png"
        (self._dir / file_name).write_bytes(png_bytes)
        asset = StampAsset(id=asset_id, name=name, file_name=file_name)
        data = self._read_index()
        data.setdefault("assets", []).append(asdict(asset))
        self._write_index(data)
        return asset

    def remove(self, asset_id: str) -> None:
        data = self._read_index()
        remaining = [entry for entry in data.get("assets", []) if entry["id"] != asset_id]
        removed = [entry for entry in data.get("assets", []) if entry["id"] == asset_id]
        data["assets"] = remaining
        self._write_index(data)
        for entry in removed:
            png_path = self._dir / entry["file_name"]
            png_path.unlink(missing_ok=True)

    def _index_path(self) -> Path:
        return self._dir / "index.json"

    def _read_index(self) -> dict:
        path = self._index_path()
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    def _write_index(self, data: dict) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self._index_path()
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, path)
