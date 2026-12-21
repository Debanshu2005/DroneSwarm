from typing import Optional, List, Dict, Any, Literal
from pydantic import BaseModel, Field

class DroneConfig(BaseModel):
    drone_id: str
    vehicle_name: str

class NetworkConfig(BaseModel):
    host: str
    port: int
    broadcast_address: str
    peer_host: Optional[str] = None
    peer_port: Optional[int] = None
    peer_endpoints: List[tuple[str, int]] = []
    heartbeat_interval: float = 1.0
    telemetry_interval: float = 0.5
    connection_timeout: float = 10.0

class CollisionAvoidanceConfig(BaseModel):
    enabled: bool = True
    min_horizontal_distance: float = 6.0
    min_vertical_distance: float = 2.0
    warning_distance: float = 10.0
    emergency_distance: float = 3.0
    neighbor_timeout_sec: float = 1.0
    lookahead_sec: float = 3.0
    avoidance_speed: float = 4.0
    emergency_speed: float = 5.0
    max_peer_age_sec: float = 2.5
    ground_altitude_m: float = 0.5

class SafetyLimitsConfig(BaseModel):
    max_horizontal_velocity: float = 5.0
    max_vertical_velocity: float = 3.0

class SmartRtlConfig(BaseModel):
    arrival_radius_m: float = 2.0
    timeout_s: float = 60.0

class SimFaultConfig(BaseModel):
    drop_gps: bool = False
    battery_drain_multiplier: float = 0.0

class FormationConfig(BaseModel):
    default_formation: str = "V"
    spacing: float = 10.0
    velocity_gain: float = 1.0
    min_formation_separation_m: float = 8.0

class FlightConfig(BaseModel):
    adapter_type: str
    takeoff_altitude: float
    max_velocity: float
    pipeline_hz: float = 20.0
    px4_connection_string: str
    px4_connection_candidates: Optional[List[str]] = None
    mavsdk_sysid: int = Field(default=245, ge=1, le=255)
    mavsdk_compid: int = Field(default=190, ge=1, le=255)
    mavlink_target_system: Optional[int] = Field(default=None, ge=1, le=255)
    mavlink_target_component: Optional[int] = Field(default=None, ge=1, le=255)
    airsim_host: str
    airsim_port: int
    airsim_timeout: float = 5.0
    airsim_retry_count: int = 3
    formation: Optional[FormationConfig] = None
    collision_avoidance: Optional[CollisionAvoidanceConfig] = None
    safety_limits: Optional[SafetyLimitsConfig] = None
    smart_rtl: Optional[SmartRtlConfig] = None
    sim: Optional[SimFaultConfig] = None
    coordination: Optional[Dict[str, Any]] = None

class SafetyConfig(BaseModel):
    low_battery_threshold: float = 20.0
    critical_battery_threshold: float = 10.0
    heartbeat_timeout: float = 5.0

class LoggingConfig(BaseModel):
    level: str = "INFO"
    log_file: str = "logs/droneos.log"
    max_bytes: int = 10485760
    backup_count: int = 5

class GSUIConfig(BaseModel):
    gs_id: str = "gs1"
    window_title: str
    theme: str
    refresh_rate_hz: int
    known_drones: List[str]

class MissionConfig(BaseModel):
    mission_storage_dir: str = "missions/"
    auto_start: bool = False
    default_speed: float = 5.0
    completion_action: str = "rtl"
    max_altitude: float = 120.0
    min_altitude: float = 1.0

class MovementConfig(BaseModel):
    max_horizontal_velocity: float = 15.0
    max_vertical_velocity: float = 3.0
    max_yaw_rate: float = 45.0

class GSConfig(BaseModel):
    ui: GSUIConfig
    network: NetworkConfig
    logging: LoggingConfig

class CameraConfig(BaseModel):
    hfov_deg: float = 90.0
    mount_pitch_deg: float = 90.0
    airsim_camera: str = "bottom_center"
    device: Any = 0
    image_dir: Optional[str] = None
    mask_regions: Optional[List[List[float]]] = None

class PerceptionConfig(BaseModel):
    enabled: bool = False
    source: str = "airsim"  # airsim | opencv | folder
    weights: str = "models/garbage.pt"
    imgsz: int = 640
    confidence: float = 0.55
    iou: float = 0.5
    min_area_ratio: float = 0.00005
    max_area_ratio: float = 0.40
    max_aspect_ratio: float = 8.0
    device: Optional[str] = "auto"
    classes: Optional[List[str]] = None
    warmup_frames: int = 3
    start_stagger_s: float = 0.25
    decoupled_capture: bool = True
    capture_max_fps: Optional[float] = None
    camera_photos: bool = False
    onnx_intra_op_threads: int = 2
    require_armed: bool = True
    max_fps: float = 1.0
    min_altitude_m: float = 2.0
    max_tilt_deg: float = 20.0
    max_range_m: float = 120.0
    ground_elevation_m: float = 0.0
    merge_radius_m: float = 2.5
    peer_exclusion_radius_m: float = 4.0
    peer_exclusion_max_3d_radius_m: Optional[float] = None
    peer_position_max_age_s: float = 5.0
    deferred_buffer_window_s: float = 3.0
    min_temporal_separation_s: float = 2.0
    min_drone_displacement_m: float = 1.5
    gps_sigma_m: float = 0.5
    unknown_peer_deferral_max_s: float = 3.0
    vehicle_artifact_mode: Literal["auto", "off", "fixed"] = "auto"
    vehicle_artifact_pixel_tol_px: float = 50.0
    vehicle_artifact_shift_ratio: float = 0.25
    vehicle_artifact_pixel_floor_px: float = 8.0
    min_hits: int = 2
    update_interval_s: float = 10.0
    max_tracks: int = 2000
    max_telemetry_age_s: float = 2.0
    max_frame_age_s: float = 2.0
    max_sync_skew_s: float = 1.0
    gfs_host: str = "255.255.255.255"
    gfs_port: int = 41458
    camera: CameraConfig = CameraConfig()

class AppConfig(BaseModel):
    drone: Optional[DroneConfig] = None
    network: Optional[NetworkConfig] = None
    flight: Optional[FlightConfig] = None
    safety: Optional[SafetyConfig] = None
    logging: Optional[LoggingConfig] = None
    mission: Optional[MissionConfig] = None
    movement: Optional[MovementConfig] = None
    formation: Optional[FormationConfig] = None
    perception: Optional[PerceptionConfig] = None
