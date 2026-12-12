import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_install_sh_syntax_and_hardening():
    script = REPO_ROOT / "deploy" / "install.sh"
    content = script.read_text(encoding="utf-8")

    # No fallback to system python3 and no --upgrade in pip install
    assert "which python3" not in content
    assert "--upgrade" not in content
    assert "import onnxruntime, scipy, websockets" in content
    assert "import picamera2" in content
    assert "exit 1" in content

    git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    bash_exe = str(git_bash) if git_bash.exists() else shutil.which("bash")
    if bash_exe is None:
        pytest.skip("bash not found in PATH")
    res = subprocess.run([bash_exe, "-n", str(script)], capture_output=True, text=True)
    if res.returncode != 0 and "Windows Subsystem for Linux" in (res.stdout + res.stderr).replace("\x00", ""):
        pytest.skip("Only WSL bash stub is installed")
    assert res.returncode == 0, f"bash -n failed: {res.stderr}"
