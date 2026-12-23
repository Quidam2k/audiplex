"""#8580: the Android build refuses to package an app whose versionCode is not higher than what the server hands out.

Runs the real Gradle file with --dry-run (nothing is built), so it is opt-in: AUDIPLEX_GRADLE_TESTS=1.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ANDROID = Path(__file__).resolve().parents[2] / "android"
CODE = int(re.search(r"versionCode = (\d+)", (ANDROID / "app" / "build.gradle.kts").read_text(encoding="utf-8"))[1])
pytestmark = pytest.mark.skipif(os.environ.get("AUDIPLEX_GRADLE_TESTS") != "1", reason="starts Gradle; set AUDIPLEX_GRADLE_TESTS=1")


def gradle(task, *args):
    exe = str(ANDROID / ("gradlew.bat" if os.name == "nt" else "gradlew"))
    env = {k: v for k, v in os.environ.items() if k != "AUDIPLEX_SERVED_APK_DIR"}
    r = subprocess.run([exe, task, "--dry-run", "--no-daemon", *args], cwd=ANDROID, env=env,
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
    return r.returncode, r.stdout + r.stderr


def served(tmp_path, code):
    (tmp_path / "output-metadata.json").write_text(json.dumps({"elements": [{"versionCode": code, "versionName": "x"}]}))
    return f"-Paudiplex.servedApkDir={tmp_path}"


def test_the_same_code_stops_and_says_what_to_run(tmp_path):
    rc, out = gradle(":app:assembleDebug", served(tmp_path, CODE))
    assert rc and "Bump first" in out and "bump_android_version.py phone --root" in out


def test_a_higher_code_passes(tmp_path):
    rc, out = gradle(":app:assembleDebug", served(tmp_path, CODE - 1))
    assert rc == 0, out[-1500:]


def test_a_package_must_say_what_is_served():
    rc, out = gradle(":app:assembleDebug")
    assert rc and "audiplex.servedApkDir" in out


def test_unit_tests_are_never_stopped(tmp_path):
    rc, out = gradle(":app:testDebugUnitTest", served(tmp_path, CODE))
    assert rc == 0, out[-1500:]
