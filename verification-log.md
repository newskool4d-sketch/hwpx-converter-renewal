# anyway_to_hwpx_com verification log

## Syntax and CLI

- `python -m py_compile C:/Users/홍주형/.claude/hwpx-converter-renewal/anyway_to_hwpx_com.py`: pass.
- `python anyway_to_hwpx_com.py --list-formats`: supported extensions are `.csv`, `.docx`, `.htm`, `.html`, `.md`, `.pdf`, `.txt`, `.xlsx`.

## Parser smoke checks

- `.md`: pass — heading, official header, table, list blocks detected.
- `.txt`: pass — paragraph and list blocks detected.
- `.html`: pass — heading, paragraph, table blocks detected.
- `.csv`: pass — table block detected.
- `.xlsx`: pass — worksheet heading and table block detected.

## PDF verification

- PDF route implemented as kordoc-first.
- Fallback uses `pypdf` when available.
- OCR/scanned PDF quality remains dependent on kordoc/Tesseract availability.

## HWP COM conversion

- `sample.md` converted to `C:/Users/홍주형/.claude/hwpx-converter-renewal/out/sample.hwpx`.
- Conversion completed with warning: `열 너비 조정 실패: 'NoneType' object has no attribute 'CreateSet'`.

## Remaining table follow-up

- CSV/XLSX/HTML table blocks are routed to the existing `insert_table()` implementation.
- Detailed table width, alignment, merged-cell, and multi-sheet formatting behavior requires separate review after this renewal pass.
- Current known table issue: HWP COM `TableColWidth` action may return `None` in this environment, producing a warning while still allowing conversion to complete.

## 2026-05-14 Fix pass

- `calc_col_widths()` no longer returns negative widths for wide tables. Checked 1, 2, 8, 9, 10, 12, and 20 column cases; every result had positive widths and summed to `14000`.
- `insert_table()` now treats missing `TableColWidth` action as a recoverable warning and moves back toward the first cell before inserting table contents. Checked with a fake HWP COM object where `TableColWidth` returns `None`.
- `parse_html()` now preserves `li` blocks, including nested list depth, and avoids duplicate parsing inside `blockquote`, `pre`, and `li`.
- `parse_xlsx()` now closes the workbook in `finally`.
- `python -m py_compile anyway_to_hwpx_com.py`: pass.
- Actual HWP COM conversion could not be rerun in this session because `win32com.client.Dispatch('HWPFrame.HwpObject')` failed with COM server startup error `서버 실행이 실패했습니다.` No lingering HWP/Hancom process was detected afterward.

## 2026-05-14 Table layout heuristic pass

- Replaced simple max-text based table width calculation with content-type heuristics for index, number/amount, date, name, position, organization, title, detail, and generic columns.
- Added East Asian width based visual text measurement via `unicodedata.east_asian_width()` to better account for Korean/CJK full-width text.
- Added `calc_row_heights()` to estimate row height from final column widths and expected wrapping line counts.
- `insert_table()` now passes calculated total width/height hints through `WidthValue` and `HeightValue` when the HWP COM action accepts them.
- `python -m py_compile anyway_to_hwpx_com.py`: pass.
- `python anyway_to_hwpx_com.py --list-formats`: pass.
- Manual layout smoke case with headers `번호/소속/성명/직위/사업명/기간/예산/추진내용/비고`: widths summed to `14000`; row heights were `[1500, 2740]`.
- Actual sample HWPX conversion still could not be rerun because `win32com.client.Dispatch('HWPFrame.HwpObject')` failed with COM server startup error `서버 실행이 실패했습니다.` No lingering HWP/Hancom process was detected afterward.

## 2026-05-14 Preservation defaults pass

- `build_output_path()` now avoids overwriting existing HWPX files by appending ` - 2`, ` - 3`, etc.
- Automatic `끝` insertion is no longer part of the default conversion path. It is available only with `--insert-end-mark`.
- `insert_table()` now tracks actual right-cell moves during column-width adjustment and only moves back by that count when recovering from `TableColWidth` failures.
- `python -m py_compile anyway_to_hwpx_com.py`: pass.
- `python anyway_to_hwpx_com.py --help`: pass, including `--insert-end-mark`.
- Output-path collision check with existing `sample.hwpx` and `sample - 2.hwpx`: returned `sample - 3.hwpx`.
- Fake HWP table cursor checks: normal width adjustment moved back 2 cells for 3 columns; early and mid-loop failures moved back only the actual prior right-cell moves.

## 2026-05-14 GUI EXE pass

- Added `anyway_to_hwpx_gui.py` as a Tkinter wrapper around `anyway_to_hwpx_com.py`.
- GUI flow: select source files, select output folder, optionally enable `끝` insertion, then convert through HWP COM.
- `python -m py_compile anyway_to_hwpx_gui.py`: pass.
- GUI module import check: pass.
- Built one-file windowed executable with PyInstaller 6.20.0.
- Output: `dist/anyway_to_hwpx_gui.exe` (39,389,019 bytes).
- PyInstaller warning review: most missing modules are optional/platform-specific; `pypdf` is not bundled, so PDF fallback still depends on available local PDF extraction support.

## 2026-05-14 PDF-enabled GUI EXE pass

- Extended `extract_pdf_text_fallback()` to try `pdfplumber`, then `PyMuPDF(fitz)`, then optional `pypdf`.
- Updated `dist/사용방법.txt` with prerequisite guidance: required Hancom HWP, recommended VC++ redistributable, PDF/OCR notes, and developer rebuild dependencies.
- `python -m py_compile anyway_to_hwpx_com.py anyway_to_hwpx_gui.py`: pass.
- Created a small text PDF with PyMuPDF and verified `parse_pdf()` extracted text into blocks.
- Rebuilt `dist/anyway_to_hwpx_gui.exe` with hidden imports for `pdfplumber`, `fitz`, and `pymupdf`.
- Output: `dist/anyway_to_hwpx_gui.exe` (88,463,793 bytes).
- PyInstaller warnings still list optional `pypdf` and PyMuPDF optional modules; text PDF extraction is covered by bundled `pdfplumber`/`PyMuPDF`, while scanned image PDFs still need OCR.

## 2026-05-23 Reliability improvement pass

- Added `requirements.txt` for reproducible development and rebuild setup.
- Added `--preflight` to check HWP COM startup before conversion.
- Moved HWP COM startup into `create_hwp_object()` so CLI and GUI share the same startup and error-message path.
- Changed HWP COM preflight to run in a child worker process with a 45-second timeout, preventing raw tracebacks on COM startup failure.
- Added `--kordoc-home` and `KORDOC_HOME` / `KORDOC_AI_HOME` support for configurable scanned-PDF OCR paths.
- Added COM-free unit tests for Markdown/plain-text parsing, output path collision handling, table width/height heuristics, and OCR path resolution.
- Improved GUI failure dialog so the first failed target and error message are visible without digging through the log.
- Updated README with user/developer sections, preflight usage, OCR configuration, setup, tests, and build commands.
- `python -m py_compile anyway_to_hwpx_com.py anyway_to_hwpx_gui.py`: pass.
- `python -m unittest discover -s tests`: pass, 7 tests.
- `python anyway_to_hwpx_com.py --help`: pass, includes `--preflight` and `--kordoc-home`.
- `python anyway_to_hwpx_com.py --list-formats`: pass.
- `python anyway_to_hwpx_com.py --preflight`: exits cleanly with `[FAIL] HWP COM preflight timed out after 45 seconds.` in the current environment. The temporary `Hwp` process exited shortly afterward.

## 2026-05-23 GUI EXE rebuild after reliability pass

- Rebuilt `dist/anyway_to_hwpx_gui.exe` with PyInstaller 6.20.0 and Python 3.14.3.
- Build command: `python -m PyInstaller --onefile --windowed --name anyway_to_hwpx_gui --clean --hidden-import=pdfplumber --hidden-import=fitz --hidden-import=pymupdf .\anyway_to_hwpx_gui.py`
- Output: `dist/anyway_to_hwpx_gui.exe` (90,804,771 bytes).
- PyInstaller warning file reviewed at `build/anyway_to_hwpx_gui/warn-anyway_to_hwpx_gui.txt`; listed modules are mostly optional, platform-specific, or conditional imports from bundled dependencies.
- `python -m py_compile anyway_to_hwpx_com.py anyway_to_hwpx_gui.py`: pass.
- `python -m unittest discover -s tests`: pass, 7 tests.

## 2026-06-08 HWP COM sample gate and lightweight EXE rebuild

- HWP COM hidden preflight command: `python anyway_to_hwpx_com.py --preflight`.
- Hidden preflight result: fail, `[FAIL] HWP COM preflight timed out after 45 seconds.`
- HWP COM visible preflight command: `python -c "import anyway_to_hwpx_com as m; print(m.run_hwp_preflight(visible=True, timeout=90))"`.
- Visible preflight result: fail, `RuntimeError: HWP COM preflight timed out after 90 seconds.`
- Actual HWPX sample conversion was not run after the failed preflight because the COM startup gate did not pass.
- Rebuilt EXE with the feature-preserving lightweight spec: `python -m PyInstaller --clean --noconfirm anyway_to_hwpx_gui.spec`.
- New output: `dist/anyway_to_hwpx_gui.exe` (79,728,480 bytes, 76.04 MiB).
- Previous large baseline kept for comparison: `dist/anyway_to_hwpx_gui ver 4.exe` (363,749,849 bytes, 346.90 MiB).
- Size change: -284,021,369 bytes (-270.86 MiB), 78.08% smaller.
- Existing PDF/ODL/HWP conversion features were kept in the spec; actual HWP COM visual rendering still requires a Hancom HWP environment where preflight completes.

## 2026-06-09 HWP COM preflight 복구 + 열너비 비율 버그 수정

- `python anyway_to_hwpx_com.py --preflight`: `HWP COM preflight OK: HWPFrame.HwpObject 생성 및 SecurityModule 등록 성공` — 이전 세션 타임아웃 문제 해결됨.
- `python anyway_to_hwpx_com.py samples/sample.md -o out`: 변환 완료. `[경고] 열 너비 조정 실패: TableColWidth action unavailable` 경고는 유지되나 XML 후처리가 이를 보완함.
- HWP COM 조사 결과 `TableColWidth` 액션이 이 버전에서 사용 불가. `TableCreate WidthValue` 설정도 무시되며 항상 기본 텍스트 영역 너비(41954 hwpUnit)로 생성됨.
- 버그: `COLUMN_PROFILES` min/max가 TABLE_TOTAL_WIDTH=14000 기준 고정값이어서 41954 너비 표에 적용 시 열 비율이 왜곡됨 (예: ['항목','값'] → 4.5%:95.5%).
- 수정 1 — `hwpx_layout.py` `_infer_col_kind`: 헤더가 있는 컬럼은 'name' 폴백 분류 제거 (`not header_text` 조건 추가).
- 수정 2 — `hwpx_layout.py` `_redistribute_widths`: `scale` 파라미터 추가 (`total / TABLE_TOTAL_WIDTH`), min/max를 scale에 비례 적용.
- 수정 3 — `hwpx_layout.py` `calc_col_widths`: scale 계산 후 `_redistribute_widths`에 전달, pref도 scale 적용.
- `python -m py_compile anyway_to_hwpx_com.py anyway_to_hwpx_gui.py hwpx_layout.py`: pass.
- `python -m unittest discover -s tests -q`: `Ran 26 tests ... OK` (신규 2개 추가: `test_column_widths_scale_to_large_table_width`, `test_column_widths_scale_proportionally_across_totals`).
- 실제 변환 검증: `samples/sample.md` → `out/sample - 3.hwpx`, 열 비율 28.0%:72.0% (기대: 28:72) ✓.

## 2026-08-26 Track E — 위생 정리(E-1·E-3·E-4) + COM 잔여 검증 재개(E-2)

### E-3 편집기 안전성 게이트 상설화
- `python-hwpx` 설치 버전이 2.8.3(08b2130 검증 시 사용된 6.0.2의 `editor_safety_gate` CLI는 이 버전에 없음).
- 동등한 목적을 달성하는 `scripts/hwpx_editor_safety_gate.py` 신설 — `hwpx.tools.package_validator.validate_package`(ZIP·컨테이너·매니페스트 구조) + `hwpx.tools.validator.validate_document`(header/section OWPML 스키마)를 조합.
- 번들 샘플 2종(`samples/sample.md`, `samples/sample_complex.md`) 실변환 산출물에 대해 실행: 둘 다 **PASS**(경고 1건 — manifest version part 미참조, 엔진이 `version.xml`로 fallback. `--strict` 지정 시 동일 입력이 FAIL로 전환되는 것도 확인).

### E-4 스테일 QA 잔재 정리
- `native-qa.txt`는 `anyway_to_hwpx_gui.py` 워크트리 부재 시점의 구 `ModuleNotFoundError` 트레이스백(mojibake)이었음 — 현재 GUI 소스가 존재하여 무효.
- `tests/gui_state_harness.py`를 7개 상태(default/valid-drop/invalid-drop/busy/success/warning/error) 전부 재실행 — **exit 0, 예외 없음**. 로그를 실측 결과로 갱신.

### E-1 UPX 재설치 후 exe 재압축
- winget으로 UPX 5.2.0 설치(사용자 승인 후 진행).
- `python -m PyInstaller --clean --noconfirm anyway_to_hwpx_gui.spec` 재빌드: **81,276,499 → 73,746,619 bytes**(77.5MB → 70.3MB).
- 5초 기동 smoke: 프로세스 정상 유지 확인 후 정상 종료.

### E-2 COM 의존 잔여 검증 재개 — 신규 결함 발견
- `python anyway_to_hwpx_com.py --preflight`: OK.
- `HWPX_RUN_COM_TESTS=1 python -m unittest ... test_pdf_hwp_com_integration.py`: **이번이 이 테스트의 최초 실제 실행**(과거 세션은 전부 COM timeout으로 미실시, handoff.md 기록).
- 1차 실행 → `hwp.Open(str(hwpx))` 단일 인자 호출이 COM 오류(`매개 변수의 개수가 잘못되었습니다`)로 실패. COM 타입라이브러리 조회 결과 `Open(filename, Format, arg)` 3개 필수 인자(cParamsOpt=0). 코드베이스 내 유일한 `.Open()` 호출이며, `SaveAs`는 이미 3-인자 관례(`hwp.SaveAs(path, 'HWPX', 'lock:false')`, anyway_to_hwpx_com.py:2870)를 따르고 있어 **변환기 자체의 회귀가 아니라 테스트 코드의 API 호출 결함**으로 판정. `tests/test_pdf_hwp_com_integration.py`의 `Open`/`SaveAs` 호출을 3-인자로 수정.
- 수정 후 재실행 → COM Open/SaveAs는 정상 동작하나 **새로운 실패**: 원본 PDF와 왕복 재추출 PDF의 비백색 콘텐츠 경계가 크게 어긋남.
  - 페이지 크기: 595×842pt → 595×841pt (거의 동일).
  - 콘텐츠 경계: 원본 `(71, 119, 520, 300)` → 재추출 `(155, 217, 594, 400)`. 박스 크기(약 449×181 → 439×183)는 유지되나 **우측·하단으로 84~98pt 균일 이동**.
  - `configure_pdf_page_setup()`(anyway_to_hwpx_com.py:2351)이 여백을 전부 0으로 설정하고 `insert_pdf_page_image()`(:2376)가 `hwp.InsertPicture`로 이미지를 삽입하지만, **`SaveAs`로 PDF 재추출하는 과정에서 콘텐츠 위치가 밀리는 현상**으로 추정(원인 미확정 — HWP PDF 익스포트가 0-여백 섹션을 그대로 반영하지 않거나, `InsertPicture` 앵커가 페이지 좌상단(0,0)에 고정되지 않을 가능성).
  - **이 테스트가 과거 한 번도 끝까지 실행된 적이 없어 지금까지 미검출 상태였음.** 기존 HWPX 산출물 자체의 구조 계약(`_assert_hwpx_image_contract` — pic/orgSz/curSz/sz)은 별도로 통과하므로, 결함은 HWPX 산출물이 아니라 **PDF 재추출(SaveAs 'PDF') 경로** 또는 그 왕복 비교 자체의 특성일 수 있음 — 근본 원인 확정에는 추가 조사 필요.
- 이 발견은 Track E 범위(위생 정리) 밖의 신규 항목이라 IMPROVEMENT_PLAN.md에 별도 항목(E-7)으로 등록. 사용자 승인 후 원인 조사를 이어감(아래).
- 전체 COM-불요 스위트(243 tests) 재확인: 변경 없이 green.

### E-7 근본 원인 규명·수정(TDD, `superpowers:systematic-debugging` + `superpowers:test-driven-development` 적용)

**Phase 1 — 증거 수집(레이어별 경계 계측)**:
- L1 원본 PDF 픽스처 비백색 경계: `(71, 119, 520, 300)`(fitz 기본 렌더).
- L2 중간 산출물(`pdf_layout.render_pdf_layout`, LAYOUT_DPI=200) PNG 비백색 픽셀 경계를 pt로 환산: `(70.92, 118.8, 520.92, 300.96)` — **원본과 사실상 동일**(렌더링 단계는 무결).
- L3 HWPX `section0.xml`의 `pic` 요소: `offset={x:0,y:0}`, `pos.horzOffset/vertOffset=0` — **이미지 자체는 앵커 원점(0,0)에 정확히 배치됨**. 그러나 같은 파일의 `pagePr/margin` = `{left:8504, right:8504, top:5668, bottom:4252, header:4252, footer:4252}`(HWPUNIT) — **`configure_pdf_page_setup()`이 의도한 0이 아니라 HWP 기본 여백(30/20/15/15mm)이 그대로 저장됨**.
- 최소 재현: `hwp.CreateAction('PageSetup')` → `action.CreateSet()` → `page_def.SetItem('LeftMargin', 1234)` → `action.Execute(parameter_set)`(반환값 `True`) 직후, **동일 세션에서 새 `CreateAction('PageSetup')`으로 재조회하면 여전히 기본값(8504) 그대로**임을 확인 — `Execute`가 "성공"을 반환하지만 여백 항목에는 실제로 아무 효과가 없는 HWP COM 동작.
- 정량 검증: 좌측 여백 8504 HWPUNIT ≈ 30.0mm ≈ 85.04pt(관측 x축 어긋남 84pt와 일치). 상단 여백(5668≈20mm≈56.7pt) + 헤더 영역(4252≈15mm≈42.5pt) 합 ≈ 99.2pt(관측 y축 어긋남 98~100pt와 일치). **여백+헤더 미제거가 어긋남의 전체를 정량적으로 설명**.

**Phase 3 — 가설·최소 검증**: "`hwp.CreateAction('PageSetup')` 경로가 아니라 `hwp.HParameterSet.HSecDef` + `hwp.HAction.GetDefault/Execute('PageSetup', sec.HSet)`(속성 접근 방식) 경로를 쓰면 여백이 실제로 반영될 것이다." → 동일 세션에서 두 경로를 직접 비교 실행, 후자만 재조회 시 0으로 반영됨을 확인(두 가지 독립 재조회 방식으로 교차 확인).

**Phase 4 — TDD 수정**:
- RED: `tests/test_pdf_hwp_image_writer.py`에 새 계약 테스트(`test_page_setup_uses_hparameterset_secdef_and_source_geometry` 등, `_FakeHwp`에 `HParameterSet.HSecDef`/`_FakePageDef` 페이크 추가) 작성 — 옛 구현 대상 실행 시 3건 FAIL(예상된 이유: `PageDef` 속성이 `None`으로 남음·예외 테스트가 잘못된 경로를 패치).
- GREEN: `configure_pdf_page_setup()`(anyway_to_hwpx_com.py)을 `hwp.HParameterSet.HSecDef` 속성 접근 패턴으로 재작성. 재실행 시 16/16 green.
- 회귀 확인: `python -m unittest discover -s tests` → 243 passed, 1 skipped(변경 없음).
- 실COM 재검증: `HWPX_RUN_COM_TESTS=1 python -m unittest discover -s tests -p "test_pdf_hwp_com_integration.py"` → **ok**(1 test, 1584.6s). **이 테스트가 생성된 이래 최초로 통과** — round-trip 위치 어긋남 결함 완전 해소 확인.

## 2026-09-27 Track F 웨이브 1 — 경고 가시화(F-2)·배포 정상화 준비(F-1)

- TDD: Task 1~6 각각 RED(예상 사유 확인) → GREEN. `python -m unittest discover -s tests` → **258 tests OK, skipped=1**(skip = `HWPX_RUN_COM_TESTS` 미설정 COM 게이트, bs4 4.14.3 설치 확인).
- `python -m py_compile anyway_to_hwpx_com.py anyway_to_hwpx_gui.py table_hwpx_postprocess.py gui_conversion_worker.py gui_input_status.py`: pass. 경고 `print` 잔존 0곳(grep).
- GUI 상태 하네스 7개 상태(`--hold-seconds 0.2`): 전부 exit 0.
- `--preflight`: OK. 실COM 변환 `tests/out/track-f/wave1_check.md --insert-end-mark`(표 2개·alt 이미지 1개·링크 1개): exit 0, stderr note 3건 각 1회 — `[확인 필요] Markdown 이미지 1개 미삽입`, `[참고] Markdown 링크 1개`, `[참고] 표 열 너비 … TableColWidth 미지원`(표 2개에 1회), `[경고]` 0건.
- `scripts/hwpx_editor_safety_gate.py`: PASS(경고 1건 — manifest version part 미참조, 기존과 동일).
- 실물 검증 스크립트(산출물 XML + 한글 `Open(path,'HWPX','')` → `SaveAs(pdf,'PDF','')` → PyMuPDF 1쪽 렌더) 11/11 PASS: mimetype 첫 엔트리 STORED, alt·URL 부재, 여백 7087/5669/7087/7087/2835/2835, 본문 참조 paraPr(20~23) 줄 간격 160%, 표 2개 rowCnt/colCnt·머리글 header=1, 재열람·PDF 저장 성공. 렌더 PNG 육안 확인(글리프·여백·표 음영·이중선 정상).
  - 최초 판정에서 줄 간격 1건 FAIL은 검증 기준 오류였음: 미사용 기본 스타일 paraPr(9·10·11·19)의 switch 내부 값 150/130을 포함해 판정. 본문 참조 paraPr 기준으로 교정 후 PASS. 후처리가 직계 `lineSpacing`만 갱신하는 동작은 기록(렌더 영향 없음).
- 릴리스 후보 판독(실행 없음): 디스크 exe blob `2a61e81` = `c5438a8` 추적 blob, 73,746,447 bytes, SHA-256 `9369b286f1ed9bf23fe57c1f994181522ce151068820c57f6e8888554e818824`. CArchive 항목 `anyway_to_hwpx_com.pyc`(PYZ 아님) 역직렬화 결과 `HSecDef` 포함 → E-7 수정 반영 확인.
- NOT_RUN: 실COM PDF layout 통합 테스트(약 26분) — layout 경로 변경은 note 합류 1줄, 단위 테스트로 확인.

### 릴리스 전 exe 기동 확인 — FAIL(N15), 릴리스 중단

- 방법: exe 실행 후 보이는 최상위 창을 1초 간격으로 전수 기록(프로세스·클래스·제목), 메인 창 출현 시 `WM_CLOSE`로 정상 종료. 대조군(소스 GUI `python anyway_to_hwpx_gui.py`)은 6.2s에 `TkTopLevel` "HWPX 변환기" 출현·WM_CLOSE exit 0 → 판정 방법 유효.
- `dist/anyway_to_hwpx_gui.exe`(`c5438a8`): 18~21s에 자식 프로세스가 `#32770` "Unhandled exception in script" 대화상자 표시, 60s 내 메인 창 없음. 대화상자 원문: `Failed to execute script 'pyi_rth__tkinter' … FileNotFoundError: Tcl data directory "…\_MEI…\_tcl_data" not found.` 확인 후 프로세스 트리 종료, 잔여 프로세스 없음.
- 이력 판독(실행 없음, 임시 파일 자동 삭제): `83103a7`·`ef4229f`·`4b6c5ae`·`8812a11`·`c6e91df` = `tcl86t.dll`·`tk86t.dll` + `_tcl_data` 832개·`_tk_data` 89개 / `c5438a8` = `tcl90.dll`·`tcl9tk90.dll` + 0·0개.
- 빌드 환경: Python 3.14.7, Tcl/Tk 9.0.4, `info library` = `//zipfs:/lib/tcl/tcl_library`(DLL 내장), `base_prefix\tcl` 없음, PyInstaller 6.20.0 `tcl_tk` 훅에 zipfs 처리 없음, 설치 Python 1개.
- 결론: 08-06 이후 Python 업데이트로 Tcl 9가 되면서 이 환경의 모든 onefile 빌드가 기동 불가. 2026-08-26 E-1 "5초 기동 smoke 통과"는 오류 대화상자가 떠 있는 동안의 프로세스 생존을 본 거짓 통과로 판단. 공개 `v2026.08.06`(`c6e91df`, Tcl 8.6)은 영향 없음.

### D-11 ① 시험 작업 — Tcl/Tk 9 zipfs 라이브러리 번들 (PASS)

- 확인: 런타임 훅 `pyi_rth__tkinter`는 `_tcl_data`·`_tk_data` 둘 다 요구, 빌드 훅은 `info library`가 `//zipfs:` 경로라 수집 생략. zipfs 실측 — Tcl `//zipfs:/lib/tcl/tcl_library`(tcl90.dll, 869항목), Tk `//zipfs:/lib/tk/tk_library`(tcl9tk90.dll, 94항목, Tk 로드 후 마운트).
- 수정(브랜치 `spike/tcl9-bundle`): `anyway_to_hwpx_gui.spec`의 `_tcl_tk_zipfs_datas()` — 숨김 Tk로 두 경로를 조회해 모두 zipfs일 때만 `workpath/tcl_tk_zipfs`에 `file copy` 후 `_tcl_data`·`_tk_data`로 datas 추가.
- 빌드: `HWPX_GUI_PDF_STACK=full python -m PyInstaller --clean --noconfirm --distpath C:/tmp/hwpx-gui-tcl9-spike/dist --workpath C:/tmp/hwpx-gui-tcl9-spike/work anyway_to_hwpx_gui.spec` → exit 0, 75,106,019 bytes, SHA-256 `53ebe0775ab0e6b005b7fc274f9dda0355779ebda8b488405af0d2d71809b528`. UPX 실패 3건(arm64 tkdnd DLL CantPack, `_uuid.pyd`·`python3.dll` NotCompressible)은 비압축 포함.
- 판독: `_tcl_data` 839·`_tk_data` 90개, `init.tcl`·`tk.tcl`·`encoding` 83개. 내장 `anyway_to_hwpx_com.pyc`에 `HSecDef`(E-7)·웨이브 1 문구 존재, 구 문구 부재.
- 기동 확인(창 감지형) 2회: 메인 창 `TkTopLevel` "HWPX 변환기" 12.4s·25.6s 출현, `#32770` 없음, `WM_CLOSE` exit 0, 잔여 프로세스 없음. 추가 유지 확인 1회: 13.6s 창 출현 → 5초 후 프로세스·창 유지 → `WM_CLOSE` exit 0. onefile 기동 시간 12~26s 관찰.
- `scripts/packaging_smoke.ps1` 기본 모드는 import 검사만(spec 미평가) — 새 spec 영향 없음. `-Build` 모드는 위 빌드와 같은 명령.
- 미실행: 동결 exe로 실제 GUI 변환 1건(스파이크 합격 기준 밖) — 발행 전 권장.

### 채택 후 동결 exe GUI 변환 확인 (2026-09-27, 화면 조작)

- 스파이크를 로컬 `main`에 `--no-ff` 병합(`ccd76bd`, 빌드 입력 트리 = `9ce4944`). 테스트 258 OK.
- 화면 조작(앱 접근 승인: 테스트 exe·한글 2020): "파일 추가" → `C:\tmp\hwpx-gui-tcl9-spike\gui-test\wave1_check.md` 입력 → 저장 폴더 자동 지정 → "변환 시작". Tk 버튼은 마우스 클릭만으로 동작하지 않아 포커스 후 Space로 실행(자동화 입력 특성).
- 변환 중 한글이 `C:\tmp\…\wave1_check.hwpx` 파일 접근 확인 창 표시 → "접근 허용(Y)" 1회(모두 허용 아님).
- 결과: 로그 `변환 중 → 완료` + `[확인 필요] Markdown 이미지 1개 미삽입…`(빨강) + `[참고]` 2건(회색), 상태 "변환 완료 1개 · 확인 필요 1개 — 로그를 확인하세요", 대화상자 "변환 완료(확인 필요)"(대상 `wave1_check.md`) → "아니요". 창 `WM_CLOSE` 후 exe·한글 잔여 프로세스 없음.
- 산출물 `wave1_check.hwpx`(26,449 bytes) 구조 검증 7/7 PASS(mimetype·alt/URL 부재·여백·본문 줄 간격 160%·표 머리글·안전 게이트).
- 비교 시도: 같은 원고를 Python CLI로 `C:\tmp\…\gui-test\out` 저장 → `SaveAs` 실패(exit 1). 직후 화면에 다른 문서가 한글에서 사용 중이어서 동시 사용과 겹쳤을 가능성 → 판정 불가, 재시험 필요(N16). 그 창은 조작하지 않음.
- 보류: 저장본 한글 재열람(한글이 다른 작업에 사용 중).

### 릴리스 `v2026.09.27` 발행 (2026-09-27)

- 사전: `origin/main` = `d2b3343`(변동 없음), push 범위 6커밋·3파일, 경로·무관 문서명 노출 0건, 태그 미존재 확인.
- push: `d2b3343..768e275`, `git ls-remote` = 로컬 `768e2755bcbbb15e8cc182b291829ad7ae4df5a4`.
- 발행 직전 자산 재해시: 75,106,019 bytes, SHA-256 `53ebe077…b528`, 번들 839·90개.
- `gh release create v2026.09.27 <C:/tmp/hwpx-gui-tcl9-spike/dist 자산> --target 768e275… --title "Anyway to HWPX GUI (2026-09-27)" --notes-file tests/out/track-f/release_notes_v2.md --latest`.
- 사후: API 자산 `digest` = `sha256:53ebe077…b528`(로컬 일치), size 75,106,019, state uploaded / 태그 → `768e275` / 목록상 Latest / `19806ca`(E-7) 조상 확인 / `git ls-files dist` 비어 있음.
- 로컬 `dist/anyway_to_hwpx_gui.exe`는 사용자 승인으로 같은 빌드로 교체(해시 사전 대조, ignored).

### 웨이브 2 실COM 검증 (2026-09-28, 워크트리 `C:\tmp\hwpx-wave2`, 브랜치 `feature/track-f-wave2`)

- 1차 BLOCKED: `w2_sihaengmun.md` 변환이 한글 파일 접근 확인 창에서 대기 → `SaveAs` 실패, 같은 시점 다른 자동화 클라이언트의 한글 사용 확인(N18) → 중지, 다른 창 미조작. 1차 잔여 `tests/out/track-f/w2/w2_official.hwpx`는 판정에 미사용.
- 등록 이름 프로브(`tests/out/track-f/w2/probe_register.py`, 사용자 결정): 시작 전 `Hwp.exe` 0개 확인, 파일 미개봉, 레지스트리 읽기 전용. HKCU 등록 값 `FilePathCheckerModule`(DLL 존재) / `RegisterModule('FilePathCheckDLL', 'SecurityModule')` = False, `'FilePathCheckerModule'` = True / 종료 후 `Hwp.exe` 0개.
- 수정: N17 `d230db5`(날짜 뒤 공백 보존), N16 `45ffb38`(등록 이름 우선 시도·실패 경고, GUI 로그 배선 테스트는 배선 제거 시 RED 확인).
- 정적(`45ffb38`): 292 tests OK(skip 1), `py_compile` 43개 OK, AST `global` 0건, GUI 하네스 7개 상태 exit 0.
- 재개(`tests/out/track-f/w2/run_task7.py`, `converter` 경로 `C:\tmp\hwpx-wave2\anyway_to_hwpx_com.py` 확인, 실행 폴더 `run-20260928-080626/`): 판정 22항목 ALL PASS.
  - 변환 3건(레이아웃 PDF·`--doc-type sihaengmun`·`--official`): exit 0, 보안 모듈 경고 0, 확인 창 0, 자가검증 note 0(레이아웃 모드 무후처리 한글 저장본 포함), 편집기 안전 게이트 PASS 3/3.
  - 시행문: `1.` 단락 paraPr 21 `hc:left` 620·1240, `가.` 단락 paraPr 22 960·1920 → §8 기록값(620·960) 일치.
  - `--official`: 본문 `2026. 3. 22. 행사 안내`·`강사료 금400,000원(금사십만원)`, '끝' 없음, note `[표기 점검] 시간 표기 1건: '오후 3시 20분' → '15:20'` 1건.
  - 한글 재열람(창 표시)→PDF 저장 2/2, 1쪽 렌더 육안 확인: 항목 들여쓰기·금액·날짜 표기 정상.
  - 실행 전후 `Hwp.exe` 0개, 단계 중 외부 한글 출현 0건.
- 발견 N19: 시행문 산출물 `가.`↔`나.` 사이·`2.` 다음 `가.` 앞 빈 단락 — `build_doc` 기존 규칙(`e402f41`), 파서 블록에는 없음, main 동일(웨이브 2 회귀 아님).

### 웨이브 2 병합·push (2026-09-28, 사용자 결정 "병합 + push")

- 사전: 하류 계약(§11-4) 대조 — `--preflight` 실패 종료 코드 2 유지, 스킬 3개 트리(`~/.claude`·`~/.codex`·`~/.agents` skills)에서 preflight 성공 문구·`SecurityModule` 참조 0건, SessionStart 훅은 shim 파일 존재만 확인. push 대상 변경 내용·커밋 메시지 12건에서 개인 경로·계정·시크릿 문자열 0건.
- 병합: `main`에서 `git merge --no-ff feature/track-f-wave2` → `2353110`. 병합 결과 292 tests OK(skip 1).
- 전역 shim: `to_hwpx_com.py --version` = `2026.09.27+dev`. `Hwp.exe` 0개 확인 후 실제 `--preflight` 1회 → exit 0, "HWP COM preflight OK: HWPFrame.HwpObject 생성 및 보안 모듈 등록 성공", 종료 후 `Hwp.exe` 0개.
- push: `origin`(`newskool4d-sketch/hwpx-converter-renewal`) `768e275..2353110`, 13커밋·14파일, `git ls-remote` = 로컬 `2353110fb034d1e270f290cb0d5a134ec1530a57`.
- 미실행: exe 재빌드·릴리스(GUI 사용자 반영은 별도 결정), 워크트리 `C:\tmp\hwpx-wave2` 유지.

### 릴리스 `v2026.09.28` 발행 (2026-09-28, 사용자 지시 "exe 재빌드, v2026.09.28 발행, digest 비교")

- 절차 1·2단계: `__version__` `2026.09.27+dev` → `2026.09.28`(`f99d58f`, 트리 `3faa915`), 292 tests OK(skip 1)·`py_compile` OK·`--version` = `2026.09.28`. 3단계(실변환·안전 게이트·한글 육안)는 웨이브 2 Task 7 + 아래 동결 exe 변환으로 충족.
- 빌드: 작업 트리 `f99d58f`(추적 외 루트 `.py` 없음), `HWPX_GUI_PDF_STACK=full python -m PyInstaller --clean --noconfirm --distpath C:/tmp/hwpx-release-v20260928/dist --workpath C:/tmp/hwpx-release-v20260928/work anyway_to_hwpx_gui.spec` → exit 0, 경고 8건(v2026.09.27 빌드와 동일: UPX 미압축 3건·zipfs 경로 안내).
- 산출물: 75,111,686 bytes, SHA-256 `74f689b36c4f52aacadf446d04f1ae1e4e481dd64b64977df808b591620e43c2`. 판독(`diag_exe_wave2.py`): `_tcl_data` 839·`_tk_data` 90개, 내장 pyc 4종에 웨이브 2 표지(버전 `2026.09.28`·보안 모듈 등록·자가검증·시간 린트·문서 유형 컨트롤) 존재, `2026.09.27+dev` 부재.
- 4단계 기동 확인 3회: 메인 창 `TkTopLevel` "HWPX 변환기 2026.09.28" 32.5s·21.2s·21.5s, `#32770` 없음, `WM_CLOSE` exit 0, 5초 유지 1회, 잔여 프로세스 없음. (첫 실행 묶음은 도구 출력 파일이 다른 세션 정리로 유실돼 판정에서 제외)
- 동결 exe GUI 변환(화면 조작, 앱 접근 승인: 발행 후보 exe·한글 2020): `Hwp.exe` 0개 확인 → "파일 추가"로 `C:\tmp\hwpx-release-v20260928\gui-test\w2_official.md`·`w2_sihaengmun.md` → 저장 폴더 자동 지정 → 문서 유형 "시행문(1.부터)" + "공문 표기 정규화" 선택('끝' 해제) → "변환 시작". 로그: `HWP 실행 중...` 다음 보안 모듈 경고 없음, 완료 2건, `[표기 점검]` 2건(시간 표기 `오후 3시 20분` → `15:20`, 공공언어 `실시`, 파랑), 상태 "전체 변환 완료: 2개", 대화상자 "변환 완료"(확인 필요 아님) → "아니요". `C:\tmp` 경로 저장에도 파일 접근 확인 창 없음(N16 동결 환경 확인). 창 `WM_CLOSE` 후 exe·한글 잔여 없음.
- 산출물 검증(`verify_release_gui.py`) 15/15 PASS: 자가검증 0건·편집기 안전 게이트 2/2, `2026. 3. 22. 행사`·`금400,000원(금사십만원)`·'끝' 없음, 시행문 `hc:left` 620·960, 한글 재열람(창 표시)→PDF 2/2, 1쪽 렌더 육안 확인(Task 7 CLI 결과와 동일, N19 빈 단락 동일).
- 진행 중 사건: 창 전면 전환(`open_application`)이 이전 세션 승인 경로의 v2026.09.27 시험 사본(`C:\tmp\hwpx-gui-tcl9-spike\dist\…`)을 새로 실행 → 대기 상태에서 PID 지정 `WM_CLOSE`로 정상 종료. 화면 조작 도구의 경로 입력이 클립보드를 경유(사용자 클립보드 내용 교체).
- push: `2353110..f99d58f`(2커밋·4파일, 변경 내용·커밋 메시지·발행 노트 개인 경로·계정·시크릿 0건), `git ls-remote` = 로컬 `f99d58fe2689115fffbdef476523c8f47448773b`.
- `gh release create v2026.09.28 <C:/tmp/hwpx-release-v20260928/dist 자산> --target f99d58f… --title "Anyway to HWPX GUI (2026-09-28)" --notes-file tests/out/track-f/release_notes_v3.md --latest`(업로드 직전 재해시 일치).
- 사후: API 자산 `digest` = `sha256:74f689b3…43c2`(로컬 일치, DIGEST MATCH), size 75,111,686, state uploaded / 태그 → `f99d58f` / draft·prerelease false / 목록상 Latest / `19806ca`(E-7) 조상 확인 / `git ls-files dist` 비어 있음.
- 로컬 `dist/anyway_to_hwpx_gui.exe`는 사용자 승인으로 같은 빌드로 교체(원본·대상 해시 사전 대조: `53ebe077…` → `74f689b3…`, ignored).

### N19 시행문 빈 단락 수정 (2026-09-28, 워크트리 `C:\tmp\hwpx-n19`, 브랜치 `fix/n19-sihaengmun-spacing`)

- 결정: 사용자 선택 "시행문 모드는 목록 항목 사이 자동 빈 줄 없음"(정본 §2-2 예시·§7-3 본문 단락 0pt). 계획서 모드는 현행(`1.` 단계 절 구분 빈 줄) 유지.
- `0ece11f` 개발 재개 버전 `2026.09.28+dev`. `1f5fa1a` 수정 — `build_doc`에 `doc_type` 키워드(기본 `plan`), `convert_file`이 전달.
- TDD: 한글 COM 대역(InsertText·BreakPara 기록)으로 파서→`build_doc` 단락 목록 대조. 계획서 특성화는 수정 전 코드에서 통과, 시행문 테스트는 인자 추가만 한 상태에서 실제 빈 단락 3개로 실패(RED) 확인 후 규칙 수정으로 통과. 기존 `build_doc` 가로채기 람다 1곳 키워드 수용으로 갱신. 295 tests OK(skip 1), `py_compile` OK.
- 실COM(`tests/out/track-f/n19/run_n19.py`): 1차 시작 게이트에서 사용자 문서 편집용 한글(탐색기 실행, 자동화 아님) 감지로 중단 → 사용자 선택으로 종료 대기(최대 30분) 후 자동 실행. 한글 종료 확인 09:36:19, 실행 폴더 `run-20260928-093629/`: 12/12 PASS — 시행문 단락 목록 빈 단락 0, 계획서 `2. 일정` 앞 빈 단락 1(현행 유지), 시행문 `hc:left` 620·960, 두 산출물 자가검증 0·편집기 안전 게이트 PASS, 시행문 한글 재열람→PDF 1쪽 렌더 육안 확인(항목 연속 배치). 종료 후 `Hwp.exe` 0개.

## 2026-11-30 공문 조판 결정 이식 — 본청 실물형 표·글자 단위 줄 나눔·단일 글꼴 (워크트리 `official-layout-6205b0`)

- 출처: ICE Plan Studio `f2cae44`(사용자 선택 '명조형 본문 + 본청 실물형 표', 검토 보고서 §7~§9). 코드 이식이 아니라 결정값을 이 변환기 구조(COM 조판 + XML 후처리)에서 대응 개념이 있는 곳에만 적용.
- 적용: 글꼴 7개 언어 슬롯 단일화(본문 휴먼명조·표/코드 맑은 고딕, 종전 영문 Arial·나머지 함초롬바탕 상속) / COM `BreakNonLatinWord` 0→1(HWPX `KEEP_WORD` = 글자 단위, 이름 역전 주석) / 표: 머리글 연청 `#DFE6F7`, 윗선·마지막 행 아래 0.4mm, 머리글 아래 이중선 0.5mm, 바깥 좌우선 없음, 안쪽 0.1mm, 선 색 `#808080`, 표 자체 테두리 선 없음 / 셀 안여백 위아래 200→141(좌우 510) / 행 높이 1,900 + (줄−1)×1,800 / 셀 전용 문단 속성(짧은 칸·머리글 가운데·어절, 줄 넘김 칸 양쪽·글자, 150%, 위아래 간격 0)·글자 자간 −3%(복제) / 줄간격 160% 후처리는 셀에서만 쓰는 문단 속성을 건너뜀.
- 미적용(대응 개념 없음): ○ 기호 한양신명조(항목 체계에 ○ 없음, 원문 글자로만 통과), 제목 상자 안여백·HY헤드라인M(장·과제 틀 없음), 글자처럼 취급 표 참고(표를 `treatAsChar=0`으로 강제).
- 설계 기록 충돌(사용자 결정 우선 적용): Vault 정본 §8-2(헤더 회색 RGB 200)·§8-3(내용 행 왼쪽)·§8-6(외곽 사방 0.4mm·내부 0.12mm·검정)·§7-3(전 수준 160%), README·2026-07 PDF 편집 경로 요구 '한국어 명사·조사 어절 보호'(README 갱신). Vault 정본 갱신은 사용자 몫.
- 발견(기존 결함, 미수정): COM `ParagraphShape`의 `'Align'` 항목이 문단 속성에 남지 않아 머리글 가운데·제목 정렬이 모두 양쪽 정렬로 저장됨(10-13 산출물·이번 기준선). 셀 정렬은 후처리로 해결.
- 검증: unittest 461 OK(skip 3, 기준선 449 OK). 실COM 변경 전·후 각 1회(420초 제한): 사용자 열람용 한글 1개 실행 중·`-Automation` 0개 확인, Dispatch 전후 PID 비교로 새 자동화 인스턴스에서만 실행, 자기 인스턴스 정상 종료. 견본 4건(`sample_complex.md`·`table_profiles_9.md`·`sample.xlsx`·`sample_official.md` 시행문): 정합성 문제 0(번호 연속·itemCnt·참조), 텍스트·표·셀·쪽 수 동일, 편집기 안전 게이트 PASS 4/4, 한글 PDF 실측 셀 왼쪽 안여백 1.86mm·한 줄 행 글자↔선 위 1.37~1.54·아래 0.74~0.91mm(종전 0.82·0.40mm).

## 2026-12-01 공문 조판 이식 후속 — 사용자 판정 반영

- 11-30 보고의 확인 필요 5건 판정:
  1. 어절 → 글자 단위 전환: 승인, 유지(변경 없음).
  2. 글꼴 슬롯: "정본 코드에 맞추되 없으면 통상 휴먼명조" — 현 구현이 이미 충족(본문 7슬롯 휴먼명조·표 7슬롯 맑은 고딕은 정본과 같음, 원문 ○·숫자·가운뎃점은 본문 슬롯대로 휴먼명조). 정본의 제목틀 밖 제목 글자 속성 9(함초롬바탕 14pt)는 템플릿 기본값이고 11-30 결정 대상이 아니어서 따르지 않음 — 제목 H1~H3 휴먼명조 유지(Vault §7-1과 같음). 코드 블록 맑은 고딕은 슬롯이 아니라 역할 지정(Vault §7-1)이라 유지. `anyway_to_hwpx_com.py` 글꼴 주석에 원칙만 기록, 동작 변경 없음.
  3. 설계 기록 충돌: "사용자 결정 우선으로 변경" → Vault 서식 정본 `00_공통규칙/HWPX_작성규칙.md` §7-3·§8-2·§8-3·§8-6, 그리고 11-30 충돌 목록에서 빠졌던 §8-5(AutoHeight ↔ 줄 수 기준 행 높이)를 결정값으로 개정. 실행 경로인 Google Drive 커넥터에 파일 내용 수정 기능이 없어(`update_file`은 메타데이터만, 파일 `canEdit=false`) 사용자 승인('로컬로 반영')으로 로컬 G: 경로에 개정 초안을 그대로 씀 — 원본 해시 확인·백업 후 반영, 결과가 초안과 바이트 동일(10,802 → 12,204 bytes), Drive 쪽 같은 파일의 크기·수정 시각 갱신 확인. 초안·diff·원본 백업은 세션 노트 폴더. §10(`to_hwpx_com.py` 구현 기록)은 그대로 — 정본을 코드로 강제하는 `to_hwpx_com.py`와 어긋날 수 있음(스크립트 미확인).
  4. 경계 사례(짧은 라벨 열이 칸 폭을 조금 넘어 '생태탐/사'로 나뉨): 그대로 둠.
  5. COM `'Align'` 결함: 차후 정리.
- 검증: `py_compile` OK, unittest 461 OK(skip 3, 11-30과 같음). 주석만 바뀌어 실COM 재실행 안 함.
- 후속(같은 날):
  - `~/.claude/to_hwpx_com.py`는 이 저장소 원래 checkout에 위임하는 wrapper로 확인. 원래 checkout `main`을 `23f04ec`에서 `c30d80a`로 fast-forward함(사용자 선택, 푸시 안 함). wrapper 경로로 개정 정본 값 15/15 로드, `--help` 정상 — 실COM 변환은 안 함.
  - 정본 §10(행 높이·점검표 표현)도 현행 코드에 맞게 로컬 반영(12,204 → 12,461 bytes, 초안과 바이트 동일).

## 2026-12-01 COM 문단 정렬 결함 수정 — `'Align'` → `'AlignType'`, 제목 가운데 (브랜치 `claude/wonderful-blackburn-6b3a42`, 기준 `ee107e4`)

- 실COM 탐침(새 문서, 항목만 바꿔 저장 후 `hh:align horizontal` 판독, COM 재조회값 병기):
  - `'Align'=3` → JUSTIFY(재조회 0) — 없는 항목이라 오류 없이 무시. 10-13 이후 모든 본문 문단이 양쪽 정렬로 저장된 원인.
  - `'AlignType'` 0~5 → JUSTIFY·LEFT·RIGHT·CENTER·DISTRIBUTE·DISTRIBUTE_SPACE(재조회값 일치).
  - 목록 여백(`LeftMargin` 1800 → hc:left 900) 뒤 `LeftMargin` 0을 명시하면 0으로 저장, 지정하지 않을 때만 900 상속. `set_para_shape`는 항상 명시하므로 `fix_body_text_prid`가 목록 바로 뒤 제목·구분선·그림을 paraPr 0(양쪽)으로 되돌리는 일은 없음(아래 실측으로도 확인). 같은 함수 독스트링의 'LeftMargin 0 무시' 서술은 명시 0에는 맞지 않음(코드 변경 없음).
- 변경:
  - `set_para_shape`: `SetItem('Align', …)` → `SetItem('AlignType', …)`, 값 대응 주석.
  - 제목(번호 없는 H1~H3, XLSX 시트 제목 포함) 정렬값 1 → 3: 탐침상 1은 왼쪽이라 항목 이름만 고치면 '제목 가운데'가 되지 않음. 첫 커밋부터 표 머리글 3(가운데)·내용 칸 1(왼쪽)으로 Vault §8-2·§8-3과 맞게 써 온 같은 번호 체계상 제목 1은 왼쪽 의도였을 수 있음 — 가운데는 이번 작업 완료 기준(제목 H1~H3 가운데)·Vault §9-2(양식 문서 H1 가운데)에 따른 결정. 되돌리려면 `build_doc` 제목 분기 한 줄.
  - 그 밖의 지정값은 그대로: 인용·코드 1(왼쪽), 구분선·그림 3(가운데), 본문·목록·공문 머리·붙임 0(양쪽). 표 셀 COM 값(3·1)은 표 후처리(`ensure_cell_para_pr`)가 열 판정으로 다시 정함 — `table_model.TableCellStyle`에 주석만 추가.
- 테스트(COM 대역, +6건): `AlignType` 전송·`Align` 미전송, 블록별 첫 문단 정렬값(h·hr·image 3 / bq·code 1 / p·li·official_header·attachment 0), 표 셀 머리글 3·내용 1, 정렬이 남는 새 구조의 후처리 사슬(머리글 셀이 구분선과 가운데 속성 공유·내용 셀이 왼쪽 속성 단독 → 셀은 150% 복제·열 판정 정렬, 구분선 가운데·160% 유지, 본문 양쪽·160%, 번호 연속·itemCnt 일치).
- unittest: 467 OK(skip 3). 기준선 실행(코드 변경 전) 1회는 `test_cooperative_timeout_remains_timeout_after_child_cleanup` 1건 오류(2초 제한 자식 프로세스 정리 파일 미생성, 다른 세션 동시 작업 중 부하) — 단독 5/5 통과·변경 후 전체 실행 통과로 시간 의존 불안정으로 판단.
- 실COM 변경 전·후 각 1회(420초 제한): 시작 전 `Hwp.exe` 0개(조회 명령은 실행 중 프로세스로 동작 확인), `DispatchEx` 전후 PID 비교로 새 `-Automation -Embedding` 인스턴스 1개에서만 실행(PID 21856·30496), 보안 모듈 `FilePathCheckerModule`, 창 숨김, `Quit` 정상·종료 후 `Hwp.exe` 0개.
- 견본 6건(정렬 전용 견본 + `sample.md`·`sample_complex.md`·`table_profiles_9.md`·`sample_official.md` 시행문·끝 표시·`sample.xlsx`, 견본별 출력 폴더) — 문단을 paraPr 번호가 아니라 해석된 속성으로 대조:
  - 정렬 외 차이 0(문단 속성·글자 속성·텍스트 해시·문단/표/셀/그림 수·변환 노트·한글 PDF 쪽 수 모두 같음). 정합성 문제 전·후 0(charPr·paraPr 0부터·borderFill 1부터 번호 연속, 모든 itemCnt, 참조 해석). 편집기 안전 게이트 PASS 6/6, 스키마 문제 0(패키지 경고 1종은 11-30과 같음).
  - 정렬 변경: 정렬 견본 제목 4(H1·H2·H2 목록 바로 뒤·H3 글머리 바로 뒤)·구분선 2(목록 바로 뒤·표 뒤)·그림 1(목록 바로 뒤) JUSTIFY→CENTER, 인용 2·코드 1 JUSTIFY→LEFT / `sample.md`·`table_profiles_9.md` H1, `sample.xlsx` 시트 제목 JUSTIFY→CENTER / `sample_complex.md`·`sample_official.md`는 번호 없는 제목이 없어 변경 없음.
  - paraPr 개수 견본마다 +3(참조 판독으로 확인): ① COM이 셀에 준 가운데·왼쪽 원본 속성이 더는 본문 속성과 합쳐지지 않고, 표 후처리가 셀을 복제 속성으로 옮긴 뒤 참조 없이 남음(정렬 견본은 가운데 원본을 구분선이 함께 써서 왼쪽 1개만) ② 셀 복제는 (원본, 셀 서식)마다 하나라, 셀이 원본 하나를 공유하던 종전 2개에서 머리글 원본·내용 원본으로 나뉘어 3개(머리글 원본·내용 원본의 짧은 칸 복제는 내용이 같음). 번호·itemCnt·참조 정합성 영향 없음.
- 범위 메모(미실측): 번호가 붙은 제목을 목록으로 바꾸는 처리는 Markdown 파서에만 있음. DOCX(제목 스타일)·HTML(`h1`~`h6`)·PDF 편집 경로(opendataloader heading)·kordoc IR의 제목은 '1. 추진 배경'처럼 번호가 있어도 `h`로 남아 이번 변경으로 가운데 정렬됨. 실COM 실측은 Markdown·XLSX만 함.
- 세션 B가 실행한 코드는 이 커밋의 코드와 같음(세션 B 뒤 바뀐 파일은 `verification-log.md`뿐).

## 2026-12-01 DOCX·HTML 번호 제목 → 목록 항목 (사용자 지시)

- 지시: "DOCX·HTML 제목도 번호 있으면 목록으로 바꿔줘" — 위 제목 가운데 정렬 뒤, 번호 붙은 제목(1. 추진 배경 등)이 가운데 제목으로 가던 범위 메모에 대한 결정.
- 변경: `_heading_block` 추가 — Markdown 파서와 같은 규칙(`_detect_list_item`, 글머리 `•` 제외, 시행문은 로마숫자 미인식)으로 번호 제목은 `li`(단계·기호·내용), 나머지는 `h`. HTML `h1`~`h6`(`_plain_inline` 정리)과 DOCX 제목 스타일(Heading·제목·머리말 N, 원문 그대로)에 적용. Markdown 경로는 그대로.
- 범위 밖(그대로): PDF 편집 경로(opendataloader heading)·kordoc IR 제목 — 번호가 있어도 `h`(가운데)로 남음. → 아래 후속 항목에서 적용.
- 테스트 +3: HTML 번호 제목 단계(1.→1, 가.→2, Ⅱ.→0)·일반 제목·글머리 제목 유지, DOCX 제목 스타일, 시행문 로마숫자 규칙. unittest 470 OK(skip 3).
- 실COM 1회(420초 제한): 시작 전 사용자 열람용 한글 1개(PID 26676, 자동화 아님, 다른 저장소 문서)·`-Automation` 0개 확인, 새 자동화 인스턴스(PID 42844)에서만 실행·정상 종료, 사용자 창 미접촉. DOCX·HTML 견본(번호 없는 제목 2·Ⅰ./1./가. 제목 3·본문 1): 번호 없는 제목 CENTER(PDF 가운데 297.5pt), 번호 제목 JUSTIFY 목록 0·1·2단계(PDF 시작 77.1·79.9·84.1pt), 두 형식 결과 같음. 정합성 문제 0, 변환 노트 0, 편집기 안전 게이트 PASS 2/2, 한글 재열람·PDF 내보내기 정상.

## 2026-12-01 PDF 편집 경로·kordoc 번호 제목 → 목록 항목 (사용자 지시)

- 지시: "PDF·kordoc 제목도 번호 있으면 목록으로 바꿔줘".
- 변경: `_odl_element_to_blocks`의 heading 분기와 `parse_kordoc_document`(kordoc IR → 블록 직후)에 `_heading_block` 적용 — DOCX·HTML·Markdown과 같은 규칙. `document_ir.py`는 변환기 규칙에 의존하지 않게 그대로 두고 호출 쪽에서 바꿈. 제목 원문은 그대로(앞뒤 공백만 제거).
- 테스트 +2: PDF heading(번호 제목 단계, PDF 추출식 붙은 기호 '가.법적' 정규화, 일반·글머리 제목 유지), kordoc(계획서 Ⅰ./1./가. → 0·1·2단계, 시행문 로마숫자 미인식). unittest 472 OK(skip 3).
- 실제 엔진 읽기(한글 COM 불필요 단계):
  - kordoc: 원본 checkout의 기설치 `deps/kordoc`을 `HWPX_KORDOC_HOME`으로 지정(새 설치 없음), 제목 스타일 DOCX → 번호 없는 제목 2 `h`, Ⅰ./1./가. 제목 목록 0·1·2단계, 본문 `p`.
  - PDF 편집 경로: 맑은 고딕 굵은 큰 글자 제목 5개 PDF → opendataloader가 5개 모두 heading으로 분류, 제목 분기 호출 기록상 번호 제목 3개가 목록(0·1·2단계), 나머지 2개 `h`.
  - 한글 조판(목록·제목 블록 → 정렬·들여쓰기)은 바로 위 DOCX·HTML 실COM 실측과 같은 블록이라 실COM 재실행 안 함.
- 참고: 세션 scratchpad가 작업 중 정리돼 앞선 실측 산출물(HWPX·PDF)은 남아 있지 않음. 수치는 이 기록과 세션 노트 폴더 `com-align-fix-2026-12-01.md`에 있음.
- 한글 PDF 실측(정렬 견본, A4 폭 595.0pt·가운데 297.5pt): 제목 4개·그림·구분선 가운데 297.5~297.6pt(종전 왼쪽 여백 70.9pt에서 시작), 인용·코드 위치 변화 없음(한 줄이라 종전 양쪽 정렬과 같게 보임).
