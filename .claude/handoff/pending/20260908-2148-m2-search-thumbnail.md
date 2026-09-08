# PDF Studio — M2 착수 (검색 + 썸네일 패널)

생성: 2026-09-08 21:48

## 배경

M0(커맨드 레지스트리+앱 셸)·M1(뷰어 코어)이 이번 세션에서 완료·커밋됐다(`a0c882f`, `8d5ebd4`,
`9702ec5`). `src/pdf_studio/`에 실제로 PDF를 열어 연속 스크롤·줌·페이지이동·N2 상태복원까지
되는 읽기 모드가 있다. PRD §9 로드맵 기준 다음 단계는 **M2**.

M1 커밋 과정에서 독립 에이전트(백지 컨텍스트) self-review로 실버그 3건을 발견해 같은
세션에서 수정까지 반영했다 — 캐시 자기축출 빈 페이지, N2 저장파일 비원자적 쓰기,
손상/암호 PDF 무가드. 이 패턴(다단계 코드 변경 후 커밋 전 독립 에이전트 리뷰)이 이번
세션에서 실제로 값을 냈으니 M2도 마무리 전에 같은 절차를 밟을 것(전역 CLAUDE.md 규칙 11).

## M2 완료 기준 (PRD §9)

**"문구 검색 → 하이라이트 → 점프."**

## 할 일 (PRD §4-5 F4 중 텍스트 PDF 부분만 — OCR은 M6, 여기서 손대지 말 것)

1. **텍스트 검색** — `page.search_for()`가 bbox를 반환하므로(PRD §4-5 "난이도 낮음") 이걸
   그대로 쓴다. 검색 범위는 PRD 기준 "현재 문서 전체"부터(§4-5 마지막 줄, "열린 문서 전체"로의
   확장은 다중 문서 지원이 생긴 뒤 — 지금은 범위 아님).
2. **하이라이트** — 검색 결과 bbox를 `PdfViewerWidget`의 페이지 아이템 위에 오버레이로
   그린다. M1의 `_PageSlot`(배경 rect + pixmap item) 구조를 참고 — 같은 부모(`background`)
   아래에 반투명 `QGraphicsRectItem`을 추가하는 형태가 자연스러울 것(강제 아님, 판단 사항).
3. **점프** — 검색 결과 클릭 시 `PdfViewerWidget.go_to_page()`(M1에 이미 있음)로 이동.
4. **썸네일 패널** — PRD 로드맵엔 "검색+썸네일"이 한 M2로 묶여 있지만, 텍스트상 이 둘의
   직접적 연결점은 없다(썸네일은 오히려 §3-3 페이지 구성 모드/M3과 더 가깝다). 왜 M2에
   같이 있는지 PRD에 명시된 근거가 없으므로 — **시작 전에 사용자에게 범위를 확인할 것**
   (검색만 먼저 낼지, 썸네일도 같이 낼지). 썸네일을 낸다면 PRD §3-3의 "적당히 높은
   해상도로 한 번만 렌더 후 `QPixmap.scaled()`" 방식이 이미 정해져 있고, M1의
   `LRUCache`(`src/pdf_studio/pdf/render_cache.py`)를 그대로 재사용할 수 있다(PRD M1
   설계결정 블록에 이미 "공유 가능, 강제 아님"이라고 적어둠).

## 커맨드 레지스트리 연결 — 잊지 말 것

M0·M1에서 세운 원칙 그대로: 검색 열기/다음결과/이전결과 등 새 동작은 전부
`CommandRegistry.register()`로 등록하고, UI는 `registry.execute(command_id)`만 호출.
M1에서 이미 `file.open`/`view.zoom.*`/`page.next`/`page.previous` 패턴으로 확립돼 있으니
그대로 따라가면 됨 — `src/pdf_studio/ui/main_window.py`의 `_register_core_commands()` 참고.

## 시작 전 확인

- `python run.py`로 M1까지 골격이 뜨는지 먼저 확인(PDF 열기 `Ctrl+O`, 스크롤, 줌
  `Ctrl++`/`Ctrl+0`, 페이지이동 `PgUp`/`PgDown`).
  **이번 세션에도 데스크톱 GUI 자동화 도구가 없다면** — 오프스크린 `QApplication` +
  `QTest.keyClick` 합성 키 이벤트로 상당 부분 검증 가능함이 이번 세션에서 확인됐다
  (PgDown/PgUp·Ctrl++/Ctrl+0 단축키가 실제 `QShortcut` 경로로 발화하는지까지 확인 가능).
  다만 **마우스 드래그 팬, 실제 클릭 UX, 렌더 화질은 여전히 사람 손이 필요** — 이건
  다음 세션(또는 사용자)이 실제로 확인할 것.
- 검색 UI 자체는 PRD에 구체 형태가 안 정해져 있다(단축키 `Ctrl+F` 정도가 상식적 기본값이나
  명시 확정 아님) — 비자명하면 AskUserQuestion으로 물을 것(전역 규칙 6).

## 주의

- M1의 `PdfViewerWidget`은 페이지를 `QGraphicsScene`에 연속 배치하고 뷰포트 근처만
  렌더하는 가상화 구조다(`_update_visible_pages()`). 검색 결과 하이라이트를 아직 렌더 안 된
  페이지(캐시 miss)에 그리려 하면 그 페이지부터 먼저 렌더시켜야 한다 — `PdfDocument.render()`
  호출 없이 하이라이트만 먼저 그리면 빈 배경 위에 하이라이트만 뜨는 상태가 될 수 있음.
- self-review에서 발견한 캐시 자기축출 버그(M1에서 수정됨, `PdfDocument.ensure_cache_capacity()`)
  패턴을 M2에서도 의식할 것 — 검색으로 여러 페이지를 한꺼번에 미리 렌더(prefetch)하는
  기능을 넣는다면 같은 종류의 배치-내 자기축출이 재발할 수 있다.
