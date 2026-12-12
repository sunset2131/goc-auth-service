# goc-auth-service 第一阶段实施计划（2026-12-13）

> 校准说明：T1–T5 已按本文实现完成，`tests/test_service.py` 10 组用例全部通过（宿主机 Python 3.11.9 实测，`asyncio.timeout` 需 ≥ 3.11；镜像基于 Python 3.12）。设计稿已修订为与实现一致，无有意偏离；GOC 侧字段细节以现场联调为准，相关逻辑集中在 `app/goc.py`。

## 一、目标

新建独立无状态 HTTP 服务 `goc-auth-service`：调用方携带登记密钥提交 GOC SNC 令牌，服务转发 GOC 验证，成功仅返回 `user_id`（字符串或 null）、`username`、`display_name`；超时与故障一律拒绝（fail-closed）。

交付物（全部为新建文件，不改动其他文件、不提交；均已交付）：

```
README.md                                  # 精简操作手册（与实现同步校准）
docs/superpowers/plans/2026-12-13-goc-auth-service.md   # 本文件
app/main.py                                # FastAPI 路由、鉴权、错误映射、X-Request-ID
app/config.py                              # 环境变量解析与校验
app/goc.py                                 # HTTPX 调用 GOC 的封装
tests/test_service.py                      # unittest 测试（9 组用例）
requirements.txt                           # fastapi==0.168.0 / httpx==0.29.0 / uvicorn==0.56.0
Dockerfile + .dockerignore                 # 多阶段镜像 goc-auth-service:1.0.0，内容仅依赖与 app/*.py，支持 wheels/ 离线构建
```

## 二、约束（实现落定的契约）

- 技术栈固定：Python 3.12、FastAPI、HTTPX；无状态，不落库、无会话缓存；不开启 OpenAPI 文档页（`openapi_url=None`，无 `/docs`、`/redoc`）。
- 环境变量由 `app/config.py` 的 `configure(env)` 解析，任一不合法返回 `None`（不抛异常、不退出容器），业务端点统一 503 `SERVICE_NOT_CONFIGURED`：
  - `GOC_CLIENT_TOKENS`：JSON 对象，调用方名 → Bearer 密钥；非空、键非空白、值 ≥ 32 字符且全部为可见 ASCII（0x21–0x7E）、值互不重复。
  - `GOC_VERIFY_URL`：完整 http/https 地址；不含空白、`?#`、userinfo；主机名各段标签非空、端口非 0。
  - `GOC_VERIFY_TIMEOUT`：有限正 float，缺省 5。
- 接口：`GET /health/live`、`GET /health/ready`（只检查配置，不访问 GOC）、`POST /v1/auth/verify`。
- `POST /v1/auth/verify`：`Authorization: Bearer <调用方密钥>`（只允许一个该头）+ JSON 对象仅一个字段 `{"snc_token": "..."}`；`snc_token` 为非空字符串、UTF-8 ≤ 8192 字节、可打印且不含空白；成功仅回 `user_id`/`username`/`display_name` 三字段。
- 请求体上限 16 KiB：流式读取累计超过 16384 字节即拒绝（413），判定先于 JSON 解析。
- 对 GOC 出站：每次请求新建 `httpx.AsyncClient`（连接不跨请求复用、无 Cookie 罐），`GET <GOC_VERIFY_URL>?token=<URL编码的snc_token>`，头 `Accept: application/json`、`Accept-Encoding: identity`、`Cache-Control: no-cache, no-store` 与 `Pragma: no-cache`（禁上游缓存）；`follow_redirects=False`、`trust_env=False`；`asyncio.timeout(timeout)` + httpx 超时双重时限；响应体流式读取，超 256 KiB 视为畸形。
- GOC 响应映射（`app/goc.py`）：HTTP 401/403 → 403 `GOC_TOKEN_INVALID`；HTTP 429/5xx → 502 `GOC_UNAVAILABLE`；其余非 200（含 3xx、其他 4xx）或非 identity 压缩 → 502 `GOC_BAD_RESPONSE`。体内 `msgCode`/`code`（须为 int，两者并存须相等）为 401/403 → 403，其他非 200 → 502；`data.userInfo` 中 `username` 兜底 `userName`（两者并存须一致，非空可打印）→ `display_name` 取 `alias` → `nickname` → `username`；`userId`：int（bool 除外）转字符串、非空字符串原样、缺失为 null，其他类型视为畸形。
- 错误统一 `{"detail": {"code": "..."}}`，错误码集合：400 INVALID_REQUEST、401 CLIENT_UNAUTHORIZED、403 GOC_TOKEN_INVALID、413 REQUEST_TOO_LARGE、415 INVALID_CONTENT_TYPE、500 INTERNAL_ERROR（未捕获异常兜底，不回显异常细节）、502 GOC_BAD_RESPONSE / GOC_UNAVAILABLE、503 SERVICE_NOT_CONFIGURED、504 GOC_TIMEOUT。
- 判定顺序：配置（503）→ 调用方鉴权（401，`hmac.compare_digest` 常量时间比对，密钥缺失与错误不区分）→ Content-Type（415，允许 charset）→ 请求体大小（413）→ JSON 与字段（400）→ GOC 调用（超时 504 → 令牌无效 403 → 连接失败/429/5xx 502 GOC_UNAVAILABLE → 畸形 502 GOC_BAD_RESPONSE）。401 表示服务自身鉴权失败，403 表示 GOC 判定令牌无效，语义不混用。
- 所有响应带 `Cache-Control: no-store` 与 `X-Request-ID`（`uuid4().hex`，服务端生成，忽略调用方传入值），框架级 404/405 响应同样如此。
- 安全与日志：不转发调用方 Cookie/头部给 GOC，GOC `Set-Cookie` 丢弃；日志每响应仅一行 `id=<request_id> status=<HTTP> code=<业务码|OK>`，不记密钥、`snc_token`、调用方名、GOC 正文；httpx/httpcore 日志压至 WARNING（上游 URL query 含 token），uvicorn 以 `--no-access-log` 关闭访问日志。

## 三、任务分解（已按实现校准）

### T1 `app/config.py` — 已交付
- `parse_object(raw)`：严格 JSON 对象，`object_pairs_hook` 拒绝重复键。
- `Settings(url, timeout, tokens)`：`tokens` 以 `field(repr=False)` 隐藏，避免意外打印；`accepts(header)` 校验单值 `Bearer <key>`（scheme 大小写不敏感、凭据须 ASCII），对每个登记密钥做 `hmac.compare_digest`，任一命中即通过。
- `configure(env) -> Settings | None`：按第二节规则校验三个变量，任一不合法返回 `None`（不抛异常、不退出进程）。

### T2 `app/goc.py` — 已交付
- 唯一业务异常 `Rejected(status, code)`，与 `app/main.py` 共用。
- `async def verify(settings, token, transport=None) -> dict`：出站形态与映射见第二节；异常归类 `TimeoutError/httpx.TimeoutException` → 504、`httpx.HTTPError/OSError` → 502 GOC_UNAVAILABLE、解析类错误 → 502 GOC_BAD_RESPONSE。
- 成功返回归一化 `{"user_id": str|None, "username": str, "display_name": str}`，不含其他字段（GOC 的 `certification.token`、`groups` 等一律不透传）。

### T3 `app/main.py` — 已交付
- `create_app(env=None, *, transport=None)` 工厂：测试可注入环境与 `httpx.MockTransport`；模块级 `app = create_app()` 使用真实环境。
- HTTP 中间件统一封装响应：随机 request_id、`Cache-Control: no-store`、`X-Request-ID`（框架级 404/405 同样生效，忽略调用方传入值）、单行结构化日志；未捕获异常兜底 500 `INTERNAL_ERROR`，不回显异常文本。
- `/health/live` 恒 200 `{"status":"ok"}`；`/health/ready` 配置合法 200 否则 503；`/v1/auth/verify` 按第二节顺序判定，鉴权要求 `getlist("authorization")` 恰一个头。
- `_token()`：415 → 413 → 400 的输入校验，全部不出站。

### T4 `requirements.txt` + `Dockerfile` + `.dockerignore` — 已交付
- 依赖锁定：`fastapi==0.168.0`、`httpx==0.29.0`、`uvicorn==0.56.0`。
- 多阶段构建：`dependencies` 阶段把依赖装到 `/packages`，运行阶段仅复制 site-packages 与 `app/`；`USER 10001:10001`；运行层 `chmod -R a-w /srv/app /srv/requirements.txt`，应用文件在镜像内只读；`EXPOSE 8000`；`HEALTHCHECK` 用 httpx 直连 `127.0.0.1:8000/health/ready` 探测（`trust_env=False` 绕过代理环境变量；间隔 20s、超时 4s、start-period 5s）；`CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--no-access-log","--no-proxy-headers"]`。
- 离线构建：在有网机器提前拉取基础镜像 `python:3.12-slim-bookworm`（与目标机同架构，随源码一并拷入现场），并用同镜像容器预下载 wheel 到 `wheels/`（`docker run --rm -v "$PWD:/src" -w /src python:3.12-slim-bookworm pip download --only-binary=:all: -r requirements.txt -d wheels`）；`wheels/` 有 .whl 才以 `PIP_NO_INDEX=1` 仅从本地 wheel 安装、构建全程不出网，空目录则在线安装。`wheels/*.whl` 已列入 `.gitignore`，不入库。
- `.dockerignore` 默认全拒、仅放行 `requirements.txt`、`wheels/*.whl` 与 `app/*.py`（排除 `__pycache__`）：镜像不含 tests/docs/README，只含 app。

### T5 `tests/test_service.py`（unittest，10 组用例）— 已交付
FastAPI TestClient + `httpx.MockTransport` 桩 GOC；命令 `python -m unittest discover -s tests -v`。覆盖：
1. `test_readiness_requires_valid_settings`：`/health/live` 恒 200；空令牌表、短密钥、重复值、重复 JSON 键、userinfo/query URL、空标签与空端口主机、nan/0 超时等坏配置下 `/health/ready` 与 verify 均 503 且不出站。
2. `test_only_returns_normalized_identity_and_encodes_query`：恰三字段、数字 `userId` 转字符串、token 以 GET query 发送、出站不带 Authorization。
3. `test_aliases_and_separate_clients`：`userId` 缺失为 null、`userName`/`nickname` 兜底、GOC `Set-Cookie` 不影响结果、第二次请求（不同调用方）不带 Cookie。
4. `test_unauthorized_or_bad_input_never_reaches_goc`：401；token 空/空白/非字符串/含换行/8193 字节 → 400；坏 JSON、重复键、多余字段 → 400；20000 字节 → 413；全部不出站。
5. `test_upstream_failures`：`msgCode=401`、HTTP 401/403 → 403；HTTP 500 → 502 GOC_UNAVAILABLE；体非对象、缺 `data`、空白 `username`、`userId=True`、`msgCode`/`code` 冲突、300 KB 响应体 → 502 GOC_BAD_RESPONSE。
6. `test_client_headers_and_limits`：重复 Authorization 头 → 401；错误 Content-Type → 415；8193 字节（多字节字符）token → 400、8192 字节 → 200；逐请求不同的 X-Request-ID。
7. `test_connect_failure_and_untrusted_payloads`：连接失败与 HTTP 429 → 502 GOC_UNAVAILABLE；`data=null`、`code=200.0`、`msgCode="200"`、`userId=[]`、`username=1`、`username`/`userName` 冲突、`alias=False` → 502 GOC_BAD_RESPONSE。
8. `test_redirect_and_slow_body`：302 不跟随（出站仅一次）→ 502；慢响应在 0.05s 超时 → 504 GOC_TIMEOUT。
9. `test_error_and_log_redaction`：日志不含用户 token、调用方密钥、GOC `certification.token`。
10. `test_framework_errors_are_private`：未知路径（含已关闭的 `/docs`）404 与 GET verify 405 的框架级响应同样带 `Cache-Control: no-store` 与重新生成的 `X-Request-ID`（忽略调用方传入值）；未捕获异常兜底 500 `INTERNAL_ERROR`，异常文本不落日志、不回显。

## 四、测试与验收步骤

```bash
# 1) 宿主机（Python ≥ 3.11，先 pip install -r requirements.txt）
python -m unittest discover -s tests -v

# 2) 隔离容器执行测试：镜像内已装好依赖，断网且文件系统只读，只读挂载 tests（不覆盖镜像内 app），无需联网装包
docker build -t goc-auth-service:1.0.0 .
docker run --rm --network none --read-only -v "$PWD/tests:/tests:ro" \
  goc-auth-service:1.0.0 python -m unittest discover -s /tests -v
#    Git Bash（Windows）用 -v "$(pwd -W)/tests:/tests:ro"；PowerShell 用 -v "${PWD}/tests:/tests:ro"

# 3) 容器冒烟：密钥运行时生成，同一密钥值另行登记给调用方，勿入库；仅绑定 127.0.0.1，GOC 地址用不可达占位，现场部署时另行替换为真实地址
KEY="$(openssl rand -hex 32)"    # 或 python -c 'import secrets;print(secrets.token_hex(32))'
export GOC_CLIENT_TOKENS="{\"regulatory-review\":\"$KEY\"}"
export GOC_VERIFY_URL='http://127.0.0.1:9/user/passport/findUserByToken'
docker run --rm -d --name goc-auth-smoke -p 127.0.0.1:8000:8000 \
  -e GOC_CLIENT_TOKENS -e GOC_VERIFY_URL -e GOC_VERIFY_TIMEOUT=5 \
  goc-auth-service:1.0.0
#    生产部署：仅内网访问，不映射端口（-p 仅用于本机冒烟）

curl -s http://127.0.0.1:8000/health/live          # 期望 200 {"status":"ok"}
curl -s http://127.0.0.1:8000/health/ready         # 期望 200；去掉/改坏 GOC_CLIENT_TOKENS 重建容器应 503
curl -si -X POST http://127.0.0.1:8000/v1/auth/verify \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"snc_token":"smoke-test"}'                   # 假令牌，GOC 不可达期望 502，且带 X-Request-ID
docker rm -f goc-auth-smoke                        # 清理冒烟容器
```

通过标准：T5 全部用例通过；冒烟中健康检查与错误码矩阵符合第二节约束。

## 五、里程碑

- 第一阶段（已完成）：T1–T5 落地，测试全绿，镜像可构建且内容仅 `app/` 与依赖清单；真实 GOC 未接入，`GOC_VERIFY_URL` 用占位地址。
- 现场联调（真实 GOC）：`GOC_VERIFY_URL` 由现场另行替换为真实地址 → 确认端点路径（暂按旧实现 `/user/passport/findUserByToken`）、字段名（`username`/`userName`、`alias`/`nickname`、`userId` 语义）、`msgCode` 成功值与失效语义、失败时 HTTP 状态码行为 → 用真实 SNC 令牌各完成一次成功与一次无效（403）验证 → 契约有出入仅调整 `app/goc.py` 映射并补测试。
- 第二阶段：落地独立 GOC Mock 服务（可常驻、可注入超时/无效/畸形场景），供回归测试与其他调用方联调使用。
