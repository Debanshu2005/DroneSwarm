from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "unit_name",
    [
        "phoneos-drone.service.template",
        "phoneos-drone1.service",
        "phoneos-drone2.service",
        "phoneos-drone3.service",
        "phoneos-drone4.service",
    ],
)
def test_systemd_units_set_external_relay(unit_name: str):
    content = (REPO_ROOT / "deploy" / unit_name).read_text(encoding="utf-8")
    assert 'Environment="DRONEOS_EXTERNAL_RELAY=1"' in content


@pytest.mark.parametrize("idx", [1, 2, 3, 4])
def test_start_drone_respects_external_relay_env(idx: int, monkeypatch):
    mod = __import__(f"start_drone{idx}")
    monkeypatch.setenv("DRONEOS_EXTERNAL_RELAY", "1")
    monkeypatch.setenv("DRONEOS_PROFILE", "sim")
    monkeypatch.setattr("sys.argv", [f"start_drone{idx}.py"])

    fake_app = MagicMock()
    fake_app.run = MagicMock(return_value=None)
    pkg = "DroneOS" if idx == 1 else f"DroneOS{idx - 1}"

    with patch("subprocess.Popen") as mock_popen, \
         patch("asyncio.run") as mock_asyncio_run, \
         patch(f"{pkg}.main.DroneOSApp", return_value=fake_app):
        mod.main()
        mock_popen.assert_not_called()
        mock_asyncio_run.assert_called_once()
