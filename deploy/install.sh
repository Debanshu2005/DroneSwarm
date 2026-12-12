#!/bin/bash
set -eo pipefail

echo "======================================"
echo "PhoneOS Swarm RPi 5 Deploy & Autostart"
echo "======================================"

if [ -z "$1" ]; then
    echo "Usage: ./deploy/install.sh <DRONE_NUMBER>"
    echo "Example: ./deploy/install.sh 1"
    exit 1
fi

DRONE_NUM=$1
CURRENT_USER=$(whoami)
WORK_DIR=$(pwd)
TEMPLATE_FILE="deploy/phoneos-drone.service.template"
TARGET_SERVICE="/etc/systemd/system/phoneos-drone${DRONE_NUM}.service"

if [ ! -f "$TEMPLATE_FILE" ]; then
    echo "Error: $TEMPLATE_FILE not found."
    exit 1
fi

START_SCRIPT="start_drone${DRONE_NUM}.py"
if [ ! -f "$WORK_DIR/$START_SCRIPT" ]; then
    echo "Error: $START_SCRIPT not found in $WORK_DIR. Please specify drone number 1-4."
    exit 1
fi

CAMERA_SOURCE=${DRONEOS_PERCEPTION_SOURCE:-opencv}
if [ -z "${DRONEOS_PERCEPTION_SOURCE:-}" ] && grep -q 'DRONEOS_PERCEPTION_SOURCE=picamera2' "deploy/phoneos-drone${DRONE_NUM}.service" 2>/dev/null; then
    CAMERA_SOURCE=picamera2
fi
case "$CAMERA_SOURCE" in
    opencv|picamera2|airsim|folder) ;;
    *) echo "Error: Unknown perception source '$CAMERA_SOURCE'."; exit 1 ;;
esac

VENV_DIR=""
for candidate in .venv-pi venv .venv; do
    if [ -x "$WORK_DIR/$candidate/bin/python" ]; then
        VENV_DIR="$WORK_DIR/$candidate"
        break
    fi
done

SYSTEM_PACKAGES=()
if [ -z "$VENV_DIR" ]; then
    SYSTEM_PACKAGES+=(python3-venv)
fi
if [ "$CAMERA_SOURCE" = "picamera2" ] && ! python3 -c 'from picamera2 import Picamera2' 2>/dev/null; then
    SYSTEM_PACKAGES+=(python3-picamera2)
fi
if [ "${#SYSTEM_PACKAGES[@]}" -gt 0 ]; then
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends "${SYSTEM_PACKAGES[@]}"
fi

if [ -z "$VENV_DIR" ]; then
    VENV_DIR="$WORK_DIR/.venv-pi"
    if [ "$CAMERA_SOURCE" = "picamera2" ]; then
        python3 -m venv --system-site-packages "$VENV_DIR"
    else
        python3 -m venv "$VENV_DIR"
    fi
elif [ "$CAMERA_SOURCE" = "picamera2" ] && ! "$VENV_DIR/bin/python" -c 'from picamera2 import Picamera2' 2>/dev/null; then
    # Keep an existing isolated environment intact when the camera needs system packages.
    VENV_DIR="$WORK_DIR/.venv-pi-camera"
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        sudo apt-get install -y --no-install-recommends python3-venv
        python3 -m venv --system-site-packages "$VENV_DIR"
    fi
fi
VENV_PYTHON="$VENV_DIR/bin/python"

echo "Configuration:"
echo "  Drone Number:       $DRONE_NUM"
echo "  User:               $CURRENT_USER"
echo "  Working Directory:  $WORK_DIR"
echo "  Python Interpreter: $VENV_PYTHON"
echo "  Start Script:       $START_SCRIPT"
echo "  Target Unit File:   $TARGET_SERVICE"
echo ""

# Ensure user is in dialout (serial/MAVLink) and video (camera/V4L2) groups
echo "Configuring hardware device permissions (dialout, video)..."
sudo usermod -a -G dialout,video "$CURRENT_USER" || true

# Install dependencies in the service virtual environment
echo "Installing and updating Python dependencies..."
ARCH=$(uname -m 2>/dev/null || echo "")
IS_PI=false
if [ "$ARCH" = "aarch64" ] || grep -qi "raspberry pi" /proc/device-tree/model 2>/dev/null; then
    IS_PI=true
fi

if [ "$2" = "--full" ] || [ "$2" = "full" ]; then
    USE_EDGE=false
elif [ "$EDGE_MODE" = "true" ] || [ "$2" = "--edge" ] || [ "$2" = "edge" ] || [ "$IS_PI" = "true" ]; then
    USE_EDGE=true
else
    USE_EDGE=false
fi

if [ "$USE_EDGE" = "true" ]; then
    echo "Installing edge requirements from $WORK_DIR/requirements-edge.txt (ONNX runtime without torch)..."
    if ! "$VENV_PYTHON" -m pip install -r "$WORK_DIR/requirements-edge.txt"; then
        echo "Error: pip install failed for $WORK_DIR/requirements-edge.txt."
        exit 1
    fi
elif [ -f "$WORK_DIR/requirements.txt" ]; then
    echo "Installing requirements from $WORK_DIR/requirements.txt..."
    if ! "$VENV_PYTHON" -m pip install -r "$WORK_DIR/requirements.txt"; then
        echo "Error: pip install failed for $WORK_DIR/requirements.txt."
        exit 1
    fi
elif [ -f "$WORK_DIR/DroneOS/requirements.txt" ]; then
    echo "Installing requirements from $WORK_DIR/DroneOS/requirements.txt..."
    if ! "$VENV_PYTHON" -m pip install -r "$WORK_DIR/DroneOS/requirements.txt"; then
        echo "Error: pip install failed for $WORK_DIR/DroneOS/requirements.txt."
        exit 1
    fi
fi

# Verify required runtime imports using the exact service interpreter
echo "Verifying required Python imports with $VENV_PYTHON..."
if ! "$VENV_PYTHON" -c "import onnxruntime, scipy, websockets"; then
    echo "Error: Required Python package import check failed (onnxruntime, scipy, websockets)."
    exit 1
fi

if [ "$CAMERA_SOURCE" = "picamera2" ] && ! "$VENV_PYTHON" -c "from picamera2 import Picamera2"; then
    echo "Error: Picamera2 import failed in $VENV_PYTHON."
    exit 1
fi
if [ "$CAMERA_SOURCE" = "opencv" ] && ! "$VENV_PYTHON" -c "import cv2"; then
    echo "Error: OpenCV import failed in $VENV_PYTHON."
    exit 1
fi

# Generate service file from template
echo "Generating systemd service from template..."
sed -e "s|__DRONE_NUM__|$DRONE_NUM|g" \
    -e "s|__USER__|$CURRENT_USER|g" \
    -e "s|__WORK_DIR__|$WORK_DIR|g" \
    -e "s|__VENV_PYTHON__|$VENV_PYTHON|g" \
    -e "s|__START_SCRIPT__|$START_SCRIPT|g" \
    -e "s|__CAMERA_SOURCE__|$CAMERA_SOURCE|g" \
    "$TEMPLATE_FILE" | sudo tee "$TARGET_SERVICE" > /dev/null

sudo chmod 644 "$TARGET_SERVICE"

# Generate and install phoneos-relay.service for mobile GCS WebSocket bridge
RELAY_SERVICE="/etc/systemd/system/phoneos-relay.service"
echo "Generating $RELAY_SERVICE..."
cat <<EOF | sudo tee "$RELAY_SERVICE" > /dev/null
[Unit]
Description=PhoneOS Ground Control Relay Service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$CURRENT_USER
Group=$CURRENT_USER
WorkingDirectory=$WORK_DIR
Environment="PYTHONPATH=$WORK_DIR"
ExecStart=$VENV_PYTHON relay/relay.py
Restart=on-failure
RestartSec=5s
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
sudo chmod 644 "$RELAY_SERVICE"

# Generate and install phoneos-gfs.service for local Global Fusion Service
GFS_SERVICE="/etc/systemd/system/phoneos-gfs.service"
echo "Generating $GFS_SERVICE..."
cat <<EOF | sudo tee "$GFS_SERVICE" > /dev/null
[Unit]
Description=PhoneOS Global Fusion Service (GFS)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$CURRENT_USER
Group=$CURRENT_USER
WorkingDirectory=$WORK_DIR
Environment="PYTHONPATH=$WORK_DIR"
CPUQuota=80%
MemoryMax=512M
Nice=5
ExecStart=$VENV_PYTHON -m gfs.service
Restart=on-failure
RestartSec=5s
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
sudo chmod 644 "$GFS_SERVICE"

echo "Reloading systemd daemon..."
sudo systemctl daemon-reload

echo "Enabling services on boot..."
sudo systemctl enable "phoneos-drone${DRONE_NUM}.service"
sudo systemctl enable "phoneos-relay.service"
sudo systemctl enable "phoneos-gfs.service"

echo "Restarting services..."
sudo systemctl restart "phoneos-drone${DRONE_NUM}.service"
sudo systemctl restart "phoneos-relay.service"
sudo systemctl restart "phoneos-gfs.service"

echo "======================================"
echo "Deployment successful for Drone $DRONE_NUM (RPi 5)."
echo "PhoneOS + ML Perception + Relay + GFS will start automatically on boot."
echo "======================================"
echo "To check live status:"
echo "  sudo systemctl status phoneos-drone${DRONE_NUM} phoneos-relay phoneos-gfs"
echo ""
echo "To view live streaming logs:"
echo "  sudo journalctl -u phoneos-drone${DRONE_NUM} -u phoneos-relay -u phoneos-gfs -f"
echo ""
echo "To stop the background services:"
echo "  sudo systemctl stop phoneos-drone${DRONE_NUM} phoneos-relay phoneos-gfs"
echo "======================================"
