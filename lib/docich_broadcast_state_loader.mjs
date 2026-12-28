// Broadcast state rendering is owned by docich. This loader keeps the Soviet
// import boundary narrow and fails closed when the canonical module is absent
// or does not match the shared contract; no local renderer is retried.
import path from 'node:path';
import { pathToFileURL } from 'node:url';

export const DIRECT_BROADCAST_STATE_ROUTE = '/__soren_overlay/broadcast/state';

export async function loadBroadcastStateBuilder(env = process.env) {
  const root = String(env.DOCICH_ROOT || '/home/ubuntu/docich');
  const candidate = path.resolve(root, 'overlays', 'direct_broadcast_overlay_state.mjs');
  let module;
  try {
    module = await import(pathToFileURL(candidate).href);
  } catch (error) {
    throw new Error('docich broadcast state builder unavailable', { cause: error });
  }
  if (module.DIRECT_BROADCAST_STATE_ROUTE !== DIRECT_BROADCAST_STATE_ROUTE
      || module.DIRECT_BROADCAST_VERSION !== 1
      || typeof module.buildDirectBroadcastOverlayState !== 'function') {
    throw new Error('docich broadcast-state contract mismatch');
  }
  return module.buildDirectBroadcastOverlayState;
}
