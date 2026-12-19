# Campus RAG：个人知识库问答助手

我做了一个查学习资料的小工具。把 TXT、Markdown 或文字版 PDF 上传到自己的知识库，建好索引后就能直接提问。回答下面会显示引用片段，查 PDF 时也能看到页码，方便回去核对原文。

## 系统架构

![Campus RAG 建索引和问答流程](docs/rag-architecture.png)

- **建索引**：上传文件后，后端把原文存到本地。点「建立索引」后，用 BGE 算出文档片段的向量，再存进 Chroma。
- **问答**：后端先检查知识库权限和文档快照，然后在 LangGraph 图里执行「查询改写 → 检索 → 生成」。检索查 Redis，缓存里没有片段就去 Chroma 搜；找到的原文交给聊天模型。完整回答、引用和会话标识会存到 MySQL。

## 现在能做什么

- 注册、登录和管理自己的知识库。每个知识库有独立的 Chroma 集合。
- 上传、查看和删除文档。单文件上限 10 MiB，上传或删除后要重建索引。
- 普通或流式提问，查看引用，翻阅以前的问答记录。
- 同一会话内支持多轮追问：答案会带入最近几轮问答上下文，也可以点「新对话」重新开始。
- 在日志里查看每次检索用了多久、有没有命中 Redis，以及这次回答用了多少 Token。

## 多轮会话

- 每条问答记录带 `conversation_id`；首轮由后端生成，前端从流式 `metadata` / `done` 事件里拿到后带入下一次提问。
- 每轮从 MySQL 取该会话最近 3 轮问答，先由 LangGraph 的查询改写节点把追问改写成独立检索问题，再检索并生成回答。
- 历史接口支持 `conversation_id` 过滤，历史面板可只看当前会话。
- LangGraph 图挂了 `InMemorySaver` 和按用户、知识库隔离的 `thread_id`，用于保存会话内的图执行状态；多轮上下文每轮都从 MySQL 历史记录重建，所以重启后端后仍能继续追问。

## 本地跑起来

推荐用 Docker Compose。先准备一个名为 `rag_platform` 的 MySQL 数据库，按 `.env.example` 创建自己的 `.env`，填好 MySQL 连接、聊天模型配置和 JWT 密钥。容器默认用 `host.docker.internal` 连接宿主机的 MySQL。

在项目根目录执行：

```powershell
docker compose build
docker compose run --rm backend python -m alembic upgrade head
docker compose up -d --wait
```

打开 [问答页面](http://127.0.0.1:8003)。第一次使用时，在 [接口文档](http://127.0.0.1:8003/docs) 通过 `POST /api/auth/register` 注册账号，再回页面登录、上传文档并建立索引。

Windows 本机开发、Docker 配置和索引清理步骤见 [本地运行说明](docs/local-setup.md)。

## 开发中遇到的问题与解决办法

- **删掉文档后，搜到的内容可能还是旧的。** 上传或删除文档时，我先让当前索引失效。重建时写入一个新的 Chroma 集合，确认文档清单没变才切换过去。重建期间文档又变了，就返回 `409`，提醒重新建索引。见[索引接口](app/knowledge_index.py)。
- **文档删掉后，历史回答还需要能查出处。** 保存问答时，我把当时用到的片段摘要、文档名和位置一起存下来。历史页面从这份快照展示引用。见[历史记录](app/knowledge_history.py)。
- **页面已经收到文字，保存历史时仍可能出错。** 后端先发文字片段，等回答拼好、索引复查通过且历史写入成功后，再发 `done`。中途失败就发 `error`，页面可以提示用户。见[流式问答](app/knowledge_chat.py)。

## BGE 模型复用与检索缓存

- 本地 BGE 模型在第一次检索或建索引时加载。每个后端进程复用一份实例，并发首次加载只初始化一次。重启后首次使用仍需加载模型。
- Docker Compose 自带 Redis，只在容器网络内访问，采用 `32mb` 的 Redis 淘汰阈值和 `allkeys-lru`，关闭持久化。单独启动后端时可设置 `RAG_REDIS_URL` 启用，不设置则直接走 Chroma。
- 缓存键由用户、知识库、索引版本和问题哈希组成。查到的原文片段和来源信息保留 5 分钟。重建索引会换一个键，Redis 连不上时后端会继续查 Chroma。
- 发两次相同的问答，在指标日志里比较 `cache_status` 和 `elapsed_ms`。命中时跳过问题向量化和 Chroma 搜索，模型仍根据检索片段重新生成回答。实测对比时可先预热 BGE，再比较缓存命中和未命中。

在本机用 Docker Compose 启动后，把同一个问题发了两次。日志显示两次都拿到 1 个片段，第一次 `miss` 约 **350 ms**，第二次 `hit` 约 **0.59 ms**。这里测的是获取片段的时间，两次都继续调用了聊天模型。

## 问答指标日志

普通问答和流式问答会把指标写进 `data/rag_metrics.log`，本机运行和 Docker Compose 共用这个位置。文件每行一条 JSON，按 `request_id` 对应同一次请求的两类记录：

- `retrieval` 记录获取片段的耗时 `elapsed_ms`、检索状态和召回片段数。另有 `cache_status`，取值为 `hit`、`miss`、`disabled` 或 `unavailable`。未命中时耗时包含查询向量化和搜索。
- `token_usage` 记录聊天模型报告的输入、输出和总 Token 数。`not_called` 表示该请求没调用聊天模型，记为 `0`。`unavailable` 表示调用后未拿到用量，记为 `null`，例如流中断后未收到用量事件。

该文件不包含问题、回答或文档正文。日志单文件约 1 MiB，最多保留 3 个旧文件，适用于当前单进程运行方式。

## 检索评测与验证

基于 6 份模拟制度文档，构建两批共 24 道检索评测问题，
覆盖制度细节、口语改写及相似制度混淆场景。
使用固定的本地向量模型与 Top-K=4 配置，核验候选片段是否包含预期证据。

### 评测结果

- 基础题集（12 题）：Hit@1 为 100%，Hit@4 为 100%。
- 补充题集（12 题）：Hit@1 为 91.7%，Hit@4 为 100%，MRR@4 为 0.9583。

### 案例分析

补充题集中，一道实习生报销问题的正确证据排在第二位。
随后进行网页单题验证，最终回答正确，且展示的检索片段包含对应原文。

### 评测边界

本次评测仅覆盖小规模、人工构造的模拟制度数据，
不代表真实业务或大规模知识库上的整体效果。
检索命中不等于最终回答正确；网页验证仅覆盖上述单题。

运行步骤、指标定义及耗时口径见 [评测说明](evals/README.md)。

## 技术与目录

Python 3.12、FastAPI、SQLAlchemy / Alembic、MySQL、Redis、LangChain、LangGraph、Chroma、React、Vite、Docker Compose。
聊天模型通过 OpenAI 兼容接口调用。本地 BGE 用 CPU 运行，首次使用需要准备模型文件。

- `app/auth.py`、`app/security.py`：账号、密码哈希和 JWT。
- `app/knowledge_bases.py`、`app/documents.py`：归属检查和文档管理。
- `app/kb_index.py`、`app/knowledge_index.py`：构建和切换私有索引。
- `app/knowledge_chat.py`、`app/knowledge_history.py`：问答接口、流式事件和历史。
- `app/knowledge_graph.py`：LangGraph 图（查询改写、检索、生成、流式生成）。
- `frontend/src/AccountApp.jsx`：当前页面入口；`DocumentPanel.jsx` 和 `HistoryPanel.jsx`：问答及历史。
- `migrations/`：MySQL 版本迁移，禁止用 create_all 代替业务迁移。
- `data/documents/`、`data/vector_store/`：上传文件和向量。
- `outputs/`：本地生成物、临时文件、可控缓存；不提交到 Git。
- `tests/`：内存数据库/模拟模型测试；`verify_mysql.py` 仅允许在 CI 临时数据库运行。

## 自动检查

```powershell
# 项目根目录；使用隔离数据库和模拟模型，不调用真实聊天服务。
python tests/run_unit.py

cd frontend
npm run lint
npm test
npm run build
```

`npm run lint` 检查当前活跃入口及组件，不包含保留的旧共享 App.jsx；前端单元测试检查请求封装，不等于完整浏览器 E2E。
`test_upload.py` / `test_pdf_upload.py` 是旧 8001 服务的历史集成测试，不属于当前离线测试入口。

GitHub Actions 会运行后端隔离测试、前端检查和构建，并在临时 MySQL 容器里验证迁移和外键。

## 验收与限制

详见 [验收清单](docs/acceptance.md)。主要边界：

- 不支持扫描图片 PDF / OCR；不支持自动网页检索。
- 知识库和文档的后端列表接口支持分页；前端目前仅展示第 1 页、最多 20 条，尚未提供翻页操作。
- 问答历史支持分页。文档列表与问答历史支持展开 / 收起。
- 多轮会话目前只把最近 3 轮问答用于查询改写；更早的上下文不参与当前回答。检查点为进程内存储，多 worker 部署时需要换成持久化检查点。
- 普通/流式回答保存成功不保证客户端一定收到最终响应。网络中断后先检查历史，不自动重试，避免重复调用/保存。
- 本地取消请求不保证上游模型立即停止计费；流式部分文字可能已经到达客户端。
- 文档变化会使索引失效；不保证多进程高并发构建与回答的完备一致性。单实例演示，不设置多 worker。
- sessionStorage 中的令牌可被同源脚本读取；无 refresh token、服务端即时撤销、登录限流或公网 TLS 配置。令牌约 30 分钟有效，退出页面不等于撤销已泄露的 JWT。
- 向量检索不保证回答真实、完整；应核对原文和引用。恶意文档可能包含提示注入，不能把模型输出用于高风险自动决策。
- 直接依赖已固定到当前环境版本，但不等于所有传递依赖均已锁定。
