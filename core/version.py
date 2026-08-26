"""HDPDF 버전 정보 — 새 버전을 낼 때 이 파일 하나만 바꾸면 된다.

APP_VERSION은 "프로그램 정보" 화면과 QApplication.applicationVersion()에 쓰이는
표시용 문자열이다. FILE_VERSION_TUPLE은 Windows exe 속성(우클릭 > 속성 > 자세히)에
새겨지는 4자리 파일 버전으로, HDPDF.spec의 버전 리소스 파일을 만들 때 쓴다."""

APP_VERSION = "1.0"
FILE_VERSION_TUPLE = (1, 0, 0, 0)
