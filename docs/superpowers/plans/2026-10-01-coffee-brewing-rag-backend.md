# BeanFF 咖啡冲煮 RAG 后端实施计划

状态：实施步骤已完成；本轮未执行自动化测试、服务启动或 API 运行验收。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Work in the existing `D:\Projects\Beanff\backend` directory; do not create a second checkout.

**Goal:** 在 `D:\Projects\Beanff\backend` 建立可搜索的咖啡 RAG 知识库及可引用来源的冲煮顾问 REST API。

**Architecture:** FastAPI 负责版本化 API 与问答编排；Meilisearch 是配方、知识全文和语意混合检索的唯一搜索引擎；LiteLLM 负责聊天模型提供者适配。原始 JSONL、xlsx、Markdown 保留为索引真源，Docker Compose 管理 API 与 Meilisearch 持久化运行环境。

**Tech Stack:** Python 3.12, FastAPI, Pydantic Settings, Meilisearch Python SDK, LiteLLM, openpyxl, Docker Compose.

## Global Constraints

- “首期不包含管理网页、聊天网页、WordPress 插件，也不抓取手册中列举的外部网站或视频。”
- “Meilisearch 是可重建的索引，不作为唯一原始数据存储。”
- “不得因重新索引而改写原始资料。”
- “重复导入必须更新相同文件，不增加副本。”
- “`source` 与采集手册中的资料源清单可用一般知识搜索找到，但顾问的配方/原理检索默认排除它们，避免把‘资料采集来源’当作冲煮事实。”
- “密钥仅来自环境变量。”
- “引用只能来自本次召回文件。”
- 本计划不创建或执行自动化测试；只落实规格列出的行为和运行说明。

---

## 文件与模块结构

- `pyproject.toml`、`uv.lock`：Python 依赖、包元数据与可重复安装锁档。
- `.env.example`、`.gitignore`：无秘密的运行设定样板与本机资料排除规则。
- `Dockerfile`、`docker-compose.yml`：API 与 Meilisearch 服务及持久化卷。
- `app/settings.py`：Pydantic Settings 读取并验证环境设定。
- `app/main.py`、`app/routers/*.py`：FastAPI 入口及 health、recipes、knowledge、assistant 路由。
- `app/schemas.py`、`app/errors.py`：API 模型与一致错误格式。
- `app/search/documents.py`、`client.py`、`indexer.py`、`retriever.py`：文件规范化、Meili 客户端、索引与搜索。
- `app/ingest/jsonl.py`、`workbook.py`、`markdown.py`、`cli.py`：资料解析和幂等导入命令。
- `app/services/llm.py`、`assistant.py`、`prompts.py`：LiteLLM、RAG 回答编排、顾问规则。
- `README.md`：本地设定、Compose、索引导入、API 和 WordPress 后续接入说明。

## Task 1: 建立 Python/FastAPI 服务与环境设定

**Files:** Create `pyproject.toml`, `uv.lock`, `.env.example`, `.gitignore`, `Dockerfile`, `docker-compose.yml`, `app/__init__.py`, `app/settings.py`, `app/main.py`, `app/errors.py`, `app/routers/__init__.py`, `app/routers/health.py`。

**Interfaces:**
- `get_settings() -> Settings`：全服务共用且已验证的设定。
- `app: FastAPI`：注册 health 与 `/api/v1` router。
- `GET /health -> HealthResponse`：API/Meilisearch/index 状态，不含秘密。
- `api_error(code: str, message: str) -> JSONResponse`：固定 `{ "error": { "code": ..., "message": ... } }` 格式。

- [x] **Step 1: 建立 Python 套件与入口命令**

用 Python `>=3.12` 与 uv，运行依赖包含 `fastapi`、`uvicorn[standard]`、`pydantic-settings`、`meilisearch`、`litellm`、`openpyxl`；定义 `beanff-api` 和 `beanff-ingest` entry points，并生成 `uv.lock`。

```powershell
uv lock
```

- [x] **Step 2: 建立设定模型与秘密排除规则**

`Settings` 定义 `app_env`、`cors_allowed_origins`、`meili_url`、`meili_master_key`、`meili_index_uid`、embedding provider/model/base URL/key/dimensions、chat model/API base/key/temperature/timeout。`.env.example` 用空值或无效示例值；`.gitignore` 忽略 `.env`、`.venv/`、`__pycache__/` 及本机 Meilisearch volume。

- [x] **Step 3: 建立 API app、CORS 和错误格式**

`app/main.py` 建 FastAPI 实例，依 `cors_allowed_origins` 设定 allowlist 并注册 router。health 输出版本、Meilisearch ping、index 是否存在及 count；不输出 API key、带凭据 URL 或堆栈。

- [x] **Step 4: 建立 Compose 和容器入口**

`docker-compose.yml` 定义 `api`、`meilisearch`；Meilisearch 用 `MEILI_MASTER_KEY`，数据挂载 named volume，API 等待 Meilisearch healthcheck。`Dockerfile` 用 `python:3.12-slim`、uv 锁档安装依赖，并运行 `uvicorn app.main:app --host 0.0.0.0 --port 8000`。Meilisearch 管理端口不公开给浏览器。

## Task 2: 正规化与幂等导入 JSONL、XLSX、Markdown

**Files:** Create `app/schemas.py`, `app/search/documents.py`, `app/search/client.py`, `app/search/indexer.py`, `app/ingest/__init__.py`, `app/ingest/jsonl.py`, `app/ingest/workbook.py`, `app/ingest/markdown.py`, `app/ingest/cli.py`。

**Interfaces:**
- `SearchDocument`：`document_id`、`document_type`、`title`、`content`、`language`、`source_url`、`confidence`、`contested`、`assistant_eligible`、`source_id`、`method_family`、`method`、`brewer_device`、`metadata`。
- `build_documents(input_root: Path) -> list[SearchDocument]`。
- `ensure_index(client, settings) -> None`、`upsert_documents(client, documents) -> IngestSummary`。
- `beanff-ingest --input-root D:\Projects\Beanff`：以稳定 ID 幂等更新。

- [x] **Step 1: 定义统一文件 schema 与 JSONL 映射**

`document_type` 限定 `recipe`、`principle`、`flavor_term`、`source`、`quality_note`、`field_definition`、`handbook_section`。JSONL ID 使用 `recipe_id`、`principle_id`、`source_id`；风味词用 `flavor:<normalized-term-en>`。保留全部原始字段于 metadata 与可搜索文本，缺失数字为 `null`，不推算。

- [x] **Step 2: 加载四种 JSONL 数据**

读取 `jsonl/recipes.jsonl`、`principles.jsonl`、`flavors.jsonl`、`sources.jsonl`，逐行验证 JSON object；坏行记录来源路径和行号并使命令失败。建立完整文件后再写入索引。

- [x] **Step 3: 加载工作簿质检与字段字典**

以 `openpyxl.load_workbook(path, read_only=True, data_only=True)` 开启 xlsx；依表顺序读取第 6 张质检表与第 7 张字段字典表。以表头映射字段，转为 `quality_note`、`field_definition`。ID 由配方 ID/字段/告警类型或工作表名与字段名组合生成，保证同名字段在不同表中不冲突。缺少工作表或必要栏位时报出表名和缺失栏位。

- [x] **Step 4: 依标题层级切分两份 Markdown**

读取 `数据集说明.md` 与 `采集作战手册.md`，每个 Markdown heading 开始独立 section，记录 heading breadcrumb、相对文件路径和正文。前导文字也单独保留；以路径、标题路径、段序生成确定性 ID。

- [x] **Step 5: 设定 Meilisearch index schema 与 embedder**

将 `document_type`、`method_family`、`confidence`、`contested`、`brewer_device`、`method` 设为可过滤字段；`title`、`content`、`method`、`brewer_device`、`document_id` 可搜索。设定中英 localized attributes。依环境设定创建 Ollama、在线或 REST embedder，混合比例由 `SEARCH_SEMANTIC_RATIO` 控制。

- [x] **Step 6: 实作导入摘要和 rebuild 安全栏**

普通导入调用 upsert，输出读取、上传、略过、错误数量；任一输入档案错误以非零 exit code 结束。`--rebuild` 只有在明确传入时才删除并重建 index，不得由普通导入隐式清除资料。

## Task 3: 提供 recipe、knowledge search 与 health API

**Files:** Create `app/search/retriever.py`, `app/routers/recipes.py`, `app/routers/knowledge.py`；Modify `app/main.py`、`app/schemas.py`。

**Interfaces:**
- `search_recipes(q, method_family, method, brewer_device, confidence, limit, offset)`。
- `search_knowledge(q, document_type, method_family, confidence, contested, limit)`。
- Routes: `GET /api/v1/recipes`、`GET /api/v1/recipes/{recipe_id}`、`GET /api/v1/knowledge/search`。

- [x] **Step 1: 建立共享 retriever 和安全 filters**

Retriever 注入 Meilisearch client/index UID，所有 filter 值先 escape 引号与反斜线。列表 `limit` 限 1–100；分页由 `limit`、`offset` 完成。`find_recipe(recipe_id)` 同时按 ID 和 `document_type=recipe` 限定。

- [x] **Step 2: 实作 recipe list/detail**

列表依 query 参数筛选并返回 `items`、`total`、`limit`、`offset`；detail 回完整原始参数、来源 URL、可信度。找不到时返回 404 `recipe_not_found`。

- [x] **Step 3: 实作 knowledge hybrid search**

`q` 必填；过滤 type、family、confidence、contested。请求 Meilisearch hybrid search，使用设定的 embedder 与 semantic ratio。响应每笔回传 ID、type、title、摘要、分数、confidence、contested、source URL。

- [x] **Step 4: 完成 health 状态**

Health 检查 Meilisearch ping、index UID/index 存在与文件数；搜索依赖不可用回 503。不得执行可能计费的聊天模型调用。

## Task 4: 建立带真实引用的咖啡冲煮顾问

**Files:** Create `app/services/__init__.py`, `app/services/llm.py`, `app/services/prompts.py`, `app/services/assistant.py`, `app/routers/assistant.py`；Modify `app/schemas.py`、`app/main.py`。

**Interfaces:**
- `ChatRequest(question: str, locale: str | None, brew_context: BrewContext | None, history: list[ChatMessage])`。
- `ChatResponse(answer: str, citations: list[Citation], follow_up_question: str | None)`。
- `async complete(messages: list[dict[str, str]], settings: Settings) -> str`。
- `answer_brewing_question(request: ChatRequest) -> ChatResponse`。
- Route: `POST /api/v1/assistant/chat`。

- [x] **Step 1: 定义 system prompt 和响应 schema**

Prompt 规则：跟随用户语言；给出可执行步骤；优先高可信度/字段完整配方；明确标注争议或低可信度；不发明数字或来源；资料不足时承认；一次优先调整一个变量；区分来源结论和模型推论。

- [x] **Step 2: 实作 LiteLLM wrapper**

用 `litellm.acompletion`；`CHAT_MODEL`、`CHAT_API_BASE`、`CHAT_API_KEY`、温度和 timeout 从 Settings 注入。转换 timeout、auth、quota 类异常成不含秘密的内部 provider error。

- [x] **Step 3: 实作带冲煮条件的检索编排**

将 question、brew_context 与客户端传来的最近 history 组成检索查询，top-k 默认 6。顾问只召回 `assistant_eligible=true` 的 `recipe`、`principle`、`flavor_term` 与相关 `handbook_section`；资料来源目录、版权/采集说明、质检/字段字典仅供 wiki 搜索。检索上下文携带 ID/type/title/confidence/contested/source URL。

- [x] **Step 4: 构造 citations 并注册 chat route**

Citations 由召回资料建立，不采信模型自创的 ID/URL。空召回时不调用模型、回空 citations 并说明资料不足。Meili error 回 503、模型 timeout 回 504、上游 auth/quota 映射 502/503；输入验证限制问题长度和 history role。

## Task 5: 完成本地启动与 WordPress 接入文档

**Files:** Create `README.md`；Modify `.env.example`、`docker-compose.yml`、`pyproject.toml`。

**Interfaces:** 使用者能复制环境样板、启动 Compose、导入来源并通过 OpenAPI 查看 API；WordPress 日后只接 FastAPI，不接触 Meilisearch master key。

- [x] **Step 1: 写全 chat 与 embedding 独立设定样板**

`.env.example` 明列 chat 的模型/base/key 与 embedding 的 provider/model/base/key/dimensions，另列 `SEARCH_SEMANTIC_RATIO`。提供 Ollama 与 OpenAI-compatible 示例，并说明 chat/embedding 可以分别选择 provider。

- [x] **Step 2: 写 Windows 开发启动流程**

README 指令：安装 uv 与 Docker Desktop、复制 `.env.example` 为 `.env`、运行 `docker compose up --build -d`、运行 `uv run beanff-ingest --input-root D:\Projects\Beanff`、打开 API `/docs`。解释 Docker 内 Ollama 可用 `host.docker.internal` 连接宿主。

- [x] **Step 3: 写 API 调用及部署边界**

提供 PowerShell 样例调用 recipes、knowledge/search、assistant/chat，描述 response citations、错误码、分页/top-k、CORS allowlist 与 `/health`。公网部署需 HTTPS、请求节流和 API access control；浏览器不可接收 Meilisearch key。

- [x] **Step 4: 写索引备份/重建说明**

说明备份 Meilisearch volume、使用原始来源重建 index、embedding 更换后重算向量，以及授权/可信度/争议字段保留规则。

## 计划自检

- 规格架构、七种文档类型、三组 API、顾问证据策略、环境设定、错误处理、Docker、CORS、秘密、持久化、备份均落到对应 task。
- recipe list/detail 与 knowledge/chat response 使用规格中定义的字段名。
- 每项计划输出有确定路径、函数名或 route；没有 TODO/TBD 或不完整任务描述。
- Git 仓库尚未初始化于 `D:\Projects\Beanff`；计划不含 commit 操作，也不应擅自在该目录建立 Git 仓库。



