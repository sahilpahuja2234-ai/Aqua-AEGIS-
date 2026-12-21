"""Builds and runs the firmware's PC unit tests (tests/firmware/test_node.cpp).

These cover the offline buffer (10-minute Wi-Fi cut with no loss or
duplicate, HTTP 422 not blocking, power cut mid-send, half-written line,
2,000-line cap) and the sensor maths. Skipped if no C++ compiler is found.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "firmware" / "aqua_node" / "lib"


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_firmware_native(tmp_path):
    exe = tmp_path / "test_node"
    cmd = [
        "g++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
        "-I", str(LIB / "OfflineBuffer"), "-I", str(LIB / "NodeMath"),
        str(ROOT / "tests" / "firmware" / "test_node.cpp"),
        str(LIB / "OfflineBuffer" / "OfflineBuffer.cpp"),
        str(LIB / "NodeMath" / "NodeMath.cpp"),
        "-o", str(exe),
    ]
    build = subprocess.run(cmd, capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    work = tmp_path / "fs"
    work.mkdir()
    run = subprocess.run([str(exe), str(work)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr + run.stdout
