import type { WatchdogStatus } from '../colab/types';

export interface CloudConfig {
  gcpProjectId: string;
  webClientId: string;
  releaseBaseUrl: string;
}

export type OnboardingStepCallback = (
  stepIndex: number,
  state: 'running' | 'done' | 'error',
  label?: string
) => void;

export interface ValleyNativeBridge {
  flavor: 'personal' | 'public';
  isNative: boolean;
  signIn: () => Promise<{ email: string | null }>;
  launchOrRestart: () => Promise<string>;
  autoProvisionAndLaunch: (
    keys: Record<string, string>,
    onStep?: OnboardingStepCallback
  ) => Promise<string>;
  checkpointNow: () => Promise<void>;
  getWatchdogStatus: () => WatchdogStatus;
  getCloudConfig: () => CloudConfig;
  setCloudConfig: (next: Partial<CloudConfig>) => CloudConfig;
  signOut: () => Promise<void>;
}

/**
 * Exposes `window.ValleyNative` to the launcher, onboarding wizard, and valley_v16.html.
 */
export function mountValleyBridge(bridge: ValleyNativeBridge): void {
  (window as unknown as { ValleyNative?: ValleyNativeBridge }).ValleyNative = bridge;
  window.dispatchEvent(new CustomEvent('valley-native-ready', { detail: { flavor: bridge.flavor } }));
}
