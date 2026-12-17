import { Capacitor } from '@capacitor/core';
import { AuthClient } from '../auth/authClient';
import { mountValleyBridge, type CloudConfig, type OnboardingStepCallback } from '../bridge/valleyBridge';
import { ColabClient } from '../colab/colabClient';
import type { ColabConnectionInfo, FlavorConfig, FlavorKey, WatchdogStatus } from '../colab/types';
import { DriveStorage } from '../drive/driveStorage';
import { runAutoProvision } from '../onboarding/autoProvisioner';
import { SecretVault } from '../onboarding/secretVault';
import { RuntimeWatchdog } from '../watchdog/watchdog';

export interface LauncherEnv {
  flavorKey: FlavorKey;
  flavorConfig: FlavorConfig;
  gcpProjectId: string;
  webClientId: string;
  releaseBaseUrl: string;
  bootstrapCommand: string;
  onCloudConfigChanged?: (cfg: CloudConfig) => void;
}

export class ValleyLauncher {
  private readonly env: LauncherEnv;
  readonly auth: AuthClient;
  readonly colab: ColabClient;
  readonly drive: DriveStorage;
  readonly vault: SecretVault;
  readonly watchdog: RuntimeWatchdog;

  private releaseBaseUrl: string;
  private activeRuntimeId: string | null = null;
  private activeConn: ColabConnectionInfo | null = null;
  private readonly onReady: (url: string) => void;

  constructor(env: LauncherEnv, onStatus: (s: WatchdogStatus) => void, onReady: (url: string) => void) {
    this.env = env;
    this.releaseBaseUrl = env.releaseBaseUrl.trim();
    this.auth = new AuthClient({ flavor: env.flavorConfig, webClientId: env.webClientId });
    this.colab = new ColabClient({ auth: this.auth, gcpProjectId: env.gcpProjectId });
    this.drive = new DriveStorage(this.auth, env.flavorConfig.storageMode);
    this.vault = new SecretVault();
    this.onReady = onReady;

    this.watchdog = new RuntimeWatchdog(this.colab, env.flavorConfig, {
      onStatus,
      onTokenRefreshed: (conn) => {
        this.activeConn = conn;
      },
      onRecoveryNeeded: async () => {
        if (this.env.flavorConfig.watchdog.autoReprovision) {
          await this.launchOrRestart();
        }
      },
    });

    mountValleyBridge({
      flavor: env.flavorKey,
      isNative: Capacitor.isNativePlatform(),
      signIn: async () => {
        const session = await this.auth.signIn();
        return { email: session.email };
      },
      launchOrRestart: () => this.launchOrRestart(),
      autoProvisionAndLaunch: (keys, onStep) => this.autoProvisionAndLaunch(keys, onStep),
      checkpointNow: () => this.watchdog.triggerCheckpoint(),
      getWatchdogStatus: () => this.watchdog.getStatus(),
      getCloudConfig: () => this.getCloudConfig(),
      setCloudConfig: (next) => this.setCloudConfig(next),
      signOut: async () => {
        this.watchdog.stop();
        this.vault.clear();
        await this.auth.signOut();
      },
    });
  }

  getCloudConfig(): CloudConfig {
    return {
      gcpProjectId: this.colab.getGcpProjectId(),
      webClientId: this.auth.getWebClientId(),
      releaseBaseUrl: this.releaseBaseUrl,
    };
  }

  setCloudConfig(next: Partial<CloudConfig>): CloudConfig {
    if (typeof next.gcpProjectId === 'string') {
      this.colab.setGcpProjectId(next.gcpProjectId);
    }
    if (typeof next.webClientId === 'string') {
      this.auth.setWebClientId(next.webClientId);
    }
    if (typeof next.releaseBaseUrl === 'string' && next.releaseBaseUrl.trim()) {
      this.releaseBaseUrl = next.releaseBaseUrl.trim();
    }
    const updated = this.getCloudConfig();
    this.env.onCloudConfigChanged?.(updated);
    return updated;
  }

  async launchOrRestart(): Promise<string> {
    await this.auth.getAccessToken();
    const runtimes = await this.colab.listRuntimes();
    const running = runtimes.find((r) => r.state === 'RUNNING');
    const rt = running ?? (await this.colab.createRuntime('GPU'));
    this.activeRuntimeId = rt.runtimeId;

    const conn = await this.colab.getConnectionInfo(rt.runtimeId);
    this.activeConn = conn;

    // Launch app_v16.py detached on the Colab runtime.
    await this.colab.executeCode(rt.runtimeId, this.env.bootstrapCommand);

    this.watchdog.start(rt.runtimeId, conn);
    const liveUrl = `${conn.url.replace(/\/$/, '')}/valley_v16.html`;
    this.onReady(liveUrl);
    return liveUrl;
  }

  async autoProvisionAndLaunch(
    keys: Record<string, string>,
    onStep?: OnboardingStepCallback
  ): Promise<string> {
    this.vault.setKeys(keys);
    await this.auth.getAccessToken();

    const runtimes = await this.colab.listRuntimes();
    const running = runtimes.find((r) => r.state === 'RUNNING');
    const rt = running ?? (await this.colab.createRuntime('GPU'));
    this.activeRuntimeId = rt.runtimeId;

    const conn = await this.colab.getConnectionInfo(rt.runtimeId);
    this.activeConn = conn;

    const liveUrl = await runAutoProvision({
      colab: this.colab,
      drive: this.drive,
      vault: this.vault,
      runtimeId: rt.runtimeId,
      conn,
      releaseBaseUrl: this.releaseBaseUrl,
      onProgress: (p) => {
        onStep?.(p.stepIndex, p.state, p.detail || p.label);
      },
    });

    this.watchdog.start(rt.runtimeId, conn);
    this.onReady(liveUrl);
    return liveUrl;
  }

  getActiveRuntimeId(): string | null {
    return this.activeRuntimeId;
  }

  getActiveConnection(): ColabConnectionInfo | null {
    return this.activeConn;
  }
}
