"""
ui/viewer.py
------------
중앙 페이지 뷰어. QScrollArea 안에 현재 페이지 QPixmap을 표시한다.

주의(버그 수정 이력): 이전 버전은 QLabel을 QVBoxLayout이 있는 컨테이너 QWidget으로
한 번 감싸서 QScrollArea.setWidget()에 넣었는데, setWidgetResizable(True) 상태에서는
QScrollArea가 그 컨테이너를 뷰포트 크기에 맞춰 강제로 줄여버려서 페이지가 뷰포트보다
크면(확대했거나 페이지가 길면) 아래쪽 내용이 잘려 보이는 문제가 있었다.
(스크롤바가 생기지 않고 그냥 잘림)
지금은 QLabel을 컨테이너 없이 QScrollArea의 위젯으로 직접 넣고, 페이지를 표시할 때
label.setFixedSize(pixmap.size())로 크기를 고정해서 QScrollArea가 절대 줄이지 못하게
한다 — 그러면 뷰포트보다 페이지가 클 때 스크롤바가 정상적으로 나타난다.

Phase 2: 주석(하이라이트/서명) 도구를 위해 페이지 라벨에서 마우스 이벤트를 신호로
내보내는 PageLabel을 추가했다. 실제 주석 반영은 MainWindow가 PyMuPDF로 처리하고,
드래그 중에는 여기서 임시 미리보기만 그려준다(확정 전 시각 피드백).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal, QPoint, QRect
from PySide6.QtGui import QPixmap, QPainter, QColor, QPen, QPolygon
from PySide6.QtWidgets import QScrollArea, QLabel, QWidget, QSizePolicy


class PageLabel(QLabel):
    """페이지 이미지를 표시하면서 주석 도구용 마우스 이벤트를 신호로 내보내는 라벨.

    마우스 왼쪽 버튼에만 반응한다 — 오른쪽 클릭까지 드래그 제스처로 처리해버리면
    (예: 하이라이트 드래그 시작) 오른쪽 클릭으로 메뉴를 띄우려 할 때 엉뚱하게
    도구가 발동해버리는 문제가 있었다. 오른쪽 클릭은 별도로 context_menu_requested로
    내보내서, 기본(도구 없음) 모드에서 선택한 텍스트/이미지를 "복사" 메뉴로 복사할 수
    있게 한다."""

    mouse_pressed = Signal(QPoint)
    mouse_moved = Signal(QPoint)
    mouse_released = Signal(QPoint)
    context_menu_requested = Signal(QPoint, QPoint)  # (라벨 좌표, 전역 좌표)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.mouse_pressed.emit(event.position().toPoint())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if event.buttons() & Qt.LeftButton:
            self.mouse_moved.emit(event.position().toPoint())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.mouse_released.emit(event.position().toPoint())
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        # 라벨 좌표도 함께 보내는 이유: 우클릭 메뉴에서 "이 지점에 겹쳐진 이미지
        # 목록"을 보여주려면 어느 페이지의 어느 좌표를 우클릭했는지 알아야 한다.
        self.context_menu_requested.emit(event.pos(), event.globalPos())


class PageViewer(QScrollArea):
    """페이지다운/업 키와 마우스 스크롤로 페이지를 넘기고 싶다는 요청에 따라,
    이 위젯이 직접 페이지 전환 시점을 판단해 신호로 내보낸다 (실제 페이지 이동은
    MainWindow.next_page()/prev_page()가 담당).

    확대한 페이지는 뷰포트보다 커서 스크롤이 필요할 수 있으므로, 무조건 휠 한 번에
    페이지가 넘어가면 오히려 불편하다. 그래서 마우스 휠은 '이미 페이지 맨 위/아래까지
    스크롤된 상태에서 같은 방향으로 한 번 더 굴렸을 때만' 페이지를 전환하고, 그
    전까지는 평소처럼 페이지 안에서 스크롤한다. 반면 Page Up/Down 키는 스크롤 위치와
    무관하게 곧바로 이전/다음 페이지로 넘어가도록 했다 — PDF 리더에서 흔한 동작이며,
    페이지 안에서 세밀하게 훑어보고 싶을 땐 마우스 휠을 쓰면 되기 때문이다.
    """

    next_page_requested = Signal()
    prev_page_requested = Signal()
    zoom_requested = Signal(int)  # +1: 확대, -1: 축소 (Ctrl+휠)
    escape_pressed = Signal()  # Esc — 선택 취소용(MainWindow._clear_all_selection)

    _BG_NORMAL = "#d9d9d9"
    _BG_PRESENTATION = "#000000"  # 전체 화면(프레젠테이션) 모드 — 검은 배경

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet(f"QScrollArea {{ background: {self._BG_NORMAL}; border: none; }}")
        self.viewport().setStyleSheet(f"background: {self._BG_NORMAL};")
        self.setFocusPolicy(Qt.StrongFocus)

        self.label = PageLabel()
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setWidget(self.label)

        self.base_pixmap: QPixmap | None = None
        self._is_empty = True
        # "단일/두 페이지 스크롤링" 모드에서만 페이지 경계에서 휠로 다음/이전 페이지로
        # 자동 전환한다 — "보기"(비-스크롤링) 모드에서는 명시적 이동(버튼/키)만 허용.
        self._continuous_scroll = True
        # 이미지 선택 도구가 선택 중인 이미지들 주위에 그리는 사각형들(라벨 좌표계),
        # draw_preview_*와 달리 다음 렌더링 전까지 계속 유지되는 표시라 별도로 관리.
        # Ctrl+클릭으로 여러 이미지를 선택할 수 있어 리스트다 — 크기 조절 손잡이는
        # 정확히 하나만 선택됐을 때만 그린다(여러 개를 한 번에 크기 조절하는 기능은
        # 없으므로, 손잡이가 있으면 오히려 "드래그하면 바뀌나?"라는 혼란을 준다).
        self._selection_rects: list[QRect] = []
        self._selection_show_handles = True
        # 기본(도구 없음) 모드에서 드래그로 선택한 텍스트 — 줄 단위 사각형 목록
        # (여러 줄에 걸친 선택은 줄마다 너비가 다르므로 사각형 하나로 못 그림).
        self._text_selection_rects: list[QRect] = []
        # 전체 문서 검색(Ctrl+F)에서 현재 페이지의 검색 결과 위치. 텍스트 드래그
        # 선택(파란색)과 시각적으로 구분되도록 다른 색(주황)으로 그린다.
        self._search_highlight_rects: list[QRect] = []
        # 텍스트 선택을 글자 단위로 미세조정하는 물방울 모양 손잡이(라벨 좌표계).
        # 둘 다 None이면 그리지 않는다(선택이 없거나, 드래그로 새로 만드는 중이거나,
        # 여러 구간이 선택돼 마지막 구간에만 손잡이를 보여줄 때 등).
        self._text_handle_start: QPoint | None = None
        self._text_handle_end: QPoint | None = None
        self.show_empty()

    def set_continuous_scroll(self, enabled: bool) -> None:
        self._continuous_scroll = enabled

    def set_presentation_background(self, enabled: bool) -> None:
        """전체 화면(프레젠테이션) 모드 진입/종료 시 배경을 검정/기본 회색으로 바꾼다.
        페이지 자체(흰 배경)의 스타일은 restore_page_style()이 따로 관리하므로 여기서는
        건드리지 않는다 — 이건 페이지 "바깥" 여백의 배경색이다."""
        color = self._BG_PRESENTATION if enabled else self._BG_NORMAL
        self.setStyleSheet(f"QScrollArea {{ background: {color}; border: none; }}")
        self.viewport().setStyleSheet(f"background: {color};")

    def show_pixmap(self, pixmap: QPixmap) -> None:
        self._is_empty = False
        self.base_pixmap = pixmap
        self._selection_rects = []  # 새로 렌더링된 페이지에서는 이전 선택 표시가 무의미해짐
        self._text_selection_rects = []
        self._search_highlight_rects = []
        self._text_handle_start = None
        self._text_handle_end = None
        self.label.setStyleSheet("background: white; border: 1px solid #bbb;")
        self.label.setPixmap(pixmap)
        # 컨테이너 없이 라벨을 바로 스크롤 영역에 넣었으므로, 크기를 명시적으로
        # '고정'해야 QScrollArea가 뷰포트에 맞춰 억지로 줄이지 않고 스크롤바를 만든다.
        self.label.setFixedSize(pixmap.size())
        # 새 페이지는 항상 맨 위부터 보이도록 스크롤 위치를 초기화한다.
        self.verticalScrollBar().setValue(0)
        self.horizontalScrollBar().setValue(0)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if event.modifiers() & Qt.ControlModifier:
            # Ctrl+휠: 스크롤 대신 확대/축소. 빈 화면이어도 동작(문서를 막 열기 전에도
            # 무해하게 무시되도록 MainWindow 쪽에서 pdf 없으면 다시 무시함).
            direction = 1 if event.angleDelta().y() > 0 else -1
            self.zoom_requested.emit(direction)
            event.accept()
            return
        if self._is_empty:
            super().wheelEvent(event)
            return
        if not self._continuous_scroll:
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        vbar = self.verticalScrollBar()
        if delta < 0 and vbar.value() >= vbar.maximum():
            # 이미 페이지 맨 아래 — 계속 아래로 굴리면 다음 페이지로.
            self.next_page_requested.emit()
            event.accept()
            return
        if delta > 0 and vbar.value() <= vbar.minimum():
            # 이미 페이지 맨 위 — 계속 위로 굴리면 이전 페이지로.
            self.prev_page_requested.emit()
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if not self._is_empty and event.key() == Qt.Key_PageDown:
            self.next_page_requested.emit()
            event.accept()
            return
        if not self._is_empty and event.key() == Qt.Key_PageUp:
            self.prev_page_requested.emit()
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def show_empty(self) -> None:
        self._is_empty = True
        self.base_pixmap = None
        self.label.setPixmap(QPixmap())
        self.label.setText("PDF 파일을 열어 편집을 시작하세요\n\n(홈 탭 → '열기' 버튼)")
        self.label.setStyleSheet(
            "background: transparent; border: none; color: #888; font-size: 15px;"
        )
        self.label.setFixedSize(self.viewport().size())

    def restore_page_style(self) -> None:
        self.label.setStyleSheet("background: white; border: 1px solid #bbb;")

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._is_empty:
            self.label.setFixedSize(self.viewport().size())

    # -- 주석 도구 미리보기 (Phase 2) ----------------------------------------
    def draw_preview_rect(self, rect: QRect) -> None:
        """하이라이트 드래그 중 임시 사각형을 그려 시각 피드백을 준다."""
        if self.base_pixmap is None:
            return
        composed = QPixmap(self.base_pixmap)
        painter = QPainter(composed)
        painter.setPen(QPen(QColor(230, 170, 0), 2))
        painter.setBrush(QColor(255, 235, 59, 90))
        painter.drawRect(rect)
        painter.end()
        self.label.setPixmap(composed)

    def draw_preview_paths(self, strokes: list[list[QPoint]]) -> None:
        """서명(잉크) 드래그 중 지금까지 그린 선을 임시로 겹쳐 보여준다."""
        if self.base_pixmap is None:
            return
        composed = QPixmap(self.base_pixmap)
        painter = QPainter(composed)
        pen = QPen(QColor(20, 60, 200), 3)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        for stroke in strokes:
            for i in range(1, len(stroke)):
                painter.drawLine(stroke[i - 1], stroke[i])
        painter.end()
        self.label.setPixmap(composed)

    def clear_preview(self) -> None:
        self._redraw_base_with_selection()

    # -- 이미지 선택 표시 (크기 조절 핸들) ------------------------------------
    HANDLE_SIZE = 8

    def draw_selection(self, rects: list[QRect], show_handles: bool = True) -> None:
        """선택된 이미지(들) 주위에 사각형 테두리를 그린다. 여러 개(Ctrl+클릭 다중
        선택)를 한 번에 그릴 수 있다 — 크기 조절 손잡이는 rects가 정확히 1개이고
        show_handles=True일 때만 그린다(편집이 꺼진 "선택만" 상태이거나 여러 개가
        선택된 상태에서는 손잡이를 빼서, 드래그해도 크기가 안 바뀐다는 걸 시각적으로도
        알 수 있게 한다). draw_preview_*와 달리 다음 draw_selection/clear_selection/
        show_pixmap 호출 전까지 계속 유지되는 표시다(선택 상태를 나타내는 용도)."""
        self._selection_rects = rects
        self._selection_show_handles = show_handles
        self._redraw_base_with_selection()

    def clear_selection(self) -> None:
        self._selection_rects = []
        self._redraw_base_with_selection()

    # -- 기본(도구 없음) 모드의 텍스트 드래그 선택 표시 -----------------------
    def draw_text_selection(self, rects: list[QRect]) -> None:
        """드래그로 선택한 텍스트를 줄 단위 반투명 사각형들로 표시한다.
        draw_selection()(이미지 선택 테두리+손잡이)과 동시에 켜지는 일은 없지만,
        내부적으로는 서로 독립적으로 관리한다."""
        self._text_selection_rects = rects
        self._redraw_base_with_selection()

    def clear_text_selection(self) -> None:
        if self._text_selection_rects or self._text_handle_start or self._text_handle_end:
            self._text_selection_rects = []
            self._text_handle_start = None
            self._text_handle_end = None
            self._redraw_base_with_selection()

    # -- 텍스트 선택 미세조정용 물방울 손잡이 (모바일 스타일) -------------------
    TEXT_HANDLE_RADIUS = 6  # 이미지 선택의 HANDLE_SIZE(크기 조절용, 정사각형)와는
    # 별개 개념 — 이건 텍스트 선택 시작/끝 지점을 가리키는 물방울 모양이다.

    def draw_selection_handles(self, start_point: QPoint | None, end_point: QPoint | None) -> None:
        """텍스트 선택 구간의 시작/끝 지점에 손잡이를 그린다(둘 다 None이면 숨김).
        점은 선택된 글자의 실제 경계(라벨 좌표)를 가리켜야 한다 — 손잡이 자체는
        그 점 바로 아래에 매달린 모양으로 그려진다."""
        self._text_handle_start = start_point
        self._text_handle_end = end_point
        self._redraw_base_with_selection()

    def _draw_teardrop_handle(self, painter: QPainter, point: QPoint) -> None:
        r = self.TEXT_HANDLE_RADIUS
        circle_center = QPoint(point.x(), point.y() + r + 3)
        triangle = QPolygon(
            [point, QPoint(point.x() - r, point.y() + r + 3), QPoint(point.x() + r, point.y() + r + 3)]
        )
        painter.drawPolygon(triangle)
        painter.drawEllipse(circle_center, r, r)

    # -- 전체 문서 검색(Ctrl+F) 결과 표시 -------------------------------------
    def draw_search_highlights(self, rects: list[QRect]) -> None:
        self._search_highlight_rects = rects
        self._redraw_base_with_selection()

    def clear_search_highlights(self) -> None:
        if self._search_highlight_rects:
            self._search_highlight_rects = []
            self._redraw_base_with_selection()

    def scroll_to_rect(self, rect: QRect) -> None:
        """지정한 라벨 좌표 사각형이 보이도록 스크롤한다(검색 결과로 이동할 때 사용)."""
        self.ensureVisible(rect.center().x(), rect.center().y(), 80, 120)

    def _redraw_base_with_selection(self) -> None:
        if self.base_pixmap is None:
            return
        if (
            not self._selection_rects
            and not self._text_selection_rects
            and not self._search_highlight_rects
            and self._text_handle_start is None
            and self._text_handle_end is None
        ):
            self.label.setPixmap(self.base_pixmap)
            return
        composed = QPixmap(self.base_pixmap)
        painter = QPainter(composed)
        if self._text_selection_rects:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(61, 133, 224, 90))
            for tr in self._text_selection_rects:
                painter.drawRect(tr)
        if self._search_highlight_rects:
            painter.setPen(QPen(QColor(230, 126, 0), 2))
            painter.setBrush(QColor(255, 165, 0, 110))
            for sr in self._search_highlight_rects:
                painter.drawRect(sr)
        # 손잡이는 선택된 이미지가 정확히 하나일 때만 그린다 — 여러 개를 한 번에
        # 크기 조절하는 기능은 없으므로, 다중 선택 상태에서 손잡이가 보이면
        # "드래그하면 다 같이 바뀌나?"라는 오해를 줄 수 있다.
        draw_handles = self._selection_show_handles and len(self._selection_rects) == 1
        painter.setPen(QPen(QColor(0, 120, 215), 2, Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        for r in self._selection_rects:
            painter.drawRect(r)
        if draw_handles:
            r = self._selection_rects[0]
            half = self.HANDLE_SIZE // 2
            painter.setPen(QPen(QColor(0, 120, 215), 1))
            painter.setBrush(QColor(255, 255, 255))
            for corner in (r.topLeft(), r.topRight(), r.bottomLeft(), r.bottomRight()):
                painter.drawRect(corner.x() - half, corner.y() - half, self.HANDLE_SIZE, self.HANDLE_SIZE)
        if self._text_handle_start is not None or self._text_handle_end is not None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 120, 215))
            if self._text_handle_start is not None:
                self._draw_teardrop_handle(painter, self._text_handle_start)
            if self._text_handle_end is not None:
                self._draw_teardrop_handle(painter, self._text_handle_end)
        painter.end()
        self.label.setPixmap(composed)
