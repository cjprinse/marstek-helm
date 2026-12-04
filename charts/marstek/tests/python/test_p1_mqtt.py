"""Unit tests for the P1 parser in files/p1-mqtt/p1_mqtt.py.

Run from the repository root:  python3 -m unittest discover -s charts/marstek/tests/python -v
paho-mqtt is not needed for these tests.
"""

import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "files" / "p1-mqtt"))
import p1_mqtt as p  # noqa: E402

# Real DSMR 5 telegram (Iskra AM550-style header, CRC 6EEE), taken verbatim from
# the test fixtures of dsmr_parser (MIT): https://github.com/ndokter/dsmr_parser
# test/example_telegrams.py, TELEGRAM_V5.
DSMR5_LINES = [
    "/ISk5\\2MT382-1000",
    "",
    "1-3:0.2.8(50)",
    "0-0:1.0.0(170102192002W)",
    "0-0:96.1.1(4B384547303034303436333935353037)",
    "1-0:1.8.1(000004.426*kWh)",
    "1-0:1.8.2(000002.399*kWh)",
    "1-0:2.8.1(000002.444*kWh)",
    "1-0:2.8.2(000000.000*kWh)",
    "0-0:96.14.0(0002)",
    "1-0:1.7.0(00.244*kW)",
    "1-0:2.7.0(00.000*kW)",
    "0-0:96.7.21(00013)",
    "0-0:96.7.9(00000)",
    "1-0:99.97.0(0)(0-0:96.7.19)",
    "1-0:32.32.0(00000)",
    "1-0:52.32.0(00000)",
    "1-0:72.32.0(00000)",
    "1-0:32.36.0(00000)",
    "1-0:52.36.0(00000)",
    "1-0:72.36.0(00000)",
    "0-0:96.13.0()",
    "1-0:32.7.0(0230.0*V)",
    "1-0:52.7.0(0230.0*V)",
    "1-0:72.7.0(0229.0*V)",
    "1-0:31.7.0(0.48*A)",
    "1-0:51.7.0(0.44*A)",
    "1-0:71.7.0(0.86*A)",
    "1-0:21.7.0(00.070*kW)",
    "1-0:41.7.0(00.032*kW)",
    "1-0:61.7.0(00.142*kW)",
    "1-0:22.7.0(00.000*kW)",
    "1-0:42.7.0(00.000*kW)",
    "1-0:62.7.0(00.000*kW)",
    "0-1:24.1.0(003)",
    "0-1:96.1.0(3232323241424344313233343536373839)",
    "0-1:24.2.1(170102161005W)(00000.107*m3)",
    "0-2:24.1.0(003)",
    "0-2:96.1.0()",
    "!6EEE",
]
DSMR5 = ("\r\n".join(DSMR5_LINES) + "\r\n").encode()


def with_crc(lines):
    """Build a telegram from lines (without the closing "!") and a correct CRC."""
    body = ("\r\n".join(lines) + "\r\n!").encode()
    return body + f"{p.crc16_arc(body):04X}\r\n".encode()


# 1-phase meter: L1 only, feeding in 1.5 kW.
ONE_PHASE = with_crc([
    "/XMX5LGBBFG1012463124",
    "",
    "1-3:0.2.8(50)",
    "1-0:1.7.0(00.000*kW)",
    "1-0:2.7.0(01.500*kW)",
    "1-0:21.7.0(00.000*kW)",
    "1-0:22.7.0(01.500*kW)",
])


class CrcTest(unittest.TestCase):
    def test_check_value(self):
        self.assertEqual(p.crc16_arc(b"123456789"), 0xBB3D)  # CRC-16/ARC

    def test_spec_telegram_crc_is_valid(self):
        result = p.extract_telegrams(DSMR5)
        self.assertEqual((len(result.telegrams), result.invalid), (1, 0))


class NetPowerTest(unittest.TestCase):
    def test_net_per_phase_and_total(self):
        self.assertEqual(p.net_power(DSMR5), {"l1": 70, "l2": 32, "l3": 142, "total": 244})

    def test_export_is_negative(self):
        # The DSMR 5 telegram with L2 feeding in 0.500 kW.
        lines = [line.replace("1-0:42.7.0(00.000*kW)", "1-0:42.7.0(00.500*kW)")
                 .replace("1-0:2.7.0(00.000*kW)", "1-0:2.7.0(00.256*kW)")
                 .replace("1-0:1.7.0(00.244*kW)", "1-0:1.7.0(00.000*kW)") for line in DSMR5_LINES[:-1]]
        self.assertEqual(p.net_power(with_crc(lines)), {"l1": 70, "l2": 32 - 500, "l3": 142, "total": -256})

    def test_one_phase_has_only_l1_and_total(self):
        self.assertEqual(p.net_power(ONE_PHASE), {"l1": -1500, "total": -1500})

    def test_total_falls_back_to_sum_of_phases(self):
        lines = [line for line in DSMR5_LINES[:-1] if not line.startswith(("1-0:1.7.0", "1-0:2.7.0"))]
        self.assertEqual(p.net_power(with_crc(lines))["total"], 70 + 32 + 142)

    def test_no_power_values(self):
        with self.assertRaises(ValueError):
            p.net_power(with_crc(["/X", "", "1-3:0.2.8(50)"]))


class ExtractTest(unittest.TestCase):
    def test_unpadded_crc(self):
        # Real telegram with a 3-digit CRC ("!B9F"), dsmr_parser TELEGRAM_UNPADDED_CRC.
        telegram = (
            b"/NWA-WARMTELINK\r\n\r\n1-3:0.2.8(50)\r\n0-0:1.0.0(260215200523W)\r\n"
            b"0-0:96.1.1(ADC3100000158491)\r\n0-0:96.13.1()\r\n0-0:96.13.0()\r\n"
            b"0-1:24.1.0(004)\r\n0-1:96.1.0(621848012D2C0B0C)\r\n"
            b"0-1:24.2.1(260215200523W)(240.860*GJ)\r\n!B9F\r\n"
        )
        result = p.extract_telegrams(telegram)
        self.assertEqual((len(result.telegrams), result.invalid), (1, 0))

    def test_bad_crc_is_skipped(self):
        bad = DSMR5.replace(b"!6EEE", b"!6EEF")
        result = p.extract_telegrams(bad + DSMR5)
        self.assertEqual(result.invalid, 1)
        self.assertEqual(result.telegrams, [DSMR5])

    def test_truncated_telegram_at_buffer_start(self):
        cut = DSMR5[DSMR5.index(b"1-0:21.7.0"):]  # tail of a telegram, no "/"
        result = p.extract_telegrams(cut + DSMR5)
        self.assertEqual(result.telegrams, [DSMR5])
        self.assertEqual(result.skipped, len(cut))

    def test_incomplete_tail_is_kept(self):
        head, tail = DSMR5[:200], DSMR5[200:]
        first = p.extract_telegrams(DSMR5 + head)
        self.assertEqual((first.telegrams, first.rest), ([DSMR5], head))
        second = p.extract_telegrams(first.rest + tail)
        self.assertEqual((second.telegrams, second.rest), ([DSMR5], b""))


class PayloadTest(unittest.TestCase):
    def test_json(self):
        now = datetime(2026, 12, 4, 9, 56, 59, tzinfo=timezone.utc)
        msg = json.loads(p.payload({"l1": 10, "l2": -78, "l3": 63, "total": -5}, now))
        self.assertEqual(msg, {"l1": 10, "l2": -78, "l3": 63, "total": -5, "ts": "2026-12-04T09:56:59Z"})


class ConfigTest(unittest.TestCase):
    def test_required(self):
        with self.assertRaises(ValueError):
            p.Config.from_env({"P1_HOST": "x"})

    def test_defaults(self):
        cfg = p.Config.from_env({"P1_HOST": "p1", "MQTT_HOST": "mq"})
        self.assertEqual((cfg.p1_port, cfg.mqtt_port, cfg.topic, cfg.client_id, cfg.stale_seconds),
                         (10000, 1883, "p1/power", "p1-mqtt", 15.0))


if __name__ == "__main__":
    unittest.main()
