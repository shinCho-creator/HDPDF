"""
ui/thumbnail_panel.py
----------------------
좌측 페이지 썸네일 패널. 첨부 참고 이미지처럼 페이지 이미지 + 번호를 세로로 나열.
다중 선택을 지원해 회전/삭제/추출 등에 사용한다.

드래그로 순서를 바꿀 수 있고(마우스 이벤트를 직접 처리 — 아래 설명 참고), 우클릭하면
복사/붙여넣기/삭제/회전/추출/이미지 내보내기 메뉴를 띄울 수 있도록 시그널을 내보낸다
(실제 메뉴 구성과 동작은 MainWindow가 담당 — 이 위젯은 "우클릭했다"/"순서가 바뀌었다"
는 사실만 알림).

드래그 재정렬을 Qt의 표준 드래그 앤 드롭(InternalMove)으로 구현하지 않는다: 처음엔
그 방식으로 만들었지만, 실제 사용해보니 세 가지 서로 다른 원인(덮어쓰기 모드 기본값,
내부 모델이 변경 신호를 안 냄, 항목에 드롭 허용 플래그가 기본으로 빠져 있음)이 겹쳐
있었고, 그 셋을 다 고쳐도 여전히 실제 마우스로는 순서가 안 바뀐다는 보고를 받았다.
Qt의 드래그 앤 드롭은 `QDrag`/MIME 데이터/드롭 인디케이터 계산 등 여러 내부 단계를
거치는 데다, 화면 없는(offscreen) 자동화 테스트로는 실제 드래그 제스처 자체를 재현할
수 없어 각 단계를 검증하기도 어려웠다 — 그래서 그 메커니즘 전체를 걷어내고,
`mousePressEvent`/`mouseMoveEvent`/`mouseReleaseEvent`를 직접 오버라이드해 마우스
버튼을 누른 채 옮기는 동작을 이 위젯이 스스로 추적하는 방식으로 바꿨다. `QDrag`/MIME/
드롭 인디케이터/아이템 플래그 등 Qt의 내부 상태에 전혀 기대지 않으므로, 적어도 "왜
안 되는지" 추론 가능한 범위 안에 있다.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal, QSize, QRect
from PySide6.QtGui import QPixmap, QIcon, QPainter, QPen, QColor
from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QAbstractItemView

# 페이지 썸네일은 대부분 세로로 긴 문서(A4 등)라 폭 대비 높이가 이 비율을 잘
# 넘지 않는다 — set_thumb_width()가 iconSize를 이 비율로 넉넉하게 잡아두면,
# 실제 페이지 비율이 이보다 덜 길쭉해도(가로로 넓은 페이지 포함) 아이콘이
# 줄어들지 않고 원래 크기 그대로 그려진다(Qt는 아이콘이 iconSize보다 작으면
# 확대하지 않고 원래 크기로, 크면 줄여서 그린다).
_THUMB_ASPECT = 1.6


class ThumbnailPanel(QListWidget):
    page_activated = Signal(int)  # 더블클릭/클릭 시 해당 페이지로 이동
    selection_changed = Signal(list)  # 선택된 페이지 인덱스 목록
    context_menu_requested = Signal(object)  # 우클릭 전역 좌표(QPoint) — menu.exec()에 바로 사용
    pages_reordered = Signal(list)  # 드래그로 바뀐 뒤의 새 순서(원래 페이지 인덱스 목록)
    width_changed = Signal(int)  # 패널 뷰포트 폭이 바뀔 때(스플리터 드래그 등) 새 폭(px)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListWidget.IconMode)
        self.setFlow(QListWidget.TopToBottom)
        self.setWrapping(False)
        self.setResizeMode(QListWidget.Adjust)
        self.setMovement(QListWidget.Static)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setSpacing(8)
        self.setUniformItemSizes(False)
        self.setIconSize(QSize(170, 240))
        # 이 패널은 항상 폭에 맞춰 썸네일을 다시 스케일하므로(add_page/update_page가
        # scaledToWidth로 그림) 가로 스크롤은 애초에 필요 없다 — 계속 켜져 있으면
        # (특히 iconSize/sizeHint 계산이 살짝 어긋나는 경계값에서) 쓸모없는 가로
        # 스크롤바가 나타나 혼란만 준다.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Qt 표준 드래그 앤 드롭(InternalMove)은 쓰지 않는다 — 클래스 docstring
        # 참고. 여기서는 명시적으로 꺼서 Qt의 기본 드래그 인식/드롭 처리 코드가
        # mousePressEvent/mouseMoveEvent/mouseReleaseEvent 오버라이드와 경쟁하지
        # 않게 한다.
        self.setDragDropMode(QAbstractItemView.NoDragDrop)
        self.setDragEnabled(False)
        self.setAcceptDrops(False)
        # 드래그 중 커서 아래 항목을 눌러도(rubber-band) 선택이 흐트러지지 않도록.
        self._press_pos = None  # QPoint | None — 왼쪽 버튼을 누른 지점(드래그 시작 판정용)
        self._press_row = None  # int | None — 그 지점의 항목 행 번호
        self._dragging_rows: list[int] = []  # 실제로 드래그 중인(옮길) 행 번호들
        self._drag_active = False  # 드래그 임계 거리를 넘어 "진짜 드래그"로 인정됐는지
        self._drop_indicator_rect = None  # QRect | None — 드래그 중 "여기에 놓인다"는 삽입선
        self.setStyleSheet(
            """
            QListWidget { background: #ececec; border: none; }
            QListWidget::item { background: transparent; }
            QListWidget::item:selected {
                background: #ffe0dc;
                border: 1px solid #d0271d;
                border-radius: 3px;
            }
            """
        )
        self.itemClicked.connect(self._on_item_clicked)
        self.itemSelectionChanged.connect(self._on_selection_changed)
        self._thumb_width = 150

    def set_grid_mode(self, enabled: bool) -> None:
        """"구성" 탭에서 쓰는 전체 페이지 격자 보기 켜기/끄기. 기본값(꺼짐)은 좌측
        패널에 쓰이는 세로 한 줄 목록이고, 켜면 여러 열로 자연스럽게 줄바꿈되는
        격자 레이아웃이 된다. 열 개수는 뷰포트 폭에 따라 Qt가 알아서 맞춰준다
        (IconMode + Wrapping이면 기본 제공되는 동작이라, 흐름 방향/줄바꿈 여부/
        여백만 바꾸면 된다). 같은 위젯 인스턴스를 좌측 패널과 "구성" 중앙 보기
        사이에서 재사용하므로(썸네일 렌더링 파이프라인·선택 상태·드래그 재정렬을
        중복 구현하지 않기 위해), 모드 전환은 이 메서드 하나로 다 처리된다."""
        self.setFlow(QListWidget.LeftToRight if enabled else QListWidget.TopToBottom)
        self.setWrapping(enabled)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded if enabled else Qt.ScrollBarAlwaysOff)
        self.setSpacing(16 if enabled else 8)

    def set_thumb_width(self, width: int) -> None:
        self._thumb_width = width
        # 이전에는 iconSize가 초기값(170x240)에 고정돼 있어서, 패널을 넓게
        # 드래그해 _thumb_width가 커져도 sizeHint(항목이 차지하는 자리)만 커지고
        # 실제 아이콘은 계속 옛 iconSize 안에 맞춰 그려졌다(더 큰 아이콘을 좁은
        # iconSize 상자에 밀어넣으며 축소) — 그래서 항목 박스는 넓어지는데 안의
        # 그림은 그대로라 주변에 빈 여백(간격이 커 보이는 원인)이 생겼다.
        self.setIconSize(QSize(width, int(width * _THUMB_ASPECT)))

    @property
    def thumb_width(self) -> int:
        return self._thumb_width

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.width_changed.emit(self.viewport().width())

    def clear_pages(self) -> None:
        self.clear()

    def add_page(self, index: int, pixmap: QPixmap, label: str | None = None) -> None:
        item = QListWidgetItem()
        scaled = pixmap.scaledToWidth(self._thumb_width, Qt.SmoothTransformation)
        item.setIcon(QIcon(scaled))
        item.setText(label or str(index + 1))
        item.setTextAlignment(Qt.AlignHCenter)
        item.setData(Qt.UserRole, index)
        item.setSizeHint(QSize(self._thumb_width + 20, scaled.height() + 30))
        self.addItem(item)

    def update_page(self, index: int, pixmap: QPixmap) -> None:
        """페이지 개수/순서가 그대로인 채 한 페이지 내용만 바뀌었을 때, 목록 전체를
        다시 만들지 않고 해당 항목의 섬네일 이미지만 바꾼다(성능 최적화용 —
        MainWindow._refresh_single_thumbnail() 참고)."""
        for i in range(self.count()):
            item = self.item(i)
            if item.data(Qt.UserRole) == index:
                scaled = pixmap.scaledToWidth(self._thumb_width, Qt.SmoothTransformation)
                item.setIcon(QIcon(scaled))
                item.setSizeHint(QSize(self._thumb_width + 20, scaled.height() + 30))
                break

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        idx = item.data(Qt.UserRole)
        if idx is not None:
            self.page_activated.emit(idx)

    def _on_selection_changed(self) -> None:
        indices = [it.data(Qt.UserRole) for it in self.selectedItems()]
        self.selection_changed.emit(indices)

    def select_page(self, index: int) -> None:
        for i in range(self.count()):
            item = self.item(i)
            if item.data(Qt.UserRole) == index:
                self.setCurrentItem(item)
                self.scrollToItem(item)
                break

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        item = self.itemAt(event.pos())
        if item is not None and item not in self.selectedItems():
            # 우클릭한 항목이 기존 선택에 없으면 그 항목만 선택하고 메뉴를 띄운다
            # (탐색기 등에서 흔히 보는 동작).
            self.clearSelection()
            item.setSelected(True)
            self.setCurrentItem(item)
        self.context_menu_requested.emit(event.globalPos())

    # -- 드래그로 순서 바꾸기 (Qt 표준 드래그 앤 드롭 대신 직접 구현 — 클래스
    # docstring의 이유 참고) --------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        super().mousePressEvent(event)
        if event.button() == Qt.LeftButton:
            item = self.itemAt(event.pos())
            if item is not None:
                self._press_pos = event.pos()
                self._press_row = self.row(item)
            else:
                self._press_pos = None
                self._press_row = None

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_row is not None and (event.buttons() & Qt.LeftButton):
            if not self._drag_active:
                moved = (event.pos() - self._press_pos).manhattanLength()
                if moved < QApplication.startDragDistance():
                    return  # 아직 "누른 채 살짝 움직인" 수준 — 드래그로 인정하지 않는다
                # 임계 거리를 넘은 순간 "진짜 드래그"로 확정하고, 그 시점의 선택
                # 상태를 그대로 옮길 대상으로 굳힌다(다중 선택 중 하나를 끌면
                # 선택된 전부가 함께 움직이는 게 자연스럽다).
                self._drag_active = True
                self._dragging_rows = sorted({self.row(it) for it in self.selectedItems()})
                if not self._dragging_rows:
                    self._dragging_rows = [self._press_row]
                self.setCursor(Qt.ClosedHandCursor)
            # 드래그 중에는 지금 놓으면 어디에 끼워질지 삽입선으로 미리 보여준다.
            target_item, target_row, after_target = self._drop_target_at(event.pos())
            self._drop_indicator_rect = self._indicator_rect_for(target_item, target_row, after_target)
            self.viewport().update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_active and event.button() == Qt.LeftButton:
            self.unsetCursor()
            dragged_rows = self._dragging_rows
            target_item, target_row, after_target = self._drop_target_at(event.pos())
            self._drag_active = False
            self._dragging_rows = []
            self._press_pos = None
            self._press_row = None
            self._drop_indicator_rect = None
            self.viewport().update()
            if target_row is not None and target_row in dragged_rows:
                event.accept()  # 자기 자신 위에 놓음 — 아무 것도 하지 않음
                return
            all_values = [self.item(i).data(Qt.UserRole) for i in range(self.count())]
            new_order = self._reordered_values(all_values, dragged_rows, target_row, after_target)
            event.accept()
            if new_order != all_values:
                self.pages_reordered.emit(new_order)
            return
        self._press_pos = None
        self._press_row = None
        super().mouseReleaseEvent(event)

    def _drop_target_at(self, pos):
        """pos(뷰포트 좌표)에 지금 놓으면 어느 항목의 앞/뒤에 끼워질지 계산한다.
        (item, row, after) 튜플을 반환하며, 빈 자리를 가리키면 (None, None, False)다.
        드래그 미리보기(mouseMoveEvent)와 실제 드롭 처리(mouseReleaseEvent)가 똑같은
        기준으로 판단해야 "보여준 자리"와 "실제로 놓이는 자리"가 어긋나지 않는다."""
        target_item = self.itemAt(pos)
        if target_item is None:
            return None, None, False
        target_row = self.row(target_item)
        rect = self.visualRect(self.indexFromItem(target_item))
        # 흐름 방향(세로 목록이면 위/아래, 가로로 줄바꿈되는 격자면 왼쪽/오른쪽)의
        # 중심점을 기준으로 그 앞/뒤 어디에 끼워 넣을지 정한다.
        if self.flow() == QListWidget.LeftToRight:
            after_target = pos.x() > rect.center().x()
        else:
            after_target = pos.y() > rect.center().y()
        return target_item, target_row, after_target

    def _indicator_rect_for(self, target_item, target_row, after_target):
        """드롭 삽입선을 그릴 얇은 QRect. 대상이 없으면(빈 자리) None — 이 경우
        마지막 항목 뒤로 들어간다는 뜻이라 별도 표시 없이도 직관적이라 굳이 선을
        긋지 않는다. 자기 자신(드래그 중인 항목) 위라면 놓아도 아무 일이 안
        일어나므로 역시 표시하지 않는다."""
        if target_item is None or target_row in self._dragging_rows:
            return None
        rect = self.visualRect(self.indexFromItem(target_item))
        thickness = 3
        if self.flow() == QListWidget.LeftToRight:
            x = rect.right() if after_target else rect.left()
            return QRect(x - thickness // 2, rect.top(), thickness, rect.height())
        y = rect.bottom() if after_target else rect.top()
        return QRect(rect.left(), y - thickness // 2, rect.width(), thickness)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._drop_indicator_rect is not None:
            painter = QPainter(self.viewport())
            painter.setPen(QPen(QColor(0, 120, 215), 0))
            painter.setBrush(QColor(0, 120, 215))
            painter.drawRect(self._drop_indicator_rect)
            painter.end()

    @staticmethod
    def _reordered_values(all_values: list, dragged_rows: list[int], target_row: int | None, after_target: bool) -> list:
        """드래그로 옮긴 뒤의 새 순서를 계산하는 순수 함수(Qt 이벤트와 무관 —
        실제 마우스 드래그는 오프스크린 테스트로 재현할 수 없어서, 이 계산 부분만
        떼어내 인자로 직접 검증할 수 있게 했다). target_row가 None이면(빈 자리에
        놓음) 맨 뒤로 보낸다."""
        moved_values = [all_values[r] for r in dragged_rows]
        remaining = [v for i, v in enumerate(all_values) if i not in dragged_rows]
        if target_row is None:
            insert_at = len(remaining)
        else:
            insert_at = target_row + (1 if after_target else 0)
            # target_row는 드래그된 항목들이 아직 남아있는 "원래" 목록 기준 위치이므로,
            # remaining(드래그된 항목을 뺀 목록) 기준 위치로 보정한다.
            insert_at -= sum(1 for r in dragged_rows if r < insert_at)
            insert_at = max(0, min(insert_at, len(remaining)))
        return remaining[:insert_at] + moved_values + remaining[insert_at:]
