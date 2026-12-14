"""MCP 스타일 tool 레지스트리(ADR-0002). 같은 프로세스 안에서 Python으로 부른다. HTTP API는 없다.

tool을 부르면 입력을 먼저 검사하고, 검사에 떨어지면 실행하지 않고 오류를 돌려준다.
성공이든 실패든 tool 호출 로그 테이블(tool_calls)에 한 줄 남긴다.
"""

import json
import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.llm import LLMClient
from app.rag import DEFAULT_MIN_SCORE, search

# llm은 LLM을 쓰는 tool만 본다. 호출하는 쪽(Agent 등)이 call_tool에 넘긴다. 없으면 None.
Runner = Callable[[sqlite3.Connection, dict[str, Any], LLMClient | None], dict[str, Any]]
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
SUGGEST_TAGS_LIMIT = 5  # 태그 후보 개수 상한(계약: 최대 5개)
DUPLICATE_LIMIT = 3  # 기본 후보 개수(계약)
# ponytail: 임시 기준선. 실제 글로 몇 번 돌려 보고 맞춘다.
DUPLICATE_MIN_SCORE = 0.8


class ToolError(Exception):
    """tool이 실패했다. code와 message는 계약의 오류 모양으로 나간다."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Param:
    kind: str  # "str" | "int" | "str_list" | "date"
    required: bool = False
    minimum: int | None = None  # int일 때만
    maximum: int | None = None


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: dict[str, Param]
    run: Runner
    # 항목마다 본 뒤의 교차 검사. 문제가 있으면 메시지를, 없으면 None을 돌려준다.
    check: Callable[[dict[str, Any]], str | None] | None = None


TOOLS: dict[str, Tool] = {}


def register(tool: Tool) -> None:
    if tool.name in TOOLS:
        raise ValueError(f"이미 등록된 tool이에요: {tool.name}")
    TOOLS[tool.name] = tool


def check_param(name: str, value: Any, param: Param) -> Any:
    if param.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolError("VALIDATION_ERROR", f"{name}은(는) 정수여야 해요")
        if param.minimum is not None and value < param.minimum:
            raise ToolError("VALIDATION_ERROR", f"{name}은(는) {param.minimum} 이상이어야 해요")
        if param.maximum is not None and value > param.maximum:
            raise ToolError("VALIDATION_ERROR", f"{name}은(는) {param.maximum} 이하여야 해요")
        return value
    if param.kind == "str":
        text = value.strip() if isinstance(value, str) else ""
        if not text:
            raise ToolError("VALIDATION_ERROR", f"{name}을(를) 입력해 주세요")
        return text
    if param.kind == "str_list":
        if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
            raise ToolError("VALIDATION_ERROR", f"{name}은(는) 문자열 목록이어야 해요")
        return [t.strip() for t in value if t.strip()]
    # date: YYYY-MM-DD만 받는다. 문자열 비교로 기간을 거르니 자릿수가 고정돼야 한다.
    if isinstance(value, str) and DATE_RE.fullmatch(value):
        try:
            datetime.strptime(value, "%Y-%m-%d")
            return value
        except ValueError:
            pass
    raise ToolError("VALIDATION_ERROR", f"{name}은(는) YYYY-MM-DD 형식이어야 해요")


def validate(tool: Tool, args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise ToolError("VALIDATION_ERROR", "입력은 객체여야 해요")
    unknown = sorted(set(args) - set(tool.params))
    if unknown:
        raise ToolError("VALIDATION_ERROR", f"알 수 없는 입력이에요: {', '.join(unknown)}")
    clean: dict[str, Any] = {}
    for name, param in tool.params.items():
        value = args.get(name)
        if value is None:
            if param.required:
                raise ToolError("VALIDATION_ERROR", f"{name}을(를) 입력해 주세요")
            continue
        clean[name] = check_param(name, value, param)
    message = tool.check(clean) if tool.check else None
    if message:
        raise ToolError("VALIDATION_ERROR", message)
    return clean


def call_tool(
    db: sqlite3.Connection,
    name: str,
    args: Any,
    agent_run_id: int | None = None,
    llm: LLMClient | None = None,
) -> dict[str, Any]:
    """tool 하나를 검사하고 실행한 뒤 호출 로그를 남긴다. 결과나 {"error": ...}를 돌려준다."""
    try:
        tool = TOOLS.get(name)
        if tool is None:
            raise ToolError("VALIDATION_ERROR", f"없는 tool이에요: {name}")
        out = tool.run(db, validate(tool, args), llm)
    except ToolError as e:
        out = {"error": {"code": e.code, "message": e.message}}
    except Exception:  # noqa: BLE001 - 예상 못 한 실패도 같은 모양으로 돌려주는 게 목적
        # 원인 메시지는 밖으로 내보내지 않는다.
        out = {"error": {"code": "INTERNAL_ERROR", "message": "tool 실행에 실패했어요"}}
    error = out.get("error")
    db.execute(
        "INSERT INTO tool_calls (tool_name, input, status, error_code, agent_run_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            name,
            json.dumps(args, ensure_ascii=False, default=str),
            "error" if error else "success",
            error["code"] if error else None,
            agent_run_id,
            datetime.now().isoformat(timespec="seconds"),
        ),
    )
    db.commit()
    return out


def search_check(args: dict[str, Any]) -> str | None:
    if not (args.get("query") or args.get("tags") or args.get("date_from") or args.get("date_to")):
        return "검색어, 태그, 기간 중 하나는 입력해 주세요"
    if args.get("date_from") and args.get("date_to") and args["date_from"] > args["date_to"]:
        return "시작일이 끝일보다 늦어요"
    return None


def search_posts(
    db: sqlite3.Connection, args: dict[str, Any], llm: LLMClient | None
) -> dict[str, Any]:
    # ponytail: 게시글을 전부 읽고 파이썬에서 거른다. 글이 수천 개를 넘으면 SQL LIKE와 인덱스로 바꾼다.
    posts = []
    for row in db.execute("SELECT * FROM posts ORDER BY created_at DESC, id DESC"):
        tags = json.loads(row["tags"])
        if args.get("query") and args["query"].lower() not in (
            f"{row['title']}\n{row['body']}".lower()
        ):
            continue
        if args.get("tags") and not set(args["tags"]) & set(tags):
            continue  # 찾는 태그 중 하나라도 붙은 글
        day = row["created_at"][:10]
        if args.get("date_from") and day < args["date_from"]:
            continue
        if args.get("date_to") and day > args["date_to"]:
            continue
        posts.append(
            {"id": row["id"], "title": row["title"], "tags": tags, "created_at": row["created_at"]}
        )
    return {"posts": posts}


def get_post(db: sqlite3.Connection, args: dict[str, Any], llm: LLMClient | None) -> dict[str, Any]:
    row = db.execute("SELECT * FROM posts WHERE id = ?", (args["post_id"],)).fetchone()
    if row is None:
        raise ToolError("NOT_FOUND", "게시글을 찾을 수 없어요")
    comments = db.execute(
        "SELECT id, author, body, created_at FROM comments WHERE post_id = ? ORDER BY id",
        (row["id"],),
    ).fetchall()
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "author": row["author"],
        "tags": json.loads(row["tags"]),
        "created_at": row["created_at"],
        "comments": [
            {"id": c["id"], "author": c["author"], "body": c["body"], "created_at": c["created_at"]}
            for c in comments
        ],
    }


register(
    Tool(
        name="search_posts",
        description="키워드, 태그, 기간(시작일·끝일)으로 게시글을 찾는다. 하나 이상 필요하다.",
        params={
            "query": Param("str"),
            "tags": Param("str_list"),
            "date_from": Param("date"),
            "date_to": Param("date"),
        },
        run=search_posts,
        check=search_check,
    )
)


def suggest_tags(
    db: sqlite3.Connection, args: dict[str, Any], llm: LLMClient | None
) -> dict[str, Any]:
    if llm is None:
        raise ToolError("INTERNAL_ERROR", "LLM이 연결되지 않았어요")
    # ponytail: 기존 태그를 전부 프롬프트에 넣는다. 태그가 수백 개를 넘으면 빈도순 상위만 넣는다.
    existing = sorted(
        {t for row in db.execute("SELECT tags FROM posts") for t in json.loads(row["tags"])}
    )
    reply = (
        llm.chat(
            [
                {
                    "role": "system",
                    "content": (
                        f"게시글에 맞는 태그를 최대 {SUGGEST_TAGS_LIMIT}개 고르세요. "
                        "기존 태그 중 맞는 것을 먼저 고르고, 없으면 새 태그를 만드세요. "
                        'JSON {"tags": [...]} 으로만 답하세요.\n'
                        f"기존 태그: {json.dumps(existing, ensure_ascii=False)}"
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {"title": args["title"], "body": args["body"]}, ensure_ascii=False
                    ),
                },
            ]
        ).content
        or ""
    )
    try:
        picked = json.loads(reply)["tags"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise ToolError("INTERNAL_ERROR", "태그 후보를 읽지 못했어요") from e
    if not isinstance(picked, list) or not all(isinstance(t, str) for t in picked):
        raise ToolError("INTERNAL_ERROR", "태그 후보를 읽지 못했어요")
    unique = list(dict.fromkeys(t.strip() for t in picked if t.strip()))
    old = [t for t in unique if t in existing]
    new = [t for t in unique if t not in existing]
    return {"tags": (old + new)[:SUGGEST_TAGS_LIMIT]}


def detect_duplicate(
    db: sqlite3.Connection, args: dict[str, Any], llm: LLMClient | None
) -> dict[str, Any]:
    if llm is None:
        raise ToolError("INTERNAL_ERROR", "LLM이 연결되지 않았어요")
    # 새 글을 한 덩어리로 보고, 기존 청크와 비교한다(글마다 제일 가까운 청크 점수). 점수는 0~1로 자른다.
    hits = search(db, llm, f"{args['title']}\n{args['body']}", args.get("limit", DUPLICATE_LIMIT))
    # 질문 답변과 같은 기준(RAG_MIN_SCORE)보다 낮은 글은 비슷한 글이 아니니 뺀다.
    min_score = float(os.environ.get("RAG_MIN_SCORE", DEFAULT_MIN_SCORE))
    candidates = []
    for hit in hits:
        if hit.score < min_score:
            continue
        row = db.execute("SELECT title FROM posts WHERE id = ?", (hit.post_id,)).fetchone()
        candidates.append(
            {"post_id": hit.post_id, "title": row["title"], "score": max(0.0, hit.score)}
        )
    return {
        "candidates": candidates,
        "likely_duplicate": bool(candidates) and candidates[0]["score"] >= DUPLICATE_MIN_SCORE,
    }


register(
    Tool(
        name="detect_duplicate",
        description="새 글과 비슷한 기존 게시글을 점수 높은 순으로 준다. 기준선을 넘었는지도 준다.",
        params={
            "title": Param("str", required=True),
            "body": Param("str", required=True),
            "limit": Param("int", minimum=1),
        },
        run=detect_duplicate,
    )
)
register(
    Tool(
        name="get_post",
        description="게시글 ID 하나의 본문과 댓글을 준다.",
        params={"post_id": Param("int", required=True, minimum=1)},
        run=get_post,
    )
)
register(
    Tool(
        name="suggest_tags",
        description="제목과 본문에 맞는 태그 후보를 준다. 기존 태그를 먼저 낸다.",
        params={
            "title": Param("str", required=True),
            "body": Param("str", required=True),
        },
        run=suggest_tags,
    )
)


def summarize_thread(
    db: sqlite3.Connection, args: dict[str, Any], llm: LLMClient | None
) -> dict[str, Any]:
    if llm is None:
        raise ToolError("INTERNAL_ERROR", "LLM이 연결되지 않았어요")
    # get_post가 없는 글은 NOT_FOUND로 끊는다. 댓글이 없으면 본문만 보낸다.
    post = get_post(db, args, llm)
    reply = llm.chat(
        [
            {
                "role": "system",
                "content": "게시글 본문과 댓글 흐름을 짧게 요약하세요. 댓글이 없으면 본문만 요약하세요.",
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "title": post["title"],
                        "body": post["body"],
                        "comments": [
                            {"author": c["author"], "body": c["body"]} for c in post["comments"]
                        ],
                    },
                    ensure_ascii=False,
                ),
            },
        ]
    ).content
    if not reply or not reply.strip():
        raise ToolError("INTERNAL_ERROR", "요약을 만들지 못했어요")
    return {"summary": reply.strip()}


register(
    Tool(
        name="summarize_thread",
        description="게시글 하나의 본문과 댓글 흐름을 요약한다. 댓글이 없으면 본문만 요약한다.",
        params={"post_id": Param("int", required=True, minimum=1)},
        run=summarize_thread,
    )
)
