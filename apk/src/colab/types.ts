export type FlavorKey = 'personal' | 'public';

export type RuntimeVariant = 'DEFAULT' | 'GPU' | 'TPU';

export type DriveStorageMode = 'cold_drive_visible' | 'app_data_folder';

export interface RuntimeSpecKey {
  variant: 'VARIANT_UNSPECIFIED' | 'VARIANT_CPU' | 'VARIANT_GPU' | 'VARIANT_TPU' | string;
  accelerator: string;
  shape: 'SHAPE_UNSPECIFIED' | 'SHAPE_STANDARD' | 'SHAPE_HIGHMEM' | string;
}

export interface RuntimeSpecEntry {
  key: RuntimeSpecKey;
  eligible?: boolean;
}

export interface ColabConnectionInfo {
  url: string;
  token: string;
  expireTime?: string;
  expiresAtIso: string;
}

export interface ColabRuntime {
  name: string;
  runtimeId: string;
  state: 'CREATING' | 'RUNNING' | 'STOPPING' | 'STOPPED' | 'ERROR' | 'UNKNOWN';
  variant: 'DEFAULT' | 'GPU' | 'TPU';
  runtimeSpec?: RuntimeSpecKey;
  connectionInfo?: ColabConnectionInfo;
}

export interface WatchdogStatus {
  healthy: boolean;
  lastHeartbeatIso: string | null;
  lastCheckpointIso: string | null;
  tokenRefreshes: number;
  consecutiveFailures: number;
  activeSessionId?: string;
  activeExecutionId?: string;
  notice?: string;
}

export interface FlavorConfig {
  appId: string;
  appName: string;
  storageMode: DriveStorageMode;
  coldFolderPath: string | null;
  onboardingMode: 'direct_launch' | 'wizard_cells_1_to_6';
  oauthScopes: string[];
  watchdog: {
    heartbeatSeconds: number;
    tokenRefreshMinutes: number;
    checkpointMinutes: number;
    autoReprovision: boolean;
  };
}
