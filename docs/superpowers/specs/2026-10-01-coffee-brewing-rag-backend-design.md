# BeanFF 咖啡冲煮 RAG Wiki 与顾问 API 设计规格

日期：2026-10-01
状态：已批准；首期实现已完成，运行验收待执行

## 目标

在 `D:\Projects\Beanff\backend` 建立独立的 API-first 咖啡知识服务。它把现有冲煮资料整理为可搜索、可追溯的 RAG wiki，并提供能按用户条件建议配方、解释原理和生成冲煮教程的 LLM API。WordPress 前端之后通过 REST API 接入。

## 范围与交付顺序

首期在同一个后端项目中按两个可验收阶段交付：

1. **知识库**：导入与规范化现有资料，建立可重复更新的 Meilisearch 索引，提供配方筛选和知识搜索 API。
2. **冲煮顾问**：用检索结果为模型提供根据，返回带来源引用的建议、解释和步骤教程。

服务首期不包含管理网页、聊天网页、WordPress 插件，也不抓取手册中列举的外部网站或视频。后续扩充采集器可另行立项。

## 架构

- **FastAPI 应用**：HTTP 边界、输入验证、知识 API、检索编排、顾问提示词及响应格式。
- **Meilisearch**：单一搜索索引，负责中文/英文全文搜索、语意向量和混合检索、字段筛选及排序。FastAPI 是唯一客户端；浏览器/WordPress 不接触 Meilisearch 管理凭据。
- **LiteLLM**：统一调用聊天模型，支持本地模型与在线模型提供商。聊天模型与 Meilisearch 的 embedding 模型独立配置。
- **原始资料**：`D:\Projects\Beanff\jsonl\`、xlsx 和 Markdown 文件仍是可审计的输入来源；Meilisearch 是可重建的索引，不作为唯一原始数据存储。
- **Docker Compose**：运行 API 与 Meilisearch；索引资料及 Meilisearch 数据使用持久化卷。开发环境可以把 Ollama 作为外部本地模型端点。

Meilisearch 原生提供全文、向量、混合搜索及中继资料过滤，并列出中文语言设定与 Ollama embedding 配置能力；FastAPI 提供 API 与 OpenAPI schema；LiteLLM 统一多个模型提供商的调用方式。参考：[Meilisearch 搜索能力](https://www.meilisearch.com/products)、[Meilisearch localized attributes](https://www.meilisearch.com/docs/reference/api/settings/get-localizedattributes)、[Meilisearch Ollama embedder](https://python-sdk.meilisearch.com/meilisearch.models.html)、[FastAPI 教程](https://fastapi.tiangolo.com/tutorial/)、[LiteLLM 入门](https://docs.litellm.ai/docs/)。

## 资料输入与索引模型

### 现有资料

- 四个 JSONL 文件共 332 条：112 条配方、51 条原理、116 条风味词、53 个来源目录。
- `coffee_brewing_dataset_v0.1.xlsx` 有 7 个工作表，另含 12 条质检记录、字段字典及数据集说明。
- `数据集说明.md` 与 `采集作战手册.md` 提供数据覆盖、质量、采集和版权边界。

JSONL 是结构化条目的首选输入；工作簿用于导入 JSONL 尚未输出的质检记录和字段字典，并对照字段定义。两份 Markdown 依标题层级切成可引用知识片段。不得因重新索引而改写原始资料。

### Meilisearch 文件类型

每份索引文件都有稳定 `document_id`、`document_type`、`title`、`content`、`language` 和可选的 `source_url`、`confidence`、`contested`、`source_id` 等中继资料。

索引类型至少包含：

- `recipe`：完整参数、步骤、器具、方式、质量与来源字段。
- `principle`：陈述、公式、实践含义、争议说明和原始来源。
- `flavor_term`：中英文词条、层级和定义。
- `source`：来源目录及版权/许可说明。
- `quality_note`：人工复核后的质检记录。
- `field_definition`：字段字典。
- `handbook_section`：Markdown 标题路径、正文和原文档路径。每个文件带 `assistant_eligible`；冲煮配方、科学原理、风味和相关矛盾段可作问答证据，采集、版权与字段说明仅供 wiki 搜索。

配方、原理、风味词、质检和字段定义使用来源中的稳定 ID。无原始 ID 的记录以类型前缀加规范化字段生成确定性 ID。重复导入必须更新相同文件，不增加副本。

`source` 与采集手册中的资料源清单可用一般知识搜索找到，但顾问的配方/原理检索默认排除它们，避免把“资料采集来源”当作冲煮事实。所有资料保留来源和许可提示；未经授权不复制新增来源中的长篇原文。

### 搜索设定

- 搜索文件配置英、中字段的语言设定；允许按 `document_type`、`method_family`、器具、可信度和争议状态过滤。顾问只检索 `assistant_eligible=true` 的冲煮证据。
- 配方 API 用结构化筛选与关键词优先排序；问答使用可调语意比例的混合检索。
- Embedding 由 Meilisearch 配置的 provider 生成。可选 Ollama 本地端点或在线 provider/自订 REST embedding endpoint；需支持中英混合语意的模型。
- 更换 embedding provider、模型或维度时，明确执行 embedding 更新/全量重建，并保留 Meilisearch 的持久化数据备份。

## HTTP API

路由统一使用 `/api/v1` 前缀；请求/响应使用 JSON，错误遵循一致结构 `{ "error": { "code": "...", "message": "..." } }`。

### `GET /api/v1/recipes`

查询参数：`method_family`、`method`、`brewer_device`、`confidence`、`limit`、`offset`、`q`。返回配方参数、来源、可信度及匹配摘要。缺失字段保持 `null`，不得由索引层补猜。

### `GET /api/v1/recipes/{recipe_id}`

依稳定 ID 取单条配方；不存在返回 404。

### `GET /api/v1/knowledge/search`

查询参数：`q` 必填；可选 `document_type`、`method_family`、`confidence`、`contested`、`limit`。回传文件 ID、类型、标题、摘要、检索分数、可信度、争议标记和来源 URL。

### `POST /api/v1/assistant/chat`

请求体含 `question`、可选 `locale`、可选 `brew_context`，字段可有冲煮方式、器具、粉量、用水量/粉水比、豆子/烘焙度、预期风味以及目前结果。首版不保存用户对话；客户端可在请求中提供最近对话上下文，但后端只针对当前请求检索并生成回答。

响应包含 `answer`、`citations[]` 及可选的 `follow_up_question`。每个引用含 `document_id`、`document_type`、`title`、`source_url`、`confidence` 和 `contested`。引用只能来自本次召回文件。

### `GET /health`

回报 API、Meilisearch 连接、索引状态和模型设定是否完整；不回传 API key 或其他秘密。模型提供商的深度健康检查可选，以免 health 请求产生模型费用。

### 索引命令

提供命令列导入/重建流程，不开放匿名 HTTP 重建端点。命令需打印导入/更新数量、跳过数量和失败档案；失败时以非零状态结束。

## 顾问行为

- 以用户所用语言回答；根据用户给的器具、粉量、目标和品尝结果给可执行步骤。
- 优先给出处可信且参数完整的配方；说明建议属于可调整的起点，不将单一配方表述为唯一正确值。
- 对 `low` 可信度资料和 `contested=true` 原理清楚加注，不将争议结论当定论。
- 引用实际召回条目；资料不足时明确说明，并给出需要补充的关键条件，不能伪造数字、来源或引文。
- 教程建议一次优先调整一个变量，并将“观察到的结果”与“可能解释/下一次调整”区分开。

## 设定与秘密

`.env.example` 只放变量名称和无效示例值；真正秘密放在未提交的 `.env` 或部署平台 secret store。

至少提供：

- API：`APP_ENV`、`API_BASE_PATH`、`CORS_ALLOWED_ORIGINS`。
- Meilisearch：`MEILI_URL`、`MEILI_MASTER_KEY`、`MEILI_INDEX_UID`。
- Chat LLM：provider/model、API base、API key、温度、超时及重试上限。
- Embedding：provider/source、model、URL、API key、维度、语意检索比例。
- 输入路径、Meilisearch volume 与索引版本资讯。

禁止把密钥发给浏览器、写进版本库或放入日志。生产环境的 WordPress 接入需以 allowlist 限制 CORS；管理操作通过服务器端凭据执行。部署在公网前需配置 HTTPS、请求节流与适当的 API 访问控制。

## 错误处理

- Meilisearch 不可用：搜索/顾问请求回传 503 与可辨识错误码；不要悄悄退化成空引用回答。
- Chat provider 超时、额度或鉴权错误：回传适当的 502/503/504 错误码，不泄露上游秘密或完整堆栈。
- Embedding 未设定或索引不一致：启动检查与索引命令给出 provider/model/维度的修正指引。
- 用户条件不足：用安全的通用起点回答或问一个最关键的补充问题；不得冒称个性化结论。
- 所有错误日志需关联 request ID，避免记录用户秘密和不必要的个人资料。

## 验收标准

1. 从给定资料初始化索引，主要记录数符合 332 条 JSONL 记录并额外包含质检、字段字典和 Markdown 分段；报告任何重复或坏资料。
2. 连续执行两次相同导入后，各稳定 ID 只存在一份，文档数不增长。
3. Recipe endpoint 可用方式、器具和可信度筛选，并可读取确定的配方 ID。
4. 中英文关键词查询能找到 exact ID/器具；语意查询可命中同概念资料；来源目录、版权说明和质检/字段词典不会出现在顾问默认证据集合；不具备冲煮依据的采集手册段落也不会进入顾问证据。
5. 顾问响应的每个 citation ID 都属于召回文件，并保留 URL、可信度和争议标记。
6. 缺少检索证据时回答承认不足；将某原则标为争议时回答中会显式标示争议。
7. 可以仅修改环境设定切换 Ollama/local 与在线 chat provider；embedding provider 独立设定。不得将模型密钥写入索引或响应。
8. Docker Compose 启动 API 和 Meilisearch 后，重启服务仍保有索引；`/health` 能指出 API/搜索索引可用状态。

以上为运行验收标准。本次已完成首期实现与人工代码检查；自动化测试、服务启动和 API 运行验收尚未执行。不要求上线 WordPress。

## 未纳入本期

- WordPress 插件或前端 UI。
- 自动网页/YouTube/PDF 采集器、训练或微调模型。
- 多用户帐号、聊天记录保存、个性化记忆。
- 完整后台 CMS、人工编辑知识条目及复杂权限系统。
- 量产级监控/分析、费用计量、跨节点 Meilisearch 集群。

## 主要风险与处理

- 中英跨语言检索取决于 embedding 的语言能力；在验收集用中文问题检索英文配方，并允许更换模型后重建索引。
- 某些配方字段为空或质检告警经人工判定为合理例外；必须保留原字段、可信度和质检说明，不以范围规则删除异常值。
- 公开来源授权各异；保留原始来源 URL、许可说明与可信度，不把手册里受版权保护书籍的清单视为可导入全文。
- Meilisearch 是独立服务；Compose volume 需持久化并纳入备份。原始资料仍作为可重建索引的真源。

