"""
ui/find_bar.py
---------------
뷰어 위쪽에 붙는 "찾기" 바(브라우저의 Ctrl+F와 비슷한 UX). 평소엔 숨겨져 있다가
Ctrl+F로 나타난다. 실제 검색(페이지 순회, 결과 위치 계산)은 MainWindow가
core.pdf_engine.PdfDocument.search_all()로 하고, 이 위젯은 입력/이전/다음/닫기
UI와 "몇 번째 결과인지" 표시만 담당한다.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget, QHBoxLayout, QLineEdit, QLabel, QToolButton


class FindBar(QWidget):
    search_changed = Signal(str)  # 검색어가 바뀔 때(엔터 없이 입력 중에도)
    next_requested = Signal()
    prev_requested = Signal()
    closed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setStyleSheet(
            "background: #fff8e1; border-bottom: 1px solid #e0c260;"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        self.edit = QLineEdit()
        self.edit.setPlaceholderText("문서 전체에서 찾기...")
        self.edit.textChanged.connect(self.search_changed)
        self.edit.returnPressed.connect(self.next_requested)
        layout.addWidget(self.edit, 1)

        self.result_label = QLabel("")
        self.result_label.setStyleSheet("color:#666; font-size:12px;")
        layout.addWidget(self.result_label)

        self.prev_btn = QToolButton()
        self.prev_btn.setText("◀")
        self.prev_btn.setToolTip("이전 결과 (Shift+Enter)")
        self.prev_btn.clicked.connect(self.prev_requested)
        layout.addWidget(self.prev_btn)

        self.next_btn = QToolButton()
        self.next_btn.setText("▶")
        self.next_btn.setToolTip("다음 결과 (Enter)")
        self.next_btn.clicked.connect(self.next_requested)
        layout.addWidget(self.next_btn)

        self.close_btn = QToolButton()
        self.close_btn.setText("✕")
        self.close_btn.setToolTip("찾기 닫기 (Esc)")
        self.close_btn.clicked.connect(self.closed)
        layout.addWidget(self.close_btn)

        QShortcut(QKeySequence(Qt.Key_Escape), self.edit, activated=self.closed)
        self.hide()

    def show_and_focus(self) -> None:
        self.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def set_result_count(self, current: int, total: int) -> None:
        if total == 0:
            self.result_label.setText("결과 없음" if self.edit.text() else "")
        else:
            self.result_label.setText(f"{current}/{total}")

    def text(self) -> str:
        return self.edit.text()
