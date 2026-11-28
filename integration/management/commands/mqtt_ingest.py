"""MQTT 数采接入：python manage.py mqtt_ingest --host 192.168.1.10 --topic aps/machine/#"""

from __future__ import annotations

import logging

from django.core.management.base import BaseCommand

from integration import mqtt

log = logging.getLogger("aps.integration.mqtt")


class Command(BaseCommand):
    help = "订阅车间 MQTT 主题并把设备状态/节写入库"

    def add_arguments(self, parser):
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=1883)
        parser.add_argument("--topic", default="aps/machine/#")
        parser.add_argument("--username", default="")
        parser.add_argument("--password", default="")
        parser.add_argument("--max-messages", type=int, default=0, help="0 表示常驻")

    def handle(self, *args, **options):
        import paho.mqtt.client as mqtt_client

        max_messages = options["max_messages"] or None
        count = 0

        def on_connect(client, userdata, flags, reason_code, properties=None):
            client.subscribe(options["topic"], qos=1)
            self.stdout.write(f"已连接 {options['host']}:{options['port']}，订阅 {options['topic']}")

        def on_message(client, userdata, msg):
            nonlocal count
            result = mqtt.handle_message(msg.payload)
            count += 1
            if not result.get("ok"):
                log.warning("忽略消息：%s %s", result.get("reason"), msg.payload[:120])
            elif max_messages and count >= max_messages:
                client.disconnect()

        client = mqtt_client.Client(mqtt_client.CallbackAPIVersion.VERSION2)
        if options["username"]:
            client.username_pw_set(options["username"], options["password"])
        client.on_connect = on_connect
        client.on_message = on_message
        client.connect(options["host"], options["port"], keepalive=30)
        client.loop_forever()
