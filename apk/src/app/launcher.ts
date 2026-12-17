import { Capacitor } from '@capacitor/core';
import { AuthClient } from '../auth/authClient';
import { mountValleyBridge, type CloudConfig, type OnboardingStepCallback } from '../bridge/valleyBridge';
import { extractLiveUrl } from '../colab/bootstrapScript';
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

  /**
   * For personal flavor on headless API runtimes (no drive.mount), best-effort syncs
   * secrets.json / models.json / repos.json from the user's visible Drive into /content/cold/factory/.
   */
  private async syncPersonalDriveConfigs(runtimeId: string): Promise<void> {
    if (this.env.flavorKey !== 'personal') return;
    try {
      const wanted = ['secrets.json', 'models.json', 'repos.json'];
      const payload: Record<string, string> = {};
      for (const fname of wanted) {
        const matches = await this.drive.listFiles(fname);
        const exact = matches.find((m) => m.name === fname);
        if (exact) {
          payload[fname] = await this.drive.readTextFile(exact.id);
        }
      }
      if (Object.keys(payload).length === 0) return;
      const syncCode = [
        'import json, os',
        'os.makedirs("/content/cold/factory", exist_ok=True)',
        `_files = json.loads(${JSON.stringify(JSON.stringify(payload))})`,
        'for _name, _content in _files.items():',
        '    with open(os.path.join("/content/cold/factory", _name), "w", encoding="utf-8") as _f:',
        '        _f.write(_content)',
        'print(f"SYNCED_PERSONAL_CONFIGS={len(_files)}")',
      ].join('\n');
      await this.colab.executeCode(runtimeId, syncCode);
    } catch {
      // Non-fatal: app_v16.py still boots cleanly even without Drive config files.
    }
  }

  private async waitForTunnelReachable(liveUrl: string): Promise<void> {
    const probeUrl = `${liveUrl.replace(/\/$/, '')}/api/health`;
    for (let i = 0; i < 8; i++) {
      try {
        const res = await fetch(probeUrl, { cache: 'no-store' });
        if (res.ok) return;
      } catch {
        // Cloudflare edge DNS propagation can take a few seconds on mobile networks.
      }
      await new Promise((r) => setTimeout(r, 1500));
    }
  }

  async launchOrRestart(): Promise<string> {
    await this.auth.getAccessToken();
    const runtimes = await this.colab.listRuntimes();
    const running = runtimes.find((r) => r.state === 'RUNNING');
    const rt = running ?? (await this.colab.createRuntime('GPU'));
    this.activeRuntimeId = rt.runtimeId;

    const conn = rt.connectionInfo ?? (await this.colab.getConnectionInfo(rt.runtimeId));
    this.activeConn = conn;

    await this.syncPersonalDriveConfigs(rt.runtimeId);

    // Stage factory stack if needed, start app_v16.py on port 8765, and open cloudflared HTTPS tunnel.
    const execRes = await this.colab.executeCode(rt.runtimeId, this.env.bootstrapCommand);
    if (execRes.status === 'ERROR') {
      throw new Error(execRes.stderr || execRes.stdout || 'Colab bootstrap execution failed.');
    }

    const liveUrl = extractLiveUrl(execRes.stdout);
    if (!liveUrl) {
      throw new Error(
        `Colab server bootstrapped without emitting a tunnel URL. Output: ${(execRes.stdout || execRes.stderr).slice(0, 280)}`
      );
    }

    await this.waitForTunnelReachable(liveUrl);
    this.watchdog.start(rt.runtimeId, conn, liveUrl);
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

    const conn = rt.connectionInfo ?? (await this.colab.getConnectionInfo(rt.runtimeId));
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

    await this.waitForTunnelReachable(liveUrl);
    this.watchdog.start(rt.runtimeId, conn, liveUrl);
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
