"""
ui/icons.py
-----------
리본 버튼용 아이콘 모음.

외부 이미지 파일을 두지 않고, 각 아이콘을 24x24 SVG 문자열로 코드에 직접 정의해서
메모리에서 렌더링한다(QSvgRenderer -> QPixmap -> QIcon). 이렇게 하면:
  - exe로 패키징할 때 별도 리소스 파일 경로/누락 문제가 없다.
  - 아이콘을 추가/수정할 때 이 파일 하나만 건드리면 된다.
  - 외부에서 내려받은 이미지가 아니라 라이선스 문제가 없다.

디자인 원칙: 단색 선(stroke) 아이콘, 24x24 뷰박스. 리본 배경(연한 회색) 위에서
잘 보이도록 짙은 회색을 기본색으로 쓰고, 시각적으로 강조하고 싶은 부분(삭제 X
표시, 변환 대상 글자 등)에만 리본 강조색(#d0271d)을 부분적으로 쓴다.
"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_STROKE = "#4a4a4a"
_ACCENT = "#d0271d"


def _svg(inner: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{_STROKE}" stroke-width="1.7" '
        'stroke-linecap="round" stroke-linejoin="round">' + inner + "</svg>"
    )


# 이름 -> SVG 전체 문자열. 각 아이콘은 24x24 기준으로 그려져 있다.
_ICONS: dict[str, str] = {
    "open": _svg(
        '<path d="M3 8a1 1 0 0 1 1-1h4.5l1.8 2H20a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>'
    ),
    "undo": _svg('<path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>'),
    "redo": _svg('<path d="M15 14l5-5-5-5"/><path d="M20 9H9.5a5.5 5.5 0 0 0 0 11H13"/>'),
    "save": _svg(
        '<path d="M4 4h12l4 4v12H4z"/>'
        '<path d="M8 4v5h7V4"/>'
        '<rect x="8" y="14" width="8" height="6"/>'
    ),
    "save_as": _svg(
        '<path d="M4 4h9l4 4v12H4z"/>'
        '<path d="M7 4v4h6V4"/>'
        '<rect x="7" y="13" width="6" height="7"/>'
        f'<path d="M18 4v6M15 7h6" stroke="{_ACCENT}"/>'
    ),
    "print": _svg(
        '<path d="M6 9V3h11v6"/>'
        '<rect x="3.5" y="9" width="17" height="7" rx="1"/>'
        '<rect x="6" y="14" width="11" height="7"/>'
    ),
    "merge": _svg(
        '<path d="M4 3h6v9H4z"/>'
        '<path d="M13 3h7v9h-7z"/>'
        '<path d="M12 15v6"/>'
        '<path d="M9 18l3 3 3-3"/>'
    ),
    "split": _svg(
        '<circle cx="5.5" cy="5.5" r="1.8"/>'
        '<circle cx="5.5" cy="18.5" r="1.8"/>'
        '<path d="M7.5 7l12.5 10"/>'
        '<path d="M7.5 17L20 7"/>'
    ),
    "rotate_left": _svg('<path d="M4 12a8 8 0 1 1 2.3 5.6"/><path d="M4 7.5V12h4.5"/>'),
    "rotate_right": _svg('<path d="M20 12a8 8 0 1 0-2.3 5.6"/><path d="M20 7.5V12h-4.5"/>'),
    "page_delete": _svg(
        '<path d="M6 3h8l4 4v14H6z"/>'
        '<path d="M14 3v4h4"/>'
        f'<path d="M9.5 12.5l4 4M13.5 12.5l-4 4" stroke="{_ACCENT}"/>'
    ),
    "page_insert": _svg(
        '<path d="M6 3h8l4 4v14H6z"/>'
        '<path d="M14 3v4h4"/>'
        '<path d="M9.3 14.5h4.4M11.5 12.3v4.4"/>'
    ),
    "watermark": _svg('<path d="M12 3s6 7.2 6 11.2a6 6 0 1 1-12 0C6 10.2 12 3 12 3z"/>'),
    "image_insert": _svg(
        '<rect x="3" y="4.5" width="14" height="12" rx="1"/>'
        '<circle cx="7.3" cy="9" r="1.4"/>'
        '<path d="M3 14.5l4-3.3 3.5 2.6 2.5-2 4 3.2"/>'
        f'<path d="M19 3v6M16 6h6" stroke="{_ACCENT}"/>'
    ),
    "image_replace": _svg(
        '<rect x="3" y="4.5" width="14" height="12" rx="1"/>'
        '<circle cx="7.3" cy="9" r="1.4"/>'
        '<path d="M3 14.5l4-3.3 3.5 2.6 2.5-2 4 3.2"/>'
        f'<path d="M18 4a3 3 0 1 1-2.8 4M18 4v2.4h-2.4" stroke="{_ACCENT}"/>'
    ),
    "image_delete": _svg(
        '<rect x="3" y="4.5" width="14" height="12" rx="1"/>'
        '<circle cx="7.3" cy="9" r="1.4"/>'
        '<path d="M3 14.5l4-3.3 3.5 2.6 2.5-2 4 3.2"/>'
        f'<path d="M16.5 3.5l5 5M21.5 3.5l-5 5" stroke="{_ACCENT}"/>'
    ),
    "image_select": _svg(
        '<rect x="3" y="4.5" width="14" height="12" rx="1" stroke-dasharray="2.5,2"/>'
        '<circle cx="7.3" cy="9" r="1.4"/>'
        '<path d="M3 14.5l4-3.3 3.5 2.6 2.5-2 4 3.2"/>'
        f'<path d="M20 20h-3.5M20 20v-3.5M20 20l-4.5-4.5" stroke="{_ACCENT}"/>'
    ),
    "image_resize": _svg(
        '<rect x="3" y="4.5" width="14" height="12" rx="1"/>'
        '<circle cx="7.3" cy="9" r="1.4"/>'
        '<path d="M3 14.5l4-3.3 3.5 2.6 2.5-2 4 3.2"/>'
        f'<path d="M14.5 21l6.5-6.5M21 17.5V21h-3.5" stroke="{_ACCENT}"/>'
    ),
    "select_mode": _svg('<path d="M5 3l6.5 16 2-6.3 6.3-2z"/>'),
    "text_edit": _svg(
        '<path d="M4 20l0.9-3.8L15.4 5.7l2.9 2.9L7.8 19.1z"/>'
        '<path d="M13.6 7.5l2.9 2.9"/>'
    ),
    "highlight": _svg(
        '<path d="M6 18l2.6-0.9 8.6-8.6-1.7-1.7-8.6 8.6z"/>'
        '<path d="M15.5 6.5l2-2 3 3-2 2z"/>'
        f'<path d="M3.5 20.5l3.5-1.2" stroke="{_ACCENT}" stroke-width="3"/>'
    ),
    "note": _svg('<path d="M4 5h16v10.5H8.5L4 19.5z"/>'),
    "stamp": _svg(
        '<rect x="9" y="2.5" width="6" height="4" rx="1"/>'
        '<path d="M9.5 6.5l-1.5 6.5h8l-1.5-6.5z"/>'
        f'<rect x="4" y="15.5" width="16" height="5.5" rx="1" stroke="{_ACCENT}"/>'
    ),
    "signature": _svg(
        '<path d="M3 17.5c2.5 2 4-2 6.3-0.8s3.2 2.6 5 0.6 3.2-3.5 4.7-2"/>'
        '<path d="M15.3 5.3l3.4 3.4-8.4 8.4-3.8 0.9 0.9-3.8z"/>'
    ),
    "signature_commit": _svg(f'<path d="M4 12.5l5 5L20 6" stroke="{_ACCENT}"/>'),
    "signature_cancel": _svg('<path d="M5.5 5.5l13 13M18.5 5.5l-13 13"/>'),
    "export_docx": _svg(
        '<path d="M6 2h9l3 3v17H6z"/>'
        '<path d="M15 2v3h3"/>'
        f'<path d="M8 12.5l1.3 5 1.3-3.7 1.3 3.7 1.3-5" stroke="{_ACCENT}"/>'
    ),
    "export_pptx": _svg(
        '<path d="M6 2h9l3 3v17H6z"/>'
        '<path d="M15 2v3h3"/>'
        f'<path d="M9 9v8M9 9h2.6a2.2 2.2 0 0 1 0 4.4H9" stroke="{_ACCENT}"/>'
    ),
    "zoom_in": _svg(
        '<circle cx="10.5" cy="10.5" r="6.5"/>'
        '<path d="M20 20l-5-5"/>'
        '<path d="M10.5 7.7v5.6M7.7 10.5h5.6"/>'
    ),
    "zoom_out": _svg('<circle cx="10.5" cy="10.5" r="6.5"/><path d="M20 20l-5-5"/><path d="M7.7 10.5h5.6"/>'),
    "fit_width": _svg(
        '<path d="M4 4.5v15M20 4.5v15"/>'
        '<path d="M7.5 12h9"/>'
        '<path d="M9.8 9.3L7 12l2.8 2.7"/>'
        '<path d="M14.2 9.3L17 12l-2.8 2.7"/>'
    ),
    "fit_page": _svg(
        '<rect x="5" y="4" width="14" height="16" rx="1"/>'
        '<path d="M9 8H7v2M15 8h2v2M9 16H7v-2M15 16h2v-2"/>'
    ),
    "view_single": _svg('<rect x="7" y="3" width="10" height="18" rx="1"/>'),
    "view_single_scroll": _svg(
        '<rect x="7" y="2" width="10" height="14" rx="1"/>'
        '<path d="M12 18v3.3"/>'
        '<path d="M9.5 19.3l2.5 2 2.5-2"/>'
    ),
    "view_two": _svg(
        '<rect x="2" y="4" width="9" height="16" rx="1"/>'
        '<rect x="13" y="4" width="9" height="16" rx="1"/>'
    ),
    "view_two_scroll": _svg(
        '<rect x="2" y="3" width="9" height="13.5" rx="1"/>'
        '<rect x="13" y="3" width="9" height="13.5" rx="1"/>'
        '<path d="M12 18v3.3"/>'
        '<path d="M9.5 19.3l2.5 2 2.5-2"/>'
    ),
    "lock": _svg('<rect x="5" y="11" width="14" height="9" rx="1"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>'),
    "unlock": _svg('<rect x="5" y="11" width="14" height="9" rx="1"/><path d="M8 11V7.5a4 4 0 0 1 7.4-2.1"/>'),
    "form": _svg(
        '<rect x="4" y="3" width="16" height="18" rx="1"/>'
        '<path d="M7.5 8h2.2M11.5 8h5M7.5 12h2.2M11.5 12h5M7.5 16h2.2M11.5 16h5"/>'
    ),
    "ocr": _svg(
        '<path d="M4 5.5h12M4 9.5h8.5M4 13.5h6"/>'
        '<circle cx="16.5" cy="16.5" r="3.2"/>'
        '<path d="M19 19l2.5 2.5"/>'
    ),
    "compare": _svg(
        '<path d="M3 4h7.5v16H3zM13.5 4H21v16h-7.5z"/>'
        '<path d="M9 10.5l2 1.5-2 1.5"/>'
        '<path d="M15 10.5l-2 1.5 2 1.5"/>'
    ),
    "recent": _svg('<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3.3 2"/>'),
    "shrink": _svg(
        '<path d="M4 4h16v16H4z"/>'
        '<path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/>'
    ),
    "page_number": _svg(
        '<path d="M6 3h8l4 4v14H6z"/>'
        '<path d="M14 3v4h4"/>'
        f'<path d="M9 18.5h6" stroke="{_ACCENT}"/>'
        f'<circle cx="12" cy="18.5" r="0.2" stroke="{_ACCENT}"/>'
    ),
    "copy_pages": _svg(
        '<rect x="8" y="2" width="11" height="14" rx="1"/>'
        '<path d="M5 6v14a1 1 0 0 0 1 1h11"/>'
    ),
    "paste_pages": _svg(
        '<rect x="6" y="4" width="12" height="17" rx="1"/>'
        '<rect x="9" y="2" width="6" height="3" rx="1"/>'
    ),
    "cut_pages": _svg(
        '<circle cx="6" cy="6" r="2.4"/><circle cx="6" cy="18" r="2.4"/>'
        '<path d="M7.8 7.6L20 20M7.8 16.4L20 4"/>'
    ),
    "export_image": _svg(
        '<rect x="3" y="3" width="14" height="12" rx="1"/>'
        '<circle cx="7" cy="7.5" r="1.3"/>'
        '<path d="M3 12.5l3.5-3 3 2.3 2.5-1.8 3.5 2.8"/>'
        f'<path d="M18 14v6M15 17.5l3 3 3-3" stroke="{_ACCENT}"/>'
    ),
    "panel_toggle": _svg(
        '<rect x="3" y="4" width="18" height="16" rx="1.5"/>'
        '<path d="M9.5 4v16"/>'
        f'<rect x="4.3" y="5.3" width="4" height="13.4" rx="0.6" fill="{_ACCENT}" stroke="none"/>'
    ),
    "search": _svg(
        '<circle cx="10.5" cy="10.5" r="6.5"/>'
        '<path d="M20 20l-5-5"/>'
    ),
    "redact": _svg(
        '<rect x="3" y="5" width="18" height="14" rx="1"/>'
        f'<rect x="6" y="9" width="8" height="6" fill="{_ACCENT}" stroke="none"/>'
        '<path d="M16.5 9h2M16.5 12h2M16.5 15h1"/>'
    ),
    "image_to_pdf": _svg(
        '<rect x="2.5" y="5" width="11" height="9" rx="1"/>'
        '<circle cx="6" cy="8.3" r="1.1"/>'
        '<path d="M2.5 12.5l2.7-2.3 2.3 1.8 2-1.6 3 2.6"/>'
        '<path d="M16.5 4h4l2.5 2.5V20h-9V6.5z"/>'
        f'<path d="M17 4v2.5h2.5" stroke="{_ACCENT}"/>'
    ),
    "batch": _svg(
        '<rect x="2" y="3" width="8" height="10" rx="1"/>'
        '<rect x="14" y="3" width="8" height="10" rx="1"/>'
        '<rect x="8" y="14" width="8" height="7" rx="1"/>'
        f'<path d="M6 13v3M18 13v3" stroke="{_ACCENT}"/>'
    ),
    "fullscreen": _svg(
        '<path d="M3 9V4h5"/>'
        '<path d="M21 9V4h-5"/>'
        '<path d="M3 15v5h5"/>'
        '<path d="M21 15v5h-5"/>'
    ),
    "close_panel": _svg(f'<path d="M6 6l12 12M18 6L6 18" stroke="{_ACCENT}"/>'),
    "help": _svg(
        '<circle cx="12" cy="12" r="9"/>'
        f'<path d="M9.3 9.2a2.7 2.7 0 1 1 4 2.4c-0.9 0.6-1.3 1.1-1.3 2.1" stroke="{_ACCENT}"/>'
        f'<circle cx="12" cy="17" r="0.3" stroke="{_ACCENT}"/>'
    ),
    "about": _svg(
        '<circle cx="12" cy="12" r="9"/>'
        f'<circle cx="12" cy="7.7" r="0.3" stroke="{_ACCENT}"/>'
        f'<path d="M12 11v6" stroke="{_ACCENT}"/>'
    ),
    "translate": _svg(
        '<path d="M3 5h9M7.5 3v2"/>'
        '<path d="M9 5c-0.8 4-3 7-6.3 8.8"/>'
        '<path d="M4.5 8.5c1 1.8 2.5 3.2 4.5 4.3"/>'
        f'<path d="M13 21l4-9 4 9M14.5 17.5h5" stroke="{_ACCENT}"/>'
    ),
    "features": _svg(
        f'<path d="M12 3l2.4 5.1 5.6 0.7-4.1 3.9 1 5.6L12 15.6 6.9 18.3l1-5.6-4.1-3.9 5.6-0.7z" stroke="{_ACCENT}"/>'
    ),
    "settings": _svg(
        '<circle cx="12" cy="12" r="3"/>'
        f'<path d="M12 3v2.4M12 18.6V21M21 12h-2.4M5.4 12H3M18 6l-1.7 1.7M7.7 16.3L6 18M18 18l-1.7-1.7M7.7 7.7L6 6" stroke="{_ACCENT}"/>'
    ),
}


@lru_cache(maxsize=None)
def get_icon(name: str) -> QIcon:
    """이름에 해당하는 QIcon을 반환한다(최초 1회 렌더링 후 캐시). 없는 이름이면
    빈 아이콘(널 아이콘)을 반환해, 실수로 오타를 내도 앱이 죽지 않고 아이콘만
    비어 보인다."""
    svg = _ICONS.get(name)
    if not svg:
        return QIcon()
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    # QPixmap.fill(0)은 알파 채널이 없는 포맷에서 "투명" 대신 검은 배경이 되어버리므로,
    # 알파 채널이 보장되는 QImage(ARGB32)에 그린 뒤 QPixmap으로 변환한다.
    image = QImage(48, 48, QImage.Format_ARGB32_Premultiplied)
    image.fill(0)  # ARGB32에서 0 = alpha 0인 완전 투명
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter, QRectF(2, 2, 44, 44))
    painter.end()
    return QIcon(QPixmap.fromImage(image))
