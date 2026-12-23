# ArduPilot SITL Setup (Mission Planner)

> **WARNING — SIMULATION ONLY:**
> These configs are for **ArduPilot SITL simulation only**.
> `scripts/sitl_takeoff_test.py` modifies vehicle parameters over MAVLink (`SIM_GPS1_ENABLE`) and sends automated arm/takeoff/land/RTL commands. **Never run these configs or `scripts/sitl_takeoff_test.py` against a real drone or Raspberry Pi.**

## Exact Commands Used

1. Start Mission Planner's built-in ArduCopter simulator on this PC (exposes MAVLink TCP `127.0.0.1:5762` for MAVSDK and `127.0.0.1:5763` for pymavlink).

2. Start the relay on WebSocket port `8081` (using UDP `14660` <-> `14560` to match `sim/ardupilot_sitl/configs/network.yaml`):
   ```powershell
   python relay/relay.py --ws-host 127.0.0.1 --ws-port 8081 --udp-bind-host 127.0.0.1 --udp-bind-port 14660 --udp-target-host 127.0.0.1 --udp-target-port 14560 --udp-target drone1=127.0.0.1:14560 --relay-ack-db data/relay_acks_sitl.db
   ```

3. Start `DroneOS.main` with the SITL configs (hardware adapter profile, perception disabled):
   ```powershell
   $env:DRONEOS_PROFILE="hw"; $env:DRONEOS_PERCEPTION="0"; python -m DroneOS.main sim/ardupilot_sitl/configs
   ```

4. Run the SITL takeoff test suite (`a` through `f`):
   ```powershell
   python scripts/sitl_takeoff_test.py --ws-port 8081
   ```
