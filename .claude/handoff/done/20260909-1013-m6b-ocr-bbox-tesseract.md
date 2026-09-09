완료: 2026-09-09 11:20

# PDF Studio — M6b 착수 (Tesseract OCR bbox 하이라이트)

생성: 2026-09-09 10:13

## 배경

M6a(스캔본 OCR 텍스트 검색, 게이트웨이 비전 LLM)가 완료·커밋됐다(`812611a`). 스캔본에서
문구를 검색하면 해당 페이지로 점프까지는 되지만 **하이라이트가 없다** — LLM 좌표가
체계적으로 부정확함이 §4-5 실측으로 확인돼 있어서다(페이지 하단일수록 y오차 누적,
−34~−75px, 글자 높이 ~50px보다 커서 다른 줄을 잘못 칠할 정도). M6b는 이 하이라이트를
Tesseract 좌표로 채운다.

## M6 3단계 분할 — 재논의 불필요

PRD §4-5 F4에서 이미 확정: **LLM은 텍스트가 맞고 좌표가 틀리며, Tesseract는 좌표가
맞고 텍스트가 8% 틀린다(두 엔진의 결손이 정확히 반대).**

| 단계 | 내용 | 완료 기준 | 상태 |
|---|---|---|---|
| M6a | OCR 텍스트(게이트웨이 비전) | 스캔본 검색 → 페이지 점프 | ✓ 완료(`812611a`) |
| M6b | OCR bbox(Tesseract, 선택 설치) | 검색 결과 하이라이트 + 투명 텍스트 레이어 | **이번 착수** |
| M6c | 하이브리드 정렬(LLM 텍스트 + Tesseract 좌표) | 검색 recall ~100% + 정확한 하이라이트 | 미착수 |

## §8-2 전제 검증 — 재측정 금지, 그대로 인용

PRD §8-2(Tesseract 한국어 OCR)는 2026-09-08에 실측 완료돼 있다. **M6b 착수 시 이
수치를 다시 재는 게 아니라 §8-2와 §4-5를 읽고 그대로 설계에 반영할 것**:

- **필수 옵션: `-l kor+eng --psm 6`, 입력 300dpi.** psm 기본값(3)을 쓰면 59%로
  떨어진다(92%p 아니라 92.2% — psm6 단독 86.3%에서 300dpi+kor+eng 조합으로 92.2%까지
  올라감).
- `best`(11.9MB) vs `fast`(1.6MB) 정확도 차이는 0.6%p뿐 → **`fast` 채택 권장**(속도도
  1.6배 빠름, 0.8초/쪽).
- **bbox 오차는 x축 3~6px·y축 12~28px로 글자 높이(~50px) 이내** → 하이라이트에 충분.
  단 **conf=0인 단어(예: "Modbus")는 좌표가 크게 어긋나므로(dx −233!) conf 임계값
  미만은 하이라이트 대상에서 제외**해야 한다(구현 필수 규칙, PRD §4-5 표 참조).
- 설치: `winget install --id UB-Mannheim.TesseractOCR` → 5.4.0,
  `C:\Program Files\Tesseract-OCR\tesseract.exe`. **한국어 데이터(`kor.traineddata`)는
  별도 다운로드** — `tessdata_fast`에서 받을 것(GitHub `tesseract-ocr/tessdata_fast`).
- ⚠ `TESSDATA_PREFIX`를 커스텀 폴더로 지정하면 `configs`·`tessconfigs` 디렉터리도
  함께 복사해야 한다 — 안 그러면 `tsv`/`hocr` 출력이
  `read_params_file: Can't open tsv`로 실패한다(실제로 겪은 함정, §8-2).
- 배포 결정(§4-5 하단): **Tesseract는 동봉하지 않는다**(223~238MB, 뷰어 앱 배포에
  과함) — 선택 설치로 두고, 미설치 시 인포바(§3-4)에서 "정밀 OCR을 쓰려면 엔진 설치"
  안내 → winget 명령 제시.

## M6a에서 재사용 가능한 것

- **파이프라인 분리 패턴**: `pdf/ocr_pipeline.py`(M6a, 게이트웨이 호출)와 같은 자리에
  Tesseract 호출도 순수 함수로 추가하거나(같은 파일 확장) 별도 모듈로 뺄지 판단 —
  M6a는 이 파일에 `is_scanned_page`/`render_page_data_uri`/`extract_text_via_gateway`
  세 함수가 있다.
- **스캔본 판정**: `ocr_pipeline.is_scanned_page(page)`가 이미 있음(텍스트 없음 +
  이미지 있음) — M6b도 그대로 재사용.
- **`PdfDocument.search_document()`의 OCR 분기**: 현재 스캔본은
  `(page_index, None)`을 반환한다(M6a, `document.py`) — M6b는 이 자리를 실제 bbox
  목록으로 채워야 한다(하이라이트 O). `viewer_widget.py`의 `search()`/`_select_match()`
  가 이미 `rect is None`/`rect is not None` 분기를 갖고 있으므로, bbox가 생기면
  자연히 하이라이트 경로를 타게 된다(추가 분기 불필요할 가능성 — 확인할 것).
- **OCR 텍스트 세션 캐시**: `PdfDocument._ocr_text_cache`(M6a)와 별개로 bbox 캐시가
  필요할지, 아니면 Tesseract 실행 자체가 빨라서(0.8초/쪽) 캐시 없이 매번 재실행해도
  되는지 판단 — 게이트웨이 호출(과금·네트워크 지연)과는 성격이 다르다(로컬 실행,
  무료, 초 단위).

## 시작 전 확인할 것

- **Tesseract 미설치 시 동작** — §4-5/§3-4가 "선택 설치"로 명시했으므로, 설치 안 된
  PC에서는 M6b 기능이 조용히 빠지고 M6a(텍스트만) 수준으로 동작해야 한다(에러로
  죽으면 안 됨). `pytesseract`/`subprocess`로 tesseract.exe 존재 여부를 먼저 확인하는
  가드가 필요.
- **호출 방식** — `pytesseract` 라이브러리를 쓸지, `tesseract.exe`를 `subprocess`로
  직접 호출할지(TSV 출력 파싱) 결정. §8-2 실측이 어느 방식으로 됐는지 로그 확인 필요
  (이 인계 파일 작성 시점엔 미확인).
- **투명 텍스트 레이어 심기** — PRD §4-5 "OCR은 비파괴 — 원본 이미지 유지, 투명 텍스트
  레이어만 덧씌운다"가 M6b/c부터 해당(M6a는 인덱스만 만들고 페이지는 안 건드림).
  fitz로 투명 텍스트를 페이지에 삽입하는 API(`insert_htmlbox` 등, §6 Tech Stack에
  이미 존재 확인됨) 검토 필요 — 이걸 하면 다른 PDF 뷰어에서도 이 문서가 검색 가능해짐
  (이 앱 밖에서도 유효한 값).
- **conf 필터 임계값** — §4-5 실측은 conf=0(Modbus)만 어긋난 걸 확인했고 평균
  conf 90.5였다. 정확한 임계값(예: conf < 50 제외?)은 아직 안 정해져 있음 — 실제
  스캔 PDF로 다시 실측해 정할 것(재측정 금지 대상은 §8-2의 정확도·psm 수치일 뿐,
  임계값 자체는 아직 없으므로 이건 새로 정해야 함).

## 주의

- M6c(하이브리드 정렬)는 이번 착수 범위 밖.
- PRD §1-1 비목표에 OCR 관련 제한 없음 확인됨(M6a 착수 시 이미 확인, 재확인 불필요).
- Tesseract 설치·바이너리는 이 리포에 커밋하지 않는다(238MB, §4-5 배포 결정 참조).
