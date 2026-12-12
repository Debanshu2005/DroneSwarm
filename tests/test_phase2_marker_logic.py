import subprocess
from pathlib import Path

from DroneOS.perception.aggregator import GeoreferencedDetection, TrackAggregator

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_aggregator_id_includes_session_generation():
    agg = TrackAggregator(
        drone_id="drone1",
        min_hits=2,
        min_temporal_separation_s=0.0,
        min_drone_displacement_m=0.0,
        gps_sigma_m=0.0,
        session_generation=3,
    )
    det1 = GeoreferencedDetection(
        label="rubbish",
        confidence=0.80,
        lat=47.64,
        lon=-122.14,
        altitude_agl=10.0,
        drone_lat=47.64,
        drone_lon=-122.14,
    )
    det2 = GeoreferencedDetection(
        label="rubbish",
        confidence=0.80,
        lat=47.64,
        lon=-122.14,
        altitude_agl=10.0,
        drone_lat=47.64002,
        drone_lon=-122.14,
    )
    agg.update([det1], now=100.0)
    emitted = agg.update([det2], now=101.0)
    assert len(emitted) == 1
    assert emitted[0].id == "drone1-s3-g0001"


def test_mobile_garbage_phase2_marker_logic():
    js_script = r"""
import assert from 'node:assert';
import { mergeDetections, LifecycleState } from './mobile/src/utils/garbage.js';

// 1. Two distinct drones merging locally -> CONFIRMED with APP_MULTI_DRONE
let state = mergeDetections({}, [
  { id: 'drone1-s1-g0001', lat: 47.640000, lon: -122.140000, confidence: 0.65, hits: 4, label: 'rubbish' }
], 'drone1', 1000);
state = mergeDetections(state, [
  { id: 'drone2-s1-g0001', lat: 47.640005, lon: -122.140005, confidence: 0.68, hits: 4, label: 'rubbish' }
], 'drone2', 2000);
const merged = state['drone1-s1-g0001'];
assert.strictEqual(merged.lifecycle_state, LifecycleState.CONFIRMED, 'Two drones must confirm local marker');
assert.strictEqual(merged.confirmation_method, 'APP_MULTI_DRONE');
assert.strictEqual(merged.hits, 8, 'Initial two-drone hits must be 4 + 4 = 8');

// 2. Re-sending cumulative hits (4 and 4) must NOT inflate to 16
state = mergeDetections(state, [
  { id: 'drone1-s1-g0001', lat: 47.640000, lon: -122.140000, confidence: 0.65, hits: 4, label: 'rubbish' }
], 'drone1', 3000);
state = mergeDetections(state, [
  { id: 'drone2-s1-g0001', lat: 47.640005, lon: -122.140005, confidence: 0.68, hits: 4, label: 'rubbish' }
], 'drone2', 4000);
assert.strictEqual(state['drone1-s1-g0001'].hits, 8, 'Cumulative hits must stay 8, not inflate to 16');

// 3. Position updates when a source moves, and sourceToKey keeps mapping to the same marker even > merge radius
const movedLat = 47.640050; // ~5.5m north (> 2.5m merge radius)
state = mergeDetections(state, [
  { id: 'drone2-s1-g0001', lat: movedLat, lon: -122.140005, confidence: 0.68, hits: 5, label: 'rubbish' }
], 'drone2', 5000);
assert.strictEqual(Object.keys(state).length, 1, 'Source ID map must route moved update to same marker');
const expectedLat = (47.640000 + movedLat) / 2;
assert(Math.abs(state['drone1-s1-g0001'].lat - expectedLat) < 1e-7, 'Marker lat must update from source positions');
assert.strictEqual(state['drone1-s1-g0001'].hits, 9, 'Hits must be 4 + 5 = 9');

// 4. G- marker stays authoritative: local updates must not change its position, state, or inflate hits
let gState = mergeDetections({}, [
  { id: 'G-1', global_id: 'G-1', lat: 47.641000, lon: -122.141000, confidence: 0.65, hits: 2, lifecycle_state: 'PROVISIONAL', status: 'ACTIVE', version: 1 }
], 'gfs', 6000);
gState = mergeDetections(gState, [
  { id: 'drone3-s1-g0001', lat: 47.641005, lon: -122.141005, confidence: 0.90, hits: 10, label: 'rubbish' }
], 'drone3', 7000);
assert.strictEqual(gState['G-1'].lat, 47.641000, 'Local update must not move G- marker');
assert.strictEqual(gState['G-1'].hits, 2, 'Local update must not inflate G- hits');
assert.strictEqual(gState['G-1'].lifecycle_state, 'PROVISIONAL', 'Local update must not change G- lifecycle_state');
"""
    res = subprocess.run(
        ["node", "--input-type=module", "-e", js_script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"JS failed:\n{res.stderr}\n{res.stdout}"
