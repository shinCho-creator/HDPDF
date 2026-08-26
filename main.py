"""
HDPDF - 진입점

실행:
    python main.py

Windows에서 단일 exe로 패키징하려면 (Windows 환경에서 실행):
    pip install pyinstaller
    pyinstaller --noconsole --onefile --name HDPDF main.py
"""

import os
import sys

from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication

from core.version import APP_VERSION
from ui.main_window import MainWindow, app_icon_path


def _qt_message_handler(msg_type, context, message: str) -> None:  # noqa: ARG001
    """Qt 내부에서 나오는, 무시해도 되는 경고를 걸러낸다.

    Windows에서 QApplication이 네이티브(Windows) 스타일을 초기화하는 과정에서
    시스템 폰트를 조회하다가 'QFont::setPointSize: Point size <= 0 (-1), must
    be greater than 0' 경고를 내는 경우가 있다. 이 경고는 QApplication 생성
    시점(즉 app.setFont()를 호출하기도 전)에 Qt 내부에서 발생하는 것이라
    setFont()로는 막을 수 없고, 실제 화면 표시나 기능에는 영향이 없는 노이즈성
    메시지다. 콘솔이 지저분해 보이는 것을 막기 위해 이 특정 경고만 걸러낸다.
    """
    if "QFont::setPointSize" in message:
        return
    if msg_type == QtMsgType.QtDebugMsg:
        return
    sys.stderr.write(message + "\n")


def _set_windows_app_user_model_id() -> None:
    """`python main.py`로 실행할 때(아직 exe로 빌드하지 않은 상태) 작업표시줄
    아이콘이 우리 앱 아이콘이 아니라 python.exe 아이콘으로 뜨는 경우가 있다 —
    Windows는 창 자체의 아이콘(WM_SETICON)과는 별개로, 작업표시줄에서 어떤
    프로세스로 묶어 보여줄지를 "AppUserModelID"라는 것으로 판단하는데, 이걸
    따로 설정하지 않으면 python.exe의 기본 정체성(과 아이콘)을 그대로 물려받기
    때문이다. 실행 파일(exe)로 빌드했을 때는 exe 자체에 아이콘이 박혀 있어
    (HDPDF.spec의 icon= 옵션) 이 문제가 없지만, 개발 중 파이썬으로 바로 실행할
    때를 위해 여기서도 명시적으로 고유 ID를 설정해 작업표시줄이 우리 창 아이콘을
    쓰게 만든다. Windows 전용 API라 다른 OS에서는 조용히 건너뛴다."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HDeNC.HDPDF.Editor.1")
    except Exception:  # noqa: BLE001
        pass  # 이 호출이 실패해도 앱 실행 자체에는 지장이 없으므로 조용히 넘어간다


def _pdf_path_from_argv(argv: list[str]) -> str | None:
    """명령줄 인자(argv[1:])에서 실제로 존재하는 첫 .pdf 경로를 찾는다. 파일
    연결로 실행됐을 때(`HDPDF.exe "C:\\...\\file.pdf"`) 열어줄 대상을 고르는
    로직만 따로 뗀 순수 함수 — QApplication 없이도 단위 테스트할 수 있다."""
    for arg in argv[1:]:
        if arg.lower().endswith(".pdf") and os.path.isfile(arg):
            return arg
    return None


def main() -> None:
    _set_windows_app_user_model_id()
    # QApplication을 만들기 '전'에 설치해야, 생성 과정에서 나오는 경고까지 걸러진다.
    qInstallMessageHandler(_qt_message_handler)

    app = QApplication(sys.argv)
    app.setApplicationName("HDPDF")
    app.setApplicationVersion(APP_VERSION)
    icon_path = app_icon_path()
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    # Windows 네이티브 스타일은 초기화 시 시스템 폰트를 조회하면서 위 QFont 경고를
    # 유발하는 경우가 있다. Fusion 스타일을 쓰면 그 코드 경로 자체를 타지 않아
    # 경고의 원인을 근본적으로 피할 수 있고, 여러 환경에서 UI 모양도 일관돼 보인다.
    app.setStyle("Fusion")
    app.setFont(QFont("Malgun Gothic", 9))

    window = MainWindow()
    window.show()

    # Windows에서 "PDF 파일 형식에 HDPDF 등록"으로 연결해두면, 탐색기에서 PDF를
    # 더블클릭했을 때 `HDPDF.exe "C:\...\file.pdf"`처럼 경로가 인자로 넘어온다.
    startup_pdf = _pdf_path_from_argv(sys.argv)
    if startup_pdf:
        window._load_document(startup_pdf)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
