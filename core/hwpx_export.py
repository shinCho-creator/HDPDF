"""PDF를 한글(HWPX) 문서로 변환한다 — 텍스트 편집이 가능한 문서로 만드는 게 목표다.

HWPX는 한컴의 공개 XML 포맷(zip 컨테이너 + XML)이라 그 자체로는 "열 수만
있으면" 되는 문서가 아니라, 스키마를 최대한 정확히 지켜야 실제 한글
프로그램이나 다른 HWPX 리더가 오류 없이 열어준다. 이 스키마를 문서만 보고
처음부터 재현하는 대신, 이 컴퓨터에 실제로 설치된 한글(HWP)을 COM으로 조작해
샘플 문서를 만들고(일반 문단, 굵게/기울임/색상, 그림, 표) 그 안의 XML을
직접 뜯어봐서(리버스 엔지니어링) 확인한 정확한 구조를 그대로 재사용한다.

핵심 전략 — "틀은 실제 한글이 만든 걸 그대로 쓰고, 내용만 갈아 끼운다":
  - `ui/assets/hwpx_template/`에는 실제 한글이 저장한 빈 문서에서 뽑아낸
    mimetype/version.xml/settings.xml/META-INF/*/Contents/header.xml을 그대로
    담아뒀다(표를 위한 테두리 스타일 하나만 수동으로 더 추가해뒀다). 이
    파일들은 문서 내용과 무관한 스타일·설정 보일러플레이트라 손대지 않고
    재사용한다(그래서 이 프로그램은 한글이 설치돼 있지 않은 사용자 PC에서도
    정상적으로 HWPX를 "만들" 수 있다 — 한글은 이 스키마를 알아내는 데만 한
    번 썼을 뿐, 런타임에는 전혀 필요 없다).
  - 실제로 페이지마다 달라지는 `Contents/section0.xml`(본문)과, 글자 크기/
    굵게/기울임/색상 조합마다 필요한 `hh:charPr` 항목, 그림의 원본 바이트
    (`BinData/`)만 매번 새로 만든다.

**알려진 제한사항**: 글자 위치는 PDF의 정확한 좌표를 그대로 재현하는 대신,
읽는 순서대로(위에서 아래) 이어지는 일반 문단으로 흘려보낸다(docx 변환의
pdf2docx와 비슷한 수준의 절충 — 정확한 배치를 그대로 유지하는 pptx 변환과는
다른 방식). 그림은 페이지 안에서의 정확한 좌표 대신 흐름 안에 순서대로
끼워 넣는 "인라인" 방식으로 들어간다(그림 앞뒤 텍스트와 같은 문단 흐름 안).
표는 셀 병합(가로/세로 합침)은 아직 지원하지 않는다 — PyMuPDF의 표 인식이
병합 정보를 안정적으로 주지 않아, 병합된 표는 병합이 풀린 채로 들어갈 수
있다. 목표가 "편집 가능한 텍스트/표/그림"이지 "픽셀 단위로 원본과 똑같은
모양"이 아니라서 내린 선택이다.
"""

from __future__ import annotations

import os
import re
import sys
import zipfile
from xml.sax.saxutils import escape as _xesc

import pymupdf as fitz

from core.pdf_engine import PdfEngineError

HWPUNIT_PER_PT = 100  # 1pt(1/72인치) = 100 HWPUNIT(1/7200인치) — 정확히 100배.

_NS = (
    'xmlns:ha="http://www.hancom.co.kr/hwpml/2011/app" '
    'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
    'xmlns:hp10="http://www.hancom.co.kr/hwpml/2016/paragraph" '
    'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
    'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core" '
    'xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" '
    'xmlns:hhs="http://www.hancom.co.kr/hwpml/2011/history" '
    'xmlns:hm="http://www.hancom.co.kr/hwpml/2011/master-page" '
    'xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'xmlns:opf="http://www.idpf.org/2007/opf/" '
    'xmlns:ooxmlchart="http://www.hancom.co.kr/hwpml/2016/ooxmlchart" '
    'xmlns:hwpunitchar="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar" '
    'xmlns:epub="http://www.idpf.org/2007/ops" '
    'xmlns:config="urn:oasis:names:tc:opendocument:xmlns:config:1.0"'
)

# 템플릿 header.xml이 이미 쓰고 있는 charPr id는 0~6 — 새로 추가하는 항목은 여기서부터.
_FIRST_CUSTOM_CHAR_PR_ID = 7

# 템플릿 header.xml에 표를 위해 미리 추가해둔 테두리 스타일(검은 실선 0.12mm, 사방).
_TABLE_BORDER_FILL_ID = 3

_IMAGE_MEDIA_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "bmp": "image/bmp",
    "gif": "image/gif",
    "tiff": "image/tiff",
    "tif": "image/tiff",
}


def _hwpx_template_dir() -> str:
    """`ui/assets/hwpx_template/` 경로. PyInstaller onefile로 빌드하면 리소스가
    실행 시점에 `sys._MEIPASS`로 풀리므로, `ui/main_window.py`의
    `app_icon_path()`와 같은 패턴으로 얼어붙은 상태인지 먼저 확인한다."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base_dir = sys._MEIPASS
    else:
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_dir, "ui", "assets", "hwpx_template")


def _build_sec_pr(width: int, height: int) -> str:
    """섹션(페이지) 속성 — 첫 문단의 첫 run 안에 한 번만 들어간다. 실제 한글이
    저장한 빈 문서의 secPr을 그대로 옮기고 width/height/margin만 바꿔 끼웠다."""
    landscape = "WIDELY" if width > height else "NARROWLY"
    return (
        f'<hp:secPr id="" textDirection="HORIZONTAL" spaceColumns="1134" tabStop="8000" '
        f'tabStopVal="4000" tabStopUnit="HWPUNIT" outlineShapeIDRef="1" memoShapeIDRef="0" '
        f'textVerticalWidthHead="0" masterPageCnt="0">'
        f'<hp:grid lineGrid="0" charGrid="0" wonggojiFormat="0"/>'
        f'<hp:startNum pageStartsOn="BOTH" page="0" pic="0" tbl="0" equation="0"/>'
        f'<hp:visibility hideFirstHeader="0" hideFirstFooter="0" hideFirstMasterPage="0" border="SHOW_ALL" '
        f'fill="SHOW_ALL" hideFirstPageNum="0" hideFirstEmptyLine="0" showLineNumber="0"/>'
        f'<hp:lineNumberShape restartType="0" countBy="0" distance="0" startNumber="0"/>'
        f'<hp:pagePr landscape="{landscape}" width="{width}" height="{height}" gutterType="LEFT_ONLY">'
        f'<hp:margin header="2835" footer="2835" gutter="0" left="2835" right="2835" top="2835" bottom="2835"/>'
        f'</hp:pagePr>'
        f'<hp:footNotePr><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
        f'<hp:noteLine length="-1" type="SOLID" width="0.12 mm" color="#000000"/>'
        f'<hp:noteSpacing betweenNotes="283" belowLine="567" aboveLine="850"/>'
        f'<hp:numbering type="CONTINUOUS" newNum="1"/><hp:placement place="EACH_COLUMN" beneathText="0"/></hp:footNotePr>'
        f'<hp:endNotePr><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
        f'<hp:noteLine length="14692344" type="SOLID" width="0.12 mm" color="#000000"/>'
        f'<hp:noteSpacing betweenNotes="0" belowLine="567" aboveLine="850"/>'
        f'<hp:numbering type="CONTINUOUS" newNum="1"/><hp:placement place="END_OF_DOCUMENT" beneathText="0"/></hp:endNotePr>'
        f'<hp:pageBorderFill type="BOTH" borderFillIDRef="1" textBorder="PAPER" headerInside="0" footerInside="0" fillArea="PAPER">'
        f'<hp:offset left="1417" right="1417" top="1417" bottom="1417"/></hp:pageBorderFill>'
        f'<hp:pageBorderFill type="EVEN" borderFillIDRef="1" textBorder="PAPER" headerInside="0" footerInside="0" fillArea="PAPER">'
        f'<hp:offset left="1417" right="1417" top="1417" bottom="1417"/></hp:pageBorderFill>'
        f'<hp:pageBorderFill type="ODD" borderFillIDRef="1" textBorder="PAPER" headerInside="0" footerInside="0" fillArea="PAPER">'
        f'<hp:offset left="1417" right="1417" top="1417" bottom="1417"/></hp:pageBorderFill>'
        f'</hp:secPr><hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl>'
    )


def _build_paragraph(
    pid: int,
    runs: list[tuple[str, int]],
    page_break: bool,
    sec_pr_xml: str | None = None,
    control_xml: str | None = None,
) -> str:
    """문단(hp:p) 하나를 만든다. 보통은 runs(텍스트, charPrIDRef 목록 — 한 줄
    안에 글꼴/크기/색이 섞여 있으면 run이 여러 개)로 채우지만, control_xml을
    주면(그림 `hp:pic`, 표 `hp:tbl`) 그 개체 하나만 담은 문단을 만든다(한글도
    그림/표를 문단 흐름 안에 넣을 때 이 형태를 쓴다). linesegarray는 뷰어가
    처음 열 때 참고하는 레이아웃 캐시값이라, 정확한 줄바꿈 위치를 계산하는
    대신 한글이 스스로 다시 흐름을 계산하도록 무난한 기본값만 채워 넣는다
    (실제 한글에서 열어 텍스트가 정확히 복원되는지 직접 검증했다 — 이 값
    자체가 틀려도 내용이나 편집 가능 여부에는 영향이 없다)."""
    body = ""
    if sec_pr_xml:
        body += f'<hp:run charPrIDRef="0">{sec_pr_xml}</hp:run>'
    if control_xml:
        body += f'<hp:run charPrIDRef="0">{control_xml}<hp:t/></hp:run>'
    elif runs:
        for text, char_pr_id in runs:
            body += f'<hp:run charPrIDRef="{char_pr_id}"><hp:t>{_xesc(text)}</hp:t></hp:run>'
    else:
        body += '<hp:run charPrIDRef="0"/>'
    pb = "1" if page_break else "0"
    return (
        f'<hp:p id="{pid}" paraPrIDRef="0" styleIDRef="0" pageBreak="{pb}" columnBreak="0" merged="0">'
        f'{body}'
        f'<hp:linesegarray><hp:lineseg textpos="0" vertpos="0" vertsize="1000" textheight="1000" '
        f'baseline="850" spacing="600" horzpos="0" horzsize="42520" flags="393216"/></hp:linesegarray>'
        f'</hp:p>'
    )


def _char_pr_xml(char_pr_id: int, size_pt: int, bold: bool, italic: bool, color_hex: str) -> str:
    """헤더에 추가할 charPr 하나. `<hh:bold/>`/`<hh:italic/>`의 위치(offset과
    underline 사이)는 실제 한글이 저장한 굵게/기울임 샘플을 뜯어봐서 확인한
    순서 그대로다 — 임의로 넣으면 스키마 순서가 어긋나 문제가 될 수 있다."""
    return (
        f'<hh:charPr id="{char_pr_id}" height="{size_pt * HWPUNIT_PER_PT}" textColor="{color_hex}" '
        f'shadeColor="none" useFontSpace="0" useKerning="0" symMark="NONE" borderFillIDRef="2">'
        f'<hh:fontRef hangul="1" latin="1" hanja="1" japanese="1" other="1" symbol="1" user="1"/>'
        f'<hh:ratio hangul="100" latin="100" hanja="100" japanese="100" other="100" symbol="100" user="100"/>'
        f'<hh:spacing hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"/>'
        f'<hh:relSz hangul="100" latin="100" hanja="100" japanese="100" other="100" symbol="100" user="100"/>'
        f'<hh:offset hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"/>'
        f'{"<hh:bold/>" if bold else ""}{"<hh:italic/>" if italic else ""}'
        f'<hh:underline type="NONE" shape="SOLID" color="#000000"/>'
        f'<hh:strikeout shape="NONE" color="#000000"/>'
        f'<hh:outline type="NONE"/>'
        f'<hh:shadow type="NONE" color="#B2B2B2" offsetX="10" offsetY="10"/>'
        f'</hh:charPr>'
    )


def _build_picture_xml(pic_id: int, bin_item_id: str, width_hu: int, height_hu: int) -> str:
    """그림 개체(hp:pic) — "인라인"(treatAsChar="1") 방식으로 넣는다. 즉 그림도
    문단 흐름 속의 글자 하나처럼 취급돼, 앞뒤 문단과 순서대로 이어진다(정확한
    좌표에 떠 있는 "부동" 배치 대신 — 구조가 훨씬 단순하고, 텍스트를 편집해도
    그림이 엉뚱한 곳에 남지 않는 장점이 있다). 실제 한글이 그림을 삽입해
    저장한 샘플을 그대로 참고해 필드 구성을 맞췄다."""
    cx, cy = width_hu // 2, height_hu // 2
    return (
        f'<hp:pic id="{pic_id}" zOrder="0" numberingType="PICTURE" textWrap="TOP_AND_BOTTOM" '
        f'textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" href="" groupLevel="0" instid="{pic_id}" reverse="0">'
        f'<hp:offset x="0" y="0"/>'
        f'<hp:orgSz width="{width_hu}" height="{height_hu}"/>'
        f'<hp:curSz width="0" height="0"/>'
        f'<hp:flip horizontal="0" vertical="0"/>'
        f'<hp:rotationInfo angle="0" centerX="{cx}" centerY="{cy}" rotateimage="1"/>'
        f'<hp:renderingInfo><hc:transMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
        f'<hc:scaMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
        f'<hc:rotMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/></hp:renderingInfo>'
        f'<hp:imgRect><hc:pt0 x="0" y="0"/><hc:pt1 x="{width_hu}" y="0"/>'
        f'<hc:pt2 x="{width_hu}" y="{height_hu}"/><hc:pt3 x="0" y="{height_hu}"/></hp:imgRect>'
        f'<hp:imgClip left="0" right="{width_hu}" top="0" bottom="{height_hu}"/>'
        f'<hp:inMargin left="0" right="0" top="0" bottom="0"/>'
        f'<hp:imgDim dimwidth="{width_hu}" dimheight="{height_hu}"/>'
        f'<hc:img binaryItemIDRef="{bin_item_id}" bright="0" contrast="0" effect="REAL_PIC" alpha="0"/>'
        f'<hp:effects/>'
        f'<hp:sz width="{width_hu}" widthRelTo="ABSOLUTE" height="{height_hu}" heightRelTo="ABSOLUTE" protect="0"/>'
        f'<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" '
        f'vertRelTo="PARA" horzRelTo="COLUMN" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
        f'<hp:outMargin left="0" right="0" top="0" bottom="0"/>'
        f'</hp:pic>'
    )


def _build_table_xml(
    tbl_id: int,
    rows_text: list[list[str]],
    col_widths_hu: list[int],
    row_heights_hu: list[int],
    total_width_hu: int,
    total_height_hu: int,
) -> str:
    """표 개체(hp:tbl). 셀 병합은 지원하지 않는다(colSpan/rowSpan은 항상 1) —
    PyMuPDF의 표 인식이 병합 정보를 안정적으로 주지 않는다. 필드 구성은 실제
    한글로 2행 3열 표를 만들어 저장한 샘플을 그대로 참고했다."""
    trs = []
    for r, row in enumerate(rows_text):
        tcs = []
        for c, cell_text in enumerate(row):
            cw = col_widths_hu[c] if c < len(col_widths_hu) else col_widths_hu[-1]
            ch = row_heights_hu[r] if r < len(row_heights_hu) else row_heights_hu[-1]
            runs = [(cell_text, 0)] if cell_text else []
            para = _build_paragraph(0, runs, False)
            tcs.append(
                f'<hp:tc name="" header="0" hasMargin="0" protect="0" editable="0" dirty="0" '
                f'borderFillIDRef="{_TABLE_BORDER_FILL_ID}">'
                f'<hp:subList id="" textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="CENTER" '
                f'linkListIDRef="0" linkListNextIDRef="0" textWidth="0" textHeight="0" hasTextRef="0" hasNumRef="0">'
                f'{para}</hp:subList>'
                f'<hp:cellAddr colAddr="{c}" rowAddr="{r}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                f'<hp:cellSz width="{cw}" height="{ch}"/>'
                f'<hp:cellMargin left="510" right="510" top="141" bottom="141"/></hp:tc>'
            )
        trs.append(f'<hp:tr>{"".join(tcs)}</hp:tr>')
    return (
        f'<hp:tbl id="{tbl_id}" zOrder="0" numberingType="TABLE" textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" '
        f'lock="0" dropcapstyle="None" pageBreak="CELL" repeatHeader="1" rowCnt="{len(rows_text)}" '
        f'colCnt="{len(col_widths_hu)}" cellSpacing="0" borderFillIDRef="{_TABLE_BORDER_FILL_ID}" noAdjust="0">'
        f'<hp:sz width="{total_width_hu}" widthRelTo="ABSOLUTE" height="{total_height_hu}" heightRelTo="ABSOLUTE" protect="0"/>'
        f'<hp:pos treatAsChar="0" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" '
        f'vertRelTo="PARA" horzRelTo="COLUMN" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
        f'<hp:outMargin left="141" right="141" top="141" bottom="141"/>'
        f'<hp:inMargin left="510" right="510" top="141" bottom="141"/>'
        f'{"".join(trs)}</hp:tbl>'
    )


def convert_to_hwpx(path: str, output_path: str) -> str:
    """PDF를 편집 가능한 한글(.hwpx) 문서로 변환한다(텍스트/그림/표). 한글
    (한컴오피스)이 설치돼 있지 않아도 동작한다 — `ui/assets/hwpx_template/`의
    실제 한글 보일러플레이트를 재사용하고, 내용만 순수 파이썬으로 채워 넣기
    때문이다.

    모듈 docstring 참고: 정확한 좌표 대신 읽는 순서대로 흐르는 일반 문단으로
    재구성하고, 그림은 인라인으로, 표는 병합 없는 단순 격자로 옮긴다."""
    with fitz.open(path) as doc:
        if doc.needs_pass:
            raise PdfEngineError("암호로 보호된 PDF는 먼저 암호를 해제한 뒤 변환할 수 있습니다.")
        if doc.page_count == 0:
            raise PdfEngineError("변환할 페이지가 없습니다.")

        first_rect = doc.load_page(0).rect
        width = round(first_rect.width * HWPUNIT_PER_PT)
        height = round(first_rect.height * HWPUNIT_PER_PT)

        style_map: dict[tuple[int, bool, bool, str], int] = {}
        next_char_pr_id = _FIRST_CUSTOM_CHAR_PR_ID

        def char_pr_id_for(size_pt: int, bold: bool, italic: bool, color_hex: str) -> int:
            nonlocal next_char_pr_id
            key = (size_pt, bold, italic, color_hex)
            if key not in style_map:
                style_map[key] = next_char_pr_id
                next_char_pr_id += 1
            return style_map[key]

        paragraphs: list[str] = []
        bin_data: list[tuple[str, str, bytes]] = []  # (item_id, ext, bytes)
        pid = 1
        next_object_id = 1  # 그림/표 공용 id 카운터(둘 다 같은 hp:ctrl id 공간을 씀)
        next_image_num = 1

        for page_index in range(doc.page_count):
            page = doc.load_page(page_index)
            text_dict = page.get_text("dict")
            try:
                tables = list(page.find_tables().tables)
            except Exception:  # noqa: BLE001 - 표 인식 실패는 그냥 표 없이 진행
                tables = []
            table_rects = [fitz.Rect(t.bbox) for t in tables]

            items: list[tuple[float, float, str, object]] = []
            for block in text_dict.get("blocks", []):
                bbox = block.get("bbox") or (0, 0, 0, 0)
                center = fitz.Point((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
                if block.get("type") == 0:
                    if any(tr.contains(center) for tr in table_rects):
                        continue  # 표 안 텍스트는 표 처리에서 다루므로 중복으로 넣지 않는다.
                    items.append((bbox[1], bbox[0], "text", block))
                elif block.get("type") == 1:
                    items.append((bbox[1], bbox[0], "image", block))
            for t in tables:
                items.append((t.bbox[1], t.bbox[0], "table", t))
            items.sort(key=lambda it: (it[0], it[1]))

            is_first_para_of_page = True
            page_has_content = False

            def append_paragraph(runs=None, control_xml=None):
                nonlocal pid, is_first_para_of_page, page_has_content
                sec_pr = _build_sec_pr(width, height) if (page_index == 0 and is_first_para_of_page) else None
                page_break = page_index > 0 and is_first_para_of_page
                paragraphs.append(_build_paragraph(pid, runs or [], page_break, sec_pr, control_xml))
                pid += 1
                is_first_para_of_page = False
                page_has_content = True

            for _y, _x, kind, payload in items:
                if kind == "text":
                    for line in payload.get("lines", []):
                        runs: list[tuple[str, int]] = []
                        for span in line.get("spans", []):
                            text = span.get("text", "").replace("\xa0", " ")
                            if not text.strip():
                                continue
                            size_pt = max(1, round(span.get("size", 10) or 10))
                            flags = span.get("flags", 0)
                            bold = bool(flags & 16)
                            italic = bool(flags & 2)
                            color_int = span.get("color", 0) or 0
                            color_hex = (
                                f"#{(color_int >> 16) & 255:02X}{(color_int >> 8) & 255:02X}{color_int & 255:02X}"
                            )
                            cpid = char_pr_id_for(size_pt, bold, italic, color_hex)
                            runs.append((text, cpid))
                        if runs:
                            append_paragraph(runs=runs)

                elif kind == "image":
                    try:
                        img_bytes = payload.get("image")
                        if not img_bytes:
                            continue
                        ext = (payload.get("ext") or "png").lower()
                        bbox = payload.get("bbox") or (0, 0, 0, 0)
                        w_hu = round((bbox[2] - bbox[0]) * HWPUNIT_PER_PT)
                        h_hu = round((bbox[3] - bbox[1]) * HWPUNIT_PER_PT)
                        if w_hu <= 0 or h_hu <= 0:
                            continue
                    except Exception:  # noqa: BLE001 - 이미지 하나가 이상해도 나머지 변환은 계속 진행
                        continue
                    item_id = f"image{next_image_num}"
                    next_image_num += 1
                    bin_data.append((item_id, ext, img_bytes))
                    pic_xml = _build_picture_xml(next_object_id, item_id, w_hu, h_hu)
                    next_object_id += 1
                    append_paragraph(control_xml=pic_xml)

                elif kind == "table":
                    try:
                        rows_text = [[c or "" for c in row] for row in payload.extract()]
                        if not rows_text or not rows_text[0]:
                            continue
                        col_count = len(rows_text[0])
                        total_w_hu = round((payload.bbox[2] - payload.bbox[0]) * HWPUNIT_PER_PT)
                        total_h_hu = round((payload.bbox[3] - payload.bbox[1]) * HWPUNIT_PER_PT)

                        # 셀이 병합된 표는 PyMuPDF가 병합으로 덮인 칸의 bbox를 None으로
                        # 준다(예: 2칸이 합쳐진 셀의 두 번째 칸) — 그 칸의 폭은 다른
                        # 행에서 같은 열의 실제 bbox를 찾아 대신 쓰고, 어느 행에도 없으면
                        # 표 전체 폭을 열 개수로 나눈 값으로 대체한다.
                        col_widths_hu: list[int | None] = [None] * col_count
                        for row in payload.rows:
                            for c, cell in enumerate(row.cells[:col_count]):
                                if cell is not None and col_widths_hu[c] is None:
                                    col_widths_hu[c] = round((cell[2] - cell[0]) * HWPUNIT_PER_PT)
                        fallback_col_width = max(1, total_w_hu // max(1, col_count))
                        col_widths_hu = [w if w is not None else fallback_col_width for w in col_widths_hu]

                        fallback_row_height = max(1, total_h_hu // max(1, len(rows_text)))
                        row_heights_hu = [
                            round((row.bbox[3] - row.bbox[1]) * HWPUNIT_PER_PT) if row.bbox else fallback_row_height
                            for row in payload.rows
                        ]
                    except Exception:  # noqa: BLE001 - 표 하나가 이상해도 나머지 변환은 계속 진행
                        continue
                    tbl_xml = _build_table_xml(
                        next_object_id, rows_text, col_widths_hu, row_heights_hu, total_w_hu, total_h_hu
                    )
                    next_object_id += 1
                    append_paragraph(control_xml=tbl_xml)

            if not page_has_content:
                # 스캔본처럼 텍스트가 없는 페이지도 최소한 페이지 구분(빈 쪽)은 유지한다.
                append_paragraph()

        section_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
            f'<hs:sec {_NS}>' + "".join(paragraphs) + "</hs:sec>"
        )

    template_dir = _hwpx_template_dir()
    header_path = os.path.join(template_dir, "Contents", "header.xml")
    with open(header_path, "r", encoding="utf-8") as f:
        header_xml = f.read()

    new_char_prs = "".join(
        _char_pr_xml(cid, size_pt, bold, italic, color_hex)
        for (size_pt, bold, italic, color_hex), cid in style_map.items()
    )
    match = re.search(r'<hh:charProperties itemCnt="(\d+)">', header_xml)
    old_count = int(match.group(1))
    header_xml = header_xml.replace(
        f'<hh:charProperties itemCnt="{old_count}">',
        f'<hh:charProperties itemCnt="{old_count + len(style_map)}">',
        1,
    )
    header_xml = header_xml.replace("</hh:charProperties>", new_char_prs + "</hh:charProperties>", 1)

    title = _xesc(os.path.splitext(os.path.basename(output_path))[0])
    manifest_items = [
        '<opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>',
        '<opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/>',
        '<opf:item id="settings" href="settings.xml" media-type="application/xml"/>',
    ]
    for item_id, ext, _data in bin_data:
        media_type = _IMAGE_MEDIA_TYPES.get(ext, "image/png")
        manifest_items.append(
            f'<opf:item id="{item_id}" href="BinData/{item_id}.{ext}" media-type="{media_type}" isEmbeded="1"/>'
        )
    content_hpf = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
        f'<opf:package {_NS} version="" unique-identifier="" id="">'
        f'<opf:metadata><opf:title>{title}</opf:title><opf:language>ko</opf:language>'
        '<opf:meta name="creator" content="text">HDPDF</opf:meta>'
        '<opf:meta name="subject" content="text"/><opf:meta name="description" content="text"/>'
        '<opf:meta name="lastsaveby" content="text">HDPDF</opf:meta>'
        '<opf:meta name="date" content="text"/><opf:meta name="keyword" content="text"/>'
        f'</opf:metadata><opf:manifest>{"".join(manifest_items)}</opf:manifest><opf:spine>'
        '<opf:itemref idref="header" linear="yes"/><opf:itemref idref="section0" linear="yes"/>'
        '</opf:spine></opf:package>'
    )

    try:
        with zipfile.ZipFile(output_path, "w") as z:
            z.writestr("mimetype", "application/hwp+zip", compress_type=zipfile.ZIP_STORED)
            z.write(os.path.join(template_dir, "version.xml"), "version.xml")
            z.writestr("Contents/header.xml", header_xml)
            z.writestr("Contents/section0.xml", section_xml)
            z.write(os.path.join(template_dir, "settings.xml"), "settings.xml")
            z.writestr("Contents/content.hpf", content_hpf)
            z.write(os.path.join(template_dir, "META-INF", "container.xml"), "META-INF/container.xml")
            z.write(os.path.join(template_dir, "META-INF", "container.rdf"), "META-INF/container.rdf")
            z.write(os.path.join(template_dir, "META-INF", "manifest.xml"), "META-INF/manifest.xml")
            for item_id, ext, data in bin_data:
                z.writestr(f"BinData/{item_id}.{ext}", data)
    except OSError as exc:
        raise PdfEngineError(f"HWPX 변환 중 오류가 발생했습니다: {exc}") from exc

    return output_path
