"""Windows 탐색기 우클릭 메뉴 등록/해제 (HKCU, 관리자 권한 불필요) — M7.

`C:\\Users\\KBS\\Dev\\PDF_Maker_260406\\src\\install.py`의 등록 패턴을 그대로 포팅하되,
목적지를 PDF_Maker(변환만 하고 끝)가 아니라 PDF_Studio(변환 직후 그 결과를 앱으로 바로
열어 순서변경·OCR·주석을 잇게 함)로 바꿨다 — 사용자 확인(2026-09-09): "PDF_Studio가
우클릭 흐름 흡수". 레지스트리 키 이름(`pdf_studio_*`)은 PDF_Maker의 기존 키
(`pdf_maker_*`)와 겹치지 않으므로 두 항목이 우클릭 메뉴에 공존할 수 있다 — PDF_Maker
쪽 항목을 지울지는 사용자 선택(이 모듈은 PDF_Maker의 등록을 건드리지 않는다).

⚠ 한글 보안모듈(FilePathCheckerModule.dll) 등록은 이번 범위에서 뺐다 — 그 레지스트리
값(`HKCU\\Software\\HNC\\HwpAutomation\\Modules\\FilePathCheckerModule`)은 PC 전역
설정이라, PDF_Maker가 이미 설치돼 있으면 별도 등록 없이도 그대로 적용된다. PDF_Maker
없이 PDF_Studio만 쓰는 PC에서는 HWP 변환 시 '모두 허용' 승인창이 1회 뜰 수 있음(기능
자체는 정상 동작, 알려진 한계).

실행: 이 모듈은 import만으로 아무 것도 바꾸지 않는다 — `install()`/`uninstall()`을
명시적으로 호출해야 레지스트리가 바뀐다(예: `python -m pdf_studio.context_menu install`).
"""

from __future__ import annotations

import sys
import winreg
from pathlib import Path

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".bmp")
HWP_SUFFIXES = (".hwp", ".hwpx")
MERGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".bmp", ".pdf", ".hwp", ".hwpx")


def _make_command(subcommand: str) -> str:
    """탐색기에서 실행할 명령 문자열. frozen(PyInstaller onedir/onefile)이면 exe를 바로,
    개발 모드면 pythonw.exe(콘솔 창 없음) + run.py를 쓴다."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {subcommand} "%1"'
    python = Path(sys.executable)
    pythonw = python.parent / "pythonw.exe"
    interp = str(pythonw) if pythonw.exists() else str(python)
    run_py = Path(__file__).resolve().parent.parent.parent / "run.py"
    return f'"{interp}" "{run_py}" {subcommand} "%1"'


def _set_key(base: int, key_path: str, values: dict[str, str]) -> None:
    with winreg.CreateKey(base, key_path) as key:
        for name, data in values.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, data)


def install() -> None:
    """'PDF Studio로 변환'(HWP·이미지 개별 변환) / 'PDF Studio로 병합' 우클릭 메뉴 등록."""
    hkcu = winreg.HKEY_CURRENT_USER

    for ext in IMAGE_SUFFIXES + HWP_SUFFIXES:
        shell_key = rf"Software\Classes\SystemFileAssociations\{ext}\shell\pdf_studio_convert"
        _set_key(hkcu, shell_key, {
            "MUIVerb": "PDF Studio로 변환",
            "MultiSelectModel": "Player",
        })
        _set_key(hkcu, shell_key + r"\command", {"": _make_command("convert")})

    for ext in MERGE_SUFFIXES:
        shell_key = rf"Software\Classes\SystemFileAssociations\{ext}\shell\pdf_studio_merge"
        _set_key(hkcu, shell_key, {
            "MUIVerb": "PDF Studio로 병합",
            "MultiSelectModel": "Player",
        })
        _set_key(hkcu, shell_key + r"\command", {"": _make_command("merge")})


def _delete_key_tree(base: int, key_path: str) -> None:
    try:
        with winreg.OpenKey(base, key_path, access=winreg.KEY_ALL_ACCESS) as key:
            subkeys = []
            i = 0
            while True:
                try:
                    subkeys.append(winreg.EnumKey(key, i))
                    i += 1
                except OSError:
                    break
        for sub in subkeys:
            _delete_key_tree(base, key_path + "\\" + sub)
        winreg.DeleteKey(base, key_path)
    except FileNotFoundError:
        pass


def uninstall() -> None:
    """install()이 등록한 레지스트리 키를 모두 삭제."""
    hkcu = winreg.HKEY_CURRENT_USER
    for ext in IMAGE_SUFFIXES + HWP_SUFFIXES:
        _delete_key_tree(hkcu, rf"Software\Classes\SystemFileAssociations\{ext}\shell\pdf_studio_convert")
    for ext in MERGE_SUFFIXES:
        _delete_key_tree(hkcu, rf"Software\Classes\SystemFileAssociations\{ext}\shell\pdf_studio_merge")


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "install":
        install()
        print("등록 완료: 탐색기 우클릭 메뉴에 'PDF Studio로 변환'/'PDF Studio로 병합' 추가됨.")
    elif len(sys.argv) == 2 and sys.argv[1] == "uninstall":
        uninstall()
        print("해제 완료.")
    else:
        print("사용법: python -m pdf_studio.context_menu install|uninstall")
        raise SystemExit(2)
