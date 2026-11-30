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
            f"const {{ formatMeasurement, unitFor, formatSquared }} = await import({json.dumps((STATIC / 'meas_catalog.js').as_uri())});\n"
            f"const {{ describeEntry }} = await import({json.dumps((STATIC / 'analysis/params.js').as_uri())});\n"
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


def test_squared_units_take_no_si_prefix():
    got = run_js("[formatMeasurement('VARIance', 2.5e-3), formatMeasurement('VARIance', 2.5), "
                 "formatMeasurement('VARIance', 0), formatMeasurement('VARIance', 12.345, true), "
                 "formatMeasurement('VARIance', 4.5e6), formatMeasurement('VARIance', 0.0123), "
                 "formatMeasurement('VARIance', 1234.5), formatMeasurement('VARIance', -3.2e-5, true), "
                 "formatSquared(2e-6, 'V²')]")
    assert got == ["2.50e-3 V²", "2.50 V²", "0 V²", "12.3 A²", "4.50e6 V²", "0.0123 V²",
                   "1.23e3 V²", "-3.20e-5 A²", "2.00e-6 V²"]
    assert not any("mV²" in t or "µV²" in t or "kV²" in t for t in got)


def test_power_analysis_scope_parameters_use_the_same_squared_formatter():
    got = run_js("[describeEntry({id: 'VARIance,CHAN1', kind: 'scope'}, null, {'VARIance,CHAN1': 2.5e-3}).text, "
                 "describeEntry({id: 'VARIance,CHAN1', kind: 'scope'}, null, {'VARIance,CHAN1': 4.5}).text, "
                 "describeEntry({id: 'VARIance,CHAN1', kind: 'scope'}, null, {'VARIance,CHAN1': null}).text, "
                 "describeEntry({id: 'VPP,CHAN1', kind: 'scope'}, null, {'VPP,CHAN1': 2.5e-3}).text]")
    assert got == ["2.50e-3 V²", "4.50 V²", "n/a", "2.500 mV"]


def test_degrees_are_formatted_the_same_in_both_pickers():
    got = run_js("[describeEntry({id: 'RPHase,CHAN1,CHAN2', kind: 'scope'}, null, {'RPHase,CHAN1,CHAN2': 1188}).text, "
                 "describeEntry({id: 'RPHase,CHAN1,CHAN2', kind: 'scope'}, null, {'RPHase,CHAN1,CHAN2': -108}).text, "
                 "describeEntry({id: 'RPHase,CHAN1,CHAN2', kind: 'scope'}, null, {'RPHase,CHAN1,CHAN2': 45}).text, "
                 "describeEntry({id: 'RPHase,CHAN1,CHAN2', kind: 'scope'}, null, {'RPHase,CHAN1,CHAN2': null}).text, "
                 "formatMeasurement('RPHase', 1188), formatMeasurement('FPHase', -90), formatMeasurement('RPHase', null)]")
    assert got == ["1188 °", "-108 °", "45.0 °", "n/a", "1188 °", "-90.0 °", "—"]
    assert not any("k°" in t for t in got)
