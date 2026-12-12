# goc-auth-service

GOC 单点登录令牌校验服务：调用方提交 GOC 发放的 SNC 令牌，本服务转发 GOC 验证，成功后仅返回最小身份字段。无状态、不落库、不持久会话。

- 技术栈：Python 3.12 / FastAPI / HTTPX（`requirements.txt` 锁定 `fastapi==0.168.0`、`httpx==0.29.0`、`uvicorn==0.56.0`）
- 代码结构：`app/main.py`（路由、鉴权与错误映射）、`app/config.py`（环境配置解析）、`app/goc.py`（GOC 出站调用）、`tests/test_service.py`（unittest）
- 镜像：`goc-auth-service:1.0.0`，多阶段构建，容器内端口 `8000`；`.dockerignore` 保证镜像仅含依赖与 `app/*.py`（不含 tests/docs，可选 `wheels/` 离线构建），以非 root 用户（uid 10001）运行；镜像内 `app/` 与 `requirements.txt` 置只读（`chmod a-w`）；内置 `HEALTHCHECK` 以 httpx 直连 `127.0.0.1` 探测 `/health/ready`（`trust_env=False`，不受代理环境变量影响）

## 接口

### GET /health/live
存活探针，恒返回 200 `{"status":"ok"}`。

### GET /health/ready
就绪探针，仅校验本服务配置（令牌表合法、`GOC_VERIFY_URL` 合法、超时为正数），不发起对 GOC 的网络调用。配置缺失或非法返回 503 `{"detail":{"code":"SERVICE_NOT_CONFIGURED"}}`。

### POST /v1/auth/verify

请求头：

- `Authorization: Bearer <调用方密钥>`（密钥登记在 `GOC_CLIENT_TOKENS`；只允许一个 Authorization 头）
- `Content-Type: application/json`（允许带 charset）

请求体：JSON 对象仅一个字段，`snc_token` 为非空字符串（UTF-8 ≤ 8192 字节、可打印、不含空白）：

```json
{"snc_token": "<GOC SNC 令牌>"}
```

成功 200，仅返回以下三个字段（`user_id` 为字符串或 `null`，其余为字符串）：

```json
{"user_id": "1000234", "username": "zhangsan", "display_name": "张三"}
```

所有响应（成功与错误，含框架级 404/405）都带响应头 `Cache-Control: no-store` 与 `X-Request-ID`（服务端生成的 32 位十六进制，忽略调用方传入的同名头），日志按该 ID 关联。

对 GOC 的出站请求为 `GET <GOC_VERIFY_URL>?token=<URL编码的snc_token>`，不转发调用方的 Cookie 或其他头部，并附 `Cache-Control: no-cache, no-store` 与 `Pragma: no-cache` 禁止上游缓存。

## 错误约定

统一格式 `{"detail": {"code": "..."}}`。401 与 403 语义不同：401 表示服务自身鉴权失败（调用方密钥问题），403 表示 GOC 判定 SNC 令牌无效（调用方应终止该用户会话）。

| HTTP | code | 场景 |
|---|---|---|
| 400 | INVALID_REQUEST | JSON 非法（含重复键）、字段多于一个、`snc_token` 缺失/非字符串/为空/含空白/超过 8192 字节 |
| 401 | CLIENT_UNAUTHORIZED | Authorization 缺失、重复、非 Bearer 或密钥不匹配 |
| 403 | GOC_TOKEN_INVALID | GOC 判定 SNC 令牌无效（GOC HTTP 401/403，或 `msgCode`/`code` 为 401/403） |
| 413 | REQUEST_TOO_LARGE | 请求体超过 16 KiB（16384 字节） |
| 415 | INVALID_CONTENT_TYPE | Content-Type 非 application/json |
| 500 | INTERNAL_ERROR | 未捕获异常兜底；响应不回显异常细节，日志不落异常文本 |
| 502 | GOC_BAD_RESPONSE | GOC 响应不符合约定（3xx 及其他非 200 状态、非 JSON、缺 `userInfo`/`username`、`username`/`userName` 冲突、`userId` 非法、非 identity 压缩、体超 256 KiB 等） |
| 502 | GOC_UNAVAILABLE | GOC 不可达（连接/DNS 失败）或返回 429/5xx |
| 503 | SERVICE_NOT_CONFIGURED | 必要环境变量缺失或非法（服务不退出，持续 503） |
| 504 | GOC_TIMEOUT | 访问 GOC 超时 |

判定顺序：503 配置 → 401 鉴权 → 415 Content-Type → 413 体积 → 400 JSON/字段 → GOC 结果。超时与故障一律拒绝（fail-closed）：任何异常情形都不放行。

404（未知路径，含已关闭的 `/docs`）与 405（方法不匹配）为框架级响应，响应体为框架默认格式，但同样带 `Cache-Control: no-store` 与服务端重新生成的 `X-Request-ID`。

## 配置

| 环境变量 | 说明 |
|---|---|
| `GOC_CLIENT_TOKENS` | JSON：调用方名 → Bearer 密钥。密钥须相互唯一、全部为可见 ASCII、长度 ≥ 32 字节 |
| `GOC_VERIFY_URL` | GOC 校验接口完整 http/https 地址；不含空白、`?#`、userinfo，主机名合法，不带查询串 |
| `GOC_VERIFY_TIMEOUT` | 访问 GOC 的总时限（秒），默认 5，须为有限正数 |

示例（密钥在部署时运行时生成，**勿把固定密钥写入任何文件**；同一密钥值需另行登记给调用方）：

```bash
KEY="$(openssl rand -hex 32)"   # 亦可用 python -c 'import secrets;print(secrets.token_hex(32))'
export GOC_CLIENT_TOKENS="{\"regulatory-review\":\"$KEY\"}"
export GOC_VERIFY_URL='http://<goc-host>/user/passport/findUserByToken'   # 占位，现场部署时另行替换为真实地址
export GOC_VERIFY_TIMEOUT=5     # 可省略，默认 5
```

## 安全约定

- 不串用 Cookie：仅将 `snc_token` 作为 query 参数发给 GOC，不转发调用方的 Cookie 或其他头部；每次请求新建 HTTPX 客户端（无跨请求 Cookie 罐），GOC 响应的 `Set-Cookie` 一律丢弃。
- 日志不回显：每响应仅一行 `id=<X-Request-ID> status=<HTTP状态> code=<业务码>`；不记录 `Authorization`、`snc_token`、调用方名及 GOC 请求/响应正文；未捕获异常兜底 500 `INTERNAL_ERROR`，异常文本既不回显也不落日志。httpx/httpcore 日志压至 WARNING（上游 URL query 含 token），uvicorn 以 `--no-access-log` 关闭访问日志。
- 无状态：不落库、无会话缓存，重启即恢复初始状态，多副本部署无需共享状态。
- 攻击面最小：不开启 OpenAPI 文档页（无 `/docs`、`/redoc`、`/openapi.json`）；配置错误不使进程退出，统一以 503 拒绝。

## Docker 运行

```bash
# 构建（镜像仅含依赖与 app/*.py）
docker build -t goc-auth-service:1.0.0 .

# 内网离线构建：在有网机器提前准备基础镜像（docker pull python:3.12-slim-bookworm，与目标机同架构，
# 随源码一并拷入现场），并用同镜像容器预下载 wheel
# （wheels/*.whl 已列入 .gitignore，不入库；wheels/ 有 .whl 才离线构建，空目录则在线安装）
docker run --rm -v "$PWD:/src" -w /src python:3.12-slim-bookworm \
  pip download --only-binary=:all: -r requirements.txt -d wheels
docker build -t goc-auth-service:1.0.0 .

# 本机冒烟（容器内 8000；-e 变量名不带等号时继承宿主机已导出的环境变量；仅绑定 127.0.0.1，
# GOC 地址用不可达占位，现场部署时另行替换为真实地址；生产仅内网访问、不映射端口）
export GOC_VERIFY_URL='http://127.0.0.1:9/user/passport/findUserByToken'
docker run --rm -d --name goc-auth-smoke -p 127.0.0.1:8000:8000 \
  -e GOC_CLIENT_TOKENS -e GOC_VERIFY_URL -e GOC_VERIFY_TIMEOUT=5 \
  goc-auth-service:1.0.0
```

快速自检（沿用上文导出的 `$KEY`；假令牌 `smoke-test`，GOC 不可达期望 502，且带 `X-Request-ID`）：

```bash
curl -s http://127.0.0.1:8000/health/live    # 200 {"status":"ok"}
curl -s http://127.0.0.1:8000/health/ready   # 200；配置非法时 503
curl -si -X POST http://127.0.0.1:8000/v1/auth/verify \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"snc_token":"smoke-test"}'
docker rm -f goc-auth-smoke                  # 清理冒烟容器
```

## 测试

```bash
# 宿主机（Python ≥ 3.11，需已安装 requirements.txt）
python -m unittest discover -s tests -v

# 隔离容器（镜像内已装好依赖，断网且文件系统只读，只读挂载 tests，不覆盖镜像内 app，无需联网装包）
docker build -t goc-auth-service:1.0.0 .
docker run --rm --network none --read-only -v "$PWD/tests:/tests:ro" \
  goc-auth-service:1.0.0 python -m unittest discover -s /tests -v
```

（Windows：Git Bash 用 `-v "$(pwd -W)/tests:/tests:ro"`，PowerShell 用 `-v "${PWD}/tests:/tests:ro"`。）

## 当前状态

- 第一阶段（本期）：服务实现与自测完成（`tests/test_service.py` 全部通过）；`GOC_VERIFY_URL` 暂为占位地址，现场部署时另行替换为真实地址。
- 第二阶段：落地独立 GOC Mock 服务用于回归与演示（方案：`docs/superpowers/plans/2026-12-13-mock-goc.md`）。
