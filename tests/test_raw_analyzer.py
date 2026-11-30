"""tools/raw_analyzer.py: main(argv) for each command, error handling and agreement with rawfile."""

import csv
import importlib.util
import io
import json
import sys
from pathlib import Path

import numpy as np
import pytest

from rigol import rawfile as rf
from tests.test_rawfile import DT, N, make, to_bytes

spec = importlib.util.spec_from_file_location(
    "raw_analyzer", Path(__file__).resolve().parent.parent / "tools" / "raw_analyzer.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


@pytest.fixture()
def npz(tmp_path):
    p = tmp_path / "cap.npz"
    p.write_bytes(to_bytes(make()))
    return str(p)


def test_info_lists_the_file(npz, capsys):
    assert tool.main(["info", npz]) == 0
    out = capsys.readouterr().out
    assert "CH1, CH2, CH4" in out and f"{N:,} per channel" in out and "V / I:     CH1 / CH4" in out
    assert "clipped 21" in out


def test_stats_json_equals_rawfile_numbers(npz, capsys):
    assert tool.main(["stats", npz, "--json", "--t0=0", "--t1=50ms"]) == 0
    got = json.loads(capsys.readouterr().out)
    mc = rf.load(Path(npz).read_bytes(), "cap.npz")
    want = rf.channel_stats(mc, 0.0, 0.05, mc.ch_list)
    for ch in (1, 2, 4):
        for k in ("min", "max", "mean", "rms", "n_window", "n_clipped"):
            assert got["channels"][str(ch)][k] == pytest.approx(want[ch][k])
    p = rf.power_stats(mc, 0.0, 0.05, 1, 4)
    assert got["power"]["p_avg"] == pytest.approx(p["p_avg"]) and got["power"]["v_ch"] == 1


def test_stats_text_options(npz, capsys):
    assert tool.main(["stats", npz, "--ch", "2", "--no-power"]) == 0
    out = capsys.readouterr().out
    assert "CH2" in out and "CH1 " not in out and "P = v*i" not in out
    assert tool.main(["stats", npz, "--vi", "2,4"]) == 0
    assert "V = CH2, I = CH4" in capsys.readouterr().out


def test_export_writes_the_window_and_decimates(npz, tmp_path, capsys):
    out = tmp_path / "o.csv"
    assert tool.main(["export", npz, "--out", str(out), "--t0=0", "--t1=1ms", "--ch", "1,4"]) == 0
    rows = list(csv.reader(out.open()))
    assert rows[0] == ["t_s", "ch1_V", "ch4_A", "p_W"] and len(rows) == 1 + 101
    assert tool.main(["export", npz, "--out", str(out), "--every", "100"]) == 0
    assert len(list(csv.reader(out.open()))) == 1 + N // 100
    assert tool.main(["export", npz, "--out", str(out), "--max-points", "500"]) == 0
    assert len(list(csv.reader(out.open()))) - 1 <= 500
    capsys.readouterr()


def test_export_refuses_a_huge_window_unless_forced(npz, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rf.an, "MAX_CSV_EXPORT", 1000)
    out = tmp_path / "big.csv"
    assert tool.main(["export", npz, "--out", str(out)]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "limited" in err and not out.exists()
    assert tool.main(["export", npz, "--out", str(out), "--force"]) == 0
    assert len(list(csv.reader(out.open()))) == N + 1


@pytest.mark.parametrize("argv,msg", [
    (["info", "/no/such/file.npz"], "No such file"),
    (["stats", "{f}", "--ch", "7"], "CH7 is not in the file"),
    (["stats", "{f}", "--ch", "a"], "comma-separated"),
    (["stats", "{f}", "--t0", "soon"], "Cannot read the time"),
    (["stats", "{f}", "--vi", "1"], "--vi must look like"),
    (["export", "{f}", "--out", "/no/such/dir/o.csv"], "Cannot write"),
    (["export", "{f}", "--out", "/tmp/never.csv", "--every", "0"], "--every must be at least 1"),
    (["export", "{f}", "--out", "/tmp/never.csv", "--max-points", "0"], "--max-points must be at least 1"),
])
def test_errors_are_one_line_with_exit_code_2(argv, msg, npz, capsys):
    argv = [a.replace("{f}", npz) for a in argv]
    assert tool.main(argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ") and msg in err and err.count("\n") == 1


def test_a_corrupt_file_is_a_clean_error(tmp_path, capsys):
    p = tmp_path / "bad.npz"
    p.write_bytes(b"nope")
    assert tool.main(["info", str(p)]) == 2
    assert "valid .npz" in capsys.readouterr().err


def test_parse_time_units():
    assert tool.parse_time("250ms") == pytest.approx(0.25)
    assert tool.parse_time("1.5us") == pytest.approx(1.5e-6)
    assert tool.parse_time("-2") == -2.0 and tool.parse_time("1e-3s") == pytest.approx(1e-3)


def test_it_runs_as_a_script_from_another_directory(npz, tmp_path):
    import subprocess
    script = Path(__file__).resolve().parent.parent / "tools" / "raw_analyzer.py"
    r = subprocess.run([sys.executable, str(script), "info", npz], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and "CH1, CH2, CH4" in r.stdout


def test_plot_needs_matplotlib_or_writes_a_png(npz, tmp_path, capsys):
    out = tmp_path / "p.png"
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        assert tool.main(["plot", npz, "--out", str(out)]) == 2
        assert "matplotlib" in capsys.readouterr().err
        return
    assert tool.main(["plot", npz, "--out", str(out)]) == 0
    assert out.read_bytes()[:4] == b"\x89PNG"


def test_text_output_never_stacks_prefixes_and_uses_amps_for_the_current_channel(npz, capsys):
    assert tool.main(["stats", npz, "--t0=0", "--t1=1ms"]) == 0
    out = capsys.readouterr().out
    assert "mmAh" not in out and "mmWh" not in out and "µmAh" not in out
    assert "Charge" in out and "Ah" in out
    ch4 = next(line for line in out.splitlines() if line.startswith("CH4"))
    assert " A" in ch4 and " V" not in ch4
    ch1 = next(line for line in out.splitlines() if line.startswith("CH1"))
    assert " V" in ch1


def test_a_refused_or_failed_export_never_truncates_an_existing_file(npz, tmp_path, monkeypatch, capsys):
    out = tmp_path / "precious.csv"
    out.write_text("keep me\n")
    monkeypatch.setattr(rf.an, "MAX_CSV_EXPORT", 1000)
    assert tool.main(["export", npz, "--out", str(out)]) == 2
    assert out.read_text() == "keep me\n"
    assert not [p for p in tmp_path.iterdir() if p.suffix == ".tmp"]           # no temp file left behind
    monkeypatch.undo()
    assert tool.main(["export", npz, "--out", str(out), "--max-points", "100"]) == 0
    assert out.read_text().startswith("t_s,")                                   # replaced only on success
    assert not [p for p in tmp_path.iterdir() if p.suffix == ".tmp"]
    capsys.readouterr()


def test_export_refuses_to_overwrite_its_own_input(npz, capsys):
    assert tool.main(["export", npz, "--out", npz]) == 2
    assert "input file" in capsys.readouterr().err
    assert rf.load(Path(npz).read_bytes(), "cap.npz").n == N                    # still a valid file


@pytest.mark.parametrize("bad", ["1.2.3", ".", "1e", "--", "1..2", "5xs"])
def test_unreadable_times_are_one_line_errors(bad, npz, capsys):
    assert tool.main(["stats", npz, f"--t0={bad}"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ") and err.count("\n") == 1 and "Traceback" not in err


def test_info_and_stats_for_a_file_without_a_pair(tmp_path, capsys):
    mc = make()
    mc.v_ch = mc.i_ch = None
    p = tmp_path / "nopair.npz"
    p.write_bytes(to_bytes(mc))
    assert tool.main(["info", str(p)]) == 0
    assert "none chosen" in capsys.readouterr().out
    assert tool.main(["stats", str(p)]) == 0
    out = capsys.readouterr().out
    assert "P = v*i" not in out
    ch4 = next(line for line in out.splitlines() if line.startswith("CH4"))
    assert " V" in ch4 and " A" not in ch4                                          # no pair: every channel in volts
    assert tool.main(["stats", str(p), "--vi", "1,4"]) == 0
    assert "P = v*i" in capsys.readouterr().out


def test_the_exported_file_has_the_usual_mode_not_the_temp_files_0600(npz, tmp_path):
    import os
    import stat
    old_mask = os.umask(0o022)
    try:
        new = tmp_path / "new.csv"
        assert tool.main(["export", npz, "--out", str(new), "--max-points", "50"]) == 0
        assert stat.S_IMODE(new.stat().st_mode) == 0o644                      # 0666 & ~022
        existing = tmp_path / "old.csv"
        existing.write_text("x\n")
        os.chmod(existing, 0o664)
        assert tool.main(["export", npz, "--out", str(existing), "--max-points", "50"]) == 0
        assert stat.S_IMODE(existing.stat().st_mode) == 0o664                 # the replaced file's mode is kept
        os.umask(0o077)
        private = tmp_path / "private.csv"
        assert tool.main(["export", npz, "--out", str(private), "--max-points", "50"]) == 0
        assert stat.S_IMODE(private.stat().st_mode) == 0o600
    finally:
        os.umask(old_mask)
