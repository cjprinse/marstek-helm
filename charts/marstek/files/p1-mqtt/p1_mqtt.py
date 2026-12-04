#!/usr/bin/env python3
"""Stream DSMR (P1) telegrams from ser2sock and publish net power to MQTT.

Keeps one TCP connection to ser2sock open and publishes one JSON message per
valid telegram, in watts, import positive and export negative:

    {"l1": 10, "l2": -78, "l3": 63, "total": -5, "ts": "2026-12-04T09:56:59Z"}

A 1-phase meter yields only "l1" and "total". Messages are QoS 0 and not
retained, so a stale reading never reaches a consumer after a restart.
Availability is published retained on "<topic>/status" (online/offline, with
"offline" as Last Will).

AstraMeter reads it with its [MQTT] powermeter:

    [MQTT]
    BROKER = mosquitto.house
    PORT = 1883
    TOPIC = p1/power
    JSON_PATHS = $.l1, $.l2, $.l3

Configuration (environment): P1_HOST (required), P1_PORT (10000),
MQTT_HOST (required), MQTT_PORT (1883), MQTT_USERNAME, MQTT_PASSWORD,
MQTT_TOPIC (p1/power), MQTT_CLIENT_ID (p1-mqtt), LOG_LEVEL (INFO),
P1_STALE_SECONDS (15), HEALTH_FILE (/tmp/healthy).

Standard library plus paho-mqtt (1.x or 2.x).
"""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

try:  # optional at import time, so the parser can be tested without paho
    import paho.mqtt.client as mqtt
except ImportError:  # pragma: no cover
    mqtt = None

log = logging.getLogger("p1-mqtt")

# OBIS codes, values in kW: (import, export)
TOTAL = ("1-0:1.7.0", "1-0:2.7.0")
PHASES = (
    ("l1", ("1-0:21.7.0", "1-0:22.7.0")),
    ("l2", ("1-0:41.7.0", "1-0:42.7.0")),
    ("l3", ("1-0:61.7.0", "1-0:62.7.0")),
)

# A telegram runs from "/" up to "!" plus an optional hex CRC (DSMR 4/5 have
# one, DSMR 2.2 does not; some meters drop leading zeros, e.g. "!B9F").
TELEGRAM_RE = re.compile(rb"/[^/!]*!([0-9A-Fa-f]{1,4})?\r?\n", re.DOTALL)
OBIS_KW_RE = re.compile(r"^(\d+-\d+:\d+\.\d+\.\d+)\((\d+(?:\.\d+)?)\*kW\)", re.MULTILINE)
MAX_BUFFER = 65536

BACKOFF_MIN = 1.0
BACKOFF_MAX = 30.0
STATS_INTERVAL = 60.0


# --------------------------------------------------------------------------- #
# Parsing (pure functions, unit tested)
# --------------------------------------------------------------------------- #
def crc16_arc(data: bytes) -> int:
    """CRC16/ARC (poly 0xA001 reflected), as specified by DSMR 4/5."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def valid_crc(raw: bytes, crc_hex: bytes | None) -> bool:
    if crc_hex is None:  # DSMR 2.2: no checksum to verify
        return True
    body = raw[: raw.index(b"!") + 1]
    return crc16_arc(body) == int(crc_hex, 16)


@dataclass
class Extracted:
    telegrams: list[bytes]  # complete telegrams with a valid CRC
    rest: bytes  # unfinished tail to keep for the next read
    invalid: int  # complete telegrams dropped for a bad CRC
    skipped: int  # bytes dropped before a telegram start ("/")


def extract_telegrams(buf: bytes) -> Extracted:
    """Split a stream buffer into complete, CRC-valid telegrams."""
    telegrams: list[bytes] = []
    invalid = 0
    end = 0
    first = buf.find(b"/")
    skipped = len(buf) if first < 0 else first
    for match in TELEGRAM_RE.finditer(buf):
        if valid_crc(match.group(0), match.group(1)):
            telegrams.append(match.group(0))
        else:
            invalid += 1
        end = match.end()
    rest = buf[end:]
    start = rest.rfind(b"/")
    rest = rest[start:] if start >= 0 else b""
    if len(rest) > MAX_BUFFER:  # garbage without telegram structure
        rest = b""
    return Extracted(telegrams, rest, invalid, skipped)


def _net_watts(values: dict[str, float], codes: tuple[str, str]) -> int | None:
    imp, exp = codes
    if imp not in values and exp not in values:
        return None
    return round((values.get(imp, 0.0) - values.get(exp, 0.0)) * 1000)


def net_power(telegram: bytes | str) -> dict[str, int]:
    """Net power per phase and total in watts (import - export)."""
    text = telegram.decode("ascii", errors="replace") if isinstance(telegram, bytes) else telegram
    values = {code: float(v) for code, v in OBIS_KW_RE.findall(text)}
    power: dict[str, int] = {}
    for phase, codes in PHASES:
        watts = _net_watts(values, codes)
        if watts is not None:
            power[phase] = watts
    total = _net_watts(values, TOTAL)
    if total is None:
        if not power:
            raise ValueError("telegram has no power values (1-0:1.7.0 / 1-0:21.7.0)")
        total = sum(power.values())
    power["total"] = total
    return power


def payload(power: dict[str, int], now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return json.dumps({**power, "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ")}, separators=(",", ":"))


# --------------------------------------------------------------------------- #
# Runtime
# --------------------------------------------------------------------------- #
@dataclass
class Config:
    p1_host: str
    p1_port: int
    mqtt_host: str
    mqtt_port: int
    mqtt_username: str | None
    mqtt_password: str | None
    topic: str
    client_id: str
    stale_seconds: float
    health_file: Path

    @classmethod
    def from_env(cls, env: dict[str, str]) -> Config:
        missing = [k for k in ("P1_HOST", "MQTT_HOST") if not env.get(k)]
        if missing:
            raise ValueError(f"missing required environment variable(s): {', '.join(missing)}")
        return cls(
            p1_host=env["P1_HOST"],
            p1_port=int(env.get("P1_PORT", "10000")),
            mqtt_host=env["MQTT_HOST"],
            mqtt_port=int(env.get("MQTT_PORT", "1883")),
            mqtt_username=env.get("MQTT_USERNAME") or None,
            mqtt_password=env.get("MQTT_PASSWORD") or None,
            topic=env.get("MQTT_TOPIC", "p1/power").rstrip("/"),
            client_id=env.get("MQTT_CLIENT_ID", "p1-mqtt"),
            stale_seconds=float(env.get("P1_STALE_SECONDS", "15")),
            health_file=Path(env.get("HEALTH_FILE", "/tmp/healthy")),
        )


def make_client(cfg: Config):
    if mqtt is None:
        raise RuntimeError("paho-mqtt is not installed")
    if hasattr(mqtt, "CallbackAPIVersion"):  # paho 2.x
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cfg.client_id)
    else:  # paho 1.x
        client = mqtt.Client(client_id=cfg.client_id)
    status = f"{cfg.topic}/status"
    if cfg.mqtt_username:
        client.username_pw_set(cfg.mqtt_username, cfg.mqtt_password)
    client.will_set(status, "offline", qos=1, retain=True)
    client.reconnect_delay_set(min_delay=1, max_delay=30)

    def on_connect(client, _userdata, _flags, reason_code, _properties=None):
        if getattr(reason_code, "is_failure", reason_code != 0):
            log.warning("MQTT connect to %s:%s refused: %s", cfg.mqtt_host, cfg.mqtt_port, reason_code)
            return
        log.info("MQTT connected to %s:%s", cfg.mqtt_host, cfg.mqtt_port)
        client.publish(status, "online", qos=1, retain=True)

    def on_disconnect(_client, _userdata, *args):
        reason = args[-2] if len(args) >= 2 else (args[0] if args else None)
        log.warning("MQTT disconnected (%s), reconnecting", reason)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    return client


class Bridge:
    def __init__(self, cfg: Config, client) -> None:
        self.cfg = cfg
        self.client = client
        self.stop = threading.Event()
        self.published = 0
        self.invalid = 0
        self.stats_at = time.monotonic()

    def publish(self, power: dict[str, int]) -> None:
        info = self.client.publish(self.cfg.topic, payload(power), qos=0, retain=False)
        if info.rc == 0:
            self.published += 1
            self.cfg.health_file.touch()
        else:
            log.debug("publish skipped, MQTT not connected (rc=%s)", info.rc)

    def stream(self, sock: socket.socket) -> None:
        """Read telegrams until the stream ends, goes stale or we stop."""
        buf = b""
        last_valid = time.monotonic()
        while not self.stop.is_set():
            if time.monotonic() - last_valid > self.cfg.stale_seconds:
                raise TimeoutError(f"no valid telegram for {self.cfg.stale_seconds:g}s")
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                continue
            if not chunk:
                raise ConnectionError("ser2sock closed the connection")
            result = extract_telegrams(buf + chunk)
            buf = result.rest
            if result.skipped:
                log.debug("skipped %d bytes before a telegram start", result.skipped)
            if result.invalid:
                self.invalid += result.invalid
                log.debug("dropped %d telegram(s) with a bad CRC", result.invalid)
            for telegram in result.telegrams:
                try:
                    self.publish(net_power(telegram))
                except ValueError as exc:
                    log.debug("ignored telegram: %s", exc)
                    continue
                last_valid = time.monotonic()
            self.log_stats()

    def log_stats(self) -> None:
        now = time.monotonic()
        if now - self.stats_at < STATS_INTERVAL:
            return
        log.info("published %d telegram(s) in the last minute, %d with bad CRC", self.published, self.invalid)
        self.published = self.invalid = 0
        self.stats_at = now

    def run(self) -> None:
        delay = BACKOFF_MIN
        while not self.stop.is_set():
            try:
                with socket.create_connection((self.cfg.p1_host, self.cfg.p1_port), timeout=10) as sock:
                    sock.settimeout(1.0)
                    log.info("connected to ser2sock %s:%s", self.cfg.p1_host, self.cfg.p1_port)
                    delay = BACKOFF_MIN
                    self.stream(sock)
            except OSError as exc:  # includes TimeoutError / ConnectionError
                if self.stop.is_set():
                    break
                log.warning("ser2sock %s:%s: %s; retrying in %gs", self.cfg.p1_host, self.cfg.p1_port, exc, delay)
                self.stop.wait(delay)
                delay = min(delay * 2, BACKOFF_MAX)


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        cfg = Config.from_env(dict(os.environ))
        client = make_client(cfg)
    except (ValueError, RuntimeError) as exc:
        log.error("%s", exc)
        return 2

    bridge = Bridge(cfg, client)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: bridge.stop.set())

    client.connect_async(cfg.mqtt_host, cfg.mqtt_port, keepalive=30)
    client.loop_start()
    try:
        bridge.run()
    finally:
        log.info("stopping, publishing offline")
        info = client.publish(f"{cfg.topic}/status", "offline", qos=1, retain=True)
        try:
            info.wait_for_publish(timeout=3)
        except (RuntimeError, ValueError):  # not connected
            pass
        client.disconnect()
        client.loop_stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
