"""Bounded still images shared between perception and the local relay."""

import base64
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time


MAX_JPEG_BYTES = 120_000
MAX_PHOTOS_PER_DRONE = 128
PREVIEW_INTERVAL_NS = 333_333_334
PREVIEW_JPEG_BYTES = 45_000
_KEY = re.compile(r"[A-Za-z0-9_-]{1,96}")


class CameraPhotos:
    def __init__(self, drone_id):
        if not isinstance(drone_id, str) or not _KEY.fullmatch(drone_id):
            raise ValueError("Invalid camera drone ID")
        self.directory = Path(os.environ.get("DRONEOS_CAMERA_DIR", "data/camera")) / drone_id
        self.presence = self.directory / "online"
        self.request = self.directory / "preview.request"

    def photo_path(self, track_id):
        if not isinstance(track_id, str) or not _KEY.fullmatch(track_id):
            raise ValueError("Invalid camera track ID")
        return self.directory / f"track-{track_id}.json"

    @staticmethod
    def read(path):
        try:
            with path.open("rb") as src:
                data = src.read(MAX_JPEG_BYTES * 2 + 1)
            if len(data) <= MAX_JPEG_BYTES * 2:
                return json.loads(data)
        except (OSError, ValueError):
            pass
        return None

    def announce(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        self.presence.touch()

    def request_preview(self):
        if time.time() - self.presence.stat().st_mtime > 30:
            raise FileNotFoundError("Camera is offline")
        token = time.time_ns() // PREVIEW_INTERVAL_NS
        if self.preview_request_token() != token:
            self.request.touch()
        return token

    def preview_request_token(self):
        # All relays sharing this camera coalesce requests in the same time slot.
        try:
            return self.request.stat().st_mtime_ns // PREVIEW_INTERVAL_NS
        except FileNotFoundError:
            return None

    def write(self, path, frame, *, box=None, confidence=None, preview_token=None):
        import cv2

        image = frame.image
        h, w = image.shape[:2]
        preview = preview_token is not None
        max_side = 480 if preview else 640
        jpeg_limit = PREVIEW_JPEG_BYTES if preview else MAX_JPEG_BYTES
        scale = min(1.0, max_side / max(w, h))
        if scale < 1.0:
            image = cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        elif box is not None:
            image = image.copy()
        if box is not None:
            x1, y1, x2, y2 = (round(p * scale) for p in box)
            cv2.rectangle(image, (x1, y1), (x2, y2), (0, 225, 255), 2)
        for quality in ((65, 45, 30) if preview else (78, 55, 35)):
            ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
            if ok and encoded.nbytes <= jpeg_limit:
                break
        else:
            return
        payload = {
            "jpeg": base64.b64encode(encoded).decode("ascii"),
            "captured_at_ms": round(frame.timestamp * 1000),
            "confidence": confidence,
            "preview_token": preview_token,
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as dest:
            temp = Path(dest.name)
            try:
                json.dump(payload, dest)
                dest.close()
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)

    def save_detections(self, samples):
        for track_id, frame, box, confidence in samples:
            path = self.photo_path(track_id)
            best = self.read(path)
            if not best or confidence > best["confidence"]:
                self.write(path, frame, box=box, confidence=confidence)
        photos = sorted(self.directory.glob("track-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in photos[MAX_PHOTOS_PER_DRONE:]:
            path.unlink(missing_ok=True)
