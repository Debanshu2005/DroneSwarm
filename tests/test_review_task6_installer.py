import os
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
    assert "from picamera2 import Picamera2" in content
    assert "exit 1" in content

    git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    bash_exe = str(git_bash) if git_bash.exists() else shutil.which("bash")
    if bash_exe is None:
        pytest.skip("bash not found in PATH")
    res = subprocess.run([bash_exe, "-n", str(script)], capture_output=True, text=True)
    if res.returncode != 0 and "Windows Subsystem for Linux" in (res.stdout + res.stderr).replace("\x00", ""):
        pytest.skip("Only WSL bash stub is installed")
    assert res.returncode == 0, f"bash -n failed: {res.stderr}"


@pytest.mark.parametrize("fail_camera_import", [False, True])
def test_fresh_camera_install_checks_dependencies_before_enabling_units(tmp_path, fail_camera_import):
    git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    bash_exe = str(git_bash) if git_bash.exists() else shutil.which("bash")
    if bash_exe is None:
        pytest.skip("bash not found in PATH")
    probe = subprocess.run([bash_exe, "-c", "true"], capture_output=True, text=True)
    if probe.returncode != 0 and "Windows Subsystem for Linux" in (probe.stdout + probe.stderr).replace("\x00", ""):
        pytest.skip("Only WSL bash stub is installed")
    assert probe.returncode == 0, probe.stderr

    deploy = tmp_path / "deploy"
    deploy.mkdir()
    for name in ("install.sh", "phoneos-drone.service.template", "phoneos-drone1.service"):
        shutil.copyfile(REPO_ROOT / "deploy" / name, deploy / name)
    (tmp_path / "start_drone1.py").touch()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scripts = {
        "sudo": """#!/bin/bash
echo "sudo $*" >> commands.log
if [ "$1" = tee ]; then
    cat > "$(basename "$2")"
fi
""",
        "python3": """#!/bin/bash
echo "python3 $*" >> commands.log
if [ "$1" = -c ]; then
    exit 1
fi
if [ "$*" != "-m venv --system-site-packages $PWD/.venv-pi" ]; then
    exit 2
fi
mkdir -p "$PWD/.venv-pi/bin"
cp bin/service-python "$PWD/.venv-pi/bin/python"
chmod +x "$PWD/.venv-pi/bin/python"
""",
        "service-python": """#!/bin/bash
echo "service-python $*" >> commands.log
if [ "$*" = "-c from picamera2 import Picamera2" ] && [ "$FAIL_CAMERA_IMPORT" = 1 ]; then
    exit 1
fi
""",
    }
    for name, content in scripts.items():
        (bin_dir / name).write_text(content, encoding="utf-8", newline="\n")
    env = os.environ.copy()
    env.pop("DRONEOS_PERCEPTION_SOURCE", None)
    env["FAIL_CAMERA_IMPORT"] = str(int(fail_camera_import))
    result = subprocess.run(
        [bash_exe, "-c", 'chmod +x bin/* && export PATH="$PWD/bin:$PATH" && bash deploy/install.sh 1 --edge'],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    commands = (tmp_path / "commands.log").read_text(encoding="utf-8")
    assert "sudo apt-get install -y --no-install-recommends python3-venv python3-picamera2" in commands
    assert "python3 -m venv --system-site-packages" in commands
    assert "service-python -m pip install -r" in commands
    assert "service-python -c from picamera2 import Picamera2" in commands
    if fail_camera_import:
        assert result.returncode == 1
        assert "Picamera2 import failed" in result.stdout
        assert "sudo systemctl" not in commands
        assert "sudo tee" not in commands
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        unit = (tmp_path / "phoneos-drone1.service").read_text(encoding="utf-8")
        assert 'Environment="DRONEOS_PERCEPTION_SOURCE=picamera2"' in unit
        assert "/.venv-pi/bin/python start_drone1.py" in unit
        assert "sudo systemctl enable phoneos-gfs.service" in commands
