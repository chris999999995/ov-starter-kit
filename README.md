![OpenViking Starter Kit](docs/cover.svg)

自托管 OpenViking 的部署指南、架构蓝图与治理工具集。让不同 AI 助手围绕同一份记忆内核、规则正本与受限网关协同工作。

[本机部署](docs/01-部署.md)　 ·　 [接入助手](docs/02-接入你的Agent.md)　 ·　 [架构说明](docs/05-架构说明.md)　 ·　 [可选网关](gateway/README.md)

![System Architecture](docs/architecture.svg)

## 非技术用户

如果你的助手已接入 OpenViking，可以用两个助手试一次交接。

> 请记住，样书封面选用墨绿。

换一个已接入的助手，问「样书封面选了什么颜色？请给出记录来源」。核对原文后，删除这条示例记录。首次搭建请参考下方部署步骤。

## 技术用户

```bash
git clone https://github.com/chris999999995/ov-starter-kit.git
cd ov-starter-kit
```

按[部署指南](docs/01-部署.md)安装服务、填写[配置模板](templates/ov.conf.example)并创建用户。模板默认监听本机，记忆提炼使用外部模型，启用前请确认数据范围和费用。

在 Bash 中输入用户密钥，检查服务、检索、写入回读和临时记录清理。

```bash
read -rs -p "User key: " OV_KEY
OV_KEY="$OV_KEY" bash scripts/verify.sh
unset OV_KEY
```

### 进阶使用

- [架构说明](docs/05-架构说明.md) · 单主库隔离、混合检索与[离线架构蓝图](docs/architecture-overview.html)
- [组织记忆](docs/03-沉淀规矩.md) · `status=current` 现行卡与近 7 日事件分层
- [验证检索](docs/04-治理经验.md) · 慢网等待、召回考卷与隔离恢复演练
- [跨设备访问](tools/README.md) · 配置压缩代理、本地缓存与离线读取

---

[版本记录](CHANGELOG.md)　 ·　 [参与改进](CONTRIBUTING.md)　 ·　 [MIT](LICENSE)
