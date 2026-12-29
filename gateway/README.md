# OpenViking Cloud Gateway (`ov-cloud-gateway`)

一套运行在自托管主机前的 **受限 OAuth + MCP 云端协同网关**：让跑在厂商云端的 AI Agent（如 Gemini 网页端、Meta Muse 等）安全地按范围读写你的本地 [OpenViking](https://github.com/volcengine/OpenViking) 工作上下文、读取技能与交付文件，通过路径策略限制访问。部署前请独立审查权限、文档内容和网络配置，测试通过无法保证生产环境安全。

> 进阶可选组件：仅当你有云端 Agent（如 Gemini 网页端、Meta Muse 等）需要经公网安全访问本地 OpenViking 时才需要部署。返回总览见 [../README.md](../README.md)。

---

## 为什么不直接把 OpenViking 暴露到公网？

如果你直接把 OpenViking 的 `1933` 端口反代到公网，任何拿到链接或密钥的云端 Agent 都能读到你的个人理财、健康、证件、本地规则和全部私域记忆，而且无法按客户端独立吊销权限。

`ov-cloud-gateway` 在公网与 OpenViking 之间立起一道最小权限闸门：

```mermaid
flowchart LR
    C1["云端 Agent A<br/>(OAuth 7天/365天顺延)"] -->|HTTPS| F["公网单一入口<br/>(Tailscale Funnel / 反代)"]
    C2["云端 Agent B<br/>(独立可吊销 Bearer)"] -->|HTTPS| F
    F --> GW["ov-cloud-gateway<br/>(127.0.0.1:19436)"]
    GW --> Pol["策略拦截层 policy.py<br/>工作区白名单 · 私域/凭据硬拒绝"]
    Pol --> OV[("本机 OpenViking<br/>127.0.0.1:1933")]
    GW --> Art["制品暂存 artifacts.py<br/>受控大小与扩展名校验"]
    GW -.可选.-> FS["办公文档桥接 feishu_bridge.py<br/>仅放行白名单文档工具"]
```

---

## 核心安全特性

1. **公网零裸露原生端口**：OpenViking 与本地代理仅听 `127.0.0.1`；公网只通过单一网关入口接入。
2. **分身份独立授权与瞬时吊销**：
   - 支持标准 OAuth 2.1 动态客户端注册与 5 分钟人工审批登记窗口（`enrol`），支持 7 天 `access_token` + 幂等 365 天顺延 `refresh_token`。
   - 支持独立静态 Bearer Token 身份；任一云端身份退役时一条命令立即吊销全部令牌族。
3. **路径与内容双重白名单（`policy.py`）**：
   - 只放行工作资料、已发布技能、任务卡片与受控交卷目录。
   - 对私域关键词（理财、健康、医疗、证件、密码、密钥、健身等）及路径穿越（`..`、绝对路径、越权账户）强制硬拒绝。
4. **条件写防覆盖（`ov_conditional_write.py`）**：写入前校验基线版本，防止云端与本地并发写脏正本。
5. **受控制品交付（`artifacts.py`）**：云端 Agent 通过 `put_artifact` 交回成品文件，落地前校验文件大小、扩展名与归属任务，不暴露宿主机文件系统。
6. **无宿主机命令执行**：绝不向云端暴露任意 shell 执行或本机浏览器登录态操作。

---

## 模块结构

| 文件 | 作用 |
|---|---|
| `gateway.py` | MCP Streamable HTTP 网关主服务、OAuth 路由、CLI 管理入口（`enrol` / `revoke` / `issue`） |
| `auth_provider.py` | OAuth 2.1 Provider、SQLite 持久化令牌族（Token Family）、防重放与顺延刷新逻辑 |
| `policy.py` | 路径白名单、私域/敏感词阻断、角色权限校验核心策略引擎 |
| `artifacts.py` | 云端交付件受控存储与元数据校验 |
| `ov_conditional_write.py` | 带版本比对的条件写入封装 |
| `publish_cloud_task.py` | 向云端发布单条工作任务卡与材料清单的辅助脚本 |
| `feishu_bridge.py` | 可选的飞书云文档受限桥接层（同样带私域标题拦截） |
| `test_*.py` | 5 组单元测试（权限策略、OAuth 流程、回调校验、工具隔离、端到端流转） |

---

## 快速启动（本地开发 / 自托管主机）

```bash
git clone https://github.com/chris999999995/ov-starter-kit.git
cd ov-starter-kit/gateway

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 1) 跑一遍内置安全策略单元测试
python3 -m unittest discover -p "test_*.py" -v

# 2) 配置环境变量（参考 .env.example）
cp .env.example .env

# 3) 启动网关（仅监听 127.0.0.1:19436，再由 Tailscale Funnel 或 Nginx 暴露 HTTPS）
python3 gateway.py
```

### 常用管理命令

```bash
# 开启 5 分钟 OAuth 登记窗口（新客户端首次连接时手动开启，过期自动关闭）
python3 gateway.py enrol

# 一键吊销指定云端身份的全部授权
python3 gateway.py revoke gemini-web
```

---

## License

MIT License — 详见仓库根目录 [../LICENSE](../LICENSE)。
