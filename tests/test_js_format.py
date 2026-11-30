"""The number formatting of the RAW viewer, run through node (skipped when node is not installed)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

node = shutil.which("node")
pytestmark = pytest.mark.skipif(node is None, reason="node is not installed")
STATIC = Path(__file__).resolve().parent.parent / "static"


def run_js(body: str):
    code = ("globalThis.document = { addEventListener() {}, getElementById() { return null; } };\n"          # the catalogue imports DOM modules
            "globalThis.window = { addEventListener() {} };\n"
            f"const {{ formatMilli, formatSI }} = await import({json.dumps((STATIC / 'analysis/format.js').as_uri())});\n"
            f"const {{ formatMeasurement, unitFor }} = await import({json.dumps((STATIC / 'meas_catalog.js').as_uri())});\n"
            f"console.log(JSON.stringify({body}));")
    r = subprocess.run([node, "--input-type=module", "-e", code], capture_output=True, text=True, cwd=STATIC)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_energy_and_charge_never_get_a_second_prefix():
    got = run_js("[formatMilli(0.06643, 'Ah'), formatMilli(0.2784, 'Ah'), formatMilli(0.5113, 'Wh'),"
                 " formatMilli(0.0021, 'Wh'), formatMilli(0, 'Ah'), formatMilli(1234.5, 'Ah'), formatMilli(null, 'Ah')]")
    assert got == ["66.43 µAh", "0.2784 mAh", "0.5113 mWh", "2.100 µWh", "0.000 mAh", "1235 mAh", "n/a"]
    assert not any("mm" in t for t in got)


def test_measurements_on_the_current_channel_use_amps():
    got = run_js("[formatMeasurement('VMAX', 11.0, true), formatMeasurement('VMAX', 11.0), "
                 "formatMeasurement('VARIance', 2.5, true), formatMeasurement('PSLEWrate', 1e6, true), "
                 "formatMeasurement('MARea', 0.002, true), formatMeasurement('PERiod', 0.01, true), "
                 "formatMeasurement('RDELay', 0.001, true), unitFor('V²', true), unitFor('V', false)]")
    assert got == ["11.0 A", "11.0 V", "2.50 A²", "1.00 MA/s", "2.00 mA·s", "10.0 ms", "1.00 ms", "A²", "V"]
