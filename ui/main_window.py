"""
ui/main_window.py
------------------
메인 윈도우: 리본 툴바 + 좌측 썸네일 + 중앙 뷰어 + 하단 상태바(페이지 이동/줌).
첨부 참고 이미지(리본형 PDF 편집기 UI)의 레이아웃을 참고해 구성했다.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

import pymupdf as fitz  # 'import fitz'는 최신 PyMuPDF에서 deprecated 경고를 내므로 이 방식 사용
from PySide6.QtCore import Qt, QPoint, QRect, QSettings, QTimer
from PySide6.QtGui import QPixmap, QPainter, QImage, QIcon, QKeySequence, QShortcut, QColor, QActionGroup
from PySide6.QtWidgets import (
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QSplitter,
    QFileDialog,
    QMessageBox,
    QInputDialog,
    QLineEdit,
    QLabel,
    QToolButton,
    QStatusBar,
    QDialog,
    QApplication,
    QMenu,
    QTabBar,
    QTabWidget,
    QStackedWidget,
    QPushButton,
)

from core.pdf_engine import (
    PdfDocument,
    PdfEngineError,
    merge_pdfs,
    split_pdf,
    booklet_page_order,
    convert_to_docx,
    convert_to_pptx,
    images_to_pdf,
    add_watermark,
    ocr_pdf,
    collapse_wrapped_lines,
    compute_print_scale_factor,
)
from core.hwpx_export import convert_to_hwpx
from ui.ribbon import Ribbon
from ui.thumbnail_panel import ThumbnailPanel
from ui.toc_panel import TocPanel
from ui.annotations_panel import AnnotationsPanel
from ui.find_bar import FindBar
from ui.viewer import PageViewer
from ui.icons import get_icon
from ui.document_state import DocumentState
from ui.dialogs import (
    WatermarkDialog,
    EncryptDialog,
    SplitDialog,
    StampDialog,
    FormFieldsDialog,
    PrintDialog,
    TextEditDialog,
    PageNumberDialog,
    ImageResizeDialog,
    BatchDialog,
    OcrDialog,
    CompareDialog,
    AboutDialog,
    FeaturesDialog,
    SettingsDialog,
    TranslateDialog,
    ImageExportOptionsDialog,
)


_MAX_UNDO_STEPS = 20

# 페이지 표시 방식(단일/두 페이지 x 보기/스크롤링) 이름 -> 상태바 선택기에 보여줄 문구.
# 리본 "보기" 탭의 버튼과 같은 4가지 모드를 가리키며, 순서도 그대로 맞춘다.
_VIEW_MODE_LABELS = {
    "single": "단일 페이지 보기",
    "single_scroll": "단일 페이지 스크롤링",
    "two": "두 페이지 보기",
    "two_scroll": "두 페이지 스크롤링",
}

# 기본(도구 없음) 모드에서 마우스 드래그가 무엇을 선택할지 결정하는 값 -> 상태바
# 선택기에 보여줄 문구. "자동"은 기존 동작(이미지 위면 이미지, 아니면 텍스트) 그대로다.
_SELECTION_MODE_LABELS = {
    "auto": "자동",
    "text": "텍스트",
    "image": "그림",
    "region": "영역",
}

# 주석 도구 이름 -> 상태바에 보여줄 안내문
TOOL_HINTS = {
    "highlight": "하이라이트 도구 — 페이지에서 드래그해 표시할 영역을 선택하세요.",
    "note": "메모 도구 — 페이지를 클릭해 메모를 남길 위치를 지정하세요.",
    "stamp": "도장 도구 — 페이지를 클릭하면 그 위치에 도장이 찍힙니다.",
    "signature": "서명 도구 — 페이지 위에 마우스를 드래그해 서명을 그리고, '서명 완료'를 눌러 반영하세요.",
    "image_insert": "이미지 삽입 도구 — 페이지에서 드래그해 이미지를 넣을 영역을 지정한 뒤, 삽입할 이미지 파일을 선택하세요.",
    "image_select": "이미지 선택 도구 — 이미지를 클릭해 선택하세요. 모서리 손잡이를 드래그하면 크기가, 안쪽을 드래그하면 위치가 바뀝니다. 선택 후 '교체'/'삭제'/'크기 지정' 버튼을 바로 쓸 수 있습니다.",
    "text_edit": "텍스트 편집 도구 — 수정할 텍스트를 클릭하세요 (오버레이 방식 — 완벽한 원본 재현은 보장되지 않음).",
}


def app_icon_path() -> str:
    """프로그램 아이콘(ui/assets/app_icon.ico) 경로. PyInstaller로 exe를 만들면
    (특히 --onefile) 실행 시점에 리소스가 임시 폴더(sys._MEIPASS)로 풀리므로,
    dialogs.py의 _logo_path()와 같은 패턴으로 얼어붙은(frozen) 상태인지 먼저
    확인한다."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base_dir = os.path.join(sys._MEIPASS, "ui")
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, "assets", "app_icon.ico")


def _color_int_to_rgb(value: int) -> tuple[float, float, float]:
    """PyMuPDF get_text('dict') span의 정수형 색상 값을 (r, g, b) 0~1 튜플로 변환."""
    r = ((value >> 16) & 255) / 255
    g = ((value >> 8) & 255) / 255
    b = (value & 255) / 255
    return (r, g, b)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("HDPDF")
        icon_path = app_icon_path()
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        self.resize(1400, 900)

        # 다중 문서 탭 — 뷰어/썸네일 패널/리본은 탭 사이에서 공유하고(위젯을 탭마다
        # 새로 만들지 않음), 탭을 바꾸면 DocumentState(문서별 상태: pdf, 현재 페이지,
        # 확대율, 보기 모드, 실행취소 기록)만 바꿔치기한 뒤 다시 렌더링하는 방식으로
        # 구현했다. 아래 self.pdf/current_page/selected_pages/zoom/view_mode는 전부
        # active_doc(현재 탭)로 위임하는 프로퍼티다 — 실제 값은 DocumentState가 갖고
        # 있다(정의는 클래스 본문 하단 "다중 문서 탭" 프로퍼티 섹션 참고).
        self._documents: list[DocumentState] = []
        # _push_undo_snapshot() 직전의 dirty 상태 — 그 뒤 실제 작업이 실패하면
        # _pop_undo_snapshot_on_failure()가 이 값으로 되돌린다(실패했으니 실제로는
        # 아무 것도 안 바뀌었으므로 "저장 안 한 변경" 표시를 켤 이유가 없다).
        self._dirty_before_last_push: bool = False

        # 아래는 "지금 화면에서 진행 중인 제스처/도구 상태"라 tab을 바꿀 때마다
        # 초기화되는 임시 상태(탭별로 유지할 필요 없음 — 오히려 유지하면 혼란만 커짐).
        # _page_layout은 화면에 실제로 그려진 각 페이지의 (페이지 인덱스, x offset(px),
        # 너비(px), 높이(px))를 기록해서, 마우스 클릭이 합성 이미지의 어느 페이지·어느
        # 로컬 좌표에 해당하는지 역산하는 데 쓰인다(주석/이미지/텍스트 편집 도구 공용).
        self._page_layout: list[tuple[int, int, int, int]] = []
        self._active_edit_page: int | None = None
        self._signature_page_index: int | None = None
        self._view_mode_buttons: dict[str, QToolButton] = {}

        self._requires_doc_widgets: list[QToolButton] = []
        self._annotation_tool_buttons: dict[str, QToolButton] = {}

        # 주석 도구 상태 (Phase 2)
        self.active_tool: str | None = None
        self._drag_origin: QPoint | None = None
        self._current_ink_stroke: list[QPoint] = []
        self._pending_ink_strokes: list[list[QPoint]] = []
        self._stamp_choice: int | None = None
        # 현재 "이미지 선택" 도구로 선택된 이미지 하나: {"page", "xref", "rect"(fitz.Rect)}
        # 또는 None — 크기 조절 손잡이/드래그 이동/교체/단일 삭제/단일 복사는 항상 이
        # 값을 대상으로 한다(여러 개를 한 번에 크기 조절하는 기능은 없음).
        self._selected_image: dict | None = None
        # Ctrl+클릭으로 여러 이미지를 한꺼번에 선택할 수 있게 하는 목록(겹쳐 있는
        # 이미지 중 여러 개를 골라 내보내기/삭제하는 용도). Ctrl 없이 클릭하면 이
        # 목록은 항상 [] 또는 [_selected_image]로 _selected_image와 같이 움직이고,
        # 정확히 1개일 때만 _selected_image가 그 항목을 가리킨다(2개 이상이면
        # _selected_image는 None — 크기 조절 대상이 모호해지므로).
        self._selected_images: list[dict] = []
        # 선택된 이미지를 드래그하는 중인지: None | "move" | "resize:0".."resize:3"(모서리 인덱스).
        self._image_drag_mode: str | None = None
        self._image_move_rect_origin: QRect | None = None
        # 썸네일 패널에서 "복사"한 페이지들(PDF 바이트) — 문서(탭)에 속하지 않고
        # 앱 전체에서 하나만 유지되므로, 다른 탭에 붙여넣는 것도 그대로 지원된다.
        self._page_clipboard: bytes | None = None
        # 기본(도구 없음) 모드에서 드래그로 선택 "중인" 텍스트 구간(진행 중일 때만
        # 값이 있고, 놓으면(release) 바로 _text_selections에 담기고 None으로 돌아감):
        # {"page", "anchor", "current"}(anchor/current는 core.pdf_engine.get_chars()
        # 기준 글자 인덱스 — 처음 클릭/드래그로 선택할 때는 단어 경계로 스냅되지만,
        # 선택 손잡이를 드래그해 미세조정할 때는 글자 단위 그대로 움직인다).
        self._text_selection: dict | None = None
        # 확정된 텍스트 선택 구간들. Ctrl 없이 새로 드래그를 시작하면 이 목록을 비우고
        # 새 구간 하나만 담고, Ctrl을 누른 채 드래그하면 기존 구간에 추가한다(여러
        # 문단/여러 곳의 텍스트를 한꺼번에 선택해 복사하기 위함). Ctrl+C로 전부 이어
        # 붙여 클립보드에 복사한다.
        self._text_selections: list[dict] = []
        # 마지막(가장 최근) 텍스트 선택 구간의 시작/끝에 나타나는 손잡이를 드래그해
        # 글자 단위로 미세조정하는 중인지: None(드래그 중 아님) | "start" | "end".
        self._handle_drag_mode: str | None = None
        # 기본(도구 없음) 모드에서 드래그가 무엇을 선택할지: "auto"(기본값 — 이미지
        # 위는 이미지, 아니면 텍스트) | "text"(항상 텍스트만) | "image"(항상 이미지만)
        # | "region"(화면에 보이는 대로 사각형을 캡처해 이미지로 복사/저장).
        self._selection_mode: str = "auto"
        self._region_drag_origin: QPoint | None = None
        # "영역" 모드로 캡처한 결과 — 라벨(합성 이미지) 좌표계의 사각형과, 그 자리를
        # 그대로 잘라낸 QPixmap. PDF 좌표로 다시 렌더링하지 않고 화면에 실제로 그려진
        # 픽스맵(self.viewer.base_pixmap)을 잘라내는 방식이라(WYSIWYG), 실제 이미지가
        # 아니라 텍스트/벡터 그래픽이 섞여 있어도 화면에 보이는 그대로 캡처된다.
        self._region_selection_rect: QRect | None = None
        self._region_selection_pixmap: QPixmap | None = None
        # 전체 화면(프레젠테이션) 모드 — 리본/탭바/좌측 패널/상태바를 모두 숨기고
        # 창을 풀스크린으로 전환해 페이지만 크게 보여준다. 켜기 전 좌측 패널이
        # 보이고 있었는지를 기억해뒀다가, 끌 때 그 상태로 되돌린다.
        self._presentation_mode: bool = False
        self._pre_presentation_left_panel_visible: bool = True
        # "구성" 탭 — 전체 페이지를 격자(그리드)로 보여주는 중앙 보기. 좌측 패널의
        # 썸네일 목록과 같은 ThumbnailPanel 인스턴스를 그대로 재사용해(재부모화만
        # 해서) 렌더링 파이프라인/선택/드래그 재정렬 로직을 중복 구현하지 않는다.
        self._organize_view_active: bool = False
        self._pre_organize_thumb_width: int = 150
        self._pre_organize_render_zoom: float = 0.35
        # "구성" 탭이 아닌 마지막 탭 — 구성 보기 안의 "일반 보기로 돌아가기" 버튼이
        # 어디로 돌아갈지 정하는 데 쓴다(그냥 "홈"으로 고정하면 원래 보던 탭을 잃음).
        self._last_non_organize_tab: str = "홈"
        # 편집 활성화 토글(상태바) — 꺼져 있으면(기본값) 선택/복사만 가능하고,
        # 주석/이미지/텍스트 편집 등 실제 편집 기능은 막는다. 이 상태에 따라
        # 활성/비활성을 맞춰야 하는 버튼들은 _edit_gated_widgets에 모아둔다.
        self._edit_mode_enabled = False
        self._edit_gated_widgets: set = set()

        # 좌측 썸네일 패널 폭을 스플리터로 드래그해 바꿨을 때, 썸네일 이미지 폭도
        # 그에 맞춰 다시 그려주기 위한 디바운스 상태(드래그 중 매 픽셀마다 전체
        # 문서를 다시 렌더링하면 매우 느리므로, 드래그가 멈추고 잠시 뒤에 한 번만
        # 반영한다). 자세한 내용은 _on_thumb_panel_width_changed() 참고.
        self._pending_thumb_viewport_width: int | None = None
        # _reload_thumbnails()의 기본 렌더링 zoom — 패널 폭을 넓게/좁게 드래그하면
        # _apply_thumb_panel_resize()가 이 값을 갱신해서, 그 뒤로 (리사이즈로 인한
        # 것이든 다른 편집으로 인한 것이든) 다시 그려지는 썸네일이 항상 패널 폭에
        # 어울리는 해상도를 쓰게 한다.
        self._thumb_render_zoom = 0.35
        self._thumb_resize_timer = QTimer(self)
        self._thumb_resize_timer.setSingleShot(True)
        self._thumb_resize_timer.setInterval(150)
        self._thumb_resize_timer.timeout.connect(self._apply_thumb_panel_resize)

        # 전체 문서 검색(Ctrl+F) 상태: 검색 결과 (페이지, 사각형) 목록과 현재
        # 몇 번째 결과를 보고 있는지. 탭을 바꾸거나 문서가 바뀌면 초기화한다.
        self._search_results: list[tuple[int, fitz.Rect]] = []
        self._search_index: int = -1

        self._build_ui()
        self.ribbon.tab_changed.connect(self._on_ribbon_tab_changed)
        self._build_ribbon()
        self._update_ui_state()

        # 뷰어가 포커스를 안 가지고 있을 때(예: 리본 버튼을 막 눌렀을 때)도
        # 페이지다운/업 키가 동작하도록 창 전체 단축키로 한 번 더 걸어둔다.
        # 뷰어가 포커스를 가진 상태에서는 PageViewer.keyPressEvent가 먼저
        # 이벤트를 소비하므로 중복 실행되지 않는다.
        QShortcut(QKeySequence(Qt.Key_PageDown), self, activated=self.next_page)
        QShortcut(QKeySequence(Qt.Key_PageUp), self, activated=self.prev_page)
        QShortcut(QKeySequence.Undo, self, activated=self.undo)  # Ctrl+Z
        QShortcut(QKeySequence.Redo, self, activated=self.redo)  # Ctrl+Y (Windows 기본)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self.redo)  # 대체 단축키
        QShortcut(QKeySequence.Copy, self, activated=self._handle_ctrl_c)  # Ctrl+C
        QShortcut(QKeySequence.Cut, self, activated=self._handle_ctrl_x)  # Ctrl+X — 페이지 잘라내기 전용
        QShortcut(QKeySequence(Qt.Key_F11), self, activated=self._toggle_presentation_mode)  # 전체 화면 켜기/끄기

        # 탐색기에서 PDF 파일을 창으로 끌어다 놓으면 바로 열리도록.
        self.setAcceptDrops(True)

    # ------------------------------------------------------------------
    # 드래그 앤 드롭으로 열기
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if any(u.toLocalFile().lower().endswith(".pdf") for u in urls):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.toLocalFile().lower().endswith(".pdf")
        ]
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        if not self._confirm_open_dropped_files(paths):
            return
        for path in paths:
            self._load_document(path)

    def _confirm_open_dropped_files(self, paths: list[str]) -> bool:
        """탐색기에서 끌어다 놓은 PDF를 실제로 열지 "열기"/"취소"로 명시적으로
        확인한다 — 실수로 다른 파일을 잘못 끌어다 놓았을 때 바로 문서가
        열려버리는 걸 막기 위함(그전에는 확인 없이 바로 열렸음)."""
        if len(paths) == 1:
            text = f"다음 파일을 여시겠습니까?\n\n{os.path.basename(paths[0])}"
        else:
            names = "\n".join(os.path.basename(p) for p in paths)
            text = f"다음 {len(paths)}개 파일을 여시겠습니까?\n\n{names}"
        box = QMessageBox(self)
        box.setWindowTitle("파일 열기")
        box.setText(text)
        btn_open = box.addButton("열기", QMessageBox.AcceptRole)
        box.addButton("취소", QMessageBox.RejectRole)
        box.setDefaultButton(btn_open)
        box.exec()
        return box.clickedButton() is btn_open

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # 전체 화면 모드에서 Esc를 누르면 종료한다. 보통은 뷰어 자신의
        # keyPressEvent(escape_pressed 신호 -> _on_viewer_escape)가 먼저 처리하지만,
        # 혹시 뷰어가 포커스를 갖고 있지 않은 상태(예: 막 리본 버튼을 눌렀을 때)에서도
        # 확실히 종료되도록 창 레벨에서도 한 번 더 받는다. QShortcut 대신 이 방식을
        # 쓴 이유: 찾기 바의 Esc-닫기 단축키와 "모호한 단축키"로 충돌하는 걸 피하기
        # 위해서다(자세한 이유는 PageViewer.keyPressEvent 관련 설명 참고).
        if self._presentation_mode and event.key() == Qt.Key_Escape:
            self._exit_presentation_mode()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------
    # 다중 문서 탭 — self.pdf/current_page/selected_pages/zoom/view_mode는
    # 전부 "현재 활성 탭"(active_doc)의 DocumentState로 위임하는 프로퍼티다.
    # 이렇게 해두면 아래 편집/렌더링 로직 대부분이 self.pdf 등을 그대로 써도
    # 자연스럽게 "지금 보고 있는 탭"을 대상으로 동작한다.
    # ------------------------------------------------------------------
    @property
    def active_doc(self) -> DocumentState | None:
        idx = self.doc_tabs.currentIndex()
        if 0 <= idx < len(self._documents):
            return self._documents[idx]
        return None

    @property
    def pdf(self) -> PdfDocument | None:
        doc = self.active_doc
        return doc.pdf if doc else None

    @property
    def current_page(self) -> int:
        doc = self.active_doc
        return doc.current_page if doc else 0

    @current_page.setter
    def current_page(self, value: int) -> None:
        if self.active_doc:
            self.active_doc.current_page = value

    @property
    def selected_pages(self) -> list[int]:
        doc = self.active_doc
        return doc.selected_pages if doc else []

    @selected_pages.setter
    def selected_pages(self, value: list[int]) -> None:
        if self.active_doc:
            self.active_doc.selected_pages = value

    @property
    def zoom(self) -> float:
        doc = self.active_doc
        return doc.zoom if doc else 1.2

    @zoom.setter
    def zoom(self, value: float) -> None:
        if self.active_doc:
            self.active_doc.zoom = value

    @property
    def view_mode(self) -> str:
        doc = self.active_doc
        return doc.view_mode if doc else "single_scroll"

    @view_mode.setter
    def view_mode(self, value: str) -> None:
        if self.active_doc:
            self.active_doc.view_mode = value

    @property
    def _undo_stack(self) -> list[bytes]:
        doc = self.active_doc
        return doc._undo_stack if doc else []

    @property
    def _redo_stack(self) -> list[bytes]:
        doc = self.active_doc
        return doc._redo_stack if doc else []

    def _new_tab_for(self, doc: PdfDocument) -> None:
        """새로 연 PDF를 위한 탭을 만들고 활성화한다."""
        state = DocumentState(doc)
        self._documents.append(state)
        index = self.doc_tabs.addTab(os.path.basename(doc.path))
        self.doc_tabs.setTabToolTip(index, doc.path)
        self.doc_tabs.setCurrentIndex(index)  # currentChanged -> _on_tab_changed 유발
        if len(self._documents) == 1:
            # 탭이 이미 하나뿐이라 인덱스가 안 바뀌면 currentChanged가 안 울릴 수 있어 수동 호출.
            self._on_tab_changed(index)

    def _find_open_tab(self, path: str) -> int | None:
        target = os.path.abspath(path)
        for i, doc in enumerate(self._documents):
            if doc.pdf and os.path.abspath(doc.pdf.path) == target:
                return i
        return None

    def _on_tab_changed(self, index: int) -> None:
        # 탭을 바꾸면 진행 중이던 도구/드래그/선택 상태는 정리한다 — 다른 문서로
        # 넘어가서도 이전 탭의 마우스 제스처가 이어지면 오히려 혼란스럽기 때문.
        self._set_active_tool(None)
        doc = self.active_doc
        self._close_find_bar()
        if doc is None:
            self.viewer.show_empty()
            self.thumb_panel.clear_pages()
            self.toc_panel.set_toc([])
            self.annotations_panel.set_annotations([])
            self.file_bar.setText("  열린 파일 없음")
            self.setWindowTitle("HDPDF")
        else:
            for name, btn in self._view_mode_buttons.items():
                btn.setChecked(name == doc.view_mode)
            self.viewer.set_continuous_scroll(doc.view_mode in ("single_scroll", "two_scroll"))
            self._reload_thumbnails()
            self._reload_toc()
            self._reload_annotations()
            self._render_current_page()
            self._update_tab_and_window_title()
        self._update_ui_state()
        self._update_undo_redo_buttons()

    def _update_tab_and_window_title(self) -> None:
        """탭 글자/작업 표시줄 파일명/창 제목을 활성 문서 상태에 맞춰 다시 그린다.
        저장하지 않은 변경이 있으면(active_doc.dirty) 파일명 뒤에 " *"를 붙인다.
        문서를 열거나 탭을 바꿀 때(_on_tab_changed), 편집으로 dirty가 될 때
        (_mark_dirty), 저장해서 dirty가 풀릴 때(save_file/save_file_as) 공통으로
        호출한다 — 세 군데에 각각 흩어져 있던 "파일명 표시" 로직을 하나로 모았다."""
        doc = self.active_doc
        if doc is None or not doc.pdf:
            self.setWindowTitle("HDPDF")
            return
        base_name = os.path.basename(doc.pdf.path)
        display_name = f"{base_name} *" if doc.dirty else base_name
        self.file_bar.setText(f"  {display_name}")
        self.setWindowTitle(f"{display_name} - HDPDF")
        idx = self.doc_tabs.currentIndex()
        if idx >= 0:
            self.doc_tabs.setTabText(idx, display_name)

    def _mark_dirty(self) -> None:
        """편집으로 문서 내용이 바뀔 때마다 호출 — 저장하지 않은 변경이 있다는
        표시(파일명 뒤 " *")를 띄운다. _push_undo_snapshot()과 _after_undo_redo()
        에서 공통으로 호출하므로, 개별 편집 기능마다 이 호출을 추가할 필요가 없다
        (거의 모든 편집이 그 두 경로를 반드시 거치기 때문)."""
        if self.active_doc:
            self.active_doc.dirty = True
        self._update_tab_and_window_title()

    # ------------------------------------------------------------------
    # 환경설정(QSettings) — 저장/내보내기 대화상자가 시작할 기본 폴더
    # ------------------------------------------------------------------
    _SAVE_LOCATION_MODES = ("ask", "source_folder", "install_folder", "custom")

    def _load_save_location_setting(self) -> tuple[str, str]:
        """(모드, 사용자 지정 경로) 튜플. 모드는 _SAVE_LOCATION_MODES 중 하나
        (저장된 값이 알 수 없는 문자열이면 "ask"로 대체)."""
        settings = QSettings("PDFEditorLocal", "PDFEditor")
        mode = settings.value("default_save_location_mode", "ask")
        if mode not in self._SAVE_LOCATION_MODES:
            mode = "ask"
        custom_path = settings.value("default_save_custom_path", "") or ""
        return mode, custom_path

    def _default_save_dir(self, source_path: str | None = None) -> str:
        """환경설정(SettingsDialog)의 "기본 저장 위치"에 따라 저장/내보내기
        대화상자가 시작할 폴더를 계산한다. 빈 문자열이면 이 설정이 적용되지 않는
        경우(미사용이거나 조건을 못 채움)이므로, 호출하는 쪽은 원래 하던 대로
        (원본 파일 폴더나 Qt 기본 동작)를 쓰면 된다."""
        mode, custom_path = self._load_save_location_setting()
        if mode == "source_folder" and source_path:
            d = os.path.dirname(os.path.abspath(source_path))
            return d if os.path.isdir(d) else ""
        if mode == "install_folder":
            # exe로 빌드됐으면 exe가 있는 폴더, 아니면(python main.py로 실행)
            # 이 소스 파일이 있는 폴더를 "설치 위치"로 간주한다.
            d = (
                os.path.dirname(sys.executable)
                if getattr(sys, "frozen", False)
                else os.path.dirname(os.path.abspath(__file__))
            )
            return d if os.path.isdir(d) else ""
        if mode == "custom":
            return custom_path if custom_path and os.path.isdir(custom_path) else ""
        return ""

    def _suggest_save_path(self, filename: str, source_path: str | None = None) -> str:
        """QFileDialog.getSaveFileName()에 넘길 "제안 경로"를 만든다. filename은
        파일 이름만(디렉터리 없이) 줘도, 이미 디렉터리가 붙어있어도 된다(파일
        이름만 취해서 쓴다). 환경설정의 기본 저장 위치가 있으면 그 폴더 + 파일
        이름을, 없으면(미사용) 원본 파일이 있는 폴더(있으면) + 파일 이름 또는
        파일 이름만(원본이 없는 작업 — 병합/이미지→PDF 등)을 돌려준다. 이렇게
        "미사용일 땐 override_dir가 그냥 비어서 기존 동작과 동일해지는" 구조라,
        설정을 안 건드린 사용자에게는 동작이 하나도 안 바뀐다."""
        base_name = os.path.basename(filename)
        override_dir = self._default_save_dir(source_path)
        if override_dir:
            return os.path.join(override_dir, base_name)
        if source_path:
            d = os.path.dirname(os.path.abspath(source_path))
            if os.path.isdir(d):
                return os.path.join(d, base_name)
        return base_name

    def _suggest_save_dir_for_dialog(self, source_path: str | None = None) -> str:
        """QFileDialog.getExistingDirectory()의 시작 폴더. 우선순위: 환경설정
        override > 원본 파일이 있는 폴더(있으면) > 빈 문자열(Qt 기본 동작)."""
        override_dir = self._default_save_dir(source_path)
        if override_dir:
            return override_dir
        if source_path:
            d = os.path.dirname(os.path.abspath(source_path))
            if os.path.isdir(d):
                return d
        return ""

    def _save_pdf_document(self, pdf: PdfDocument, output_path: str | None = None) -> bool:
        """지정한 PdfDocument를 저장한다(성공하면 True). output_path를 안 주면
        원래 경로 그대로 덮어쓴다. save_file()/save_file_as()/닫을 때 저장 확인
        (_confirm_close_document)에서 공통으로 쓴다."""
        try:
            pdf.save(output_path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "저장 실패", str(exc))
            return False
        return True

    def _confirm_close_document(self, doc: DocumentState) -> bool:
        """저장하지 않은 변경이 있는 문서를 닫기 전에 저장할지 물어본다. 계속
        진행해도 되면(취소하지 않았고, 저장을 선택했다면 저장도 성공했으면) True,
        사용자가 취소했거나 저장이 실패했으면 False — 호출부는 닫기를 중단해야
        한다. 탭 하나 닫기(_close_tab)와 프로그램 전체 종료(closeEvent) 양쪽에서
        같은 확인 절차를 쓴다."""
        if not doc.dirty:
            return True
        reply = QMessageBox.question(
            self,
            "저장하지 않은 변경 사항",
            f"'{doc.title}'에 저장하지 않은 변경 사항이 있습니다. 저장할까요?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if reply == QMessageBox.Cancel:
            return False
        if reply == QMessageBox.Save:
            if doc.pdf and not self._save_pdf_document(doc.pdf):
                return False
        return True

    def _close_tab(self, index: int) -> None:
        if not (0 <= index < len(self._documents)):
            return
        doc = self._documents[index]
        if not self._confirm_close_document(doc):
            return
        if doc.pdf:
            doc.pdf.close()
        del self._documents[index]
        self.doc_tabs.removeTab(index)  # 필요하면 currentChanged가 알아서 발생
        if not self._documents:
            self._on_tab_changed(-1)

    def _build_doc_tab_context_menu(self, index: int) -> QMenu | None:
        """문서 탭 우클릭 메뉴를 만들기만 하고 실행(exec)은 하지 않는다 — 썸네일
        패널의 _build_thumb_context_menu()와 같은 이유로 구성과 표시를 분리해뒀다
        (메뉴 구성만 따로 테스트하기 쉽게). 탐색기 등 다른 프로그램에서 흔히 보는
        "파일 위치 열기" 계열 메뉴를 요청받아 추가했다 — 지금 작업 중인 파일이
        실제로 디스크 어디에 있는지 빠르게 확인하거나, 그 경로를 다른 곳(채팅,
        탐색기 주소창 등)에 붙여넣고 싶을 때 쓴다."""
        if not (0 <= index < len(self._documents)):
            return None
        doc = self._documents[index]
        if not doc.pdf:
            return None
        path = doc.pdf.path

        menu = QMenu(self)
        act_copy_full = menu.addAction("파일 경로 및 이름 복사(&A)")
        act_copy_full.triggered.connect(lambda: QApplication.clipboard().setText(path))
        act_copy_dir = menu.addAction("파일 경로 복사(&P)")
        act_copy_dir.triggered.connect(lambda: QApplication.clipboard().setText(os.path.dirname(path)))
        act_open_location = menu.addAction("파일 저장 위치 열기(&O)")
        act_open_location.triggered.connect(lambda: self._open_file_location(path))
        return menu

    def _show_doc_tab_context_menu(self, pos: QPoint) -> None:
        index = self.doc_tabs.tabAt(pos)
        menu = self._build_doc_tab_context_menu(index)
        if menu is not None:
            menu.exec(self.doc_tabs.mapToGlobal(pos))

    def _open_file_location(self, path: str) -> None:
        """탐색기를 열어 해당 파일이 선택된 채로 보여준다(크롬 등의 "폴더에서
        보기"와 같은 동작). Windows 전용 API(explorer /select,)를 쓴다 — 이
        프로그램은 Windows 데스크톱 전용이라 다른 OS 분기는 두지 않았다."""
        try:
            # "/select,경로"는 콤마 뒤에 공백 없이 경로가 바로 붙어야 한다 — 별도
            # 인자로 나누면(["explorer", "/select,", path]) 탐색기가 이를 하나의
            # 옵션으로 합쳐 해석하지 못해 그냥 기본 폴더만 열리고 파일이 선택되지
            # 않는다. 반대로 리스트로 넘긴 채 경로에 공백이 있으면(예: "내 문서"
            # 밑 폴더) Popen이 "/select,..." 전체를 통째로 큰따옴표로 묶어버려서
            # (subprocess.list2cmdline 동작) 이번엔 탐색기가 그 전체를 하나의
            # 경로로 착각해 못 찾고 기본 폴더("내 문서")를 연다. 그래서 리스트가
            # 아니라 명령줄 문자열을 직접 만들어, "/select,"는 따옴표 밖에 두고
            # 경로에만 따옴표를 씌운다.
            target = os.path.normpath(path)
            subprocess.Popen(f'explorer /select,"{target}"')
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"파일 위치를 열지 못했습니다: {exc}")

    # ------------------------------------------------------------------
    # UI 구성
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.ribbon = Ribbon()
        # 이전 실행에서 리본을 접어뒀으면 그 상태를 기억해뒀다가 그대로 이어간다.
        saved_collapsed = QSettings("PDFEditorLocal", "PDFEditor").value("ribbon_collapsed", False)
        if isinstance(saved_collapsed, str):  # QSettings가 문자열로 돌려줄 때가 있음("true"/"false")
            saved_collapsed = saved_collapsed.lower() == "true"
        self.ribbon.set_collapsed(bool(saved_collapsed))
        self.ribbon.collapsed_changed.connect(self._on_ribbon_collapsed_changed)
        outer.addWidget(self.ribbon)

        # 다중 문서 탭 — 뷰어/썸네일 패널은 공유하고, 탭 전환 시 DocumentState만
        # 바꿔치기한다(자세한 설명은 클래스 상단 "다중 문서 탭" 프로퍼티 섹션 참고).
        self.doc_tabs = QTabBar()
        self.doc_tabs.setTabsClosable(True)
        self.doc_tabs.setExpanding(False)
        self.doc_tabs.setMovable(True)
        self.doc_tabs.setDocumentMode(True)
        self.doc_tabs.setStyleSheet(
            "QTabBar { background:#fafafa; border-bottom:1px solid #d9d9d9; }"
            "QTabBar::tab { padding:5px 12px; font-size:12px; }"
            "QTabBar::tab:selected { background:#ffffff; border:1px solid #d9d9d9; border-bottom:none; }"
        )
        self.doc_tabs.currentChanged.connect(self._on_tab_changed)
        self.doc_tabs.tabCloseRequested.connect(self._close_tab)
        self.doc_tabs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.doc_tabs.customContextMenuRequested.connect(self._show_doc_tab_context_menu)
        outer.addWidget(self.doc_tabs)

        self.file_bar = QLabel("  열린 파일 없음")
        self.file_bar.setFixedHeight(28)
        self.file_bar.setStyleSheet(
            "background:#ffffff; border-bottom:1px solid #d9d9d9; color:#555; font-size:12px;"
        )
        outer.addWidget(self.file_bar)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(6)

        # 좌측은 썸네일/목차/주석 세 패널을 탭으로 묶는다 — 알PDF류 프로그램에서
        # 흔한 구성이고, 스플리터 폭 조절/접기 로직을 세 패널이 공유할 수 있다.
        self.left_panel = QTabWidget()
        self.left_panel.setDocumentMode(True)
        self.left_panel.setStyleSheet(
            "QTabBar::tab { padding: 4px 10px; font-size: 11px; }"
        )

        self.thumb_panel = ThumbnailPanel()
        # 이전에는 setFixedWidth(190)라 스플리터 손잡이를 드래그해도 폭이 바뀌지
        # 않았다(최소/최대 폭이 둘 다 190으로 고정돼 있어 스플리터가 크기 변경
        # 요청을 무시함) — 드래그해도 반응이 없거나, 스플리터 내부 크기 계산과
        # 위젯의 고정 폭이 어긋나면서 다시 그려질 때 잠깐 비어 보이는 원인이었다.
        # 최소/최대 폭만 두고 고정 폭은 없애 실제로 리사이즈 가능하게 한다.
        self.thumb_panel.page_activated.connect(self._on_thumb_page_activated)
        self.thumb_panel.selection_changed.connect(self._on_thumb_selection_changed)
        self.thumb_panel.context_menu_requested.connect(self._show_thumb_context_menu)
        self.thumb_panel.pages_reordered.connect(self._on_pages_reordered)
        self.thumb_panel.width_changed.connect(self._on_thumb_panel_width_changed)
        self.left_panel.addTab(self.thumb_panel, "썸네일")

        self.toc_panel = TocPanel()
        self.toc_panel.page_activated.connect(self.go_to_page)
        self.left_panel.addTab(self.toc_panel, "목차")

        self.annotations_panel = AnnotationsPanel()
        self.annotations_panel.page_activated.connect(self.go_to_page)
        self.annotations_panel.delete_requested.connect(self._delete_annotations)
        self.left_panel.addTab(self.annotations_panel, "주석")

        self.left_panel.setMinimumWidth(120)
        self.left_panel.setMaximumWidth(500)
        # 탭 줄 오른쪽 끝에 작은 'x' 버튼을 넣어, 리본까지 안 가도 바로 패널을
        # 닫을 수 있게 한다(QTabWidget.setCornerWidget이 탭 줄 안쪽에 위젯을
        # 붙여주는 표준적인 방법이라 이걸 씀). 다시 열려면 보기 탭의 "썸네일/목차
        # 패널" 버튼을 쓴다 — _toggle_left_panel()이 그 버튼과 상태를 맞춰준다.
        close_left_panel_btn = QToolButton()
        close_left_panel_btn.setIcon(get_icon("close_panel"))
        close_left_panel_btn.setAutoRaise(True)
        close_left_panel_btn.setToolTip("패널 닫기(보기 탭의 '썸네일/목차 패널' 버튼으로 다시 열 수 있습니다)")
        close_left_panel_btn.clicked.connect(self._toggle_left_panel)
        self.left_panel.setCornerWidget(close_left_panel_btn, Qt.TopRightCorner)
        splitter.addWidget(self.left_panel)

        # 뷰어 위에 찾기 바(Ctrl+F)를 올릴 수 있도록 컨테이너로 한 번 감싼다.
        self.viewer_container = viewer_container = QWidget()
        viewer_layout = QVBoxLayout(viewer_container)
        viewer_layout.setContentsMargins(0, 0, 0, 0)
        viewer_layout.setSpacing(0)

        self.find_bar = FindBar()
        self.find_bar.search_changed.connect(self._on_find_text_changed)
        self.find_bar.next_requested.connect(self._find_next)
        self.find_bar.prev_requested.connect(self._find_prev)
        self.find_bar.closed.connect(self._close_find_bar)
        viewer_layout.addWidget(self.find_bar)

        self.viewer = PageViewer()
        self.viewer.label.mouse_pressed.connect(self._on_viewer_mouse_press)
        self.viewer.label.mouse_moved.connect(self._on_viewer_mouse_move)
        self.viewer.label.mouse_released.connect(self._on_viewer_mouse_release)
        # 페이지다운/업 키 · 마우스 스크롤로 다음/이전 페이지 이동 (뷰어가 스크롤
        # 위치를 보고 판단 — 자세한 조건은 PageViewer 클래스 설명 참고).
        self.viewer.next_page_requested.connect(self.next_page)
        self.viewer.prev_page_requested.connect(self.prev_page)
        self.viewer.zoom_requested.connect(self._on_viewer_zoom_requested)
        self.viewer.label.context_menu_requested.connect(self._show_viewer_context_menu)
        self.viewer.escape_pressed.connect(self._on_viewer_escape)
        viewer_layout.addWidget(self.viewer, 1)

        # "구성" 탭용 전체 페이지 격자 보기 컨테이너. thumb_panel을 그대로 옮겨와
        # 채우므로(자세한 내용은 _enter_organize_view() 참고) 여기서는 빈 툴바 +
        # 자리만 마련해둔다.
        self.organize_view = QWidget()
        self._organize_layout = QVBoxLayout(self.organize_view)
        self._organize_layout.setContentsMargins(0, 0, 0, 0)
        self._organize_layout.setSpacing(0)
        organize_toolbar = QWidget()
        organize_toolbar.setStyleSheet("background:#fafafa; border-bottom:1px solid #d9d9d9;")
        organize_toolbar_layout = QHBoxLayout(organize_toolbar)
        organize_toolbar_layout.setContentsMargins(10, 6, 10, 6)
        organize_hint = QLabel(
            "페이지를 드래그해 순서를 바꾸거나, 우클릭으로 회전/삭제/추출/이미지로 "
            "내보내기/잘라내기·붙여넣기를 할 수 있습니다."
        )
        # 줄바꿈 없이 두면 이 라벨의 최소 너비가 문장 전체 길이만큼 잡혀서, 이 라벨을
        # 담은 organize_view가 main_content_stack의 최소 크기를 밀어올리고, 그 여파로
        # 스플리터가 좌측 썸네일 패널 쪽 공간을 억지로 줄여버리는 문제가 있었다
        # (QStackedWidget의 최소 크기 힌트는 보이지 않는 페이지까지 포함해 계산됨).
        organize_hint.setWordWrap(True)
        organize_hint.setStyleSheet("color:#666; font-size:12px;")
        organize_toolbar_layout.addWidget(organize_hint)
        organize_toolbar_layout.addStretch(1)
        btn_exit_organize = QPushButton("일반 보기로 돌아가기")
        btn_exit_organize.clicked.connect(lambda: self.ribbon.set_active(self._last_non_organize_tab))
        organize_toolbar_layout.addWidget(btn_exit_organize)
        self._organize_layout.addWidget(organize_toolbar)

        self.main_content_stack = QStackedWidget()
        self.main_content_stack.addWidget(viewer_container)
        self.main_content_stack.addWidget(self.organize_view)
        splitter.addWidget(self.main_content_stack)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        # 드래그로 썸네일 패널을 완전히 0폭까지 접어버릴 수 없게 한다(스플리터
        # 기본 동작은 collapsible=True라, 살짝만 세게 드래그해도 패널이 통째로
        # 사라져 버렸다 — 사용자가 보고한 "드래그하면 사라지는 현상"의 원인). 접고
        # 펴는 건 대신 _toggle_left_panel()의 명시적인 버튼으로만 하게 한다.
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        splitter.setSizes([190, 900])
        self.main_splitter = splitter
        self._left_panel_prev_sizes: list[int] | None = None

        outer.addWidget(splitter, 1)
        self.viewer.show_empty()

        QShortcut(QKeySequence.Find, self, activated=self._open_find_bar)  # Ctrl+F

        self._build_status_bar()

    def _build_status_bar(self) -> None:
        status = QStatusBar()
        self.setStatusBar(status)

        nav_widget = QWidget()
        nav_layout = QHBoxLayout(nav_widget)
        nav_layout.setContentsMargins(4, 0, 4, 0)

        self.prev_btn = QToolButton()
        self.prev_btn.setText("◀")
        self.prev_btn.clicked.connect(self.prev_page)
        nav_layout.addWidget(self.prev_btn)

        self.page_edit = QLineEdit("0")
        self.page_edit.setFixedWidth(40)
        self.page_edit.setAlignment(Qt.AlignCenter)
        self.page_edit.editingFinished.connect(self._on_page_edit_finished)
        nav_layout.addWidget(self.page_edit)

        self.page_total_label = QLabel("/ 0")
        nav_layout.addWidget(self.page_total_label)

        self.next_btn = QToolButton()
        self.next_btn.setText("▶")
        self.next_btn.clicked.connect(self.next_page)
        nav_layout.addWidget(self.next_btn)

        status.addWidget(nav_widget)

        self.tool_hint_label = QLabel("")
        self.tool_hint_label.setStyleSheet("color:#d0271d; font-size:12px; padding-left:12px;")
        status.addWidget(self.tool_hint_label, 1)

        zoom_widget = QWidget()
        zoom_layout = QHBoxLayout(zoom_widget)
        zoom_layout.setContentsMargins(4, 0, 4, 0)

        zoom_out_btn = QToolButton()
        zoom_out_btn.setText("－")
        zoom_out_btn.clicked.connect(self.zoom_out)
        zoom_layout.addWidget(zoom_out_btn)

        self.zoom_label = QLabel("120%")
        self.zoom_label.setFixedWidth(48)
        self.zoom_label.setAlignment(Qt.AlignCenter)
        zoom_layout.addWidget(self.zoom_label)

        zoom_in_btn = QToolButton()
        zoom_in_btn.setText("＋")
        zoom_in_btn.clicked.connect(self.zoom_in)
        zoom_layout.addWidget(zoom_in_btn)

        fit_width_btn = QToolButton()
        fit_width_btn.setText("폭 맞춤")
        fit_width_btn.clicked.connect(self.fit_width)
        zoom_layout.addWidget(fit_width_btn)

        fit_page_btn = QToolButton()
        fit_page_btn.setText("페이지 맞춤")
        fit_page_btn.clicked.connect(self.fit_page)
        zoom_layout.addWidget(fit_page_btn)

        # "페이지 맞춤" 오른편의 페이지 표시 방식 선택기 — 리본 "보기" 탭에 있는
        # 4가지 모드(단일/두 페이지 x 보기/스크롤링)를 상태바에서도 바로 고를 수
        # 있게 한다(자주 바꾸는 설정인데 리본 탭을 옮겨가며 찾기엔 번거로워서).
        self.view_mode_btn = QToolButton()
        self.view_mode_btn.setPopupMode(QToolButton.InstantPopup)
        self.view_mode_btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
        view_menu = QMenu(self.view_mode_btn)
        view_mode_group = QActionGroup(self)
        view_mode_group.setExclusive(True)
        self._view_mode_actions: dict[str, "QAction"] = {}
        for key, label in _VIEW_MODE_LABELS.items():
            act = view_menu.addAction(label)
            act.setCheckable(True)
            view_mode_group.addAction(act)
            act.triggered.connect(lambda checked=False, k=key: self._set_view_mode(k))
            self._view_mode_actions[key] = act
        self.view_mode_btn.setMenu(view_menu)
        zoom_layout.addWidget(self.view_mode_btn)

        # 편집 활성화 토글 — 꺼져 있으면(기본값) 마우스로는 텍스트/이미지를 "선택"만
        # 할 수 있고(다른 프로그램에 복사용), 주석/이미지/텍스트 편집 같은 실제 편집
        # 기능은 이 토글을 켜야 쓸 수 있다. 알PDF 등 다른 뷰어의 "편집 사용" 버튼과
        # 같은 취지 — 그냥 보거나 내용을 복사만 하려는 사람이 실수로 문서를 바꾸는
        # 일을 막기 위함.
        self.btn_edit_mode = QToolButton()
        self.btn_edit_mode.setCheckable(True)
        self.btn_edit_mode.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn_edit_mode.clicked.connect(lambda: self._set_edit_mode(not self._edit_mode_enabled))
        status.addPermanentWidget(self.btn_edit_mode)

        # "편집 잠금" 오른편의 선택 모드 선택기 — 기본(도구 없음) 상태에서 드래그가
        # 무엇을 고를지 정한다: 자동(기존 동작) / 텍스트 전용 / 그림 전용 / 영역(화면에
        # 보이는 대로 사각형을 캡처해 이미지로 복사·저장).
        self.btn_selection_mode = QToolButton()
        self.btn_selection_mode.setPopupMode(QToolButton.InstantPopup)
        self.btn_selection_mode.setToolButtonStyle(Qt.ToolButtonTextOnly)
        selection_menu = QMenu(self.btn_selection_mode)
        selection_mode_group = QActionGroup(self)
        selection_mode_group.setExclusive(True)
        self._selection_mode_actions: dict[str, "QAction"] = {}
        selection_tooltips = {
            "auto": "이미지 위는 이미지 선택, 그 외에는 텍스트 선택(기본값)",
            "text": "항상 텍스트만 드래그로 선택(이미지 위를 클릭해도 밑에 있는 글자를 선택)",
            "image": "항상 이미지만 선택(텍스트는 선택되지 않음)",
            "region": "화면에 보이는 대로 사각형을 드래그로 지정해 이미지로 캡처 (Ctrl+C로 복사, 우클릭으로 파일 저장)",
        }
        for key, label in _SELECTION_MODE_LABELS.items():
            act = selection_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(key == self._selection_mode)
            act.setToolTip(selection_tooltips[key])
            selection_mode_group.addAction(act)
            act.triggered.connect(lambda checked=False, k=key: self._set_selection_mode(k))
            self._selection_mode_actions[key] = act
        self.btn_selection_mode.setMenu(selection_menu)
        self.btn_selection_mode.setText(f"선택: {_SELECTION_MODE_LABELS[self._selection_mode]}")
        status.addPermanentWidget(self.btn_selection_mode)

        status.addPermanentWidget(zoom_widget)
        self._set_edit_mode(False)  # 버튼 아이콘/문구 초기화(위젯이 다 만들어진 뒤에 호출)
        self._set_view_mode(self.view_mode)  # 상태바 선택기 문구/체크 초기화(리본 버튼은 아직 없어도 안전)

    def _build_ribbon(self) -> None:
        # ---------------- 홈 ----------------
        home = self.ribbon.add_tab("홈")
        g_file = home.add_group("파일")
        btn_open = g_file.add_button("열기", tooltip="PDF 파일 열기", icon=get_icon("open"))
        btn_open.clicked.connect(self.open_file)
        self.btn_recent = g_file.add_button("최근 파일", tooltip="최근에 연 PDF 목록", icon=get_icon("recent"))
        self.btn_recent.clicked.connect(self._show_recent_files_menu)
        self.btn_save = g_file.add_button("저장", tooltip="저장", icon=get_icon("save"))
        self.btn_save.clicked.connect(self.save_file)
        self.btn_save_as = g_file.add_button(
            "다른 이름으로\n저장", tooltip="다른 이름으로 저장", icon=get_icon("save_as")
        )
        self.btn_save_as.clicked.connect(self.save_file_as)
        self.btn_print = g_file.add_button("인쇄", tooltip="프린터로 인쇄", icon=get_icon("print"))
        self.btn_print.clicked.connect(self.print_file)

        g_undo = home.add_group("실행 취소")
        self.btn_undo = g_undo.add_button("실행 취소", tooltip="마지막 작업을 취소 (Ctrl+Z)", icon=get_icon("undo"))
        self.btn_undo.clicked.connect(self.undo)
        self.btn_undo.setEnabled(False)
        self.btn_redo = g_undo.add_button("다시 실행", tooltip="취소한 작업을 다시 실행 (Ctrl+Y)", icon=get_icon("redo"))
        self.btn_redo.clicked.connect(self.redo)
        self.btn_redo.setEnabled(False)

        g_doc = home.add_group("문서")
        btn_merge = g_doc.add_button("병합", tooltip="여러 PDF를 하나로 병합", icon=get_icon("merge"))
        btn_merge.clicked.connect(self.merge_files)
        self.btn_split = g_doc.add_button("분할", tooltip="PDF를 여러 파일로 분할", icon=get_icon("split"))
        self.btn_split.clicked.connect(self.split_file)
        self.btn_shrink = g_doc.add_button(
            "용량 줄이기", tooltip="이미지/여유 데이터를 정리해 더 작은 PDF로 저장", icon=get_icon("shrink")
        )
        self.btn_shrink.clicked.connect(self.shrink_file)

        # ---------------- 편집 ----------------
        edit = self.ribbon.add_tab("편집")
        g_page = edit.add_group("페이지")
        self.btn_rotate_l = g_page.add_button(
            "왼쪽 회전", tooltip="선택 페이지를 왼쪽으로 90도 회전", icon=get_icon("rotate_left")
        )
        self.btn_rotate_l.clicked.connect(lambda: self.rotate_pages(-90))
        self.btn_rotate_r = g_page.add_button(
            "오른쪽 회전", tooltip="선택 페이지를 오른쪽으로 90도 회전", icon=get_icon("rotate_right")
        )
        self.btn_rotate_r.clicked.connect(lambda: self.rotate_pages(90))
        self.btn_delete = g_page.add_button(
            "페이지 삭제", tooltip="선택 페이지 삭제", icon=get_icon("page_delete")
        )
        self.btn_delete.clicked.connect(self.delete_selected_pages)
        self.btn_insert = g_page.add_button(
            "페이지 삽입", tooltip="다른 PDF의 페이지 삽입", icon=get_icon("page_insert")
        )
        self.btn_insert.clicked.connect(self.insert_pdf)
        self.btn_page_number = g_page.add_button(
            "페이지 번호", tooltip="모든 페이지에 페이지 번호(머리글/꼬리글) 일괄 삽입", icon=get_icon("page_number")
        )
        self.btn_page_number.clicked.connect(self.add_page_numbers)

        g_watermark = edit.add_group("꾸미기")
        self.btn_watermark = g_watermark.add_button(
            "워터마크", tooltip="텍스트 워터마크 추가", icon=get_icon("watermark")
        )
        self.btn_watermark.clicked.connect(self.add_watermark)

        # ---------------- 이미지 편집 (Phase 3 + 선택/크기조절) ----------------
        g_image = edit.add_group("이미지")
        self.btn_tool_image_insert = g_image.add_button(
            "이미지 삽입", tooltip="드래그한 영역에 새 이미지 파일 삽입", icon=get_icon("image_insert")
        )
        self.btn_tool_image_insert.setCheckable(True)
        self.btn_tool_image_insert.clicked.connect(lambda: self._toggle_tool("image_insert"))
        self.btn_tool_image_select = g_image.add_button(
            "이미지 선택",
            tooltip="이미지를 클릭해 선택 — 모서리 손잡이로 크기 조절, 안쪽 드래그로 이동",
            icon=get_icon("image_select"),
        )
        self.btn_tool_image_select.setCheckable(True)
        self.btn_tool_image_select.clicked.connect(lambda: self._toggle_tool("image_select"))
        self.btn_image_resize = g_image.add_button(
            "크기 직접\n입력",
            tooltip="선택한 이미지의 가로/세로를 숫자로 정확히 입력",
            icon=get_icon("image_resize"),
        )
        self.btn_image_resize.clicked.connect(self.resize_selected_image_dialog)
        self.btn_image_replace = g_image.add_button(
            "선택 항목\n교체",
            tooltip="선택한 이미지를 다른 이미지 파일로 교체",
            icon=get_icon("image_replace"),
        )
        self.btn_image_replace.clicked.connect(self.replace_selected_image)
        self.btn_image_delete = g_image.add_button(
            "선택 항목\n삭제",
            tooltip="선택한 이미지를 삭제",
            icon=get_icon("image_delete"),
        )
        self.btn_image_delete.clicked.connect(self.delete_selected_image)
        self.btn_tool_image_off = g_image.add_button(
            "선택 모드로",
            tooltip="이미지 도구를 끄고 일반 선택 모드로 돌아가기",
            icon=get_icon("select_mode"),
        )
        self.btn_tool_image_off.clicked.connect(lambda: self._set_active_tool(None))

        g_content = edit.add_group("콘텐츠")
        self.btn_tool_text_edit = g_content.add_button(
            "텍스트 편집",
            tooltip="클릭한 텍스트를 수정 (오버레이 방식 — 완벽한 원본 재현은 보장되지 않음)",
            icon=get_icon("text_edit"),
        )
        self.btn_tool_text_edit.setCheckable(True)
        self.btn_tool_text_edit.clicked.connect(lambda: self._toggle_tool("text_edit"))

        # ---------------- 주석 (Phase 2) ----------------
        annot = self.ribbon.add_tab("주석")
        g_mark = annot.add_group("표시")
        self.btn_tool_highlight = g_mark.add_button(
            "하이라이트", tooltip="드래그한 영역에 하이라이트 표시", icon=get_icon("highlight")
        )
        self.btn_tool_highlight.setCheckable(True)
        self.btn_tool_highlight.clicked.connect(lambda: self._toggle_tool("highlight"))
        self.btn_tool_note = g_mark.add_button(
            "메모", tooltip="클릭한 위치에 메모 추가", icon=get_icon("note")
        )
        self.btn_tool_note.setCheckable(True)
        self.btn_tool_note.clicked.connect(lambda: self._toggle_tool("note"))
        self.btn_tool_stamp = g_mark.add_button(
            "도장", tooltip="도장 종류를 고른 뒤 클릭한 위치에 찍기", icon=get_icon("stamp")
        )
        self.btn_tool_stamp.setCheckable(True)
        self.btn_tool_stamp.clicked.connect(lambda: self._toggle_tool("stamp"))
        self.btn_tool_redact = g_mark.add_button(
            "검게 칠하기",
            tooltip="드래그한 영역을 영구적으로 지우고 검게 칠함(하이라이트와 달리 되돌릴 수 없음 — 실행 취소만 가능)",
            icon=get_icon("redact"),
        )
        self.btn_tool_redact.setCheckable(True)
        self.btn_tool_redact.clicked.connect(lambda: self._toggle_tool("redact"))

        g_sign = annot.add_group("서명")
        self.btn_tool_signature = g_sign.add_button(
            "서명 시작", tooltip="마우스로 서명을 그리는 모드 시작", icon=get_icon("signature")
        )
        self.btn_tool_signature.setCheckable(True)
        self.btn_tool_signature.clicked.connect(lambda: self._toggle_tool("signature"))
        self.btn_sign_commit = g_sign.add_button(
            "서명 완료", tooltip="그린 서명을 페이지에 반영", icon=get_icon("signature_commit")
        )
        self.btn_sign_commit.clicked.connect(self._commit_signature)
        self.btn_sign_cancel = g_sign.add_button(
            "서명 취소", tooltip="그리고 있던 서명 지우기", icon=get_icon("signature_cancel")
        )
        self.btn_sign_cancel.clicked.connect(self._cancel_signature)

        g_tool_off = annot.add_group("도구")
        self.btn_tool_off = g_tool_off.add_button(
            "선택 모드로",
            tooltip="주석 도구를 끄고 일반 선택 모드로 돌아가기",
            icon=get_icon("select_mode"),
        )
        self.btn_tool_off.clicked.connect(lambda: self._set_active_tool(None))

        self._annotation_tool_buttons = {
            "highlight": self.btn_tool_highlight,
            "note": self.btn_tool_note,
            "stamp": self.btn_tool_stamp,
            "redact": self.btn_tool_redact,
            "signature": self.btn_tool_signature,
            "image_insert": self.btn_tool_image_insert,
            "image_select": self.btn_tool_image_select,
            "text_edit": self.btn_tool_text_edit,
        }

        # ---------------- 변환 (Phase 2.5) ----------------
        convert = self.ribbon.add_tab("변환")
        g_convert = convert.add_group("내보내기")
        self.btn_export_docx = g_convert.add_button(
            "Word(.docx)로",
            tooltip="편집 가능한 Word 문서로 변환 (텍스트/레이아웃 재구성)",
            icon=get_icon("export_docx"),
        )
        self.btn_export_docx.clicked.connect(self.export_to_docx)
        self.btn_export_pptx = g_convert.add_button(
            "PowerPoint(.pptx)로",
            tooltip="각 페이지를 슬라이드 1장으로 — 원본 모양 그대로 변환",
            icon=get_icon("export_pptx"),
        )
        self.btn_export_pptx.clicked.connect(self.export_to_pptx)
        self.btn_export_hwpx = g_convert.add_button(
            "한글(.hwpx)로",
            tooltip="편집 가능한 한글 문서로 변환 (텍스트만 — 이미지는 아직 미지원, 한글 미설치 PC에서도 동작)",
            icon=get_icon("export_docx"),
        )
        self.btn_export_hwpx.clicked.connect(self.export_to_hwpx)

        g_make = convert.add_group("만들기")
        btn_images_to_pdf = g_make.add_button(
            "이미지 → PDF",
            tooltip="이미지 파일 여러 장을 골라 한 쪽씩 담은 새 PDF로 만들기",
            icon=get_icon("image_to_pdf"),
        )
        btn_images_to_pdf.clicked.connect(self.images_to_pdf_dialog)
        self.btn_pdf_to_images = g_make.add_button(
            "PDF → 이미지",
            tooltip="문서의 모든 페이지를 PNG/JPG 이미지로 저장(형식·해상도 선택 가능)",
            icon=get_icon("export_image"),
        )
        self.btn_pdf_to_images.clicked.connect(self.convert_to_images)

        # ---------------- 보기 ----------------
        view = self.ribbon.add_tab("보기")
        g_zoom = view.add_group("확대/축소")
        b_zi = g_zoom.add_button("확대", icon=get_icon("zoom_in"))
        b_zi.clicked.connect(self.zoom_in)
        b_zo = g_zoom.add_button("축소", icon=get_icon("zoom_out"))
        b_zo.clicked.connect(self.zoom_out)
        b_fw = g_zoom.add_button("폭 맞춤", icon=get_icon("fit_width"))
        b_fw.clicked.connect(self.fit_width)
        b_fp = g_zoom.add_button("페이지 맞춤", icon=get_icon("fit_page"))
        b_fp.clicked.connect(self.fit_page)

        g_panel = view.add_group("패널")
        self.btn_toggle_left_panel = g_panel.add_button(
            "썸네일/목차\n패널",
            tooltip="좌측 패널(썸네일/목차/주석)을 접었다 펼치기",
            icon=get_icon("panel_toggle"),
        )
        self.btn_toggle_left_panel.setCheckable(True)
        self.btn_toggle_left_panel.setChecked(True)
        self.btn_toggle_left_panel.clicked.connect(self._toggle_left_panel)
        btn_find = g_panel.add_button(
            "찾기", tooltip="문서 전체에서 텍스트 찾기 (Ctrl+F)", icon=get_icon("search")
        )
        btn_find.clicked.connect(self._open_find_bar)

        g_page_display = view.add_group("페이지 표시")
        btn_single = g_page_display.add_button(
            "단일 페이지\n보기",
            tooltip="한 번에 한 페이지만, 스크롤로 다음 페이지 넘어가지 않음",
            icon=get_icon("view_single"),
        )
        btn_single.setCheckable(True)
        btn_single.clicked.connect(lambda: self._set_view_mode("single"))
        btn_single_scroll = g_page_display.add_button(
            "단일 페이지\n스크롤링",
            tooltip="한 번에 한 페이지, 페이지 경계에서 휠로 다음 페이지로 이동",
            icon=get_icon("view_single_scroll"),
        )
        btn_single_scroll.setCheckable(True)
        btn_single_scroll.clicked.connect(lambda: self._set_view_mode("single_scroll"))
        btn_two = g_page_display.add_button(
            "두 페이지\n보기",
            tooltip="두 페이지를 나란히, 스크롤로 다음 페이지 넘어가지 않음",
            icon=get_icon("view_two"),
        )
        btn_two.setCheckable(True)
        btn_two.clicked.connect(lambda: self._set_view_mode("two"))
        btn_two_scroll = g_page_display.add_button(
            "두 페이지\n스크롤링",
            tooltip="두 페이지를 나란히, 페이지 경계에서 휠로 다음 두 페이지로 이동",
            icon=get_icon("view_two_scroll"),
        )
        btn_two_scroll.setCheckable(True)
        btn_two_scroll.clicked.connect(lambda: self._set_view_mode("two_scroll"))
        self._view_mode_buttons = {
            "single": btn_single,
            "single_scroll": btn_single_scroll,
            "two": btn_two,
            "two_scroll": btn_two_scroll,
        }
        self._view_mode_buttons[self.view_mode].setChecked(True)

        g_present = view.add_group("프레젠테이션")
        btn_fullscreen = g_present.add_button(
            "전체 화면",
            tooltip="리본/패널을 모두 숨기고 페이지를 화면 가득 채워 봅니다(F11로도 켜고 끌 수 있음). Esc로 종료",
            icon=get_icon("fullscreen"),
        )
        btn_fullscreen.clicked.connect(self._enter_presentation_mode)

        # ---------------- 구성 ----------------
        organize = self.ribbon.add_tab("구성")
        g_org = organize.add_group("페이지 구성")
        b_org_del = g_org.add_button("페이지 삭제", icon=get_icon("page_delete"))
        b_org_del.clicked.connect(self.delete_selected_pages)
        b_org_extract = g_org.add_button("페이지 추출\n(분할)", icon=get_icon("split"))
        b_org_extract.clicked.connect(self.split_file)
        b_org_insert = g_org.add_button("페이지 삽입\n(병합)", icon=get_icon("page_insert"))
        b_org_insert.clicked.connect(self.insert_pdf)

        # ---------------- 도구 ----------------
        tools = self.ribbon.add_tab("도구")
        g_batch = tools.add_group("일괄 처리")
        btn_batch = g_batch.add_button(
            "여러 파일에\n한 번에 적용",
            tooltip="여러 PDF 파일을 골라 워터마크/쪽번호/회전 중 하나를 한 번에 적용",
            icon=get_icon("batch"),
        )
        btn_batch.clicked.connect(self.open_batch_dialog)

        g_tools = tools.add_group("문서 도구")
        btn_ocr = g_tools.add_button(
            "OCR\n(텍스트 인식)",
            tooltip="스캔한 이미지처럼 텍스트가 없는 PDF에서 글자를 인식해 검색·복사가 되게 만들기 "
            "(Tesseract-OCR 엔진이 설치돼 있어야 동작)",
            icon=get_icon("ocr"),
        )
        btn_ocr.clicked.connect(self.open_ocr_dialog)
        btn_compare = g_tools.add_button(
            "PDF 비교", tooltip="PDF 두 개를 페이지별 텍스트로 비교", icon=get_icon("compare")
        )
        btn_compare.clicked.connect(self.open_compare_dialog)
        self.btn_translate = g_tools.add_button(
            "번역",
            tooltip="선택한 텍스트를 구글 번역(비공식)으로 번역해서 보여주기 — 인터넷 연결 필요",
            icon=get_icon("translate"),
        )
        self.btn_translate.clicked.connect(self.open_translate_dialog)

        # ---------------- 양식 (Phase 2) ----------------
        form = self.ribbon.add_tab("양식")
        g_form = form.add_group("양식")
        self.btn_form_fields = g_form.add_button(
            "필드 채우기", tooltip="PDF 안의 입력 필드 값을 채워 넣기", icon=get_icon("form")
        )
        self.btn_form_fields.clicked.connect(self.open_form_fields)

        # ---------------- 보안 ----------------
        security = self.ribbon.add_tab("보안")
        g_sec = security.add_group("보호")
        self.btn_encrypt = g_sec.add_button(
            "암호 설정", tooltip="열람 암호를 설정해 새 파일로 저장", icon=get_icon("lock")
        )
        self.btn_encrypt.clicked.connect(self.encrypt_file)
        self.btn_decrypt = g_sec.add_button(
            "암호 해제", tooltip="암호를 제거해 새 파일로 저장", icon=get_icon("unlock")
        )
        self.btn_decrypt.clicked.connect(self.decrypt_file)

        # ---------------- 도움말 ----------------
        help_tab = self.ribbon.add_tab("도움말")
        g_help = help_tab.add_group("정보")
        btn_features = g_help.add_button(
            "주요 기능", tooltip="이 프로그램으로 할 수 있는 일과, 다른 PDF 뷰어에는 없는 기능 둘러보기",
            icon=get_icon("features"),
        )
        btn_features.clicked.connect(self.open_features_dialog)
        btn_about = g_help.add_button(
            "프로그램 정보", tooltip="프로그램 개요, 저작권/라이선스 안내", icon=get_icon("about")
        )
        btn_about.clicked.connect(self.open_about_dialog)

        g_settings = help_tab.add_group("설정")
        btn_settings = g_settings.add_button(
            "환경설정",
            tooltip="저장/내보내기 대화상자가 시작할 기본 폴더 등 불편한 점을 미리 설정",
            icon=get_icon("settings"),
        )
        btn_settings.clicked.connect(self.open_settings_dialog)

        self.ribbon.set_active("편집")

        self._requires_doc_widgets = [
            self.btn_save,
            self.btn_save_as,
            self.btn_print,
            self.btn_split,
            self.btn_rotate_l,
            self.btn_rotate_r,
            self.btn_delete,
            self.btn_insert,
            self.btn_watermark,
            self.btn_tool_image_insert,
            self.btn_tool_image_select,
            self.btn_image_resize,
            self.btn_image_replace,
            self.btn_image_delete,
            self.btn_tool_image_off,
            self.btn_encrypt,
            self.btn_decrypt,
            self.btn_tool_highlight,
            self.btn_tool_note,
            self.btn_tool_stamp,
            self.btn_tool_redact,
            self.btn_tool_signature,
            self.btn_sign_commit,
            self.btn_sign_cancel,
            self.btn_tool_off,
            self.btn_form_fields,
            b_zi,
            b_zo,
            b_fw,
            b_fp,
            btn_fullscreen,
            b_org_del,
            b_org_extract,
            b_org_insert,
            self.btn_export_docx,
            self.btn_export_pptx,
            self.btn_export_hwpx,
            self.btn_pdf_to_images,
            self.btn_shrink,
            self.btn_page_number,
            self.btn_tool_text_edit,
            self.btn_translate,
        ]

        # 실제로 문서 "내용"을 바꾸는 버튼들 — 편집이 활성화돼야만 쓸 수 있게 한다.
        # 저장/인쇄/병합/분할/변환/암호화 등은 새 파일을 만들거나 현재 열린 문서
        # 자체는 건드리지 않으므로 여기 포함하지 않는다.
        self._edit_gated_widgets = {
            self.btn_watermark,
            self.btn_rotate_l,
            self.btn_rotate_r,
            self.btn_delete,
            self.btn_insert,
            self.btn_page_number,
            self.btn_form_fields,
            self.btn_tool_image_insert,
            self.btn_tool_image_select,
            self.btn_image_resize,
            self.btn_image_replace,
            self.btn_image_delete,
            self.btn_tool_highlight,
            self.btn_tool_note,
            self.btn_tool_stamp,
            self.btn_tool_redact,
            self.btn_tool_signature,
            self.btn_sign_commit,
            self.btn_sign_cancel,
            self.btn_tool_text_edit,
            b_org_del,
            b_org_insert,
        }

    # ------------------------------------------------------------------
    # 상태 갱신
    # ------------------------------------------------------------------
    def _update_ui_state(self) -> None:
        has_doc = self.pdf is not None
        for w in self._requires_doc_widgets:
            if w in self._edit_gated_widgets:
                w.setEnabled(has_doc and self._edit_mode_enabled)
            else:
                w.setEnabled(has_doc)
        self.prev_btn.setEnabled(has_doc)
        self.next_btn.setEnabled(has_doc)
        self.page_edit.setEnabled(has_doc)
        if hasattr(self, "btn_edit_mode"):
            self.btn_edit_mode.setEnabled(has_doc)

    def _set_edit_mode(self, enabled: bool) -> None:
        self._edit_mode_enabled = enabled
        self.btn_edit_mode.setChecked(enabled)
        if enabled:
            self.btn_edit_mode.setText("편집 활성화됨")
            self.btn_edit_mode.setIcon(get_icon("unlock"))
            self.btn_edit_mode.setToolTip("클릭하면 편집을 잠급니다(보기/선택/복사만 가능)")
        else:
            self.btn_edit_mode.setText("편집 잠금(보기 전용)")
            self.btn_edit_mode.setIcon(get_icon("lock"))
            self.btn_edit_mode.setToolTip(
                "클릭하면 편집 기능(주석/이미지/텍스트 편집 등)을 켭니다.\n"
                "꺼진 상태에서는 텍스트/이미지를 선택해 복사만 할 수 있습니다."
            )
            # 편집을 끄는 순간 켜져 있던 도구가 있으면 끄고 기본 선택 모드로 되돌린다.
            self._set_active_tool(None)
        self._update_ui_state()

    def _update_status_bar(self) -> None:
        if self.pdf:
            self.page_edit.setText(str(self.current_page + 1))
            self.page_total_label.setText(f"/ {self.pdf.page_count}")
        else:
            self.page_edit.setText("0")
            self.page_total_label.setText("/ 0")
        self.zoom_label.setText(f"{int(self.zoom * 100)}%")

    def _on_thumb_selection_changed(self, indices: list[int]) -> None:
        self.selected_pages = indices

    def _on_thumb_page_activated(self, index: int) -> None:
        """좌측 썸네일 패널에서 페이지를 클릭했을 때 호출된다 — 그 페이지로 이동한다.

        "구성" 격자 보기에서는 아무 것도 하지 않는다: 처음에는 여기서도 그 페이지로
        이동하며 일반 보기로 돌아가게 했었는데, 격자 안에서 페이지를 그냥 훑어보거나
        (드래그 재정렬을 위해) 선택만 하려 해도 클릭할 때마다 일반 보기로 튕겨나가서
        불편하다는 피드백을 받았다. "구성" 화면 위쪽에 이미 명시적인 "일반 보기로
        돌아가기" 버튼이 있으므로, 클릭으로 암묵적으로 나가는 동작은 없앴다."""
        if self._organize_view_active:
            return
        self.go_to_page(index)

    # ------------------------------------------------------------------
    # 실행 취소 / 다시 실행
    # ------------------------------------------------------------------
    def _push_undo_snapshot(self) -> None:
        """내용을 바꾸는 작업 직전에 호출해서 '되돌아갈 상태'를 저장한다.
        새 변경이 생기면 다시 실행(redo) 목록은 의미가 없어지므로 비운다.

        거의 모든 편집 기능이 실제 변경 전에 이 메서드를 호출하므로, "저장하지
        않은 변경이 있다"는 표시(_mark_dirty)도 여기서 한 번에 처리한다 — 편집
        기능마다 따로 dirty 처리를 추가할 필요가 없다. 다만 이 시점엔 아직 실제
        작업이 성공했는지 모르므로(스냅샷은 성공했지만 뒤이은 작업이 실패할 수
        있음), 실패 시 원래 dirty 상태로 되돌릴 수 있게 직전 값을 기억해둔다
        (_pop_undo_snapshot_on_failure 참고)."""
        if not self.pdf:
            return
        try:
            data = self.pdf.snapshot_bytes()
        except Exception:  # noqa: BLE001 - 스냅샷 실패해도 실제 작업은 막지 않음
            return
        self._undo_stack.append(data)
        if len(self._undo_stack) > _MAX_UNDO_STEPS:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._dirty_before_last_push = self.active_doc.dirty if self.active_doc else False
        self._mark_dirty()
        self._update_undo_redo_buttons()

    def _pop_undo_snapshot_on_failure(self) -> None:
        """스냅샷을 찍었는데 실제 작업이 실패한 경우, 아무 변화도 없는 실행취소
        항목이 쌓이지 않도록 방금 찍은 스냅샷을 버리고, dirty 표시도 그 작업
        직전 상태로 되돌린다(실패했으니 실제로는 아무 것도 안 바뀌었으므로)."""
        if self._undo_stack:
            self._undo_stack.pop()
        if self.active_doc:
            self.active_doc.dirty = self._dirty_before_last_push
            self._update_tab_and_window_title()
        self._update_undo_redo_buttons()

    def _update_undo_redo_buttons(self) -> None:
        if hasattr(self, "btn_undo"):
            self.btn_undo.setEnabled(bool(self._undo_stack))
        if hasattr(self, "btn_redo"):
            self.btn_redo.setEnabled(bool(self._redo_stack))

    def undo(self) -> None:
        if not self.pdf or not self._undo_stack:
            return
        try:
            current = self.pdf.snapshot_bytes()
        except Exception:  # noqa: BLE001
            return
        prev = self._undo_stack.pop()
        self._redo_stack.append(current)
        self.pdf.restore_from_bytes(prev)
        self._after_undo_redo()

    def redo(self) -> None:
        if not self.pdf or not self._redo_stack:
            return
        try:
            current = self.pdf.snapshot_bytes()
        except Exception:  # noqa: BLE001
            return
        nxt = self._redo_stack.pop()
        self._undo_stack.append(current)
        self.pdf.restore_from_bytes(nxt)
        self._after_undo_redo()

    def _after_undo_redo(self) -> None:
        # 되돌린 상태의 페이지 수가 줄었을 수 있으니 현재 페이지 인덱스를 보정.
        self.current_page = max(0, min(self.current_page, self.pdf.page_count - 1))
        self.selected_pages = []
        self._selected_image = None
        self._selected_images = []
        self._set_active_tool(None)
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()
        self._update_undo_redo_buttons()
        # 실행 취소/다시 실행 자체도 "저장된 내용과 달라짐"이므로 dirty 표시를
        # 켠다 — 정확히 "저장했던 시점으로 되돌아왔는지"까지는 추적하지 않는다
        # (실행취소 스택에 저장 시점을 표시해두는 정교함까지는 필요하지 않다고
        # 판단; 대부분의 편집기가 이 정도로 단순화한다).
        self._mark_dirty()

    # ------------------------------------------------------------------
    # 문서 열기 / 저장
    # ------------------------------------------------------------------
    def open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "PDF 열기", "", "PDF 파일 (*.pdf)")
        if not path:
            return
        self._load_document(path)

    def _load_document(self, path: str) -> None:
        # 이미 다른 탭에 같은 파일이 열려 있으면 새로 열지 않고 그 탭으로 이동한다.
        existing = self._find_open_tab(path)
        if existing is not None:
            self.doc_tabs.setCurrentIndex(existing)
            self._add_to_recent_files(path)
            return

        try:
            doc = PdfDocument(path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "열기 실패", str(exc))
            return

        while doc.needs_password:
            pw, ok = QInputDialog.getText(
                self,
                "암호 입력",
                f"'{os.path.basename(path)}' 파일은 암호로 보호되어 있습니다.\n암호를 입력하세요.",
                QLineEdit.Password,
            )
            if not ok:
                doc.close()
                return
            if not doc.authenticate(pw):
                QMessageBox.warning(self, "인증 실패", "암호가 올바르지 않습니다. 다시 시도해주세요.")

        self._new_tab_for(doc)  # setCurrentIndex -> _on_tab_changed가 렌더링/상태갱신까지 처리
        self._add_to_recent_files(path)

    # ------------------------------------------------------------------
    # 최근 파일 목록 (QSettings에 경로 목록만 저장 — 내용은 저장하지 않음)
    # ------------------------------------------------------------------
    _MAX_RECENT_FILES = 10

    def _load_recent_files(self) -> list[str]:
        settings = QSettings("PDFEditorLocal", "PDFEditor")
        files = settings.value("recent_files", [])
        if isinstance(files, str):  # 항목이 1개뿐이면 QSettings가 문자열로 돌려줄 때가 있음
            files = [files]
        return list(files or [])

    def _save_recent_files(self, files: list[str]) -> None:
        settings = QSettings("PDFEditorLocal", "PDFEditor")
        settings.setValue("recent_files", files)

    def _add_to_recent_files(self, path: str) -> None:
        path = os.path.abspath(path)
        files = [f for f in self._load_recent_files() if os.path.abspath(f) != path]
        files.insert(0, path)
        self._save_recent_files(files[: self._MAX_RECENT_FILES])

    def _show_recent_files_menu(self) -> None:
        files = self._load_recent_files()
        menu = QMenu(self)
        if not files:
            action = menu.addAction("최근에 연 파일이 없습니다")
            action.setEnabled(False)
        else:
            for path in files:
                action = menu.addAction(os.path.basename(path))
                action.setToolTip(path)
                action.triggered.connect(lambda checked=False, p=path: self._open_recent_file(p))
            menu.addSeparator()
            clear_action = menu.addAction("목록 지우기")
            clear_action.triggered.connect(lambda: self._save_recent_files([]))
        menu.exec(self.btn_recent.mapToGlobal(self.btn_recent.rect().bottomLeft()))

    def _open_recent_file(self, path: str) -> None:
        if not os.path.exists(path):
            QMessageBox.warning(self, "파일 없음", f"파일을 찾을 수 없습니다:\n{path}")
            self._save_recent_files([f for f in self._load_recent_files() if f != path])
            return
        self._load_document(path)

    def save_file(self) -> None:
        if not self.pdf:
            return
        if not self._save_pdf_document(self.pdf):
            return
        if self.active_doc:
            self.active_doc.dirty = False
        self._update_tab_and_window_title()
        QMessageBox.information(self, "저장 완료", "파일이 저장되었습니다.")

    def save_file_as(self) -> None:
        if not self.pdf:
            return
        suggested = self._suggest_save_path(self.pdf.path, self.pdf.path)
        out, _ = QFileDialog.getSaveFileName(self, "다른 이름으로 저장", suggested, "PDF 파일 (*.pdf)")
        if not out:
            return
        if not self._save_pdf_document(self.pdf, out):
            return
        if self.active_doc:
            self.active_doc.dirty = False
        idx = self.doc_tabs.currentIndex()
        if idx >= 0:
            self.doc_tabs.setTabToolTip(idx, out)
        self._update_tab_and_window_title()
        QMessageBox.information(self, "저장 완료", f"'{out}'(으)로 저장되었습니다.")

    # ------------------------------------------------------------------
    # 렌더링 / 탐색
    # ------------------------------------------------------------------
    def _reload_thumbnails(self, zoom: float | None = None) -> None:
        """썸네일 목록 전체를 다시 그린다. 페이지 개수/순서가 바뀌는 편집(회전 여러
        쪽/삭제/삽입/붙여넣기/재정렬/워터마크/쪽번호 등)에서만 쓰고, 한 페이지 내용만
        바뀌는 편집(주석/이미지/텍스트 편집 등)은 훨씬 가벼운 _refresh_single_thumbnail()을
        대신 쓴다 — 안 그러면 편집 한 번마다 문서 전체 페이지를 다시 렌더링하게 되어
        페이지가 많은 문서에서 눈에 띄게 느려진다."""
        if zoom is None:
            zoom = self._thumb_render_zoom
        self.thumb_panel.clear_pages()
        if not self.pdf:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for i in range(self.pdf.page_count):
                png = self.pdf.render_page_png(i, zoom=zoom)
                pix = QPixmap()
                pix.loadFromData(png)
                self.thumb_panel.add_page(i, pix)
        finally:
            QApplication.restoreOverrideCursor()
        self.thumb_panel.select_page(self.current_page)

    def _refresh_single_thumbnail(self, page_index: int) -> None:
        """페이지 개수/순서를 바꾸지 않는 편집(주석 추가, 이미지 삽입/교체/삭제/
        크기조절, 텍스트 편집, 서명 등) 뒤에 호출 — 바뀐 그 페이지의 썸네일 하나만
        다시 렌더링해서 갱신한다."""
        if not self.pdf or not (0 <= page_index < self.pdf.page_count):
            return
        png = self.pdf.render_page_png(page_index, zoom=self._thumb_render_zoom)
        pix = QPixmap()
        pix.loadFromData(png)
        self.thumb_panel.update_page(page_index, pix)

    def _on_thumb_panel_width_changed(self, viewport_width: int) -> None:
        """썸네일 패널 폭이 바뀔 때마다(스플리터 드래그 중에는 매 프레임) 호출된다.
        드래그가 끝나고 잠깐 뒤에 한 번만 실제로 다시 그리도록 디바운스한다 — 매
        픽셀마다 문서 전체 페이지를 다시 렌더링하면 페이지가 많은 문서에서는
        드래그 자체가 버벅인다."""
        self._pending_thumb_viewport_width = viewport_width
        self._thumb_resize_timer.start()

    def _apply_thumb_panel_resize(self) -> None:
        if self._pending_thumb_viewport_width is None:
            return
        if self._organize_view_active:
            # "구성" 보기(격자)에서는 썸네일 크기를 고정으로 쓴다 — 뷰포트 폭을
            # 따라가게 두면(좌측 패널처럼 "폭에 꽉 채우기") 창을 넓힐수록 썸네일
            # 하나하나가 거대해질 뿐 열이 늘어나는 격자 느낌이 안 산다.
            return
        # 스크롤바/좌우 여백을 대략 뺀 값을 썸네일 폭으로 쓴다(add_page()가 이 폭에
        # 맞춰 QPixmap.scaledToWidth()로 다시 스케일한다).
        new_width = max(60, min(360, self._pending_thumb_viewport_width - 16))
        if abs(new_width - self.thumb_panel.thumb_width) < 6:
            return
        self.thumb_panel.set_thumb_width(new_width)
        if not self.pdf:
            return
        self._thumb_render_zoom = self._render_zoom_for_width(new_width)
        self._reload_thumbnails()

    def _render_zoom_for_width(self, width: int) -> float:
        """썸네일을 목표 폭(px)에 어울리는 해상도로 렌더링하기 위한 PyMuPDF 배율을
        계산한다. 페이지 실제 폭(pt) 대비 목표 폭 비율이 기준이며, 너무 낮거나(흐림)
        너무 높은(느림) 배율은 되지 않게 범위를 둔다. 좌측 패널 폭 변경과 "구성"
        격자 보기 진입/이탈 양쪽에서 재사용한다."""
        try:
            page_w, _ = self.pdf.page_size(0)
        except (PdfEngineError, IndexError):
            page_w = 0
        render_zoom = width / page_w if page_w else 0.35
        return max(0.2, min(1.2, render_zoom))

    def _on_ribbon_collapsed_changed(self, collapsed: bool) -> None:
        QSettings("PDFEditorLocal", "PDFEditor").setValue("ribbon_collapsed", collapsed)

    # ------------------------------------------------------------------
    # "구성" 탭 — 전체 페이지 격자 보기
    # ------------------------------------------------------------------
    _ORGANIZE_THUMB_WIDTH = 170

    def _on_ribbon_tab_changed(self, tab_name: str) -> None:
        if tab_name == "구성":
            self._enter_organize_view()
        else:
            self._last_non_organize_tab = tab_name
            self._exit_organize_view()

    def _enter_organize_view(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            self.ribbon.set_active(self._last_non_organize_tab)
            return
        if self._organize_view_active:
            return
        self._organize_view_active = True
        self._pre_organize_thumb_width = self.thumb_panel.thumb_width
        self._pre_organize_render_zoom = self._thumb_render_zoom
        # 좌측 패널 탭에서 썸네일 패널을 떼어 "구성" 컨테이너로 옮긴다 — 같은
        # ThumbnailPanel 인스턴스를 재사용하므로 렌더링/선택/드래그 재정렬 로직이
        # 그대로 이어진다(리본 접힘 상태에서 stack을 플라이아웃으로 옮기는 것과
        # 같은 재부모화 패턴).
        idx = self.left_panel.indexOf(self.thumb_panel)
        if idx != -1:
            self.left_panel.removeTab(idx)
        self.thumb_panel.set_grid_mode(True)
        self.thumb_panel.set_thumb_width(self._ORGANIZE_THUMB_WIDTH)
        self._thumb_render_zoom = self._render_zoom_for_width(self._ORGANIZE_THUMB_WIDTH)
        self._reload_thumbnails()
        self._organize_layout.addWidget(self.thumb_panel)
        # QTabWidget.removeTab()은 위젯이 현재 탭이었을 경우 숨김 상태로 만들어
        # 두는데(다른 탭으로 전환되면서), 레이아웃에 새로 추가한다고 해서 그 숨김이
        # 자동으로 풀리지는 않는다 — 명시적으로 보여야 격자가 실제로 화면에 그려진다.
        self.thumb_panel.show()
        self.main_content_stack.setCurrentWidget(self.organize_view)

    def _exit_organize_view(self) -> None:
        if not self._organize_view_active:
            return
        self._organize_view_active = False
        self._organize_layout.removeWidget(self.thumb_panel)
        self.left_panel.insertTab(0, self.thumb_panel, "썸네일")
        # 탭으로 다시 넣기만 하면 원래 활성 탭(목차/주석)이 그대로 유지돼 썸네일
        # 탭이 보이지 않는 채로 남을 수 있다 — "구성"에서 막 나왔으니 썸네일 탭을
        # 보여주는 쪽이 자연스럽고, QTabWidget이 현재 탭을 바꿔주면서 보이기/숨기기
        # 상태도 알아서 맞춰준다.
        self.left_panel.setCurrentWidget(self.thumb_panel)
        self.thumb_panel.set_grid_mode(False)
        self.thumb_panel.set_thumb_width(self._pre_organize_thumb_width)
        self._thumb_render_zoom = self._pre_organize_render_zoom
        if self.pdf:
            self._reload_thumbnails()
        self.main_content_stack.setCurrentWidget(self.viewer_container)

    # ------------------------------------------------------------------
    # 선택 모드(자동/텍스트/그림/영역) — 상태바 "편집 잠금" 오른쪽 선택기
    # ------------------------------------------------------------------
    def _set_selection_mode(self, mode: str) -> None:
        if mode == self._selection_mode:
            return
        self._selection_mode = mode
        # 모드를 바꾸면 이전 모드에서 만들어둔 선택은 더 이상 의미가 없으므로 정리한다
        # (예: "그림" 모드로 바꿨는데 이전에 골라둔 텍스트 선택이 화면에 남아있으면 혼란).
        self._clear_all_selection()
        self._region_drag_origin = None
        if hasattr(self, "btn_selection_mode"):
            self.btn_selection_mode.setText(f"선택: {_SELECTION_MODE_LABELS[mode]}")
        if hasattr(self, "_selection_mode_actions"):
            for key, act in self._selection_mode_actions.items():
                act.setChecked(key == mode)

    def _clear_region_selection(self) -> None:
        self._region_selection_rect = None
        self._region_selection_pixmap = None
        self.viewer.clear_selection()

    # ------------------------------------------------------------------
    # 좌측 패널(썸네일/목차/주석) 접기/펴기
    # ------------------------------------------------------------------
    def _toggle_left_panel(self) -> None:
        if self.left_panel.isVisible():
            self._left_panel_prev_sizes = self.main_splitter.sizes()
            self.left_panel.setVisible(False)
        else:
            self.left_panel.setVisible(True)
            sizes = self._left_panel_prev_sizes or [190, 900]
            self.main_splitter.setSizes(sizes)
        if hasattr(self, "btn_toggle_left_panel"):
            self.btn_toggle_left_panel.setChecked(self.left_panel.isVisible())

    # ------------------------------------------------------------------
    # 목차(북마크) / 주석 목록 패널 갱신
    # ------------------------------------------------------------------
    def _reload_toc(self) -> None:
        self.toc_panel.set_toc(self.pdf.get_toc() if self.pdf else [])

    def _reload_annotations(self) -> None:
        self.annotations_panel.set_annotations(self.pdf.list_annotations() if self.pdf else [])

    # ------------------------------------------------------------------
    # 전체 문서 검색 (Ctrl+F)
    # ------------------------------------------------------------------
    def _open_find_bar(self) -> None:
        if not self.pdf:
            return
        self.find_bar.show_and_focus()
        if self.find_bar.text():
            self._on_find_text_changed(self.find_bar.text())

    def _close_find_bar(self) -> None:
        self.find_bar.hide()
        self._search_results = []
        self._search_index = -1
        self.viewer.clear_search_highlights()

    def _on_find_text_changed(self, text: str) -> None:
        if not self.pdf or not text.strip():
            self._search_results = []
            self._search_index = -1
            self.find_bar.set_result_count(0, 0)
            self.viewer.clear_search_highlights()
            return
        self._search_results = self.pdf.search_all(text)
        if not self._search_results:
            self._search_index = -1
            self.find_bar.set_result_count(0, 0)
            self.viewer.clear_search_highlights()
            return
        # 검색어를 입력한 시점에 보고 있던 페이지 이후의 첫 결과부터 시작한다
        # (문서 맨 앞으로 안 튀고, 지금 보던 자리와 가까운 결과부터 보여주기 위함).
        self._search_index = 0
        for i, (pno, _r) in enumerate(self._search_results):
            if pno >= self.current_page:
                self._search_index = i
                break
        self._show_current_search_result()

    def _find_next(self) -> None:
        if not self._search_results:
            self._on_find_text_changed(self.find_bar.text())
            return
        self._search_index = (self._search_index + 1) % len(self._search_results)
        self._show_current_search_result()

    def _find_prev(self) -> None:
        if not self._search_results:
            return
        self._search_index = (self._search_index - 1) % len(self._search_results)
        self._show_current_search_result()

    def _show_current_search_result(self) -> None:
        if not (0 <= self._search_index < len(self._search_results)):
            return
        page_index, rect = self._search_results[self._search_index]
        self.find_bar.set_result_count(self._search_index + 1, len(self._search_results))
        if page_index not in {idx for idx, *_rest in self._page_layout}:
            self.go_to_page(page_index)
        label_rect = self._pdf_rect_to_label_rect(page_index, rect)
        if label_rect is not None:
            self.viewer.draw_search_highlights([label_rect])
            self.viewer.scroll_to_rect(label_rect)

    def _pdf_rect_to_label_rect(self, page_index: int, rect: fitz.Rect) -> QRect | None:
        for idx, x0, _w, _h in self._page_layout:
            if idx == page_index:
                return QRect(
                    int(rect.x0 * self.zoom) + x0,
                    int(rect.y0 * self.zoom),
                    int((rect.x1 - rect.x0) * self.zoom),
                    int((rect.y1 - rect.y0) * self.zoom),
                )
        return None

    # 페이지 사이 간격(px) — "두 페이지" 모드에서 두 페이지를 나란히 합성할 때 사용.
    _SPREAD_GAP = 14

    # 기본(도구 없음) 모드에서 클릭 지점이 가장 가까운 단어로부터 이보다(포인트
    # 단위, 확대 배율과 무관) 멀면 "빈 공간을 클릭했다"고 보고 아무 것도 선택하지
    # 않는다 — 이전에는 항상 가장 가까운 단어가 선택돼버려서, 여백을 클릭해도
    # 엉뚱한 텍스트가 선택된 것처럼 보이는 문제가 있었다.
    _EMPTY_CLICK_DISTANCE_PT = 24.0

    # 텍스트 선택 손잡이(물방울 모양)를 클릭했다고 인정할 반경(px, 화면/라벨 좌표
    # 기준 — 확대 배율과 무관하게 항상 같은 크기로 손가락/마우스로 잡기 편해야 함).
    _HANDLE_HIT_RADIUS = 14

    def _render_current_page(self) -> None:
        if not self.pdf or self.pdf.page_count == 0:
            self.viewer.show_empty()
            self._page_layout = []
            self._update_status_bar()
            return
        self.viewer.restore_page_style()
        if self.view_mode in ("two", "two_scroll"):
            pixmap, layout = self._compose_two_page_spread(self.current_page)
        else:
            png = self.pdf.render_page_png(self.current_page, zoom=self.zoom)
            pixmap = QPixmap()
            pixmap.loadFromData(png)
            layout = [(self.current_page, 0, pixmap.width(), pixmap.height())]
        self._page_layout = layout
        self.viewer.show_pixmap(pixmap)
        self._update_status_bar()
        if self._selected_images:
            self._redraw_image_selection()  # show_pixmap()이 이전 선택 표시를 지웠으므로 다시 그림
        if self._text_selections or self._text_selection is not None:
            self._update_text_selection_overlay()

    def _compose_two_page_spread(self, left_index: int) -> tuple[QPixmap, list[tuple[int, int, int, int]]]:
        """현재 페이지와 다음 페이지를 나란히 합성한 QPixmap과, 각 페이지가 합성
        이미지의 어느 x 위치·크기에 그려졌는지 알려주는 레이아웃 정보를 함께 반환한다."""
        png0 = self.pdf.render_page_png(left_index, zoom=self.zoom)
        pm0 = QPixmap()
        pm0.loadFromData(png0)

        pm1 = None
        right_index = left_index + 1
        if right_index < self.pdf.page_count:
            png1 = self.pdf.render_page_png(right_index, zoom=self.zoom)
            pm1 = QPixmap()
            pm1.loadFromData(png1)

        total_w = pm0.width() + (self._SPREAD_GAP + pm1.width() if pm1 else 0)
        total_h = max(pm0.height(), pm1.height() if pm1 else 0)
        composite = QPixmap(total_w, total_h)
        composite.fill(QColor(255, 255, 255))

        painter = QPainter(composite)
        painter.drawPixmap(0, 0, pm0)
        layout = [(left_index, 0, pm0.width(), pm0.height())]
        if pm1 is not None:
            x1 = pm0.width() + self._SPREAD_GAP
            painter.drawPixmap(x1, 0, pm1)
            layout.append((right_index, x1, pm1.width(), pm1.height()))
        painter.end()
        return composite, layout

    def go_to_page(self, index: int) -> None:
        if not self.pdf:
            return
        index = max(0, min(index, self.pdf.page_count - 1))
        self.current_page = index
        self._render_current_page()
        self.thumb_panel.select_page(index)

    def _page_step(self) -> int:
        return 2 if self.view_mode in ("two", "two_scroll") else 1

    def prev_page(self) -> None:
        if self.pdf:
            self.go_to_page(self.current_page - self._page_step())

    def next_page(self) -> None:
        if self.pdf:
            self.go_to_page(self.current_page + self._page_step())

    # ------------------------------------------------------------------
    # 페이지 표시 모드 ("단일/두 페이지" x "보기/스크롤링")
    # ------------------------------------------------------------------
    def _set_view_mode(self, mode: str) -> None:
        self.view_mode = mode
        for name, btn in self._view_mode_buttons.items():
            btn.setChecked(name == mode)
        if hasattr(self, "_view_mode_actions"):
            for name, act in self._view_mode_actions.items():
                act.setChecked(name == mode)
        if hasattr(self, "view_mode_btn"):
            self.view_mode_btn.setText(_VIEW_MODE_LABELS[mode])
        self.viewer.set_continuous_scroll(mode in ("single_scroll", "two_scroll"))
        if self.pdf:
            self._render_current_page()

    # ------------------------------------------------------------------
    # 클릭 좌표 -> (페이지 인덱스, 그 페이지 기준 로컬 좌표) 변환
    # ------------------------------------------------------------------
    def _resolve_page_at(self, pos: QPoint) -> tuple[int, QPoint] | None:
        """뷰어 라벨(합성 이미지 포함) 좌표가 어느 페이지 위에 있는지 찾는다.
        두 페이지 모드에서는 왼쪽/오른쪽 중 클릭한 쪽 페이지와 그 페이지 기준
        로컬 좌표를 돌려준다. 페이지 사이 여백을 클릭한 경우 None."""
        for page_index, x0, width, height in self._page_layout:
            if x0 <= pos.x() < x0 + width and 0 <= pos.y() < height:
                return page_index, QPoint(pos.x() - x0, pos.y())
        return None

    def _to_local(self, pos: QPoint, page_index: int) -> QPoint:
        """진행 중인 드래그 등 이미 페이지가 정해진 제스처에서, 뷰어 좌표를 그
        페이지 기준 로컬 좌표로 변환한다(범위를 벗어나도 그대로 산술 변환만 함)."""
        for idx, x0, _width, _height in self._page_layout:
            if idx == page_index:
                return QPoint(pos.x() - x0, pos.y())
        return pos

    def _on_page_edit_finished(self) -> None:
        if not self.pdf:
            return
        try:
            page_num = int(self.page_edit.text())
        except ValueError:
            self._update_status_bar()
            return
        self.go_to_page(page_num - 1)

    # ------------------------------------------------------------------
    # 확대/축소
    # ------------------------------------------------------------------
    def zoom_in(self) -> None:
        if not self.pdf:
            return
        self.zoom = min(self.zoom * 1.2, 5.0)
        self._render_current_page()

    def zoom_out(self) -> None:
        if not self.pdf:
            return
        self.zoom = max(self.zoom / 1.2, 0.2)
        self._render_current_page()

    def _on_viewer_zoom_requested(self, direction: int) -> None:
        if not self.pdf:
            return
        if direction > 0:
            self.zoom_in()
        else:
            self.zoom_out()

    def fit_width(self) -> None:
        if not self.pdf:
            return
        page_w, _ = self.pdf.page_size(self.current_page)
        viewport_w = max(self.viewer.viewport().width() - 24, 100)
        if self.view_mode in ("two", "two_scroll"):
            # 두 페이지가 나란히 들어가야 하므로 간격을 뺀 절반 너비를 기준으로 맞춘다.
            viewport_w = max((viewport_w - self._SPREAD_GAP) / 2, 100)
        self.zoom = max(0.2, viewport_w / page_w)
        self._render_current_page()

    def fit_page(self) -> None:
        if not self.pdf:
            return
        page_w, page_h = self.pdf.page_size(self.current_page)
        viewport_w = max(self.viewer.viewport().width() - 24, 100)
        viewport_h = max(self.viewer.viewport().height() - 24, 100)
        if self.view_mode in ("two", "two_scroll"):
            viewport_w = max((viewport_w - self._SPREAD_GAP) / 2, 100)
        self.zoom = max(0.2, min(viewport_w / page_w, viewport_h / page_h))
        self._render_current_page()

    # ------------------------------------------------------------------
    # 페이지 편집
    # ------------------------------------------------------------------
    def rotate_pages(self, degrees: int) -> None:
        if not self.pdf:
            return
        if not self._require_edit_mode():
            return
        self._push_undo_snapshot()
        targets = sorted(set(self.selected_pages)) if self.selected_pages else [self.current_page]
        for idx in targets:
            self.pdf.rotate_page(idx, degrees)
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()

    def delete_selected_pages(self) -> None:
        if not self.pdf:
            return
        if not self._require_edit_mode():
            return
        targets = sorted(set(self.selected_pages)) if self.selected_pages else [self.current_page]
        if len(targets) >= self.pdf.page_count:
            QMessageBox.warning(self, "삭제 불가", "모든 페이지를 삭제할 수는 없습니다.")
            return
        reply = QMessageBox.question(
            self,
            "페이지 삭제",
            f"{len(targets)}개 페이지를 삭제하시겠습니까?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self._push_undo_snapshot()
        try:
            self.pdf.delete_pages(targets)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self.current_page = min(self.current_page, self.pdf.page_count - 1)
        self.selected_pages = []
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()

    # ------------------------------------------------------------------
    # 썸네일 패널 우클릭 메뉴: 복사 / 붙여넣기 / 회전 / 추출 / 이미지로 내보내기
    # 드래그로 순서 변경
    # ------------------------------------------------------------------
    def _build_thumb_context_menu(self, targets: list[int]) -> QMenu:
        """썸네일 우클릭 메뉴를 만들기만 하고 실행(exec)은 하지 않는다 — 실제 표시와
        분리해두면 메뉴 구성(어떤 항목이 활성/비활성인지)만 따로 테스트하기 쉽다."""
        n = len(targets)
        suffix = f" ({n}쪽)" if n > 1 else ""

        menu = QMenu(self)
        act_copy = menu.addAction(get_icon("copy_pages"), "복사" + suffix)
        act_copy.triggered.connect(lambda: self._copy_pages(targets))
        act_cut = menu.addAction(get_icon("cut_pages"), "잘라내기" + suffix)
        act_cut.triggered.connect(lambda: self._cut_pages(targets))

        act_paste_before = menu.addAction(get_icon("paste_pages"), "붙여넣기 (앞에)")
        act_paste_before.setEnabled(self._page_clipboard is not None)
        act_paste_before.triggered.connect(lambda: self._paste_pages_before(targets[0]))
        act_paste = menu.addAction(get_icon("paste_pages"), "붙여넣기 (뒤에)")
        act_paste.setEnabled(self._page_clipboard is not None)
        act_paste.triggered.connect(lambda: self._paste_pages(targets[-1]))

        # "페이지 삽입"은 항상 우클릭한(또는 다중 선택 중 마지막) 페이지 바로 뒤에
        # 끼워 넣는다 — "붙여넣기 (뒤에)"와 같은 기준점이라 사용자가 헷갈리지 않는다.
        submenu_insert = QMenu("페이지 삽입", self)
        submenu_insert.setIcon(get_icon("page_insert"))
        act_insert_blank = submenu_insert.addAction("빈 페이지 추가")
        act_insert_blank.triggered.connect(lambda: self._insert_blank_page_after(targets[-1]))
        act_insert_pdf = submenu_insert.addAction("다른 PDF 파일 끼워넣기...")
        act_insert_pdf.triggered.connect(lambda: self._insert_pdf_after(targets[-1]))
        menu.addMenu(submenu_insert)

        menu.addSeparator()
        act_rot_l = menu.addAction(get_icon("rotate_left"), "왼쪽으로 회전")
        act_rot_l.triggered.connect(lambda: self.rotate_pages(-90))
        act_rot_r = menu.addAction(get_icon("rotate_right"), "오른쪽으로 회전")
        act_rot_r.triggered.connect(lambda: self.rotate_pages(90))

        menu.addSeparator()
        act_extract = menu.addAction(get_icon("split"), "새 PDF로 추출" + suffix)
        act_extract.triggered.connect(lambda: self._extract_pages_as_pdf(targets))
        act_export_img = menu.addAction(get_icon("export_image"), "이미지로 내보내기" + suffix)
        act_export_img.triggered.connect(lambda: self._export_pages_as_images(targets))

        menu.addSeparator()
        act_delete = menu.addAction(get_icon("page_delete"), "삭제" + suffix)
        act_delete.triggered.connect(self.delete_selected_pages)
        return menu

    def _show_thumb_context_menu(self, global_pos) -> None:
        if not self.pdf:
            return
        targets = sorted(set(self.selected_pages)) if self.selected_pages else [self.current_page]
        menu = self._build_thumb_context_menu(targets)
        menu.exec(global_pos)

    def _copy_pages(self, indices: list[int]) -> None:
        if not self.pdf:
            return
        try:
            self._page_clipboard = self.pdf.copy_pages_to_bytes(indices)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"페이지를 복사하지 못했습니다: {exc}")
            return
        self.statusBar().showMessage(
            f"{len(indices)}쪽을 복사했습니다. 이 문서나 다른 탭에 붙여넣을 수 있습니다.", 4000
        )

    def _cut_pages(self, indices: list[int]) -> None:
        """우클릭 메뉴 "잘라내기"/Ctrl+X — 페이지를 클립보드에 담고 문서에서 바로
        지운다. 삭제와 달리 확인 메시지를 띄우지 않는다 — 내용이 클립보드에 남아
        "붙여넣기 (앞에/뒤에)"로 다시 꺼낼 수 있고, Ctrl+Z로도 되돌릴 수 있어(다른
        앱의 잘라내기와 같은 감각) 삭제만큼 되돌리기 어려운 조작이 아니기 때문이다."""
        if not self.pdf:
            return
        if not self._require_edit_mode():
            return
        if len(set(indices)) >= self.pdf.page_count:
            QMessageBox.warning(self, "잘라내기 불가", "모든 페이지를 잘라낼 수는 없습니다.")
            return
        try:
            self._page_clipboard = self.pdf.copy_pages_to_bytes(indices)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"페이지를 잘라내지 못했습니다: {exc}")
            return
        self._push_undo_snapshot()
        try:
            self.pdf.delete_pages(indices)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self.current_page = min(self.current_page, self.pdf.page_count - 1)
        self.selected_pages = []
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()
        self.statusBar().showMessage(
            f"{len(indices)}쪽을 잘라냈습니다. 다른 자리에 붙여넣을 수 있습니다.", 4000
        )

    def _paste_pages(self, after_index: int) -> None:
        if not self.pdf or self._page_clipboard is None:
            return
        if not self._require_edit_mode():
            return
        self._push_undo_snapshot()
        try:
            self.pdf.insert_pdf_bytes(self._page_clipboard, at_index=after_index + 1)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"붙여넣지 못했습니다: {exc}")
            self._pop_undo_snapshot_on_failure()
            return
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()

    def _paste_pages_before(self, before_index: int) -> None:
        """우클릭 메뉴 "붙여넣기 (앞에)" — _paste_pages()와 같지만 대상 페이지
        뒤가 아니라 그 페이지 바로 앞에 끼워 넣는다."""
        if not self.pdf or self._page_clipboard is None:
            return
        if not self._require_edit_mode():
            return
        self._push_undo_snapshot()
        try:
            self.pdf.insert_pdf_bytes(self._page_clipboard, at_index=before_index)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"붙여넣지 못했습니다: {exc}")
            self._pop_undo_snapshot_on_failure()
            return
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()

    def _insert_blank_page_after(self, after_index: int) -> None:
        """우클릭 메뉴 "페이지 삽입 → 빈 페이지 추가" — 지정 페이지 바로 뒤에 빈
        페이지 한 장을 끼워 넣는다. 크기는 엔진(insert_blank_page)이 그 앞 페이지에
        맞춰 자동으로 정한다."""
        if not self.pdf:
            return
        if not self._require_edit_mode():
            return
        self._push_undo_snapshot()
        try:
            self.pdf.insert_blank_page(after_index + 1)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()

    def _insert_pdf_after(self, after_index: int) -> None:
        """우클릭 메뉴 "페이지 삽입 → 다른 PDF 파일 끼워넣기" — 지정 페이지 바로
        뒤에 다른 PDF 파일의 모든 페이지를 끼워 넣는다(리본 "구성" 탭의 "페이지
        삽입(병합)" 버튼과 같은 엔진 메서드를 쓰되, 항상 현재 보고 있는 페이지
        뒤에 넣는 그 버튼과 달리 우클릭한/선택한 페이지 뒤를 기준으로 삼는다)."""
        if not self.pdf:
            return
        if not self._require_edit_mode():
            return
        path, _ = QFileDialog.getOpenFileName(self, "끼워넣을 PDF 선택", "", "PDF 파일 (*.pdf)")
        if not path:
            return
        self._push_undo_snapshot()
        try:
            self.pdf.insert_pdf_pages(path, at_index=after_index + 1)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()

    def _extract_pages_as_pdf(self, indices: list[int]) -> None:
        if not self.pdf:
            return
        base, _ext = os.path.splitext(os.path.basename(self.pdf.path))
        suggested = self._suggest_save_path(f"{base}_extract.pdf", self.pdf.path)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "선택한 페이지를 새 PDF로 저장", suggested, "PDF 파일 (*.pdf)"
        )
        if not out_path:
            return
        try:
            data = self.pdf.copy_pages_to_bytes(indices)
            with open(out_path, "wb") as f:
                f.write(data)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"추출하지 못했습니다: {exc}")
            return
        QMessageBox.information(self, "완료", f"{len(indices)}쪽을 저장했습니다.\n{out_path}")

    def _export_pages_as_images(self, indices: list[int]) -> None:
        if not self.pdf:
            return
        opts_dlg = ImageExportOptionsDialog(self)
        if opts_dlg.exec() != QDialog.Accepted:
            return
        opts = opts_dlg.values()
        fmt = opts["fmt"]
        zoom = opts["zoom"]  # None이면 페이지마다 "원본 수준" 해상도를 자동 계산
        ext = "jpg" if fmt == "jpg" else "png"
        file_filter = "JPG 이미지 (*.jpg)" if fmt == "jpg" else "PNG 이미지 (*.png)"
        if len(indices) == 1:
            base, _ext = os.path.splitext(os.path.basename(self.pdf.path))
            suggested = self._suggest_save_path(f"{base}_page{indices[0] + 1}.{ext}", self.pdf.path)
            out_path, _ = QFileDialog.getSaveFileName(self, "이미지로 저장", suggested, file_filter)
            if not out_path:
                return
            try:
                page_zoom = zoom if zoom is not None else self.pdf.native_export_zoom(indices[0])
                image_bytes = self.pdf.render_page_image_bytes(indices[0], zoom=page_zoom, fmt=fmt)
                with open(out_path, "wb") as f:
                    f.write(image_bytes)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.critical(self, "오류", f"이미지로 저장하지 못했습니다: {exc}")
                return
            QMessageBox.information(self, "완료", f"이미지로 저장했습니다.\n{out_path}")
        else:
            out_dir = QFileDialog.getExistingDirectory(
                self, "이미지를 저장할 폴더 선택", self._suggest_save_dir_for_dialog(self.pdf.path)
            )
            if not out_dir:
                return
            try:
                paths = self.pdf.export_pages_as_images(indices, out_dir, zoom=zoom, fmt=fmt)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.critical(self, "오류", f"이미지로 저장하지 못했습니다: {exc}")
                return
            QMessageBox.information(self, "완료", f"{len(paths)}개 이미지를 저장했습니다.\n{out_dir}")

    def _on_pages_reordered(self, new_order: list[int]) -> None:
        if not self.pdf:
            return
        if not self._require_edit_mode():
            # 드래그로 이미 화면에서는 순서가 바뀌어 보이므로, 실제 문서는 그대로
            # 두고 썸네일 표시만 원래 순서로 되돌린다.
            self._reload_thumbnails()
            return
        current_original_index = self.current_page
        self._push_undo_snapshot()
        try:
            self.pdf.reorder_pages(new_order)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"순서를 바꾸지 못했습니다: {exc}")
            self._pop_undo_snapshot_on_failure()
            self._reload_thumbnails()  # 드래그로 이미 바뀐 썸네일 표시를 원래대로 되돌림
            return
        if current_original_index in new_order:
            self.current_page = new_order.index(current_original_index)
        self.selected_pages = []
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()

    def insert_pdf(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        if not self._require_edit_mode():
            return
        path, _ = QFileDialog.getOpenFileName(self, "삽입할 PDF 선택", "", "PDF 파일 (*.pdf)")
        if not path:
            return
        self._push_undo_snapshot()
        try:
            self.pdf.insert_pdf_pages(path, at_index=self.current_page + 1)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._reload_thumbnails()
        self._reload_annotations()
        self._render_current_page()

    def add_watermark(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        if not self._require_edit_mode():
            return
        dlg = WatermarkDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        vals = dlg.values()
        if not vals["text"]:
            QMessageBox.warning(self, "입력 필요", "워터마크 텍스트를 입력해주세요.")
            return
        self._push_undo_snapshot()
        self.pdf.add_watermark(
            vals["text"],
            font_size=vals["font_size"],
            opacity=vals["opacity"],
            rotation=vals["rotation"],
        )
        self._reload_thumbnails()
        self._render_current_page()
        QMessageBox.information(self, "완료", "워터마크가 추가되었습니다. '저장'을 눌러 반영하세요.")

    def add_page_numbers(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        if not self._require_edit_mode():
            return
        dlg = PageNumberDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        self._push_undo_snapshot()
        try:
            self.pdf.add_page_numbers(**dlg.values())
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._reload_thumbnails()
        self._render_current_page()
        QMessageBox.information(self, "완료", "모든 페이지에 번호가 추가되었습니다. '저장'을 눌러 반영하세요.")

    # ------------------------------------------------------------------
    # 병합 / 분할
    # ------------------------------------------------------------------
    def merge_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "병합할 PDF 선택 (2개 이상, Ctrl로 다중 선택)", "", "PDF 파일 (*.pdf)"
        )
        if len(paths) < 2:
            if paths:
                QMessageBox.information(self, "안내", "병합하려면 2개 이상의 PDF를 선택하세요.")
            return
        suggested = self._suggest_save_path("merged.pdf", paths[0])
        out_path, _ = QFileDialog.getSaveFileName(self, "병합 결과 저장", suggested, "PDF 파일 (*.pdf)")
        if not out_path:
            return
        try:
            merge_pdfs(paths, out_path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "병합 실패", str(exc))
            return
        QMessageBox.information(self, "완료", f"병합이 완료되었습니다.\n{out_path}")
        self._load_document(out_path)

    def images_to_pdf_dialog(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "PDF로 만들 이미지 선택 (선택한 순서대로 페이지가 됩니다)",
            "",
            "이미지 파일 (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)",
        )
        if not paths:
            return
        suggested = self._suggest_save_path("images.pdf", paths[0])
        out_path, _ = QFileDialog.getSaveFileName(self, "PDF로 저장", suggested, "PDF 파일 (*.pdf)")
        if not out_path:
            return
        try:
            images_to_pdf(paths, out_path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "변환 실패", str(exc))
            return
        QMessageBox.information(self, "완료", f"{len(paths)}장의 이미지를 PDF로 만들었습니다.\n{out_path}")
        self._load_document(out_path)

    def open_batch_dialog(self) -> None:
        """여러 PDF 파일에 워터마크/쪽번호/회전 중 하나를 한 번에 적용한다. 지금 열려
        있는 탭과 무관하게 동작하므로 편집 활성화 여부와도 무관하다(병합/분할과 같은
        분류 — 별도로 고른 파일들에 대한 일괄 작업)."""
        dlg = BatchDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        vals = dlg.values()
        files = vals["files"]
        output_dir = vals["output_dir"]
        os.makedirs(output_dir, exist_ok=True)
        operation = vals["operation"]
        params = vals["params"]
        succeeded: list[str] = []
        failed: list[tuple[str, str]] = []
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for path in files:
                out_path = os.path.join(output_dir, os.path.basename(path))
                try:
                    if operation == "watermark":
                        add_watermark(
                            path,
                            out_path,
                            params["text"],
                            font_size=params["font_size"],
                            opacity=params["opacity"],
                            rotation=params["rotation"],
                        )
                    else:
                        doc = PdfDocument(path)
                        try:
                            if doc.needs_password:
                                raise PdfEngineError("암호로 보호된 파일은 건너뜁니다.")
                            if operation == "page_number":
                                doc.add_page_numbers(
                                    position=params["position"],
                                    fmt=params["fmt"],
                                    start_at=params["start_at"],
                                    font_size=params["font_size"],
                                )
                            elif operation == "rotate":
                                for i in range(doc.page_count):
                                    doc.rotate_page(i, params["degrees"])
                            doc.export_copy(out_path)
                        finally:
                            doc.close()
                    succeeded.append(os.path.basename(path))
                except Exception as exc:  # noqa: BLE001
                    failed.append((os.path.basename(path), str(exc)))
        finally:
            QApplication.restoreOverrideCursor()
        msg = f"{len(succeeded)}개 파일 처리 완료 → {output_dir}"
        if failed:
            msg += "\n\n실패:\n" + "\n".join(f"- {name}: {err}" for name, err in failed)
        QMessageBox.information(self, "일괄 처리 완료", msg)

    def open_ocr_dialog(self) -> None:
        """스캔한 이미지처럼 텍스트가 없는 PDF를 골라 OCR로 검색 가능한 PDF를 새로
        만든다. 병합/일괄 처리와 마찬가지로 지금 열려 있는 탭과 무관하게 동작한다."""
        path, _ = QFileDialog.getOpenFileName(self, "OCR 처리할 PDF 선택", "", "PDF 파일 (*.pdf)")
        if not path:
            return
        dlg = OcrDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        language = dlg.values()["language"]
        base, _ext = os.path.splitext(os.path.basename(path))
        suggested = self._suggest_save_path(f"{base}_ocr.pdf", path)
        out_path, _ = QFileDialog.getSaveFileName(self, "OCR 결과 저장", suggested, "PDF 파일 (*.pdf)")
        if not out_path:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ocr_pdf(path, out_path, language=language)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "OCR 실패", str(exc))
            return
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(self, "완료", f"OCR 처리가 끝났습니다.\n{out_path}")
        self._load_document(out_path)

    def open_compare_dialog(self) -> None:
        """PDF 두 개를 페이지별 텍스트로 비교하는 창을 띄운다(현재 열린 탭과 무관)."""
        dlg = CompareDialog(self)
        dlg.exec()

    def open_about_dialog(self) -> None:
        """프로그램 개요/저작권(라이선스) 정보를 보여준다."""
        dlg = AboutDialog(self)
        dlg.exec()

    def open_features_dialog(self) -> None:
        """이 프로그램의 주요 기능과, 다른 PDF 뷰어에는 잘 없는 기능을 소개한다.
        About(프로그램 정보)에서 분리된 별도 다이얼로그 — 도움말 탭에 여유가 있으니
        기능 소개를 저작권 안내와 섞지 말고 따로 두라는 요청으로 만들었다."""
        dlg = FeaturesDialog(self)
        dlg.exec()

    def open_settings_dialog(self) -> None:
        """"기본 저장 위치" 등 환경설정을 고른다. 실제로 이 설정을 반영하는 곳은
        저장/내보내기 대화상자를 여는 여러 메서드에 흩어져 있는 _suggest_save_path()
        /_suggest_save_dir_for_dialog() 호출부다 — 여기서는 값을 받아 QSettings에
        저장하기만 한다."""
        dlg = SettingsDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        vals = dlg.values()
        settings = QSettings("PDFEditorLocal", "PDFEditor")
        settings.setValue("default_save_location_mode", vals["mode"])
        settings.setValue("default_save_custom_path", vals["custom_path"])
        settings.setValue("default_image_export_format", vals["image_format"])
        settings.setValue("default_image_export_resolution", vals["image_resolution"])

    def open_translate_dialog(self) -> None:
        """지금 선택된 텍스트(있으면)를 구글 번역(비공식)으로 번역해 보여준다.
        선택된 텍스트가 여러 구간(Ctrl+드래그로 추가한 것 포함)이면 모두 이어 붙여
        번역한다 — 복사(copy_selection)와 같은 데이터 소스를 쓴다."""
        if not self.pdf or not self._text_selections:
            QMessageBox.information(self, "안내", "먼저 번역할 텍스트를 드래그해 선택하세요.")
            return
        texts = [
            self.pdf.selection_text(sel["page"], sel["anchor"], sel["current"])
            for sel in self._text_selections
        ]
        combined = "\n\n".join(t for t in texts if t.strip())
        if not combined.strip():
            QMessageBox.information(self, "안내", "선택된 텍스트가 없습니다.")
            return
        dlg = TranslateDialog(combined, self)
        dlg.exec()

    def split_file(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        dlg = SplitDialog(self.pdf.page_count, self)
        if dlg.exec() != QDialog.Accepted:
            return
        out_dir = QFileDialog.getExistingDirectory(
            self, "분할 결과를 저장할 폴더 선택", self._suggest_save_dir_for_dialog(self.pdf.path)
        )
        if not out_dir:
            return

        tmp_path = None
        try:
            tmp_fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
            os.close(tmp_fd)
            self.pdf.export_copy(tmp_path)
            outputs = split_pdf(tmp_path, dlg.ranges(), out_dir)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "분할 실패", str(exc))
            return
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

        QMessageBox.information(
            self, "완료", "분할된 파일이 생성되었습니다:\n" + "\n".join(os.path.basename(o) for o in outputs)
        )

    def shrink_file(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        reply = QMessageBox.question(
            self,
            "용량 줄이기",
            "이미지를 다시 압축해서 파일 용량을 줄입니다. 사진이 많은 PDF일수록 효과가 크고,\n"
            "텍스트 위주 문서는 효과가 적을 수 있습니다. 이미지 화질이 약간 떨어질 수 있습니다.\n\n"
            "계속할까요?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        base, _ext = os.path.splitext(os.path.basename(self.pdf.path))
        suggested = self._suggest_save_path(f"{base}_compressed.pdf", self.pdf.path)
        out_path, _ = QFileDialog.getSaveFileName(self, "용량을 줄여 저장", suggested, "PDF 파일 (*.pdf)")
        if not out_path:
            return

        tmp_path = None
        before_size = None
        try:
            tmp_fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
            os.close(tmp_fd)
            # 저장하지 않은 편집까지 포함해서 압축하도록, 실제 편집 대상(self.pdf)이 아닌
            # 임시 사본에서 작업한다 — 화면의 문서 화질을 실수로 떨어뜨리지 않기 위함.
            self.pdf.export_copy(tmp_path)
            before_size = os.path.getsize(tmp_path)
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                shrink_doc = PdfDocument(tmp_path)
                try:
                    changed = shrink_doc.compress_images()
                    shrink_doc.save(out_path)
                finally:
                    shrink_doc.close()
            finally:
                QApplication.restoreOverrideCursor()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"용량을 줄이지 못했습니다: {exc}")
            return
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

        after_size = os.path.getsize(out_path)
        msg = f"'{out_path}'(으)로 저장했습니다.\n재압축한 이미지: {changed}개"
        if before_size:
            pct = (1 - after_size / before_size) * 100
            msg += f"\n용량: {before_size / 1024:.0f}KB → {after_size / 1024:.0f}KB ({pct:.0f}% 감소)"
        QMessageBox.information(self, "완료", msg)

    # ------------------------------------------------------------------
    # 변환 (Phase 2.5): PDF -> Word / PowerPoint
    # ------------------------------------------------------------------
    def _export_via_temp_copy(self, converter, out_path: str) -> None:
        """저장하지 않은 편집(주석/워터마크 등)까지 포함해서 변환하기 위해,
        현재 메모리 상태를 임시 PDF로 내보낸 뒤 그 파일을 변환한다
        (split_file()과 동일한 패턴)."""
        tmp_path = None
        try:
            tmp_fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
            os.close(tmp_fd)
            self.pdf.export_copy(tmp_path)
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                converter(tmp_path, out_path)
            finally:
                QApplication.restoreOverrideCursor()
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

    def export_to_docx(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        base, _ext = os.path.splitext(os.path.basename(self.pdf.path))
        suggested = self._suggest_save_path(f"{base}.docx", self.pdf.path)
        out_path, _ = QFileDialog.getSaveFileName(self, "Word로 내보내기", suggested, "Word 문서 (*.docx)")
        if not out_path:
            return
        try:
            self._export_via_temp_copy(convert_to_docx, out_path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "변환 실패", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "변환 실패", f"예상치 못한 오류가 발생했습니다: {exc}")
            return
        QMessageBox.information(
            self, "완료",
            f"Word 문서로 변환했습니다.\n{out_path}\n\n"
            "표/그림/자유 배치가 복잡한 페이지는 원본과 다르게 보일 수 있습니다 — "
            "변환 결과를 열어 확인해주세요.",
        )

    def export_to_pptx(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        base, _ext = os.path.splitext(os.path.basename(self.pdf.path))
        suggested = self._suggest_save_path(f"{base}.pptx", self.pdf.path)
        out_path, _ = QFileDialog.getSaveFileName(
            self, "PowerPoint로 내보내기", suggested, "PowerPoint 프레젠테이션 (*.pptx)"
        )
        if not out_path:
            return
        try:
            self._export_via_temp_copy(convert_to_pptx, out_path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "변환 실패", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "변환 실패", f"예상치 못한 오류가 발생했습니다: {exc}")
            return
        QMessageBox.information(
            self, "완료",
            f"PowerPoint로 변환했습니다.\n{out_path}\n\n"
            "각 페이지를 이미지로 그대로 옮긴 슬라이드라 원본 모양은 그대로지만, "
            "텍스트 자체를 다시 편집할 수는 없습니다.",
        )

    def export_to_hwpx(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        base, _ext = os.path.splitext(os.path.basename(self.pdf.path))
        suggested = self._suggest_save_path(f"{base}.hwpx", self.pdf.path)
        out_path, _ = QFileDialog.getSaveFileName(self, "한글로 내보내기", suggested, "한글 문서 (*.hwpx)")
        if not out_path:
            return
        try:
            self._export_via_temp_copy(convert_to_hwpx, out_path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "변환 실패", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "변환 실패", f"예상치 못한 오류가 발생했습니다: {exc}")
            return
        QMessageBox.information(
            self, "완료",
            f"한글 문서로 변환했습니다.\n{out_path}\n\n"
            "텍스트는 그대로 편집할 수 있지만, 이미지는 아직 옮겨지지 않습니다. "
            "정확한 글자 위치보다는 읽는 순서대로 이어지는 문단으로 재구성되므로 "
            "레이아웃이 원본과 다르게 보일 수 있습니다 — 변환 결과를 열어 확인해주세요. "
            "(한글 프로그램이 설치되어 있지 않아도 변환할 수 있습니다.)",
        )

    def convert_to_images(self) -> None:
        """문서 전체 페이지를 이미지로 변환한다 — 썸네일 패널 우클릭의 "이미지로
        내보내기"(일부 페이지만 대상)와 같은 로직(ImageExportOptionsDialog로 형식/
        해상도를 고르고 _export_pages_as_images()가 실제 저장)을 재사용하되, 대상을
        문서의 전체 페이지로 지정한다는 점만 다르다."""
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        self._export_pages_as_images(list(range(self.pdf.page_count)))

    # ------------------------------------------------------------------
    # 보안 (암호화/복호화)
    # ------------------------------------------------------------------
    def encrypt_file(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        dlg = EncryptDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        vals = dlg.values()
        base, ext = os.path.splitext(os.path.basename(self.pdf.path))
        default_name = self._suggest_save_path(f"{base}_locked{ext or '.pdf'}", self.pdf.path)
        out_path, _ = QFileDialog.getSaveFileName(self, "암호화된 PDF 저장", default_name, "PDF 파일 (*.pdf)")
        if not out_path:
            return
        try:
            self.pdf.save_encrypted(
                out_path,
                vals["password"],
                allow_printing=vals["allow_printing"],
                allow_copy=vals["allow_copy"],
            )
        except PdfEngineError as exc:
            QMessageBox.critical(self, "암호화 실패", str(exc))
            return
        QMessageBox.information(self, "완료", f"암호화된 PDF가 저장되었습니다.\n{out_path}")

    def decrypt_file(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        base, ext = os.path.splitext(os.path.basename(self.pdf.path))
        default_name = self._suggest_save_path(f"{base}_unlocked{ext or '.pdf'}", self.pdf.path)
        out_path, _ = QFileDialog.getSaveFileName(self, "암호 해제된 PDF 저장", default_name, "PDF 파일 (*.pdf)")
        if not out_path:
            return
        try:
            self.pdf.save_decrypted(out_path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "암호 해제 실패", str(exc))
            return
        QMessageBox.information(self, "완료", f"암호가 해제된 PDF가 저장되었습니다.\n{out_path}")

    # ------------------------------------------------------------------
    # 인쇄
    # ------------------------------------------------------------------
    def print_file(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return

        # 프린터 선택 · 매수 · 페이지 범위 · 배치(레이아웃) · 방향/색상/양면인쇄 ·
        # 주석 포함 여부까지 한 화면에서 설정하고, 오른쪽에서 미리보기까지 볼 수
        # 있는 통합 인쇄 다이얼로그. accept() 시점에 dlg.printer에 옵션이 모두
        # 반영된다 (PrintDialog._sync_printer_from_options 참고).
        dlg = PrintDialog(self.pdf, self.current_page, self)
        if dlg.exec() != QDialog.Accepted:
            return

        vals = dlg.values()
        try:
            page_indices = dlg.selected_page_indices()
        except ValueError as exc:
            QMessageBox.critical(self, "인쇄 실패", str(exc))
            return
        if not page_indices:
            return

        printer = dlg.printer
        is_booklet = vals["layout"] == "booklet"
        include_annots = vals["include_annots"]

        painter = QPainter()
        if not painter.begin(printer):
            QMessageBox.critical(self, "인쇄 실패", "프린터에 연결할 수 없습니다.")
            return

        try:
            if is_booklet:
                self._print_nup(
                    painter, printer, booklet_page_order(page_indices),
                    cols=2, rows=1, include_annots=include_annots,
                )
            elif vals["layout"].startswith("nup"):
                n = int(vals["layout"][3:])
                cols, rows = {2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}[n]
                self._print_nup(painter, printer, page_indices, cols=cols, rows=rows, include_annots=include_annots)
            else:
                self._print_single(
                    painter, printer, page_indices,
                    scale_mode=vals["layout"], scale_percent=vals["scale_percent"],
                    include_annots=include_annots,
                )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "인쇄 실패", str(exc))
        finally:
            painter.end()

    def _print_single(
        self,
        painter: QPainter,
        printer: "QPrinter",
        indices: list[int],
        *,
        scale_mode: str,
        scale_percent: float = 100.0,
        include_annots: bool = True,
    ) -> None:
        """페이지 하나 = 인쇄 용지 하나. scale_mode는 "actual"(실제 크기 100%,
        용지보다 크면 잘림) / "fit"(용지에 맞춤, 확대·축소 모두 가능) /
        "shrink"(용지보다 클 때만 축소, 작으면 그대로) / "custom"(scale_percent%) 중 하나.

        **버그 이력**: 예전엔 `zoom = min(dpi/72, 1.0~4.0)`로 래스터 배율을 제한해두고
        그 이미지를 실제 크기 모드에서 그대로(1:1 픽셀) 찍었다. 이 zoom 상한(4.0 =
        288dpi 상당)이 실제 프린터 해상도(보통 300~1200dpi)보다 낮을 때가 흔해서,
        "실제 크기"를 골라도 물리적으로는 288/실제dpi 비율만큼 축소돼 찍히는 문제가
        있었다(600dpi 프린터라면 288/600 ≈ 48% — 사용자가 보고한 "약 절반 크기"와
        정확히 일치). 원인은 "래스터 화질(렌더링 배율)"과 "실제 인쇄 물리적 크기"를
        같은 zoom 값 하나로 뭉뚱그려 쓴 것 — 이제는 완전히 분리한다: 렌더링은 화질
        확보를 위한 적당한 배율(raster_zoom)로 하고, 그 결과 이미지를
        `page_size_pt/72*dpi*배율`로 계산한 정확한 목표 픽셀 크기로 항상 다시
        스케일한 뒤에 그린다 — "맞춤"/다중 인쇄 쪽이 원래부터 `img.scaled(target)`로
        정확했던 것과 같은 원리를 "실제 크기"에도 동일하게 적용한 것."""
        dpi = printer.resolution() or 300
        # 래스터 화질용 배율 — 인쇄 결과의 물리적 크기와는 무관하다(아래에서 항상
        # 정확한 목표 픽셀 크기로 다시 스케일하므로). 과도하게 높으면 메모리만
        # 낭비되므로 600dpi 상당으로 상한을 둔다.
        raster_zoom = min(max(dpi / 72.0, 1.0), 600 / 72.0)
        target = painter.viewport()
        first = True
        for i in indices:
            if not first:
                printer.newPage()
            first = False
            png = self.pdf.render_page_png(i, zoom=raster_zoom, annots=include_annots)
            img = QImage.fromData(png)
            page_w_pt, page_h_pt = self.pdf.page_size(i)
            actual_w_px = page_w_pt / 72.0 * dpi
            actual_h_px = page_h_pt / 72.0 * dpi
            factor = compute_print_scale_factor(
                scale_mode, scale_percent, actual_w_px, actual_h_px, target.width(), target.height()
            )
            final_w = max(1, round(actual_w_px * factor))
            final_h = max(1, round(actual_h_px * factor))
            if img.width() != final_w or img.height() != final_h:
                img = img.scaled(final_w, final_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            x = target.x() + (target.width() - img.width()) // 2
            y = target.y() + (target.height() - img.height()) // 2
            painter.drawImage(x, y, img)

    def _print_nup(
        self,
        painter: QPainter,
        printer: "QPrinter",
        indices: list[int | None],
        *,
        cols: int,
        rows: int,
        include_annots: bool = True,
    ) -> None:
        """여러 페이지를 한 장에 격자로 배치해서 찍는다 (다중/소책자 공용).
        indices 안의 None은 빈 칸(소책자에서 페이지 수가 4의 배수가 아닐 때)."""
        dpi = printer.resolution() or 300
        # 칸이 작아지므로 지나치게 고해상도로 렌더링할 필요는 없다 (속도/메모리 절약).
        zoom = min(max(dpi / 72.0, 1.0), 2.5)
        per_sheet = cols * rows
        target = painter.viewport()
        cell_w = target.width() // cols
        cell_h = target.height() // rows
        margin = 6

        first_sheet = True
        for start in range(0, len(indices), per_sheet):
            if not first_sheet:
                printer.newPage()
            first_sheet = False
            chunk = indices[start:start + per_sheet]
            for slot, page_idx in enumerate(chunk):
                if page_idx is None:
                    continue
                r, c = divmod(slot, cols)
                png = self.pdf.render_page_png(page_idx, zoom=zoom, annots=include_annots)
                img = QImage.fromData(png)
                scaled = img.scaled(
                    max(cell_w - margin * 2, 10),
                    max(cell_h - margin * 2, 10),
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
                cell_x = target.x() + c * cell_w
                cell_y = target.y() + r * cell_h
                x = cell_x + (cell_w - scaled.width()) // 2
                y = cell_y + (cell_h - scaled.height()) // 2
                painter.drawImage(x, y, scaled)

    # ------------------------------------------------------------------
    # 주석 도구 (Phase 2): 하이라이트 / 메모 / 도장 / 서명
    # ------------------------------------------------------------------
    def _set_active_tool(self, tool: str | None) -> None:
        self.active_tool = tool
        self._drag_origin = None
        self._current_ink_stroke = []
        self._active_edit_page = None
        self._image_drag_mode = None
        if tool != "signature":
            self._pending_ink_strokes = []
            self._signature_page_index = None
            self.viewer.clear_preview()
        if tool != "image_select":
            self._selected_image = None
            self._selected_images = []
            self.viewer.clear_selection()
        if tool is not None:
            # 텍스트 드래그 선택/영역 캡처는 도구 없음(기본) 모드에서만 의미가 있으므로,
            # 다른 도구를 켜면 정리한다.
            self._text_selection = None
            self._text_selections = []
            self._handle_drag_mode = None
            self.viewer.clear_text_selection()
            self._region_drag_origin = None
            self._clear_region_selection()

        for name, btn in self._annotation_tool_buttons.items():
            btn.setChecked(name == tool)

        self.tool_hint_label.setText(TOOL_HINTS.get(tool, ""))

    def _require_edit_mode(self) -> bool:
        """문서 내용을 바꾸는 동작(버튼/썸네일 우클릭 메뉴 등 진입 경로 무관)의
        맨 앞에서 호출한다 — 버튼이 비활성화돼 있어 보통은 못 누르지만, 우클릭
        메뉴 등 다른 경로로 우회할 수도 있으니 로직 단에서도 한 번 더 막아둔다."""
        if not self._edit_mode_enabled:
            QMessageBox.information(
                self, "안내", "편집 기능을 쓰려면 먼저 하단 상태 표시줄의 '편집 잠금'을 눌러 편집을 켜주세요."
            )
            return False
        return True

    def _toggle_tool(self, tool: str) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            for btn in self._annotation_tool_buttons.values():
                btn.setChecked(False)
            return
        if not self._require_edit_mode():
            for btn in self._annotation_tool_buttons.values():
                btn.setChecked(False)
            return

        if tool == "stamp" and self.active_tool != "stamp":
            dlg = StampDialog(self)
            if dlg.exec() != QDialog.Accepted:
                self.btn_tool_stamp.setChecked(False)
                return
            self._stamp_choice = dlg.selected_stamp_id()

        # 이미 켜져 있던 도구를 다시 누르면 끈다 (토글)
        new_tool = None if self.active_tool == tool else tool
        self._set_active_tool(new_tool)

    def _on_viewer_mouse_press(self, pos: QPoint) -> None:
        if not self.pdf:
            return
        # 뷰어 안을 클릭하면 키보드 포커스를 가져온다 — 그래야 곧바로 Esc를 눌러
        # 방금 만든 선택을 취소할 수 있다(PageViewer.keyPressEvent가 Esc를 받으려면
        # 뷰어 자신이 포커스를 갖고 있어야 함).
        self.viewer.setFocus()
        if self.active_tool is None and self._selection_mode == "region":
            # "영역" 선택 모드는 페이지 경계와 무관하게 화면에 보이는 그대로 사각형을
            # 캡처하므로, 어느 페이지를 클릭했는지 알아낼 필요가 없다(두 페이지 모드의
            # 페이지 사이 여백을 걸쳐 드래그하는 것도 허용).
            self._handle_default_select_press(None, pos, pos)
            return
        resolved = self._resolve_page_at(pos)
        if resolved is None:
            return  # 두 페이지 모드에서 페이지 사이 여백을 클릭한 경우 등 — 무시
        page_index, local_pos = resolved

        if self.active_tool is None:
            # 도구를 하나도 안 켜둔 기본 상태 = "선택" 모드. 다른 PDF 뷰어처럼 텍스트를
            # 드래그로 선택하거나 이미지를 클릭해서 다른 프로그램에 복사할 수 있게 한다.
            self._handle_default_select_press(page_index, pos, local_pos)
            return

        if self.active_tool == "signature":
            # 서명은 여러 번의 드래그(스트로크)로 이어지다 '완료'를 눌러 한 번에
            # 반영되므로, 세션 중 계속 같은 페이지를 쓰도록 처음 클릭한 페이지로 고정.
            if self._signature_page_index is None:
                self._signature_page_index = page_index
            page_index = self._signature_page_index

        self._active_edit_page = page_index
        if self.active_tool == "highlight":
            self._drag_origin = pos  # 미리보기는 합성 이미지 좌표로 그려야 하므로 원좌표 유지
        elif self.active_tool == "redact":
            self._drag_origin = pos
        elif self.active_tool == "note":
            self._place_note(page_index, local_pos)
        elif self.active_tool == "stamp":
            self._place_stamp(page_index, local_pos)
        elif self.active_tool == "signature":
            self._current_ink_stroke = [pos]
        elif self.active_tool == "image_insert":
            self._drag_origin = pos
        elif self.active_tool == "image_select":
            self._handle_image_select_press(page_index, pos, local_pos)
        elif self.active_tool == "text_edit":
            self._edit_text_at(page_index, local_pos)

    def _on_viewer_mouse_move(self, pos: QPoint) -> None:
        # 미리보기는 항상 화면(합성 이미지) 좌표 기준 — 실제 페이지 좌표 변환은
        # 확정(release/완료) 시점에만 self._active_edit_page 기준으로 수행한다.
        if self.active_tool is None:
            self._handle_default_select_move(pos)
            return
        if self.active_tool == "highlight" and self._drag_origin is not None:
            rect = QRect(self._drag_origin, pos).normalized()
            self.viewer.draw_preview_rect(rect)
        elif self.active_tool == "redact" and self._drag_origin is not None:
            rect = QRect(self._drag_origin, pos).normalized()
            self.viewer.draw_preview_rect(rect)
        elif self.active_tool == "signature" and self._current_ink_stroke:
            self._current_ink_stroke.append(pos)
            self.viewer.draw_preview_paths(self._pending_ink_strokes + [self._current_ink_stroke])
        elif self.active_tool == "image_insert" and self._drag_origin is not None:
            rect = QRect(self._drag_origin, pos).normalized()
            self.viewer.draw_preview_rect(rect)
        elif self.active_tool == "image_select" and self._image_drag_mode is not None:
            preview_rect = self._compute_image_drag_rect(pos)
            if preview_rect is not None:
                self.viewer.draw_preview_rect(preview_rect)

    def _on_viewer_mouse_release(self, pos: QPoint) -> None:
        if self.active_tool is None:
            self._handle_default_select_release(pos)
            return
        if self.active_tool == "highlight" and self._drag_origin is not None:
            rect = QRect(self._drag_origin, pos).normalized()
            self._drag_origin = None
            self.viewer.clear_preview()
            if rect.width() > 3 and rect.height() > 3 and self._active_edit_page is not None:
                local_rect = self._rect_to_local(rect, self._active_edit_page)
                self._commit_highlight(self._active_edit_page, local_rect)
        elif self.active_tool == "redact" and self._drag_origin is not None:
            rect = QRect(self._drag_origin, pos).normalized()
            self._drag_origin = None
            self.viewer.clear_preview()
            if rect.width() > 3 and rect.height() > 3 and self._active_edit_page is not None:
                local_rect = self._rect_to_local(rect, self._active_edit_page)
                self._commit_redact(self._active_edit_page, local_rect)
        elif self.active_tool == "signature" and self._current_ink_stroke:
            if len(self._current_ink_stroke) > 1:
                self._pending_ink_strokes.append(list(self._current_ink_stroke))
            self._current_ink_stroke = []
            self.viewer.draw_preview_paths(self._pending_ink_strokes)
        elif self.active_tool == "image_insert" and self._drag_origin is not None:
            rect = QRect(self._drag_origin, pos).normalized()
            self._drag_origin = None
            self.viewer.clear_preview()
            if rect.width() > 5 and rect.height() > 5 and self._active_edit_page is not None:
                local_rect = self._rect_to_local(rect, self._active_edit_page)
                self._commit_image_insert(self._active_edit_page, local_rect)
        elif self.active_tool == "image_select" and self._image_drag_mode is not None:
            final_rect = self._compute_image_drag_rect(pos)
            self._image_drag_mode = None
            if (
                final_rect is not None
                and final_rect.width() > 4
                and final_rect.height() > 4
                and self._selected_image is not None
            ):
                self._apply_image_resize(final_rect)
            else:
                self._redraw_image_selection()  # 너무 작은 드래그는 무시하고 기존 선택 표시로 복원

    def _rect_to_local(self, rect_label: QRect, page_index: int) -> QRect:
        """합성 이미지(화면) 좌표계의 사각형을 지정한 페이지 기준 로컬 좌표로 변환."""
        return QRect(
            self._to_local(rect_label.topLeft(), page_index),
            self._to_local(rect_label.bottomRight(), page_index),
        )

    def _commit_highlight(self, page_index: int, rect_label: QRect) -> None:
        pdf_rect = fitz.Rect(
            rect_label.left() / self.zoom,
            rect_label.top() / self.zoom,
            rect_label.right() / self.zoom,
            rect_label.bottom() / self.zoom,
        )
        self._push_undo_snapshot()
        try:
            self.pdf.add_highlight(page_index, pdf_rect)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._refresh_single_thumbnail(page_index)
        self._reload_annotations()
        self._render_current_page()

    def _commit_redact(self, page_index: int, rect_label: QRect) -> None:
        """드래그한 영역을 영구적으로 검게 칠한다 — 하이라이트와 달리 되돌릴 방법이
        앱의 실행 취소(Ctrl+Z)뿐이라, 확인 없이 바로 적용하되 실수했을 때는
        바로 Ctrl+Z로 되돌리도록 안내한다."""
        pdf_rect = fitz.Rect(
            rect_label.left() / self.zoom,
            rect_label.top() / self.zoom,
            rect_label.right() / self.zoom,
            rect_label.bottom() / self.zoom,
        )
        self._push_undo_snapshot()
        try:
            self.pdf.redact_area(page_index, pdf_rect)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._refresh_single_thumbnail(page_index)
        self._render_current_page()

    def _place_note(self, page_index: int, pos: QPoint) -> None:
        text, ok = QInputDialog.getMultiLineText(self, "메모 추가", "메모 내용을 입력하세요:")
        if not ok or not text.strip():
            return
        point_pdf = fitz.Point(pos.x() / self.zoom, pos.y() / self.zoom)
        self._push_undo_snapshot()
        self.pdf.add_note(page_index, point_pdf, text)
        self._refresh_single_thumbnail(page_index)
        self._reload_annotations()
        self._render_current_page()

    def _delete_annotations(self, items: list[dict]) -> None:
        """주석 목록 패널에서 하나 이상 선택해 삭제 요청한 주석들을 실제로
        지운다. list_annotations()가 준 항목(xref 포함)을 그대로 받아 각각
        PdfDocument.delete_annotation()으로 지우고, 영향받은 페이지의 썸네일과
        현재 화면을 새로고침한다."""
        if not self.pdf or not items:
            return
        if not self._require_edit_mode():
            return
        reply = QMessageBox.question(
            self,
            "주석 삭제",
            f"선택한 주석 {len(items)}개를 삭제할까요?" if len(items) > 1 else "이 주석을 삭제할까요?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self._push_undo_snapshot()
        pages_touched: set[int] = set()
        try:
            for a in items:
                self.pdf.delete_annotation(a["page"], a["xref"])
                pages_touched.add(a["page"])
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        for p in pages_touched:
            self._refresh_single_thumbnail(p)
        self._reload_annotations()
        self._render_current_page()

    def _place_stamp(self, page_index: int, pos: QPoint) -> None:
        if self._stamp_choice is None:
            return
        w, h = 120, 40
        x0 = pos.x() / self.zoom - w / 2
        y0 = pos.y() / self.zoom - h / 2
        rect_pdf = fitz.Rect(x0, y0, x0 + w, y0 + h)
        self._push_undo_snapshot()
        self.pdf.add_stamp(page_index, rect_pdf, self._stamp_choice)
        self._refresh_single_thumbnail(page_index)
        self._reload_annotations()
        self._render_current_page()

    # ------------------------------------------------------------------
    # 이미지 편집 (Phase 3): 삽입 / 교체 / 삭제
    # ------------------------------------------------------------------
    _IMAGE_FILE_FILTER = "이미지 파일 (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff);;모든 파일 (*.*)"

    def _commit_image_insert(self, page_index: int, rect_label: QRect) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "삽입할 이미지 선택", "", self._IMAGE_FILE_FILTER)
        if not path:
            return
        pdf_rect = fitz.Rect(
            rect_label.left() / self.zoom,
            rect_label.top() / self.zoom,
            rect_label.right() / self.zoom,
            rect_label.bottom() / self.zoom,
        )
        self._push_undo_snapshot()
        try:
            self.pdf.insert_image(page_index, pdf_rect, path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._refresh_single_thumbnail(page_index)
        self._render_current_page()
        # 삽입 직후 바로 크기/위치를 다듬을 수 있도록 '이미지 선택' 도구로 자동 전환해서
        # 방금 넣은 이미지를 선택해둔다 — 삽입 -> 조정을 한 흐름으로 이어지게 하기 위함.
        center = fitz.Point((pdf_rect.x0 + pdf_rect.x1) / 2, (pdf_rect.y0 + pdf_rect.y1) / 2)
        found = self.pdf.find_image_at_point(page_index, center)
        if found:
            self._set_active_tool("image_select")
            self._set_single_selected_image({"page": page_index, "xref": found["xref"], "rect": found["rect"]})
            self._redraw_image_selection()

    # ------------------------------------------------------------------
    # 이미지 선택 / 크기 조절 / 이동
    # ------------------------------------------------------------------
    def _image_label_rect(self, image: dict) -> QRect | None:
        """이미지 하나(dict: page/xref/rect)의 PDF 좌표 사각형을, 현재 화면(합성
        이미지) 좌표로 변환한다. 그 이미지의 페이지가 지금 화면에 없으면(두 페이지
        모드에서 다른 스프레드로 이동한 경우 등) None을 반환한다."""
        page = image["page"]
        for idx, x0, _width, _height in self._page_layout:
            if idx == page:
                r = image["rect"]
                return QRect(
                    int(x0 + r.x0 * self.zoom),
                    int(r.y0 * self.zoom),
                    max(int(r.width * self.zoom), 1),
                    max(int(r.height * self.zoom), 1),
                )
        return None

    def _selected_image_label_rect(self) -> QRect | None:
        """크기 조절/이동 손잡이 히트 테스트에 쓰는, "활성" 이미지 하나(_selected_image)의
        화면 좌표 사각형. 여러 개가 선택된 상태에서는 _selected_image가 None이라
        같이 None을 반환한다(다중 선택 중에는 크기 조절/이동을 지원하지 않음)."""
        if not self._selected_image:
            return None
        return self._image_label_rect(self._selected_image)

    def _redraw_image_selection(self) -> None:
        rects = []
        for img in self._selected_images:
            r = self._image_label_rect(img)
            if r is not None:
                rects.append(r)
        if rects:
            # 편집이 꺼져 있거나 여러 개가 선택된 상태면 손잡이 없이 테두리만
            # 그려서, 크기 조절이 안 된다는 걸 시각적으로도 알 수 있게 한다.
            self.viewer.draw_selection(rects, show_handles=self._edit_mode_enabled)
        else:
            self.viewer.clear_selection()

    def _hit_test_handle(self, pos: QPoint, rect: QRect) -> int | None:
        """모서리 손잡이 히트 테스트. 0=좌상단, 1=우상단, 2=좌하단, 3=우하단."""
        margin = self.viewer.HANDLE_SIZE  # 손잡이 그림보다 살짝 넉넉하게 잡아 클릭하기 쉽게
        corners = [rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()]
        for idx, corner in enumerate(corners):
            if abs(pos.x() - corner.x()) <= margin and abs(pos.y() - corner.y()) <= margin:
                return idx
        return None

    def _set_single_selected_image(self, image: dict | None) -> None:
        """Ctrl 없이 이미지를 클릭했을 때 호출 — 기존 선택(다중 선택 포함)을 모두
        지우고 이 이미지 하나만(또는 image가 None이면 아예 선택 없음으로) 선택
        상태로 만든다."""
        self._selected_image = image
        self._selected_images = [image] if image is not None else []

    @staticmethod
    def _image_identity_key(image: dict) -> tuple:
        """다중 선택 목록에서 이미지를 구별하는 기준. xref만으로는 부족하다 —
        똑같은 그림을 페이지에 두 번 삽입하면(예: 로고를 복사해 붙임) PyMuPDF가
        내부적으로 같은 임베디드 이미지 객체(xref)를 재사용할 수 있어서, xref만
        보면 서로 다른 두 자리의 이미지가 "같은 것"으로 오인돼 Ctrl+클릭으로 두
        번째를 고르면 첫 번째가 토글 해제되는 버그가 있었다(테스트로 발견). 화면상
        위치(rect)까지 함께 봐야 서로 다른 배치를 구별할 수 있다."""
        r = image["rect"]
        return (image["page"], image["xref"], round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2))

    def _toggle_image_multiselect(self, page_index: int, local_pos: QPoint) -> None:
        """Ctrl+클릭 — 클릭한 이미지를 다중 선택 목록에 추가하거나(이미 있으면)
        빼낸다. 겹쳐진 이미지 중 위에 보이는 것만 대상으로 한다(정확히 그 이미지를
        고르고 싶으면 우클릭 메뉴의 "겹쳐진 이미지 선택"을 쓴다)."""
        point_pdf = fitz.Point(local_pos.x() / self.zoom, local_pos.y() / self.zoom)
        found = self.pdf.find_image_at_point(page_index, point_pdf)
        self._image_drag_mode = None
        if not found:
            return
        candidate = {"page": page_index, "xref": found["xref"], "rect": found["rect"]}
        key = self._image_identity_key(candidate)
        existing_idx = next(
            (i for i, im in enumerate(self._selected_images) if self._image_identity_key(im) == key), None
        )
        if existing_idx is not None:
            del self._selected_images[existing_idx]
        else:
            self._selected_images.append(candidate)
        # 크기 조절/이동은 정확히 하나가 선택돼 있을 때만 의미가 있다.
        self._selected_image = self._selected_images[0] if len(self._selected_images) == 1 else None
        self._redraw_image_selection()

    def _handle_image_select_press(
        self, page_index: int, pos: QPoint, local_pos: QPoint, *, allow_drag: bool = True
    ) -> None:
        if QApplication.keyboardModifiers() & Qt.ControlModifier:
            self._toggle_image_multiselect(page_index, local_pos)
            return

        if allow_drag:
            sel_rect_label = self._selected_image_label_rect()
            if sel_rect_label is not None:
                handle = self._hit_test_handle(pos, sel_rect_label)
                if handle is not None:
                    opposite = {
                        0: sel_rect_label.bottomRight(),
                        1: sel_rect_label.bottomLeft(),
                        2: sel_rect_label.topRight(),
                        3: sel_rect_label.topLeft(),
                    }[handle]
                    self._image_drag_mode = f"resize:{handle}"
                    self._drag_origin = opposite
                    self._active_edit_page = self._selected_image["page"]
                    return
                if sel_rect_label.contains(pos):
                    self._image_drag_mode = "move"
                    self._drag_origin = pos
                    self._image_move_rect_origin = QRect(sel_rect_label)
                    self._active_edit_page = self._selected_image["page"]
                    return

        # 손잡이도, 선택된 이미지 안쪽도 아니면 클릭한 위치에서 새로 선택을 시도한다.
        point_pdf = fitz.Point(local_pos.x() / self.zoom, local_pos.y() / self.zoom)
        found = self.pdf.find_image_at_point(page_index, point_pdf)
        self._image_drag_mode = None
        if found:
            self._set_single_selected_image({"page": page_index, "xref": found["xref"], "rect": found["rect"]})
        else:
            self._set_single_selected_image(None)
        self._redraw_image_selection()

    # ------------------------------------------------------------------
    # 기본(도구 없음) 모드 — 텍스트/이미지 "선택" (다른 프로그램에 복사용)
    # ------------------------------------------------------------------
    def _handle_default_select_press(self, page_index: int | None, pos: QPoint, local_pos: QPoint) -> None:
        if self._selection_mode == "region":
            self._region_drag_origin = pos
            return

        handle = self._hit_test_selection_handle(pos)
        if handle is not None:
            # 손잡이를 눌렀다 — 가장 최근 확정 구간을 글자 단위로 미세조정하는 드래그를
            # 시작한다. 목록에서 잠깐 꺼내 "진행 중" 슬롯(_text_selection)으로 옮기고,
            # 놓으면(release) 다시 목록에 담는다.
            sel = self._text_selections.pop()
            self.pdf.clear_chars_cache()
            self._text_selection = sel
            self._handle_drag_mode = handle
            self._active_edit_page = sel["page"]
            return

        ctrl = bool(QApplication.keyboardModifiers() & Qt.ControlModifier)
        if not ctrl:
            # Ctrl 없이 새로 클릭/드래그를 시작하면 기존 선택(이미지·텍스트 다중
            # 선택 포함)을 모두 지우고 새로 시작한다 — Ctrl을 눌러야 "추가" 선택이다.
            self._selected_image = None
            self._selected_images = []
            self._text_selections = []
            self.viewer.clear_selection()
            self.viewer.clear_text_selection()
        self._text_selection = None
        self._handle_drag_mode = None
        # 새 제스처를 시작하는 시점이므로 글자 캐시를 비운다 — 편집은 드래그 도중에는
        # 일어날 수 없으니 제스처 시작 시점에만 비우면 충분하고, 매번 다시 추출하는
        # 것보다 훨씬 효율적이다.
        self.pdf.clear_chars_cache()

        if self._selection_mode in ("auto", "image"):
            # 편집이 켜져 있으면 이미지 위(또는 이미 선택된 이미지의 손잡이/안쪽)일 때
            # "이미지 선택" 도구와 똑같이 크기 조절/이동까지 되는 기존 로직을 재사용하고,
            # 꺼져 있으면(기본값) 손잡이/이동 없이 선택(복사용)만 된다.
            self._handle_image_select_press(page_index, pos, local_pos, allow_drag=self._edit_mode_enabled)
            if self._selected_images or self._image_drag_mode is not None:
                self._active_edit_page = page_index
                return
            if self._selection_mode == "image":
                # "그림" 전용 모드에서는 이미지가 없으면 텍스트로 넘어가지 않는다.
                return

        # "텍스트" 모드이거나, "자동" 모드에서 이미지가 없었던 경우: 텍스트를 글자
        # 단위로 찾되, 처음 클릭할 때는 단어 경계로 스냅해 기존처럼 단어 단위로
        # 선택되게 한다(글자 하나하나의 정밀 조정은 선택 뒤 손잡이로 한다). 클릭
        # 지점이 어떤 글자에서도 너무 멀면(빈 공간 클릭) 아무 것도 선택하지 않는다.
        point_pdf = fitz.Point(local_pos.x() / self.zoom, local_pos.y() / self.zoom)
        anchor_char = self.pdf.nearest_char_index(page_index, point_pdf, max_distance=self._EMPTY_CLICK_DISTANCE_PT)
        if anchor_char is None:
            self._update_text_selection_overlay()  # ctrl 없이 빈 공간을 클릭했다면 위에서 비운 선택을 화면에도 반영
            return
        w_start, w_end = self.pdf.word_span_at_char(page_index, anchor_char)
        self._text_selection = {"page": page_index, "anchor": w_start, "current": w_end, "pivot": anchor_char}
        self._active_edit_page = page_index
        self._update_text_selection_overlay()

    def _handle_default_select_move(self, pos: QPoint) -> None:
        if self._selection_mode == "region" and self._region_drag_origin is not None:
            rect = QRect(self._region_drag_origin, pos).normalized()
            self.viewer.draw_preview_rect(rect)
            return
        if self._image_drag_mode is not None:
            preview_rect = self._compute_image_drag_rect(pos)
            if preview_rect is not None:
                self.viewer.draw_preview_rect(preview_rect)
            return
        if self._text_selection is None:
            return
        page_index = self._text_selection["page"]
        local_pos = self._to_local(pos, page_index)
        point_pdf = fitz.Point(local_pos.x() / self.zoom, local_pos.y() / self.zoom)
        char_idx = self.pdf.nearest_char_index(page_index, point_pdf)
        if char_idx is None:
            return
        if self._handle_drag_mode is not None:
            # 손잡이 드래그 — 단어 스냅 없이 글자 하나하나 정밀도로 시작/끝 지점만 옮긴다.
            # anchor는 항상 왼쪽(작은 인덱스), current는 항상 오른쪽(큰 인덱스)이 되도록
            # press/move에서 유지해 왔으므로(아래 일반 드래그 분기 참고), "start" 손잡이는
            # anchor를, "end" 손잡이는 current를 갱신하면 된다.
            key = "anchor" if self._handle_drag_mode == "start" else "current"
            self._text_selection[key] = char_idx
            self._update_text_selection_overlay()
            return
        # 일반 드래그 — 처음 누른 지점(pivot)을 기준으로, 지금 가리키는 글자가 속한
        # 단어까지 통째로 포함하도록 매번 anchor/current를 다시 계산한다. pivot보다
        # 뒤(읽기 순서상)면 pivot이 속한 단어의 시작 ~ 지금 단어의 끝까지, 앞이면
        # 지금 단어의 시작 ~ pivot이 속한 단어의 끝까지로 — 어느 방향으로 드래그해도
        # 처음 클릭한 단어는 항상 선택에 포함되고, 지나간 구간은 단어 단위로 늘어난다.
        pivot = self._text_selection["pivot"]
        if char_idx >= pivot:
            start, _ = self.pdf.word_span_at_char(page_index, pivot)
            _, end = self.pdf.word_span_at_char(page_index, char_idx)
        else:
            _, end = self.pdf.word_span_at_char(page_index, pivot)
            start, _ = self.pdf.word_span_at_char(page_index, char_idx)
        self._text_selection["anchor"] = start
        self._text_selection["current"] = end
        self._update_text_selection_overlay()

    def _handle_default_select_release(self, pos: QPoint) -> None:
        if self._selection_mode == "region":
            origin = self._region_drag_origin
            self._region_drag_origin = None
            if origin is not None:
                rect = QRect(origin, pos).normalized()
                self.viewer.clear_preview()
                if rect.width() > 4 and rect.height() > 4 and self.viewer.base_pixmap is not None:
                    self._region_selection_rect = rect
                    self._region_selection_pixmap = self.viewer.base_pixmap.copy(rect)
                    self.viewer.draw_selection([rect], show_handles=False)
                else:
                    self._clear_region_selection()
            return
        if self._image_drag_mode is not None:
            final_rect = self._compute_image_drag_rect(pos)
            self._image_drag_mode = None
            if (
                final_rect is not None
                and final_rect.width() > 4
                and final_rect.height() > 4
                and self._selected_image is not None
            ):
                self._apply_image_resize(final_rect)
            else:
                self._redraw_image_selection()
            return
        if self._text_selection is not None:
            # 드래그로 확정된(또는 손잡이로 미세조정된) 구간을 다중 선택 목록에 반영한다
            # (Ctrl 없이 시작한 드래그였다면 press에서 이미 목록을 비워뒀으므로 그냥 담기면 됨).
            self._text_selection.pop("pivot", None)
            self._text_selections.append(self._text_selection)
            self._text_selection = None
            self._handle_drag_mode = None
            self._update_text_selection_overlay()

    def _handle_points_for_selection(self, sel: dict) -> tuple[QPoint | None, QPoint | None]:
        """선택 구간의 시작/끝 글자 경계를 라벨(화면) 좌표로 변환한다 — 손잡이를
        그릴 위치 계산용. 해당 페이지가 지금 화면에 없으면(두 페이지 모드 등)
        (None, None)을 반환한다."""
        page_index = sel["page"]
        x_offset = None
        for idx, x0, _width, _height in self._page_layout:
            if idx == page_index:
                x_offset = x0
                break
        if x_offset is None:
            return None, None
        lo, hi = min(sel["anchor"], sel["current"]), max(sel["anchor"], sel["current"])
        start_rect = self.pdf.char_rect(page_index, lo)
        end_rect = self.pdf.char_rect(page_index, hi)
        start_pt = None
        end_pt = None
        if start_rect is not None:
            start_pt = QPoint(int(x_offset + start_rect.x0 * self.zoom), int(start_rect.y1 * self.zoom))
        if end_rect is not None:
            end_pt = QPoint(int(x_offset + end_rect.x1 * self.zoom), int(end_rect.y1 * self.zoom))
        return start_pt, end_pt

    def _active_selection_for_handles(self) -> dict | None:
        """손잡이를 그릴 대상 선택 구간 하나. 손잡이를 드래그하는 중이면 그 진행
        중인 구간을 그대로 보여주고, 아니면(드래그 중이 아니면서 확정된 구간이
        있으면) 가장 최근에 확정된 구간에만 손잡이를 보여준다 — 구간을 여러 개
        선택했을 때 전부에 손잡이가 뜨면 번잡하고, 어차피 이어서 조정할 대상은
        보통 마지막으로 만든 구간이다."""
        if self._handle_drag_mode is not None and self._text_selection is not None:
            return self._text_selection
        if self._text_selection is None and self._text_selections:
            return self._text_selections[-1]
        return None

    def _hit_test_selection_handle(self, pos: QPoint) -> str | None:
        """pos(라벨 좌표)가 현재 표시 중인 손잡이 중 하나에 가까우면 "start"/"end"를,
        아니면 None을 반환한다."""
        sel = self._active_selection_for_handles()
        if sel is None:
            return None
        start_pt, end_pt = self._handle_points_for_selection(sel)
        r = self._HANDLE_HIT_RADIUS
        if start_pt is not None and abs(pos.x() - start_pt.x()) <= r and abs(pos.y() - start_pt.y()) <= r:
            return "start"
        if end_pt is not None and abs(pos.x() - end_pt.x()) <= r and abs(pos.y() - end_pt.y()) <= r:
            return "end"
        return None

    def _update_text_selection_overlay(self) -> None:
        if not self._text_selections and self._text_selection is None:
            self.viewer.clear_text_selection()
            return
        label_rects: list[QRect] = []
        for sel in [*self._text_selections, *([self._text_selection] if self._text_selection else [])]:
            page_index = sel["page"]
            x_offset = None
            for idx, x0, _width, _height in self._page_layout:
                if idx == page_index:
                    x_offset = x0
                    break
            if x_offset is None:
                continue  # 이 구간의 페이지가 지금 화면에 없음(두 페이지 모드 등) — 건너뜀
            pdf_rects = self.pdf.selection_line_rects(page_index, sel["anchor"], sel["current"])
            label_rects.extend(
                QRect(
                    int(x_offset + r.x0 * self.zoom),
                    int(r.y0 * self.zoom),
                    max(int(r.width * self.zoom), 1),
                    max(int(r.height * self.zoom), 1),
                )
                for r in pdf_rects
            )
        self.viewer.draw_text_selection(label_rects)
        handle_sel = self._active_selection_for_handles()
        if handle_sel is not None:
            start_pt, end_pt = self._handle_points_for_selection(handle_sel)
            self.viewer.draw_selection_handles(start_pt, end_pt)
        else:
            self.viewer.draw_selection_handles(None, None)

    def _clear_text_selection(self) -> None:
        self._text_selection = None
        self._text_selections = []
        self._handle_drag_mode = None
        self.viewer.clear_text_selection()

    def _clear_all_selection(self) -> None:
        """Esc 키 또는 빈 공간 클릭 — 이미지/텍스트/영역 선택을 전부 취소한다."""
        self._selected_image = None
        self._selected_images = []
        self.viewer.clear_selection()
        self._clear_text_selection()
        self._clear_region_selection()

    def _on_viewer_escape(self) -> None:
        """뷰어에서 Esc를 받았을 때 호출된다(PageViewer.escape_pressed). 전체 화면
        (프레젠테이션) 모드 중이면 그것부터 끄고, 아니면 평소처럼 선택을 취소한다
        — 전체 화면에서 Esc를 눌렀는데 화면은 그대로고 선택만 지워지면 당황스럽다."""
        if self._presentation_mode:
            self._exit_presentation_mode()
            return
        self._clear_all_selection()

    # ------------------------------------------------------------------
    # 전체 화면(프레젠테이션) 모드
    # ------------------------------------------------------------------
    def _toggle_presentation_mode(self) -> None:
        if self._presentation_mode:
            self._exit_presentation_mode()
        else:
            self._enter_presentation_mode()

    def _enter_presentation_mode(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        if self._presentation_mode:
            return
        self._presentation_mode = True
        self._pre_presentation_left_panel_visible = self.left_panel.isVisible()
        self.ribbon.hide()
        self.doc_tabs.hide()
        self.file_bar.hide()
        self.left_panel.hide()
        self.find_bar.hide()
        self.statusBar().hide()
        self.viewer.set_presentation_background(True)
        self.showFullScreen()
        self.fit_page()  # 프레젠테이션답게 페이지 전체가 화면에 꽉 차게
        self.viewer.setFocus()  # Esc/PageUp/PageDown/휠 이동이 바로 먹도록

    def _exit_presentation_mode(self) -> None:
        if not self._presentation_mode:
            return
        self._presentation_mode = False
        self.showNormal()
        self.ribbon.show()
        self.doc_tabs.show()
        self.file_bar.show()
        if self._pre_presentation_left_panel_visible:
            self.left_panel.show()
        self.statusBar().show()
        self.viewer.set_presentation_background(False)
        if self.pdf:
            self._render_current_page()

    def _handle_ctrl_c(self) -> None:
        """Ctrl+C 단축키의 실제 진입점. 좌측 썸네일 패널이나 "구성" 격자 보기에
        키보드 포커스가 있고 선택된 페이지가 있으면 그 페이지(들)를 복사한다 —
        알PDF 등에서 흔한 "페이지를 고르고 Ctrl+C, 다른 자리에서 우클릭 → 붙여넣기"
        흐름을 지원하기 위함(우클릭 메뉴의 "붙여넣기 (뒤에)"가 그대로 받아준다).
        그 외의 경우(뷰어에 포커스가 있어 텍스트/이미지/영역을 선택한 상태)는
        기존처럼 copy_selection()이 처리한다."""
        if self.thumb_panel.hasFocus() and self.selected_pages:
            self._copy_pages(sorted(set(self.selected_pages)))
            return
        self.copy_selection()

    def _handle_ctrl_x(self) -> None:
        """Ctrl+X — 썸네일 패널(좌측이든 "구성" 격자든)에 포커스가 있고 선택된
        페이지가 있으면 그 페이지들을 잘라낸다(_cut_pages() 참고). 이 프로그램에는
        뷰어에서 선택한 텍스트/이미지에 대한 "잘라내기" 개념이 없으므로(내용을
        PDF에서 들어내는 건 검게 칠하기 등 별도 도구의 몫), 그 외의 경우엔 아무
        것도 하지 않는다."""
        if self.thumb_panel.hasFocus() and self.selected_pages:
            self._cut_pages(sorted(set(self.selected_pages)))

    def copy_selection(self, *, collapse_line_breaks: bool = False) -> None:
        """Ctrl+C — 선택된 텍스트(있으면)를 우선 복사하고, 없으면 선택된 이미지를,
        그것도 없으면 "영역" 모드로 캡처해둔 화면 스냅샷을 복사한다. 다른 프로그램
        (워드, 메신저, 이미지 편집기 등)에 그대로 붙여넣을 수 있도록 시스템
        클립보드에 넣는다. 텍스트는 여러 구간(Ctrl+드래그로 추가)을 빈 줄로 이어붙여
        복사하고, 이미지는 정확히 1개가 선택돼 있을 때만 복사할 수 있다(OS 클립보드는
        이미지를 한 번에 하나만 담을 수 있어서 — 여러 개를 한꺼번에 저장하려면 우클릭
        메뉴의 "내보내기"를 쓴다).

        collapse_line_breaks=True면(우클릭 메뉴의 "복사 (줄바꿈 무시)") PDF 화면 폭
        때문에 생긴 줄바꿈을 공백으로 바꿔 문장이 한 줄로 이어지게 복사한다 — 다른
        프로그램에 붙여넣을 때 문장 중간이 끊겨 보이는 걸 피하고 싶을 때 쓴다."""
        if self._region_selection_pixmap is not None:
            QApplication.clipboard().setPixmap(self._region_selection_pixmap)
            self.statusBar().showMessage("선택한 영역을 이미지로 클립보드에 복사했습니다.", 3000)
            return
        if self._text_selections and self.pdf:
            texts = [
                self.pdf.selection_text(sel["page"], sel["anchor"], sel["current"])
                for sel in self._text_selections
            ]
            text = "\n\n".join(t for t in texts if t.strip())
            if collapse_line_breaks:
                text = collapse_wrapped_lines(text)
            if text.strip():
                QApplication.clipboard().setText(text)
                self.statusBar().showMessage("텍스트를 클립보드에 복사했습니다.", 3000)
            return
        if self._selected_images and self.pdf:
            if len(self._selected_images) > 1:
                QMessageBox.information(
                    self,
                    "안내",
                    "여러 이미지가 선택되어 있어 한 번에 복사할 수 없습니다.\n"
                    "우클릭 메뉴의 '선택한 이미지 내보내기'를 사용하거나, 이미지 하나만 선택해 복사하세요.",
                )
                return
            try:
                data = self.pdf.extract_image_bytes(self._selected_images[0]["xref"])
                image = QImage.fromData(data)
                if image.isNull():
                    raise ValueError("이미지 데이터를 해석하지 못했습니다.")
            except Exception as exc:  # noqa: BLE001
                QMessageBox.critical(self, "오류", f"이미지를 복사하지 못했습니다: {exc}")
                return
            QApplication.clipboard().setImage(image)
            self.statusBar().showMessage("이미지를 클립보드에 복사했습니다.", 3000)

    def _save_region_selection_as_image(self) -> None:
        """"영역" 선택 모드로 드래그해 캡처한 화면 스냅샷을 PNG 파일로 저장한다."""
        if self._region_selection_pixmap is None:
            return
        suggested = self._suggest_save_path("region.png", self.pdf.path if self.pdf else None)
        path, _ = QFileDialog.getSaveFileName(self, "이미지로 저장", suggested, "PNG 이미지 (*.png)")
        if not path:
            return
        if not self._region_selection_pixmap.save(path):
            QMessageBox.critical(self, "오류", "이미지를 저장하지 못했습니다.")
            return
        QMessageBox.information(self, "완료", f"이미지를 저장했습니다.\n{path}")

    def _export_selected_images(self) -> None:
        """우클릭 메뉴 — 선택된 이미지(1개 이상)를 PNG 파일로 저장한다. 1개면 파일
        저장 대화상자, 여러 개면 폴더를 골라 image_1.png, image_2.png...로 저장한다
        (여러 이미지를 클립보드 하나로 복사할 수 없는 한계를 우회하는 용도)."""
        if not self._selected_images or not self.pdf:
            return
        if len(self._selected_images) == 1:
            suggested = self._suggest_save_path("image.png", self.pdf.path)
            path, _ = QFileDialog.getSaveFileName(self, "이미지 저장", suggested, "PNG 이미지 (*.png)")
            if not path:
                return
            try:
                data = self.pdf.extract_image_bytes(self._selected_images[0]["xref"])
                image = QImage.fromData(data)
                if image.isNull():
                    raise ValueError("이미지 데이터를 해석하지 못했습니다.")
                if not image.save(path):
                    raise ValueError("파일로 저장하지 못했습니다.")
            except Exception as exc:  # noqa: BLE001
                QMessageBox.critical(self, "오류", f"이미지를 저장하지 못했습니다: {exc}")
                return
            QMessageBox.information(self, "완료", f"이미지를 저장했습니다.\n{path}")
            return

        out_dir = QFileDialog.getExistingDirectory(
            self, "이미지들을 저장할 폴더 선택", self._suggest_save_dir_for_dialog(self.pdf.path)
        )
        if not out_dir:
            return
        saved = 0
        for i, img in enumerate(self._selected_images, start=1):
            try:
                data = self.pdf.extract_image_bytes(img["xref"])
                image = QImage.fromData(data)
                if image.isNull():
                    continue
                image.save(os.path.join(out_dir, f"image_{i}.png"))
                saved += 1
            except Exception:  # noqa: BLE001
                continue
        QMessageBox.information(self, "완료", f"{saved}개 이미지를 저장했습니다.\n{out_dir}")

    def _delete_selected_images(self) -> None:
        """우클릭 메뉴 — 선택된 이미지(1개 이상)를 한 번에 삭제한다."""
        if not self._selected_images or not self.pdf:
            return
        if not self._require_edit_mode():
            return
        reply = QMessageBox.question(
            self,
            "이미지 삭제",
            f"선택한 이미지 {len(self._selected_images)}개를 삭제할까요?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self._push_undo_snapshot()
        pages_touched: set[int] = set()
        try:
            for img in self._selected_images:
                self.pdf.delete_image(img["page"], img["xref"])
                pages_touched.add(img["page"])
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._selected_image = None
        self._selected_images = []
        self.viewer.clear_selection()
        for p in pages_touched:
            self._refresh_single_thumbnail(p)
        self._render_current_page()

    def _select_specific_image(self, page_index: int, image: dict) -> None:
        """우클릭 메뉴의 "겹쳐진 이미지 선택" 서브메뉴 항목 클릭 시 호출 — 겹쳐진
        이미지 중 명시적으로 고른 하나를 (다중 선택 없이) 단일 선택 상태로 만든다."""
        self._set_single_selected_image({"page": page_index, "xref": image["xref"], "rect": image["rect"]})
        self._active_edit_page = page_index
        self._redraw_image_selection()

    def _build_viewer_context_menu(self, local_pos: QPoint | None = None) -> QMenu:
        """뷰어 우클릭 메뉴를 만들기만 하고 실행(exec)은 하지 않는다 — 썸네일 패널의
        _build_thumb_context_menu()와 같은 이유로 구성과 표시를 분리해뒀다.
        local_pos(라벨 좌표계, 우클릭한 지점)를 주면 그 지점에 이미지가 여러 장
        겹쳐 있는지 확인해 "겹쳐진 이미지 선택" 서브메뉴를 추가한다."""
        menu = QMenu(self)
        if self._region_selection_pixmap is not None:
            act = menu.addAction(get_icon("copy_pages"), "선택 영역 복사")
            act.triggered.connect(self.copy_selection)
            act2 = menu.addAction(get_icon("export_image"), "선택 영역을 이미지 파일로 저장")
            act2.triggered.connect(self._save_region_selection_as_image)
        elif self._text_selections:
            act = menu.addAction(get_icon("copy_pages"), "복사")
            act.triggered.connect(self.copy_selection)
            act_flat = menu.addAction(get_icon("copy_pages"), "복사 (줄바꿈 무시)")
            act_flat.triggered.connect(lambda: self.copy_selection(collapse_line_breaks=True))
            act_translate = menu.addAction(get_icon("translate"), "번역")
            act_translate.triggered.connect(self.open_translate_dialog)
        elif self._selected_images:
            if len(self._selected_images) == 1:
                act = menu.addAction(get_icon("copy_pages"), "이미지 복사")
                act.triggered.connect(self.copy_selection)
            n = len(self._selected_images)
            menu.addAction(get_icon("export_image"), f"선택한 이미지 {n}개 내보내기").triggered.connect(
                self._export_selected_images
            )
            menu.addAction(get_icon("image_delete"), f"선택한 이미지 {n}개 삭제").triggered.connect(
                self._delete_selected_images
            )
        else:
            act = menu.addAction("선택된 항목 없음")
            act.setEnabled(False)

        if self.pdf and local_pos is not None:
            resolved = self._resolve_page_at(local_pos)
            if resolved is not None:
                page_index, page_local = resolved
                point_pdf = fitz.Point(page_local.x() / self.zoom, page_local.y() / self.zoom)
                overlapping = self.pdf.find_images_at_point(page_index, point_pdf)
                if len(overlapping) > 1:
                    menu.addSeparator()
                    # menu.addMenu(icon, title)로 만들면 PySide에서 반환된 QMenu의
                    # 소유권이 애매해져 exec() 전에 C++ 객체가 먼저 파괴되는 경우가
                    # 있었다(테스트로 발견) — self를 부모로 직접 만들어 menu.addMenu(기존
                    # 메뉴)로 붙이면 수명이 self(MainWindow)에 확실히 묶인다.
                    submenu = QMenu("겹쳐진 이미지 선택", self)
                    submenu.setIcon(get_icon("image_select"))
                    for i, img in enumerate(overlapping):
                        r = img["rect"]
                        label = f"이미지 {i + 1} ({int(r.width)}×{int(r.height)}pt)"
                        act = submenu.addAction(label)
                        act.triggered.connect(
                            lambda checked=False, pi=page_index, im=img: self._select_specific_image(pi, im)
                        )
                    menu.addMenu(submenu)
        return menu

    def _show_viewer_context_menu(self, local_pos: QPoint, global_pos) -> None:
        if not self.pdf:
            return
        menu = self._build_viewer_context_menu(local_pos)
        menu.exec(global_pos)

    def _compute_image_drag_rect(self, pos: QPoint) -> QRect | None:
        if self._image_drag_mode == "move" and self._image_move_rect_origin is not None:
            delta = pos - self._drag_origin
            return self._image_move_rect_origin.translated(delta)
        if self._image_drag_mode and self._image_drag_mode.startswith("resize:") and self._drag_origin is not None:
            return QRect(self._drag_origin, pos).normalized()
        return None

    def _apply_image_resize(self, final_rect_label: QRect) -> None:
        sel = self._selected_image
        page_index = sel["page"]
        local_rect = self._rect_to_local(final_rect_label, page_index)
        new_pdf_rect = fitz.Rect(
            local_rect.left() / self.zoom,
            local_rect.top() / self.zoom,
            local_rect.right() / self.zoom,
            local_rect.bottom() / self.zoom,
        )
        self._push_undo_snapshot()
        try:
            new_xref = self.pdf.resize_image(page_index, sel["xref"], new_pdf_rect)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._refresh_single_thumbnail(page_index)
        self._render_current_page()
        self._refresh_selected_image_after_change(page_index, new_xref, new_pdf_rect)

    def _refresh_selected_image_after_change(self, page_index: int, new_xref: int, new_rect: fitz.Rect) -> None:
        """resize_image()는 항상 새 xref로 다시 그리므로(기존 xref는 무효화), 선택
        상태를 새 xref/rect로 갱신해야 이후 교체/삭제/재조절이 올바른 대상에 적용된다.
        find_image_at_point()로 다시 찾지 않고 resize_image()가 돌려준 xref를 그대로
        쓰는 이유: 새 사각형이 기존(삭제된) 위치와 겹치면 "유령" 이미지(투명하지만
        구조적으로는 남아있는 기존 배치)가 면적이 더 작아서 먼저 찾힐 수 있기 때문."""
        self._set_single_selected_image({"page": page_index, "xref": new_xref, "rect": new_rect})
        self._redraw_image_selection()

    def replace_selected_image(self) -> None:
        if not self.pdf or not self._selected_image:
            QMessageBox.information(self, "안내", "먼저 '이미지 선택' 도구로 이미지를 클릭해 선택하세요.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "교체할 이미지 선택", "", self._IMAGE_FILE_FILTER)
        if not path:
            return
        sel = self._selected_image
        self._push_undo_snapshot()
        try:
            self.pdf.replace_image(sel["page"], sel["xref"], path)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._refresh_single_thumbnail(sel["page"])
        self._render_current_page()
        self._redraw_image_selection()  # replace_image는 같은 xref/위치를 유지하므로 그대로 재표시

    def delete_selected_image(self) -> None:
        if not self.pdf or not self._selected_image:
            QMessageBox.information(self, "안내", "먼저 '이미지 선택' 도구로 이미지를 클릭해 선택하세요.")
            return
        reply = QMessageBox.question(
            self,
            "이미지 삭제",
            "선택한 이미지를 삭제할까요?\n(같은 이미지가 다른 페이지에도 쓰였다면 그쪽에서도 함께 사라집니다.)",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        sel = self._selected_image
        self._push_undo_snapshot()
        try:
            self.pdf.delete_image(sel["page"], sel["xref"])
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._selected_image = None
        self._selected_images = []
        self.viewer.clear_selection()
        self._refresh_single_thumbnail(sel["page"])
        self._render_current_page()

    def resize_selected_image_dialog(self) -> None:
        if not self.pdf or not self._selected_image:
            QMessageBox.information(self, "안내", "먼저 '이미지 선택' 도구로 이미지를 클릭해 선택하세요.")
            return
        sel = self._selected_image
        rect = sel["rect"]
        dlg = ImageResizeDialog(rect.width, rect.height, self)
        if dlg.exec() != QDialog.Accepted:
            return
        new_w, new_h = dlg.values()
        new_rect = fitz.Rect(rect.x0, rect.y0, rect.x0 + new_w, rect.y0 + new_h)
        self._push_undo_snapshot()
        try:
            new_xref = self.pdf.resize_image(sel["page"], sel["xref"], new_rect)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._refresh_single_thumbnail(sel["page"])
        self._render_current_page()
        self._refresh_selected_image_after_change(sel["page"], new_xref, new_rect)

    # ------------------------------------------------------------------
    # 텍스트 직접 편집 (Phase 4, 오버레이 방식)
    # ------------------------------------------------------------------
    def _edit_text_at(self, page_index: int, pos: QPoint) -> None:
        point_pdf = fitz.Point(pos.x() / self.zoom, pos.y() / self.zoom)
        found = self.pdf.find_text_at_point(page_index, point_pdf)
        if not found:
            QMessageBox.information(self, "안내", "클릭한 위치에서 텍스트를 찾지 못했습니다. 기존 텍스트 위를 클릭해주세요.")
            return
        bg_guess = self.pdf.sample_background_near(page_index, found["bbox"])
        dlg = TextEditDialog(found["text"], bg_guess, self)
        if dlg.exec() != QDialog.Accepted:
            return
        new_text = dlg.new_text()
        if new_text == found["text"]:
            return
        self._push_undo_snapshot()
        try:
            self.pdf.replace_text_span(
                page_index,
                found["bbox"],
                new_text,
                font_hint=found["font"],
                size=found["size"],
                color=_color_int_to_rgb(found["color"]),
                flags=found["flags"],
                bg_color=dlg.bg_color(),
            )
        except PdfEngineError as exc:
            QMessageBox.critical(self, "오류", str(exc))
            self._pop_undo_snapshot_on_failure()
            return
        self._refresh_single_thumbnail(page_index)
        self._render_current_page()

    def _commit_signature(self) -> None:
        if not self.pdf:
            return
        if not self._pending_ink_strokes:
            QMessageBox.information(self, "안내", "먼저 페이지 위에 마우스로 서명을 그려주세요.")
            return
        page_index = self._signature_page_index if self._signature_page_index is not None else self.current_page
        pdf_strokes = [
            [
                (
                    self._to_local(p, page_index).x() / self.zoom,
                    self._to_local(p, page_index).y() / self.zoom,
                )
                for p in stroke
            ]
            for stroke in self._pending_ink_strokes
        ]
        self._push_undo_snapshot()
        self.pdf.add_ink(page_index, pdf_strokes)
        self._pending_ink_strokes = []
        self._signature_page_index = None
        self.viewer.clear_preview()
        self._refresh_single_thumbnail(page_index)
        self._reload_annotations()
        self._render_current_page()
        QMessageBox.information(self, "완료", "서명이 추가되었습니다. '저장'을 눌러 반영하세요.")

    def _cancel_signature(self) -> None:
        self._pending_ink_strokes = []
        self._current_ink_stroke = []
        self._signature_page_index = None
        self.viewer.clear_preview()

    # ------------------------------------------------------------------
    # 양식 필드 채우기 (Phase 2)
    # ------------------------------------------------------------------
    def open_form_fields(self) -> None:
        if not self.pdf:
            QMessageBox.information(self, "안내", "먼저 PDF를 열어주세요.")
            return
        if not self._require_edit_mode():
            return
        fields = self.pdf.list_form_fields()
        dlg = FormFieldsDialog(fields, self)
        if dlg.exec() != QDialog.Accepted or not fields:
            return
        self._push_undo_snapshot()
        for page_index, field_name, value in dlg.values():
            self.pdf.set_form_field_value(page_index, field_name, value)
        self._reload_thumbnails()
        self._render_current_page()
        QMessageBox.information(self, "완료", "양식 필드 값이 반영되었습니다. '저장'을 눌러 저장하세요.")

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        for doc in self._documents:
            if not self._confirm_close_document(doc):
                event.ignore()
                return
        for doc in self._documents:
            if doc.pdf:
                doc.pdf.close()
        super().closeEvent(event)
