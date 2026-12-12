import React, { useState, useEffect } from 'react';
import { useDroneContext } from '../context/DroneContext';
import { Settings, RefreshCw, Network, Trash, Play, Activity, RotateCcw } from 'lucide-react';

export default function SettingsView() {
  const {
    testMode,
    setTestMode,
    indoorMode,
    setIndoorMode,
    relayAuthToken,
    setRelayAuthToken,
    isConnected,
    connectionError,
    wsManager,
    wsUrl,
    updateWsUrl,
    resetConnections,
    connectSimulation,
    drones
  } = useDroneContext();

  const [primaryUrl, setPrimaryUrl] = useState(wsUrl || "");
  const [simHost, setSimHost] = useState("127.0.0.1");
  const [newId, setNewId] = useState("drone1");
  const [newIp, setNewIp] = useState("192.168.1.100");
  const [newPort, setNewPort] = useState("8080");

  useEffect(() => {
    if (wsUrl) setPrimaryUrl(wsUrl);
  }, [wsUrl]);

  const handleConnectAll = () => {
     if (!wsManager) return;
     Object.values(wsManager.connections).forEach(c => c.connect());
  };

  const handleDisconnectAll = () => {
     if (!wsManager) return;
     Object.values(wsManager.connections).forEach(c => c.disconnect());
  };

  const handleSavePrimaryUrl = () => {
    if (!primaryUrl.trim()) return;
    updateWsUrl(primaryUrl.trim());
  };

  return (
    <div style={{display: 'flex', flexDirection: 'column', gap: '16px'}}>
      <div className="glass-panel" style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '16px'}}>
         <h2>Professional Settings</h2>
      </div>

      <div style={{display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '16px'}}>
         
         {/* Network Settings */}
         <div className="glass-panel">
            <h3 style={{marginBottom: '8px', display: 'flex', alignItems: 'center', gap: '8px'}}><Network size={18} /> MULTI-DRONE CONNECTIONS</h3>
            <p style={{fontSize: '13px', color: 'var(--text-muted)', marginBottom: '16px'}}>Configure connections to PhoneOS Swarm Relays.</p>

            <div style={{display: 'flex', gap: '8px', marginBottom: '16px', flexWrap: 'wrap'}}>
               <button className="primary-btn" style={{flex: 1, minWidth: '100px'}} onClick={handleConnectAll}>CONNECT ALL</button>
               <button className="secondary-btn" style={{flex: 1, minWidth: '100px'}} onClick={handleDisconnectAll}>DISCONNECT ALL</button>
               <button className="secondary-btn" style={{flex: 1, minWidth: '140px', borderColor: 'var(--danger)', color: 'var(--danger)'}} onClick={resetConnections}>
                  <RotateCcw size={14} style={{marginRight: '4px', verticalAlign: 'middle'}}/> RESET CONNECTIONS
               </button>
            </div>

            {/* Default Pi / Relay WS URL */}
            <div style={{display: 'flex', flexDirection: 'column', gap: '6px', marginBottom: '16px', background: 'var(--bg-color)', padding: '12px', borderRadius: '8px', border: '1px solid var(--border)'}}>
               <div style={{fontSize: '12px', fontWeight: 600, color: 'var(--text-muted)'}}>DEFAULT RELAY / PI WS URL</div>
               <div style={{display: 'flex', gap: '8px'}}>
                  <input
                     type="text"
                     placeholder="ws://192.168.1.100:8080 or swarmos-pi.local:8080"
                     value={primaryUrl}
                     onChange={e => setPrimaryUrl(e.target.value)}
                     style={{flex: 1, padding: '10px', borderRadius: '6px', border: '1px solid var(--border)'}}
                  />
                  <button
                     className="primary-btn"
                     style={{padding: '10px 14px', fontSize: '12px', whiteSpace: 'nowrap'}}
                     onClick={handleSavePrimaryUrl}
                  >
                     SAVE & CONNECT
                  </button>
               </div>
               <div style={{fontSize: '11px', color: 'var(--warning)', marginTop: '4px'}}>
                  ⚠️ Note: .local hostnames (e.g. swarmos-pi.local) may not resolve on Android devices. Enter the Raspberry Pi's IP address directly.
               </div>
            </div>

            <div style={{display: 'flex', flexDirection: 'column', gap: '12px', marginBottom: '16px'}}>
               {isConnected === 'AUTH_FAILED' && (
                  <div style={{fontSize: '12px', color: 'var(--danger)', background: 'var(--danger-bg)', border: '1px solid var(--danger-border)', borderRadius: '6px', padding: '10px', display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                     <span>Relay authentication failed{connectionError ? `: ${connectionError}` : ''}.</span>
                     <button
                        className="action-btn"
                        style={{padding: '4px 10px', fontSize: '11px', background: 'var(--primary)', color: '#fff', border: 'none', borderRadius: '4px', cursor: 'pointer'}}
                        onClick={() => { if (wsManager) wsManager.setAuthToken(relayAuthToken); }}
                     >
                        RETRY
                     </button>
                  </div>
               )}
               <input
                  type="password"
                  placeholder="OPTIONAL RELAY AUTH TOKEN"
                  value={relayAuthToken}
                  onChange={e => {
                     setRelayAuthToken(e.target.value);
                     if (wsManager) wsManager.setAuthToken(e.target.value);
                  }}
                  style={{padding: '10px', borderRadius: '6px', border: '1px solid var(--border)'}}
               />
               <div style={{display: 'flex', gap: '8px'}}>
                  <input type="text" placeholder="DRONE ID" value={newId} onChange={e => setNewId(e.target.value)} style={{flex: 1, padding: '10px', borderRadius: '6px', border: '1px solid var(--border)'}} />
                  <input type="text" placeholder="IP ADDRESS" value={newIp} onChange={e => setNewIp(e.target.value)} style={{flex: 2, padding: '10px', borderRadius: '6px', border: '1px solid var(--border)'}} />
                  <input type="text" placeholder="PORT" value={newPort} onChange={e => setNewPort(e.target.value)} style={{flex: 1, padding: '10px', borderRadius: '6px', border: '1px solid var(--border)'}} />
               </div>
               <button className="primary-btn" onClick={() => {
                  if (!newIp || !newPort || !wsManager) return;
                  wsManager.addConnection(newIp, parseInt(newPort));
               }}>+ ADD DRONE</button>

               {/* Simulation quick-connect */}
               <div style={{borderTop: '1px solid var(--border)', paddingTop: '12px', marginTop: '4px'}}>
                  <div style={{fontSize: '12px', color: 'var(--text-muted)', marginBottom: '8px', fontWeight: 600}}>QUICK CONNECT</div>
                  <div style={{display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center', marginBottom: '6px'}}>
                     <input
                        className="input-field"
                        style={{width: '140px', padding: '6px 8px', fontSize: '12px'}}
                        value={simHost}
                        onChange={e => setSimHost(e.target.value)}
                        placeholder="127.0.0.1 (or PC LAN IP)"
                     />
                     <button className="secondary-btn" style={{fontSize: '12px', padding: '6px 12px'}} onClick={() => {
                        connectSimulation(simHost || '127.0.0.1');
                     }}>
                        🖥 Simulation ({(simHost || '127.0.0.1').trim()}:8081–8084)
                     </button>
                     <button className="secondary-btn" style={{fontSize: '12px', padding: '6px 12px'}} onClick={() => {
                        if (!wsManager) return;
                        wsManager.addConnection('swarmos-pi.local', 8080);
                     }}>
                        📡 Production Pi (:8080)
                     </button>
                  </div>
                  <div style={{fontSize: '11px', color: 'var(--text-muted)'}}>Tip: Use your PC's LAN IP (instead of 127.0.0.1) when connecting from a phone.</div>
               </div>
            </div>

            <div style={{display: 'flex', flexDirection: 'column', gap: '12px'}}>
               {(!wsManager || Object.keys(wsManager.connections).length === 0) ? (
                  <div style={{fontSize: '12px', color: 'var(--text-muted)'}}>No active relay connections.</div>
               ) : (
                  Object.entries(wsManager.connections).map(([url, conn]) => {
                     const isOnline = conn.ws?.readyState === WebSocket.OPEN;
                     const state = wsManager.connectionStates?.[url]?.state;
                     const isTesting = state === 'CONNECTING' || (conn.connected && !isOnline);
                     const isAuthFailed = state === 'AUTH_FAILED';
                     const statusText = isOnline ? 'ONLINE' : (isAuthFailed ? 'AUTH FAILED' : isTesting ? 'CONNECTING...' : 'OFFLINE');
                     return (
                        <div key={url} style={{background: 'var(--bg-color)', padding: '16px', borderRadius: '8px', border: '1px solid var(--border)'}}>
                           <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px'}}>
                              <div>
                                 <div style={{fontSize: '14px', fontWeight: 'bold'}}>{url}</div>
                                 <div style={{fontSize: '11px', color: 'var(--text-muted)'}}>Protocol: WebSocket</div>
                              </div>
                              <div style={{display: 'flex', flexDirection: 'column', alignItems: 'flex-end'}}>
                                 <span style={{fontSize: '11px', fontWeight: 'bold', color: 'var(--text-muted)'}}>STATUS:</span>
                                 <span style={{fontSize: '13px', fontWeight: 'bold', color: isOnline ? 'var(--success)' : (isTesting ? 'var(--warning)' : 'var(--danger)')}}>
                                    ● {statusText}
                                 </span>
                              </div>
                           </div>
                           <div style={{display: 'flex', gap: '8px'}}>
                              <button className="action-btn" style={{flex: 1, padding: '6px', fontSize: '11px', background: 'var(--primary)', color: '#fff'}} onClick={() => conn.connect()}><Play size={12}/> CONNECT</button>
                              <button className="action-btn" style={{flex: 1, padding: '6px', fontSize: '11px', border: '1px solid var(--border)'}} onClick={() => conn.connect()}><Activity size={12}/> TEST</button>
                              <button className="action-btn" style={{flex: 1, padding: '6px', fontSize: '11px', border: '1px solid var(--danger)', color: 'var(--danger)'}} onClick={() => wsManager.removeConnection(url)}><Trash size={12}/> REMOVE</button>
                           </div>
                        </div>
                     )
                  })
               )}
            </div>
         </div>

         {/* Advanced */}
         <div className="glass-panel">
            <h3 style={{marginBottom: '8px', display: 'flex', alignItems: 'center', gap: '8px'}}><Settings size={18}/> Advanced & Developer</h3>
            <p style={{fontSize: '13px', color: 'var(--text-muted)', marginBottom: '16px'}}>Simulation and experimental features.</p>
            
            <div style={{background: 'var(--bg-color)', padding: '16px', borderRadius: '8px', border: '1px solid var(--border)', marginBottom: '16px'}}>
               <div style={{fontWeight: 600, marginBottom: '8px'}}>System Mode</div>
               <div style={{display: 'flex', flexDirection: 'column', gap: '12px'}}>
                  <label style={{display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer'}}>
                     <input type="radio" name="systemMode" checked={!testMode} onChange={() => setTestMode(false)} />
                     <span>REAL HARDWARE (Production)</span>
                  </label>
                  <label style={{display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer'}}>
                     <input type="radio" name="systemMode" checked={testMode} onChange={() => setTestMode(true)} />
                     <span>DEMO MODE (Simulated Test Drones)</span>
                  </label>
               </div>
            </div>
            
            <label style={{display: 'flex', alignItems: 'center', gap: '12px', background: 'var(--bg-color)', padding: '12px', borderRadius: '8px', border: '1px solid var(--border)', cursor: 'pointer'}}>
               <input type="checkbox" checked={indoorMode} onChange={(e) => setIndoorMode(e.target.checked)} style={{width: '20px', height: '20px'}} />
               <div>
                  <div style={{fontWeight: 600, color: indoorMode ? 'var(--warning)' : 'inherit'}}>Indoor / Bench Test Mode</div>
                  <div style={{fontSize: '12px', color: 'var(--text-muted)'}}>Visually indicates GPS flight is disabled. ArduPilot still enforces safety.</div>
               </div>
            </label>
            
            <div style={{marginTop: '24px'}}>
               <button className="secondary-btn" onClick={() => window.location.reload()} style={{display: 'flex', alignItems: 'center', gap: '8px'}}>
                  <RefreshCw size={16}/> Force App Reload
               </button>
            </div>
         </div>

      </div>
    </div>
  );
}
