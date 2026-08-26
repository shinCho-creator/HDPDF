"""
ui/annotations_panel.py
------------------------
좌측 탭에 들어가는 주석 목록 패널. 문서 전체의 하이라이트/메모/스탬프/서명을
페이지 순서대로 모아 보여주고, 클릭하면 해당 페이지로 이동한다 — 문서가 길 때
"주석을 여기저기 남겨놨는데 어디 있었지?"를 훑어보기 위한 용도.

메모(텍스트 주석) 내용은 목록에 40자까지만 미리보기로 나오므로, 더블클릭하거나
우클릭 메뉴의 "메모 내용 보기"로 전체 내용을 볼 수 있다. 여러 개를 선택해
우클릭 메뉴의 "삭제"나 Delete 키로 한 번에 지울 수도 있다(실제 삭제는
MainWindow가 delete_requested 신호를 받아 처리 — 실행취소 스냅샷을 찍어야 하고
페이지 렌더링도 다시 해야 해서, 이 패널 자신은 PDF를 직접 건드리지 않는다).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem, QMenu, QMessageBox


class AnnotationsPanel(QListWidget):
    page_activated = Signal(int)
    delete_requested = Signal(list)  # list[dict] — list_annotations()가 준 항목 그대로

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(
            """
            QListWidget { background: #ececec; border: none; }
            QListWidget::item { padding: 6px 4px; border-bottom: 1px solid #ddd; }
            QListWidget::item:selected { background: #ffe0dc; color: #d0271d; }
            """
        )
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.itemClicked.connect(self._on_item_clicked)
        self.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.customContextMenuRequested.connect(self._show_context_menu)

    def set_annotations(self, annotations: list[dict]) -> None:
        """annotations: PdfDocument.list_annotations() 반환값 그대로
        ({"page", "type", "rect", "preview", "xref"})."""
        self.clear()
        if not annotations:
            placeholder = QListWidgetItem("주석이 없습니다.")
            placeholder.setFlags(Qt.NoItemFlags)
            self.addItem(placeholder)
            return
        for a in annotations:
            label = f"{a['page'] + 1}쪽 · {a['type']}"
            if a.get("preview"):
                label += f"\n{a['preview'][:40]}"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, a)
            if a.get("preview"):
                item.setToolTip(a["preview"])
            self.addItem(item)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.UserRole)
        if data is not None:
            self.page_activated.emit(data["page"])

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.UserRole)
        if data and data.get("preview"):
            self._show_full_preview(data)

    def _show_full_preview(self, data: dict) -> None:
        QMessageBox.information(
            self,
            f"{data['page'] + 1}쪽 · {data['type']}",
            data.get("preview") or "(내용 없음)",
        )

    def _selected_annotations(self) -> list[dict]:
        return [item.data(Qt.UserRole) for item in self.selectedItems() if item.data(Qt.UserRole)]

    def _build_context_menu(self) -> QMenu | None:
        """메뉴를 만들기만 하고 실행(exec)은 하지 않는다 — 다른 우클릭 메뉴들과
        같은 이유로 구성과 표시를 분리해뒀다(테스트에서 메뉴 구성/동작을
        exec() 없이 확인할 수 있게)."""
        selected = self._selected_annotations()
        if not selected:
            return None
        menu = QMenu(self)
        if len(selected) == 1 and selected[0].get("preview"):
            act_view = menu.addAction("메모 내용 보기")
            act_view.triggered.connect(lambda: self._show_full_preview(selected[0]))
        act_delete = menu.addAction(f"삭제 ({len(selected)}개)" if len(selected) > 1 else "삭제")
        act_delete.triggered.connect(lambda: self.delete_requested.emit(selected))
        return menu

    def _show_context_menu(self, pos) -> None:
        item = self.itemAt(pos)
        if item is not None and item not in self.selectedItems():
            self.setCurrentItem(item)
        menu = self._build_context_menu()
        if menu is not None:
            menu.exec(self.mapToGlobal(pos))

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            selected = self._selected_annotations()
            if selected:
                self.delete_requested.emit(selected)
                return
        super().keyPressEvent(event)
