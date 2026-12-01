# 农田数据 MCP

连接农业四情测报平台的区域、设备和传感器数据。使用平台独立 API 域名 `https://api.farm.0531yun.cn`，按接口说明第 2.1、2.5、2.6、2.8、3.9、4.4 节请求数据。远程接入支持 Streamable HTTP 和 Bearer Token。

当前部署在 Render Free。WorkBuddy 的 MCP 地址为 `https://tiana49-farm-mcp.onrender.com/mcp`。连接时使用管理员分配的访问 Token。免费实例空闲 15 分钟后会休眠，首次连接可能需要约一分钟，超时后可重试。

| 工具 | 用途 |
| --- | --- |
| `list_farm_groups` | 查询有权限访问的区域，可按名称过滤 |
| `list_farm_devices` | 查询设备名称、地址和类型，可按区域和类型过滤 |
| `get_latest_readings` | 查询单台气象或墒情设备的实时缓存、节点名称、测量单位和值 |
| `get_sensor_history` | 分页查询气象或墒情设备的记录，可按时间区间及单个节点过滤 |

历史查询接受 ISO 8601 时间。省略时区时按北京时间处理。通过 `next_page` 继续翻页，值为 `null` 表示已到最后一页。`recordTime` 是上游返回的毫秒时间戳，`tem` 和 `hum` 是两个模拟量通道，实际指标和单位对应节点配置。

## 本地试用

需要 Python 3.10 或更新版本。在本目录创建虚拟环境并安装依赖。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

在 Agent 的本地 MCP 配置中，使用 `stdio`，把 `command` 指向 `.venv/bin/python` 的绝对路径，`args` 填入 `server.py` 的绝对路径。在客户端的连接配置中设置 `FARM_API_USERNAME`、`FARM_API_PASSWORD`。

## 从 GitHub 部署到 Render

1. 将本目录的代码推到 GitHub。若本目录在仓库子目录中，在 Render 将 **Root Directory** 填为 `farm-mcp`。
2. 在 Render 创建 **Web Service**，连接上述仓库并选择 Python 运行环境。构建命令用 `pip install -r requirements.txt`，启动命令用 `python server.py`。
3. 在 Render 的环境变量设置中填入下表。`FARM_MCP_PUBLIC_HOST` 需要使用对应 Web Service 的实际域名，可在创建服务后补齐。

| 环境变量 | 值 |
| --- | --- |
| `FARM_API_USERNAME` | 农田平台账号 |
| `FARM_API_PASSWORD` | 农田平台密码 |
| `FARM_MCP_TRANSPORT` | `streamable-http` |
| `FARM_MCP_PUBLIC_HOST` | Render 服务的实际域名，仅填域名 |
| `FARM_MCP_TOKENS` | 试用者各自的随机 Token，用英文逗号分隔 |

为每位试用者生成一个 Token，命令为 `python -c 'import secrets; print(secrets.token_urlsafe(32))'`。移除某人的 Token 并重启服务即可撤销连接权限。这一版使用同一个上游账号，所有 MCP Token 都对应这个上游账号的数据范围。若不同用户需要不同地块权限，可分别部署并为每个实例配置不同权限的农田平台账号。

## 在 WorkBuddy 中接入

打开「专家·技能·连接器 → 连接器 → 自定义连接器」，在 MCP 配置的 `mcpServers` 中添加下面的条目，把 `<个人 MCP Token>` 换成分配给你的访问 Token，然后启用连接器。部署管理员可在 Render 服务的 **Environment** 中管理 `FARM_MCP_TOKENS`。

```json
{
  "mcpServers": {
    "farm-data": {
      "type": "streamableHttp",
      "url": "https://tiana49-farm-mcp.onrender.com/mcp",
      "headers": {
        "Authorization": "Bearer <个人 MCP Token>"
      }
    }
  }
}
```

可在对话中试用「列出我能访问的区域和设备」，再问「查询墒情设备最近 24 小时的历史数据，按节点列出记录数和单位」。用其他 Agent 时，填写同一个 HTTPS MCP 地址和 Bearer Token。请通过个人配置或密钥设置填写实际凭据。

[WorkBuddy 自定义连接器](https://www.workbuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Connector) · [Render Web Service](https://render.com/docs/web-services)
