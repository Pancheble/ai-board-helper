# 계약: 데이터 구조, API, tool 입출력

이 문서는 이후 이슈가 따르는 약속이다. 바꾸려면 이슈로 먼저 알린다. 용어는 `GLOSSARY.md`를 따른다.

## 공통

- 시각: ISO 8601 문자열 (`2026-08-05T09:30:00`).
- ID: 정수. 게시글, 댓글, 청크, 호출 로그, 실행 로그마다 따로 센다.
- 오류 응답 모양 (API와 tool 공통):

```json
{"error": {"code": "VALIDATION_ERROR", "message": "제목을 입력해 주세요"}}
```

| code | 뜻 | HTTP |
|---|---|---|
| `VALIDATION_ERROR` | 입력이 틀림 | 400 |
| `NOT_FOUND` | 대상 게시글이 없음 | 404 |
| `INTERNAL_ERROR` | 그 밖의 실패 | 500 |

## 데이터 구조

**게시글 (posts)**

| 필드 | 타입 | 설명 |
|---|---|---|
| `id` | int | |
| `title` | str | 비어 있으면 안 됨 |
| `body` | str | 비어 있으면 안 됨 |
| `author` | str | 임의 문자열, 비어 있으면 안 됨 |
| `tags` | list[str] | 0개 이상. 저장은 JSON 텍스트 |
| `created_at` | str | ISO 8601 |

**댓글 (comments)**: `id`, `post_id`, `author`, `body`, `created_at`.

**청크 (chunks)**: `id`, `post_id`, `chunk_index`, `text`(약 500자), `embedding`(BLOB), `created_at`.
게시글 문서는 제목, 태그, 본문, 댓글을 합친 텍스트다. 글이나 댓글이 바뀌면 그 글의 청크를 다시 만든다.

**tool 호출 로그 (tool_calls)**: `id`, `tool_name`, `input`(JSON 텍스트), `status`(`success` | `error`), `error_code`(실패일 때만), `agent_run_id`(Agent 밖에서 불렀으면 null), `created_at`.

**Agent 실행 (agent_runs)**: `id`, `request`, `request_type`(아래 4개 중 하나), `answer`, `created_at`.
**Agent 단계 (agent_steps)**: `id`, `run_id`, `step_no`, `kind`(`classify` | `tool` | `rag` | `final`), `tool_name`(tool일 때), `input`(JSON 텍스트), `result_summary`, `created_at`.

요청 유형 4개: `board_qa`(게시판 질문 답변), `duplicate_check`(중복 글 확인), `writing_help`(글쓰기 보조), `thread_summary`(댓글 요약).

## API

모든 본문은 JSON이다.

### 1. `GET /api/posts` 게시글 목록

응답 200. 최신순(`created_at` 내림차순), 페이지 나누기 없음.

```json
{"posts": [{"id": 1, "title": "...", "author": "student01", "tags": ["RAG"], "created_at": "2026-08-05T09:30:00"}]}
```

### 2. `GET /api/posts/<id>` 게시글 상세

응답 200. 댓글은 작성순.

```json
{"id": 1, "title": "...", "body": "...", "author": "student01", "tags": ["RAG"], "created_at": "...",
 "comments": [{"id": 1, "author": "student02", "body": "...", "created_at": "..."}]}
```

없으면 404 `NOT_FOUND`.

### 3. `POST /api/posts` 게시글 작성

요청: `{"title": str, "body": str, "author": str, "tags": [str]}` (`tags` 생략 시 `[]`).
응답 201: 상세 응답과 같은 모양(댓글은 `[]`).
빈 `title`, `body`, `author`는 400 `VALIDATION_ERROR`. 앞뒤 공백은 잘라서 본다.

### 4. `POST /api/posts/<id>/comments` 댓글 작성

요청: `{"author": str, "body": str}`.
응답 201: `{"id", "post_id", "author", "body", "created_at"}`.
빈 값은 400, 게시글이 없으면 404.

### 5. `POST /api/rag/ask` 게시판 질의응답

요청: `{"question": str}`.
응답 200:

```json
{"answer": "...", "evidence_found": true, "sources": [{"post_id": 3, "title": "..."}]}
```

근거가 기준보다 약하면 `evidence_found: false`, `sources: []`, `answer`는 "근거가 부족하다"는 답이다. LLM은 부르지 않는다.

### 6. `POST /api/agent/run` Agent 실행

요청: `{"request": str, "post_id": int?, "draft": {"title": str, "body": str, "tags": [str]}?}`.
`post_id`는 상세 "AI 요약", `draft`는 작성 화면 "AI로 점검"에서 쓴다. 둘 다 없으면 `request`만 쓴다.
응답 200:

```json
{"run_id": 7, "request_type": "board_qa", "answer": "...", "tools_used": ["search_posts", "get_post"],
 "tool_results": {"get_post": {"id": 3, "title": "..."}},
 "sources": [{"post_id": 3, "title": "..."}]}
```

`tool_results`는 성공한 tool의 결과를 이름별로 담는다(같은 이름이 여럿이면 마지막 것). 작성 화면 "AI로 점검"의 중복 가능성(`detect_duplicate`)과 추천 태그(`suggest_tags`)는 여기서 꺼낸다.

tool이 실패해도 200이다. 실패 이유는 `answer`에 들어간다. 요청 자체가 틀리면 400.

## MCP tool 입출력

같은 프로세스 레지스트리에 등록한다(ADR-0002). 입력은 스키마로 먼저 검사하고, 검사에 떨어지면 실행하지 않고 오류 응답을 돌려준다. 성공과 실패는 모두 tool 호출 로그에 남긴다.

| 이름 | 입력 | 출력 |
|---|---|---|
| `search_posts` | `{"query": str?, "tags": [str]?, "date_from": "YYYY-MM-DD"?, "date_to": "YYYY-MM-DD"?}` (하나 이상 필요) | `{"posts": [{"id", "title", "tags", "created_at"}]}` |
| `get_post` | `{"post_id": int}` | API 2번 상세 응답과 같은 모양 |
| `suggest_tags` | `{"title": str, "body": str}` | `{"tags": [str]}` (최대 5개, 기존 태그 우선) |
| `detect_duplicate` | `{"title": str, "body": str, "limit": int?}` (`limit` 기본 3) | `{"candidates": [{"post_id", "title", "score": float}], "likely_duplicate": bool}` (`score`는 0~1, 높을수록 비슷함. `RAG_MIN_SCORE`(기본 0.85)보다 낮은 글은 빼서, 비슷한 글이 없으면 빈 목록이다. `likely_duplicate`는 1위 점수가 기준선 이상인지) |
| `summarize_thread` | `{"post_id": int}` | `{"summary": str}` |

tool 오류는 계약의 오류 응답 모양을 그대로 쓴다: `{"error": {"code", "message"}}`.
