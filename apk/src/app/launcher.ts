import { Capacitor } from '@capacitor/core';
import { AuthClient } from '../auth/authClient';
import {
  mountValleyBridge,
  type CloudConfig,
  type OldBackupItem,
  type OnboardingStepCallback,
  type RuntimeInfo,
  type TrashBackupsSummary,
  type WakeMajoranaResult,
} from '../bridge/valleyBridge';
import { extractLiveUrl } from '../colab/bootstrapScript';
import { ColabClient } from '../colab/colabClient';
import type {
  ColabConnectionInfo,
  FlavorConfig,
  FlavorKey,
  RuntimeVariant,
  WatchdogStatus,
} from '../colab/types';
import { DriveStorage } from '../drive/driveStorage';
import { runAutoProvision } from '../onboarding/autoProvisioner';
import { SecretVault } from '../onboarding/secretVault';
import { RuntimeWatchdog } from '../watchdog/watchdog';

export type { RuntimeVariant };

const RUNTIME_VARIANT_STORAGE_KEY = 'valley_runtime_variant';

function readStoredVariant(): RuntimeVariant {
  try {
    const raw = window.localStorage.getItem(RUNTIME_VARIANT_STORAGE_KEY);
    if (raw === 'DEFAULT' || raw === 'GPU' || raw === 'TPU') return raw;
  } catch {
    // Ignore storage errors.
  }
  return 'GPU';
}

function saveStoredVariant(variant: RuntimeVariant): void {
  try {
    window.localStorage.setItem(RUNTIME_VARIANT_STORAGE_KEY, variant);
  } catch {
    // Ignore storage errors.
  }
}

const WAKE_MAJORANA_PYTHON = [
  'import json, shutil, subprocess, time, urllib.request',
  'def probe(url):',
  '    try:',
  '        with urllib.request.urlopen(url, timeout=2) as r:',
  '            return 200 <= r.status < 300',
  '    except Exception:',
  '        return False',
  'if probe("http://127.0.0.1:11434/api/tags"):',
  '    print(json.dumps({"ok": True, "status": "already_awake", "detail": "Ollama already awake on 127.0.0.1:11434"}))',
  'elif probe("http://127.0.0.1:8000/v1/models"):',
  '    print(json.dumps({"ok": True, "status": "already_awake", "detail": "vLLM already awake on 127.0.0.1:8000"}))',
  'elif shutil.which("ollama"):',
  '    subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, close_fds=True, start_new_session=True)',
  '    woke = False',
  '    for _ in range(16):',
  '        if probe("http://127.0.0.1:11434/api/tags"):',
  '            woke = True',
  '            break',
  '        time.sleep(0.5)',
  '    print(json.dumps({"ok": woke, "status": "woke_ollama" if woke else "start_timeout", "detail": "Started ollama serve on 127.0.0.1:11434" if woke else "ollama serve started but did not answer within 8s"}))',
  'else:',
  '    print(json.dumps({"ok": False, "status": "not_running", "detail": "No local Ollama/vLLM daemon detected on 11434 or 8000."}))',
].join('\n');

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
  private selectedVariant: RuntimeVariant = readStoredVariant();
  private activeRuntimeId: string | null = null;
  private activeConn: ColabConnectionInfo | null = null;
  private activeLiveUrl: string | null = null;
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
      launchOrRestart: (variant?: RuntimeVariant) => this.launchOrRestart(variant),
      switchRuntime: (variant: RuntimeVariant) => this.switchRuntime(variant),
      getRuntimeInfo: () => this.getRuntimeInfo(),
      wakeMajorana: () => this.wakeMajorana(),
      listOldBackups: () => this.listOldBackups(),
      trashOldBackups: (fileIds: string[]) => this.trashOldBackups(fileIds),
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

  getRuntimeInfo(): RuntimeInfo {
    return {
      runtimeId: this.activeRuntimeId,
      variant: this.selectedVariant,
      url: this.activeLiveUrl ?? this.activeConn?.url ?? null,
    };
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

  async launchOrRestart(variant?: RuntimeVariant): Promise<void> {
    if (variant) {
      this.selectedVariant = variant;
      saveStoredVariant(variant);
    }

    await this.auth.getAccessToken();
    const runtimes = await this.colab.listRuntimes();
    const matchingRunning = runtimes.find(
      (r) => r.state === 'RUNNING' && r.variant === this.selectedVariant
    );
    const rt = matchingRunning ?? (await this.colab.createRuntime(this.selectedVariant));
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
    this.activeLiveUrl = liveUrl;
    this.watchdog.start(rt.runtimeId, conn, liveUrl);
    this.onReady(liveUrl);
  }

  async switchRuntime(variant: RuntimeVariant): Promise<void> {
    this.watchdog.stop();
    if (this.activeRuntimeId) {
      try {
        await this.colab.deleteRuntime(this.activeRuntimeId);
      } catch (err) {
        console.warn('[ValleyLauncher] deleteRuntime ignored:', err);
      }
    }
    this.activeRuntimeId = null;
    this.activeConn = null;
    this.activeLiveUrl = null;
    await this.launchOrRestart(variant);
  }

  async wakeMajorana(): Promise<WakeMajoranaResult> {
    // Layer 1: Try live HTTP backend route POST /api/majorana/wake
    const targetBase = this.activeLiveUrl || this.activeConn?.url || null;
    if (targetBase) {
      try {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 10_000);
        const headers: Record<string, string> = { 'Content-Type': 'application/json' };
        if (this.activeConn?.token) {
          headers.Authorization = `token ${this.activeConn.token}`;
          headers['X-Colab-Runtime-Proxy-Token'] = this.activeConn.token;
        }
        const res = await fetch(`${targetBase.replace(/\/$/, '')}/api/majorana/wake`, {
          method: 'POST',
          headers,
          body: '{}',
          signal: controller.signal,
        });
        clearTimeout(timer);
        if (res.ok) {
          const data = (await res.json()) as {
            ok?: boolean;
            status?: string;
            endpoint?: string;
            detail?: string;
          };
          return {
            ok: !!data.ok,
            via: 'api',
            detail:
              data.detail ||
              (data.endpoint ? `${data.status || 'awake'} (${data.endpoint})` : data.status || 'ok'),
          };
        }
      } catch {
        // Fall through to headless Colab execution fallback.
      }
    }

    // Layer 2: Headless Colab executeCode fallback
    await this.auth.getAccessToken();
    let rtId = this.activeRuntimeId;
    if (!rtId) {
      const runtimes = await this.colab.listRuntimes();
      const running = runtimes.find((r) => r.state === 'RUNNING');
      if (!running) {
        return {
          ok: false,
          via: 'colab_exec',
          detail: 'No active Colab runtime found. Launch Valley first.',
        };
      }
      rtId = running.runtimeId;
      this.activeRuntimeId = rtId;
      this.activeConn = running.connectionInfo ?? this.activeConn;
    }

    const execRes = await this.colab.executeCode(rtId, WAKE_MAJORANA_PYTHON);
    if (execRes.status === 'ERROR') {
      return {
        ok: false,
        via: 'colab_exec',
        detail: execRes.stderr || execRes.stdout || 'Colab wake execution failed.',
      };
    }

    try {
      const lines = execRes.stdout.trim().split(/\r?\n/).filter(Boolean);
      const parsed = JSON.parse(lines[lines.length - 1] || '{}') as {
        ok?: boolean;
        status?: string;
        detail?: string;
      };
      return {
        ok: !!parsed.ok,
        via: 'colab_exec',
        detail: parsed.detail || parsed.status || 'Checked via Colab',
      };
    } catch {
      return {
        ok: true,
        via: 'colab_exec',
        detail: execRes.stdout.trim().slice(0, 180) || 'Wake ping sent via Colab',
      };
    }
  }

  async listOldBackups(): Promise<OldBackupItem[]> {
    const files = await this.drive.listOldBackups();
    return files.map((f) => ({
      id: f.id,
      name: f.name,
      size: f.size,
      modifiedTime: f.modifiedTime,
    }));
  }

  async trashOldBackups(fileIds: string[]): Promise<TrashBackupsSummary> {
    return this.drive.trashOldBackups(fileIds);
  }

  async autoProvisionAndLaunch(
    keys: Record<string, string>,
    onStep?: OnboardingStepCallback
  ): Promise<string> {
    this.vault.setKeys(keys);
    await this.auth.getAccessToken();

    const runtimes = await this.colab.listRuntimes();
    const running = runtimes.find(
      (r) => r.state === 'RUNNING' && r.variant === this.selectedVariant
    );
    const rt = running ?? (await this.colab.createRuntime(this.selectedVariant));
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
    this.activeLiveUrl = liveUrl;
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
