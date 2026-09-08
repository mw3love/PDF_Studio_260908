# CLAUDE.md

이 파일은 Claude Code가 이 저장소에서 작업할 때 참고하는 지침이다.

## 현재 상태 (2026-09-08)

**M0·M1·M2·M3·M4 구현 완료.** 커맨드 레지스트리 + 앱 셸(M0), 실제 PDF 뷰어(M1 — 렌더 캐시·줌·팬·N2 상태복원), 문구 검색(M2 — 텍스트 PDF 하이라이트+점프), 페이지 구성 모드(M3 — 삽입/삭제/회전/순서변경 + 썸네일 패널)에 이어 주석 + 저장/자동저장(M4 — 하이라이트·밑줄·취소선·잉크·도형·텍스트상자·메모 7종 + `file.save`/`file.save_as` + N3 5분 자동저장)까지 붙었다. `src/pdf_studio/`.

구조: `src/pdf_studio/commands/`(`Command`·`CommandRegistry` — 검색·실행·`QUndoStack` 연동·단축키 바인딩·JSON 로드/저장/충돌감지/기본값복원, `page_commands.py` — 페이지 삽입/삭제/회전/순서변경의 `QUndoCommand`, `annotation_commands.py`(M4) — `AddAnnotationCommand`/`DeleteAnnotationCommand`) · `src/pdf_studio/pdf/`(`PdfDocument` — fitz 래핑, 고정배율 렌더(`annots=False`, M4 — 이유는 아래) + `LRUCache` + `search_page`/`search_document` + M3 편집 메서드 `insert_pdf`/`insert_image`/`delete_page`/`insert_page_bytes`/`move_page`/`rotate_page`/`set_page_rotation` + M4 `add_annotation`/`delete_annotation`/`list_annotations`/`iter_all_annotation_rects`/`save`/`save_as`/`is_dirty`, `classify_insertable()` — 확장자로 pdf/image/None 판정) · `src/pdf_studio/ui/`(`MainWindow` — 모드 전환 시 `PdfViewerWidget` 인스턴스 하나를 read/annotate 캔버스 사이로 reparent(M4, 아래 참조) + N3 자동저장 `QTimer`, `CommandPalette`, `PdfViewerWidget` — `QGraphicsView` 연속스크롤 뷰어 + 검색 하이라이트/이동 + `reload_after_mutation()`(M3) + M4 주석 오버레이 렌더(`render_annotations()`)·드로잉 제스처(`set_draw_tool`/마우스 이벤트)·`save_document`/`save_document_as`, `SearchBar` — Ctrl+F 검색바, `PageListWidget` — 페이지 구성 모드의 드래그 리스트(내부 순서변경 + 탐색기 파일 드롭), `layout.py` — 순수 페이지 배치 계산, `mode_widgets.py` — 모드별 위젯(M4: `AnnotateModeWidget` 실구현 — 도구 툴바 + 주석 목록 패널)) · `src/pdf_studio/view_state.py`(N2 — `%APPDATA%\PDF Studio\view_state.json`에 문서별 줌·페이지 저장) · `src/pdf_studio/resources/default_keybindings.json`. 실행은 `python run.py`(리포 루트, `src`를 sys.path에 얹는 얇은 런처).

**M2 범위 — 검색만, 썸네일 패널은 뺌 (2026-09-08 사용자 결정).** PRD §9 로드맵엔 "검색+썸네일"이 한 M2로 묶여 있었으나, 둘을 같이 낼 근거가 PRD 본문에 없어(검색=§4-5, 썸네일=§3-3 — 서로 다른 맥락) 시작 전 사용자에게 확인했다. 썸네일 패널은 §3-3 페이지 구성 모드(M3)와 성격이 더 가까우므로 그쪽에서 낸다. PRD §9 로드맵 표도 이 결정에 맞춰 갱신 완료(M2 행 = "검색(텍스트)", M3 행에 썸네일 병기).

**M2 설계 결정** — 검색 범위는 PRD §4-5 명시대로 "현재 문서 전체"(다중 문서 확장은 범위 밖). 하이라이트는 `_PageSlot.background`(페이지당 배경 rect, 언제나 존재)의 자식 `QGraphicsRectItem`으로 그려 페이지가 아직 래스터화 전이어도 그릴 수 있고, `page.search_for()` bbox와 같은 좌표계(pt, 페이지 로컬)를 그대로 쓴다 — 회전된 페이지에서도 별도 보정 불필요함을 fitz로 실측 확인. 검색바는 읽기 모드 상단에 상시 존재하되 기본 숨김(Ctrl+F 토글), 단축키는 전부 커맨드 레지스트리(`search.open`/`next`/`previous`/`close`)를 거친다. 독립 에이전트 self-review로 실버그 1건 발견해 수정: `search()`가 빈 쿼리로 조기 반환할 때 `search_changed` 신호가 안 나가 상태 라벨("N/M")이 이전 검색 결과로 잔존하고 다음/이전 버튼이 조용히 무반응이 되는 문제 — `clear_search()`가 항상 `search_changed(0,0)`을 발화하도록 고쳤다(`viewer_widget.py`).

**검증 상태(M2) — 프록시검증(오프스크린), 마우스 클릭만 실조건 미확인.** 5쪽 더미 PDF로 `search_document()`(페이지 순서·빈 쿼리·무매치 쿼리)·하이라이트 생성/현재색-일반색 전환/wrap-around·`clear_search()` 상태 리셋·검색↔해제 반복 시 씬 아이템 잔존 없음·아직 렌더 안 된 먼 페이지 결과로 점프 시 픽스맵 렌더까지 확인하는 스모크 테스트 32건을 통과시켰다. `Ctrl+F`/`F3`/`Shift+F3`/`Escape`는 합성 키 이벤트(`QTest.keyClick`)로 실제 `QShortcut` 경로 발화까지 확인(단, offscreen 플랫폼에서 단축키가 발화하려면 `MainWindow.show()`+`activateWindow()`가 필요함을 이번에 확인 — 실제 앱은 `main.py`가 이미 `show()`를 호출하므로 해당 없음). **여전히 미확인**: 검색바 prev/next/× 버튼의 실제 마우스 클릭, 다수 결과(수백 건)에서의 체감 렌더 지연, 실제 화면에서 하이라이트 색상 대비. 다음 세션(또는 사용자)이 실제 PDF로 확인할 것.

**M3 설계 결정** — 완료 기준(PRD §9 "페이지 사이 PDF 삽입이 드래그로 됨")과 §3-3 확정 화면 그대로 구현. 저장(디스크 반영)은 이 마일스톤 범위 밖 — `PdfDocument`가 감싼 fitz 문서를 그 자리에서 메모리 편집만 한다(로드맵 표에서 "저장·재열람 일치"가 처음 완료 기준으로 나오는 건 M4다, PRD §9). 읽기 모드(`ReadModeWidget`)와 페이지 구성 모드가 **같은 `PdfDocument` 인스턴스**를 공유(`ComposeModeWidget`이 `PdfViewerWidget.document` 프로퍼티로 접근) — 구조 변경 후 `viewer.reload_after_mutation()`이 파일을 다시 열지 않고 레이아웃만 다시 계산, `document_changed` 신호로 두 모드가 함께 새로고침된다. 썸네일은 M1의 `PdfDocument.render()` 캐시를 그대로 공유(PRD §9 M1 결정에 "강제 아님"이라 적어둔 걸 채택 — `ensure_cache_capacity()`가 이미 "배치 전체가 캐시에 들어가게 상한을 키운다"를 M1에서 검증해뒀음). 페이지 삽입은 PDF·이미지만 지원(HWP는 PRD §9 로드맵상 M7 범위 — 드롭해도 무시되고 상태바에 안내). 마지막 한 페이지는 삭제 불가(빈 문서 상태를 아예 만들지 않는 가드). `PageListWidget.dropEvent`는 Qt의 `InternalMove` 기본 처리(내부 상태라 되짚기 어려움, `rowsMoved`의 destinationRow 해석이 이동 방향에 따라 달라지는 Qt의 유명한 함정)를 통째로 오버라이드 — 드롭 위치는 `dropIndicatorPosition()`(살아있는 QDrag 세션에서만 갱신되는 내부 상태) 대신 `indexAt()`+`visualRect()` 직접 비교로 자체 계산해 오프스크린에서도 검증 가능하게 했다(자세한 사연은 커밋 메시지 참조). `fitz.Document.move_page(pno, to)`의 "to 위치 앞에 넣는다"는 규약을 list.insert 규약(최종 위치 기준)으로 보정하는 산식은 5쪽 문서로 모든 (from,to) 조합을 실측 대조해 검증함.

**검증 상태(M3) — 프록시검증(오프스크린 + 실제 위젯 지오메트리), 마우스 드래그 자체만 실조건 미확인.** MainWindow를 실제로 `show()`해 5쪽 더미 PDF로 삽입(PDF·이미지)/삭제/회전(90·180)/순서변경 각각의 undo·redo 왕복, 삭제 가드(마지막 1쪽), 지원 안 하는 확장자(HWP) 무시+실패 신호, `PageListWidget._resolve_drop_index`를 실제 위젯 지오메트리(`indexAt`+`visualRect`)로 above/below 절반 판정·빈 하단 영역 폴백까지 확인하는 스모크 테스트를 통과시켰다. `dropEvent()`를 실제 `QDropEvent`로 호출해 외부 파일 드롭 경로(URL 추출→인덱스 계산→신호 발화)도 확인. `w.grab()`으로 컴포즈 모드 화면을 직접 렌더해 레이아웃(리스트+미리보기+체크박스)도 눈으로 확인함(한글 폰트가 없는 오프스크린 환경이라 텍스트는 미확인, 레이아웃 구조는 확인). **여전히 미확인**: 실제 마우스로 파일을 끌어다 놓는 제스처 자체(Qt의 `QDrag` 세션은 헤드리스 합성 이벤트로 재현 불가 — `dropEvent`의 `event.source() is self` 분기 자체는 코드 리뷰로만 확인), 대화상자(`QFileDialog.getOpenFileName`) 취소 동작(코드 리딩으로만 확인, 실행하면 모달이 블로킹돼 자동화 불가), 수백 쪽 문서에서 썸네일 전체 렌더 시 체감 지연, 실제 화면에서 체크박스 히트박스 크기감. 다음 세션(또는 사용자)이 실제 PDF로 확인할 것.

**M4 설계 결정** — 완료 기준(PRD §9 "하이라이트·메모 후 저장·재열람 일치")이 M3와 달리 저장/불러오기를 요구해, 착수 전에 저장 방식부터 실측했다(fitz 1.28.0). **Windows에서 열려 있는 파일을 통째로 다시 써서 `os.replace`로 교체하면 `PermissionError`가 난다**(다른 프로세스가 파일을 잠근 것으로 취급됨) — 반면 `doc.save(path, incremental=True)`는 같은 파일 핸들에 변경분만 append하므로 이 문제가 없고, 구조 편집(삽입/삭제/순서변경/회전) 뒤에도 문제없이 먹힘을 실측 확인. 그래서 `PdfDocument.save()`는 열었던 경로 그대로 incremental 저장을 기본으로 하고, 실패하면(드묾) close+tmp저장+`os.replace`+reopen 경로로 폴백한다. `save_as(new_path)`는 incremental이 "열었던 바로 그 파일"에만 되므로(실측: `ValueError('incremental needs original file')`) 매번 전체 저장 후 새 경로로 다시 연다 — `PdfDocument` 파이썬 객체 자체(`self`)는 유지하므로(속만 바꿔치기) 이미 만들어진 `QUndoCommand`들의 `document` 참조가 끊기지 않는다. 렌더 캐시(`PdfDocument.render()`)는 M4부터 `annots=False`로 래스터화한다 — fitz 기본값(`annots=True`)을 그대로 두면 주석을 추가한 뒤 캐시가 비워져 재렌더될 때 픽스맵에도 주석이 구워져 오버레이(뷰어가 대화형 선택·즉시 반영을 위해 따로 그리는 것)와 겹쳐 이중으로 그려진다. 대신 오버레이가 페이지의 **모든** 주석(이 앱이 만든 7종 + 인식 못 하는 외부 타입도 회색으로)을 그려 "픽스맵엔 없음=안 보임" 회귀를 막는다. 캔버스는 별도 뷰어를 새로 만들지 않고 읽기 모드의 `PdfViewerWidget` 인스턴스를 그대로 빌려 쓴다 — `MainWindow._switch_mode`가 주석 모드 진입 시 `AnnotateModeWidget.canvas_host`로, 이탈 시 `ReadModeWidget.reclaim_viewer()`로 reparent(+`set_draw_tool(None)`으로 도구 해제, 안 하면 팬이 막힌 채로 다른 모드에 들어감) — 문서 인스턴스뿐 아니라 스크롤·줌 상태까지 모드 간에 같아야 "읽으면서 마크업"이 자연스럽고, M1의 팬·줌·가상화 코드를 그대로 재사용할 수 있어서다.

**주석 식별자는 xref가 아니라 PDF `/NM`(고유 이름)이다 — self-review에서 실제 크래시로 발견.** 처음엔 xref로 undo 대상을 추적했는데, "주석 추가 → 그 페이지를 삭제(M3) → undo(페이지 복원) → 다시 undo(주석 추가 취소)" 순서를 재현하면 두 번째 undo에서 `xref N is not an annot of this page` 예외로 앱이 죽었다 — `DeletePageCommand.undo()`가 페이지를 `insert_pdf`로 복사해 되살릴 때 그 안의 주석도 함께 돌아오지만 xref는 새로 매겨지기 때문(fitz의 page-copy가 객체 번호를 재부여하는 건 일반적 동작). `annot.set_name(uuid4)`으로 심은 `/NM`은 이 복사를 그대로 통과함을 실측 확인해 — `add_annotation`/`delete_annotation`/`AnnotationEntry`를 xref 대신 이 문자열 id로 바꿔 근본 해결(단순 크래시 회피가 아니라 undo/redo 왕복을 exhaustive하게 재검증해 완전히 맞음을 확인함). `move_page`/`rotate_page`는 페이지를 복사하지 않으므로 애초에 xref도 안 바뀜을 별도 확인함 — 문제는 "페이지가 바이트로 복사됐다 돌아오는" 연산(M3 삭제의 undo, 그리고 대칭적으로 삽입의 undo)에 국한된다.

**M4 스코프 트리밍(사용자 확인, 2026-09-08)** — 착수 전 두 가지를 확인받았다: N3(자동 복구 저장)를 M4에 포함(포함 결정) / 주석 도구모음 UI는 베이크오프 없이 간단히 정해 바로 구현(택함 — 좌측 아이콘 레일과 달리 여러 안을 비교할 만큼 큰 결정이 아니라고 판단). PRD §4-7의 미세규칙 중 "새로 만든 주석 자동 선택"·"주석 목록 패널에서 전체 조망·점프"는 구현함. **"선택한 텍스트를 마크업 주석 팝업에 자동 복사"는 스코프에서 뺐다** — 이 앱에 아직 PDF 텍스트를 마우스로 드래그 선택하는 기능 자체가 없어서(검색은 있지만 "선택"은 별개 기능), 절반만 만드느니 명시적으로 빼는 쪽을 택함. 텍스트 선택 UI가 생기면(현재 로드맵엔 없음) 같이 낼 것.

**검증 상태(M4) — 프록시검증(오프스크린 + 실제 위젯 지오메트리), 마우스 드래그 자체·`QInputDialog` 실제 타이핑만 실조건 미확인.** MainWindow를 실제로 `show()`해 합성 `QMouseEvent`(press/move/release)로 7종 중 highlight·ink·note·shape 제스처를 실제 뷰어 좌표 변환 경로(`_page_at_scene_pos`)로 발화시켜 확인(나머지 3종 underline/strikeout/freetext는 highlight/shape와 같은 사각드래그 코드 경로라 별도 재현 안 함 — `PdfDocument.add_annotation()` 레벨에서는 7종 전부 개별 검증함). 모드 전환 시 뷰어 reparent(`attach_viewer`/`reclaim_viewer`)와 도구 해제도 확인. **저장은 incremental·전체·save_as 세 경로 모두 실제 파일 I/O로 왕복 검증**(임시 디렉터리에 진짜 fitz 문서를 만들어 저장→닫기→재오픈→주석 존재 확인 — 오프스크린이라도 이 부분은 실제 디스크 쓰기이지 합성이 아님). Undo/redo는 주석 7종의 삭제→undo(재생성) 왕복과, 위에서 발견한 M3×M4 교차 시나리오(페이지 삭제/undo와 주석 추가/undo가 뒤섞인 스택)까지 exhaustive하게 확인. `w.grab()`으로 주석 모드 화면(툴바 8버튼 + 목록 패널 4건 + 캔버스에 하이라이트/잉크 실제 경로/도형/메모 아이콘)을 직접 렌더해 레이아웃과 오버레이 도형이 눈으로 맞는지 확인함(오프스크린이라 한글 폰트 없어 텍스트는 네모로 나옴 — M3 때와 같은 환경 한계, 도형·위치는 정상 확인). **여전히 미확인**: 실제 마우스 드래그의 손맛(제스처 자체는 Qt 헤드리스에서 재현 불가), `QInputDialog.getMultiLineText`로 실제 타이핑, 자동저장 5분 대기(로직은 `_autosave_tick()` 직접 호출로 대신 검증 — 타이머 자체가 5분 뒤 그 메서드를 부르는 것은 Qt `QTimer` 표준 동작이라 별도 재현 불필요로 판단), N3가 켜진 채 대용량 문서에서 저장 지연으로 인한 UI 끊김. 다음 세션(또는 사용자)이 실제 PDF로 확인할 것.

다음은 **M5(오버레이 자산 — 사인·도장·스탬프)** — PRD §9 로드맵 참조. §8 전제 2건(게이트웨이 비전 입력·Tesseract 한국어 OCR)은 **모두 실측 검증 완료** — 호출 형식·필수 옵션·정확도 수치가 §8과 §4-5에 있으니 재측정하지 말 것(M6 착수 시 필요).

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
