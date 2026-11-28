"""设备数采：MQTT 订阅（paho-mqtt）与 OPC UA 轮询（asyncua 可选安装）。

生产现场通常由网关把设备数据转成 MQTT JSON，例如：
{"workcenter": "CNC-M03", "state": "running", "cycle_seconds": 78, "count": 1, "ts": "2026-11-28T10:00:00"}
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

from execution.services import ingest_telemetry

log = logging.getLogger("aps.integration.mqtt")


def handle_message(payload: str | bytes | dict) -> dict:
    """把一条消息落到 Telemetry，返回处理结果；解析失败只记日志不抛异常。"""
    if isinstance(payload, (str, bytes)):
        try:
            payload = json.loads(payload)
        except Exception:
            return {"ok": False, "reason": "非 JSON 消息"}
    if not isinstance(payload, dict):
        return {"ok": False, "reason": "消息格式不支持"}
    row = ingest_telemetry(payload, source="mqtt")
    if not row:
        return {"ok": False, "reason": "缺少 workcenter 或设备不存在"}
    return {"ok": True, "workcenter": row.workcenter.code, "state": row.state,
            "ts": row.ts.isoformat(timespec="seconds")}


def listen(host: str = "127.0.0.1", port: int = 1883, topic: str = "aps/machine/#",
           username: str = "", password: str = "", max_messages: int | None = None) -> int:
    """阻塞式订阅；由 management command 调用，也可被 systemd/supervisor 托管。"""
    import paho.mqtt.client as mqtt

    count = 0

    def on_connect(client, userdata, flags, reason_code, properties=None):
        client.subscribe(topic, qos=1)
        log.info("MQTT connected %s:%s topic=%s rc=%s", host, port, topic, reason_code)

    def on_message(client, userdata, msg):
        nonlocal count
        result = handle_message(msg.payload)
        count += 1
        if not result.get("ok"):
            log.warning("MQTT 消息被忽略: %s payload=%s", result.get("reason"), msg.payload[:100])
        if max_messages and count >= max_messages:
            client.disconnect()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if username:
        client.username_pw_set(username, password)
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(host, port, keepalive=30)
    client.loop_start()
    return count


def poll_opcua(endpoint: str, nodes: dict[str, str], once: bool = True) -> list[dict]:
    """按节点映射读取设备状态；需要 pip install asyncua。nodes={"CNC-M03": "ns=2;s=Machine.State"}"""
    try:
        import asyncio

        from asyncua import Client
    except Exception as exc:  # 可选依赖
        raise RuntimeError("未安装 asyncua：pip install asyncua") from exc

    async def _read():
        out = []
        async with Client(url=endpoint) as client:
            for code, node_id in nodes.items():
                node = client.get_node(node_id)
                value = await node.read_value()
                out.append({"workcenter": code, "state": "running" if value in (1, "1", True, "RUN") else "idle",
                            "ts": datetime.now().isoformat(timespec="seconds"), "raw": {"node": node_id, "value": value}})
        return out

    rows = asyncio.run(_read())
    for row in rows:
        ingest_telemetry(row, source="opcua")
    return rows
