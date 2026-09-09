완료: 2026-09-09 13:30

# PDF Studio — M7 착수 (변환 이식 — HWP·이미지)

생성: 2026-09-09 11:02

## 배경

PRD §9 로드맵의 M0~M6c가 모두 완료됐다(2026-09-09, M6c 커밋 `fe9b578` — 하이브리드
OCR 정렬). 다음 마일스톤은 M7: `PDF_Maker_260406`의 검증된 HWP COM 변환 로직을
이식한다(PRD §7). 완료 기준(PRD §9): "PDF_Maker와 동일 결과".

M3가 이미 HWP를 페이지 삽입 대상에서 제외해뒀다 — 드롭하면 무시하고 상태바에
안내만 한다(`PdfDocument.classify_insertable()`, CLAUDE.md M3 단락 참조). M7은 이
자리에 실제 변환 기능을 붙이는 작업이다.

## 이식 대상 (PRD §7, 재측정 불필요 — 그대로 옮겨쓸 것)

`C:\Users\aros\Dev\PDF_Maker_260406\src\converter.py`에서 **복사**한다(공용
패키지화는 두 앱이 다 안정된 뒤 판단 — CLAUDE.md "기존 PDF_Maker와의 관계" 참조).
출처를 주석에 남길 것.

- `_hwp_session_convert` — 한컴 1세션 배치 변환(승인창 1회·성능)
- `_hwp_save_pdf` — ⚠ **`SaveAs("PDF")` 금지.** 한컴에 저장된 인쇄 '모아 찍기'
  (`PrintMethod=4`)를 물려받아 **2-up 가로 PDF**로 나온다. `PrintToPDFEx` +
  `PrintMethod=0`을 쓸 것(2026-07-22 실조건검증됨, PDF_Maker에서).
- 팝업 3종 억제 — `RegisterModule(FilePathCheckDLL)` + 번들 DLL 레지스트리 등록 /
  `versionwarning:False` / `SetMessageBoxMode(0x1)`
- COM 스레드 규칙 — 워커 스레드에서 `pythoncom.CoInitialize()`/`CoUninitialize()`
  짝 필수(Qt 이벤트 루프를 막지 않으려면 변환은 워커 스레드에서 돌려야 함 — M4
  자동저장 `QTimer`처럼 UI 스레드 블로킹 금지 원칙과 동일).
- `image_to_pdf` — `img_doc.tobytes()` 금지(PyMuPDF 1.27+ assert 실패).
  `insert_image(stream=path.read_bytes())`를 쓸 것 — 이 프로젝트는 이미 M3의
  `PdfDocument.insert_image()`(`document.py`)에서 이 패턴을 실측대로 쓰고 있으니
  그대로 참고 가능.

## 시작 전 확인할 것

- **한컴오피스 설치 여부** — HWP 변환은 `pywin32`(`win32com`)로 한컴에 COM
  호출하므로 한컴이 설치된 PC에서만 동작·검증 가능하다. 이 개발 PC에 한컴이
  설치돼 있는지 먼저 확인할 것(`M6b가 Tesseract를 winget으로 이 PC에 직접
  설치해 실조건검증까지 갔던 선례가 있음 — 필요하면 같은 식으로 사용자에게
  설치 여부·방법을 먼저 물을 것`). 미설치면 실조건검증 없이 프록시검증까지만
  가능함을 사용자에게 명시.
- **지원 방향(양방향인지 한쪽인지) — 재확인 필요, 추측 금지.** PRD §4-6 F5
  문구("PDF ↔ 이미지·HWP로 변환")는 양방향처럼 읽히지만, 이식 원본인
  PDF_Maker(`converter.py`)가 실제로 어느 방향을 지원하는지 코드로 먼저 확인할
  것 — HWP→PDF만 있는데 PDF→HWP까지 있다고 잘못 가정하고 설계하면 처음부터
  다시 해야 한다(전역 CLAUDE.md 규칙 1 "Investigate, don't guess" 그대로 적용).
- **UI 진입점** — 이 변환 기능이 커맨드 레지스트리의 어느 커맨드로 노출될지
  (예: `file.import_hwp`/`file.export_hwp` 같은 새 커맨드 ID, 메뉴·팔레트 위치)
  아직 미정 — 착수 전 사용자와 정할 것. M3가 "페이지 삽입"이라는 기존 흐름에
  얹혀 있었던 것과 달리 M7은 완전히 새 진입점이 필요할 가능성이 높다.

## 참고

- PDF_Maker는 별개 제품으로 계속 유지되며 GUI 없는 우클릭 배치 유틸이다(이
  프로젝트와 다른 사용 패턴) — 이식은 로직만 가져오는 것이지 PDF_Maker 자체를
  건드리지 않는다.
- CLAUDE.md "기존 PDF_Maker와의 관계" 섹션에 이 함정들이 이미 요약돼 있으니
  착수 시 그것부터 다시 읽을 것(재조사 불필요).
