"""Windows에서 PDF 파일을 HDPDF로 열 수 있게 등록하는 기능.

관리자 권한 없이 현재 사용자 범위(HKEY_CURRENT_USER)에만 기록한다. Windows
8부터는 확장자의 실제 "기본 프로그램" 지정(UserChoice)이 해시로 보호돼 있어
프로그램이 레지스트리를 직접 써서 조용히 기본값을 바꿀 수 없다(사용자 동의
없는 탈취를 막기 위한 보안 장치라 우회하지 않는다). 그래서 여기서는 HDPDF를
"열 수 있는 후보 프로그램"으로만 등록하고, 실제 기본 앱 지정은 Windows 설정
화면에서 사용자가 직접 완료하도록 안내한다 — 다른 정상적인 PDF 뷰어들이
"기본 프로그램으로 설정" 버튼을 구현하는 것과 같은 방식이다.
"""

from __future__ import annotations

import os
import sys

PROG_ID = "HDPDF.Document"
APP_NAME = "HDPDF"


def is_windows() -> bool:
    return sys.platform == "win32"


def exe_path() -> str:
    """더블클릭 시 실행될 대상 경로. 빌드된 exe(onefile)에서는 sys.executable이
    HDPDF.exe 자신이고, 개발 모드(python main.py)에서는 python.exe가 되므로
    실제로 파일 연결 등록은 빌드된 exe에서 쓸 때만 의미가 있다."""
    return sys.executable if getattr(sys, "frozen", False) else os.path.abspath(sys.argv[0])


def register_pdf_association() -> None:
    """PDF의 "연결 프로그램"/"기본 앱" 후보 목록에 HDPDF를 등록한다."""
    if not is_windows():
        raise RuntimeError("이 기능은 Windows에서만 지원됩니다.")
    import winreg

    exe = exe_path()
    command = f'"{exe}" "%1"'
    icon = f'"{exe}",0'

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"Software\\Classes\\{PROG_ID}") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "HDPDF PDF 문서")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"Software\\Classes\\{PROG_ID}\\DefaultIcon") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, icon)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"Software\\Classes\\{PROG_ID}\\shell\\open\\command") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, command)

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Software\\Classes\\.pdf\\OpenWithProgids") as k:
        winreg.SetValueEx(k, PROG_ID, 0, winreg.REG_NONE, b"")

    caps_key = f"Software\\{APP_NAME}\\Capabilities"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, caps_key) as k:
        winreg.SetValueEx(k, "ApplicationName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(k, "ApplicationDescription", 0, winreg.REG_SZ, "HDPDF PDF 편집기")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, caps_key + "\\FileAssociations") as k:
        winreg.SetValueEx(k, ".pdf", 0, winreg.REG_SZ, PROG_ID)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Software\\RegisteredApplications") as k:
        winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, caps_key)


def is_registered() -> bool:
    """현재 exe 경로로 이미 등록돼 있는지 확인한다(설정 화면에 상태 표시용)."""
    if not is_windows():
        return False
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, f"Software\\Classes\\{PROG_ID}\\shell\\open\\command"
        ) as k:
            value, _ = winreg.QueryValueEx(k, "")
    except FileNotFoundError:
        return False
    return exe_path().lower() in value.lower()


def open_default_apps_settings() -> None:
    """실제 "기본 프로그램" 지정은 사용자 동의가 필요하므로(위 모듈 설명 참고)
    Windows 설정의 기본 앱 화면을 열어 사용자가 직접 마무리하도록 한다."""
    if not is_windows():
        raise RuntimeError("이 기능은 Windows에서만 지원됩니다.")
    os.startfile("ms-settings:defaultapps")
