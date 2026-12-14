"""Agent 실행(POST /api/agent/run). 요청 유형을 정하고, RAG나 tool을 골라 쓰고, 최종 답변을 낸다.

tool은 call_tool로만 부른다. LLM에 줄 함수 목록은 tools.TOOLS 레지스트리에서 만든다.
"""

import json
import os
import sqlite3
from datetime import datetime
from typing import Any

from app.llm import LLMClient, ToolCall
from app.rag import DEFAULT_MIN_SCORE, DEFAULT_TOP_K, search
from app.tools import TOOLS, Param, call_tool

REQUEST_TYPES = ("board_qa", "duplicate_check", "writing_help", "thread_summary")
DEFAULT_MAX_STEPS = 5
CLASSIFY_PROMPT = (
    "게시판 요청을 아래 네 유형 중 하나로 고르세요. 유형 이름 하나만 답하세요.\n"
    "board_qa: 게시판 글을 근거로 한 질문 답변\n"
    "duplicate_check: 새 글과 비슷한 기존 글 확인\n"
    "writing_help: 글쓰기 보조(태그 제안, 초안 점검)\n"
    "thread_summary: 게시글 댓글 흐름 요약"
)
AGENT_PROMPT = (
    "게시판 도우미예요. 필요한 tool을 골라 쓰고, 결과를 보고 한국어로 최종 답변을 하세요. "
    "같은 호출을 반복하지 마세요."
)


def max_steps() -> int:
    return int(os.environ.get("AGENT_MAX_STEPS", DEFAULT_MAX_STEPS))


def post_title(db: sqlite3.Connection, post_id: int) -> str:
    return str(db.execute("SELECT title FROM posts WHERE id = ?", (post_id,)).fetchone()["title"])


def param_schema(param: Param) -> dict[str, Any]:
    if param.kind == "int":
        schema: dict[str, Any] = {"type": "integer"}
        if param.minimum is not None:
            schema["minimum"] = param.minimum
        if param.maximum is not None:
            schema["maximum"] = param.maximum
        return schema
    if param.kind == "str_list":
        return {"type": "array", "items": {"type": "string"}}
    if param.kind == "date":
        return {"type": "string", "description": "YYYY-MM-DD"}
    return {"type": "string"}


def tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": {
                    "type": "object",
                    "properties": {n: param_schema(p) for n, p in t.params.items()},
                    "required": [n for n, p in t.params.items() if p.required],
                },
            },
        }
        for t in TOOLS.values()
    ]


def tool_sources(
    db: sqlite3.Connection, name: str, args: Any, result: dict[str, Any]
) -> list[dict[str, Any]]:
    """성공한 tool 결과에서 참고 게시글을 뽑는다."""
    if name == "search_posts":
        return [{"post_id": p["id"], "title": p["title"]} for p in result["posts"]]
    if name == "detect_duplicate":
        return [{"post_id": c["post_id"], "title": c["title"]} for c in result["candidates"]]
    if name == "get_post":
        return [{"post_id": result["id"], "title": result["title"]}]
    if name == "summarize_thread":
        return [{"post_id": args["post_id"], "title": post_title(db, args["post_id"])}]
    return []


def classify(llm: LLMClient, prompt: str) -> str:
    reply = llm.chat(
        [{"role": "system", "content": CLASSIFY_PROMPT}, {"role": "user", "content": prompt}]
    ).content
    kind = (reply or "").strip()
    # 네 유형에 없는 답은 가장 넓은 질문 답변으로 본다. 단계 로그에 분류 결과가 남는다.
    return kind if kind in REQUEST_TYPES else "board_qa"


def run_agent(
    db: sqlite3.Connection,
    llm: LLMClient,
    request: str,
    post_id: int | None = None,
    draft: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prompt = request
    if post_id is not None:
        prompt += f"\n\n게시글 ID: {post_id}"
    if draft is not None:
        prompt += f"\n\n초안: {json.dumps(draft, ensure_ascii=False)}"

    request_type = classify(llm, prompt)
    cur = db.execute(
        "INSERT INTO agent_runs (request, request_type, answer, created_at) VALUES (?, ?, NULL, ?)",
        (request, request_type, datetime.now().isoformat(timespec="seconds")),
    )
    assert cur.lastrowid is not None
    run_id = cur.lastrowid
    step_no = 0

    def log_step(kind: str, tool_name: str | None, input_text: str, summary: str) -> None:
        nonlocal step_no
        step_no += 1
        db.execute(
            "INSERT INTO agent_steps (run_id, step_no, kind, tool_name, input, result_summary,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                step_no,
                kind,
                tool_name,
                input_text,
                summary,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    log_step("classify", None, json.dumps({"request": prompt}, ensure_ascii=False), request_type)

    system = AGENT_PROMPT
    sources: list[dict[str, Any]] = []
    if request_type == "board_qa":
        # 게시판 질문은 RAG 검색으로 근거를 먼저 모은다(answer_question과 같은 검색, 같은 기준).
        top_k = int(os.environ.get("RAG_TOP_K", DEFAULT_TOP_K))
        min_score = float(os.environ.get("RAG_MIN_SCORE", DEFAULT_MIN_SCORE))
        hits = [h for h in search(db, llm, request, top_k) if h.score >= min_score]
        context = []
        for h in hits:
            title = post_title(db, h.post_id)
            sources.append({"post_id": h.post_id, "title": title})
            context.append(f"[게시글 {h.post_id}] {title}\n{h.text}")
        log_step(
            "rag",
            None,
            json.dumps({"question": request}, ensure_ascii=False),
            f"근거 게시글 {len(hits)}개",
        )
        if context:
            system += "\n\n게시판 근거:\n" + "\n\n".join(context)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    tools = tool_schemas()
    used: list[str] = []
    results: dict[
        str, Any
    ] = {}  # 성공한 tool 결과(같은 이름은 마지막 것). 화면이 제안을 그릴 때 쓴다.
    failures: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def run_call(call: ToolCall) -> str:
        try:
            args: Any = json.loads(call.arguments)
        except json.JSONDecodeError:
            args = None  # call_tool이 입력 오류로 돌려준다
        key = (call.name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if key in seen:
            repeated = {
                "error": {
                    "code": "REPEATED_CALL",
                    "message": "같은 입력으로 이미 불렀어요. 앞의 결과를 쓰거나 다른 방법으로 답하세요",
                }
            }
            log_step("tool", call.name, call.arguments, "같은 호출이라 실행하지 않았어요")
            return json.dumps(repeated, ensure_ascii=False)
        seen.add(key)
        result = call_tool(db, call.name, args, agent_run_id=run_id, llm=llm)
        if call.name in TOOLS:
            used.append(call.name)
        error = result.get("error")
        if error:
            failures.append((call.name, error["message"]))
            summary = f"실패: {error['code']}"
        else:
            sources.extend(tool_sources(db, call.name, args, result))
            results[call.name] = result
            summary = json.dumps(result, ensure_ascii=False)[:200]
        log_step("tool", call.name, call.arguments, summary)
        return json.dumps(result, ensure_ascii=False)

    answer = ""
    for _ in range(max_steps()):
        reply = llm.chat(messages, tools)
        if not reply.tool_calls:
            answer = reply.content or ""
            break
        messages.append(
            {
                "role": "assistant",
                "content": reply.content,
                "tool_calls": [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": c.arguments},
                    }
                    for c in reply.tool_calls
                ],
            }
        )
        for call in reply.tool_calls:
            messages.append({"role": "tool", "tool_call_id": call.id, "content": run_call(call)})
    else:
        # 반복 횟수를 넘었다. tool 없이 지금까지 결과로 답하게 한다.
        messages.append(
            {
                "role": "user",
                "content": "도구 호출 횟수를 다 썼어요. 지금까지 결과로 최종 답변만 하세요.",
            }
        )
        answer = llm.chat(messages).content or ""

    answer = answer.strip() or "답을 만들지 못했어요."
    if failures:
        answer += "\n\n" + "\n".join(f"tool {n} 실패: {m}" for n, m in failures)
    log_step("final", None, "{}", answer[:100])
    db.execute("UPDATE agent_runs SET answer = ? WHERE id = ?", (answer, run_id))
    db.commit()

    unique_sources = list({s["post_id"]: s for s in sources}.values())
    return {
        "run_id": run_id,
        "request_type": request_type,
        "answer": answer,
        "tools_used": list(dict.fromkeys(used)),
        "tool_results": results,
        "sources": unique_sources,
    }
