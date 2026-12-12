"""15-minute Raspberry Pi 5 resource profiling script for ONNX perception.

Runs GarbageDetector directly via ONNX Runtime with bounded intra-op threads
at a configurable FPS (default 1.0 fps) for --duration seconds (default 900s / 15m),
recording CPU usage, RSS memory, SoC temperature, throttle flags, and inference latency.
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from DroneOS.perception.detector import GarbageDetector


def read_pi_thermals():
    temp_c = None
    throttled = None
    thermal_path = Path("/sys/class/thermal/thermal_zone0/temp")
    if thermal_path.exists():
        try:
            temp_c = round(int(thermal_path.read_text().strip()) / 1000.0, 2)
        except Exception:
            pass
    try:
        out = subprocess.check_output(["vcgencmd", "get_throttled"], text=True, timeout=2.0).strip()
        throttled = out
    except Exception:
        pass
    return temp_c, throttled


def read_rss_mb():
    try:
        import psutil
        return round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 2)
    except Exception:
        status_path = Path("/proc/self/status")
        if status_path.exists():
            for line in status_path.read_text().splitlines():
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 2)
    return None


def main():
    parser = argparse.ArgumentParser(description="Profile Pi 5 load for PhoneOS ONNX perception")
    parser.add_argument("--weights", default=str(REPO_ROOT / "models" / "garbage.onnx"))
    parser.add_argument("--duration", type=float, default=900.0, help="Duration in seconds (default: 900 = 15 min)")
    parser.add_argument("--fps", type=float, default=1.0, help="Target inference rate (default: 1.0 fps)")
    parser.add_argument("--threads", type=int, default=2, help="ONNX intra_op_num_threads (default: 2)")
    parser.add_argument("--image", default=str(REPO_ROOT / "assets" / "perception" / "golden" / "uavvaste_1.jpg"))
    parser.add_argument("--output", default=str(REPO_ROOT / "scratch" / "pi5_15min_load_profile.json"))
    args = parser.parse_args()

    det = GarbageDetector(
        weights_path=args.weights,
        device="cpu",
        confidence=0.55,
        onnx_intra_op_threads=args.threads,
    )
    if not det.load():
        raise RuntimeError(f"Failed to load detector from {args.weights}")

    img_path = Path(args.image)
    if img_path.exists():
        frame = cv2.imread(str(img_path))
    else:
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)

    det.warmup(iterations=3)

    samples = []
    latencies_ms = []
    period_s = 1.0 / max(0.1, args.fps)
    start_wall = time.monotonic()
    prev_cpu = time.process_time()
    prev_wall = start_wall

    while (time.monotonic() - start_wall) < args.duration:
        t0 = time.monotonic()
        _ = det.detect(frame)
        dt_ms = (time.monotonic() - t0) * 1000.0
        latencies_ms.append(round(dt_ms, 2))

        now_wall = time.monotonic()
        now_cpu = time.process_time()
        cpu_pct = round(((now_cpu - prev_cpu) / max(1e-6, now_wall - prev_wall)) * 100.0, 2)
        prev_cpu, prev_wall = now_cpu, now_wall

        if len(latencies_ms) % max(1, int(round(args.fps * 10))) == 0:
            temp_c, throttled = read_pi_thermals()
            rss_mb = read_rss_mb()
            sample = {
                "elapsed_s": round(now_wall - start_wall, 1),
                "cpu_pct_single_core_equiv": cpu_pct,
                "rss_mb": rss_mb,
                "temp_c": temp_c,
                "throttled": throttled,
                "last_inf_ms": round(dt_ms, 2),
            }
            samples.append(sample)
            print(f"[{sample['elapsed_s']:6.1f}s] cpu={cpu_pct:5.1f}% rss={rss_mb}MB temp={temp_c}C inf={dt_ms:6.2f}ms")

        sleep_s = period_s - (time.monotonic() - t0)
        if sleep_s > 0:
            time.sleep(sleep_s)

    lat_sorted = sorted(latencies_ms)
    n = len(lat_sorted)
    report = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "weights": args.weights,
        "threads": args.threads,
        "target_fps": args.fps,
        "duration_s": round(time.monotonic() - start_wall, 2),
        "frames": n,
        "latency_ms": {
            "mean": round(sum(lat_sorted) / max(1, n), 2),
            "p50": lat_sorted[n // 2] if n else 0.0,
            "p95": lat_sorted[min(n - 1, int(n * 0.95))] if n else 0.0,
        },
        "samples": samples,
    }
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Saved profile report to {out_path}")


if __name__ == "__main__":
    main()
