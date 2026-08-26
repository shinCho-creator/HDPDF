"""
ui/document_state.py
---------------------
다중 탭 지원을 위한 문서별 상태 컨테이너.

MainWindow는 뷰어/썸네일 패널/리본 같은 UI는 탭 사이에서 공유하고(위젯을 탭마다
새로 만들지 않음), 탭을 바꾸면 "어떤 문서를 보여줄지"에 해당하는 이 데이터만
바꿔치기하는 방식으로 다중 문서를 지원한다 — 그래서 이 클래스는 위젯이 아니라
순수 데이터 컨테이너다. 탭 전환 시 재렌더링(썸네일/뷰어)만 다시 하면 되므로,
탭마다 QWidget 트리를 통째로 복제하는 것보다 훨씬 단순하고 실수할 여지가 적다.

여기 담기지 않은 것들(드래그 중인 좌표, 선택된 이미지, 실행 중인 도구 등)은 일부러
뺐다 — 그런 상태는 "지금 화면에 보이는 문서에서 진행 중인 제스처"에만 의미가 있고
탭을 오가는 사이 유지될 필요가 없어서(오히려 유지하면 혼란만 커짐), 탭을 바꿀 때마다
초기화하는 MainWindow 쪽 임시 상태로 남겨뒀다.
"""

from __future__ import annotations

from core.pdf_engine import PdfDocument


class DocumentState:
    def __init__(self, pdf: PdfDocument):
        self.pdf = pdf
        self.current_page = 0
        self.selected_pages: list[int] = []
        self.zoom = 1.2
        self.view_mode = "single_scroll"
        self._undo_stack: list[bytes] = []
        self._redo_stack: list[bytes] = []
        # 마지막 저장 이후 내용이 바뀌었는지 — 탭 글자/창 제목에 " *"로 표시하고,
        # 탭/창을 닫을 때 저장할지 물어보는 데 쓴다.
        self.dirty: bool = False

    @property
    def title(self) -> str:
        import os

        return os.path.basename(self.pdf.path) if self.pdf else "(제목 없음)"
