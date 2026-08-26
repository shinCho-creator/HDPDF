"""
ui/dialogs.py
-------------
보조 다이얼로그들: 워터마크, 암호화, 분할(페이지 범위) (Phase 1),
도장 선택, 양식 필드 채우기 (Phase 2).
"""

from __future__ import annotations

import os
import sys

import pymupdf as fitz  # 'import fitz'는 최신 PyMuPDF에서 deprecated 경고를 내므로 이 방식 사용
from PySide6.QtCore import Qt, QUrl, QSettings
from PySide6.QtGui import QColor, QFont, QImage, QPageLayout, QPageSize, QPainter, QPixmap, QPen
from PySide6.QtPrintSupport import QPageSetupDialog, QPrintDialog, QPrinter, QPrinterInfo
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QGridLayout,
    QLineEdit,
    QSpinBox,
    QDoubleSpinBox,
    QSlider,
    QDialogButtonBox,
    QCheckBox,
    QComboBox,
    QLabel,
    QVBoxLayout,
    QHBoxLayout,
    QScrollArea,
    QWidget,
    QMessageBox,
    QGroupBox,
    QRadioButton,
    QButtonGroup,
    QPushButton,
    QToolButton,
    QColorDialog,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QAbstractItemView,
    QFileDialog,
    QSplitter,
    QPlainTextEdit,
    QTextBrowser,
    QApplication,
)

from core.pdf_engine import (
    booklet_page_order,
    compare_pdfs,
    collapse_wrapped_lines,
    compute_print_scale_factor,
    PdfEngineError,
)
from core.translate import translate_text, TranslateError, TARGET_LANGUAGES
from core.version import APP_VERSION
from core.file_association import (
    is_registered as _pdf_assoc_is_registered,
    is_windows as _pdf_assoc_is_windows,
    open_default_apps_settings,
    register_pdf_association,
)


def _default_save_dir_from_settings(source_path: str | None = None) -> str:
    """환경설정(SettingsDialog)의 "기본 저장 위치"를 읽어 폴더를 계산한다.
    ui.main_window.MainWindow._default_save_dir()와 로직이 같다 — BatchDialog처럼
    MainWindow 인스턴스 없이 독립적으로 뜨는 다이얼로그에서도 같은 설정을 적용할 수
    있도록 여기 따로 둔다(dialogs.py가 main_window.py를 임포트하면 순환 참조가
    생기므로 공유 함수로 뽑아내는 대신 이 작은 함수를 복제해 유지한다)."""
    settings = QSettings("PDFEditorLocal", "PDFEditor")
    mode = settings.value("default_save_location_mode", "ask")
    if mode == "source_folder" and source_path:
        d = os.path.dirname(os.path.abspath(source_path))
        return d if os.path.isdir(d) else ""
    if mode == "install_folder":
        d = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
        return d if os.path.isdir(d) else ""
    if mode == "custom":
        custom = settings.value("default_save_custom_path", "") or ""
        return custom if custom and os.path.isdir(custom) else ""
    return ""


# 도장 종류: (표시 라벨, fitz 스탬프 상수)
STAMP_OPTIONS: list[tuple[str, int]] = [
    ("승인 (Approved)", fitz.STAMP_Approved),
    ("있는 그대로 (As Is)", fitz.STAMP_AsIs),
    ("기밀 (Confidential)", fitz.STAMP_Confidential),
    ("부서 전달 (Departmental)", fitz.STAMP_Departmental),
    ("초안 (Draft)", fitz.STAMP_Draft),
    ("실험적 (Experimental)", fitz.STAMP_Experimental),
    ("만료 (Expired)", fitz.STAMP_Expired),
    ("최종 (Final)", fitz.STAMP_Final),
    ("검토 요청 (For Comment)", fitz.STAMP_ForComment),
    ("공개 가능 (For Public Release)", fitz.STAMP_ForPublicRelease),
    ("반려 (Not Approved)", fitz.STAMP_NotApproved),
    ("비공개 (Not For Public Release)", fitz.STAMP_NotForPublicRelease),
    ("판매 완료 (Sold)", fitz.STAMP_Sold),
    ("1급 비밀 (Top Secret)", fitz.STAMP_TopSecret),
]


class WatermarkDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("워터마크 추가")
        self.setMinimumWidth(340)

        form = QFormLayout()
        self.text_edit = QLineEdit("기밀문서")
        form.addRow("텍스트", self.text_edit)

        self.font_size = QSpinBox()
        self.font_size.setRange(8, 200)
        self.font_size.setValue(40)
        form.addRow("글자 크기", self.font_size)

        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(5, 100)
        self.opacity.setValue(30)
        form.addRow("투명도(%)", self.opacity)

        self.rotation = QSpinBox()
        self.rotation.setRange(-180, 180)
        self.rotation.setValue(45)
        form.addRow("회전 각도", self.rotation)

        layout = QVBoxLayout(self)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict:
        return {
            "text": self.text_edit.text().strip(),
            "font_size": self.font_size.value(),
            "opacity": self.opacity.value() / 100.0,
            "rotation": self.rotation.value(),
        }


class PageNumberDialog(QDialog):
    """모든 페이지에 페이지 번호(또는 임의 문구)를 일괄 삽입하는 다이얼로그."""

    _POSITIONS: list[tuple[str, str]] = [
        ("하단 중앙", "bottom-center"),
        ("하단 왼쪽", "bottom-left"),
        ("하단 오른쪽", "bottom-right"),
        ("상단 중앙", "top-center"),
        ("상단 왼쪽", "top-left"),
        ("상단 오른쪽", "top-right"),
    ]
    _FORMAT_PRESETS = ["{page}", "{page} / {total}", "- {page} -", "Page {page}"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("페이지 번호 삽입")
        self.setMinimumWidth(340)

        form = QFormLayout()
        self.position_combo = QComboBox()
        for label, _ in self._POSITIONS:
            self.position_combo.addItem(label)
        form.addRow("위치", self.position_combo)

        self.format_combo = QComboBox()
        self.format_combo.setEditable(True)
        self.format_combo.addItems(self._FORMAT_PRESETS)
        self.format_combo.setCurrentIndex(1)
        form.addRow("형식", self.format_combo)

        self.start_spin = QSpinBox()
        self.start_spin.setRange(0, 9999)
        self.start_spin.setValue(1)
        form.addRow("시작 번호", self.start_spin)

        self.font_size = QSpinBox()
        self.font_size.setRange(6, 40)
        self.font_size.setValue(10)
        form.addRow("글자 크기", self.font_size)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(QLabel("형식의 {page}는 쪽 번호로, {total}은 전체 쪽수로 바뀝니다."))

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict:
        position = self._POSITIONS[self.position_combo.currentIndex()][1]
        return {
            "position": position,
            "fmt": self.format_combo.currentText().strip() or "{page}",
            "start_at": self.start_spin.value(),
            "font_size": self.font_size.value(),
        }


class EncryptDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PDF 암호 설정")
        self.setMinimumWidth(340)

        form = QFormLayout()
        self.user_pw = QLineEdit()
        self.user_pw.setEchoMode(QLineEdit.Password)
        form.addRow("열람 암호", self.user_pw)

        self.user_pw2 = QLineEdit()
        self.user_pw2.setEchoMode(QLineEdit.Password)
        form.addRow("암호 확인", self.user_pw2)

        self.allow_print = QCheckBox("인쇄 허용")
        self.allow_print.setChecked(True)
        self.allow_copy = QCheckBox("복사 허용")
        self.allow_copy.setChecked(True)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.allow_print)
        layout.addWidget(self.allow_copy)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_accept(self):
        if not self.user_pw.text():
            QMessageBox.warning(self, "입력 필요", "암호를 입력해주세요.")
            return
        if self.user_pw.text() != self.user_pw2.text():
            QMessageBox.warning(self, "불일치", "암호가 서로 일치하지 않습니다.")
            return
        self.accept()

    def values(self) -> dict:
        return {
            "password": self.user_pw.text(),
            "allow_printing": self.allow_print.isChecked(),
            "allow_copy": self.allow_copy.isChecked(),
        }


class SplitDialog(QDialog):
    """예: '1-3,4-6,7-9' 형태로 범위를 입력."""

    def __init__(self, page_count: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PDF 분할")
        self.setMinimumWidth(360)
        self.page_count = page_count

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"전체 {page_count}쪽. 쉼표로 구간을 구분해 입력하세요. 예: 1-3,4-6"))

        self.range_edit = QLineEdit(f"1-{page_count}")
        layout.addWidget(self.range_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._ranges: list[tuple[int, int]] = []

    def _on_accept(self):
        text = self.range_edit.text().strip()
        ranges = []
        try:
            for part in text.split(","):
                part = part.strip()
                if not part:
                    continue
                if "-" in part:
                    a, b = part.split("-")
                    start, end = int(a) - 1, int(b) - 1
                else:
                    start = end = int(part) - 1
                if not (0 <= start <= end < self.page_count):
                    raise ValueError
                ranges.append((start, end))
        except ValueError:
            QMessageBox.warning(self, "입력 오류", "페이지 범위 형식이 올바르지 않습니다. 예: 1-3,4-6")
            return
        if not ranges:
            QMessageBox.warning(self, "입력 오류", "분할할 범위를 최소 1개 이상 입력하세요.")
            return
        self._ranges = ranges
        self.accept()

    def ranges(self) -> list[tuple[int, int]]:
        return self._ranges


class StampDialog(QDialog):
    """도장 도구 활성화 시 어떤 도장을 찍을지 먼저 고르는 다이얼로그."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("도장 선택")
        self.setMinimumWidth(280)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("페이지에 찍을 도장 종류를 선택하세요."))

        self.combo = QComboBox()
        for label, _ in STAMP_OPTIONS:
            self.combo.addItem(label)
        layout.addWidget(self.combo)

        layout.addWidget(QLabel("선택 후 페이지를 클릭하면 그 위치에 도장이 찍힙니다."))

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_stamp_id(self) -> int:
        return STAMP_OPTIONS[self.combo.currentIndex()][1]


class ImageResizeDialog(QDialog):
    """'이미지 선택' 도구로 고른 이미지의 크기를 숫자로 정확히 입력하는 다이얼로그.
    드래그로 대략 맞춘 뒤 정밀하게 다듬거나, 정확한 치수가 필요할 때 쓴다."""

    def __init__(self, width_pt: float, height_pt: float, parent=None):
        super().__init__(parent)
        self.setWindowTitle("이미지 크기 조정")
        self.setMinimumWidth(300)
        self._aspect = (width_pt / height_pt) if height_pt else 1.0
        self._updating = False

        form = QFormLayout()
        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(1, 5000)
        self.width_spin.setDecimals(1)
        self.width_spin.setSuffix(" pt")
        self.width_spin.setValue(width_pt)
        form.addRow("가로", self.width_spin)

        self.height_spin = QDoubleSpinBox()
        self.height_spin.setRange(1, 5000)
        self.height_spin.setDecimals(1)
        self.height_spin.setSuffix(" pt")
        self.height_spin.setValue(height_pt)
        form.addRow("세로", self.height_spin)

        self.lock_aspect = QCheckBox("가로세로 비율 유지")
        self.lock_aspect.setChecked(True)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.lock_aspect)
        layout.addWidget(QLabel(f"원본 크기: {width_pt:.0f} x {height_pt:.0f}pt (1pt ≈ 0.35mm)"))

        self.width_spin.valueChanged.connect(self._on_width_changed)
        self.height_spin.valueChanged.connect(self._on_height_changed)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_width_changed(self, value: float) -> None:
        if self._updating or not self.lock_aspect.isChecked() or not self._aspect:
            return
        self._updating = True
        self.height_spin.setValue(value / self._aspect)
        self._updating = False

    def _on_height_changed(self, value: float) -> None:
        if self._updating or not self.lock_aspect.isChecked():
            return
        self._updating = True
        self.width_spin.setValue(value * self._aspect)
        self._updating = False

    def values(self) -> tuple[float, float]:
        return self.width_spin.value(), self.height_spin.value()


class TextEditDialog(QDialog):
    """텍스트 편집 도구 — 클릭한 텍스트 스팬의 내용을 수정하는 다이얼로그.

    완벽한 원본 폰트/자간 재현은 보장되지 않는 오버레이 방식(기존 텍스트를 배경색
    사각형으로 가리고 새 텍스트를 얹음)이라, 지울 영역의 배경색을 사용자가 직접
    확인/조정할 수 있게 해둔다(기본값은 주변 픽셀에서 자동 추정한 색)."""

    def __init__(self, original_text: str, bg_color: tuple[float, float, float], parent=None):
        super().__init__(parent)
        self.setWindowTitle("텍스트 편집")
        self.setMinimumWidth(360)
        self._bg_color = bg_color

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("수정할 내용을 입력하세요. (비워두면 해당 텍스트만 삭제됩니다)"))

        self.text_edit = QLineEdit(original_text)
        layout.addWidget(self.text_edit)

        bg_row = QHBoxLayout()
        bg_row.addWidget(QLabel("지울 영역의 배경색:"))
        self.bg_swatch = QPushButton()
        self.bg_swatch.setFixedSize(28, 20)
        self._update_swatch()
        self.bg_swatch.clicked.connect(self._pick_color)
        bg_row.addWidget(self.bg_swatch)
        bg_row.addWidget(QLabel("(자동 추정값입니다. 실제와 다르면 클릭해서 바꾸세요.)"))
        bg_row.addStretch(1)
        layout.addLayout(bg_row)

        layout.addWidget(
            QLabel(
                "※ 오버레이 방식이라 원본 폰트/자간이 완벽히 재현되지 않을 수 있습니다.\n"
                "※ 글자 크기는 원본 그대로 유지되며, 내용이 길어지면 아래로 줄이 늘어납니다\n"
                "   (바로 아래에 다른 내용이 있으면 겹칠 수 있으니 확인해주세요)."
            )
        )

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_swatch(self) -> None:
        r, g, b = (round(c * 255) for c in self._bg_color)
        self.bg_swatch.setStyleSheet(f"background-color: rgb({r},{g},{b}); border: 1px solid #999;")

    def _pick_color(self) -> None:
        r, g, b = (round(c * 255) for c in self._bg_color)
        color = QColorDialog.getColor(QColor(r, g, b), self, "배경색 선택")
        if color.isValid():
            self._bg_color = (color.redF(), color.greenF(), color.blueF())
            self._update_swatch()

    def new_text(self) -> str:
        return self.text_edit.text()

    def bg_color(self) -> tuple[float, float, float]:
        return self._bg_color


class FormFieldsDialog(QDialog):
    """PDF 안의 AcroForm 필드를 나열하고 값을 입력받는 다이얼로그."""

    def __init__(self, fields: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("양식 필드 채우기")
        self.setMinimumSize(420, 420)
        self._editors: list[tuple[dict, QWidget]] = []

        layout = QVBoxLayout(self)

        if not fields:
            layout.addWidget(QLabel("이 PDF에는 채울 수 있는 양식 필드가 없습니다."))
        else:
            form_container = QWidget()
            form = QFormLayout(form_container)
            for f in fields:
                row_label = f"{f['name']}\n(p.{f['page'] + 1} · {f['type']})"
                if f["type"] == "CheckBox":
                    editor: QWidget = QCheckBox()
                    is_checked = str(f["value"]).strip().lower() not in ("off", "false", "", "none")
                    editor.setChecked(is_checked)
                else:
                    editor = QLineEdit(str(f["value"]) if f["value"] is not None else "")
                form.addRow(row_label, editor)
                self._editors.append((f, editor))

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(form_container)
            layout.addWidget(scroll)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> list[tuple[int, str, object]]:
        """(page_index, field_name, new_value) 목록을 반환."""
        result = []
        for f, editor in self._editors:
            if isinstance(editor, QCheckBox):
                value = editor.isChecked()
            else:
                value = editor.text()
            result.append((f["page"], f["name"], value))
        return result


class PrintDialog(QDialog):
    """인쇄 설정을 한 화면에서 모두 지정하는 다이얼로그 (Acrobat 스타일).

    프린터 선택 · 매수 · 인쇄할 페이지 · 페이지 크기 조정(실제크기/맞춤/다중/소책자) ·
    방향 · 색상 · 양면 인쇄 · 주석 및 양식 포함 여부를 한 화면에서 설정하고,
    오른쪽 미리보기 패널에서 실제 인쇄될 모양(장 단위)을 바로 확인할 수 있다.
    프린터 드라이버 전용 세부 옵션이 필요하면 '고급...' 버튼으로 Windows
    표준 인쇄 대화상자를 열 수 있다.
    """

    ARRANGEMENT_OPTIONS = [
        ("한 페이지씩 인쇄", "single"),
        ("한 장에 여러 쪽 인쇄", "nup"),
        ("소책자로 인쇄", "booklet"),
    ]
    SCALE_OPTIONS = [
        ("용지에 맞춤", "fit"),
        ("실제 크기", "actual"),
        ("큰 페이지 축소", "shrink"),
        ("사용자 지정 비율", "custom"),
    ]
    NUP_COUNTS = [2, 4, 6, 9]
    # 미리보기 캔버스 크기(가로 방향 기준, px) — 세로 방향이면 뒤집어 쓴다.
    # 노트북처럼 세로 해상도가 낮은 화면에서 다이얼로그가 너무 높아진다는
    # 피드백을 받아 기존 420x300에서 줄였다(비율 0.714는 그대로 유지).
    PREVIEW_SIZE_LANDSCAPE = (350, 250)
    ORIENTATION_OPTIONS = [("자동", "auto"), ("세로 방향", "portrait"), ("가로 방향", "landscape")]
    COLOR_OPTIONS = [("컬러", "color"), ("흑백(회색조)", "gray")]
    DUPLEX_OPTIONS = [("양면 인쇄 안 함", "none"), ("양면 · 긴 방향", "long"), ("양면 · 짧은 방향", "short")]

    @staticmethod
    def _bound_combo(combo: QComboBox, contents_length: int = 8) -> QComboBox:
        """콤보박스 항목 글자 수와 무관하게 폭이 예측 가능하도록 고정한다.
        (기본 정책인 AdjustToContentsOnFirstShow는 가장 긴 항목 글자 수에 맞춰
        위젯 폭 자체가 늘어나 버려, 옵션 패널에 불필요한 가로 스크롤이 생기는
        원인이 된다.)"""
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(contents_length)
        return combo

    def __init__(self, pdf_document, current_page: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("인쇄")
        self.resize(720, 610)

        self.pdf = pdf_document
        self.current_page = current_page
        self._preview_sheet_index = 0
        self.printer = QPrinter(QPrinter.HighResolution)

        outer = QVBoxLayout(self)
        top_row = QHBoxLayout()
        outer.addLayout(top_row, 1)

        # ================= 왼쪽: 옵션 =================
        # 스크롤 영역 없이 고정 폭 패널에 직접 배치한다 — 다이얼로그 자체의
        # 최소 크기가 레이아웃 내용에 맞춰 자동으로 정해지므로, 세로/가로
        # 스크롤바 없이 모든 옵션이 항상 한 화면에 보인다. 노트북처럼 세로
        # 해상도가 낮은 화면에서도 부담 없도록, 그룹 수를 4개로 줄이고
        # 그룹/줄 간격도 촘촘하게 잡았다.
        left_container = QWidget()
        left_container.setFixedWidth(400)
        left = QVBoxLayout(left_container)
        left.setSpacing(6)
        top_row.addWidget(left_container)

        # ---- 프린터 (+ 매수) ----
        g_printer = QGroupBox("프린터")
        f_printer = QFormLayout(g_printer)
        f_printer.setVerticalSpacing(4)
        self.printer_combo = self._bound_combo(QComboBox(), contents_length=18)
        infos = QPrinterInfo.availablePrinters()
        for info in infos:
            self.printer_combo.addItem(info.printerName())
        if self.printer_combo.count() == 0:
            self.printer_combo.addItem("(설치된 프린터가 없습니다)")
            self.printer_combo.setEnabled(False)
        else:
            default_info = QPrinterInfo.defaultPrinter()
            if default_info and default_info.printerName():
                idx = self.printer_combo.findText(default_info.printerName())
                if idx >= 0:
                    self.printer_combo.setCurrentIndex(idx)
        f_printer.addRow("프린터", self.printer_combo)

        btn_row_widget = QWidget()
        btn_row = QHBoxLayout(btn_row_widget)
        btn_row.setContentsMargins(0, 0, 0, 0)
        self.btn_page_setup = QPushButton("페이지 설정...")
        self.btn_page_setup.clicked.connect(self._open_page_setup)
        btn_row.addWidget(self.btn_page_setup)
        self.btn_advanced = QPushButton("고급...")
        self.btn_advanced.setToolTip("프린터 드라이버 전용 세부 옵션(용지함, 인쇄 품질 등)을 엽니다.")
        self.btn_advanced.clicked.connect(self._open_advanced)
        btn_row.addWidget(self.btn_advanced)
        f_printer.addRow("", btn_row_widget)

        self.copies_spin = QSpinBox()
        self.copies_spin.setRange(1, 999)
        self.copies_spin.setValue(1)
        self.copies_spin.setMaximumWidth(80)
        f_printer.addRow("매수", self.copies_spin)
        left.addWidget(g_printer)

        # ---- 인쇄할 페이지 ----
        g_range = QGroupBox("인쇄할 페이지")
        v_range = QVBoxLayout(g_range)
        v_range.setSpacing(3)
        self.range_group = QButtonGroup(self)
        self.radio_all = QRadioButton(f"모두 ({self.pdf.page_count if self.pdf else 0}쪽)")
        self.radio_all.setChecked(True)
        self.radio_current = QRadioButton(f"현재 페이지 ({self.current_page + 1})")
        self.radio_custom = QRadioButton("페이지 지정")
        for i, r in enumerate([self.radio_all, self.radio_current, self.radio_custom]):
            self.range_group.addButton(r, i)
            v_range.addWidget(r)
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText("예: 1-3,5,8-10")
        self.range_edit.setEnabled(False)
        v_range.addWidget(self.range_edit)
        self.radio_custom.toggled.connect(self.range_edit.setEnabled)
        left.addWidget(g_range)

        # ---- 페이지 크기 조정 및 처리 ----
        # '배치'(한 페이지씩 / 한 장에 여러 쪽 / 소책자)와 그에 딸린 세부 옵션
        # ('배치'가 낱장이면 크기: 실제크기/맞춤, 다중이면 한 장당 쪽수)을
        # 서로 다른 콤보박스로 분리했다. setRowVisible로 해당 없는 세부
        # 옵션 행은 통째로 숨긴다.
        g_scale = QGroupBox("페이지 크기 조정 및 처리")
        v_scale = QVBoxLayout(g_scale)
        v_scale.setSpacing(3)
        self._f_scale = QFormLayout()
        self._f_scale.setVerticalSpacing(4)

        self.arrangement_combo = self._bound_combo(QComboBox())
        for label, _ in self.ARRANGEMENT_OPTIONS:
            self.arrangement_combo.addItem(label)
        self._f_scale.addRow("배치", self.arrangement_combo)

        # Acrobat Reader의 "크기 조정 및 처리"와 같은 형태 — 콤보 대신 라디오
        # 버튼으로 네 가지를 한눈에 보여준다("사용자 지정 비율"만 % 입력칸이
        # 바로 옆에 붙는다). 콤보였을 때보다 옵션이 몇 개나 있는지, 지금
        # 뭘 골랐는지가 한눈에 들어온다. 세로로 4줄 쌓으면 노트북처럼 세로
        # 해상도가 낮은 화면에서 다이얼로그 전체가 너무 높아지므로(실사용
        # 피드백으로 확인) 2x2 격자로 배치해 절반 높이로 줄였다.
        self.scale_options_widget = QWidget()
        scale_grid = QGridLayout(self.scale_options_widget)
        scale_grid.setContentsMargins(0, 0, 0, 0)
        scale_grid.setHorizontalSpacing(14)
        scale_grid.setVerticalSpacing(2)
        self.scale_button_group = QButtonGroup(self)
        self.scale_radios: list[QRadioButton] = []
        grid_positions = [(0, 0), (0, 1), (1, 0), (1, 1)]
        for i, (label, key) in enumerate(self.SCALE_OPTIONS):
            row, col = grid_positions[i]
            if key == "custom":
                cell = QWidget()
                cell_l = QHBoxLayout(cell)
                cell_l.setContentsMargins(0, 0, 0, 0)
                cell_l.setSpacing(4)
                rb = QRadioButton(label)
                cell_l.addWidget(rb)
                self.custom_scale_spin = QSpinBox()
                self.custom_scale_spin.setRange(10, 500)
                self.custom_scale_spin.setValue(100)
                self.custom_scale_spin.setSuffix(" %")
                self.custom_scale_spin.setMaximumWidth(70)
                self.custom_scale_spin.setEnabled(False)
                cell_l.addWidget(self.custom_scale_spin)
                scale_grid.addWidget(cell, row, col)
            else:
                rb = QRadioButton(label)
                scale_grid.addWidget(rb, row, col)
            self.scale_button_group.addButton(rb, i)
            self.scale_radios.append(rb)
        self.scale_radios[0].setChecked(True)  # 기본값: 용지에 맞춤
        self._f_scale.addRow("크기", self.scale_options_widget)

        self.nup_combo = self._bound_combo(QComboBox())
        for n in self.NUP_COUNTS:
            self.nup_combo.addItem(f"한 장에 {n}쪽")
        self._f_scale.addRow("한 장당 쪽수", self.nup_combo)

        v_scale.addLayout(self._f_scale)

        self.scale_note = QLabel("")
        self.scale_note.setWordWrap(True)
        self.scale_note.setStyleSheet("color:#888; font-size:11px;")
        v_scale.addWidget(self.scale_note)

        self.poster_check = QCheckBox("포스터로 인쇄 (여러 장에 나눠 확대 인쇄)")
        self.poster_check.setEnabled(False)
        self.poster_check.setToolTip("추후 지원 예정 기능입니다.")
        v_scale.addWidget(self.poster_check)
        left.addWidget(g_scale)

        # ---- 방향 · 색상 · 양면 (+ 주석 및 양식 포함) ----
        g_page = QGroupBox("방향 및 색상")
        f_page = QFormLayout(g_page)
        f_page.setVerticalSpacing(4)
        self.orientation_combo = self._bound_combo(QComboBox())
        for label, _ in self.ORIENTATION_OPTIONS:
            self.orientation_combo.addItem(label)
        f_page.addRow("방향", self.orientation_combo)

        self.color_combo = self._bound_combo(QComboBox())
        for label, _ in self.COLOR_OPTIONS:
            self.color_combo.addItem(label)
        f_page.addRow("색상", self.color_combo)

        self.duplex_combo = self._bound_combo(QComboBox())
        for label, _ in self.DUPLEX_OPTIONS:
            self.duplex_combo.addItem(label)
        f_page.addRow("양면 인쇄", self.duplex_combo)

        self.include_annots_check = QCheckBox("주석 및 양식 포함하여 인쇄")
        self.include_annots_check.setToolTip("하이라이트/메모/도장/서명 등을 포함해서 인쇄합니다.")
        self.include_annots_check.setChecked(True)
        f_page.addRow("", self.include_annots_check)
        left.addWidget(g_page)

        left.addStretch(1)

        # ================= 오른쪽: 미리보기 =================
        right = QVBoxLayout()
        right_title = QLabel("미리보기")
        right_title.setStyleSheet("font-weight:bold;")
        right.addWidget(right_title)

        self.preview_label = QLabel()
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumSize(260, 250)
        self.preview_label.setStyleSheet("background:#6b6b6b; border:1px solid #444; color:#eee;")
        right.addWidget(self.preview_label, 1)

        self.scale_percent_label = QLabel("")
        self.scale_percent_label.setAlignment(Qt.AlignCenter)
        self.scale_percent_label.setStyleSheet("color:#555; font-size:12px;")
        right.addWidget(self.scale_percent_label)

        nav_row = QHBoxLayout()
        self.btn_prev = QToolButton()
        self.btn_prev.setText("◀ 이전")
        self.btn_prev.clicked.connect(self._preview_prev)
        nav_row.addWidget(self.btn_prev)
        self.preview_counter = QLabel("- / -")
        self.preview_counter.setAlignment(Qt.AlignCenter)
        nav_row.addWidget(self.preview_counter, 1)
        self.btn_next = QToolButton()
        self.btn_next.setText("다음 ▶")
        self.btn_next.clicked.connect(self._preview_next)
        nav_row.addWidget(self.btn_next)
        right.addLayout(nav_row)

        top_row.addLayout(right, 1)

        # ================= 하단 버튼 =================
        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        button_box.button(QDialogButtonBox.Ok).setText("인쇄")
        button_box.button(QDialogButtonBox.Cancel).setText("취소")
        button_box.accepted.connect(self._on_accept)
        button_box.rejected.connect(self.reject)
        outer.addWidget(button_box)

        # ---- 이벤트 연결 ----
        self.arrangement_combo.currentIndexChanged.connect(self._on_arrangement_changed)
        self.scale_button_group.idClicked.connect(self._on_scale_changed)
        self.custom_scale_spin.valueChanged.connect(self._refresh_preview)
        self.nup_combo.currentIndexChanged.connect(self._on_nup_changed)
        self.orientation_combo.currentIndexChanged.connect(self._refresh_preview)
        self.color_combo.currentIndexChanged.connect(self._refresh_preview)
        self.duplex_combo.currentIndexChanged.connect(self._refresh_preview)
        self.radio_all.toggled.connect(self._refresh_preview)
        self.radio_current.toggled.connect(self._refresh_preview)
        self.radio_custom.toggled.connect(self._refresh_preview)
        self.range_edit.editingFinished.connect(self._refresh_preview)
        self.include_annots_check.stateChanged.connect(self._refresh_preview)

        self._on_arrangement_changed(self.arrangement_combo.currentIndex())

    # ------------------------------------------------------------------
    # 페이지 범위
    # ------------------------------------------------------------------
    def _parse_range_text(self, text: str) -> list[int]:
        text = text.strip()
        if not text:
            raise ValueError("페이지 범위를 입력하세요. 예: 1-3,5,8-10")
        result: list[int] = []
        for part in text.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, b = part.split("-")
                start, end = int(a) - 1, int(b) - 1
            else:
                start = end = int(part) - 1
            if not (0 <= start <= end < self.pdf.page_count):
                raise ValueError(f"페이지 범위가 올바르지 않습니다: {part}")
            result.extend(range(start, end + 1))
        if not result:
            raise ValueError("페이지 범위를 입력하세요. 예: 1-3,5,8-10")
        seen: set[int] = set()
        ordered: list[int] = []
        for i in result:
            if i not in seen:
                seen.add(i)
                ordered.append(i)
        return ordered

    def selected_page_indices(self) -> list[int]:
        if not self.pdf:
            return []
        if self.radio_current.isChecked():
            return [self.current_page]
        if self.radio_custom.isChecked():
            return self._parse_range_text(self.range_edit.text())
        return list(range(self.pdf.page_count))

    # ------------------------------------------------------------------
    # 레이아웃(배치) 변경
    # ------------------------------------------------------------------
    def _current_layout_key(self) -> str:
        """arrangement/scale/nup 세 콤보박스의 현재 선택을 하나의 내부
        레이아웃 키('actual'/'fit'/'nup2'.../'booklet')로 합쳐서 반환한다.
        미리보기·values()·QPrinter 동기화 등 나머지 로직은 전부 이 키
        하나만 보고 동작하므로, UI가 세 개로 나뉘어도 내부 로직은
        예전과 동일하게 유지된다."""
        arrangement = self.ARRANGEMENT_OPTIONS[self.arrangement_combo.currentIndex()][1]
        if arrangement == "single":
            return self.SCALE_OPTIONS[self.scale_button_group.checkedId()][1]
        if arrangement == "nup":
            n = self.NUP_COUNTS[self.nup_combo.currentIndex()]
            return f"nup{n}"
        return "booklet"

    def _grid_dims(self, layout_key: str) -> tuple[int, int]:
        if layout_key == "booklet":
            return 2, 1
        if layout_key.startswith("nup"):
            n = int(layout_key[3:])
            return {2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}[n]
        return 1, 1

    def _on_scale_changed(self, checked_id: int) -> None:
        key = self.SCALE_OPTIONS[checked_id][1]
        self.custom_scale_spin.setEnabled(key == "custom")
        self._refresh_preview()

    def _on_arrangement_changed(self, index: int) -> None:
        key = self.ARRANGEMENT_OPTIONS[index][1]
        self._f_scale.setRowVisible(self.scale_options_widget, key == "single")
        self._f_scale.setRowVisible(self.nup_combo, key == "nup")

        is_booklet = key == "booklet"
        self.orientation_combo.setEnabled(not is_booklet)
        self.duplex_combo.setEnabled(not is_booklet)
        if is_booklet:
            self.scale_note.setText(
                "소책자는 자동으로 가로 방향 · 짧은 방향 양면 인쇄로 찍습니다. "
                "프린터가 자동 양면 인쇄를 지원하지 않으면 앞면 인쇄 후 용지를 "
                "다시 넣어 뒷면을 인쇄해야 할 수 있습니다."
            )
        else:
            self.scale_note.setText("")
        self._preview_sheet_index = 0
        self._refresh_preview()

    def _on_nup_changed(self, _index: int) -> None:
        self._preview_sheet_index = 0
        self._refresh_preview()

    def _effective_landscape(self, layout_key: str, pw: float, ph: float) -> bool:
        """방향이 '자동'일 때 어느 쪽이 더 효율적인지 계산한다.

        예전에는 '자동'이면 원본 페이지 자체의 가로/세로 비율만 보고 정했는데,
        그러면 세로형 문서를 '한 장에 2쪽'처럼 가로로 넓은 격자(cols>rows)에
        찍을 때 세로 용지를 그대로 써서 위아래에 여백만 크게 남고 정작
        페이지는 작게 찍히는 비효율이 생겼다 (사용자 피드백으로 확인).
        이제는 격자(cols x rows)와 페이지 비율을 함께 고려해서, 세로 용지로
        찍을 때와 가로 용지로 찍을 때 각각 페이지가 칸에 얼마나 크게 들어가는지
        비교해 더 크게(여백이 적게) 나오는 쪽을 고른다. 소책자는 인쇄 관례상
        항상 가로로 고정하고, '세로'/'가로'를 명시적으로 선택했으면 그대로 따른다.
        """
        if layout_key == "booklet":
            return True
        orientation_key = self.ORIENTATION_OPTIONS[self.orientation_combo.currentIndex()][1]
        if orientation_key == "landscape":
            return True
        if orientation_key == "portrait":
            return False
        cols, rows = self._grid_dims(layout_key)
        if pw <= 0 or ph <= 0:
            return False
        # 미리보기 캔버스와 동일한 비율을 기준으로 두 방향 각각에서 페이지가
        # 칸에 맞춰질 때의 확대율을 비교한다 — 표준 용지(A4/레터)의 세로:가로
        # 비율과 거의 같아 실제 인쇄 결과와도 잘 맞아떨어진다.
        box_w, box_h = self.PREVIEW_SIZE_LANDSCAPE
        portrait_scale = min(box_h / cols / pw, box_w / rows / ph)
        landscape_scale = min(box_w / cols / pw, box_h / rows / ph)
        return landscape_scale > portrait_scale

    # ------------------------------------------------------------------
    # 미리보기
    # ------------------------------------------------------------------
    def _preview_prev(self) -> None:
        self._preview_sheet_index -= 1
        self._refresh_preview()

    def _preview_next(self) -> None:
        self._preview_sheet_index += 1
        self._refresh_preview()

    def _refresh_preview(self, *_args) -> None:
        if not self.pdf or self.pdf.page_count == 0:
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("미리볼 페이지가 없습니다.")
            self.preview_counter.setText("- / -")
            return
        try:
            indices = self.selected_page_indices()
        except ValueError:
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("페이지 범위를 확인하세요.")
            self.preview_counter.setText("- / -")
            return
        if not indices:
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("인쇄할 페이지가 없습니다.")
            self.preview_counter.setText("- / -")
            return

        layout_key = self._current_layout_key()
        cols, rows = self._grid_dims(layout_key)
        per_sheet = cols * rows
        seq: list[int | None] = booklet_page_order(indices) if layout_key == "booklet" else list(indices)
        groups = [seq[i:i + per_sheet] for i in range(0, len(seq), per_sheet)]
        if not groups:
            groups = [[]]

        self._preview_sheet_index = max(0, min(self._preview_sheet_index, len(groups) - 1))
        group = groups[self._preview_sheet_index]

        first_idx = next((p for p in group if p is not None), indices[0])
        pw, ph = self.pdf.page_size(first_idx)
        landscape = self._effective_landscape(layout_key, pw, ph)

        if cols == 1 and rows == 1:
            pixmap, percent_text = self._render_single_page_preview(first_idx, layout_key, landscape)
            self.scale_percent_label.setText(percent_text)
        else:
            pixmap = self._render_sheet_pixmap(group, cols, rows, landscape)
            self.scale_percent_label.setText("")
        self.preview_label.setPixmap(pixmap)
        self.preview_counter.setText(f"{self._preview_sheet_index + 1} / {len(groups)}")

    def _paper_size_pt(self) -> tuple[float, float]:
        """현재 선택된 용지 크기를 방향과 무관하게 (짧은 변, 긴 변) 순서의
        포인트(1/72인치) 단위로 반환한다 — 실제 회전은 호출자가
        _effective_landscape() 결과에 따라 적용한다(방향 상태를 이 함수와
        프린터 객체 양쪽에서 따로 들고 있다가 어긋나는 걸 피하기 위함)."""
        size_pt = self.printer.pageLayout().pageSize().size(QPageSize.Point)
        w, h = size_pt.width(), size_pt.height()
        if w <= 0 or h <= 0:
            w, h = 595.0, 842.0  # A4 기본값(용지 정보를 못 읽어올 때의 안전장치)
        return min(w, h), max(w, h)

    def _render_single_page_preview(self, page_idx: int, scale_mode: str, landscape: bool) -> tuple[QPixmap, str]:
        """"한 페이지씩 인쇄"일 때의 미리보기 — 실제 용지 크기·배율을 반영해서
        그린다. "실제 크기"/"사용자 지정 비율"에서 내용이 용지를 벗어나면
        용지 테두리를 빨간색으로 바꾸고 벗어난 부분은 잘라서 보여준다(실제
        인쇄에서도 프린터가 용지를 벗어난 부분은 못 찍으므로 동일하게 동작).
        "용지에 맞춤"/"큰 페이지 축소"에서는 실제 적용된 배율을 %로 계산해
        아래 라벨에 보여준다."""
        include_annots = self.include_annots_check.isChecked()
        is_gray = self.COLOR_OPTIONS[self.color_combo.currentIndex()][1] == "gray"

        box_w, box_h = self.PREVIEW_SIZE_LANDSCAPE if landscape else self.PREVIEW_SIZE_LANDSCAPE[::-1]
        paper_w_pt, paper_h_pt = self._paper_size_pt()
        if landscape:
            paper_w_pt, paper_h_pt = paper_h_pt, paper_w_pt
        onscreen_scale = min(box_w / paper_w_pt, box_h / paper_h_pt) if paper_w_pt and paper_h_pt else 1.0
        paper_disp_w = max(1, round(paper_w_pt * onscreen_scale))
        paper_disp_h = max(1, round(paper_h_pt * onscreen_scale))
        paper_x = (box_w - paper_disp_w) // 2
        paper_y = (box_h - paper_disp_h) // 2

        page_w_pt, page_h_pt = self.pdf.page_size(page_idx)
        scale_percent = self.custom_scale_spin.value()
        factor = compute_print_scale_factor(scale_mode, scale_percent, page_w_pt, page_h_pt, paper_w_pt, paper_h_pt)
        content_w_pt = page_w_pt * factor
        content_h_pt = page_h_pt * factor
        overflow = content_w_pt > paper_w_pt + 0.5 or content_h_pt > paper_h_pt + 0.5

        canvas = QImage(box_w, box_h, QImage.Format_RGB32)
        canvas.fill(QColor("#6b6b6b"))
        painter = QPainter(canvas)
        painter.fillRect(paper_x, paper_y, paper_disp_w, paper_disp_h, QColor("white"))

        try:
            png = self.pdf.render_page_png(page_idx, zoom=0.6, annots=include_annots)
            img = QImage.fromData(png)
            content_disp_w = max(1, round(content_w_pt * onscreen_scale))
            content_disp_h = max(1, round(content_h_pt * onscreen_scale))
            scaled = img.scaled(content_disp_w, content_disp_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            cx = paper_x + (paper_disp_w - content_disp_w) // 2
            cy = paper_y + (paper_disp_h - content_disp_h) // 2
            painter.setClipRect(paper_x, paper_y, paper_disp_w, paper_disp_h)
            painter.drawImage(cx, cy, scaled)
            painter.setClipping(False)
        except Exception:  # noqa: BLE001
            pass

        pen = QPen(QColor("#d0271d") if overflow else QColor("#999999"))
        pen.setWidth(2 if overflow else 1)
        painter.setPen(pen)
        painter.drawRect(paper_x, paper_y, paper_disp_w - 1, paper_disp_h - 1)
        painter.end()

        if is_gray:
            canvas = canvas.convertToFormat(QImage.Format_Grayscale8).convertToFormat(QImage.Format_RGB32)

        if scale_mode in ("fit", "shrink"):
            percent_text = f"인쇄 배율: {round(factor * 100)}%"
        elif scale_mode == "custom":
            percent_text = f"인쇄 배율: {round(factor * 100)}%" + (" (용지를 벗어남 — 잘려서 인쇄됩니다)" if overflow else "")
        else:
            percent_text = "실제 크기(100%)" + (" — 용지를 벗어난 부분은 잘려서 인쇄됩니다" if overflow else "")
        return QPixmap.fromImage(canvas), percent_text

    def _render_sheet_pixmap(self, group: list[int | None], cols: int, rows: int, landscape: bool) -> QPixmap:
        canvas_w, canvas_h = self.PREVIEW_SIZE_LANDSCAPE if landscape else self.PREVIEW_SIZE_LANDSCAPE[::-1]
        include_annots = self.include_annots_check.isChecked()
        is_gray = self.COLOR_OPTIONS[self.color_combo.currentIndex()][1] == "gray"

        canvas = QImage(canvas_w, canvas_h, QImage.Format_RGB32)
        canvas.fill(QColor("white"))
        painter = QPainter(canvas)
        cell_w = canvas_w // cols
        cell_h = canvas_h // rows
        margin = 4

        for slot, page_idx in enumerate(group):
            if page_idx is None:
                continue
            r, c = divmod(slot, cols)
            try:
                png = self.pdf.render_page_png(page_idx, zoom=0.4, annots=include_annots)
            except Exception:
                continue
            img = QImage.fromData(png)
            scaled = img.scaled(
                max(cell_w - margin * 2, 10),
                max(cell_h - margin * 2, 10),
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
            cell_x = c * cell_w
            cell_y = r * cell_h
            x = cell_x + (cell_w - scaled.width()) // 2
            y = cell_y + (cell_h - scaled.height()) // 2
            painter.drawImage(x, y, scaled)
            if cols * rows > 1:
                painter.setPen(QColor("#cccccc"))
                painter.drawRect(cell_x, cell_y, cell_w - 1, cell_h - 1)
        painter.setPen(QColor("#999999"))
        painter.drawRect(0, 0, canvas_w - 1, canvas_h - 1)
        painter.end()

        if is_gray:
            canvas = canvas.convertToFormat(QImage.Format_Grayscale8).convertToFormat(QImage.Format_RGB32)
        return QPixmap.fromImage(canvas)

    # ------------------------------------------------------------------
    # 프린터 속성 / 고급 옵션
    # ------------------------------------------------------------------
    def _sync_printer_from_options(self) -> None:
        if self.printer_combo.isEnabled():
            name = self.printer_combo.currentText()
            info = QPrinterInfo.printerInfo(name)
            if not info.isNull():
                self.printer.setPrinterName(info.printerName())

        vals = self.values()
        is_booklet = vals["layout"] == "booklet"

        # 미리보기와 완전히 동일한 기준(격자 x 페이지 비율)으로 실제 인쇄
        # 방향도 정한다 — '자동'일 때 미리보기와 실제 인쇄 결과가 다르면
        # 안 되기 때문에, 방향 결정 로직은 _effective_landscape() 하나만 쓴다.
        try:
            ref_indices = self.selected_page_indices()
        except ValueError:
            ref_indices = []
        ref_idx = ref_indices[0] if ref_indices else self.current_page
        pw, ph = (0.0, 0.0)
        if self.pdf and self.pdf.page_count:
            ref_idx = max(0, min(ref_idx, self.pdf.page_count - 1))
            pw, ph = self.pdf.page_size(ref_idx)
        landscape = self._effective_landscape(vals["layout"], pw, ph)
        self.printer.setPageOrientation(QPageLayout.Landscape if landscape else QPageLayout.Portrait)

        self.printer.setColorMode(QPrinter.GrayScale if vals["color"] == "gray" else QPrinter.Color)
        duplex_map = {
            "none": QPrinter.DuplexNone,
            "long": QPrinter.DuplexLongSide,
            "short": QPrinter.DuplexShortSide,
        }
        self.printer.setDuplex(QPrinter.DuplexShortSide if is_booklet else duplex_map[vals["duplex"]])
        self.printer.setCopyCount(vals["copies"])

    def _open_page_setup(self) -> None:
        self._sync_printer_from_options()
        dlg = QPageSetupDialog(self.printer, self)
        dlg.exec()
        self._refresh_preview()

    def _open_advanced(self) -> None:
        self._sync_printer_from_options()
        dlg = QPrintDialog(self.printer, self)
        dlg.setOption(QPrintDialog.PrintPageRange, False)
        dlg.setOption(QPrintDialog.PrintCollateCopies, False)
        if dlg.exec() == QDialog.Accepted:
            name = self.printer.printerInfo().printerName()
            idx = self.printer_combo.findText(name)
            if idx >= 0:
                self.printer_combo.setCurrentIndex(idx)

    # ------------------------------------------------------------------
    def _on_accept(self) -> None:
        if self.radio_custom.isChecked():
            try:
                self._parse_range_text(self.range_edit.text())
            except ValueError as exc:
                QMessageBox.warning(self, "입력 오류", str(exc))
                return
        if not self.printer_combo.isEnabled():
            QMessageBox.warning(self, "프린터 없음", "사용 가능한 프린터가 없습니다. Windows에 프린터를 먼저 설치해주세요.")
            return
        self._sync_printer_from_options()
        self.accept()

    def values(self) -> dict:
        if self.radio_current.isChecked():
            page_range_mode = "current"
        elif self.radio_custom.isChecked():
            page_range_mode = "custom"
        else:
            page_range_mode = "all"
        return {
            "printer_name": self.printer_combo.currentText() if self.printer_combo.isEnabled() else "",
            "copies": self.copies_spin.value(),
            "page_range_mode": page_range_mode,
            "custom_range_text": self.range_edit.text(),
            "layout": self._current_layout_key(),
            "scale_percent": self.custom_scale_spin.value(),
            "orientation": self.ORIENTATION_OPTIONS[self.orientation_combo.currentIndex()][1],
            "color": self.COLOR_OPTIONS[self.color_combo.currentIndex()][1],
            "duplex": self.DUPLEX_OPTIONS[self.duplex_combo.currentIndex()][1],
            "include_annots": self.include_annots_check.isChecked(),
        }


class BatchDialog(QDialog):
    """여러 PDF 파일을 골라 워터마크/쪽번호/회전 중 하나를 한 번에 적용한다.
    현재 열려 있는 탭과 무관하게 동작한다(파일 경로만 받아 각각 새로 열고 처리해
    지정한 폴더에 저장) — 병합처럼 "지금 편집 중인 문서"가 아니라 임의의 파일들에
    대한 일괄 작업이라 편집 활성화 토글과도 무관하다."""

    _OPERATIONS: list[tuple[str, str]] = [
        ("워터마크 추가", "watermark"),
        ("페이지 번호 추가", "page_number"),
        ("전체 페이지 회전", "rotate"),
    ]
    _ROTATE_OPTIONS: list[tuple[str, int]] = [
        ("오른쪽 90도", 90),
        ("왼쪽 90도", -90),
        ("180도", 180),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("여러 파일 일괄 처리")
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("일괄 처리할 PDF 파일을 추가하세요(암호로 보호된 파일은 건너뜁니다)."))

        file_row = QHBoxLayout()
        self.file_list = QListWidget()
        self.file_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        file_row.addWidget(self.file_list, 1)
        btn_col = QVBoxLayout()
        btn_add = QPushButton("추가")
        btn_add.clicked.connect(self._add_files)
        btn_col.addWidget(btn_add)
        btn_remove = QPushButton("제거")
        btn_remove.clicked.connect(self._remove_selected)
        btn_col.addWidget(btn_remove)
        btn_col.addStretch(1)
        file_row.addLayout(btn_col)
        layout.addLayout(file_row)

        op_row = QHBoxLayout()
        op_row.addWidget(QLabel("작업"))
        self.op_combo = QComboBox()
        for label, _key in self._OPERATIONS:
            self.op_combo.addItem(label)
        self.op_combo.currentIndexChanged.connect(self._on_operation_changed)
        op_row.addWidget(self.op_combo, 1)
        layout.addLayout(op_row)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_watermark_page())
        self.stack.addWidget(self._build_page_number_page())
        self.stack.addWidget(self._build_rotate_page())
        layout.addWidget(self.stack)

        out_row = QHBoxLayout()
        out_row.addWidget(QLabel("저장 폴더"))
        self.output_edit = QLineEdit()
        out_row.addWidget(self.output_edit, 1)
        btn_browse = QPushButton("찾아보기")
        btn_browse.clicked.connect(self._browse_output)
        out_row.addWidget(btn_browse)
        layout.addLayout(out_row)
        layout.addWidget(QLabel("각 파일은 원본 이름 그대로 저장 폴더에 저장됩니다(원본은 바뀌지 않습니다)."))

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _build_watermark_page(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.wm_text = QLineEdit("기밀문서")
        form.addRow("텍스트", self.wm_text)
        self.wm_font_size = QSpinBox()
        self.wm_font_size.setRange(8, 200)
        self.wm_font_size.setValue(40)
        form.addRow("글자 크기", self.wm_font_size)
        self.wm_opacity = QSlider(Qt.Horizontal)
        self.wm_opacity.setRange(5, 100)
        self.wm_opacity.setValue(30)
        form.addRow("투명도(%)", self.wm_opacity)
        self.wm_rotation = QSpinBox()
        self.wm_rotation.setRange(-180, 180)
        self.wm_rotation.setValue(45)
        form.addRow("회전 각도", self.wm_rotation)
        return w

    def _build_page_number_page(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.pn_position = QComboBox()
        for label, _key in PageNumberDialog._POSITIONS:
            self.pn_position.addItem(label)
        form.addRow("위치", self.pn_position)
        self.pn_format = QComboBox()
        self.pn_format.setEditable(True)
        self.pn_format.addItems(PageNumberDialog._FORMAT_PRESETS)
        self.pn_format.setCurrentIndex(1)
        form.addRow("형식", self.pn_format)
        self.pn_start = QSpinBox()
        self.pn_start.setRange(0, 9999)
        self.pn_start.setValue(1)
        form.addRow("시작 번호", self.pn_start)
        self.pn_font_size = QSpinBox()
        self.pn_font_size.setRange(6, 40)
        self.pn_font_size.setValue(10)
        form.addRow("글자 크기", self.pn_font_size)
        return w

    def _build_rotate_page(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.rotate_combo = QComboBox()
        for label, _deg in self._ROTATE_OPTIONS:
            self.rotate_combo.addItem(label)
        form.addRow("회전", self.rotate_combo)
        return w

    def _on_operation_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)

    def _add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "PDF 파일 추가", "", "PDF 파일 (*.pdf)")
        existing = {self.file_list.item(i).data(Qt.UserRole) for i in range(self.file_list.count())}
        for p in paths:
            if p not in existing:
                item = QListWidgetItem(os.path.basename(p))
                item.setData(Qt.UserRole, p)
                item.setToolTip(p)
                self.file_list.addItem(item)

    def _remove_selected(self) -> None:
        for item in self.file_list.selectedItems():
            self.file_list.takeItem(self.file_list.row(item))

    def _browse_output(self) -> None:
        source_path = self.file_list.item(0).data(Qt.UserRole) if self.file_list.count() else None
        start_dir = _default_save_dir_from_settings(source_path)
        if not start_dir and source_path:
            d0 = os.path.dirname(os.path.abspath(source_path))
            start_dir = d0 if os.path.isdir(d0) else ""
        d = QFileDialog.getExistingDirectory(self, "저장할 폴더 선택", start_dir)
        if d:
            self.output_edit.setText(d)

    def _on_accept(self) -> None:
        if self.file_list.count() == 0:
            QMessageBox.warning(self, "입력 필요", "처리할 PDF 파일을 1개 이상 추가하세요.")
            return
        if not self.output_edit.text().strip():
            QMessageBox.warning(self, "입력 필요", "저장할 폴더를 선택하세요.")
            return
        self.accept()

    def values(self) -> dict:
        files = [self.file_list.item(i).data(Qt.UserRole) for i in range(self.file_list.count())]
        op_key = self._OPERATIONS[self.op_combo.currentIndex()][1]
        if op_key == "watermark":
            params = {
                "text": self.wm_text.text().strip() or "워터마크",
                "font_size": self.wm_font_size.value(),
                "opacity": self.wm_opacity.value() / 100.0,
                "rotation": self.wm_rotation.value(),
            }
        elif op_key == "page_number":
            params = {
                "position": PageNumberDialog._POSITIONS[self.pn_position.currentIndex()][1],
                "fmt": self.pn_format.currentText().strip() or "{page}",
                "start_at": self.pn_start.value(),
                "font_size": self.pn_font_size.value(),
            }
        else:
            params = {"degrees": self._ROTATE_OPTIONS[self.rotate_combo.currentIndex()][1]}
        return {
            "files": files,
            "operation": op_key,
            "params": params,
            "output_dir": self.output_edit.text().strip(),
        }


class SettingsDialog(QDialog):
    """도움말 탭의 "환경설정" — 저장/내보내기 대화상자가 시작할 기본 폴더를
    고른다. 실제 계산(모드별 실제 경로 산출)은 MainWindow._default_save_dir()가
    담당하고, 이 다이얼로그는 사용자의 선택(모드 + 필요하면 지정 폴더)만 받아서
    QSettings에 저장하는 역할만 한다 — "어떻게 계산할지"와 "무엇을 저장할지"를
    분리해 어느 쪽이든 따로 바꾸기 쉽게 했다."""

    _MODE_LABELS = [
        ("사용 안 함 (그때그때 마지막으로 쓴 폴더 등 평소 동작 그대로)", "ask"),
        ("현재 문서(원본 파일)가 있는 폴더", "source_folder"),
        ("HDPDF가 설치되어 있는 폴더", "install_folder"),
        ("지정한 폴더", "custom"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("환경설정")
        self.setMinimumWidth(440)

        layout = QVBoxLayout(self)

        group = QGroupBox("기본 저장 위치")
        group_layout = QVBoxLayout(group)
        group_layout.addWidget(
            QLabel(
                "PDF 저장, 이미지/Word/PowerPoint 내보내기 등 '저장' 대화상자가\n"
                "열릴 때 어느 폴더에서 시작할지 정합니다."
            )
        )

        self.mode_combo = QComboBox()
        for label, _key in self._MODE_LABELS:
            self.mode_combo.addItem(label)
        group_layout.addWidget(self.mode_combo)

        custom_row = QHBoxLayout()
        self.custom_path_edit = QLineEdit()
        self.custom_path_edit.setReadOnly(True)
        self.custom_path_edit.setPlaceholderText("폴더를 선택하세요")
        custom_row.addWidget(self.custom_path_edit, 1)
        btn_browse = QPushButton("찾아보기...")
        btn_browse.clicked.connect(self._browse_custom_path)
        custom_row.addWidget(btn_browse)
        group_layout.addLayout(custom_row)

        layout.addWidget(group)

        img_group = QGroupBox("이미지 내보내기 기본값")
        img_layout = QFormLayout(img_group)
        img_layout.addRow(
            QLabel(
                "이미지로 내보낼 때마다 뜨는 대화상자에서 처음에 어떤 형식·해상도가\n"
                "선택돼 있을지 정합니다(그때그때 대화상자에서 바꿀 수 있음)."
            )
        )
        self.img_format_combo = QComboBox()
        for label, _key in ImageExportOptionsDialog._FORMATS:
            self.img_format_combo.addItem(label)
        img_layout.addRow("기본 형식", self.img_format_combo)

        self.img_resolution_combo = QComboBox()
        for label, _key in ImageExportOptionsDialog._RESOLUTIONS:
            self.img_resolution_combo.addItem(label)
        img_layout.addRow("기본 해상도", self.img_resolution_combo)

        layout.addWidget(img_group)

        assoc_group = QGroupBox("파일 연결")
        assoc_layout = QVBoxLayout(assoc_group)
        assoc_layout.addWidget(
            QLabel(
                "PDF 파일을 탐색기에서 더블클릭했을 때 HDPDF로 열리게 하려면\n"
                "\"연결 프로그램\" 후보로 HDPDF를 등록한 뒤, Windows 설정에서\n"
                "기본 앱으로 최종 선택해야 합니다(보안상 실제 기본 지정은\n"
                "Windows가 사용자 확인을 거치도록 강제합니다 — 이 프로그램이\n"
                "임의로 기본값을 바꿀 수 없습니다)."
            )
        )
        self.assoc_status_label = QLabel()
        assoc_layout.addWidget(self.assoc_status_label)
        assoc_btn_row = QHBoxLayout()
        btn_register_assoc = QPushButton("PDF 파일 형식에 HDPDF 등록")
        btn_register_assoc.clicked.connect(self._register_pdf_association)
        assoc_btn_row.addWidget(btn_register_assoc)
        btn_open_defaults = QPushButton("Windows 기본 앱 설정 열기")
        btn_open_defaults.clicked.connect(self._open_default_apps_settings)
        assoc_btn_row.addWidget(btn_open_defaults)
        assoc_layout.addLayout(assoc_btn_row)
        layout.addWidget(assoc_group)
        self._refresh_assoc_status()

        settings = QSettings("PDFEditorLocal", "PDFEditor")
        saved_mode = settings.value("default_save_location_mode", "ask")
        saved_custom = settings.value("default_save_custom_path", "") or ""
        mode_keys = [key for _label, key in self._MODE_LABELS]
        self.mode_combo.setCurrentIndex(mode_keys.index(saved_mode) if saved_mode in mode_keys else 0)
        self.custom_path_edit.setText(saved_custom)

        self.mode_combo.currentIndexChanged.connect(self._update_custom_row_enabled)
        self._update_custom_row_enabled()

        saved_fmt = settings.value("default_image_export_format", "png")
        fmt_keys = [key for _label, key in ImageExportOptionsDialog._FORMATS]
        self.img_format_combo.setCurrentIndex(fmt_keys.index(saved_fmt) if saved_fmt in fmt_keys else 0)

        saved_res = settings.value("default_image_export_resolution", "standard")
        res_keys = ImageExportOptionsDialog._RESOLUTION_KEYS
        self.img_resolution_combo.setCurrentIndex(res_keys.index(saved_res) if saved_res in res_keys else 0)

        layout.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_custom_row_enabled(self) -> None:
        is_custom = self._MODE_LABELS[self.mode_combo.currentIndex()][1] == "custom"
        self.custom_path_edit.setEnabled(is_custom)

    def _refresh_assoc_status(self) -> None:
        if not _pdf_assoc_is_windows():
            self.assoc_status_label.setText("Windows 전용 기능입니다.")
            return
        registered = _pdf_assoc_is_registered()
        self.assoc_status_label.setText(
            "현재 상태: 이 HDPDF가 PDF 연결 프로그램 후보로 등록되어 있습니다."
            if registered
            else "현재 상태: 아직 등록되어 있지 않습니다."
        )

    def _register_pdf_association(self) -> None:
        try:
            register_pdf_association()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"PDF 파일 연결 등록에 실패했습니다: {exc}")
            return
        self._refresh_assoc_status()
        reply = QMessageBox.question(
            self,
            "등록 완료",
            "PDF 파일을 열 수 있는 프로그램 후보로 HDPDF를 등록했습니다.\n"
            "지금 Windows 설정을 열어 기본 프로그램으로 지정하시겠습니까?\n"
            "(앱 > 기본 앱 화면에서 \"HDPDF\" 또는 \".pdf\"를 찾아 선택하세요.)",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply == QMessageBox.Yes:
            self._open_default_apps_settings()

    def _open_default_apps_settings(self) -> None:
        try:
            open_default_apps_settings()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "오류", f"설정 화면을 열지 못했습니다: {exc}")

    def _browse_custom_path(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "기본 저장 폴더 선택", self.custom_path_edit.text())
        if d:
            self.custom_path_edit.setText(d)

    def values(self) -> dict:
        mode = self._MODE_LABELS[self.mode_combo.currentIndex()][1]
        img_fmt = ImageExportOptionsDialog._FORMATS[self.img_format_combo.currentIndex()][1]
        img_res = ImageExportOptionsDialog._RESOLUTION_KEYS[self.img_resolution_combo.currentIndex()]
        return {
            "mode": mode,
            "custom_path": self.custom_path_edit.text(),
            "image_format": img_fmt,
            "image_resolution": img_res,
        }


class ImageExportOptionsDialog(QDialog):
    """썸네일 패널의 "이미지로 내보내기" 실행 전 파일 형식과 해상도를 고르는
    다이얼로그. "원본 수준"은 zoom=None으로 표현해 두고, 실제 배율 계산(페이지에
    박힌 이미지의 실제 픽셀 해상도를 역산)은 core.pdf_engine.PdfDocument.
    native_export_zoom()이 페이지마다 담당한다 — 여기서는 사용자의 선택만 받는다."""

    _RESOLUTIONS: list[tuple[str, float | None]] = [
        ("표준 (인쇄·공유용, 약 216dpi)", 3.0),
        ("화면 표시용 (약 96dpi, 파일 용량 작음)", 96 / 72),
        ("원본 수준 (문서에 포함된 이미지의 실제 해상도)", None),
    ]
    # QSettings에는 zoom(float|None)이 아니라 이 문자열 키를 저장한다 — None은
    # QSettings 왕복 시 타입이 흔들리기 쉬워서(문자열 "None"으로 저장되는 등)
    # _RESOLUTIONS와 같은 순서의 안정적인 문자열 키를 따로 둔다.
    _RESOLUTION_KEYS = ["standard", "screen", "native"]
    _FORMATS: list[tuple[str, str]] = [
        ("PNG (무손실, 용량 큼)", "png"),
        ("JPG (약간의 손실, 용량 작음)", "jpg"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("이미지로 내보내기")
        self.setMinimumWidth(400)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.format_combo = QComboBox()
        for label, _key in self._FORMATS:
            self.format_combo.addItem(label)
        form.addRow("파일 형식", self.format_combo)

        self.resolution_combo = QComboBox()
        for label, _zoom in self._RESOLUTIONS:
            self.resolution_combo.addItem(label)
        form.addRow("해상도", self.resolution_combo)

        settings = QSettings("PDFEditorLocal", "PDFEditor")
        saved_fmt = settings.value("default_image_export_format", "png")
        fmt_keys = [key for _label, key in self._FORMATS]
        if saved_fmt in fmt_keys:
            self.format_combo.setCurrentIndex(fmt_keys.index(saved_fmt))
        saved_res = settings.value("default_image_export_resolution", "standard")
        if saved_res in self._RESOLUTION_KEYS:
            self.resolution_combo.setCurrentIndex(self._RESOLUTION_KEYS.index(saved_res))

        layout.addLayout(form)

        note = QLabel(
            "※ '원본 수준'은 페이지에 포함된 이미지(스캔본 등)의 실제 픽셀 해상도를\n"
            "그대로 살려서 저장합니다. 텍스트·도형으로만 이뤄진 페이지처럼 포함된\n"
            "이미지가 없으면 원본이라는 기준 자체가 없으므로, 그럴 땐 자동으로\n"
            "고화질(300dpi) 기준으로 저장됩니다."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#888; font-size:11px;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict:
        fmt = self._FORMATS[self.format_combo.currentIndex()][1]
        zoom = self._RESOLUTIONS[self.resolution_combo.currentIndex()][1]
        return {"fmt": fmt, "zoom": zoom}


class OcrDialog(QDialog):
    """OCR(텍스트 인식) 실행 전 인식 언어를 고르는 다이얼로그. 실제 OCR 실행은
    시스템에 Tesseract-OCR이 설치돼 있어야 하므로, 미리 안내 문구를 보여준다."""

    _LANGUAGES: list[tuple[str, str]] = [
        ("한국어 + 영어", "kor+eng"),
        ("한국어", "kor"),
        ("영어", "eng"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("OCR (텍스트 인식)")
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "스캔한 이미지처럼 실제 텍스트가 없는 PDF에서 글자를 인식해,\n"
                "검색·복사가 되는 보이지 않는 텍스트 레이어를 심은 새 PDF를 만듭니다.\n"
                "원본 문서는 그대로 남고, 결과는 다른 파일로 저장됩니다.\n\n"
                "이 기능은 시스템에 Tesseract-OCR 엔진이 설치돼 있어야 동작합니다\n"
                "(없으면 실행 시 안내 메시지가 뜹니다)."
            )
        )
        form = QFormLayout()
        self.lang_combo = QComboBox()
        for label, _key in self._LANGUAGES:
            self.lang_combo.addItem(label)
        form.addRow("인식 언어", self.lang_combo)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict:
        return {"language": self._LANGUAGES[self.lang_combo.currentIndex()][1]}


class CompareDialog(QDialog):
    """PDF 두 개를 골라 페이지별 텍스트 차이를 보여주는 다이얼로그. 왼쪽에 쪽별
    동일/다름 목록, 오른쪽에 선택한 쪽의 상세 차이(unified diff)를 보여준다."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PDF 비교")
        self.resize(720, 520)
        self._result: dict | None = None

        layout = QVBoxLayout(self)

        file_a_row = QHBoxLayout()
        self.file_a_edit = QLineEdit()
        self.file_a_edit.setReadOnly(True)
        btn_a = QPushButton("파일 A 선택")
        btn_a.clicked.connect(lambda: self._pick_file(self.file_a_edit))
        file_a_row.addWidget(QLabel("A"))
        file_a_row.addWidget(self.file_a_edit, 1)
        file_a_row.addWidget(btn_a)
        layout.addLayout(file_a_row)

        file_b_row = QHBoxLayout()
        self.file_b_edit = QLineEdit()
        self.file_b_edit.setReadOnly(True)
        btn_b = QPushButton("파일 B 선택")
        btn_b.clicked.connect(lambda: self._pick_file(self.file_b_edit))
        file_b_row.addWidget(QLabel("B"))
        file_b_row.addWidget(self.file_b_edit, 1)
        file_b_row.addWidget(btn_b)
        layout.addLayout(file_b_row)

        btn_run = QPushButton("비교 시작")
        btn_run.clicked.connect(self._run_compare)
        layout.addWidget(btn_run)

        splitter = QSplitter(Qt.Horizontal)
        self.page_list = QListWidget()
        self.page_list.setMaximumWidth(220)
        self.page_list.currentRowChanged.connect(self._on_page_selected)
        splitter.addWidget(self.page_list)
        self.diff_view = QPlainTextEdit()
        self.diff_view.setReadOnly(True)
        self.diff_view.setFont(QFont("Consolas", 9))
        self.diff_view.setPlainText("비교할 PDF 두 개를 고르고 '비교 시작'을 누르세요.")
        splitter.addWidget(self.diff_view)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)

        self.summary_label = QLabel("")
        self.summary_label.setStyleSheet("color:#555;")
        layout.addWidget(self.summary_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        layout.addWidget(buttons)

    def _pick_file(self, edit: QLineEdit) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "PDF 선택", "", "PDF 파일 (*.pdf)")
        if path:
            edit.setText(path)

    def _run_compare(self) -> None:
        path_a, path_b = self.file_a_edit.text(), self.file_b_edit.text()
        if not path_a or not path_b:
            QMessageBox.information(self, "안내", "비교할 PDF 두 개를 모두 선택하세요.")
            return
        try:
            self._result = compare_pdfs(path_a, path_b)
        except PdfEngineError as exc:
            QMessageBox.critical(self, "비교 실패", str(exc))
            return
        self.page_list.clear()
        diff_count = 0
        for p in self._result["pages"]:
            label = f"{p['page'] + 1}쪽 — {'동일' if p['same'] else '다름'}"
            item = QListWidgetItem(label)
            if not p["same"]:
                item.setForeground(QColor("#d0271d"))
                diff_count += 1
            self.page_list.addItem(item)
        total = len(self._result["pages"])
        self.summary_label.setText(
            f"전체 {total}쪽 중 {diff_count}쪽이 다릅니다 "
            f"(A: {self._result['page_count_a']}쪽, B: {self._result['page_count_b']}쪽)"
        )
        if self.page_list.count():
            self.page_list.setCurrentRow(0)

    def _on_page_selected(self, row: int) -> None:
        if self._result is None or row < 0:
            return
        p = self._result["pages"][row]
        if p["same"]:
            self.diff_view.setPlainText("(이 쪽은 텍스트 내용이 A/B 문서에서 동일합니다.)")
        else:
            self.diff_view.setPlainText("\n".join(p["diff"]) or "(차이가 있지만 표시할 세부 내용이 없습니다.)")


# 도움말 탭의 "프로그램 정보"에서 보여주는 내용. 이 프로그램은 사내용이 아니라
# 배포용으로 확정됐으므로, 라이선스 절은 "검토가 필요합니다" 식으로 얼버무리지
# 않고 실제로 어떤 조건이 적용되는지, 무엇을 선택해야 하는지를 명확하게 적는다
# (라이선스 문구 자체는 사실관계이므로 단정적으로 서술 — 다만 이 회사의 구체적인
# 배포 계약이나 손해배상 책임까지 판단하는 건 법률 자문의 영역이라 그 경계는
# 마지막 안내 문구로 분명히 해뒀다).
_COMPANY_NAME = "㈜HD이앤씨 (Happy Designers)"
_COMPANY_URL = "http://www.hdenc.kr/index.php"
_LOGO_FILENAME = "company_logo.png"


def _logo_path() -> str:
    """PyInstaller로 exe를 만들면(특히 --onefile) 실행 시점에 리소스가 임시 폴더
    (sys._MEIPASS)로 풀리고, 그 안에서는 __file__ 기반 경로가 기대한 위치를 가리키지
    않을 수 있다 — 그래서 얼어붙은(frozen) 상태인지 먼저 확인하고, 맞으면 그 임시
    폴더를, 아니면(평소 `python main.py`로 실행) 지금처럼 __file__ 기준 경로를 쓴다."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base_dir = os.path.join(sys._MEIPASS, "ui")
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, "assets", _LOGO_FILENAME)


def _build_features_html() -> str:
    """도움말 탭의 "주요 기능" 버튼 전용 내용. 원래는 "프로그램 정보"(About) 안에
    저작권/라이선스 안내와 함께 섞여 있었는데, 도움말 리본 탭에 여유가 있으니 따로
    빼달라는 요청으로 분리했다 — About은 개요·저작권처럼 한 번 보고 마는 내용에,
    이 다이얼로그는 "이 프로그램으로 뭘 할 수 있는지" 둘러보는 용도에 집중한다."""
    return """
<h2>주요 기능</h2>
<ul>
<li>다중 문서 탭, 좌측 썸네일/목차/주석 패널, 전체 문서 텍스트 검색</li>
<li>페이지 회전·삭제·삽입·재정렬·추출, 병합/분할, 워터마크·쪽번호 일괄 삽입</li>
<li>
페이지를 드래그해 순서 바꾸기, 페이지를 선택하고 <b>Ctrl+C</b>로 복사한 뒤 다른
자리(다른 탭 포함)에서 우클릭 → "붙여넣기 (뒤에)"로 옮겨 담기
</li>
<li>하이라이트·메모·도장·서명 주석, 검게 칠하기(영구 마스킹)</li>
<li>이미지 삽입·선택·크기조절·이동·교체·삭제(겹친 이미지 선택, 다중 선택 포함)</li>
<li>텍스트 직접 편집(오버레이 방식), OCR(스캔본 텍스트 인식, Tesseract 별도 설치 필요)</li>
<li>PDF 비교(페이지별 텍스트 비교), 이미지 → PDF 변환, 여러 파일 일괄 처리</li>
<li>텍스트/이미지/영역(화면 캡처) 선택 후 다른 프로그램으로 복사, 실행 취소/다시 실행</li>
<li>암호 설정/해제, Word(.docx)·PowerPoint(.pptx) 변환, 전체 화면(프레젠테이션) 보기</li>
</ul>

<h2>다른 PDF 프로그램에서는 보기 힘든 기능</h2>
<p>일반적인 PDF 뷰어에는 잘 없는, 이 프로그램만의 기능 몇 가지를 소개합니다.</p>
<ul>
<li>
<b>선택한 텍스트 바로 번역</b> — 텍스트를 드래그해 선택한 뒤 우클릭(또는 "도구" 탭의
"번역" 버튼)하면 구글 번역 결과가 바로 뜹니다. PDF 특유의 줄바꿈(문장 중간이라도 화면
폭에 맞춰 끊기는 줄바꿈)을 공백으로 이어붙여서 번역하는 옵션(기본 켜짐)이 있어, 원문
그대로 보내는 것보다 훨씬 자연스러운 번역 결과를 얻을 수 있습니다.
</li>
<li>
<b>겹쳐 있는 이미지 중 원하는 것만 정확히 선택</b> — 이미지 여러 장이 겹쳐 있으면
보통 맨 위의 것만 선택되기 쉬운데, 우클릭 메뉴의 "겹쳐진 이미지 선택"으로 그 지점에
겹친 이미지 목록을 확인하고 원하는 것을 정확히 골라 선택할 수 있습니다. Ctrl+클릭으로
여러 이미지·텍스트를 한꺼번에 선택하는 것도 지원합니다.
</li>
<li>
<b>모바일 스타일 텍스트 선택 손잡이</b> — 텍스트를 선택하면 시작/끝에 물방울 모양
손잡이가 나타나는데, 이걸 드래그하면 휴대폰에서처럼 글자 하나하나 단위로 선택 범위를
정밀하게 조정할 수 있습니다.
</li>
<li>
<b>화면에 보이는 그대로 영역 캡처</b> — "영역" 선택 모드로 드래그하면, 실제 PDF 안의
이미지 객체가 아니라 화면에 보이는 그대로(텍스트·표·도형이 섞여 있어도) 스크린샷처럼
오려내 복사하거나 PNG로 저장할 수 있습니다.
</li>
<li>
<b>전체 페이지를 격자로 보며 한 번에 정리("구성" 탭)</b> — 모든 페이지를 격자로 펼쳐
놓고 드래그로 순서를 바꾸거나, 우클릭으로 회전·삭제·추출·빈 페이지 추가·다른 PDF
끼워넣기까지 한 화면에서 처리할 수 있습니다.
</li>
<li>
<b>다양한 형식으로 변환·내보내기</b> — PDF를 편집 가능한 Word(.docx)·PowerPoint(.pptx)
문서로 바꾸거나, 페이지 전체(또는 고른 페이지)를 PNG/JPG 이미지로 내보낼 수 있습니다.
이미지로 내보낼 때는 "원본 수준" 해상도(스캔한 문서에 포함된 이미지의 실제 픽셀
해상도를 그대로 살림)도 고를 수 있습니다.
</li>
<li>
<b>PDF 비교 / OCR</b> — 두 PDF를 페이지별로 비교해 달라진 부분을 찾아내거나, 텍스트가
없는 스캔 이미지 PDF에 글자를 인식시켜(Tesseract-OCR 별도 설치 필요) 검색·복사가 되는
문서로 만들 수 있습니다.
</li>
</ul>
"""


def _build_about_html() -> str:
    logo_html = ""
    logo_path = _logo_path()
    if os.path.exists(logo_path):
        logo_uri = QUrl.fromLocalFile(logo_path).toString()
        logo_html = f'<p><img src="{logo_uri}" width="320"></p>'
    return f"""
{logo_html}
<h2>HDPDF <span style="color:#999;font-size:14px;">v{APP_VERSION}</span></h2>
<p style="color:#666;">
<a href="{_COMPANY_URL}">{_COMPANY_NAME}</a> — 리본(오피스 스타일) UI 기반 Windows용 PDF 편집 도구
</p>

<h3>개요</h3>
<p>
PySide6(Qt)와 PyMuPDF를 기반으로 만든 PDF 편집기 HDPDF입니다. 여러 PDF를 탭으로 동시에 열어
페이지 구성, 주석, 이미지·텍스트 편집, 서식 변환, 보안, 검색, 비교, OCR 등을 한 프로그램
안에서 처리할 수 있도록 만들었습니다.
</p>

<p>
주요 기능과 이 프로그램만의 특별한 기능은 도움말 탭의 <b>"주요 기능"</b> 버튼에서
따로 볼 수 있습니다.
</p>

<h3>저작권 및 오픈소스 라이선스 — 배포 전 반드시 확인</h3>
<p>
이 프로그램은 <b>외부에 배포하는 것을 전제</b>로 합니다. 아래 표는 실제 설치된 패키지의
라이선스 메타데이터를 확인해 정리한 것이며, 배포 시 각 항목이 정확히 어떤 의무를
발생시키는지를 단정적으로 적었습니다.
</p>
<table cellpadding="4" cellspacing="0" style="border-collapse:collapse;">
<tr style="background:#f0f0f0;">
  <th align="left">구성 요소</th><th align="left">라이선스</th><th align="left">배포 시 의무</th>
</tr>
<tr>
  <td><b>PyMuPDF (fitz)</b><br>PDF 읽기·쓰기·렌더링 핵심 엔진</td>
  <td>AGPL v3 <i>또는</i><br>Artifex 상용 라이선스 (이중 라이선스)</td>
  <td>
    이 프로그램을 제3자에게 배포하는 행위는 AGPL이 말하는 "conveying"에 해당합니다.
    <b>다음 둘 중 하나를 반드시 선택해야 합니다:</b><br>
    ① 이 프로그램 전체의 소스코드를 AGPL v3로 공개한다, 또는<br>
    ② Artifex로부터 PyMuPDF 상용 라이선스를 구매해 비공개(독점) 소프트웨어로 배포한다.<br>
    <b>독점 소프트웨어로 판매·배포할 계획이라면 ②(상용 라이선스 구매)가 사실상
    유일한 선택지입니다.</b> 상용 라이선스 없이 소스 비공개로 배포하면 AGPL 위반입니다.
    문의: <a href="https://artifex.com">artifex.com</a>
  </td>
</tr>
<tr>
  <td><b>pdf2docx</b><br>PDF → Word 변환</td>
  <td>자체 코드는 MIT<br>(단, 내부적으로 PyMuPDF를 사용)</td>
  <td>
    패키지 자체(MIT)는 배포에 제약이 없지만, 내부적으로 PyMuPDF를 그대로 불러 쓰므로
    위 PyMuPDF 항목의 AGPL/상용 라이선스 조건이 그대로 적용됩니다 — 별도로 추가되는
    의무는 없습니다.
  </td>
</tr>
<tr>
  <td><b>python-pptx</b><br>PDF → PowerPoint 변환</td>
  <td>MIT</td>
  <td>저작권 고지문만 유지하면 배포에 특별한 제약이 없습니다.</td>
</tr>
<tr>
  <td><b>PySide6 (Qt for Python)</b><br>화면 UI 프레임워크</td>
  <td>LGPL v3<br>(GPL v2/v3 선택도 가능)</td>
  <td>
    LGPL v3 조건(동적 링크 유지, 라이선스 고지 포함, 사용자가 PySide6/Qt 라이브러리를
    교체할 수 있도록 허용)을 지키면 독점 소프트웨어로 배포할 수 있습니다. Python이
    라이브러리를 임포트해 쓰는 지금 구조는 이미 동적 링크에 해당합니다.
  </td>
</tr>
<tr>
  <td><b>Tesseract-OCR</b><br>OCR(텍스트 인식), 선택 설치</td>
  <td>Apache License 2.0</td>
  <td>
    이 프로그램에 포함해 함께 배포하지 않습니다(사용자가 자신의 PC에 별도 설치) —
    그래서 이 프로그램 배포 자체에는 추가 의무가 없습니다.
  </td>
</tr>
</table>
<p style="color:#888; font-size:11px; margin-top:10px;">
※ 위 표는 실제 배포 전 확인해야 할 조건을 정리한 것이며, 이 회사의 구체적인 배포 방식
(무상/유상, 판매 대상, 계약 조건 등)에 따른 최종 법적 판단이나 손해배상 책임까지 다루는
법률 자문은 아닙니다. 배포를 확정하기 전에 사내 법무팀 또는 지식재산권 전문 변호사의
검토를 받으시기 바랍니다.
</p>
"""


class AboutDialog(QDialog):
    """도움말 탭의 "프로그램 정보" — 회사 로고/링크, 개요, 저작권/오픈소스 라이선스
    안내를 보여준다. 이 프로그램은 배포용으로 확정됐으므로, 라이선스 절은 "검토가
    필요합니다" 식으로 두루뭉술하게 적지 않고 실제 pip 라이선스 메타데이터를 확인해
    각 구성 요소가 배포 시 정확히 어떤 의무를 발생시키는지 단정적으로 적었다
    (PyMuPDF는 AGPL/상용 이중 라이선스라 독점 배포하려면 상용 라이선스 구매가 사실상
    유일한 선택지라는 점을 특히 명확히 함). 주요 기능 소개는 도움말 탭의 여유 공간을
    살려 별도 버튼/다이얼로그(FeaturesDialog)로 분리했다 — 여기 다 몰아넣으면 "개요/
    법적 고지를 한 번 훑어보는" 용도와 "이 프로그램으로 뭘 할 수 있는지 둘러보는"
    용도가 뒤섞여 길고 산만해진다."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("HDPDF 정보")
        self.resize(600, 560)

        layout = QVBoxLayout(self)
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)  # 회사 홈페이지 링크를 실제로 열 수 있게 활성화
        browser.setHtml(_build_about_html())
        layout.addWidget(browser, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        layout.addWidget(buttons)


class FeaturesDialog(QDialog):
    """도움말 탭의 "주요 기능" — 이 프로그램으로 할 수 있는 일을 한눈에 둘러보는
    다이얼로그. AboutDialog(개요/저작권)와 분리해, 기능을 찾아보고 싶을 때 저작권
    표까지 스크롤할 필요가 없게 했다."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("주요 기능")
        self.resize(600, 560)

        layout = QVBoxLayout(self)
        browser = QTextBrowser()
        browser.setHtml(_build_features_html())
        layout.addWidget(browser, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        layout.addWidget(buttons)


class TranslateDialog(QDialog):
    """선택한 텍스트를 구글 번역(비공식 엔드포인트, core/translate.py)으로 번역해
    보여준다. 대상 언어를 바꾸면 그 자리에서 다시 번역한다. 네트워크 호출이라
    이 다이얼로그를 여는 동안 짧게 UI가 멈출 수 있는데, 이 앱의 다른 기능들도
    전부 동기 처리 방식이라(백그라운드 스레드를 안 씀) 같은 패턴을 따랐다."""

    _DEFAULT_LANGUAGE_CODE = "ko"

    def __init__(self, source_text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("번역 (Google 번역, 비공식)")
        self.resize(480, 460)
        self._source_text = source_text

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel("원문"))
        self.source_view = QPlainTextEdit(source_text)
        self.source_view.setReadOnly(True)
        self.source_view.setMaximumHeight(110)
        layout.addWidget(self.source_view)

        # PDF는 화면 폭에 맞춰 문장 중간에도 줄을 바꾸는데, 이 줄바꿈을 그대로 번역기에
        # 넘기면 문장이 뚝뚝 끊긴 것처럼 번역될 수 있다 — 기본으로 켜서 문장 단위로
        # 이어붙여 번역하고, 원본 줄바꿈 그대로 번역하고 싶으면 꺼서 다시 번역할 수 있다.
        self.collapse_check = QCheckBox("줄바꿈을 스페이스로 치환 후 번역")
        self.collapse_check.setChecked(True)
        self.collapse_check.toggled.connect(self._run_translate)
        layout.addWidget(self.collapse_check)

        lang_row = QHBoxLayout()
        lang_row.addWidget(QLabel("번역 언어"))
        self.lang_combo = QComboBox()
        default_index = 0
        for i, (label, code) in enumerate(TARGET_LANGUAGES):
            self.lang_combo.addItem(label)
            if code == self._DEFAULT_LANGUAGE_CODE:
                default_index = i
        self.lang_combo.setCurrentIndex(default_index)
        self.lang_combo.currentIndexChanged.connect(self._run_translate)
        lang_row.addWidget(self.lang_combo, 1)
        layout.addLayout(lang_row)

        layout.addWidget(QLabel("번역 결과"))
        self.result_view = QPlainTextEdit()
        self.result_view.setReadOnly(True)
        layout.addWidget(self.result_view, 1)

        btn_row = QHBoxLayout()
        self.btn_copy = QPushButton("번역 결과 복사")
        self.btn_copy.clicked.connect(self._copy_result)
        btn_row.addWidget(self.btn_copy)
        btn_retry = QPushButton("다시 번역")
        btn_retry.clicked.connect(self._run_translate)
        btn_row.addWidget(btn_retry)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        note = QLabel(
            "※ 비공식 구글 번역 엔드포인트를 사용합니다 — 인터넷 연결이 필요하며,"
            " 구글 쪽 정책이 바뀌면 동작하지 않을 수 있습니다."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#888; font-size:11px;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        layout.addWidget(buttons)

        self._run_translate()

    def _run_translate(self) -> None:
        target_code = TARGET_LANGUAGES[self.lang_combo.currentIndex()][1]
        self.result_view.setPlainText("번역 중...")
        self.btn_copy.setEnabled(False)
        QApplication.processEvents()  # "번역 중..." 문구가 실제로 화면에 그려지도록
        text_to_translate = self._source_text
        if self.collapse_check.isChecked():
            text_to_translate = collapse_wrapped_lines(text_to_translate)
        try:
            translated = translate_text(text_to_translate, target_lang=target_code)
        except TranslateError as exc:
            self.result_view.setPlainText("")
            QMessageBox.critical(self, "번역 실패", str(exc))
            return
        self.result_view.setPlainText(translated)
        self.btn_copy.setEnabled(bool(translated.strip()))

    def _copy_result(self) -> None:
        text = self.result_view.toPlainText()
        if text.strip():
            QApplication.clipboard().setText(text)
