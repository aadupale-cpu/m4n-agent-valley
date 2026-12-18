import { Capacitor } from '@capacitor/core';
import { AuthClient } from '../auth/authClient';
import {
  mountValleyBridge,
  VALLEY_API_KEY_NAMES,
  type ApiKeysMap,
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
  initialApiKeys?: ApiKeysMap;
  onCloudConfigChanged?: (cfg: CloudConfig) => void;
  onApiKeysChanged?: (keys: ApiKeysMap) => void;
}

export class ValleyLauncher {
  private readonly env: LauncherEnv;
  readonly auth: AuthClient;
  readonly colab: ColabClient;
  readonly drive: DriveStorage;
  readonly vault: SecretVault;
  readonly watchdog: RuntimeWatchdog;

  private releaseBaseUrl: string;
  private apiKeys: ApiKeysMap = {};
  private selectedVariant: RuntimeVariant = readStoredVariant();
  private activeRuntimeId: string | null = null;
  private activeConn: ColabConnectionInfo | null = null;
  private activeLiveUrl: string | null = null;
  private readonly onReady: (url: string, authToken?: string) => void;

  constructor(env: LauncherEnv, onStatus: (s: WatchdogStatus) => void, onReady: (url: string, authToken?: string) => void) {
    this.env = env;
    this.releaseBaseUrl = env.releaseBaseUrl.trim();
    this.apiKeys = this.normalizeApiKeys(env.initialApiKeys ?? {});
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
      getApiKeys: () => this.getApiKeys(),
      setApiKeys: (next) => this.setApiKeys(next),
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

  private normalizeApiKeys(next: ApiKeysMap): ApiKeysMap {
    const clean: ApiKeysMap = {};
    for (const key of VALLEY_API_KEY_NAMES) {
      const v = next[key];
      if (typeof v === 'string' && v.trim().length > 0) {
        clean[key] = v.trim();
      }
    }
    return clean;
  }

  getApiKeys(): ApiKeysMap {
    return { ...this.apiKeys };
  }

  setApiKeys(next: ApiKeysMap): ApiKeysMap {
    this.apiKeys = this.normalizeApiKeys(next);
    this.env.onApiKeysChanged?.({ ...this.apiKeys });
    return this.getApiKeys();
  }

  getRuntimeInfo(): RuntimeInfo {
    return {
      runtimeId: this.activeRuntimeId,
      variant: this.selectedVariant,
      url: this.activeLiveUrl ?? this.activeConn?.url ?? null,
    };
  }

  /**
   * Syncs personal Drive configs + merges secrets safely into /content/cold/config/secrets.json (chmod 600):
   * 1. Reads colab_agent_workspace/config/secrets.json from Google Drive (if present).
   * 2. Merges any non-empty API keys saved in the app's Cloud & OAuth Settings modal on top.
   * 3. Writes /content/cold/config/secrets.json with 0o600 perms and exports keys to os.environ (never logs values).
   */
  private async syncPersonalDriveConfigs(runtimeId: string, gdriveAccessToken?: string): Promise<void> {
    const factoryFiles: Record<string, string> = {};
    let driveSecrets: Record<string, unknown> = {};

    if (this.env.flavorKey === 'personal') {
      try {
        // 1a. Sync models.json & repos.json to /content/cold/factory/
        for (const fname of ['models.json', 'repos.json']) {
          const matches = await this.drive.listFiles(fname);
          const exact = matches.find((m) => m.name === fname);
          if (exact) {
            factoryFiles[fname] = await this.drive.readTextFile(exact.id);
          }
        }
      } catch {
        // Non-fatal: continue to secrets sync.
      }

      try {
        // 1b. Prefer exact Drive path colab_agent_workspace/config/secrets.json
        let rawSecrets = await this.drive.readFileByPath(['colab_agent_workspace', 'config', 'secrets.json']);
        if (!rawSecrets) {
          const matches = await this.drive.listFiles('secrets.json');
          const exact = matches.find((m) => m.name === 'secrets.json');
          if (exact) {
            rawSecrets = await this.drive.readTextFile(exact.id);
          }
        }
        if (rawSecrets) {
          const parsed = JSON.parse(rawSecrets) as unknown;
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            driveSecrets = parsed as Record<string, unknown>;
          }
        }
      } catch {
        // Non-fatal: app-provided API keys still get injected below.
      }
    }

    const appOverrides = this.getApiKeys();
    const cleanGdriveTok = (gdriveAccessToken || '').trim();
    const hasFactory = Object.keys(factoryFiles).length > 0;
    const hasDriveSecrets = Object.keys(driveSecrets).length > 0;
    const hasAppKeys = Object.keys(appOverrides).length > 0;
    if (!hasFactory && !hasDriveSecrets && !hasAppKeys && !cleanGdriveTok) return;

    try {
      const driveCold = this.env.flavorConfig.coldFolderPath
        ? `/content/drive/MyDrive/${this.env.flavorConfig.coldFolderPath.replace(/\/factory\/?$/, '')}`
        : '';
      const syncCode = [
        'import json, os',
        `DRIVE_COLD = ${JSON.stringify(driveCold)}`,
        'COLD = DRIVE_COLD if (DRIVE_COLD and os.path.isdir(DRIVE_COLD)) else "/content/cold"',
        'FACTORY_DIR = os.path.join(COLD, "factory")',
        'CONFIG_DIR = os.path.join(COLD, "config")',
        'os.makedirs(FACTORY_DIR, exist_ok=True)',
        'os.makedirs(CONFIG_DIR, exist_ok=True)',
        `_gdrive_tok = ${JSON.stringify(cleanGdriveTok)}`,
        'if _gdrive_tok:',
        '    os.environ["GDRIVE_ACCESS_TOKEN"] = _gdrive_tok',
        '    _tok_path = "/tmp/.valley_gdrive_token"',
        '    with open(_tok_path, "w", encoding="utf-8") as _tf:',
        '        _tf.write(_gdrive_tok)',
        '    os.chmod(_tok_path, 0o600)',
        `_factory_files = json.loads(${JSON.stringify(JSON.stringify(factoryFiles))})`,
        'for _name, _content in _factory_files.items():',
        '    with open(os.path.join(FACTORY_DIR, _name), "w", encoding="utf-8") as _f:',
        '        _f.write(_content)',
        `_drive_sec = json.loads(${JSON.stringify(JSON.stringify(driveSecrets))})`,
        `_app_sec = json.loads(${JSON.stringify(JSON.stringify(appOverrides))})`,
        'sec_path = os.path.join(CONFIG_DIR, "secrets.json")',
        'merged = {}',
        'if os.path.exists(sec_path):',
        '    try:',
        '        existing = json.load(open(sec_path, "r", encoding="utf-8"))',
        '        if isinstance(existing, dict):',
        '            merged.update(existing)',
        '    except Exception:',
        '        pass',
        'for _k, _v in _drive_sec.items():',
        '    if isinstance(_k, str) and _v not in (None, ""):',
        '        merged[_k] = _v',
        'for _k, _v in _app_sec.items():',
        '    if isinstance(_k, str) and isinstance(_v, str) and _v.strip():',
        '        merged[_k] = _v.strip()',
        'if merged:',
        '    tmp_path = sec_path + ".tmp"',
        '    with open(tmp_path, "w", encoding="utf-8") as _sf:',
        '        json.dump(merged, _sf, indent=2)',
        '    os.chmod(tmp_path, 0o600)',
        '    os.replace(tmp_path, sec_path)',
        '    os.chmod(sec_path, 0o600)',
        '    for _k, _v in merged.items():',
        '        if isinstance(_k, str) and isinstance(_v, str) and _v.strip():',
        '            os.environ[_k] = _v.strip()',
        'print(f"SYNCED_CONFIGS={len(_factory_files)} SECRETS_KEYS={len(merged)} GDRIVE_SYNC={bool(_gdrive_tok)}")',
      ].join('\n');
      await this.colab.executeCode(runtimeId, syncCode);
    } catch {
      // Non-fatal: app_v16.py still boots cleanly even if config sync fails.
    }
  }

  private async waitForTunnelReachable(liveUrl: string, proxyToken?: string): Promise<void> {
    const probeUrl = `${liveUrl.replace(/\/+$/, '')}/api/config`;
    const deadline = Date.now() + 20_000;
    let lastError = 'no response';
    const headers: Record<string, string> = {};
    if (proxyToken) {
      headers.Authorization = `token ${proxyToken}`;
      headers['X-Colab-Runtime-Proxy-Token'] = proxyToken;
    }

    const capHttp = (
      window as unknown as {
        Capacitor?: {
          Plugins?: {
            CapacitorHttp?: {
              request: (opts: {
                url: string;
                method: string;
                headers?: Record<string, string>;
              }) => Promise<{ status: number; data: unknown }>;
            };
          };
        };
      }
    ).Capacitor?.Plugins?.CapacitorHttp;

    while (Date.now() < deadline) {
      // 1. Try standard WebView fetch (confirms tunnel DNS + CORS readiness)
      try {
        const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
        const timer = ctrl ? setTimeout(() => ctrl.abort(), 3500) : null;
        const res = await fetch(probeUrl, {
          method: 'GET',
          cache: 'no-store',
          headers,
          signal: ctrl ? ctrl.signal : undefined,
        });
        if (timer) clearTimeout(timer);
        if (res.status === 200) {
          const data = (await res.json().catch(() => null)) as { repos?: unknown; models?: unknown } | null;
          if (data && (data.repos || data.models)) return;
          lastError = 'HTTP 200 but missing repos/models JSON';
        } else {
          lastError = `HTTP ${res.status}`;
        }
      } catch (err) {
        const fetchMsg = err instanceof Error ? err.message : String(err);
        lastError = `fetch: ${fetchMsg}`;
        // 2. Fallback to native CapacitorHttp (bypasses WebView CORS if tunnel is up without CORS)
        if (capHttp) {
          try {
            const nat = await capHttp.request({ url: probeUrl, method: 'GET', headers });
            if (nat && nat.status === 200) {
              const parsed =
                typeof nat.data === 'string'
                  ? (JSON.parse(nat.data) as { repos?: unknown; models?: unknown })
                  : (nat.data as { repos?: unknown; models?: unknown } | null);
              if (parsed && (parsed.repos || parsed.models)) return;
              lastError = `CapacitorHttp 200 but invalid JSON`;
            } else {
              lastError = `fetch(${fetchMsg}) / CapacitorHttp HTTP ${nat?.status ?? 'err'}`;
            }
          } catch (natErr) {
            lastError = `fetch(${fetchMsg}) / CapacitorHttp(${natErr instanceof Error ? natErr.message : String(natErr)})`;
          }
        }
      }
      if (Date.now() + 1500 >= deadline) break;
      await new Promise((r) => setTimeout(r, 1500));
    }

    throw new Error(`Backend not ready at ${probeUrl} after 20s (${lastError}). Tap Launch / Restart Valley to retry.`);
  }

  async launchOrRestart(variant?: RuntimeVariant): Promise<void> {
    if (variant) {
      this.selectedVariant = variant;
      saveStoredVariant(variant);
    }

    const oauthToken = await this.auth.getAccessToken();
    const runtimes = await this.colab.listRuntimes();
    const matchingRunning = runtimes.find(
      (r) => r.state === 'RUNNING' && r.variant === this.selectedVariant
    );
    const rt = matchingRunning ?? (await this.colab.createRuntime(this.selectedVariant));
    this.activeRuntimeId = rt.runtimeId;

    const conn = rt.connectionInfo ?? (await this.colab.getConnectionInfo(rt.runtimeId));
    this.activeConn = conn;

    await this.syncPersonalDriveConfigs(rt.runtimeId, oauthToken);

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

    const proxyToken = liveUrl.includes('.colab.dev') ? conn.token : undefined;
    await this.waitForTunnelReachable(liveUrl, proxyToken);
    this.activeLiveUrl = liveUrl;
    this.watchdog.start(rt.runtimeId, conn, liveUrl);
    this.onReady(liveUrl, proxyToken);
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

    const proxyToken = liveUrl.includes('.colab.dev') ? conn.token : undefined;
    await this.waitForTunnelReachable(liveUrl, proxyToken);
    this.activeLiveUrl = liveUrl;
    this.watchdog.start(rt.runtimeId, conn, liveUrl);
    this.onReady(liveUrl, proxyToken);
    return liveUrl;
  }

  getActiveRuntimeId(): string | null {
    return this.activeRuntimeId;
  }

  getActiveConnection(): ColabConnectionInfo | null {
    return this.activeConn;
  }
}
