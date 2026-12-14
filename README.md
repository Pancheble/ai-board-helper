# AI 게시판 도우미

작은 게시판 위에 RAG, MCP 스타일 tool, Agent를 붙인 AI 도우미예요. LLM 활용 과정의 1주 개인 과제로 만들었어요. 게시글 데이터가 검색, tool 호출, Agent 판단에 실제로 어떻게 쓰이는지 직접 구현해 보는 게 목표라서, 게시판 자체는 일부러 단순하게 뒀어요.

- 게시글 목록, 상세, 작성, 댓글
- AI 도우미 화면: 게시판 글을 근거로 질문에 답하고 참고 글을 보여 줘요
- 글쓰기 화면의 "AI로 점검": 중복 가능성, 추천 태그, 추천 제목, 참고 글을 제안해요. 저장은 직접 해요
- 상세 화면의 "AI 요약": 게시글과 댓글 흐름을 요약해요
- AI는 제안만 해요. 글을 저장하거나 댓글을 다는 건 사람이 해요
- 회원가입, 로그인, 게시글 수정·삭제는 없어요. 작성자는 임의 문자열이에요

## 사용 기술

| 영역 | 쓴 것 |
|---|---|
| 백엔드 | Python 3.12, Flask 3 |
| 화면 | Jinja 템플릿, HTML(JavaScript 없이 폼 전송, POST 후 서버에서 다시 그림) |
| DB | SQLite (표준 `sqlite3`) |
| 벡터 검색 | 청크 임베딩을 SQLite BLOB에 저장하고, 질문과 전부 비교하는 무식한 검색 (ADR-0001) |
| LLM | OpenAI API (채팅, 임베딩). `app/llm.py`에서 표준 라이브러리 `urllib`으로 불러요. `OPENAI_BASE_URL`로 Ollama 같은 호환 서버도 쓸 수 있어요 |
| tool | 같은 프로세스 안의 레지스트리 (ADR-0002) |
| 검사 | ruff(포맷, 린트), pyright, pytest |

## 실행 방법

Python 3.12 기준이에요(CI도 3.12로 돌아요). 키는 OpenAI API 키예요.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export OPENAI_API_KEY=여기에_본인_키   # 코드나 저장소에 넣지 마세요
flask --app app seed                  # 게시글 30개를 넣고 임베딩을 만들어요
flask --app app run                   # http://127.0.0.1:5000 에서 열려요
```

- `seed`는 OpenAI 임베딩 API를 불러요. 호출은 적지만 키가 필요하고 요금이 나와요. `OPENAI_BASE_URL`을 바꾸면 그 서버를 불러요(아래 Ollama 절).
- 같은 `seed`를 여러 번 돌려도 같은 제목의 글은 다시 넣지 않아요. 임베딩은 매번 새로 만들어요.
- DB 파일은 실행한 폴더의 `board.db`예요. 지우면 처음부터 다시 시작해요.
- 키가 없으면 `seed`는 게시글도 넣기 전에 "OPENAI_API_KEY 환경 변수가 없어요"라고 멈추고 끝나요. AI 도우미 API(`/api/rag/ask`)와 Agent API(`/api/agent/run`)도 같은 메시지를 500 오류로 돌려줘요. 게시판 목록과 상세, 작성, 댓글은 키 없이도 돼요.
- 키가 틀리면(예: HTTP 401) `seed`는 게시글 30개는 넣고, 임베딩 단계에서 트레이스백을 내고 멈춰요. 이 상태에서는 청크가 0개라서 AI 도우미가 "근거가 부족하다"고 답해요. 키를 맞게 고쳐서 `seed`를 다시 돌리면 게시글은 건너뛰고 청크만 다시 만들어요.

OpenAI 키 대신 Ollama로 돌릴 수도 있어요. Ollama는 OpenAI와 같은 모양의 `/embeddings`, `/chat/completions`를 줘요.

```bash
ollama serve                       # 별도 터미널에서 띄워 두세요
ollama pull qwen2.5:7b             # 채팅 모델(함수 호출 지원)
ollama pull nomic-embed-text       # 임베딩 모델

export OPENAI_BASE_URL=http://localhost:11434/v1
export OPENAI_CHAT_MODEL=qwen2.5:7b
export OPENAI_EMBEDDING_MODEL=nomic-embed-text
flask --app app seed
flask --app app run
```

`OPENAI_BASE_URL`이 기본값(OpenAI)이 아니면 `OPENAI_API_KEY`가 없어도 멈추지 않아요.

테스트와 검사는 이렇게 돌려요.

```bash
pip install -r requirements-dev.txt
ruff format --check .
ruff check .
pyright
pytest
```

## 환경 변수

코드에서 `os.environ`으로 읽는 값은 아래 6개가 전부예요.

| 이름 | 기본값 | 설명 |
|---|---|---|
| `OPENAI_API_KEY` | 없음(필수) | OpenAI 키. `seed`, AI 도우미, Agent, AI 요약에 필요해요. `OPENAI_BASE_URL`을 기본값이 아닌 곳으로 바꾸면 없어도 돼요. 없고 기본 주소면 설명과 함께 멈춰요 |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | API 주소. Ollama는 `http://localhost:11434/v1`. 기본값이 아니면 키 없이 쓰고, 키를 보내지 않아요 |
| `OPENAI_CHAT_MODEL` | `gpt-4o-mini` | 답변과 Agent 판단에 쓰는 채팅 모델 |
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | 글 청크와 질문을 벡터로 바꾸는 임베딩 모델. 바꾸면 `seed`를 다시 돌려 임베딩을 새로 만들어야 해요 |
| `RAG_TOP_K` | `5` | 검색해서 LLM에 넘길 글의 개수 |
| `RAG_MIN_SCORE` | `0.3` | 이 점수(코사인 유사도, 0~1)보다 낮은 글은 근거로 쓰지 않아요 |
| `AGENT_MAX_STEPS` | `5` | Agent가 LLM을 부르고 tool을 쓰는 최대 반복 횟수. 넘으면 지금까지 결과로 답해요 |

`RAG_MIN_SCORE`는 detect_duplicate의 후보 기준으로도 쓰여요. `likely_duplicate` 판단 기준(0.8)은 코드 상수(`DUPLICATE_MIN_SCORE`)라서 환경 변수가 아니에요.

## 화면

| 경로 | 화면 |
|---|---|
| `/` | 게시글 목록. 최신순으로 제목, 작성자, 태그, 작성일을 보여요 |
| `/posts/new` | 글쓰기. 제목, 본문, 태그(쉼표 구분)를 입력해요. "AI로 점검"을 누르면 중복 가능성, 추천 태그, 추천 제목, 참고 글을 보여 줘요 |
| `/posts/<id>` | 게시글 상세. 본문, 댓글, 댓글 작성 폼, "AI 요약" 버튼이 있어요 |
| `/ask` | AI 도우미. 질문을 쓰면 답변과 참고 게시글 목록이 나와요 |

글과 댓글은 HTML로 해석하지 않고 글자 그대로 보여 줘요.

## API

모든 본문은 JSON이에요. 오류 모양은 모두 `{"error": {"code", "message"}}`예요. 코드는 `VALIDATION_ERROR`(400), `NOT_FOUND`(404), `INTERNAL_ERROR`(500)을 써요.

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/posts` | 게시글 목록(최신순, 페이지 나누기 없음) |
| GET | `/api/posts/<id>` | 게시글 상세와 댓글(작성순) |
| POST | `/api/posts` | 게시글 작성. `title`, `body`, `author`, `tags`(생략 시 `[]`) |
| POST | `/api/posts/<id>/comments` | 댓글 작성. `author`, `body` |
| POST | `/api/rag/ask` | 게시판 질의응답. `question`. 답변, 근거 여부, 참고 글 |
| POST | `/api/agent/run` | Agent 실행. `request`, 선택으로 `post_id`(AI 요약), `draft`(작성 중인 글) |

`/api/rag/ask` 응답 예시는 이래요.

```json
{"answer": "...", "evidence_found": true, "sources": [{"post_id": 3, "title": "..."}]}
```

`/api/agent/run`은 tool이 실패해도 200으로 돌려주고, 실패 이유를 `answer`에 적어요. 요청 자체가 틀리면 400이에요.

자세한 입출력은 [`docs/contract.md`](docs/contract.md)에 있어요.

## 데이터 구조

SQLite 테이블이에요. ID는 테이블마다 따로 세는 정수예요.

| 테이블 | 들어 있는 것 |
|---|---|
| `posts` | `id`, `title`, `body`, `author`, `tags`(JSON 텍스트), `created_at` |
| `comments` | `id`, `post_id`, `author`, `body`, `created_at` |
| `chunks` | `id`, `post_id`, `chunk_index`, `text`(약 500자), `embedding`(BLOB), `created_at` |
| `tool_calls` | tool 호출 로그. 이름, 입력, `success` 또는 `error`, 오류 코드, 어느 Agent 실행에서 불렀는지 |
| `agent_runs` | Agent 실행 한 번. 요청, 요청 유형, 최종 답변 |
| `agent_steps` | Agent 단계별 로그. 종류(`classify`, `rag`, `tool`, `final`), tool 이름, 입력, 결과 요약 |

글이나 댓글이 바뀌면 그 글의 청크를 다시 만들어요. 청크에는 제목, 태그, 본문, 댓글을 합친 문서를 써요.

## RAG 흐름

1. 글 하나를 "제목, 태그, 본문, 댓글"을 합친 문서로 만들어요.
2. 문서를 500자 단위로 나누고(겹치는 부분 50자), 청크마다 임베딩을 만들어 `chunks`에 저장해요.
3. 질문도 임베딩으로 바꾸고, 모든 청크와 코사인 유사도를 계산해요. 글마다 제일 가까운 청크 점수를 쓰고, 상위 `RAG_TOP_K`개 글을 골라요. 벡터 DB는 쓰지 않아요.
4. `RAG_MIN_SCORE`보다 낮은 글을 뺀 뒤 남은 글이 없으면 LLM을 부르지 않고 "근거가 부족하다"고 답해요.
5. 근거가 있으면 글을 context로 붙여 LLM에 질문과 함께 넘기고, 답과 참고 글 목록을 돌려줘요.

## MCP tool 목록

외부 MCP 서버 없이 같은 프로세스의 레지스트리에 등록했어요. Python 함수로 불러요(ADR-0002). 입력은 먼저 스키마로 검사하고, 틀리면 실행하지 않고 오류를 돌려줘요. 성공과 실패는 모두 `tool_calls`에 남겨요.

| 이름 | 입력 | 하는 일 |
|---|---|---|
| `search_posts` | `query`, `tags`, `date_from`, `date_to` 중 하나 이상 | 키워드, 태그, 기간으로 글을 찾아요 |
| `get_post` | `post_id` | 글 하나의 본문과 댓글을 가져와요 |
| `suggest_tags` | `title`, `body` | 태그 후보를 최대 5개 내요. 기존 태그를 먼저 써요 |
| `detect_duplicate` | `title`, `body`, `limit`(기본 3) | 비슷한 글과 점수(0~1)를 찾아요. 1위 점수가 0.8 이상이면 `likely_duplicate`가 true예요 |
| `summarize_thread` | `post_id` | 글과 댓글 흐름을 요약해요 |

## Agent 처리 흐름

1. **분류**: LLM이 요청을 네 가지 중 하나로 나눠요. `board_qa`(게시판 질문 답변), `duplicate_check`(중복 글 확인), `writing_help`(글쓰기 보조), `thread_summary`(댓글 요약).
2. **근거 모으기**: `board_qa`는 먼저 RAG 검색으로 근거 글을 모아 프롬프트에 넣어요.
3. **판단과 실행**: LLM이 tool을 고르고 실행해요. 결과를 보고 다음 행동을 정해요. 같은 tool을 같은 입력으로 다시 부르면 실행하지 않고, 이미 불렀다는 사실을 LLM에 알려요.
4. **반복 상한**: `AGENT_MAX_STEPS`번까지만 돌아요. 넘으면 지금까지 결과로 답해요.
5. **최종 답변**: 답변과 함께 사용한 tool 목록, tool 결과, 참고 글을 돌려줘요. tool이 실패했으면 그 이유가 답변에 들어가요.

모든 단계는 `agent_steps`에 남아요.

## 한계점

작성 예정

## 배운 점

작성 예정

## 테스트 질문과 결과

작성 예정
