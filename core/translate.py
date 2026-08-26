"""
core/translate.py
------------------
선택한 텍스트를 구글 번역으로 번역하는 기능. UI(PySide6)와 분리되어 있어 단독으로
테스트/재사용 가능(core/pdf_engine.py와 같은 원칙).

**중요(비공식 API)**: 여기서 쓰는 `translate.googleapis.com/translate_a/single`은
구글이 자사 번역 위젯/앱에서 내부적으로 쓰는 공개되지 않은(비공식) 엔드포인트다.
API 키나 결제 계정 없이 바로 쓸 수 있어 간단하지만, 구글의 공식 지원 대상이 아니라서:
  - 예고 없이 막히거나 응답 형식이 바뀔 수 있다(그러면 이 기능이 멈춘다).
  - 사용량이 많으면 일시적으로 차단(429 등)될 수 있다.
  - 상용 서비스의 핵심 기능으로 의존하기엔 적합하지 않다 — 사용자가 "비공식 무료
    방식"을 명시적으로 선택했기 때문에 이 방식으로 구현했다(README/도움말에도
    이 사실을 안내해둠). 나중에 안정성이 더 필요해지면 공식 Google Cloud
    Translation API(유료, API 키 필요)로 교체하는 걸 고려할 것.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

# 번역 대상 언어 — (표시 라벨, 구글 번역 언어 코드). UI(TranslateDialog)가 그대로 가져다 쓴다.
TARGET_LANGUAGES: list[tuple[str, str]] = [
    ("한국어", "ko"),
    ("영어", "en"),
    ("일본어", "ja"),
    ("중국어 (간체)", "zh-CN"),
    ("중국어 (번체)", "zh-TW"),
    ("베트남어", "vi"),
    ("스페인어", "es"),
    ("프랑스어", "fr"),
    ("독일어", "de"),
    ("러시아어", "ru"),
]

_ENDPOINT = "https://translate.googleapis.com/translate_a/single"
_USER_AGENT = "Mozilla/5.0 (compatible; PDF-Editor-Internal-Tool)"


class TranslateError(Exception):
    """번역 중 발생하는, 사용자에게 그대로 보여줄 만한 에러."""


def translate_text(text: str, *, target_lang: str = "ko", source_lang: str = "auto", timeout: float = 6.0) -> str:
    """text를 target_lang으로 번역해 돌려준다. source_lang="auto"면 원문 언어를
    구글이 자동 감지한다.

    긴 텍스트는 구글이 내부적으로 문장/줄 단위로 여러 조각(segment)을 돌려주는데,
    이 조각들을 순서대로 이어 붙여 하나의 문자열로 만든다."""
    text = text.strip()
    if not text:
        return ""
    query = urllib.parse.urlencode(
        {"client": "gtx", "sl": source_lang, "tl": target_lang, "dt": "t", "q": text}
    )
    url = f"{_ENDPOINT}?{query}"
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise TranslateError(
            f"구글 번역 서버가 요청을 거부했습니다(코드 {exc.code}). "
            "짧은 시간에 너무 여러 번 요청했거나, 구글이 이 비공식 방식을 막았을 수 있습니다."
        ) from exc
    except urllib.error.URLError as exc:
        raise TranslateError(
            "구글 번역 서버에 연결하지 못했습니다. 인터넷 연결(또는 사내 방화벽·프록시 설정)을 확인해주세요."
        ) from exc
    except TimeoutError as exc:
        raise TranslateError("번역 요청 시간이 초과되었습니다. 잠시 후 다시 시도해주세요.") from exc

    try:
        data = json.loads(raw)
        segments = data[0]
        return "".join(seg[0] for seg in segments if seg and seg[0])
    except (ValueError, TypeError, IndexError, KeyError) as exc:
        raise TranslateError(
            "번역 결과를 해석하지 못했습니다 — 구글이 비공식 엔드포인트의 응답 형식을 "
            "바꿨을 수 있습니다."
        ) from exc
