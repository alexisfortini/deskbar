from __future__ import annotations

import struct
import sys
import unittest
from unittest.mock import patch
import uuid

from deskbar.cooling import (
    CoolingReader,
    CoolingSensor,
    CoolingSnapshot,
    _classify_power_guids,
    classify_wmi_sensor,
    format_cooling_summary,
    parse_aquacomputer_hid_report,
    parse_aquasuite_xml,
    parse_hwinfo_sm2,
    read_power_mode,
    set_power_mode,
)


class PowerModeTests(unittest.TestCase):
    def test_classify_power_guids(self):
        eff = uuid.UUID("961cc777-2547-4f9d-8174-7d86181b8a7a")
        bal_ov = uuid.UUID("00000000-0000-0000-0000-000000000000")
        perf = uuid.UUID("ded574b5-45a0-4f42-8737-46345c09c238")
        bal_base = uuid.UUID("381b4222-f694-41f0-9685-ff5bb260df2e")
        high_base = uuid.UUID("8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c")
        saver_base = uuid.UUID("a1841308-3541-4fab-bc81-f71556f20b4a")

        self.assertEqual(_classify_power_guids(eff, bal_base), "efficiency")
        self.assertEqual(_classify_power_guids(bal_ov, bal_base), "balanced")
        self.assertEqual(_classify_power_guids(perf, bal_base), "performance")
        # Classic non-balanced base scheme wins over zero overlay GUID.
        self.assertEqual(_classify_power_guids(bal_ov, high_base), "performance")
        self.assertEqual(_classify_power_guids(None, saver_base), "efficiency")
        self.assertIsNone(_classify_power_guids(None, None))

    def test_invalid_mode_and_non_windows_noop(self):
        with self.assertRaises(ValueError):
            set_power_mode("turbo")
        with patch("deskbar.cooling.sys.platform", "darwin"):
            self.assertIsNone(read_power_mode())
            self.assertFalse(set_power_mode("balanced"))


class CoolingParserTests(unittest.TestCase):
    def test_parse_aquacomputer_d5next_and_highflownext(self):
        buf = bytearray(256)
        buf[0] = 0x01
        struct.pack_into(">h", buf, 0x57, 3145)  # 31.5°C coolant
        struct.pack_into(">H", buf, 0x6C, 8000)  # 80% pump duty
        struct.pack_into(">H", buf, 0x6C + 8, 2850)  # 2850 RPM pump
        struct.pack_into(">H", buf, 0x5F, 4500)  # 45% fan duty
        struct.pack_into(">H", buf, 0x5F + 8, 920)  # 920 RPM fan
        sensors = parse_aquacomputer_hid_report(0xF00E, bytes(buf))
        by_name = {s.name: s for s in sensors}
        self.assertEqual(by_name["Coolant"].value, 31.4)
        self.assertEqual(by_name["Pump"].kind, "pump")
        self.assertEqual(by_name["Pump"].value, 2850.0)
        self.assertEqual(by_name["Pump"].percent, 80)
        self.assertEqual(by_name["D5 Fan"].value, 920.0)
        self.assertEqual(by_name["D5 Fan"].percent, 45)

        hfn = bytearray(128)
        hfn[0] = 0x01
        struct.pack_into(">H", hfn, 0x51, 1425)  # 142.5 L/h flow
        struct.pack_into(">h", hfn, 0x55, 2980)  # 29.8°C coolant
        struct.pack_into(">H", hfn, 0x57, 0x7FFF)  # disconnected external temp
        hfn_sensors = parse_aquacomputer_hid_report(0xF012, bytes(hfn))
        self.assertEqual([s.name for s in hfn_sensors], ["Flow", "Coolant"])
        self.assertEqual(hfn_sensors[0].value, 142.5)
        self.assertEqual(hfn_sensors[0].unit, "L/h")
        self.assertEqual(hfn_sensors[1].value, 29.8)

    def test_parse_aquacomputer_quadro_and_octo(self):
        q = bytearray(256)
        q[0] = 0x01
        struct.pack_into(">h", q, 0x34, 3050)
        struct.pack_into(">H", q, 0x36, 0x7FFF)
        struct.pack_into(">H", q, 0x38, 0x7FFF)
        struct.pack_into(">H", q, 0x3A, 0x7FFF)
        struct.pack_into(">H", q, 0x6E, 1180)
        struct.pack_into(">H", q, 0x70, 5000)
        struct.pack_into(">H", q, 0x70 + 8, 1050)
        q_sensors = parse_aquacomputer_hid_report(0xF00D, bytes(q))
        self.assertEqual([(s.name, s.kind, s.value) for s in q_sensors], [
            ("Coolant", "coolant", 30.5),
            ("Flow", "flow", 118.0),
            ("Fan 1", "fan", 1050.0),
        ])

        o = bytearray(256)
        o[0] = 0x01
        struct.pack_into(">h", o, 0x3D, 3210)
        struct.pack_into(">H", o, 0x3F, 0x7FFF)
        struct.pack_into(">H", o, 0x41, 0x7FFF)
        struct.pack_into(">H", o, 0x43, 0x7FFF)
        struct.pack_into(">H", o, 0xA4, 6000)
        struct.pack_into(">H", o, 0xA4 + 8, 1210)
        o_sensors = parse_aquacomputer_hid_report(0xF011, bytes(o))
        self.assertEqual([(s.name, s.kind, s.value) for s in o_sensors], [
            ("Coolant", "coolant", 32.1),
            ("Fan 4", "fan", 1210.0),
        ])

    def test_parse_aquasuite_xml_with_locale_decimal_and_nulls(self):
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            "<LogDataExport><name>Loop</name><logdata>"
            "<LogDataSet><name>Water Temp</name><value>31,4</value><unit>°C</unit><valueType>temperature</valueType></LogDataSet>"
            "<LogDataSet><name>Flow Rate</name><value>142,8</value><unit>l/h</unit><valueType>flow</valueType></LogDataSet>"
            "<LogDataSet><name>D5 Pump</name><value>2850</value><unit>rpm</unit><valueType>speed</valueType></LogDataSet>"
            "<LogDataSet><name>Rad Fans</name><value>920</value><unit>rpm</unit><valueType>speed</valueType></LogDataSet>"
            "<LogDataSet><name>CPU Package</name><value>61</value><unit>°C</unit><valueType>temperature</valueType></LogDataSet>"
            "</logdata></LogDataExport>\x00\x00\x00"
        )
        sensors = parse_aquasuite_xml(xml)
        self.assertEqual([(s.name, s.kind, s.value, s.unit) for s in sensors], [
            ("Water Temp", "coolant", 31.4, "°C"),
            ("Flow Rate", "flow", 142.8, "L/h"),
            ("D5 Pump", "pump", 2850.0, "RPM"),
            ("Rad Fans", "fan", 920.0, "RPM"),
        ])

    def test_parse_hwinfo_sm2(self):
        def _pack_sensor(sid, name):
            raw = bytearray(264)
            struct.pack_into("<II", raw, 0, sid, 0)
            b = name.encode("latin-1")[:127]
            raw[8 : 8 + len(b)] = b
            return bytes(raw)

        def _pack_entry(rtype, sidx, name, unit, val):
            raw = bytearray(316)
            struct.pack_into("<III", raw, 0, rtype, sidx, 1)
            nb = name.encode("latin-1")[:127]
            ub = unit.encode("latin-1")[:15]
            raw[12 : 12 + len(nb)] = nb
            raw[268 : 268 + len(ub)] = ub
            struct.pack_into("<d", raw, 284, float(val))
            return bytes(raw)

        sensor_sec = _pack_sensor(1, "Aqua Computer OCTO")
        entries = (
            _pack_entry(1, 0, "Coolant Temperature", "°C", 30.2)
            + _pack_entry(1, 0, "CPU Package", "°C", 58.0)  # filtered out
            + _pack_entry(3, 0, "AIO Pump", "RPM", 2400)
            + _pack_entry(3, 0, "Chassis Fan 1", "RPM", 880)
        )
        header = struct.pack("<4sIIqIIIIII", b"SiWH", 1, 0, 1234, 44, 264, 1, 44 + 264, 316, 4)
        sensors = parse_hwinfo_sm2(header + sensor_sec + entries)
        self.assertEqual([(s.name, s.kind, s.value) for s in sensors], [
            ("Coolant Temperature", "coolant", 30.2),
            ("AIO Pump", "pump", 2400.0),
            ("Chassis Fan 1", "fan", 880.0),
        ])
        self.assertEqual(parse_hwinfo_sm2(b"BAD!\x00" * 20), [])

    def test_wmi_classifier_and_summary_formatter(self):
        self.assertEqual(classify_wmi_sensor("Water Temp", "Temperature", 31.6).kind, "coolant")
        self.assertEqual(classify_wmi_sensor("Loop Flow", "Flow", 125.0).kind, "flow")
        self.assertEqual(classify_wmi_sensor("Pump #1", "Fan", 2600.0).kind, "pump")
        self.assertEqual(classify_wmi_sensor("GPU Fan 1", "Fan", 1200.0).kind, "fan")
        self.assertIsNone(classify_wmi_sensor("CPU Package", "Temperature", 62.0))

        liq = CoolingSnapshot(
            sensors=(
                CoolingSensor("Coolant", "coolant", 31.4, "°C", "aquasuite"),
                CoolingSensor("Flow", "flow", 142.0, "L/h", "aquasuite"),
                CoolingSensor("Pump", "pump", 2850.0, "RPM", "aquasuite"),
                CoolingSensor("Rad Fans", "fan", 920.0, "RPM", "aquasuite"),
            ),
            sources=("aquasuite",),
        )
        self.assertEqual(format_cooling_summary(liq), "31.4°C · 142 L/h · Pump 2,850")

        gpu_only = CoolingSnapshot(
            sensors=(CoolingSensor("GPU Fan 1", "fan", 0.0, "RPM", "NVML", percent=0),),
            sources=("NVML",),
        )
        self.assertEqual(format_cooling_summary(gpu_only), "GPU Fan 0 RPM")

    @unittest.skipUnless(sys.platform == "win32", "Windows cooling aggregation priority")
    def test_reader_dedupes_aquasuite_over_hid_and_prefers_non_nvml_gpu_fan(self):
        reader = CoolingReader()
        with (
            patch.object(reader, "_read_aquasuite", return_value=[
                CoolingSensor("Coolant", "coolant", 31.4, "°C", "aquasuite"),
            ]),
            patch.object(reader, "_read_aquacomputer_hid", return_value=[
                CoolingSensor("Coolant Raw", "coolant", 31.5, "°C", "Aqua Computer D5 NEXT"),
            ]),
            patch.object(reader, "_read_hwinfo", return_value=[
                CoolingSensor("GPU Fan 1", "fan", 1310.0, "RPM", "HWiNFO"),
            ]),
            patch.object(reader, "_read_wmi_monitors", return_value=[]),
        ):
            snap = reader.read(gpu_fan_pct=45, gpu_fan_rpms=(1300,))
        self.assertEqual(snap.sources, ("aquasuite", "HWiNFO"))
        self.assertEqual([(s.name, s.value) for s in snap.sensors], [
            ("Coolant", 31.4),
            ("GPU Fan 1", 1310.0),
        ])

    def test_set_aquasuite_export_and_custom_gpu_fan_source(self):
        reader = CoolingReader("OldName")
        reader._aquasuite_shm_name = "OldName"
        reader._aquasuite_absent_until = 9999.0
        reader.set_aquasuite_export("CustomLoop")
        self.assertEqual(reader._aquasuite_export, "CustomLoop")
        self.assertIsNone(reader._aquasuite_shm_name)
        self.assertLess(reader._aquasuite_absent_until, 0.0)

        with (
            patch.object(reader, "_read_aquasuite", return_value=[]),
            patch.object(reader, "_read_aquacomputer_hid", return_value=[]),
            patch.object(reader, "_read_hwinfo", return_value=[]),
            patch.object(reader, "_read_wmi_monitors", return_value=[]),
        ):
            amd_snap = reader.read(gpu_fan_pct=38, gpu_fan_rpms=(1120,), gpu_fan_source="AMD ADL")
            intel_snap = reader.read(gpu_fan_pct=52, gpu_fan_rpms=(1480,), gpu_fan_source="Intel IGCL")
        self.assertEqual(amd_snap.sources, ("AMD ADL",))
        self.assertEqual(amd_snap.sensors[0].source, "AMD ADL")
        self.assertEqual(intel_snap.sources, ("Intel IGCL",))
        self.assertEqual(intel_snap.sensors[0].source, "Intel IGCL")


if __name__ == "__main__":
    unittest.main()
