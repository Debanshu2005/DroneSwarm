import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

from DroneOS.perception.detector import GarbageDetector
from DroneOS.shared.config.loader import load_yaml_config
from DroneOS.shared.config.models import PerceptionConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_perception_config_has_pi5_load_defaults():
    cfg = PerceptionConfig()
    assert hasattr(cfg, "capture_max_fps")
    assert hasattr(cfg, "onnx_intra_op_threads") and cfg.onnx_intra_op_threads == 2
    hw_cfg = load_yaml_config(REPO_ROOT / "DroneOS" / "configs" / "perception.yaml", PerceptionConfig)
    assert hw_cfg.capture_max_fps == 5.0
    assert hw_cfg.onnx_intra_op_threads == 2


def test_onnx_loads_directly_via_ort_with_threads_even_when_ultralytics_installed(tmp_path: Path):
    fake_onnx = tmp_path / "dummy.onnx"
    fake_onnx.write_bytes(b"fake-onnx")

    fake_ultra = ModuleType("ultralytics")
    fake_yolo = MagicMock(side_effect=AssertionError("Ultralytics YOLO must not be used for .onnx"))
    fake_ultra.YOLO = fake_yolo

    mock_session = MagicMock()
    mock_inp = MagicMock()
    mock_inp.shape = [1, 3, 640, 640]
    mock_session.get_inputs.return_value = [mock_inp]
    mock_meta = MagicMock()
    mock_meta.custom_metadata_map = {}
    mock_session.get_modelmeta.return_value = mock_meta

    det = GarbageDetector(weights_path=str(fake_onnx), device="cpu", onnx_intra_op_threads=2)
    with patch.dict(sys.modules, {"ultralytics": fake_ultra}), \
         patch.object(det, "_enforce_onnx_input_shape"), \
         patch("onnxruntime.InferenceSession", return_value=mock_session) as mock_ort_cls:
        ok = det.load()
        assert ok is True
        fake_yolo.assert_not_called()
        mock_ort_cls.assert_called_once()
        kwargs = mock_ort_cls.call_args.kwargs
        assert "sess_options" in kwargs
        assert kwargs["sess_options"].intra_op_num_threads == 2


def test_install_sh_defaults_edge_on_pi_aarch64():
    content = (REPO_ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "aarch64" in content
    assert "requirements-edge.txt" in content


def test_profile_pi5_load_script_help():
    script = REPO_ROOT / "scripts" / "profile_pi5_load.py"
    assert script.exists(), "scripts/profile_pi5_load.py is missing"
    res = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True)
    assert res.returncode == 0
