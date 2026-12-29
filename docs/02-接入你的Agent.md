# 接入助手

使用日常用户的凭据。将示例中的占位符替换为本地配置，避免提交已填入凭据的文件。

### Claude App / Antigravity / 通用客户端

参考 [templates/claude-mcp.json](../templates/claude-mcp.json)：

```json
{
  "mcpServers": {
    "openviking": {
      "url": "http://127.0.0.1:1933/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_USER_KEY>"
      }
    }
  }
}
```

### Codex CLI / ChatGPT App（Codex 模式）

参考 [templates/codex-mcp.toml](../templates/codex-mcp.toml)，写入 `~/.codex/config.toml`：

```toml
[mcp_servers.openviking]
url = "http://127.0.0.1:1933/mcp"
http_headers = { "Authorization" = "Bearer <YOUR_USER_KEY>", "X-OpenViking-Actor-Peer" = "codex" }
enabled = true
startup_timeout_sec = 90
tool_timeout_sec = 120
```

## 跨设备使用

在受信任的私网中配置[本机入口](../tools/README.md)。本机服务和代理若在同一台机器，请分别指定监听端口。连接超时时，先验证网络可达性和服务地址，再调整客户端等待时间。

云端助手可通过[受限网关](../gateway/README.md)访问明确允许的资料。上线前用测试账户分别验证允许和拒绝的路径。

## 验证

让助手读取一条已知的示例记录，检查来源和更新时间。需要统一多个客户端的行为时，可从[指令模板](../templates/agent-instructions.md)开始。
