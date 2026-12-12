import React, { useState } from 'react';
import { Popup } from 'react-leaflet';
import CameraStill from './CameraStill';

export default function DroneCameraPopup({ manager, droneId, children }) {
  const [open, setOpen] = useState(false);
  return (
    <Popup maxWidth={320} eventHandlers={{ add: () => setOpen(true), remove: () => setOpen(false) }}>
      {children}
      {open && <CameraStill manager={manager} droneId={droneId} />}
    </Popup>
  );
}
