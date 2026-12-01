#!/usr/bin/env python3
"""Read one DSMR (P1) telegram from ser2sock and print net power for AstraMeter.

Used as an AstraMeter [SCRIPT] powermeter:

    [SCRIPT]
    COMMAND = python3 /scripts/p1_power.py

Prints the net power in watts (import minus export; negative = feed-in), one
integer per line: three lines for a 3-phase meter (L1, L2, L3), one line for a
1-phase meter or with --total. Exits non-zero with a message on stderr when no
valid telegram arrives in time, so AstraMeter reports the failure.

Standard library only. Host and port come from --host/--port or the P1_HOST /
P1_PORT environment variables.
"""

from __future__ import annotations

import argparse
import os
import re
import socket
import sys
import time

DEFAULT_HOST = "p1-ser2sock.house"
DEFAULT_PORT = 10000

# OBIS codes, values in kW: (import, export)
TOTAL = ("1-0:1.7.0", "1-0:2.7.0")
PHASES = (
    ("1-0:21.7.0", "1-0:22.7.0"),  # L1
    ("1-0:41.7.0", "1-0:42.7.0"),  # L2
    ("1-0:61.7.0", "1-0:62.7.0"),  # L3
)

# A telegram runs from "/" up to "!" plus an optional 4-hex-digit CRC
# (DSMR 4/5 have one, DSMR 2.2 does not).
TELEGRAM_RE = re.compile(rb"/[^/!]*!([0-9A-Fa-f]{4})?\r?\n", re.DOTALL)
OBIS_KW_RE = re.compile(r"^(\d+-\d+:\d+\.\d+\.\d+)\((\d+(?:\.\d+)?)\*kW\)", re.MULTILINE)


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


def read_telegram(host: str, port: int, timeout: float) -> str:
    """Return the first complete telegram with a valid CRC."""
    deadline = time.monotonic() + timeout
    no_telegram = TimeoutError(f"no valid telegram from {host}:{port} within {timeout:g}s")
    buf = b""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise no_telegram
            sock.settimeout(remaining)
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                raise no_telegram from None
            if not chunk:
                raise ConnectionError(f"{host}:{port} closed the connection")
            buf += chunk
            # ser2sock streams continuously, so the first telegram is usually
            # cut off: start at a "/" and skip telegrams whose CRC fails.
            for match in TELEGRAM_RE.finditer(buf):
                if valid_crc(match.group(0), match.group(1)):
                    return match.group(0).decode("ascii", errors="replace")
            last_start = buf.rfind(b"/")
            buf = buf[last_start:] if last_start >= 0 else b""
            if len(buf) > 65536:  # garbage without telegram structure
                buf = b""


def net_watts(values: dict[str, float], codes: tuple[str, str]) -> int | None:
    imp, exp = codes
    if imp not in values and exp not in values:
        return None
    return round((values.get(imp, 0.0) - values.get(exp, 0.0)) * 1000)


def power_lines(telegram: str, total_only: bool) -> list[int]:
    values = {code: float(v) for code, v in OBIS_KW_RE.findall(telegram)}
    if not total_only:
        phases = [net_watts(values, codes) for codes in PHASES]
        phases = [p for p in phases if p is not None]
        if phases:
            return phases
    total = net_watts(values, TOTAL)
    if total is None:
        raise ValueError("telegram has no power values (1-0:1.7.0 / 1-0:21.7.0)")
    return [total]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default=os.environ.get("P1_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("P1_PORT", DEFAULT_PORT)))
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.environ.get("P1_TIMEOUT", 12)),
        help="seconds to wait for a valid telegram (DSMR 4 sends one every 10 s)",
    )
    parser.add_argument("--total", action="store_true", help="print one total instead of per phase")
    args = parser.parse_args(argv)

    try:
        telegram = read_telegram(args.host, args.port, args.timeout)
        lines = power_lines(telegram, args.total)
    except (OSError, ValueError) as exc:
        print(f"p1_power: {exc}", file=sys.stderr)
        return 1
    print("\n".join(str(w) for w in lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())

Vanaf een machine die p1-ser2sock.house kan bereiken, test je het zo:
python3 p1_power.py                                  # 1 of 3 regels in watt
python3 p1_power.py --host 192.168.1.x --port 10000  # bij een ander adres