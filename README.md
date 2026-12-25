<h1 align="center">PhoneOS Swarm</h1>

<p align="center">
  🚁 Scalable, multi-agent drone operating system and rich, responsive mobile ground control station.
</p>

<p align="center">
  <a href="https://github.com/Debanshu2005/DroneSwarm/stargazers"><img src="https://img.shields.io/github/stars/Debanshu2005/DroneSwarm?style=flat-square&label=stars&color=007ec6" alt="Stars"></a>
  <a href="https://github.com/Debanshu2005/DroneSwarm/commits/main"><img src="https://img.shields.io/github/last-commit/Debanshu2005/DroneSwarm?style=flat-square&label=last%20commit&color=007ec6" alt="Last Commit"></a>
  <a href="https://github.com/Debanshu2005/DroneSwarm/blob/main/LICENSE"><img src="https://img.shields.io/github/license/Debanshu2005/DroneSwarm?style=flat-square&label=license&color=007ec6" alt="License"></a>
  <a href="https://github.com/Debanshu2005/DroneSwarm/pulse"><img src="https://img.shields.io/github/commit-activity/m/Debanshu2005/DroneSwarm?style=flat-square&label=commit%20activity&color=007ec6" alt="Commits"></a>
  <a href="https://github.com/Debanshu2005"><img src="https://img.shields.io/github/followers/Debanshu2005?style=flat-square&label=follow&color=ea4335" alt="Follow"></a>
</p>

<p align="center">
  <img src="banner.jpg?v=2" alt="PhoneOS Swarm Preview" width="700" />
</p>

## Mobile App Simulation

The React / Capacitor Ground Control Station (`mobile/`) connects concurrently to all four drone relays over WebSocket (`ws://127.0.0.1:8081`–`8084`) to display live flight telemetry, artificial horizons, command lifecycle stages (`SENDING` → `FC_ACKNOWLEDGED` → `ACCEPTED` / `FAILED`), swarm formation controls, NLP terminal commands, and live garbage-detection map markers with evidence photos. See the [GCS User Guide](doc/guides/gcs-user-guide.md).

https://github.com/user-attachments/assets/426d9305-4a38-4753-a019-aa2a98f3f77d


## AirSim Simulation

Software-In-The-Loop (SITL) 3D physics simulation of the 4-drone swarm (`Drone1`–`Drone4`) in Unreal Engine / Microsoft AirSim (`sim/launch_sim.bat`). Demonstrates coordinated takeoff, multi-shape formation flight (`V`, `DIAMOND`, `COLUMN`, `LINE`, `CIRCLE`, `SQUARE`, `GRID`, `ECHELON`), 3D collision avoidance, and autonomous mid-air self-healing when a drone is killed (`sim/kill_drone.bat`). See the [AirSim Simulation Guide](doc/guides/airsim-simulation-guide.md).

https://github.com/user-attachments/assets/2d395b28-e228-4414-940b-b1ef0afa5692


## Garbage Detection Model

PhoneOS Swarm runs an onboard **YOLO26n** aerial litter detector (`models/garbage.pt`, 2.39M parameters, 121 layers, 5.4 GFLOPs) trained on the **UAVVaste** dataset (772 aerial images, 3,718 `rubbish` annotations; 540 train / 116 val / 116 test) to detect ground waste from UAVs in real time, project detections to WGS84 ground coordinates, and fuse multi-drone sightings via the Global Fusion Service (GFS) onto the Mobile GCS map.

| Metric (`1280×1280` official test split) | Score |
|---|---:|
| **Precision** | **91.84%** |
| **Recall** | **78.50%** |
| **mAP@50** | **83.62%** |
| **mAP@50–95** | **51.30%** |
| **Inference Latency** | **21.4 ms / image** (GTX 1650) |

- **Onboard Perception & Safety Gating:** `PerceptionPipeline` (`DroneOS/perception/`) filters detections with altitude/tilt gates, 3D peer exclusion (preventing neighboring drones from being misclassified as litter), temporal confirmation, and ONNX Runtime edge inference on Raspberry Pi (`DRONEOS_PERCEPTION=1`).
- **Evidence Photos & Swarm Map:** Confirmed detections capture stamped evidence frames and publish deduplicated GPS markers through `relay.py` and GFS to the GCS Map View.
- **Full Details:** See [Aerial Garbage Detection & Swarm Mapping Guide](doc/guides/garbage-detection.md) and [ML Model & Training Pipeline](doc/architecture/ml-model-and-training-pipeline.md).

<p align="center">
  <img width="640" height="360" alt="Onboard garbage detection preview" src="https://github.com/user-attachments/assets/e0555f12-ff9d-403a-b340-f6dd1811f708" />
</p>
<p align="center"><em>Onboard YOLO26n rubbish detection bounding box output.</em></p>

<p align="center">
  <img width="2712" height="1220" alt="Swarm garbage detection and GCS map view" src="https://github.com/user-attachments/assets/79712a78-e35f-41d9-82da-444368882881" />
</p>
<p align="center"><em>End-to-end aerial detection, WGS84 geolocation, and live GCS map visualization.</em></p>



---

> [!TIP]
> 📖 **Comprehensive System Documentation & Handoff**: For in-depth architectural specifications, AirSim simulation guides, Raspberry Pi hardware deployment, configuration references, and engineering handoff runbooks, see the [**doc/ Documentation Directory**](doc/README.md).

---


## 1. Project Overview
PhoneOS Swarm (DroneSwarm) is an advanced, distributed autonomous drone operating and control software platform built for real-world, multi-agent drone operations. It is designed to bridge the gap between high-level swarm intelligence and low-level physical flight execution. By actively decoupling intelligent swarm behaviors from the physical flight controller, PhoneOS Swarm introduces a hardware-agnostic architecture. It leverages native hardware capabilities (Pixhawk/MAVSDK) and simulation environments (AirSim) for flight stability, while running an asynchronous, high-performance node layer on companion computers (like Raspberry Pi) and a rich mobile Ground Control Station (GCS).

## 2. Core Architecture
PhoneOS Swarm utilizes a clear separation of concerns, routing human or autonomous commands through a fast UDP-to-WebSocket relay, into a safety-checked OS environment (DroneOS), and finally to the flight controller.

```mermaid
flowchart TD
    subgraph GCS_Cluster["Ground Control Station"]
        GCS["Mobile App - React / Capacitor"]
    end

    subgraph Net_Bridge["Network Bridge"]
        Relay["Relay Server - relay.py"]
    end

    subgraph D1_Node["Drone 1 Node"]
        OS1["DroneOS Core 1"]
        MAV1["MAVSDK Server 1"]
        FC1["PX4 FC 1"]
    end
    
    subgraph D2_Node["Drone 2 Node"]
        OS2["DroneOS Core 2"]
        MAV2["MAVSDK Server 2"]
        FC2["PX4 FC 2"]
    end

    GCS <-->|WebSocket 8080| Relay
    GCS <-->|WebSocket 8081| Relay
    
    Relay <-->|UDP 14550| OS1
    Relay <-->|UDP 14551| OS2
    
    OS1 <-->|P2P UDP Mesh| OS2

    OS1 <-->|gRPC| MAV1
    MAV1 <-->|Serial| FC1
    
    OS2 <-->|gRPC| MAV2
    MAV2 <-->|Serial| FC2
```

## 3. Repository Structure
```text
PhoneOS_Swarm/
├── README.md               # Project documentation
├── DroneOS1/               # DroneOS instance for Drone 1
├── DroneOS2/               # DroneOS instance for Drone 2
├── DroneOS3/               # DroneOS instance for Drone 3
├── DroneOS/                # Base DroneOS core components
│   ├── adapters/           # Hardware abstraction layer (PX4, AirSim)
│   ├── configs/            # YAML configuration files
│   ├── core/               # Core flight, safety, mission, and swarm logic
│   ├── perception/         # ONNX/YOLO garbage detection, geolocation, tracking, camera stills
│   ├── shared/             # Shared protocols, networking, and message definitions
│   └── tests/              # Unit and integration tests for DroneOS
├── deploy/                 # Systemd services (drone, relay, GFS) and install.sh
├── gfs/                    # Global Fusion Service (SQLite outbox, multi-drone marker fusion)
├── mobile/                 # React/Capacitor mobile application (PhoneOS GCS)
├── relay/                  # UDP-to-WebSocket bridge for GCS communication
├── scripts/                # Sim launcher, perception parity, profiling, and validation scripts
└── start_drone*.py         # Lifecycle managers for specific drone nodes
```

## 4. System Components

### DroneOS
DroneOS runs on the companion computer and acts as the brain of the drone.
* **Flight Controller Adapter:** Translates high-level actions into hardware-specific API calls (`px4_adapter.py` for MAVSDK, `airsim_adapter.py` for Unreal Engine simulation).
* **Command Handler / Flight Pipeline:** Receives and routes incoming network commands to appropriate subsystems, prioritizing intents based on source.
* **Flight Manager:** Manages basic flight behaviors (Arm, Disarm, Takeoff, Land, RTL, Move).
* **Safety System:** Enforces connection timeouts, battery critical levels, and applies horizontal/vertical safety velocity limits.
* **Mission Manager:** Handles the storage, progression, and execution of complex multi-waypoint missions.
* **Swarm Management:** Manages peer discovery and heartbeats for multi-drone operations (supporting up to 4 drones natively).
* **Decision Engine:** Periodically evaluates telemetry and swarm state to make autonomous movement decisions.
* **Perception Subsystem:** Non-blocking aerial garbage detector (`models/garbage.onnx` via pure ONNX Runtime on Raspberry Pi 5, or `models/garbage.pt` via Ultralytics on GPU/desktop) with flat-ground WGS84 geolocation, nadir expected-shift vehicle-artifact rejection, session-scoped track aggregation (`droneN-sX-gYYYY`), and bounded detection stills + on-demand ~3 fps live camera preview (`camera_photos.py`). See [Garbage Detection Guide](doc/guides/garbage-detection.md).
* **Global Fusion Service (`gfs/`):** Runs on every Pi (`phoneos-gfs.service`) and in simulation (`start_drone1.py`), ingesting drone detections on UDP `41458`, fusing multi-drone sightings into `G-` markers (`SINGLE_DRONE` remains `PROVISIONAL`; two distinct drones promote to `CONFIRMED`), and delivering monotonic `event_seq`-ordered updates to the relay.

### Mobile App (Ground Control Station)
The PhoneOS GCS is a responsive React-based ground control station.
* Connects to multiple drones via WebSocket through `relay.py` with automatic primary-relay GFS failover and snapshot reconciliation.
* Provides a multi-drone dashboard with live synchronized telemetry (`LIVE` / `STALE` / `OFFLINE` freshness), map view with quadcopter markers and garbage marker popups, and **Flight Control** (`CAMERA · <droneId>` live preview & stills).
* Supports **Simulation Mode** (`<PC_LAN_IP>:8081-8084`) separately from demo mode.

## 5. Flight Controller Integration
PhoneOS Swarm uses the Adapter Pattern to interface with flight controllers.
* **PX4 Adapter:** Utilizes MAVSDK to connect to Pixhawk hardware via serial/USB. Subscribes asynchronously to telemetry streams and translates flight commands.
* **AirSim Adapter:** Enables full 3D Unreal Engine simulation testing using AirSim, seamlessly falling back to SITL when real hardware isn't present.
* **Safety Authority:** SwarmOS respects the native flight-controller safety authority. It does not bypass Pixhawk's native safety mechanisms.

## 6. Command Pipeline
Commands flow through a strict, serialized pipeline (`flight_pipeline.py`) ensuring that only valid, safe actions reach the hardware.

```mermaid
sequenceDiagram
    participant Operator as Ground Station
    participant Relay as UDP Relay
    participant State as FlightStateStore
    participant Arbiter as Arbiter
    participant Safety as SafetyFilter
    participant Writer as CommandWriter
    participant FC as Flight Controller

    Operator->>Relay: Send MOVE Command (WebSocket)
    Relay->>State: Forward Command (UDP)
    State->>State: Store in Active Intents
    loop Flight Pipeline (10Hz)
        State->>Arbiter: get_intents()
        Arbiter->>Arbiter: Prioritize (Safety > Manual > Mission)
        Arbiter-->>Safety: winning_intent
        Safety->>Safety: Clamp velocities to safety_limits
        Safety-->>Writer: safe_intent
        Writer->>FC: Execute via MAVSDK/AirSim
        FC-->>Writer: Return execution result
    end
```

* **Supported Actions:** ARM, DISARM, TAKEOFF, LAND, RTL, HOVER, MOVE_VELOCITY, GOTO.
* **Terminal Controller:** A built-in NLP-like terminal controller allows parsing of human-readable commands.

### NLP Terminal Commands Reference

The NLP terminal accepts natural English language or compact forms. **Note:** when taking off or maneuvering near the ground, specify an altitude to avoid safety guard rejections. When assembling a swarm formation, the minimum allowed spacing is `12m` due to collision avoidance safety guards.

**Natural English Examples:**
* `take off to 3 meters, hover for two seconds, and land`
* `fly in a 10 meter radius circle at 5 meter altitude`
* `do a 10 meter square search pattern at 3 meters`
* `fly a triangle with 6 meter sides at 3 meters`
* `fly a figure eight size 5 at 3 meters`
* `go 10 meters north and 5 meters east at 3 meters altitude`
* `move 5 meters forward and 2 meters up`
* `go 5 meters high`
* `hold position`
* `switch mode to guided`
* `land now`
* `return to launch`

**Swarm Formation Commands:**
* `formation V spacing 15m`
* `formation circle spacing 12m`
* `formation line spacing 15m`
* `form diamond spacing 20m`

*(Note: Supported formation shapes include `v`, `circle`, `square`, `line`, `column`, `wedge`, `echelon_left`, `echelon_right`, `diamond`, and `grid`)*

**Compact Command Forms:**
* `takeoff h=3 hover_s=2`
* `circle r=10 h=5 n=36`
* `square size=10 h=3 passes=4`
* `triangle size=6 h=3`
* `grid size=10 h=3 passes=4`
* `spiral size=10 h=3 turns=3`
* `figure-8 size=5 h=3`
* `goto x=10 y=5 h=3`
* `climb 2 | descend 1 | lower 50cm`
* `mode guided | mode alt_hold`
* `hold | land | rtl`

## 7. Safety Architecture
Safety is handled in complementary layers:
* **Connection Heartbeats:** Loss of heartbeat triggers an automatic RTL or Land depending on altitude.
* **Battery Failsafes:** Critical and Low battery failovers built into the HealthMonitor.
* **Velocity Clamping:** Software safety filters cap horizontal and vertical velocities before they reach the flight controller.

## 8. ARM / TAKEOFF Safety Workflow
A strict distinction is maintained between Arming and Taking off:
* **ARM:** Evaluates native pre-arm checks. Physical arm confirmation must be received via telemetry before flight.
* **TAKEOFF:** Implicitly requires the drone to be armed first. Sets takeoff altitude and issues command to FC.

## 9. Telemetry Pipeline
Telemetry is continuously streamed from the flight controller to the network via a high-performance UDP/WebSocket Relay.
* **Pipeline:** Flight Controller -> Adapter -> DroneOS Core -> UDP Broadcast -> Relay -> WebSocket -> Mobile GCS.
* **Fields Supported:** Latitude, Longitude, Altitude, Velocity, Battery Level, Flight Mode, Armed State, etc.

## 10. Mission System
Supports distributed mission workflows:
* **Upload & Management:** JSON-based mission plans are transmitted to the drone and stored locally. Operators can start, stop, pause, and resume execution dynamically.

## 11. Swarm System
Built for multi-drone coordination (up to 4 drones natively):

```mermaid
flowchart LR
    subgraph SwarmNet["Swarm Network"]
        D1["Drone 1"]
        D2["Drone 2"]
        D3["Drone 3"]
    end

    D1 <-->|Heartbeats and Telemetry| D2
    D2 <-->|Heartbeats and Telemetry| D3
    D3 <-->|Heartbeats and Telemetry| D1
    
    D1 -.->|DroneJoinMessage| D2
    D2 -.->|SwarmStateMessage| D1
```

* **Peer-to-Peer Tracking:** Drones exchange heartbeats, telemetry, and future intents to maintain situational awareness.
* **Collision Avoidance:** Subsystems in the decision engine prevent physical overlaps during dynamic routing.

## 12. Ground Station (Mobile App)
The modern Node.js/React application provides a comprehensive UI:
* **Multi-Drone Dashboard:** Live readouts of altitude, speed, battery, and attitude for up to 4 drones.
* **WebSockets Integration:** High-frequency, low-latency updates via the custom Python relay.

## 13. Communication Architecture
* **Drone-to-Drone:** Fast, lightweight asynchronous UDP stack (ports 14550-14555).
* **Drone-to-GCS:** UDP-to-WebSocket bridge (ports 8080-8083).
* **Serialization:** JSON-based serialization via Pydantic schemas.

## 14. Error Handling
* **Command Validation:** Incoming network messages are strictly validated.
* **Hardware Rejections:** Exceptions from MAVSDK are caught, logged, and prevented from crashing the system.

## 15. Configuration
Configuration is managed via structured YAML files:
* Ensure `adapter_type` (e.g., `"airsim"` or `"px4"`) is correctly set in `configs/flight.yaml` files based on your environment.

## 16. Installation
For a Raspberry Pi (or Linux) setup:

```bash
# Clone the repository
git clone https://github.com/Debanshu2005/DroneSwarm.git
cd DroneSwarm

# Create the Pi virtual environment first (required by install.sh)
python3 -m venv .venv-pi

# Install edge dependencies (auto-detected on aarch64/Pi) and enable drone, relay, and GFS systemd services
./deploy/install.sh 1
```

## 17. Running the System

### Running a Drone Node
Each drone in the swarm uses its own startup script to boot MAVSDK, the Relay, and DroneOS core.
```bash
# Example for Drone 1
python start_drone1.py
```

### Running the Mobile App (GCS)
```bash
cd mobile
npm install
npm run dev
```
Once running, go to **Settings > Multi-Drone Connections** and add your drones' IP addresses on their respective WebSocket ports (e.g., 8080, 8081, 8082, 8083).

### Building the Android APK
```bash
cd mobile
npm run build
npx cap sync android
cd android
./gradlew assembleDebug
```
The resulting APK will be at `mobile/android/app/build/outputs/apk/debug/app-debug.apk`.

### Running in Simulation (AirSim)
1. Download and run an AirSim environment (`127.0.0.1:41451`).
2. Copy the settings: `cp scripts/airsim_settings_example.json ~/Documents/AirSim/settings.json` (on Windows).
3. Launch all 4 simulated drones, relays (`8081`–`8084`), and GFS (`start_drone1.py` spawns `gfs.service` targeting `127.0.0.1:14650`):
```bash
python scripts/run_sim_swarm.py
```
4. In the mobile/web app, tap **Simulation Mode** (using `127.0.0.1` on the same PC, or your PC's LAN IP from a phone) to connect `8081`–`8084`.
5. For a single-drone smoke test:
```bash
python scripts/airsim_smoke_test.py --pkg DroneOS --vehicle Drone1
```

## 18. Hardware Setup
* **Companion Computer:** Raspberry Pi or similar Linux SBC.
* **Flight Controller:** Pixhawk running PX4 firmware.
* **Connection:** Serial telemetry link between Pi and Pixhawk.

## 19. ⚠️ SAFETY WARNING
* Remove propellers during all software, networking, and hardware integration testing.
* Never test autonomous flight in unsafe areas. Obey all local aviation regulations.
* Never attempt to bypass flight-controller safety checks. DroneOS is an intelligence layer, not a replacement for a certified flight controller.

## 20. Testing
Swarm logic and adapter unit tests can be found in the `/tests/` directories.
* Real-flight swarm behavior requires physical validation and tuning.

## 21. Current Status
| Component | Status |
|---|---|
| DroneOS Architecture | Implemented |
| PX4/MAVSDK Integration | Implemented (with position fallback for `gps_valid`) |
| AirSim Integration | Implemented (4-drone formation & perception validated) |
| Telemetry & Command Pipeline | Implemented |
| Garbage Detection & GFS Fusion | Implemented (ONNX Runtime edge + GFS multi-drone confirmation) |
| Live Camera Preview & Detection Stills | Implemented (`camera_photos.py` + app viewer) |
| React Mobile GCS & Android APK | Implemented |
| Swarm Communication | Implemented |
| Hardware Validation | Verified single-drone flight, camera, and GFS on RPi 5; multi-drone field flight pending |

## 22. Known Limitations
* Real-flight swarm behavior requires physical validation and tuning.
* GPS data is unavailable indoors; AirSim is recommended for indoor simulated swarm testing.

## 23. Development Principles
* **Separation of Concerns:** Mobile UI, Networking relay, OS logic, and Hardware adapters are isolated.
* **Adapter Pattern:** The `IFlightController` interface ensures DroneOS can swap out PX4 for AirSim seamlessly.

## 24. Future Roadmap
* **Planned:** Integration of advanced visual odometry or RTK GPS for precision swarm formations.
* **Planned:** Decentralized leaderless consensus algorithms for swarm obstacle avoidance.
* **Planned:** Enhanced iOS build support for the Capacitor mobile app.

## 25. Contributing
1. Fork the repository
2. Create your feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request

## 26. License
This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## 27. Author / Repository
Repository: [https://github.com/Debanshu2005/DroneSwarm](https://github.com/Debanshu2005/DroneSwarm)
