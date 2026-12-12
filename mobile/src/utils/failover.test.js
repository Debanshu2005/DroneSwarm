import {
  isEventCoveredByWatermark,
  mergeDetections,
  reconcileSnapshot,
  selectNextConnectedRelay,
  shouldReplayBufferedDetection,
} from './garbage.js';

function assert(cond, msg) {
  if (!cond) throw new Error(`Assertion failed: ${msg}`);
}

console.log('Running Task 2 Relay Failover & EventSeq Watermark Tests...');

// 1. Two relays connected: primary lacks G-backup-1, backup holds it. Primary drops.
const connections = {
  'ws://192.168.1.101:8080': { connected: false }, // primary just disconnected
  'ws://192.168.1.102:8080': { connected: true },  // backup stays connected
};
const nextPrimary = selectNextConnectedRelay(connections, 'ws://192.168.1.101:8080');
assert(nextPrimary === 'ws://192.168.1.102:8080', `Expected failover to backup relay, got ${nextPrimary}`);

// Simulate pre-failover state with a local track within 2m of G-backup-1 and a dismissed marker
let garbage = {
  'drone2-s1-g0001': {
    id: 'drone2-s1-g0001',
    label: 'rubbish',
    lat: 47.640001,
    lon: -122.140001,
    confidence: 0.72,
    hits: 2,
    seenBy: ['drone2'],
  },
};
const dismissedIds = new Set(['G-dismissed']);
const dismissedPositions = [{ id: 'G-dismissed', lat: 47.65, lon: -122.15 }];
const tombstones = {};

// Backup snapshot arrives immediately on failover without reconnecting backup
const backupSnapshot = {
  gfs_instance_id: 'gfs-backup-inst',
  watermark_event_id: 5,
  objects: [
    {
      id: 'G-backup-1',
      global_id: 'G-backup-1',
      gfs_instance_id: 'gfs-backup-inst',
      label: 'rubbish',
      lat: 47.640002,
      lon: -122.140002,
      confidence: 0.85,
      observation_count: 4,
      source_drones: ['drone1', 'drone2'],
      lifecycle_state: 'CONFIRMED',
      version: 1,
      status: 'ACTIVE',
    },
    {
      id: 'G-dismissed-other-id',
      global_id: 'G-dismissed-other-id',
      gfs_instance_id: 'gfs-backup-inst',
      label: 'rubbish',
      lat: 47.650001,
      lon: -122.150001, // within 2m of dismissed position
      confidence: 0.80,
      observation_count: 2,
      source_drones: ['drone1'],
      lifecycle_state: 'PROVISIONAL',
      version: 1,
      status: 'ACTIVE',
    },
  ],
  tombstones: {},
};

garbage = reconcileSnapshot(
  garbage,
  backupSnapshot.objects,
  tombstones,
  backupSnapshot.tombstones,
  backupSnapshot.watermark_event_id,
  dismissedIds,
  dismissedPositions,
  backupSnapshot.gfs_instance_id,
  false
);

assert(garbage['G-backup-1'] !== undefined, 'Backup object G-backup-1 appears after failover snapshot');
assert(garbage['drone2-s1-g0001'] === undefined, 'Co-located local track merged/subsumed without duplicate');
assert(garbage['G-backup-1'].hits === 4, 'Authoritative G- hits preserved (not inflated by local track)');
assert(garbage['G-dismissed-other-id'] === undefined, 'Dismissed marker position stays dismissed across failover');

// 2. Buffered live events ordered by event_seq against snapshot watermark
const coveredEvt = { event_id: 'evt-aaa', event_seq: 4, detections: [] };
const newerEvt = { event_id: 'evt-bbb', event_seq: 6, detections: [{
  id: 'G-live-2',
  global_id: 'G-live-2',
  gfs_instance_id: 'gfs-backup-inst',
  label: 'rubbish',
  lat: 47.642,
  lon: -122.142,
  confidence: 0.90,
  hits: 2,
  lifecycle_state: 'CONFIRMED',
  version: 1,
  status: 'ACTIVE',
}] };

assert(isEventCoveredByWatermark(coveredEvt, backupSnapshot.watermark_event_id) === true, 'event_seq 4 <= watermark 5 is dropped');
assert(isEventCoveredByWatermark(newerEvt, backupSnapshot.watermark_event_id) === false, 'event_seq 6 > watermark 5 is kept');

const buffered = [
  { sourceUrl: nextPrimary, isGfsMsg: true, msg: { ...coveredEvt, gfs_instance_id: 'gfs-backup-inst' } },
  { sourceUrl: nextPrimary, isGfsMsg: true, msg: { ...newerEvt, gfs_instance_id: 'gfs-backup-inst' } },
  { sourceUrl: 'ws://192.168.1.101:8080', isGfsMsg: true, msg: { ...newerEvt, event_seq: 99 } },
  { sourceUrl: nextPrimary, isGfsMsg: true, msg: { ...newerEvt, gfs_instance_id: 'gfs-before-restart' } },
  { sourceUrl: 'ws://192.168.1.101:8080', isGfsMsg: false, msg: { detections: [] } },
];
const replay = buffered.filter(event => shouldReplayBufferedDetection(event, backupSnapshot, nextPrimary));
assert(replay.length === 2 && replay[0] === buffered[1] && replay[1] === buffered[4],
  'Replay newer events from the backup GFS and keep local drone detections');
garbage = mergeDetections(garbage, replay[0].msg.detections, 'gfs', 10000, dismissedIds, false, tombstones, dismissedPositions);
assert(garbage['G-live-2'] !== undefined, 'Newer live event after watermark is applied');

console.log('Task 2 Relay Failover & EventSeq Watermark Tests Passed!');
