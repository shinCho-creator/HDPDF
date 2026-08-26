"""
core/pdf_engine.py
------------------
PyMuPDF(fitz) 기반 PDF 처리 엔진.
UI(PySide6)와 완전히 분리되어 있어 단독으로 테스트/재사용 가능.

Phase 1 범위:
  - 문서 열기 / 페이지 렌더링(썸네일, 뷰어)
  - 페이지 회전 / 삭제 / 병합 / 분할
  - 워터마크(텍스트) 삽입
  - 암호화(비밀번호 설정) / 복호화(비밀번호 해제)
"""

from __future__ import annotations

import difflib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from typing import Iterable, Sequence

import pymupdf as fitz  # PyMuPDF (신형 모듈명으로 임포트 — 'import fitz'는 구버전 호환용이라
                          # 최신 PyMuPDF에서 "deprecated" 경고를 출력하므로 이 방식을 사용)


class PdfEngineError(Exception):
    """PDF 처리 중 발생하는 사용자에게 보여줄 만한 에러."""


@dataclass
class PageThumbnail:
    index: int
    width: int
    height: int
    png_bytes: bytes


# -- 텍스트 편집 (Phase 4)용 폰트 추정 헬퍼 ------------------------------------
# 한글/일본어/중국어가 섞인 새 텍스트는 PyMuPDF 내장 CJK 폰트를 우선 쓴다: 원본
# 임베디드 폰트는 대개 문서에 실제 쓰인 글자만 담은 서브셋이라, 새로 입력한 글자가
# 원본에 없던 글자면 깨질 위험이 크기 때문이다. 내장 CJK 폰트는 항상 전체 글자를
# 지원하므로 이 위험이 없다.
_HANGUL_RE = re.compile("[㄰-㆏가-힣ᄀ-ᇿ]")
_KANA_RE = re.compile("[぀-ヿ]")
_CJK_RE = re.compile("[一-鿿㐀-䶿]")

_BASE14_BY_STYLE = {
    (False, False, False): "helv",
    (False, True, False): "hebo",
    (False, False, True): "heit",
    (False, True, True): "hebi",
    (True, False, False): "tiro",
    (True, True, False): "tibo",
    (True, False, True): "tiit",
    (True, True, True): "tibi",
}
_MONO_BY_STYLE = {
    (False, False): "cour",
    (True, False): "cobo",
    (False, True): "coit",
    (True, True): "cobi",
}


_FONT_STYLE_SUFFIXES = re.compile(
    r"(psmt|mt|ps|bolditalic|boldoblique|bold|italic|oblique|regular)", re.IGNORECASE
)


def _normalize_font_family(name: str) -> str:
    """폰트 이름 표기 차이(예: 'ArialMT' vs 'Arial Regular', 서브셋 접두사
    'ABCDEF+맑은고딕-Bold')를 보정해 계열명만 비교할 수 있게 정규화한다."""
    if not name:
        return ""
    name = name.split("+")[-1]  # 서브셋 접두사(예: ABCDEF+) 제거
    name = re.sub(r"[\s,\-_]", "", name)
    name = _FONT_STYLE_SUFFIXES.sub("", name)
    return name.lower()


def _guess_builtin_cjk_font(text: str) -> str | None:
    if _HANGUL_RE.search(text):
        return "korea"
    if _KANA_RE.search(text):
        return "japan"
    if _CJK_RE.search(text):
        return "china-s"
    return None


def _guess_base14_font(fontname: str, flags: int) -> str:
    """스팬의 원본 폰트 이름/스타일 플래그(get_text('dict')의 span['flags'])를 보고
    가장 비슷한 PDF 표준 14 폰트를 고른다. flags 비트: 2=이탤릭, 4=세리프,
    8=고정폭, 16=볼드."""
    name = (fontname or "").lower()
    monospaced = bool(flags & 8) or any(k in name for k in ("courier", "consol", "mono"))
    serif = bool(flags & 4) or any(
        k in name for k in ("times", "serif", "georgia", "garamond", "batang", "myeongjo")
    )
    bold = bool(flags & 16) or "bold" in name
    italic = bool(flags & 2) or "italic" in name or "oblique" in name
    if monospaced:
        return _MONO_BY_STYLE[(bold, italic)]
    return _BASE14_BY_STYLE[(serif, bold, italic)]


class PdfDocument:
    """열려 있는 PDF 한 개를 감싸는 클래스. 편집은 메모리 상에서 이루어지고
    save()를 호출해야 디스크에 반영된다."""

    def __init__(self, path: str):
        self.path = path
        self._needs_password = False
        try:
            self.doc = fitz.open(path)
        except Exception as exc:  # noqa: BLE001
            raise PdfEngineError(f"PDF를 열 수 없습니다: {exc}") from exc

        if self.doc.needs_pass:
            self._needs_password = True

        self._chars_cache: dict[int, list[dict]] = {}

    # -- 기본 정보 -----------------------------------------------------
    @property
    def needs_password(self) -> bool:
        return self._needs_password

    def authenticate(self, password: str) -> bool:
        ok = bool(self.doc.authenticate(password))
        if ok:
            self._needs_password = False
        return ok

    @property
    def page_count(self) -> int:
        return self.doc.page_count

    def close(self) -> None:
        self.doc.close()

    # -- 실행 취소/다시 실행 (전체 문서 스냅샷 방식) --------------------------
    def snapshot_bytes(self) -> bytes:
        """실행 취소용으로 현재 메모리 상태 전체를 바이트로 저장한다.
        되돌리기용 임시 스냅샷이라 속도를 위해 압축/가비지컬렉션 없이 저장한다."""
        return self.doc.tobytes(garbage=0, deflate=False)

    def restore_from_bytes(self, data: bytes) -> None:
        """snapshot_bytes()로 저장해둔 상태로 되돌린다(실행 취소/다시 실행)."""
        self.doc.close()
        self.doc = fitz.open(stream=data, filetype="pdf")

    # -- 렌더링 ----------------------------------------------------------
    def render_page_png(self, index: int, zoom: float = 1.0, *, annots: bool = True) -> bytes:
        """지정 페이지를 PNG bytes로 렌더링한다. UI 쪽에서 QPixmap으로 변환해 사용.
        annots=False로 주면 하이라이트/메모/도장/서명 등 주석을 뺀 원본 콘텐츠만 렌더링한다
        (인쇄 시 "문서만" 옵션에 사용)."""
        if not (0 <= index < self.page_count):
            raise PdfEngineError(f"페이지 인덱스가 범위를 벗어났습니다: {index}")
        page = self.doc.load_page(index)
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat, alpha=False, annots=annots)
        return pix.tobytes("png")

    def page_size(self, index: int) -> tuple[float, float]:
        page = self.doc.load_page(index)
        rect = page.rect
        return rect.width, rect.height

    # -- 페이지 조작 -------------------------------------------------------
    def rotate_page(self, index: int, degrees: int) -> None:
        """degrees는 90 단위 상대 회전값(90, -90, 180 등)."""
        page = self.doc.load_page(index)
        new_rotation = (page.rotation + degrees) % 360
        page.set_rotation(new_rotation)

    def delete_pages(self, indices: Iterable[int]) -> None:
        idx_sorted = sorted(set(indices), reverse=True)
        if len(idx_sorted) >= self.page_count:
            raise PdfEngineError("모든 페이지를 삭제할 수 없습니다.")
        for i in idx_sorted:
            self.doc.delete_page(i)

    def insert_pdf_pages(self, other_path: str, at_index: int | None = None) -> None:
        """다른 PDF의 모든 페이지를 현재 문서에 삽입한다."""
        with fitz.open(other_path) as other:
            self.doc.insert_pdf(other, start_at=at_index if at_index is not None else -1)

    def insert_blank_page(
        self, at_index: int | None = None, *, width: float | None = None, height: float | None = None
    ) -> None:
        """빈 페이지 한 장을 삽입한다. width/height(포인트 단위)를 안 주면, 삽입 위치
        바로 앞 페이지(없으면 문서의 첫 페이지, 문서가 아예 비어 있으면 A4)와 같은
        크기로 맞춘다 — 문서 안에 크기가 다른 페이지가 섞여 있어도 삽입 지점 기준
        문맥에 자연스럽게 맞는 크기가 되게 하기 위함."""
        if width is None or height is None:
            ref_index = None
            if self.page_count > 0:
                ref_index = max(0, min((at_index if at_index is not None else self.page_count) - 1, self.page_count - 1))
            if ref_index is not None:
                width, height = self.page_size(ref_index)
            else:
                width, height = 595.0, 842.0  # A4
        pno = at_index if at_index is not None else -1
        self.doc.new_page(pno=pno, width=width, height=height)

    def reorder_pages(self, new_order: Sequence[int]) -> None:
        """new_order는 0-based 페이지 인덱스의 새 순서."""
        self.doc.select(list(new_order))

    # -- 페이지 복사/붙여넣기/이미지로 내보내기 (썸네일 패널 우클릭 메뉴) ---------
    def copy_pages_to_bytes(self, indices: Sequence[int]) -> bytes:
        """지정한 페이지들만 담은 새 PDF를 메모리 안에서 만들어 바이트로 반환한다.
        이 바이트를 다른 문서(다른 탭 포함)의 insert_pdf_bytes()에 그대로 넘기면
        "복사해서 다른 곳에 붙여넣기"가 된다 — 파일로 저장하지 않고 메모리로만
        오가므로 임시 파일 정리를 신경 쓸 필요가 없다."""
        new_doc = fitz.open()
        try:
            for i in indices:
                new_doc.insert_pdf(self.doc, from_page=i, to_page=i)
            return new_doc.tobytes()
        finally:
            new_doc.close()

    def insert_pdf_bytes(self, data: bytes, at_index: int | None = None) -> None:
        """copy_pages_to_bytes()로 만든(또는 임의의) PDF 바이트를 현재 문서에 삽입한다."""
        with fitz.open(stream=data, filetype="pdf") as other:
            self.doc.insert_pdf(other, start_at=at_index if at_index is not None else -1)

    def render_page_image_bytes(
        self, index: int, zoom: float = 1.0, *, fmt: str = "png", jpg_quality: int = 92, annots: bool = True
    ) -> bytes:
        """render_page_png()의 일반화 버전 — PNG 외에 JPG로도 렌더링한다("이미지로
        내보내기" 전용). render_page_png()는 뷰어/썸네일 등 다른 곳에서 PNG 고정으로
        널리 쓰이고 있어 그대로 두고, 형식을 고를 수 있어야 하는 내보내기 쪽만 이
        메서드를 새로 쓴다."""
        if not (0 <= index < self.page_count):
            raise PdfEngineError(f"페이지 인덱스가 범위를 벗어났습니다: {index}")
        page = self.doc.load_page(index)
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat, alpha=False, annots=annots)
        if fmt == "jpg":
            return pix.tobytes("jpg", jpg_quality=jpg_quality)
        return pix.tobytes("png")

    def native_export_zoom(self, index: int, *, default_dpi: float = 300.0) -> float:
        """"원본 수준" 해상도로 내보내기 위한 렌더링 배율(zoom)을 계산한다. 스캔한
        PDF처럼 페이지에 이미지가 박혀 있으면, 그중 가장 해상도가 높은 이미지를
        기준으로 다시 렌더링해도 화질 손실이 없는 배율을 구한다(픽셀 크기 ÷ 실제
        배치 크기로 원본 DPI를 역산). 이미지가 없는 페이지(순수 벡터/텍스트)는
        "원본 해상도"라는 개념 자체가 없으므로, 인쇄해도 충분히 선명한 기본 DPI로
        대신한다."""
        page = self.doc.load_page(index)
        best_dpi = 0.0
        for img in page.get_images(full=True):
            xref = img[0]
            try:
                rects = page.get_image_rects(xref)
                info = self.doc.extract_image(xref)
            except Exception:  # noqa: BLE001
                continue
            px_w, px_h = info.get("width"), info.get("height")
            if not px_w or not px_h:
                continue
            for r in rects:
                if r.width <= 0 or r.height <= 0:
                    continue
                best_dpi = max(best_dpi, px_w / (r.width / 72.0), px_h / (r.height / 72.0))
        dpi = best_dpi if best_dpi > 0 else default_dpi
        return dpi / 72.0

    def export_pages_as_images(
        self,
        indices: Sequence[int],
        output_dir: str,
        *,
        zoom: float | None = 3.0,
        fmt: str = "png",
        jpg_quality: int = 92,
    ) -> list[str]:
        """지정한 페이지들을 각각 이미지 파일로 저장하고, 저장된 경로 목록을 반환한다.
        zoom=3.0(기본값)은 대략 216dpi로, 화면 보기용보다 인쇄/공유에 적합한
        해상도다. zoom=None을 주면 페이지마다 native_export_zoom()으로 "원본 수준"
        해상도를 자동으로 계산해 쓴다(페이지별로 포함된 이미지 해상도가 다를 수
        있어 페이지마다 다시 계산한다)."""
        ext = "jpg" if fmt == "jpg" else "png"
        paths = []
        for i in indices:
            page_zoom = zoom if zoom is not None else self.native_export_zoom(i)
            image_bytes = self.render_page_image_bytes(i, zoom=page_zoom, fmt=fmt, jpg_quality=jpg_quality)
            out_path = os.path.join(output_dir, f"page_{i + 1}.{ext}")
            with open(out_path, "wb") as f:
                f.write(image_bytes)
            paths.append(out_path)
        return paths

    # -- 워터마크(인메모리 적용, 뷰어에 바로 반영됨) -------------------------
    def add_watermark(
        self,
        text: str,
        *,
        font_size: int = 40,
        opacity: float = 0.3,
        rotation: int = 45,
        color: tuple[float, float, float] = (0.5, 0.5, 0.5),
    ) -> None:
        _apply_watermark_to_doc(
            self.doc, text, font_size=font_size, opacity=opacity, rotation=rotation, color=color
        )

    # -- 페이지 번호 / 머리글·꼬리글 일괄 삽입 --------------------------------
    PAGE_NUMBER_POSITIONS = (
        "bottom-center", "bottom-left", "bottom-right",
        "top-center", "top-left", "top-right",
    )

    def add_page_numbers(
        self,
        *,
        position: str = "bottom-center",
        fmt: str = "{page} / {total}",
        start_at: int = 1,
        font_size: float = 10,
        color: tuple[float, float, float] = (0, 0, 0),
        margin: float = 24.0,
    ) -> None:
        """모든 페이지 하단/상단에 페이지 번호(또는 임의의 머리글/꼬리글 문구)를 넣는다.

        fmt 안의 "{page}"는 해당 페이지 번호(start_at 기준), "{total}"은 전체
        페이지 수로 치환된다 — 예: "{page} / {total}", "- {page} -".
        """
        if position not in self.PAGE_NUMBER_POSITIONS:
            raise PdfEngineError(f"알 수 없는 위치입니다: {position}")
        total = self.page_count
        for i in range(total):
            page = self.doc.load_page(i)
            page_no = start_at + i
            text = fmt.replace("{page}", str(page_no)).replace("{total}", str(total))
            if not text:
                continue
            text_width = fitz.get_text_length(text, fontname="helv", fontsize=font_size)
            rect = page.rect
            y = margin if position.startswith("top-") else rect.height - margin
            if position.endswith("-left"):
                x = margin
            elif position.endswith("-right"):
                x = rect.width - margin - text_width
            else:  # center
                x = (rect.width - text_width) / 2
            page.insert_text(fitz.Point(x, y), text, fontname="helv", fontsize=font_size, color=color)

    # -- PDF 용량 줄이기 -----------------------------------------------------
    def compress_images(
        self, *, quality: int = 70, max_dimension: int = 1600, min_bytes: int = 4096
    ) -> int:
        """문서 안의 이미지를 JPEG로 재압축(+필요시 축소)해서 파일 용량을 줄인다.
        아이콘/로고 같은 작은 이미지는 손실이 체감되는 데 비해 절감 효과가 적어
        min_bytes보다 작은 이미지는 건드리지 않는다. 반환값: 실제로 재압축한 이미지 수.

        주의: 이미지 자체를 손실 압축(JPEG)으로 다시 인코딩하는 것이라 되돌릴 수 없다
        (저장 전 상태이므로 저장하지 않고 다시 열면 원본으로 복구 가능). 이미 JPEG인
        사진 위주 PDF에서 용량 절감 효과가 크고, 벡터 도형/텍스트만 있는 PDF는 이미
        작아서 효과가 거의 없다.
        """
        changed = 0
        seen_xrefs: set[int] = set()
        for page_index in range(self.page_count):
            page = self.doc.load_page(page_index)
            for img in page.get_images(full=True):
                xref = img[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                try:
                    info = self.doc.extract_image(xref)
                    if not info or len(info.get("image", b"")) < min_bytes:
                        continue
                    pix = fitz.Pixmap(self.doc, xref)
                    if pix.alpha:
                        pix = fitz.Pixmap(pix, 0)  # 알파 채널 제거 (JPEG는 알파 미지원)
                    if pix.colorspace is None or pix.colorspace.n not in (1, 3):
                        pix = fitz.Pixmap(fitz.csRGB, pix)  # CMYK 등 -> RGB로 변환
                    scale = min(1.0, max_dimension / max(pix.width, pix.height))
                    if scale < 1.0:
                        pix = fitz.Pixmap(pix, int(pix.width * scale), int(pix.height * scale), None)
                    jpg_bytes = pix.tobytes("jpeg", jpg_quality=quality)
                    if len(jpg_bytes) >= len(info["image"]):
                        continue  # 재압축했는데 오히려 커지면 건너뜀
                    fd, tmp_path = tempfile.mkstemp(suffix=".jpg")
                    with os.fdopen(fd, "wb") as f:
                        f.write(jpg_bytes)
                    try:
                        page.replace_image(xref, filename=tmp_path)
                        changed += 1
                    finally:
                        os.remove(tmp_path)
                except Exception:  # noqa: BLE001 - 개별 이미지 실패는 건너뛰고 계속 진행
                    continue
        return changed

    # -- 주석/마크업 (Phase 2) ---------------------------------------------
    def add_highlight(self, page_index: int, rect: fitz.Rect, color: tuple[float, float, float] = (1, 0.92, 0.23)) -> None:
        page = self.doc.load_page(page_index)
        annot = page.add_highlight_annot(rect)
        annot.set_colors(stroke=color)
        annot.update()

    def add_note(self, page_index: int, point: fitz.Point, text: str) -> None:
        page = self.doc.load_page(page_index)
        annot = page.add_text_annot(point, text)
        annot.update()

    def add_stamp(self, page_index: int, rect: fitz.Rect, stamp_id: int) -> None:
        page = self.doc.load_page(page_index)
        annot = page.add_stamp_annot(rect, stamp=stamp_id)
        annot.update()

    def add_ink(
        self,
        page_index: int,
        strokes: Sequence[Sequence[tuple[float, float]]],
        *,
        color: tuple[float, float, float] = (0.08, 0.24, 0.78),
        width: float = 2.2,
    ) -> None:
        page = self.doc.load_page(page_index)
        annot = page.add_ink_annot(list(strokes))
        annot.set_colors(stroke=color)
        annot.set_border(width=width)
        annot.update()

    # -- 이미지 편집 (Phase 3) -----------------------------------------------
    def find_images_at_point(self, page_index: int, point: fitz.Point) -> list[dict]:
        """지정한 좌표를 포함하는 모든 이미지를, 면적이 작은(더 구체적인) 순서로
        정렬해 반환한다. 이미지 여러 장이 겹쳐 있을 때 그중 하나를 골라 선택하고
        싶을 때 쓴다 — 화면에는 보통 맨 위(면적이 가장 작은) 이미지만 눈에 띄지만,
        그 아래 깔린 이미지들도 이 목록에는 모두 나온다.
        각 항목: {"xref": int, "rect": fitz.Rect}."""
        page = self.doc.load_page(page_index)
        found: list[dict] = []
        for img in page.get_images(full=True):
            xref = img[0]
            for rect in page.get_image_rects(xref):
                if point in rect:
                    found.append({"xref": xref, "rect": rect})
        found.sort(key=lambda d: d["rect"].width * d["rect"].height)
        return found

    def find_image_at_point(self, page_index: int, point: fitz.Point) -> dict | None:
        """지정한 좌표를 포함하는 이미지 중 가장 작은(가장 구체적인) 것을 찾는다
        (find_images_at_point()의 첫 결과를 반환하는 얇은 래퍼).
        반환값: {"xref": int, "rect": fitz.Rect} 또는 못 찾으면 None.
        """
        found = self.find_images_at_point(page_index, point)
        return found[0] if found else None

    def insert_image(self, page_index: int, rect: fitz.Rect, image_path: str) -> None:
        """지정한 영역(rect)에 새 이미지를 삽입한다."""
        page = self.doc.load_page(page_index)
        try:
            page.insert_image(rect, filename=image_path)
        except Exception as exc:  # noqa: BLE001
            raise PdfEngineError(f"이미지를 삽입하지 못했습니다: {exc}") from exc

    def replace_image(self, page_index: int, xref: int, image_path: str) -> None:
        """xref로 지정된 기존 이미지를 새 이미지로 교체한다 (위치/크기는 그대로 유지).

        주의: PDF 구조상 같은 이미지 객체(xref)가 여러 페이지에서 함께 쓰이는
        경우(예: 반복되는 로고), 이 함수는 그 객체 자체를 바꾸는 것이므로 해당
        이미지를 사용하는 모든 페이지에 교체가 반영된다.

        **주의(발견한 함정)**: `page.replace_image(xref, filename=...)`(또는
        `stream=`)로 호출하면 이 PyMuPDF 버전에서 대상 이미지 객체가 손상되는
        문제를 실제로 겪었다 — 교체 직후 그 자리가 화면에 아예 안 보이게 되고,
        해당 xref로 이후 삭제/추출 등 어떤 작업을 해도 "xref not an image" 오류가
        났다(즉 화면에서 사라지는 것을 넘어 객체 자체가 깨짐). 대신 `pixmap=`
        인자로 넘기면 같은 동작이 문제없이 된다는 걸 확인해서 이 방식으로 구현함.
        """
        page = self.doc.load_page(page_index)
        try:
            pix = fitz.Pixmap(image_path)
            page.replace_image(xref, pixmap=pix)
        except Exception as exc:  # noqa: BLE001
            raise PdfEngineError(f"이미지를 교체하지 못했습니다: {exc}") from exc

    def delete_image(self, page_index: int, xref: int) -> None:
        """xref로 지정된 기존 이미지를 삭제한다(내부적으로 투명한 1x1 이미지로 대체).

        replace_image와 마찬가지로, 같은 이미지 객체를 여러 페이지가 공유하는
        경우 모든 페이지에서 함께 사라진다.
        """
        page = self.doc.load_page(page_index)
        try:
            page.delete_image(xref)
        except Exception as exc:  # noqa: BLE001
            raise PdfEngineError(f"이미지를 삭제하지 못했습니다: {exc}") from exc

    def resize_image(self, page_index: int, xref: int, new_rect: fitz.Rect) -> int:
        """기존 이미지를 새 위치·크기(new_rect)로 다시 그린다(크기 조절/이동 공용).
        반환값: 새로 생긴 이미지의 xref — 호출자가 이후 이 이미지를 다시 다루려면
        (예: 선택 상태 갱신) 반드시 이 새 xref를 써야 한다(아래 참고).

        PyMuPDF는 이미 배치된 이미지의 위치/크기(콘텐츠 스트림에 박힌 변환 행렬)를
        직접 바꾸는 API가 없어서, 원본 이미지 바이트를 추출해두고 기존 위치는
        delete_image()로 지운 뒤 새 위치에 insert_image()로 다시 그리는 방식으로
        구현했다. delete_image()가 그렇듯 같은 이미지 객체(xref)를 여러 페이지가
        공유하면 그 페이지들에서도 기존 위치의 이미지가 사라지지만, 새로 삽입되는
        이미지는 완전히 새 객체라 이후로는 다른 페이지의 사본과 서로 영향을 주지
        않는다(크기 조절 후 두 페이지가 뜻하지 않게 함께 바뀌는 것을 막기 위해
        의도한 동작).

        **주의(발견한 함정)**: delete_image()는 배치 자체(콘텐츠 스트림의 위치/크기)는
        지우지 않고 내용만 투명한 1x1로 바꾼다 — 그래서 새 사각형이 기존 위치와
        겹치면(흔한 경우: 크기를 조금씩 키우는 드래그) find_image_at_point()가 면적이
        더 작은 "유령" 이미지(기존 자리)를 새 이미지보다 먼저 찾아버릴 수 있다.
        insert_image()가 돌려주는 새 xref를 그대로 반환해서, 호출자가 다시 검색하지
        않고 바로 쓸 수 있게 한 것은 이 문제를 피하기 위함이다.
        """
        page = self.doc.load_page(page_index)
        try:
            info = self.doc.extract_image(xref)
            image_bytes = info["image"]
        except Exception as exc:  # noqa: BLE001
            raise PdfEngineError(f"이미지 정보를 읽지 못했습니다: {exc}") from exc
        try:
            page.delete_image(xref)
            new_xref = page.insert_image(new_rect, stream=image_bytes)
        except Exception as exc:  # noqa: BLE001
            raise PdfEngineError(f"이미지 크기를 바꾸지 못했습니다: {exc}") from exc
        return new_xref

    # -- 텍스트 직접 편집 (Phase 4, 오버레이 방식) -----------------------------
    def find_text_at_point(self, page_index: int, point: fitz.Point) -> dict | None:
        """지정한 좌표를 포함하는 텍스트 스팬 중 가장 작은(가장 구체적인) 것을 찾는다.

        Phase 3의 find_image_at_point()와 같은 패턴: get_text("dict")로 얻은 스팬들의
        bbox를 순회해서 클릭 좌표를 포함하는 것 중 면적이 가장 작은 것을 고른다.
        반환값: {"text", "bbox", "font", "size", "color", "flags"} 또는 못 찾으면 None.
        """
        page = self.doc.load_page(page_index)
        best: dict | None = None
        best_area: float | None = None
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:  # 0=텍스트 블록, 1=이미지 블록
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if not span["text"].strip():
                        continue
                    bbox = fitz.Rect(span["bbox"])
                    if point not in bbox:
                        continue
                    area = bbox.width * bbox.height
                    if best_area is None or area < best_area:
                        best = {
                            "text": span["text"],
                            "bbox": bbox,
                            "font": span["font"],
                            "size": span["size"],
                            "color": span["color"],
                            "flags": span["flags"],
                        }
                        best_area = area
        return best

    # -- 기본 모드 텍스트 드래그 선택(다른 프로그램으로 복사) -------------------
    # 글자(character) 단위로 선택 범위를 다룬다 — 처음 클릭/드래그할 때는 단어
    # 경계로 "스냅"해서 기존처럼 단어 단위로 선택되지만(word_span_at_char 참고),
    # 선택 뒤에 나타나는 손잡이(핸들)를 드래그하면 스냅 없이 글자 하나하나 단위로
    # 미세조정할 수 있다(모바일 브라우저의 텍스트 선택 손잡이와 같은 개념).
    def get_chars(self, page_index: int) -> list[dict]:
        """페이지의 글자를 읽기 순서로 반환한다. 각 글자는
        {"bbox": fitz.Rect, "c": 문자, "block_no": int, "line_no": int}.

        같은 제스처(마우스를 누르고 있는 동안) 안에서 반복 호출될 걸 감안해 페이지별로
        결과를 캐시한다 — `get_text("rawdict")`는 단어 단위 추출보다 비용이 커서,
        드래그 중 마우스가 움직일 때마다 매번 새로 추출하면 버벅일 수 있다. 문서가
        편집되면 캐시가 오래된 걸 가리킬 수 있으니, 호출하는 쪽(MainWindow)이 새
        드래그를 시작할 때마다 clear_chars_cache()로 비운다(편집은 드래그 도중에는
        일어날 수 없으므로 제스처 시작 시점에만 비우면 충분하다)."""
        cached = self._chars_cache.get(page_index)
        if cached is not None:
            return cached
        page = self.doc.load_page(page_index)
        raw = page.get_text("rawdict")
        chars: list[dict] = []
        for block_no, block in enumerate(raw.get("blocks", [])):
            if block.get("type") != 0:  # 텍스트 블록만(이미지 블록 제외)
                continue
            for line_no, line in enumerate(block.get("lines", [])):
                for span in line.get("spans", []):
                    for ch in span.get("chars", []):
                        chars.append(
                            {
                                "bbox": fitz.Rect(ch["bbox"]),
                                "c": ch["c"],
                                "block_no": block_no,
                                "line_no": line_no,
                            }
                        )
        self._chars_cache[page_index] = chars
        return chars

    def clear_chars_cache(self) -> None:
        self._chars_cache.clear()

    def nearest_char_index(
        self, page_index: int, point: fitz.Point, max_distance: float | None = None
    ) -> int | None:
        """클릭/드래그 좌표에 가장 가까운 글자의 인덱스(get_chars() 기준)를 찾는다.
        점이 글자 사각형 안이면 거리 0, 밖이면 가장 가까운 변까지의 거리로 판단한다.

        max_distance(포인트 단위)를 주면, 가장 가까운 글자까지의 거리가 그보다 멀 때
        None을 반환한다 — 빈 여백을 클릭해도 "가장 가까운" 글자가 항상 골라지는 걸
        막기 위함(기본값 None이면 항상 가장 가까운 글자를 반환)."""
        chars = self.get_chars(page_index)
        if not chars:
            return None
        best_i, best_d = None, None
        for i, ch in enumerate(chars):
            r = ch["bbox"]
            dx = max(r.x0 - point.x, 0, point.x - r.x1)
            dy = max(r.y0 - point.y, 0, point.y - r.y1)
            d = dx * dx + dy * dy
            if best_d is None or d < best_d:
                best_d, best_i = d, i
        if best_i is None:
            return None
        if max_distance is not None and best_d > max_distance * max_distance:
            return None
        return best_i

    def word_span_at_char(self, page_index: int, char_index: int) -> tuple[int, int]:
        """char_index가 속한 "단어"(공백이 아닌 글자가 같은 줄 안에서 연속으로
        이어진 구간)의 시작/끝 글자 인덱스를 양끝 포함으로 반환한다. 처음 클릭하거나
        드래그로 새 선택을 시작할 때, 클릭 지점을 단어 경계로 스냅하는 데 쓴다."""
        chars = self.get_chars(page_index)
        if not (0 <= char_index < len(chars)):
            return (char_index, char_index)
        if chars[char_index]["c"].isspace():
            return (char_index, char_index)
        key = (chars[char_index]["block_no"], chars[char_index]["line_no"])
        start = char_index
        while start > 0 and (chars[start - 1]["block_no"], chars[start - 1]["line_no"]) == key and not chars[
            start - 1
        ]["c"].isspace():
            start -= 1
        end = char_index
        while end < len(chars) - 1 and (chars[end + 1]["block_no"], chars[end + 1]["line_no"]) == key and not chars[
            end + 1
        ]["c"].isspace():
            end += 1
        return (start, end)

    def char_rect(self, page_index: int, char_index: int) -> fitz.Rect | None:
        """지정한 글자 인덱스의 사각형을 반환한다(선택 손잡이 위치 계산용)."""
        chars = self.get_chars(page_index)
        if 0 <= char_index < len(chars):
            return chars[char_index]["bbox"]
        return None

    def selection_text(self, page_index: int, index_a: int, index_b: int) -> str:
        """get_chars() 기준으로 index_a~index_b(순서 무관, 양끝 포함) 구간을 사람이
        읽는 형태의 문자열로 합친다 — 같은 줄(block_no, line_no가 같음) 안의 글자는
        그대로 이어붙이고(공백도 원문에 있는 그대로 포함됨), 줄이 바뀌면 개행으로
        이어붙인다."""
        chars = self.get_chars(page_index)
        lo, hi = min(index_a, index_b), max(index_a, index_b)
        lines: list[str] = []
        cur_key = None
        cur_chars: list[str] = []
        for ch in chars[lo : hi + 1]:
            key = (ch["block_no"], ch["line_no"])
            if key != cur_key:
                if cur_chars:
                    lines.append("".join(cur_chars))
                cur_key = key
                cur_chars = [ch["c"]]
            else:
                cur_chars.append(ch["c"])
        if cur_chars:
            lines.append("".join(cur_chars))
        return "\n".join(lines)

    def selection_line_rects(self, page_index: int, index_a: int, index_b: int) -> list[fitz.Rect]:
        """selection_text()와 같은 구간에 대해, 화면에 하이라이트로 그릴 줄 단위
        사각형 목록을 반환한다(줄마다 너비가 달라 사각형 하나로는 표현이 안 됨)."""
        chars = self.get_chars(page_index)
        lo, hi = min(index_a, index_b), max(index_a, index_b)
        rects: list[fitz.Rect] = []
        cur_key = None
        cur_rect: fitz.Rect | None = None
        for ch in chars[lo : hi + 1]:
            key = (ch["block_no"], ch["line_no"])
            char_rect = ch["bbox"]
            if key != cur_key:
                if cur_rect is not None:
                    rects.append(cur_rect)
                cur_key = key
                cur_rect = fitz.Rect(char_rect)
            else:
                cur_rect.include_rect(char_rect)
        if cur_rect is not None:
            rects.append(cur_rect)
        return rects

    def extract_image_bytes(self, xref: int) -> bytes:
        """xref로 지정된 이미지의 원본 바이트를 그대로 추출한다(클립보드 복사용)."""
        return self.doc.extract_image(xref)["image"]

    def sample_background_near(self, page_index: int, bbox: fitz.Rect) -> tuple[float, float, float]:
        """텍스트 상자 바로 위/아래 바깥쪽 픽셀 색을 평균 내 배경색 추정값을 제안한다
        (다이얼로그의 기본값으로만 쓰이고, 사용자가 직접 바꿀 수 있다).
        페이지 흰 배경이 대부분이지만 표 헤더처럼 색이 있는 영역도 있어 넣어둔 보조 기능.
        실패하면 흰색을 반환한다."""
        page = self.doc.load_page(page_index)
        page_rect = page.rect
        for probe in (
            fitz.Rect(bbox.x0, bbox.y0 - 4, bbox.x1, bbox.y0 - 1),
            fitz.Rect(bbox.x0, bbox.y1 + 1, bbox.x1, bbox.y1 + 4),
        ):
            probe.intersect(page_rect)
            if probe.is_empty or probe.width < 1 or probe.height < 1:
                continue
            try:
                pix = page.get_pixmap(clip=probe, matrix=fitz.Matrix(4, 4), alpha=False)
                samples = pix.samples
                n = pix.n
                count = len(samples) // n
                if count == 0:
                    continue
                r = sum(samples[i] for i in range(0, len(samples), n)) / count
                g = sum(samples[i + 1] for i in range(0, len(samples), n)) / count
                b = sum(samples[i + 2] for i in range(0, len(samples), n)) / count
                return (r / 255, g / 255, b / 255)
            except Exception:  # noqa: BLE001
                continue
        return (1.0, 1.0, 1.0)

    def _resolve_replacement_font(
        self, page_index: int, font_hint: str, flags: int, new_text: str
    ) -> tuple[str | None, str | None]:
        """새 텍스트를 그릴 폰트를 정한다. 반환값: (폰트파일경로 또는 None, 내장폰트이름 또는 None).

        한글/일본어/중국어가 섞인 텍스트는 PyMuPDF 내장 CJK 폰트를 우선 쓴다 — 원본
        임베디드 폰트는 대개 문서에 실제 쓰인 글자만 담은 서브셋이라 새 글자가
        원본에 없으면 깨질 수 있기 때문. 순수 서양 문자는 원본 임베디드 폰트
        추출을 시도하고, 실패하면 표준 14폰트 중 가장 비슷한 것으로 대체한다.
        """
        cjk_font = _guess_builtin_cjk_font(new_text)
        if cjk_font:
            return None, cjk_font

        page = self.doc.load_page(page_index)
        hint_key = _normalize_font_family(font_hint)
        if hint_key:
            try:
                for entry in page.get_fonts(full=True):
                    xref, _ext, _ftype, basefont, *_rest = entry
                    base_key = _normalize_font_family(basefont)
                    if not base_key:
                        continue
                    if hint_key == base_key or hint_key in base_key or base_key in hint_key:
                        _basename, real_ext, _subtype, content = self.doc.extract_font(xref)
                        if content:
                            fd, path = tempfile.mkstemp(suffix=f".{real_ext or 'ttf'}")
                            with os.fdopen(fd, "wb") as f:
                                f.write(content)
                            return path, "reused-embedded"
                        break
            except Exception:  # noqa: BLE001 - 폰트 추출 실패 시 표준 폰트로 대체
                pass

        return None, _guess_base14_font(font_hint, flags)

    def replace_text_span(
        self,
        page_index: int,
        bbox: fitz.Rect,
        new_text: str,
        *,
        font_hint: str = "",
        size: float = 11.0,
        color: tuple[float, float, float] = (0, 0, 0),
        flags: int = 0,
        bg_color: tuple[float, float, float] = (1, 1, 1),
    ) -> None:
        """기존 텍스트 영역을 배경색으로 지우고 그 자리에 새 텍스트를 그린다(오버레이 방식).

        편집자 관점 요구사항: 폰트 크기는 항상 원본 그대로 고정한다. 새 텍스트가 원본
        영역보다 길어지면 글자를 줄이는 대신 아래쪽으로 줄을 늘려(다음 줄로 흘러가듯)
        영역을 키운다 — 실제 문서 편집에서 "내용을 추가/삭제하되 글자 크기는 그대로"가
        자연스러운 기본 동작이기 때문. 몇 줄이 필요할지는 안 보이는 임시 페이지에 같은
        폰트/크기로 먼저 그려보고(사전 측정) 실제로 쓰인 높이만큼만 정확히 늘린다 —
        insert_textbox 자체는 "안 들어가면 아예 그리지 않는(all-or-nothing)" 방식이라
        실제 페이지에서 직접 여러 번 시도하면 되돌릴 수 없는 낭비적 재작업이 되기 때문.

        add_redact_annot + apply_redactions는 화면에 그냥 덮어씌우는 것이 아니라
        콘텐츠 스트림에서 실제로 텍스트를 지우는 것이므로, 다른 PDF 뷰어나 인쇄에서도
        동일하게 반영된다. images/graphics를 NONE으로 지정해 겹친 밑줄·표 테두리 같은
        벡터 그래픽은 건드리지 않고 텍스트만 지운다(설치된 PyMuPDF가 이 옵션을
        지원하지 않는 구버전이면 기본 동작으로 대체).

        한계: 세로로 늘어난 영역이 바로 아래에 있던 다른 내용과 겹칠 수 있다(오버레이
        방식 자체의 한계 — 문단 전체를 재배치하는 것은 아님).
        """
        page = self.doc.load_page(page_index)
        fontfile, fontname = self._resolve_replacement_font(page_index, font_hint, flags, new_text)
        # 임베디드 폰트를 재사용할 때 set_simple=1을 주면 WinAnsiEncoding 기반의 1바이트
        # 폰트로 등록된다 — 그냥 두면(기본 Type0/Identity-H) 공백이 일반 스페이스
        # (U+0020) 대신 줄바꿈 방지용 대체 문자로 삽입되는 경우가 있어(육안으로는 차이
        # 없지만 다른 뷰어의 텍스트 검색/복사에서 어긋날 수 있음) 재사용 경로에서만 켜준다.
        set_simple = 1 if fontfile else 0
        try:
            final_rect = bbox
            draw_mode = None  # None | "box"(줄바꿈 삽입) | "line"(강제 한 줄 삽입)

            if new_text.strip():
                line_height = size * 1.2
                sandbox_h = max(bbox.height, line_height) + line_height * 30  # 최대 30줄까지 허용
                scratch_doc = fitz.open()
                try:
                    scratch_page = scratch_doc.new_page(width=bbox.x1 + 50, height=sandbox_h + 50)
                    probe_rc = scratch_page.insert_textbox(
                        fitz.Rect(bbox.x0, bbox.y0, bbox.x1, bbox.y0 + sandbox_h),
                        new_text,
                        fontsize=size,
                        fontname=fontname,
                        fontfile=fontfile,
                        color=color,
                        align=0,
                        set_simple=set_simple,
                    )
                finally:
                    scratch_doc.close()

                if probe_rc >= 0:
                    used_height = sandbox_h - probe_rc
                    grown_height = max(used_height + 2, bbox.height)
                    final_rect = fitz.Rect(
                        bbox.x0, bbox.y0, bbox.x1, min(bbox.y0 + grown_height, page.rect.y1)
                    )
                    draw_mode = "box"
                else:
                    # 폭이 너무 좁아 아무리 줄을 늘려도 단어 하나조차 안 들어가는 극단적
                    # 경우 — 폰트 크기는 그대로 유지하고 한 줄로 강제 삽입한다(가로로
                    # 흘러넘칠 수 있지만, 최소한 글자 크기 고정 원칙은 지킨다).
                    draw_mode = "line"

            # 1) 배경 지우기: final_rect는 항상 원본 bbox를 포함하므로(y0 동일, 높이만
            #    커짐) 원본 텍스트가 남는 부분 없이 확실히 지워진다.
            page.add_redact_annot(final_rect, fill=bg_color)
            try:
                page.apply_redactions(
                    images=fitz.PDF_REDACT_IMAGE_NONE,
                    graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                )
            except TypeError:
                page.apply_redactions()

            # 2) 새 텍스트 삽입 (폰트 크기는 항상 고정)
            if draw_mode == "box":
                rc = page.insert_textbox(
                    final_rect,
                    new_text,
                    fontsize=size,
                    fontname=fontname,
                    fontfile=fontfile,
                    color=color,
                    align=0,
                    set_simple=set_simple,
                )
                if rc < 0:  # 페이지 경계에 걸려 사전 측정보다 공간이 부족했던 예외 상황
                    draw_mode = "line"
            if draw_mode == "line":
                baseline = fitz.Point(bbox.x0, bbox.y0 + size)
                page.insert_text(
                    baseline,
                    new_text,
                    fontsize=size,
                    fontname=fontname,
                    fontfile=fontfile,
                    color=color,
                    set_simple=set_simple,
                )
        except Exception as exc:  # noqa: BLE001
            raise PdfEngineError(f"텍스트를 수정하지 못했습니다: {exc}") from exc
        finally:
            if fontfile:
                try:
                    os.remove(fontfile)
                except OSError:
                    pass

    # -- 양식 필드 (Phase 2) -------------------------------------------------
    def list_form_fields(self) -> list[dict]:
        fields: list[dict] = []
        for pno in range(self.page_count):
            page = self.doc.load_page(pno)
            for w in page.widgets() or []:
                fields.append(
                    {
                        "page": pno,
                        "name": w.field_name,
                        "type": w.field_type_string,
                        "value": w.field_value,
                    }
                )
        return fields

    def set_form_field_value(self, page_index: int, field_name: str, value) -> bool:
        page = self.doc.load_page(page_index)
        for w in page.widgets() or []:
            if w.field_name == field_name:
                w.field_value = value
                w.update()
                return True
        return False

    # -- 목차 / 검색 / 주석 목록 / 영구 마스킹 --------------------------------
    def get_toc(self) -> list[tuple[int, str, int]]:
        """PDF에 내장된 목차(북마크)를 (레벨, 제목, 0-index 페이지) 튜플 리스트로
        반환한다. 목차가 없는 문서면 빈 리스트(북마크는 문서에 미리 내장돼 있어야
        하며, 이 앱에서 새로 만들 수는 없다 — 대부분의 PDF 생성 도구가 지원)."""
        return [(level, title, max(0, page - 1)) for level, title, page in self.doc.get_toc(simple=True)]

    def search_all(self, term: str) -> list[tuple[int, fitz.Rect]]:
        """문서 전체에서 term이 나오는 곳을 페이지 순서대로 찾아
        (페이지 인덱스, 위치 사각형) 목록으로 반환한다(대소문자 구분 없음 —
        PyMuPDF search_for 기본 동작)."""
        if not term:
            return []
        results: list[tuple[int, fitz.Rect]] = []
        for pno in range(self.page_count):
            page = self.doc.load_page(pno)
            for rect in page.search_for(term):
                results.append((pno, rect))
        return results

    _ANNOT_TYPE_NAMES = {8: "하이라이트", 0: "메모", 13: "스탬프", 15: "서명(잉크)", 12: "마스킹"}

    def list_annotations(self) -> list[dict]:
        """문서 전체의 주석(하이라이트/메모/스탬프/서명)을 페이지 순서대로 모아
        반환한다. 각 항목: {"page", "type", "rect", "preview", "xref"}.
        xref는 나중에 이 주석 하나를 다시 찾아 삭제할 때(delete_annotation) 쓴다
        — 같은 페이지에 종류/위치가 우연히 겹치는 주석이 있어도 xref는
        PDF 안에서 항상 고유하므로 안전하게 특정할 수 있다."""
        items: list[dict] = []
        for pno in range(self.page_count):
            page = self.doc.load_page(pno)
            for annot in page.annots() or []:
                type_num, type_name = annot.type[0], annot.type[1]
                preview = (annot.info.get("content") or "").strip()
                items.append(
                    {
                        "page": pno,
                        "type": self._ANNOT_TYPE_NAMES.get(type_num, type_name),
                        "rect": annot.rect,
                        "preview": preview,
                        "xref": annot.xref,
                    }
                )
        return items

    def delete_annotation(self, page_index: int, xref: int) -> None:
        """xref로 지정된 주석(하이라이트/메모/스탬프/서명 등) 하나를 삭제한다.
        list_annotations()가 돌려준 xref를 그대로 넘겨 쓴다."""
        page = self.doc.load_page(page_index)
        target = None
        for annot in page.annots() or []:
            if annot.xref == xref:
                target = annot
                break
        if target is None:
            raise PdfEngineError("삭제할 주석을 찾지 못했습니다(이미 삭제되었을 수 있습니다).")
        try:
            page.delete_annot(target)
        except Exception as exc:  # noqa: BLE001
            raise PdfEngineError(f"주석을 삭제하지 못했습니다: {exc}") from exc

    def redact_area(self, page_index: int, rect: fitz.Rect, *, fill: tuple[float, float, float] = (0, 0, 0)) -> None:
        """지정 영역의 내용을 영구적으로 지우고(텍스트/이미지 등 실제 콘텐츠 제거)
        그 자리를 fill 색으로 채운다. 하이라이트처럼 겉모습만 덮는 주석과 달리
        apply_redactions() 이후에는 원본 내용이 PDF 구조 자체에서 사라져 추출·검색도
        안 된다 — 이 함수 자체를 되돌릴 방법은 없고, 앱의 실행 취소(문서 스냅샷
        복원)로만 되돌릴 수 있다."""
        page = self.doc.load_page(page_index)
        page.add_redact_annot(rect, fill=fill)
        page.apply_redactions()

    # -- 저장 -------------------------------------------------------------
    def save(self, output_path: str | None = None) -> str:
        """현재 편집 상태를 저장한다.

        PyMuPDF는 '열려 있는 것과 동일한 경로'로의 비-증분(non-incremental) 저장을
        허용하지 않는다 (특히 Windows에서는 파일이 잠겨 있어 그대로 덮어쓰기가 실패한다).
        그래서 증분 저장이 불가능한 경우(페이지 삭제/재정렬 등) 임시 파일에 먼저 저장한 뒤
        원본 파일을 교체하고 문서를 다시 여는 방식으로 안전하게 '덮어쓰기'를 구현한다.
        """
        target = output_path or self.path
        if target == self.path:
            if self.doc.can_save_incrementally():
                self.doc.saveIncr()
            else:
                fd, tmp_path = tempfile.mkstemp(
                    suffix=".pdf", dir=os.path.dirname(os.path.abspath(target)) or None
                )
                os.close(fd)
                try:
                    self.doc.save(tmp_path, garbage=4, deflate=True)
                    self.doc.close()
                    shutil.move(tmp_path, target)
                finally:
                    self.doc = fitz.open(target)
        else:
            self.doc.save(target, garbage=4, deflate=True)
        self.path = target
        return target

    def save_encrypted(
        self,
        output_path: str,
        user_password: str,
        owner_password: str | None = None,
        *,
        allow_printing: bool = True,
        allow_copy: bool = True,
    ) -> str:
        perm = fitz.PDF_PERM_ACCESSIBILITY | fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ANNOTATE
        if allow_printing:
            perm |= fitz.PDF_PERM_PRINT
        if allow_copy:
            perm |= fitz.PDF_PERM_COPY
        self.doc.save(
            output_path,
            encryption=fitz.PDF_ENCRYPT_AES_256,
            user_pw=user_password,
            owner_pw=owner_password or user_password,
            permissions=perm,
            garbage=4,
            deflate=True,
        )
        return output_path

    def export_copy(self, output_path: str) -> str:
        """self.path/self._needs_password 등 내부 상태를 바꾸지 않고 현재 편집 상태를
        별도 파일로 내보낸다 (분할처럼 '현재 메모리 상태'가 필요한 후속 작업용)."""
        self.doc.save(output_path, garbage=4, deflate=True)
        return output_path

    def save_decrypted(self, output_path: str) -> str:
        if self._needs_password:
            raise PdfEngineError("먼저 비밀번호를 인증해야 합니다.")
        self.doc.save(output_path, garbage=4, deflate=True, encryption=fitz.PDF_ENCRYPT_NONE)
        return output_path


# ------------------------------------------------------------------------
# 모듈 레벨 유틸리티 함수 (병합/분할/워터마크/암호화)
# ------------------------------------------------------------------------

def compute_print_scale_factor(
    scale_mode: str,
    scale_percent: float,
    content_w: float,
    content_h: float,
    target_w: float,
    target_h: float,
) -> float:
    """"크기 조정" 모드 하나를 실제 배율(1.0 = 100%)로 계산한다. content_w/h와
    target_w/h는 같은 단위(포인트든 픽셀이든 무관)이기만 하면 된다 — 인쇄 실행
    (ui.main_window.MainWindow._print_single)과 인쇄 미리보기
    (ui.dialogs.PrintDialog._refresh_preview)가 서로 다른 곳에서 각자 계산하면
    둘이 어긋날 위험이 있어서, 이 계산 하나를 core에 두고 양쪽에서 그대로
    가져다 쓴다(README의 _effective_landscape 공유 로직과 같은 이유)."""
    if content_w <= 0 or content_h <= 0:
        return 1.0
    if scale_mode == "fit":
        return min(target_w / content_w, target_h / content_h)
    if scale_mode == "shrink":
        return min(1.0, target_w / content_w, target_h / content_h)
    if scale_mode == "custom":
        return max(0.01, scale_percent / 100.0)
    return 1.0  # "actual"


def collapse_wrapped_lines(text: str) -> str:
    """selection_text()가 반환한 문자열에서, 화면 너비 때문에 생긴 줄바꿈만
    공백으로 바꿔 한 줄(문단)로 이어붙인다. 선택 구간 여러 개(Ctrl+드래그로 추가)를
    구분하는 빈 줄("\\n\\n")은 의도된 경계이므로 그대로 두고, 한 구간 안에서
    줄이 바뀐 곳("\\n" 하나)만 공백으로 바꾼다 — PDF는 문장 중간이라도 화면 폭에
    맞춰 줄을 바꾸므로, 복사하거나 번역기에 넘길 때는 이 줄바꿈이 실제 문장
    구분이 아니라 순전히 레이아웃 때문이라는 걸 무시하고 이어 읽는 게 자연스럽다."""
    paragraphs = text.split("\n\n")
    return "\n\n".join(
        " ".join(line.strip() for line in p.split("\n") if line.strip()) for p in paragraphs
    )


def merge_pdfs(paths: Sequence[str], output_path: str) -> str:
    if len(paths) < 2:
        raise PdfEngineError("병합하려면 2개 이상의 PDF가 필요합니다.")
    result = fitz.open()
    try:
        for p in paths:
            with fitz.open(p) as src:
                if src.needs_pass:
                    raise PdfEngineError(f"'{os.path.basename(p)}' 파일은 암호로 보호되어 있어 병합할 수 없습니다.")
                result.insert_pdf(src)
        result.save(output_path, garbage=4, deflate=True)
    finally:
        result.close()
    return output_path


def split_pdf(path: str, ranges: Sequence[tuple[int, int]], output_dir: str, base_name: str | None = None) -> list[str]:
    """ranges: [(start,end), ...] 0-based, end는 포함(inclusive)."""
    os.makedirs(output_dir, exist_ok=True)
    base_name = base_name or os.path.splitext(os.path.basename(path))[0]
    outputs: list[str] = []
    with fitz.open(path) as src:
        if src.needs_pass:
            raise PdfEngineError("암호로 보호된 PDF는 먼저 암호를 해제한 뒤 분할할 수 있습니다.")
        for i, (start, end) in enumerate(ranges, start=1):
            if not (0 <= start <= end < src.page_count):
                raise PdfEngineError(f"잘못된 페이지 범위입니다: {start + 1}-{end + 1}")
            out = fitz.open()
            out.insert_pdf(src, from_page=start, to_page=end)
            out_path = os.path.join(output_dir, f"{base_name}_part{i}_p{start + 1}-{end + 1}.pdf")
            out.save(out_path, garbage=4, deflate=True)
            out.close()
            outputs.append(out_path)
    return outputs


def images_to_pdf(image_paths: Sequence[str], output_path: str) -> str:
    """이미지 파일 여러 장을 순서대로 한 쪽씩 담은 새 PDF를 만든다. 각 페이지
    크기는 해당 이미지 크기(72dpi 기준 포인트 환산)에 맞춘다."""
    if not image_paths:
        raise PdfEngineError("PDF로 만들 이미지를 선택해주세요.")
    result = fitz.open()
    try:
        for path in image_paths:
            try:
                pix = fitz.Pixmap(path)
            except Exception as exc:  # noqa: BLE001
                raise PdfEngineError(f"'{os.path.basename(path)}' 파일을 이미지로 읽지 못했습니다: {exc}") from exc
            if pix.alpha:
                pix = fitz.Pixmap(pix, 0)  # JPEG 등 알파 없는 포맷으로 저장할 수 있게 정리
            page = result.new_page(width=pix.width, height=pix.height)
            page.insert_image(page.rect, pixmap=pix)
        result.save(output_path, garbage=4, deflate=True)
    finally:
        result.close()
    return output_path


def ocr_pdf(path: str, output_path: str, *, language: str = "kor+eng", dpi: int = 300) -> str:
    """스캔한 이미지처럼 실제 텍스트가 없는 PDF에, OCR로 인식한 글자를 보이지 않는
    텍스트 레이어로 심어 검색·복사가 되는 새 PDF를 만든다.

    각 페이지를 이미지로 렌더링한 뒤 PyMuPDF의 `Pixmap.pdfocr_tobytes()`(Tesseract-OCR
    엔진을 내부적으로 호출)로 "이미지 + 인식된 텍스트" 1쪽짜리 PDF를 만들고, 그걸
    모두 이어 붙인다. 페이지 수가 많으면 시간이 걸릴 수 있다(페이지마다 이미지
    렌더링 + OCR 인식을 새로 하므로).

    **필수 조건**: 이 기능은 시스템에 Tesseract-OCR 엔진이 설치돼 있어야 동작한다
    (PyMuPDF 자체에는 OCR 엔진이 포함돼 있지 않고, 설치된 Tesseract를 호출만 한다).
    설치돼 있지 않으면 PyMuPDF가 RuntimeError를 내는데, 이를 사용자가 무엇을 해야
    하는지 알 수 있는 메시지로 바꿔서 PdfEngineError로 다시 낸다."""
    with fitz.open(path) as doc:
        if doc.needs_pass:
            raise PdfEngineError("암호로 보호된 PDF는 먼저 암호를 해제한 뒤 OCR을 실행할 수 있습니다.")
        result = fitz.open()
        try:
            for page in doc:
                pix = page.get_pixmap(dpi=dpi)
                try:
                    page_pdf_bytes = pix.pdfocr_tobytes(language=language)
                except Exception as exc:  # noqa: BLE001
                    raise PdfEngineError(
                        "OCR 엔진(Tesseract)을 찾을 수 없습니다. "
                        "https://github.com/UB-Mannheim/tesseract/wiki 에서 Tesseract-OCR을 "
                        "설치한 뒤 다시 시도해주세요.\n"
                        f"(원본 오류: {exc})"
                    ) from exc
                with fitz.open("pdf", page_pdf_bytes) as ocr_page_doc:
                    result.insert_pdf(ocr_page_doc)
            result.save(output_path, garbage=4, deflate=True)
        finally:
            result.close()
    return output_path


def compare_pdfs(path_a: str, path_b: str) -> dict:
    """두 PDF를 페이지별 텍스트 기준으로 비교한다(이미지/레이아웃이 아니라 글자
    내용만 비교 — 그림만 바뀌고 글자가 같으면 "동일"로 나온다).

    반환값: {"page_count_a", "page_count_b", "pages": [{"page": 0-index,
    "same": bool, "diff": [unified diff 줄 목록]}, ...]}. 페이지 수가 다르면
    더 짧은 쪽에 없는 페이지는 "그 문서에는 없음"으로 표시하고 다름 처리한다."""
    with fitz.open(path_a) as doc_a, fitz.open(path_b) as doc_b:
        if doc_a.needs_pass or doc_b.needs_pass:
            raise PdfEngineError("암호로 보호된 PDF는 먼저 암호를 해제한 뒤 비교할 수 있습니다.")
        count_a, count_b = doc_a.page_count, doc_b.page_count
        pages = []
        for i in range(max(count_a, count_b)):
            if i >= count_a:
                pages.append({"page": i, "same": False, "diff": [f"(A 문서에는 {i + 1}쪽이 없습니다.)"]})
                continue
            if i >= count_b:
                pages.append({"page": i, "same": False, "diff": [f"(B 문서에는 {i + 1}쪽이 없습니다.)"]})
                continue
            text_a = doc_a.load_page(i).get_text()
            text_b = doc_b.load_page(i).get_text()
            if text_a == text_b:
                pages.append({"page": i, "same": True, "diff": []})
                continue
            diff = list(
                difflib.unified_diff(
                    text_a.splitlines(),
                    text_b.splitlines(),
                    fromfile=f"A {i + 1}쪽",
                    tofile=f"B {i + 1}쪽",
                    lineterm="",
                )
            )
            pages.append({"page": i, "same": False, "diff": diff})
    return {"page_count_a": count_a, "page_count_b": count_b, "pages": pages}


def _apply_watermark_to_doc(
    doc: "fitz.Document",
    text: str,
    *,
    font_size: int = 40,
    opacity: float = 0.3,
    rotation: int = 45,
    color: tuple[float, float, float] = (0.5, 0.5, 0.5),
) -> None:
    for page in doc:
        rect = page.rect
        center = fitz.Point(rect.width / 2, rect.height / 2)
        morph = (center, fitz.Matrix(1, 1).prerotate(rotation))
        page.insert_text(
            center,
            text,
            fontsize=font_size,
            fontname="helv",
            color=color,
            fill_opacity=opacity,
            morph=morph,
            overlay=True,
            render_mode=0,
        )


def add_watermark(
    path: str,
    output_path: str,
    text: str,
    *,
    font_size: int = 40,
    opacity: float = 0.3,
    rotation: int = 45,
    color: tuple[float, float, float] = (0.5, 0.5, 0.5),
) -> str:
    with fitz.open(path) as doc:
        if doc.needs_pass:
            raise PdfEngineError("암호로 보호된 PDF는 먼저 암호를 해제한 뒤 워터마크를 추가할 수 있습니다.")
        _apply_watermark_to_doc(
            doc, text, font_size=font_size, opacity=opacity, rotation=rotation, color=color
        )
        doc.save(output_path, garbage=4, deflate=True)
    return output_path


def encrypt_pdf(
    path: str,
    output_path: str,
    user_password: str,
    owner_password: str | None = None,
    *,
    allow_printing: bool = True,
    allow_copy: bool = True,
) -> str:
    with fitz.open(path) as doc:
        if doc.needs_pass:
            raise PdfEngineError("이미 암호로 보호된 PDF입니다. 먼저 암호를 해제해주세요.")
        perm = fitz.PDF_PERM_ACCESSIBILITY
        if allow_printing:
            perm |= fitz.PDF_PERM_PRINT
        if allow_copy:
            perm |= fitz.PDF_PERM_COPY
        perm |= fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ANNOTATE

        doc.save(
            output_path,
            encryption=fitz.PDF_ENCRYPT_AES_256,
            user_pw=user_password,
            owner_pw=owner_password or user_password,
            permissions=perm,
            garbage=4,
            deflate=True,
        )
    return output_path


def decrypt_pdf(path: str, output_path: str, password: str) -> str:
    with fitz.open(path) as doc:
        if doc.needs_pass:
            if not doc.authenticate(password):
                raise PdfEngineError("비밀번호가 올바르지 않습니다.")
        doc.save(output_path, garbage=4, deflate=True, encryption=fitz.PDF_ENCRYPT_NONE)
    return output_path


def booklet_page_order(indices: Sequence[int]) -> list[int | None]:
    """소책자(중철 제본) 인쇄 순서로 페이지를 재배열한다.

    예: 8쪽짜리 문서라면 인쇄 순서는 (8,1) (2,7) (6,3) (4,5) — 이 쌍들을 각 장의
    앞/뒤에 2쪽씩 찍고 반으로 접어 겹치면 1,2,3...8 순서로 넘어가는 책자가 된다.
    페이지 수가 4의 배수가 아니면 뒤에 빈 칸(None)을 채운다.
    인쇄(main_window)와 인쇄 미리보기(dialogs) 양쪽에서 공유해서 쓴다.
    """
    n = len(indices)
    padded_len = ((n + 3) // 4) * 4
    pages: list[int | None] = list(indices) + [None] * (padded_len - n)
    order: list[int | None] = []
    i, j = 0, padded_len - 1
    while i < j:
        order.append(pages[j])
        order.append(pages[i])
        order.append(pages[i + 1])
        order.append(pages[j - 1])
        i += 2
        j -= 2
    return order


# ------------------------------------------------------------------------
# Phase 2.5: PDF -> Word/PowerPoint 변환
# ------------------------------------------------------------------------

def _flatten_soft_line_breaks(docx_path: str) -> None:
    """pdf2docx가 자동 줄바꿈마다 넣는 <w:br/>(강제 줄바꿈)을 공백으로 치환한다.

    PDF 안에서는 한 문단이 줄 폭에 맞춰 자동으로 줄이 바뀌는 것뿐인데,
    pdf2docx는 이를 각 줄 끝마다 강제 줄바꿈(Word에서 Shift+Enter에 해당)으로
    변환한다. 그 결과 Word에서 문단을 수정하면 줄바꿈이 엉뚱한 위치에 남아
    자연스럽게 다시 흐르지 않는다. 이를 방지하기 위해 변환 직후 결과 파일을
    열어 모든 강제 줄바꿈을 공백 한 칸으로 바꾼다 — 실제로 별도 문단으로
    나뉘어야 하는 곳(<w:p> 경계)은 pdf2docx가 이미 올바르게 구분해 두므로
    영향을 받지 않는다.
    """
    from docx import Document
    from docx.oxml.ns import qn

    doc = Document(docx_path)

    def iter_all_paragraphs(container):
        yield from container.paragraphs
        for table in getattr(container, "tables", []):
            for row in table.rows:
                for cell in row.cells:
                    yield from iter_all_paragraphs(cell)

    for p in iter_all_paragraphs(doc):
        for run in p.runs:
            for br in run._element.findall(qn("w:br")):  # noqa: SLF001
                t = run._element.makeelement(qn("w:t"), {qn("xml:space"): "preserve"})
                t.text = " "
                br.addprevious(t)
                br.getparent().remove(br)

    doc.save(docx_path)


def convert_to_docx(path: str, output_path: str) -> str:
    """PDF를 Word(.docx) 문서로 변환한다.

    텍스트/문단/표/이미지 레이아웃을 최대한 원본과 비슷하게 재구성해서
    편집 가능한 문서를 만든다 (pdf2docx 라이브러리 사용). 스캔본처럼
    텍스트 레이어가 없는 PDF는 정확도가 떨어질 수 있다 — 그런 경우
    이미지로만 채워진 문서가 나올 수 있다.

    변환 직후 자동 줄바꿈으로 생긴 강제 줄바꿈(<w:br/>)을 공백으로
    정리해서, 한 문단이 여러 줄로 감싸져 있어도 Word에서 하나의
    이어지는 문단으로 자연스럽게 편집되도록 후처리한다.
    """
    try:
        from pdf2docx import Converter
    except ImportError as exc:  # noqa: BLE001
        raise PdfEngineError(
            "Word 변환에 필요한 'pdf2docx' 패키지가 설치되어 있지 않습니다. "
            "'pip install pdf2docx'로 설치한 뒤 다시 시도해주세요."
        ) from exc

    with fitz.open(path) as check_doc:
        if check_doc.needs_pass:
            raise PdfEngineError("암호로 보호된 PDF는 먼저 암호를 해제한 뒤 변환할 수 있습니다.")
        if check_doc.page_count == 0:
            raise PdfEngineError("변환할 페이지가 없습니다.")

    cv = Converter(path)
    try:
        cv.convert(output_path)
    except Exception as exc:  # noqa: BLE001
        raise PdfEngineError(f"Word 변환 중 오류가 발생했습니다: {exc}") from exc
    finally:
        cv.close()

    try:
        _flatten_soft_line_breaks(output_path)
    except Exception:  # noqa: BLE001
        # 후처리가 실패해도 변환 자체는 이미 성공했으므로, 원본 결과물을
        # 그대로 유지한 채 조용히 넘어간다 (문서가 아예 안 만들어지는
        # 것보다는 줄바꿈이 남아있는 상태로라도 제공하는 편이 낫다).
        pass

    return output_path


_PPTX_FONT_MAP = {
    "helvetica": "Arial",
    "arial": "Arial",
    "times": "Times New Roman",
    "times new roman": "Times New Roman",
    "timesnewroman": "Times New Roman",
    "courier": "Consolas",
    "courier new": "Consolas",
    "calibri": "Calibri",
}


def _pptx_clean_font_name(raw_name: str) -> str:
    """PDF에 박힌 폰트 이름(예: 'ABCDEF+Calibri-Bold', 'Helvetica,Bold')에서
    PowerPoint가 실제로 찾을 수 있을 만한 일반적인 글꼴 이름만 추출한다.
    굵게/기울임은 run.font.bold/italic으로 별도 처리하므로 이름에서는 뗀다."""
    if not raw_name:
        return "맑은 고딕"
    name = raw_name
    if "+" in name:  # 서브셋 프리픽스 (예: ABCDEF+Calibri)
        name = name.split("+", 1)[1]
    for sep in (",", "-"):
        if sep in name:
            base, _, suffix = name.partition(sep)
            if suffix.strip().lower() in ("bold", "italic", "bolditalic", "boldoblique", "oblique", "regular"):
                name = base
    cleaned = name.strip()
    return _PPTX_FONT_MAP.get(cleaned.lower(), cleaned) or "맑은 고딕"


def convert_to_pptx(path: str, output_path: str) -> str:
    """PDF를 '편집 가능한' PowerPoint로 변환한다.

    페이지를 통째로 이미지 한 장으로 박아 넣는 대신, 텍스트는 실제 텍스트
    상자(글꼴/크기/굵게·기울임/색상 포함)로, 이미지는 그림 개체로 각각 원래
    위치에 옮겨서 슬라이드 안에서 텍스트를 그대로 다시 편집할 수 있게 만든다.

    다만 표 테두리·밑줄·도형처럼 순수 벡터 그래픽 요소는 옮기지 않는다 —
    이런 요소가 많은 페이지는 (내용은 다 있지만) 테두리 없이 보일 수 있다.
    텍스트 레이어가 없는 스캔본 페이지는 페이지 전체가 이미지 한 장으로만
    들어간다(원본 그대로 보이지만 텍스트 편집은 안 됨).
    """
    try:
        from pptx import Presentation
        from pptx.util import Emu, Pt
        from pptx.dml.color import RGBColor
        from pptx.enum.text import MSO_ANCHOR
    except ImportError as exc:  # noqa: BLE001
        raise PdfEngineError(
            "PowerPoint 변환에 필요한 'python-pptx' 패키지가 설치되어 있지 않습니다. "
            "'pip install python-pptx'로 설치한 뒤 다시 시도해주세요."
        ) from exc

    EMU_PER_POINT = 914400 / 72  # PDF 포인트(1/72인치) -> EMU(1인치 = 914400 EMU)

    def emu(value_pt: float) -> "Emu":
        return Emu(round(value_pt * EMU_PER_POINT))

    with fitz.open(path) as doc:
        if doc.needs_pass:
            raise PdfEngineError("암호로 보호된 PDF는 먼저 암호를 해제한 뒤 변환할 수 있습니다.")
        if doc.page_count == 0:
            raise PdfEngineError("변환할 페이지가 없습니다.")

        prs = Presentation()
        first_rect = doc.load_page(0).rect
        prs.slide_width = emu(first_rect.width)
        prs.slide_height = emu(first_rect.height)
        blank_layout = prs.slide_layouts[6]  # 빈 레이아웃 (제목/본문 틀 없음)

        tmp_dir = tempfile.mkdtemp(prefix="pdf2pptx_")
        try:
            for pno in range(doc.page_count):
                page = doc.load_page(pno)
                slide = prs.slides.add_slide(blank_layout)
                text_dict = page.get_text("dict")
                img_counter = 0

                for block in text_dict.get("blocks", []):
                    x0, y0, x1, y1 = block.get("bbox", (0, 0, 0, 0))
                    if x1 <= x0 or y1 <= y0:
                        continue
                    left, top = emu(x0), emu(y0)
                    width, height = emu(x1 - x0), emu(y1 - y0)

                    if block.get("type") == 1:  # 이미지 블록
                        img_bytes = block.get("image")
                        if not img_bytes:
                            continue
                        ext = (block.get("ext") or "png").lower()
                        img_counter += 1
                        img_path = os.path.join(tmp_dir, f"p{pno}_{img_counter}.{ext}")
                        try:
                            with open(img_path, "wb") as f:
                                f.write(img_bytes)
                            slide.shapes.add_picture(img_path, left, top, width=width, height=height)
                        except Exception:  # noqa: BLE001
                            continue  # 컬러스페이스가 특이한 이미지 등은 건너뛰고 계속 진행
                        continue

                    # 텍스트 블록 -> 편집 가능한 텍스트 상자
                    lines = block.get("lines", [])
                    if not lines:
                        continue
                    txbox = slide.shapes.add_textbox(left, top, width, height)
                    tf = txbox.text_frame
                    tf.word_wrap = True
                    tf.margin_left = tf.margin_right = 0
                    tf.margin_top = tf.margin_bottom = 0
                    try:
                        tf.vertical_anchor = MSO_ANCHOR.TOP
                    except Exception:  # noqa: BLE001
                        pass

                    first_para = True
                    wrote_any_run = False
                    for line in lines:
                        spans = line.get("spans", [])
                        if not spans:
                            continue
                        para = tf.paragraphs[0] if first_para else tf.add_paragraph()
                        first_para = False
                        for span in spans:
                            # PyMuPDF가 단어 사이 공백을 U+00A0(줄바꿈 없는 공백)로 주는
                            # 경우가 있어, 나중에 파워포인트에서 찾기/바꾸기가 잘 되도록
                            # 일반 공백으로 바꿔둔다 (화면에 보이는 모양은 동일).
                            text = span.get("text", "").replace("\xa0", " ")
                            if not text:
                                continue
                            run = para.add_run()
                            run.text = text
                            wrote_any_run = True
                            size_pt = span.get("size", 12) or 12
                            run.font.size = Pt(max(1, round(size_pt)))
                            flags = span.get("flags", 0)
                            run.font.bold = bool(flags & 16)
                            run.font.italic = bool(flags & 2)
                            run.font.name = _pptx_clean_font_name(span.get("font", ""))
                            color_int = span.get("color", 0) or 0
                            try:
                                run.font.color.rgb = RGBColor(
                                    (color_int >> 16) & 255, (color_int >> 8) & 255, color_int & 255
                                )
                            except Exception:  # noqa: BLE001
                                pass
                    if not wrote_any_run:
                        # 빈 텍스트 상자는 남겨두지 않는다.
                        sp = txbox._element
                        sp.getparent().remove(sp)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    prs.save(output_path)
    return output_path
