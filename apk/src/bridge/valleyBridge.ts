import type { RuntimeVariant, WatchdogStatus } from '../colab/types';

export interface CloudConfig {
  gcpProjectId: string;
  webClientId: string;
  releaseBaseUrl: string;
}

export interface RuntimeInfo {
  runtimeId: string | null;
  variant: RuntimeVariant;
  url: string | null;
}

export interface WakeMajoranaResult {
  ok: boolean;
  via: 'api' | 'colab_exec';
  detail: string;
}

export interface OldBackupItem {
  id: string;
  name: string;
  size?: string;
  modifiedTime?: string;
}

export interface TrashBackupsSummary {
  trashed: string[];
  failed: Array<{ id: string; error: string }>;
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
  launchOrRestart: (variant?: RuntimeVariant) => Promise<void>;
  switchRuntime: (variant: RuntimeVariant) => Promise<void>;
  getRuntimeInfo: () => RuntimeInfo;
  wakeMajorana: () => Promise<WakeMajoranaResult>;
  listOldBackups: () => Promise<OldBackupItem[]>;
  trashOldBackups: (fileIds: string[]) => Promise<TrashBackupsSummary>;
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
