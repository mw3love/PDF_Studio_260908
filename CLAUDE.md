# CLAUDE.md

이 파일은 Claude Code가 이 저장소에서 작업할 때 참고하는 지침이다.

## 현재 상태 (2026-09-08)

**M0·M1·M2·M3 구현 완료.** 커맨드 레지스트리 + 앱 셸(M0), 실제 PDF 뷰어(M1 — 렌더 캐시·줌·팬·N2 상태복원), 문구 검색(M2 — 텍스트 PDF 하이라이트+점프)에 이어 페이지 구성 모드(M3 — 삽입/삭제/회전/순서변경 + 썸네일 패널)까지 붙었다. `src/pdf_studio/`.

구조: `src/pdf_studio/commands/`(`Command`·`CommandRegistry` — 검색·실행·`QUndoStack` 연동·단축키 바인딩·JSON 로드/저장/충돌감지/기본값복원, `page_commands.py` — 페이지 삽입/삭제/회전/순서변경의 `QUndoCommand`) · `src/pdf_studio/pdf/`(`PdfDocument` — fitz 래핑, 고정배율 렌더 + `LRUCache` + `search_page`/`search_document` + M3 편집 메서드 `insert_pdf`/`insert_image`/`delete_page`/`insert_page_bytes`/`move_page`/`rotate_page`/`set_page_rotation`, `classify_insertable()` — 확장자로 pdf/image/None 판정) · `src/pdf_studio/ui/`(`MainWindow`, `CommandPalette`, `PdfViewerWidget` — `QGraphicsView` 연속스크롤 뷰어 + 검색 하이라이트/이동 + `reload_after_mutation()`(M3), `SearchBar` — Ctrl+F 검색바, `PageListWidget` — 페이지 구성 모드의 드래그 리스트(내부 순서변경 + 탐색기 파일 드롭), `layout.py` — 순수 페이지 배치 계산, 모드별 위젯) · `src/pdf_studio/view_state.py`(N2 — `%APPDATA%\PDF Studio\view_state.json`에 문서별 줌·페이지 저장) · `src/pdf_studio/resources/default_keybindings.json`. 실행은 `python run.py`(리포 루트, `src`를 sys.path에 얹는 얇은 런처).

**M2 범위 — 검색만, 썸네일 패널은 뺌 (2026-09-08 사용자 결정).** PRD §9 로드맵엔 "검색+썸네일"이 한 M2로 묶여 있었으나, 둘을 같이 낼 근거가 PRD 본문에 없어(검색=§4-5, 썸네일=§3-3 — 서로 다른 맥락) 시작 전 사용자에게 확인했다. 썸네일 패널은 §3-3 페이지 구성 모드(M3)와 성격이 더 가까우므로 그쪽에서 낸다. PRD §9 로드맵 표도 이 결정에 맞춰 갱신 완료(M2 행 = "검색(텍스트)", M3 행에 썸네일 병기).

**M2 설계 결정** — 검색 범위는 PRD §4-5 명시대로 "현재 문서 전체"(다중 문서 확장은 범위 밖). 하이라이트는 `_PageSlot.background`(페이지당 배경 rect, 언제나 존재)의 자식 `QGraphicsRectItem`으로 그려 페이지가 아직 래스터화 전이어도 그릴 수 있고, `page.search_for()` bbox와 같은 좌표계(pt, 페이지 로컬)를 그대로 쓴다 — 회전된 페이지에서도 별도 보정 불필요함을 fitz로 실측 확인. 검색바는 읽기 모드 상단에 상시 존재하되 기본 숨김(Ctrl+F 토글), 단축키는 전부 커맨드 레지스트리(`search.open`/`next`/`previous`/`close`)를 거친다. 독립 에이전트 self-review로 실버그 1건 발견해 수정: `search()`가 빈 쿼리로 조기 반환할 때 `search_changed` 신호가 안 나가 상태 라벨("N/M")이 이전 검색 결과로 잔존하고 다음/이전 버튼이 조용히 무반응이 되는 문제 — `clear_search()`가 항상 `search_changed(0,0)`을 발화하도록 고쳤다(`viewer_widget.py`).

**검증 상태(M2) — 프록시검증(오프스크린), 마우스 클릭만 실조건 미확인.** 5쪽 더미 PDF로 `search_document()`(페이지 순서·빈 쿼리·무매치 쿼리)·하이라이트 생성/현재색-일반색 전환/wrap-around·`clear_search()` 상태 리셋·검색↔해제 반복 시 씬 아이템 잔존 없음·아직 렌더 안 된 먼 페이지 결과로 점프 시 픽스맵 렌더까지 확인하는 스모크 테스트 32건을 통과시켰다. `Ctrl+F`/`F3`/`Shift+F3`/`Escape`는 합성 키 이벤트(`QTest.keyClick`)로 실제 `QShortcut` 경로 발화까지 확인(단, offscreen 플랫폼에서 단축키가 발화하려면 `MainWindow.show()`+`activateWindow()`가 필요함을 이번에 확인 — 실제 앱은 `main.py`가 이미 `show()`를 호출하므로 해당 없음). **여전히 미확인**: 검색바 prev/next/× 버튼의 실제 마우스 클릭, 다수 결과(수백 건)에서의 체감 렌더 지연, 실제 화면에서 하이라이트 색상 대비. 다음 세션(또는 사용자)이 실제 PDF로 확인할 것.

**M3 설계 결정** — 완료 기준(PRD §9 "페이지 사이 PDF 삽입이 드래그로 됨")과 §3-3 확정 화면 그대로 구현. 저장(디스크 반영)은 이 마일스톤 범위 밖 — `PdfDocument`가 감싼 fitz 문서를 그 자리에서 메모리 편집만 한다(로드맵 표에서 "저장·재열람 일치"가 처음 완료 기준으로 나오는 건 M4다, PRD §9). 읽기 모드(`ReadModeWidget`)와 페이지 구성 모드가 **같은 `PdfDocument` 인스턴스**를 공유(`ComposeModeWidget`이 `PdfViewerWidget.document` 프로퍼티로 접근) — 구조 변경 후 `viewer.reload_after_mutation()`이 파일을 다시 열지 않고 레이아웃만 다시 계산, `document_changed` 신호로 두 모드가 함께 새로고침된다. 썸네일은 M1의 `PdfDocument.render()` 캐시를 그대로 공유(PRD §9 M1 결정에 "강제 아님"이라 적어둔 걸 채택 — `ensure_cache_capacity()`가 이미 "배치 전체가 캐시에 들어가게 상한을 키운다"를 M1에서 검증해뒀음). 페이지 삽입은 PDF·이미지만 지원(HWP는 PRD §9 로드맵상 M7 범위 — 드롭해도 무시되고 상태바에 안내). 마지막 한 페이지는 삭제 불가(빈 문서 상태를 아예 만들지 않는 가드). `PageListWidget.dropEvent`는 Qt의 `InternalMove` 기본 처리(내부 상태라 되짚기 어려움, `rowsMoved`의 destinationRow 해석이 이동 방향에 따라 달라지는 Qt의 유명한 함정)를 통째로 오버라이드 — 드롭 위치는 `dropIndicatorPosition()`(살아있는 QDrag 세션에서만 갱신되는 내부 상태) 대신 `indexAt()`+`visualRect()` 직접 비교로 자체 계산해 오프스크린에서도 검증 가능하게 했다(자세한 사연은 커밋 메시지 참조). `fitz.Document.move_page(pno, to)`의 "to 위치 앞에 넣는다"는 규약을 list.insert 규약(최종 위치 기준)으로 보정하는 산식은 5쪽 문서로 모든 (from,to) 조합을 실측 대조해 검증함.

**검증 상태(M3) — 프록시검증(오프스크린 + 실제 위젯 지오메트리), 마우스 드래그 자체만 실조건 미확인.** MainWindow를 실제로 `show()`해 5쪽 더미 PDF로 삽입(PDF·이미지)/삭제/회전(90·180)/순서변경 각각의 undo·redo 왕복, 삭제 가드(마지막 1쪽), 지원 안 하는 확장자(HWP) 무시+실패 신호, `PageListWidget._resolve_drop_index`를 실제 위젯 지오메트리(`indexAt`+`visualRect`)로 above/below 절반 판정·빈 하단 영역 폴백까지 확인하는 스모크 테스트를 통과시켰다. `dropEvent()`를 실제 `QDropEvent`로 호출해 외부 파일 드롭 경로(URL 추출→인덱스 계산→신호 발화)도 확인. `w.grab()`으로 컴포즈 모드 화면을 직접 렌더해 레이아웃(리스트+미리보기+체크박스)도 눈으로 확인함(한글 폰트가 없는 오프스크린 환경이라 텍스트는 미확인, 레이아웃 구조는 확인). **여전히 미확인**: 실제 마우스로 파일을 끌어다 놓는 제스처 자체(Qt의 `QDrag` 세션은 헤드리스 합성 이벤트로 재현 불가 — `dropEvent`의 `event.source() is self` 분기 자체는 코드 리뷰로만 확인), 대화상자(`QFileDialog.getOpenFileName`) 취소 동작(코드 리딩으로만 확인, 실행하면 모달이 블로킹돼 자동화 불가), 수백 쪽 문서에서 썸네일 전체 렌더 시 체감 지연, 실제 화면에서 체크박스 히트박스 크기감. 다음 세션(또는 사용자)이 실제 PDF로 확인할 것.

다음은 **M4(주석 + Undo 스택)** — PRD §9 로드맵 참조. §8 전제 2건(게이트웨이 비전 입력·Tesseract 한국어 OCR)은 **모두 실측 검증 완료** — 호출 형식·필수 옵션·정확도 수치가 §8과 §4-5에 있으니 재측정하지 말 것.

**UI 시안 베이크오프 완료 — §3-1·§3-3 확정** (2026-09-08). 모드 전환 = **A1(좌측 아이콘 레일)**, 페이지 구성 = **좌측 세로 리스트(폭 가변) + 메인 캔버스 확대 미리보기**(메인영역 그리드 방식 폐기), 삽입 드롭존 = **캐럿**(외부 탐색기 드래그·우클릭 삽입 메뉴 병행), 다중선택 = **체크박스**, 강조색 = **코랄**(1차값 `#da7756` — M0에서 이미 스타일에 반영, 정확한 hex는 화면으로 최종 확인 필요 — 근거·탈락 후보는 `~/.claude/design-system/projects/pdf-studio.md`).

## Project Overview

Windows 데스크톱 PDF **뷰어 겸 경량 에디터**. 사용 시간의 대부분은 읽기·주석, 페이지 삽입/순서변경/OCR은 가끔. **이 비대칭이 UI 전체의 설계 기준**이다.

전체 사양은 [PRD/PRD.md](PRD/PRD.md).

## 기존 PDF_Maker와의 관계

`C:\Users\aros\Dev\PDF_Maker_260406`은 **별개 제품이며 계속 유지된다** — GUI 없는 우클릭 배치 유틸(변환·병합). 이 프로젝트는 장수명 데스크톱 앱이다.

HWP COM 로직은 **복사해서** 이식한다(공용 패키지화는 두 앱이 다 안정된 뒤). 이식 대상과 각 함정은 PRD §7 참조 — 특히 `SaveAs("PDF")` 금지(2-up 모아찍기), `img_doc.tobytes()` 금지(PyMuPDF 1.27+ assert 실패).

## Tech Stack (확정)

- **PySide6 (Qt, LGPL)** — GUI 셸. `QGraphicsView`가 줌·팬·오버레이·좌표변환 제공. **PyQt6는 GPL이므로 금지.**
- **PyMuPDF (fitz)** — PDF 코어. 1.28.0/MuPDF 1.29.0에서 주석·회전·검색·삽입 API 모두 확인됨.
- **Pillow + numpy** — 사인 이미지 배경 제거(알파 추출).
- **pywin32 (win32com)** — HWP↔PDF (한컴 설치 PC 한정).
- **Tesseract 5.4.0** — OCR **좌표** 공급 전용(**선택 설치**, 동봉 안 함 — 223MB). 텍스트는 게이트웨이 비전 LLM이 더 정확하다.
  - ⚠ 필수 옵션 `-l kor+eng --psm 6` + 입력 300dpi. **psm 기본값(3)을 쓰면 92% → 59%로 떨어진다.**
  - `kor.traineddata`는 미동봉이라 별도 다운로드(`fast` 1.6MB 권장). conf 낮은 단어는 좌표가 어긋나므로 하이라이트에서 제외.

## 아키텍처 원칙

**커맨드 레지스트리가 뼈대다.** 모든 기능은 `command_id`(예: `page.rotate.cw`)로 등록되고 메뉴·툴바·단축키·컨텍스트 메뉴·명령 팔레트(`Ctrl+K`)가 전부 ID만 참조한다. 각 위젯에 단축키를 직접 박으면 단축키 export 기능의 대상 자체가 사라진다. **나중에 붙일 수 없는 결정**이므로 M0에서 세운다.

기능 추가 시 체크: ⓐ 커맨드로 등록했나 ⓑ undo 스택에 들어가나 ⓒ 설정을 늘리지 않고 기본값으로 옳게 동작하나.

## UI 모드 3개

`읽기`(기본·크롬 최소) / `주석`(좌측 주석 목록 패널) / `페이지 구성`(좌측 세로 리스트 + 메인 캔버스 확대 미리보기 — 그리드 아님, §3-3 참조). 전환 UI는 좌측 아이콘 레일(A1). 리본 탭 대신 이 3개. 기본 도구는 **손(팬)**.

## 개발 문서 업데이트 규칙

아래가 바뀌면 **이 파일과 PRD/PRD.md를 코드와 같은 커밋으로 함께 갱신**한다:

- 커맨드 레지스트리·모드 구조 등 아키텍처 변경
- 기술 스택 추가·교체 (특히 라이선스 영향)
- PRD §8 미검증 전제의 판정 결과 (검증됨/거짓)
- 기능 범위 변경 (§1-1 비목표에서 빼거나 넣을 때)

변수명 변경·로그 추가처럼 코드에서 자명한 것은 생략 가능.
