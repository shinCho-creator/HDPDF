"""
ui/toc_panel.py
----------------
좌측 탭에 들어가는 목차(북마크) 패널. PDF에 내장된 목차를 트리로 보여주고,
클릭하면 해당 페이지로 이동하도록 신호를 낸다. 앱에서 새 목차를 만드는 기능은
없다(대부분의 PDF 저작 도구가 이미 지원하는 영역이라 범위 밖으로 뒀다) — 원본에
있는 목차를 읽어서 탐색에만 쓴다.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem


class TocPanel(QTreeWidget):
    page_activated = Signal(int)  # 클릭한 항목의 0-index 페이지

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setIndentation(14)
        self.setStyleSheet(
            """
            QTreeWidget { background: #ececec; border: none; }
            QTreeWidget::item { padding: 3px 2px; }
            QTreeWidget::item:selected { background: #ffe0dc; color: #d0271d; }
            """
        )
        self.itemClicked.connect(self._on_item_clicked)

    def set_toc(self, toc: list[tuple[int, str, int]]) -> None:
        """toc: [(레벨(1부터), 제목, 0-index 페이지), ...] — PdfDocument.get_toc() 반환값 그대로."""
        self.clear()
        if not toc:
            placeholder = QTreeWidgetItem(["이 문서에는 목차(북마크)가 없습니다."])
            placeholder.setDisabled(True)
            self.addTopLevelItem(placeholder)
            return
        # 레벨(1,2,3...) 스택으로 부모를 추적해서 트리 구조를 만든다.
        stack: list[tuple[int, QTreeWidgetItem]] = []
        for level, title, page in toc:
            item = QTreeWidgetItem([title])
            item.setData(0, Qt.UserRole, page)  # Qt.UserRole == Qt.UserRole
            while stack and stack[-1][0] >= level:
                stack.pop()
            if stack:
                stack[-1][1].addChild(item)
            else:
                self.addTopLevelItem(item)
            stack.append((level, item))
        self.expandAll()

    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        page = item.data(0, Qt.UserRole)
        if page is not None:
            self.page_activated.emit(page)
