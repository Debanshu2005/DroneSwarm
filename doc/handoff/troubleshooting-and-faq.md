# Handoff: Troubleshooting Runbook & FAQ

## 1. Quick Diagnostic Flowchart

```mermaid
flowchart TD
    Issue["Symptom or Failure Reported"] --> CheckType{"What is failing?"}

    CheckType -->|Commands Timeout or No Reply| Zombie["Port Conflict or Stale Process Holding UDP"]
    CheckType -->|Drones Do Not Heal After Loss| Healing["Self-Healing Rejected: NO_PLAN or Settle Gate"]
    CheckType -->|MAVSDK Fails to Connect| Hardware["Serial Port, Baudrate, or Pre-Arm Check"]
    CheckType -->|AirSim Connection Fails| Sim["RPC Port 41451 or settings.json Mismatch"]
    CheckType -->|Mobile GCS Disconnected| Relay["WebSocket Relay Offline or Firewall"]

    Zombie --> FixZombie["Run sim/stop_sim.ps1 or psutil port cleanup"]
    Healing --> FixHealing["Check logs for coord rejection reason and spacing 10m or more"]
    Hardware --> FixHardware["Verify /dev/serial0 permissions and 115200 baud"]
    Sim --> FixSim["Run sim/airsim/validate_settings.py"]
    Relay --> FixRelay["Check relay.py logs and verify ports 8081-8084"]
```

---

## 2. Common Issues & Solutions

### 2.1 "no_reply" / Commands Silently Ignored
- **Symptom:** GCS sends commands (e.g. Arm, Takeoff, Formation), but the drone emits no reply and does not execute.
- **Root Cause:** A stale or orphaned DroneOS or relay process from an earlier test run is still bound to the drone's UDP port (`14550`-`14553`). The new instance fails to bind and never receives traffic.
- **Remedy:**
  - **On Windows:** Run `powershell -ExecutionPolicy Bypass -File sim/stop_sim.ps1`.
  - **On Linux / Raspberry Pi:**
    ```bash
    # Kill any process holding port 14550
    sudo fuser -k 14550/udp
    # Restart the systemd service
    sudo systemctl restart phoneos-drone1
    ```

---

### 2.2 Self-Healing Rejection (`NO_PLAN`)
- **Symptom:** A follower or anchor drone dies, but the surviving swarm logs `NO_PLAN` and does not heal.
- **Diagnostic Check:** Look for `[coord]` log lines in the anchor drone's console:
  1. `[coord] NO_PLAN: min separation X < Y between droneA and droneB`
     - **Cause:** Formation spacing is too small (e.g. $< 10.0\text{ m}$). Collision avoidance guards reject paths that bring surviving aircraft within safety envelopes.
     - **Fix:** Set formation spacing to at least `12.0 m` or `15.0 m`.
  2. `[coord] Reslot cooldown not elapsed (Xs remaining)`
     - **Cause:** A previous heal or formation change happened less than `reslot_cooldown_s` (5.0 s) ago.
     - **Fix:** Settle gates will naturally elapse; wait for stabilization.
  3. `[coord] Quorum is not QUORUM (current: SPLIT_BRAIN_HAZARD)`
     - **Cause:** More than half the cluster is dead (e.g. 2 drones dead in a 4-drone swarm). Healing is intentionally blocked to prevent split-brain collisions.
     - **Fix:** Surviving drones will hover or RTL.
  4. `[coord] Max heals reached (3/3)`
     - **Cause:** Aircraft has already healed 3 times during this battery session.
     - **Fix:** Land or power-cycle the aircraft to reset the session heal counter.
  5. **AirSim kill script timing (`sim\kill_drone.bat <N>`):** Run `sim\kill_drone.bat 3` from a **separate terminal** and confirm `Stopped Drone3 process PID ...` is printed. Wait ~14 s (`dead_missed_beats: 4` + `heal_after_dead_s: 10.0` s) for surviving drones to transition `SUSPECT -> DEAD` and trigger healing.

---

### 2.3 MAVSDK Serial Connection, Pre-Arm & Take-Off Failures
- **Symptom:** `px4_adapter.py` logs `ConnectionRefusedError`, fails during `arm()`/`takeoff()`, or reports `FAILED` during climb.
- **Diagnostic Checklist:**
  1. **Dialout Permissions:** Confirm user `pi` belongs to group `dialout` (`sudo usermod -a -G dialout pi`).
  2. **Baudrate Mismatch:** Confirm `px4_connection_string` in `configs/flight.yaml` matches Pixhawk's serial baudrate (typically `115200` or `921600`).
  3. **ArduPilot GCS Failsafe (`PreArm: GCS failsafe on` / `Arm: GCS failsafe on`):** ArduCopter requires continuous MAVLink heartbeats from the configured `SYSID_MYGCS` when `FS_GCS_ENABLE > 0`. PhoneOS/relay WebSocket heartbeats do not satisfy this check; verify the Pi/GCS MAVLink link and `SYSID_MYGCS` directly on the flight controller.
  4. **No GPS / EKF Local Position Indoors:** `takeoff()` rejects with `"Cannot takeoff: neither a fresh 3D GPS fix nor a fresh valid local position (EKF) is available."` when neither a 3D GPS fix (2D alone is insufficient) nor a valid EKF local position is present.
  5. **Pilot Takeover During Climb:** If the mode changes away from `GUIDED` (`OFFBOARD` in MAVSDK) during climb, DroneOS intentionally stops monitoring without sending `LAND` and reports `FAILED` (`Pilot takeover detected during takeoff`).
  6. **Pixhawk Pre-Arm Sensors:** Ensure compass/accel calibration, GPS lock, and hardware safety switch are satisfied. Inspect `journalctl -u phoneos-drone1 -f` for FC `status_text` messages.

---

### 2.4 AirSim Simulation Connection Issues
- **Symptom:** `AirSimAdapter` logs `Cannot connect to AirSim RPC at 127.0.0.1:41451`.
- **Diagnostic Checklist:**
  1. Ensure the Unreal Engine binary (e.g. `Blocks.exe`) is running and active **before** launching `launch_sim.bat`.
  2. Confirm `settings.json` is located in your Documents folder (`~/Documents/AirSim/settings.json`) and run:
     ```bash
     python sim/airsim/validate_settings.py
     ```
  3. Verify vehicle naming: In `settings.json`, vehicle names must be capitalized (`Drone1`, `Drone2`, `Drone3`, `Drone4`).

---

### 2.5 Mobile GCS Cannot Connect to Relays
- **Symptom:** Status badges on GCS remain gray or red (`DISCONNECTED`).
- **Diagnostic Checklist:**
  1. Confirm the relay process is running:
     ```bash
     # Check listening ports on Windows:
     netstat -ano | findstr "8081"
     # Check on Linux:
     ss -tuln | grep 8081
     ```
  2. **Firewall:** Windows Defender or Linux `ufw` may block incoming connections on ports `8080`-`8084`. Add an inbound rule allowing TCP traffic on these ports.
  3. **Authentication Token:** If `RELAY_AUTH_TOKEN` is set on the companion computer, ensure the same token is entered in **Settings** on the GCS.

---

### 2.6 Garbage Detection & Perception Issues
- **Symptom:** Logs show `perception_status: DISABLED` or `VEHICLE_NOT_ARMED`.
  - **Cause & Fix:** Ensure `DRONEOS_PERCEPTION=1` (or `--perception` on `start_drone*.py`). Perception gates only emit confirmed detections while the vehicle is `ARMED` and within configured altitude/tilt bounds (`configs/perception.yaml`).
- **Symptom:** Local detections appear on one drone, but fused swarm markers are missing on the GCS map.
  - **Cause & Fix:** Confirm `python -m gfs.service` (or `gfs.service` on Pi) is running and its UDP inbox port matches `gfs_port` in `configs/perception.yaml`.
- **Symptom:** Detector fails to initialize on Raspberry Pi.
  - **Cause & Fix:** Verify `models/garbage.pt` (or the configured ONNX model path) exists and `onnxruntime` is installed in `.venv-pi`.

<!-- Author: Debanshu Sarkar (@Debanshu2005) | https://github.com/Debanshu2005/DroneSwarm -->
