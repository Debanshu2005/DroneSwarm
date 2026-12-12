from pathlib import Path

import cv2
import pytest

from DroneOS.perception.detector import GarbageDetector, nms_float_xyxy

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_float_nms_keeps_both_boxes_at_iou_05():
    boxes = [
        (10.1, 10.1, 20.6, 20.6),
        (13.6, 10.1, 24.1, 20.6),
    ]
    scores = [0.9, 0.8]
    keep = nms_float_xyxy(boxes, scores, iou_threshold=0.5, conf_threshold=0.25)
    assert keep == [0, 1]


def test_onnx_letterbox_and_nms_parity_with_ultralytics_at_640x479():
    try:
        from ultralytics import YOLO
    except ImportError:
        pytest.skip("ultralytics is not importable in this environment")

    onnx_path = REPO_ROOT / "models" / "garbage.onnx"
    img_path = REPO_ROOT / "assets" / "perception" / "golden" / "uavvaste_1.jpg"
    if not onnx_path.exists() or not img_path.exists():
        pytest.skip("garbage.onnx or golden image missing")

    img = cv2.imread(str(img_path))
    assert img is not None
    # Resize to odd height 640x479 to exercise integer floor vs fractional pad_top
    img_odd = cv2.resize(img, (640, 479), interpolation=cv2.INTER_LINEAR)

    ort_det = GarbageDetector(weights_path=str(onnx_path), confidence=0.55, iou=0.5, device="cpu")
    assert ort_det.load() is True
    ort_boxes = ort_det._sync_predict(img_odd)

    ultra_model = YOLO(str(onnx_path), task="detect")
    ultra_res = ultra_model.predict(img_odd, imgsz=640, conf=0.55, iou=0.5, verbose=False)[0]
    ultra_boxes = ultra_res.boxes.xyxy.cpu().numpy().tolist()

    assert len(ort_boxes) == len(ultra_boxes)
    assert len(ort_boxes) >= 1
    ort_sorted = sorted(ort_boxes, key=lambda d: d.confidence, reverse=True)
    ultra_pairs = sorted(
        zip(ultra_boxes, ultra_res.boxes.conf.cpu().numpy().tolist()),
        key=lambda p: p[1],
        reverse=True,
    )
    for det, (ubox, _uconf) in zip(ort_sorted, ultra_pairs):
        ox1, oy1, ox2, oy2 = det.bbox_xyxy
        ux1, uy1, ux2, uy2 = ubox
        assert abs(ox1 - ux1) <= 0.1
        assert abs(oy1 - uy1) <= 0.1
        assert abs(ox2 - ux2) <= 0.1
        assert abs(oy2 - uy2) <= 0.1
