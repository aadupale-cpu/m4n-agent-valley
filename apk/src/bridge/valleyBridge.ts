import type { WatchdogStatus } from '../colab/types';

export interface ValleyNativeBridge {
  flavor: 'personal' | 'public';
  launchOrRestart: () => Promise<void>;
  checkpointNow: () => Promise<void>;
  getWatchdogStatus: () => WatchdogStatus;
  signOut: () => Promise<void>;
}

/**
 * Exposes `window.ValleyNative` to valley_v16.html without modifying the core UI.
 */
export function mountValleyBridge(bridge: ValleyNativeBridge): void {
  (window as unknown as { ValleyNative?: ValleyNativeBridge }).ValleyNative = bridge;
  window.dispatchEvent(new CustomEvent('valley-native-ready', { detail: { flavor: bridge.flavor } }));
}
