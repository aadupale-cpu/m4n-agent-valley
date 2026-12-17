export type FlavorKey = 'personal' | 'public';

export type DriveStorageMode = 'cold_drive_visible' | 'app_data_folder';

export interface ColabConnectionInfo {
  url: string;
  token: string;
  expiresAtIso: string;
}

export interface ColabRuntime {
  name: string;
  runtimeId: string;
  state: 'CREATING' | 'RUNNING' | 'STOPPING' | 'STOPPED' | 'ERROR' | 'UNKNOWN';
  variant: 'DEFAULT' | 'GPU' | 'TPU';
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
