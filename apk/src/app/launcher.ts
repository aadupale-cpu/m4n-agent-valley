import { AuthClient } from '../auth/authClient';
import { mountValleyBridge } from '../bridge/valleyBridge';
import { ColabClient } from '../colab/colabClient';
import type { ColabConnectionInfo, FlavorConfig, FlavorKey, WatchdogStatus } from '../colab/types';
import { DriveStorage } from '../drive/driveStorage';
import { RuntimeWatchdog } from '../watchdog/watchdog';

export interface LauncherEnv {
  flavorKey: FlavorKey;
  flavorConfig: FlavorConfig;
  gcpProjectId: string;
  webClientId: string;
  bootstrapCommand: string;
}

export class ValleyLauncher {
  private readonly env: LauncherEnv;
  readonly auth: AuthClient;
  readonly colab: ColabClient;
  readonly drive: DriveStorage;
  readonly watchdog: RuntimeWatchdog;

  private activeRuntimeId: string | null = null;
  private activeConn: ColabConnectionInfo | null = null;

  constructor(env: LauncherEnv, onStatus: (s: WatchdogStatus) => void, onReady: (url: string) => void) {
    this.env = env;
    this.auth = new AuthClient({ flavor: env.flavorConfig, webClientId: env.webClientId });
    this.colab = new ColabClient({ auth: this.auth, gcpProjectId: env.gcpProjectId });
    this.drive = new DriveStorage(this.auth, env.flavorConfig.storageMode);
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
      launchOrRestart: () => this.launchOrRestart(),
      checkpointNow: () => this.watchdog.triggerCheckpoint(),
      getWatchdogStatus: () => this.watchdog.getStatus(),
      signOut: async () => {
        this.watchdog.stop();
        await this.auth.signOut();
      },
    });
  }

  private readonly onReady: (url: string) => void;

  async launchOrRestart(): Promise<void> {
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
    this.onReady(`${conn.url.replace(/\/$/, '')}/valley_v16.html`);
  }

  getActiveRuntimeId(): string | null {
    return this.activeRuntimeId;
  }

  getActiveConnection(): ColabConnectionInfo | null {
    return this.activeConn;
  }
}
