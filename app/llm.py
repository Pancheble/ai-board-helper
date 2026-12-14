import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

DEFAULT_CHAT_MODEL = "gpt-4o-mini"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
OPENAI_BASE_URL = "https://api.openai.com/v1"


class LLMError(Exception):
    """LLM 호출이나 설정이 실패했다. str(e)가 사용자에게 보일 말이다."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON 텍스트


@dataclass
class ChatResponse:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLMClient(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> ChatResponse: ...


class FakeLLMClient:
    """테스트용. 임베딩은 글자 수로 만들고, 채팅은 정해 둔 답을 돌려준다."""

    def __init__(self, reply: str = "가짜 답변") -> None:
        self.reply = reply
        self.chat_calls: list[list[dict[str, Any]]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(len(t)), 1.0] for t in texts]

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> ChatResponse:
        self.chat_calls.append(messages)
        return ChatResponse(content=self.reply)


class OpenAIClient:
    def __init__(
        self,
        api_key: str,
        chat_model: str,
        embedding_model: str,
        base_url: str = OPENAI_BASE_URL,
    ) -> None:
        self.api_key = api_key
        self.chat_model = chat_model
        self.embedding_model = embedding_model
        self.base_url = base_url.rstrip("/")

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        # 표준 라이브러리만 쓴다. 키는 헤더로만 보내고 오류 메시지에는 넣지 않는다.
        headers = {"Content-Type": "application/json"}
        if self.api_key:  # 로컬 서버(Ollama 등)는 키가 없어도 된다
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                result: dict[str, Any] = json.loads(res.read())
                return result
        except urllib.error.HTTPError as e:
            raise LLMError(f"OpenAI가 오류를 돌려줬어요 (HTTP {e.code})") from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise LLMError("OpenAI에 연결하지 못했어요. 네트워크를 확인해 주세요") from e

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        data = self._post("/embeddings", {"model": self.embedding_model, "input": texts})
        items = sorted(data["data"], key=lambda d: d["index"])
        return [[float(x) for x in d["embedding"]] for d in items]

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> ChatResponse:
        body: dict[str, Any] = {"model": self.chat_model, "messages": messages}
        if tools:
            body["tools"] = tools
        msg = self._post("/chat/completions", body)["choices"][0]["message"]
        calls = [
            ToolCall(
                id=c["id"],
                name=c["function"]["name"],
                arguments=c["function"]["arguments"],
            )
            for c in msg.get("tool_calls") or []
        ]
        return ChatResponse(content=msg.get("content"), tool_calls=calls)


def load_llm() -> LLMClient:
    """환경 변수에서 설정을 읽어 OpenAI 호환 클라이언트를 만든다.

    OPENAI_BASE_URL을 기본값(OpenAI)이 아닌 곳으로 바꾸면 로컬 서버로 보고 키 없이 쓴다.
    기본 주소에서 키가 없으면 설명과 함께 멈춘다.
    """
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    base_url = os.environ.get("OPENAI_BASE_URL", "").strip() or OPENAI_BASE_URL
    if not api_key and base_url == OPENAI_BASE_URL:
        raise LLMError(
            "OPENAI_API_KEY 환경 변수가 없어요. 셸에서 export OPENAI_API_KEY=... 로 "
            "설정한 뒤 다시 실행해 주세요. 키는 코드나 저장소에 넣지 마세요. "
            "Ollama 같은 로컬 서버를 쓰려면 OPENAI_BASE_URL을 설정하세요."
        )
    return OpenAIClient(
        api_key=api_key,
        base_url=base_url,
        chat_model=os.environ.get("OPENAI_CHAT_MODEL", DEFAULT_CHAT_MODEL),
        embedding_model=os.environ.get("OPENAI_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL),
    )
