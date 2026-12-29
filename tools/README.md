# 跨设备访问与检索

| 组件 | 用途 |
| --- | --- |
| [ov_door.py](ov_door.py) · [ov-door](ov-door) | 为客户端提供本机入口与只读缓存 |
| [ov_near.py](ov_near.py) | 在服务端裁剪摘要、压缩响应 |
| [ov_tag_current.py](ov_tag_current.py) | 标记当前有效的记录 |
| [recall_exam.py](recall_exam.py) | 用自定义问题核对返回结果 |

## 快速使用

### 1. 主机侧：启动压缩代理 `ov_near.py`

```bash
export OV_NEAR_HOST="127.0.0.1"          # 强烈建议改为你的私网/Tailscale IP，不要暴露公网
export OV_NEAR_PORT="1943"
export OV_NEAR_OV="127.0.0.1:1933"
python3 tools/ov_near.py
```

### 2. 笔记本侧：启动本机入口 `ov_door.py` 与开关 `ov-door`

```bash
export OV_DOOR_UPSTREAM="<主机私网IP>:1933"
export OV_DOOR_NEAR="<主机私网IP>:1943"
python3 tools/ov_door.py

# 查看状态
curl -s http://127.0.0.1:1933/door/status

# 使用开关 CLI（可复制到 ~/.local/bin/ov-door）
export OV_DOOR_FAR_URL="http://<主机私网IP>:1933"
python3 tools/ov-door status
```

### 3. 主机侧：现行卡自动打标与召回检查

```bash
# 先试跑（--dry 不写入任何改动）
python3 tools/ov_tag_current.py --dry

# 正式打标
python3 tools/ov_tag_current.py

# 运行召回考试（需先按 templates/recall-exam-template.md 在 OV 建立考卷卡）
python3 tools/recall_exam.py
```
