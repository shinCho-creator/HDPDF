"""
ui/ribbon.py
------------
오피스 스타일 리본 UI: 상단 탭(홈/편집/주석/변환/보기/구성/도구/양식/보안) +
각 탭에 대응하는 큰 아이콘 버튼 그룹.
첨부 참고 이미지(워드셔어 PDFelement류 UI)의 레이아웃을 참고해 구성.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal, QSize, QPoint
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QTabBar,
    QStackedWidget,
    QToolButton,
    QLabel,
    QFrame,
    QSizePolicy,
)
from PySide6.QtGui import QFont, QIcon


RIBBON_QSS = """
QTabBar {
    background: #f3f3f3;
    border-bottom: 1px solid #d9d9d9;
}
QTabBar::tab {
    padding: 6px 16px;
    font-size: 13px;
    color: #333;
    background: transparent;
}
QTabBar::tab:selected {
    color: #d0271d;
    font-weight: 600;
    border-bottom: 2px solid #d0271d;
}
QTabBar::tab:hover:!selected {
    color: #d0271d;
}
#ribbonPage {
    background: #fafafa;
    border-bottom: 1px solid #d9d9d9;
}
QToolButton#ribbonBtn {
    border: none;
    padding: 4px 10px;
    font-size: 11px;
    color: #333;
    border-radius: 4px;
}
QToolButton#ribbonBtn:hover:!disabled {
    background: #ffe4e1;
}
QToolButton#ribbonBtn:disabled {
    color: #b5b5b5;
}
QLabel.groupLabel {
    color: #8a8a8a;
    font-size: 10px;
}
QToolButton#ribbonCollapseBtn {
    border: none;
    color: #888;
    font-size: 11px;
    padding: 2px 8px;
}
QToolButton#ribbonCollapseBtn:hover {
    color: #d0271d;
}
#ribbonFlyout {
    background: #fafafa;
    border: 1px solid #d9d9d9;
}
"""


def _make_button(
    text: str, *, tooltip: str | None = None, enabled: bool = True, icon: QIcon | None = None
) -> QToolButton:
    btn = QToolButton()
    btn.setObjectName("ribbonBtn")
    btn.setText(text)
    btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
    if icon is not None:
        btn.setIcon(icon)
    btn.setIconSize(QSize(24, 24))
    btn.setMinimumWidth(64)
    btn.setMinimumHeight(60)
    btn.setEnabled(enabled)
    btn.setToolTip(tooltip or text)
    return btn


class RibbonGroup(QWidget):
    """버튼들 + 하단 회색 그룹 라벨(예: '페이지', '보호')로 구성된 리본 그룹."""

    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 2)
        outer.setSpacing(2)

        self.row = QHBoxLayout()
        self.row.setSpacing(2)
        outer.addLayout(self.row)

        label = QLabel(title)
        label.setProperty("class", "groupLabel")
        label.setObjectName("groupLabel")
        label.setAlignment(Qt.AlignCenter)
        label.setStyleSheet("color:#8a8a8a; font-size:10px;")
        outer.addWidget(label)

    def add_button(
        self, text: str, *, tooltip: str | None = None, enabled: bool = True, icon: QIcon | None = None
    ) -> QToolButton:
        btn = _make_button(text, tooltip=tooltip, enabled=enabled, icon=icon)
        self.row.addWidget(btn)
        return btn


class RibbonSeparator(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFrameShape(QFrame.VLine)
        self.setFrameShadow(QFrame.Sunken)
        self.setStyleSheet("color: #ddd;")


class RibbonPage(QWidget):
    """탭 하나에 해당하는 버튼 그룹들의 가로 배치."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ribbonPage")
        self.layout_ = QHBoxLayout(self)
        self.layout_.setContentsMargins(4, 2, 4, 2)
        self.layout_.setSpacing(0)
        self.layout_.addStretch(1)

    def add_group(self, title: str) -> RibbonGroup:
        group = RibbonGroup(title, self)
        # stretch(마지막 addStretch) 앞에 삽입
        count = self.layout_.count()
        self.layout_.insertWidget(count - 1, group)
        if count > 1:
            sep = RibbonSeparator(self)
            self.layout_.insertWidget(count - 1, sep)
        return group


class _RibbonFlyout(QWidget):
    """리본이 접힌 상태에서 탭을 클릭했을 때 잠깐 떠서 버튼 그룹을 보여주는 팝업.

    Qt.Popup 창이라 바깥을 클릭하거나 포커스를 잃으면(다른 창 활성화 등) Qt가
    알아서 닫아준다 — 오피스의 "리본 축소" 상태에서 탭을 누르면 버튼들이 잠깐
    드롭다운으로 나타났다가, 다른 곳을 클릭하면 사라지는 것과 같은 동작."""

    def __init__(self, ribbon: "Ribbon"):
        super().__init__(ribbon, Qt.Popup)
        self._ribbon = ribbon
        self.setObjectName("ribbonFlyout")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        # 팝업이 어떤 이유로든 닫히면(바깥 클릭, Esc, 다른 탭으로 인한 재사용 등)
        # 안에 들어있던 stack을 Ribbon 쪽 레이아웃으로 되돌려놔야, 다음에 리본을
        # 펼쳤을 때(또는 다시 탭을 눌렀을 때) 정상적으로 다시 쓸 수 있다.
        self._ribbon._reclaim_stack()


class Ribbon(QWidget):
    """탭바 + QStackedWidget(각 탭의 RibbonPage).

    접기/펴기: 오피스류 프로그램의 "리본 메뉴 축소"처럼, 아이콘 버튼이 늘어선
    QStackedWidget(고정 높이 92px)을 통째로 숨기고 탭 이름(텍스트)만 남겨서 그만큼
    메인 뷰어 화면을 넓게 쓸 수 있게 한다. 접기/펴기 버튼을 탭바와 같은 줄(항상
    보이는 영역)에 둔 이유: 만약 이 버튼이 접히는 QStackedWidget 안에 있었다면,
    한 번 접고 나면 그 버튼 자체도 사라져서 다시 펼 방법이 없어지는 문제가 생긴다.

    **접힌 상태에서도 기능을 쓸 수 있어야 한다**: 처음에는 접으면 버튼 그룹이
    완전히 사라져서 리본의 기능을 아예 쓸 수 없었다(사용자 피드백으로 발견). 오피스
    프로그램처럼, 접힌 상태에서 탭 이름을 클릭하면 그 탭의 버튼들이 드롭다운으로
    잠깐 나타나게 고쳤다 — `_RibbonFlyout`(Qt.Popup)에 `self.stack`을 일시적으로
    옮겨서 보여주고, 팝업이 닫히면 다시 Ribbon 쪽으로 회수한다."""

    tab_changed = Signal(str)
    collapsed_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setStyleSheet(RIBBON_QSS)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        top_row = QWidget()
        top_row_layout = QHBoxLayout(top_row)
        top_row_layout.setContentsMargins(0, 0, 4, 0)
        top_row_layout.setSpacing(0)

        self.tab_bar = QTabBar()
        self.tab_bar.setExpanding(False)
        self.tab_bar.setDrawBase(False)
        top_row_layout.addWidget(self.tab_bar)
        top_row_layout.addStretch(1)

        self.collapse_btn = QToolButton()
        self.collapse_btn.setObjectName("ribbonCollapseBtn")
        self.collapse_btn.setCheckable(True)
        self.collapse_btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.collapse_btn.clicked.connect(lambda: self.set_collapsed(self.collapse_btn.isChecked()))
        top_row_layout.addWidget(self.collapse_btn)
        layout.addWidget(top_row)

        self.stack = QStackedWidget()
        self.stack.setFixedHeight(92)
        layout.addWidget(self.stack)

        self._pages: dict[str, RibbonPage] = {}
        self._flyout: _RibbonFlyout | None = None
        # stack.isVisible()만으로는 "접힘" 여부를 판단할 수 없다 — 드롭다운이 떠
        # 있는 동안은 stack이 (팝업 안에서) 보이는 상태이면서도 여전히 "접힌" 모드다.
        self._collapsed = False
        self.tab_bar.currentChanged.connect(self._on_tab_changed)
        # currentChanged는 탭 "인덱스가 바뀔 때"만 울린다 — 접힌 상태에서 이미
        # 선택돼 있는 탭을 다시 눌러도 드롭다운이 뜨게 하려면 클릭 자체를 봐야 한다.
        self.tab_bar.tabBarClicked.connect(self._on_tab_bar_clicked)
        self._update_collapse_button_label()

    def add_tab(self, name: str) -> RibbonPage:
        page = RibbonPage(self)
        self.stack.addWidget(page)
        self.tab_bar.addTab(name)
        self._pages[name] = page
        return page

    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.tab_changed.emit(self.tab_bar.tabText(index))

    def _on_tab_bar_clicked(self, index: int) -> None:
        if self.is_collapsed() and index >= 0:
            self._show_flyout()

    def set_active(self, name: str) -> None:
        for i in range(self.tab_bar.count()):
            if self.tab_bar.tabText(i) == name:
                self.tab_bar.setCurrentIndex(i)
                return

    # -- 리본 접기/펴기 --------------------------------------------------
    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        if self._flyout is not None and self._flyout.isVisible():
            self._flyout.hide()  # hideEvent에서 _reclaim_stack()이 호출됨
        self.stack.setVisible(not collapsed)
        self.collapse_btn.setChecked(collapsed)
        self._update_collapse_button_label()
        self.collapsed_changed.emit(collapsed)

    def is_collapsed(self) -> bool:
        return self._collapsed

    def _update_collapse_button_label(self) -> None:
        if self.is_collapsed():
            self.collapse_btn.setText("▼ 리본 펴기")
            self.collapse_btn.setToolTip("리본 메뉴를 다시 펼칩니다(탭을 눌러도 잠깐 펼쳐볼 수 있습니다)")
        else:
            self.collapse_btn.setText("▲ 리본 접기")
            self.collapse_btn.setToolTip("리본 메뉴를 접어 탭 이름만 남기고 화면을 넓게 씁니다")

    # -- 접힘 상태에서 탭을 클릭했을 때 잠깐 보여주는 드롭다운 -----------------
    def _show_flyout(self) -> None:
        if self._flyout is None:
            self._flyout = _RibbonFlyout(self)
        if self.stack.parentWidget() is self:
            self.layout().removeWidget(self.stack)
        self.stack.setParent(self._flyout)
        self._flyout.layout().addWidget(self.stack)
        self.stack.setVisible(True)
        self._flyout.setFixedWidth(self.width())
        self._flyout.adjustSize()
        pos = self.tab_bar.mapToGlobal(QPoint(0, self.tab_bar.height()))
        self._flyout.move(pos)
        self._flyout.show()
        self._flyout.raise_()

    def _reclaim_stack(self) -> None:
        """드롭다운(팝업)에 잠시 옮겨뒀던 stack을 Ribbon 자신의 레이아웃으로 되돌린다."""
        if self.stack.parentWidget() is self._flyout:
            self._flyout.layout().removeWidget(self.stack)
            self.stack.setParent(self)
            self.layout().insertWidget(1, self.stack)
        self.stack.setVisible(not self._collapsed)
