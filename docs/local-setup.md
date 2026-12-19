# Campus RAG 本地运行说明

[返回项目首页](../README.md)

本机开发默认用后端 `8002`，Docker 演示默认用宿主机 `8003`。旧共享 API 和旧共享页面已删除，当前页面使用私有知识库接口。

## 本地开发（Windows PowerShell）

下面以 Windows PowerShell 为例。在项目根目录执行，确保终端里的 `python` 是 Python 3.12。虚拟环境和安装缓存都放在项目里。

```powershell
New-Item -ItemType Directory -Force outputs\test-tmp, outputs\pip-cache, outputs\npm-cache | Out-Null
$env:TEMP = (Resolve-Path outputs\test-tmp).Path
$env:TMP = $env:TEMP
$env:PIP_CACHE_DIR = (Resolve-Path outputs\pip-cache).Path
$env:npm_config_cache = (Resolve-Path outputs\npm-cache).Path
$env:HF_HOME = Join-Path (Get-Location).Path "outputs\huggingface"

# 已有可用 Python 环境时，不需要重新安装。
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

仅首次且尚无 `.env` 时复制 `.env.example`，不要覆盖现有配置。设置 MySQL、聊天服务和随机 JWT 密钥（至少 32 字节），不要提交真实密钥。

MySQL 数据库必须是独立的 `rag_platform`，连接账号需有该库的建表/读写权限；不要指向另一个任务管理项目的数据库。

迁移之前备份数据库，再检查和升级：

```powershell
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8002
```

如果依赖已装在现有 Python 环境里，可以用该环境的 `python` 执行。修改后端代码后，重启这个项目的 Uvicorn 进程。

另一个终端启动前端（环境变量仅对设置它的终端及子进程有效）：

```powershell
cd .\frontend
$env:npm_config_cache = Join-Path (Split-Path (Get-Location).Path) "outputs\npm-cache"
npm ci
npm run dev
```

页面使用 Vite 实际打印的地址（通常 localhost:5173），接口文档：<http://127.0.0.1:8002/docs>。
通过 Swagger 注册自己的演示账号，登录响应不代表 Swagger 已授权；Authorize 只填写令牌，不加额外引号或重复 Bearer。

## Docker 本地演示

Dockerfile 会构建 React 并由 FastAPI 同源提供页面；无需再开 Vite，不经过会缓冲流式输出的反向代理。
Compose 连接已有宿主机 MySQL，不新建或覆盖你的业务数据库。

1. 在 Docker Desktop 里确认磁盘镜像的位置，并检查对应磁盘的剩余空间。首次构建会下载镜像和依赖。
2. 停止所有共用当前 `data/` 向量目录的本机/旧 Docker 服务，避免同时写 Chroma。备份 MySQL 和 `data/`。
3. 检查 .env。容器连接宿主机用 `host.docker.internal`；Linux 或远程 MySQL 可设置 `DOCKER_MYSQL_HOST`。MySQL 用户的 host 授权和防火墙必须允许该连接。
4. 在项目根目录手动执行：

```powershell
docker compose config --quiet
docker compose build
docker compose run --rm backend python -m alembic upgrade head
docker compose up -d
docker compose logs --tail 100 backend
```

页面和文档分别是 <http://127.0.0.1:8003> 和 <http://127.0.0.1:8003/docs>。
端口仅绑定回环，避免替换旧 8001 / 本机 8002 服务；`APP_PORT` 可覆盖宿主机端口。
`data/`、模型缓存和容器临时目录映射到项目目录。Docker 镜像和构建缓存存放在 Docker Desktop 配置的数据盘上。
健康检查只验证 HTTP 进程，不能证明数据库、模型或索引可用。不执行自动迁移，避免启动时意外修改业务库。
`docker compose down` 停止本项目容器，不要随意删除数据目录。此配置用于本地演示，不是公网生产部署模板。

## 索引维护：必须停服，默认预览

每次重建使用新集合。失败的构建、旧版本集合和失效指向可能留下未引用集合；这是保留旧索引而不冒险在线删除的代价。

先停止所有使用该向量目录的 API、建索引任务和容器，再备份 MySQL 与向量目录，然后运行：

```powershell
.\.venv\Scripts\python.exe -m app.index_cleanup
# 核对候选后才执行实际删除，不能在后台仍有构建任务时运行。
.\.venv\Scripts\python.exe -m app.index_cleanup --apply --confirm-stopped
```

工具只处理严格匹配 `kb_<正整数>_<32位UUID>` 且数据库未引用的集合；保留当前有效集合、旧共享 intern_rag 和未知集合。
预览也应在停服状态做。标志只是操作人员的确认，不是程序能自动证明所有其他进程都停止。
删除不可从页面撤销，恢复要依赖备份。Chroma 的底层文件未必立即缩小；不要手工删数据库/向量碎片文件。
