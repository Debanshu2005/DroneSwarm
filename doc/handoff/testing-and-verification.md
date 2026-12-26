# Handoff: Testing & Verification Guide

## 1. Test Suite Architecture

PhoneOS Swarm features an exhaustive testing framework designed to validate every layer of the operating system—from mathematical formation offsets to network protocol serialization, failsafe triggers, and multi-agent mid-air self-healing.

```mermaid
flowchart TD
    subgraph Suites["Test Suites (1,100+ Tests)"]
        Unit["Unit Tests (Pipeline, Safety, Formation, Serializers)"]
        Coord["Coordination and Healing (Quorum, Anchor, Recovery)"]
        Integration["Swarm Integration and Lifecycle (Multi-Node Live)"]
        Property["Property-Based Testing (Hypothesis)"]
        SimSmoke["AirSim SITL Smoke Tests (Unreal 3D Physics)"]
    end

    subgraph Packages["Mirrored Test Targets"]
        T0["DroneOS/tests/"]
        T1["DroneOS1/tests/"]
        T2["DroneOS2/tests/"]
        T3["DroneOS3/tests/"]
    end

    Unit --> T0
    Coord --> T0
    Coord --> T1
    Coord --> T2
    Coord --> T3
    Integration --> T1
    Integration --> T2
    Integration --> T3
```

---

## 2. Test Execution Commands

### 2.1 Complete Base Test Suites
Run the root and mirrored package suites separately:

```bash
python -m pytest tests/ -q          # 442 passed, 4 skipped
python -m pytest DroneOS/tests -q   # 1,226 passed, 118 skipped
python -m pytest DroneOS1/tests -q  # 181 passed
python -m pytest DroneOS2/tests -q  # 176 passed
python -m pytest DroneOS3/tests -q  # 171 passed
```
*Note: Tests marked `@pytest.mark.integration` or requiring live AirSim instances are automatically skipped when running offline.*

### 2.2 Coordination & Follower Recovery Tests
Run the comprehensive peer recovery test across all four mirrored packages:

```bash
python -m pytest DroneOS/tests/test_follower_recovery.py -v
python -m pytest DroneOS1/tests/test_follower_recovery.py -v
python -m pytest DroneOS2/tests/test_follower_recovery.py -v
python -m pytest DroneOS3/tests/test_follower_recovery.py -v
```

Each suite runs 24 parametrized test cases verifying:
- Active armed follower loss triggers `FORMATION_UPDATE`.
- Advisory mode logs and sends nothing.
- Spacing variations (10.0m, 12.0m, 15.0m, 20.0m).
- Follower loss across `drone2`, `drone3`, and `drone4`.
- Multi-shape cycling (`V` $\rightarrow$ `DIAMOND` $\rightarrow$ `COLUMN`) followed by follower kill.

### 2.3 Swarm Lifecycle & Formation Live Tests
Test multi-node lifecycle and live formation transitions for instances 1–3:

```bash
python -m pytest DroneOS1/tests/test_follower_recovery.py DroneOS1/tests/test_formation_live.py DroneOS1/tests/test_swarm_lifecycle.py -q
python -m pytest DroneOS2/tests/test_follower_recovery.py DroneOS2/tests/test_formation_live.py DroneOS2/tests/test_swarm_lifecycle.py -q
python -m pytest DroneOS3/tests/test_follower_recovery.py DroneOS3/tests/test_formation_live.py DroneOS3/tests/test_swarm_lifecycle.py -q
```

---

## 3. Key Test Categories

| Test Module | Coverage Scope |
|---|---|
| `test_follower_recovery.py` | Follower loss detection, compaction, tail-fill, settle gates, memoization |
| `test_healing_oracle.py` | Mathematical verification of `_evaluate_plan` and `_pair_separation` |
| `test_formation_engine.py` | Geometric offset calculations for all 9 formation shapes |
| `test_flight_pipeline.py` | 10 Hz pipeline determinism, intent priority arbitration, safety clamping |
| `test_safety.py` | Low/critical battery failsafes, link timeout, geofence violations |
| `test_repulsion.py` | Electrostatic dynamic repulsion forces between adjacent aircraft |
| `test_terminal_controller.py`| Natural language command parsing (NLP regex and trajectory generation) |
| `test_messages.py` | Pydantic model serialization, validation, and HMAC signing |
| `test_px4_takeoff_guided_and_arm.py` | ArduCopter GUIDED binding, liftoff/climb monitor, pilot takeover, LAND preemption |
| `test_failure_reason_propagation.py` | Per-command `CommandWriter` exception propagation to `FAILED` lifecycle events |
| `test_camera_photos.py` | Evidence/preview camera photo flow over real relay + GFS |
| `test_perception_pipeline.py` / `test_perception_detector.py` | YOLO26n / ONNX detector wrapper, armed/altitude/tilt gates, temporal confirmation |
| `test_gfs_fusion.py` / `test_peer_exclusion_3d_comprehensive.py` | Multi-drone GFS marker fusion and 3D CPA peer exclusion |

---

## 4. Simulation Smoke Tests

When Microsoft AirSim is running in Unreal Engine, execute the interactive smoke tests:

```bash
# Verify basic AirSim connection and individual drone flight
python scripts/airsim_smoke_test.py --pkg DroneOS --vehicle Drone1

# Test simulated formation flight across all 4 vehicles
python scripts/test_formation_airsim.py

# Test simulated collision avoidance and repulsion in 3D physics
python scripts/test_collision_airsim.py
```

### 4.2 ArduPilot SITL Take-Off Suite (Mission Planner)
> **Simulation Only:** `sim/ardupilot_sitl/configs/` and `scripts/sitl_takeoff_test.py` modify SITL parameters (`SIM_GPS1_ENABLE`) and must **never** be run against a real drone or Raspberry Pi.

See [sim/ardupilot_sitl/README.md](../../sim/ardupilot_sitl/README.md) for the exact Mission Planner, relay (`:8081`), and `DroneOS.main` commands. Running `python scripts/sitl_takeoff_test.py --ws-port 8081` verifies:
- **a (x5):** Arm and take off to 2 m and 10 m with no auto-`LAND`.
- **b (x5):** Arm in `LOITER`, then take off switches cleanly to `GUIDED` with no false pilot takeover.
- **c (x5):** Switching to `LOITER` mid-climb reports `FAILED` pilot takeover with no `LAND` sent.
- **d:** Climb timeout without mode change triggers auto-`LAND`.
- **e:** `LAND` and `RTL` each preempt mid-climb takeoff.
- **f:** With `SIM_GPS1_ENABLE=0` (`gps_valid=False` and `local_pos_valid=False`), takeoff is rejected with `FAILED` carrying the exact `"Cannot takeoff: neither a fresh 3D GPS fix nor a fresh valid local position (EKF) is available."` reason.

---

## 5. Verification Checklist Before Merging
Before submitting any pull request or merging a feature branch:
1. `python -m pytest DroneOS/tests -q` passes 100%.
2. Regression tests pass across `DroneOS1`, `DroneOS2`, and `DroneOS3`.
3. Zero illegal `from DroneOS.` imports exist inside `DroneOS1`, `DroneOS2`, or `DroneOS3`.
4. Working tree is clean (`git status`).

5. **Hardware Verification (Pi / Pixhawk / ArduCopter):**
   - Verify the Pi-to-Pixhawk serial MAVLink heartbeat and configured GCS system ID (`SYSID_MYGCS` vs `FS_GCS_ENABLE`) directly on the flight controller; PhoneOS/relay WebSocket heartbeats do not prove FC MAVLink heartbeat health.
   - Verify `ARM -> TAKEOFF` liftoff/climb confirmation and `LAND`/`RTL` preemption outdoors with props only after pre-arm checks pass.
