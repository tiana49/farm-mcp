import asyncio
import logging
import os
import re
import secrets
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import httpx
import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.datastructures import Headers
from starlette.responses import JSONResponse


API_BASE = "https://api.farm.0531yun.cn/api/v2.0/"
EXPIRED_CODES = {1004, 2000, 4000}
CHINA_TZ = ZoneInfo("Asia/Shanghai")
DeviceAddress = Annotated[str, Field(pattern=r"^[^,\s]+$")]
SensorType = Literal["met", "soil"]
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=True)


class FarmAPI:
    def __init__(self, client: httpx.AsyncClient, username: str, password: str):
        self.client = client
        self.username = username
        self.password = password
        self.token: str | None = None
        self.login_lock = asyncio.Lock()

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            response = await self.client.request(method, path, **kwargs)
            response.raise_for_status()
            result = response.json()
        except httpx.HTTPStatusError as error:
            raise ToolError(f"农田 API 返回 HTTP {error.response.status_code}") from None
        except httpx.RequestError:
            raise ToolError("连接农田 API 失败，请稍后重试") from None
        except ValueError:
            raise ToolError("农田 API 返回了非 JSON 响应") from None
        if not isinstance(result, dict) or not isinstance(result.get("code"), int):
            raise ToolError("农田 API 返回格式与接口约定不符")
        return result

    async def _login(self, rejected_token: str | None = None) -> str:
        async with self.login_lock:
            if self.token and self.token != rejected_token:
                return self.token
            self.token = None
            result = await self._request(
                "POST", "entrance/user/userLogin",
                json={"loginName": self.username, "loginPwd": self.password},
            )
            if result["code"] != 1000:
                raise ToolError(f"农田平台登录失败，接口代码 {result['code']}")
            data = result.get("data")
            token = data.get("token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token:
                raise ToolError("农田平台登录响应缺少 Token")
            self.token = token
            return token

    async def get(self, path: str, params: dict | None = None):
        token = await self._login()
        result = await self._request("GET", path, params=params, headers={"token": token})
        if result["code"] in EXPIRED_CODES:
            token = await self._login(rejected_token=token)
            result = await self._request("GET", path, params=params, headers={"token": token})
        if result["code"] != 1000:
            raise ToolError(f"农田数据查询失败，接口代码 {result['code']}")
        return result.get("data")


def select_fields(record: dict, fields: tuple[str, ...]) -> dict:
    return {field: record[field] for field in fields if field in record}


def records(value) -> list[dict]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ToolError("农田 API 返回的记录列表格式不正确")
    return value


def unix_milliseconds(value: datetime) -> int:
    if value.utcoffset() is None:
        value = value.replace(tzinfo=CHINA_TZ)
    return int(value.timestamp() * 1000)


def build_server(api: FarmAPI) -> MCPServer:
    @asynccontextmanager
    async def lifespan(_server):
        async with api.client:
            yield

    mcp = MCPServer("农田数据", lifespan=lifespan)

    @mcp.tool(annotations=READ_ONLY)
    async def list_farm_groups(group_name: str | None = None) -> dict[str, list[dict[str, Any]]]:
        """列出账号可访问的区域。可按名称查询，并取得查询设备时所需的 groupId。"""
        params = {"groupName": group_name} if group_name else None
        data = await api.get("entrance/group/getsysUserGroup", params)
        return {"groups": [select_fields(row, ("groupId", "groupName")) for row in records(data)]}

    @mcp.tool(annotations=READ_ONLY)
    async def list_farm_devices(
        group_id: str | None = None, device_type: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """列出设备名称、设备地址和类型，可按区域 ID 或类型过滤。met 为气象，soil 为墒情。"""
        params = {"groupId": group_id} if group_id else None
        data = await api.get("entrance/device/getsysUserDevice", params)
        fields = ("deviceAddr", "deviceName", "deviceType", "groupId")
        return {"devices": [
            select_fields(row, fields) for row in records(data)
            if device_type is None or row.get("deviceType") == device_type
        ]}

    @mcp.tool(annotations=READ_ONLY)
    async def get_latest_readings(device_addr: DeviceAddress) -> dict[str, list[dict[str, Any]]]:
        """读取一台气象或墒情设备的实时缓存，以及各节点通道的名称、单位和值。空列表表示无实时缓存。"""
        data = await api.get("entrance/device/getRealTimeData", {"deviceAddrs": device_addr})
        devices = []
        for row in records([] if data is None else data):
            if row.get("deviceType") not in ("met", "soil"):
                raise ToolError("实时读数工具支持气象设备和墒情设备")
            device = select_fields(row, ("deviceAddr", "deviceType", "deviceName", "status"))
            node_fields = (
                "nodeId", "nodeName", "nodeType", "nodeEnable", "temName", "temUnit",
                "temValue", "temValueStr", "temAlarmStatus", "humName", "humUnit",
                "humValue", "humValueStr", "humAlarmStatus",
            )
            device["nodes"] = [select_fields(node, node_fields) for node in records(row.get("data"))]
            devices.append(device)
        return {"devices": devices}

    @mcp.tool(annotations=READ_ONLY)
    async def get_sensor_history(
        device_addr: DeviceAddress,
        device_type: SensorType,
        start_time: datetime,
        end_time: datetime,
        node_id: Annotated[int, Field(ge=0)] | None = None,
        page: Annotated[int, Field(ge=1)] = 1,
        page_size: Annotated[int, Field(ge=1, le=1000)] = 50,
    ) -> dict[str, Any]:
        """按时间查询一页气象(met)或墒情(soil)历史数据。时间使用 ISO 8601，未写时区时按北京时间处理。
        使用 next_page 继续翻页。tem 与 hum 是两个模拟量通道，名称和单位以对应节点配置为准。
        """
        start = unix_milliseconds(start_time)
        end = unix_milliseconds(end_time)
        if start > end:
            raise ToolError("开始时间须早于或等于结束时间")
        params = {
            "beginTime": str(start), "endTime": str(end), "deviceAddr": device_addr,
            "pages": page, "limit": page_size,
        }
        if node_id is not None:
            params["nodeId"] = str(node_id)
        result = await api.get(f"{device_type}/history/getHistoryDataList", params)
        if not isinstance(result, dict) or not all(
            isinstance(result.get(key), int) for key in ("pages", "limit", "totalPages", "total")
        ):
            raise ToolError("历史查询返回的分页信息不完整")
        rows = records(result.get("rows"))
        fields = ("historyId", "nodeId", "deviceAddress", "temStr", "humStr", "temValue",
                  "humValue", "alarmStatus", "recordTime")
        return {
            "page": result["pages"],
            "page_size": result["limit"],
            "total_pages": result["totalPages"],
            "total": result["total"],
            "next_page": result["pages"] + 1 if result["pages"] < result["totalPages"] else None,
            "rows": [select_fields(row, fields) for row in rows],
        }

    return mcp


def require_bearer(app, tokens: tuple[str, ...]):
    allowed = tuple(token.encode() for token in tokens)

    async def authenticated(scope, receive, send):
        if scope["type"] == "http":
            scheme, _, credential = Headers(scope=scope).get("authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not any(
                secrets.compare_digest(credential.encode(), token) for token in allowed
            ):
                response = JSONResponse(
                    {"error": "unauthorized"}, status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await app(scope, receive, send)

    return authenticated


def main():
    logging.getLogger("httpx").setLevel(logging.WARNING)
    username = os.getenv("FARM_API_USERNAME")
    password = os.getenv("FARM_API_PASSWORD")
    if not username or not password:
        sys.exit("请设置 FARM_API_USERNAME 与 FARM_API_PASSWORD")

    transport = os.getenv("FARM_MCP_TRANSPORT", "stdio")
    if transport not in ("stdio", "streamable-http"):
        sys.exit("FARM_MCP_TRANSPORT 须为 stdio 或 streamable-http")
    api = FarmAPI(httpx.AsyncClient(base_url=API_BASE, timeout=15), username, password)
    server = build_server(api)
    if transport == "stdio":
        server.run()
        return

    host = os.getenv("FARM_MCP_PUBLIC_HOST", "")
    if not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?", host):
        sys.exit("请把 FARM_MCP_PUBLIC_HOST 设置为对外域名，格式如 example.onrender.com")
    tokens = tuple(token.strip() for token in os.getenv("FARM_MCP_TOKENS", "").split(",") if token.strip())
    if not tokens or any(not re.fullmatch(r"[A-Za-z0-9_-]{32,}", token) for token in tokens):
        sys.exit("请在 FARM_MCP_TOKENS 中配置至少一个长度不小于 32 的随机 Token，使用英文逗号分隔")
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=[host], allowed_origins=[f"https://{host}"],
    )
    app = server.streamable_http_app(json_response=True, stateless_http=True, transport_security=security)
    uvicorn.run(require_bearer(app, tokens), host="0.0.0.0", port=int(os.getenv("PORT", "8000")))


if __name__ == "__main__":
    main()
