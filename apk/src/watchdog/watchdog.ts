import type { ColabClient } from '../colab/colabClient';
import type { ColabConnectionInfo, FlavorConfig, WatchdogStatus } from '../colab/types';

export interface WatchdogCallbacks {
  onStatus: (status: WatchdogStatus) => void;
  onTokenRefreshed: (conn: ColabConnectionInfo) => void;
  onRecoveryNeeded: (reason: string) => Promise<void>;
}

const FAILURE_THRESHOLD = 3;

/**
 * Runtime watchdog keeping Agent Valley alive without an open Colab tab:
 * - Heartbeat check every 45s (personal) / 60s (public)
 * - Proactive Colab connectionInfo.token refresh every 45 min
 * - Atomic COLD handover checkpoint every 10 min via POST /api/handover
 */
export class RuntimeWatchdog {
  private readonly colab: ColabClient;
  private readonly flavor: FlavorConfig;
  private readonly cb: WatchdogCallbacks;

  private runtimeId: string | null = null;
  private conn: ColabConnectionInfo | null = null;
  private liveBaseUrl: string | null = null;
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null;
  private refreshTimer: ReturnType<typeof setInterval> | null = null;
  private checkpointTimer: ReturnType<typeof setInterval> | null = null;

  private status: WatchdogStatus = {
    healthy: false,
    lastHeartbeatIso: null,
    lastCheckpointIso: null,
    tokenRefreshes: 0,
    consecutiveFailures: 0,
  };

  constructor(colab: ColabClient, flavor: FlavorConfig, cb: WatchdogCallbacks) {
    this.colab = colab;
    this.flavor = flavor;
    this.cb = cb;
  }

  start(runtimeId: string, conn: ColabConnectionInfo, liveUrl?: string): void {
    this.stop();
    this.runtimeId = runtimeId;
    this.conn = conn;
    this.liveBaseUrl = (liveUrl || conn.url).replace(/\/$/, '');
    this.status = {
      healthy: true,
      lastHeartbeatIso: new Date().toISOString(),
      lastCheckpointIso: null,
      tokenRefreshes: 0,
      consecutiveFailures: 0,
      notice:
        this.flavor.onboardingMode === 'wizard_cells_1_to_6'
          ? 'Free runtimes idle out ~90 min (12h max); Pro+ supports up to 24h.'
          : undefined,
    };
    this.emit();

    const hbMs = this.flavor.watchdog.heartbeatSeconds * 1000;
    const refreshMs = this.flavor.watchdog.tokenRefreshMinutes * 60_000;
    const cpMs = this.flavor.watchdog.checkpointMinutes * 60_000;

    this.heartbeatTimer = setInterval(() => void this.checkHeartbeat(), hbMs);
    this.refreshTimer = setInterval(() => void this.refreshToken(), refreshMs);
    this.checkpointTimer = setInterval(() => void this.triggerCheckpoint(), cpMs);
  }

  stop(): void {
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    if (this.refreshTimer) clearInterval(this.refreshTimer);
    if (this.checkpointTimer) clearInterval(this.checkpointTimer);
    this.heartbeatTimer = null;
    this.refreshTimer = null;
    this.checkpointTimer = null;
  }

  getStatus(): WatchdogStatus {
    return { ...this.status };
  }

  private emit(): void {
    this.cb.onStatus({ ...this.status });
  }

  private targetHeaders(extra?: Record<string, string>): Record<string, string> {
    const h: Record<string, string> = { ...(extra ?? {}) };
    if (this.conn && this.liveBaseUrl && this.liveBaseUrl.includes('.colab.dev')) {
      h['X-Colab-Runtime-Proxy-Token'] = this.conn.token;
    }
    return h;
  }

  async checkHeartbeat(): Promise<boolean> {
    if (!this.liveBaseUrl) return false;
    try {
      const res = await fetch(`${this.liveBaseUrl}/api/health`, {
        headers: this.targetHeaders(),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      this.status.healthy = true;
      this.status.consecutiveFailures = 0;
      this.status.lastHeartbeatIso = new Date().toISOString();
      this.emit();
      return true;
    } catch (err) {
      this.status.consecutiveFailures += 1;
      this.status.healthy = false;
      this.status.notice = `Heartbeat missed (${this.status.consecutiveFailures}/${FAILURE_THRESHOLD}): ${
        err instanceof Error ? err.message : 'network error'
      }`;
      this.emit();

      if (this.status.consecutiveFailures >= FAILURE_THRESHOLD) {
        await this.cb.onRecoveryNeeded(this.status.notice);
      }
      return false;
    }
  }

  async refreshToken(): Promise<void> {
    if (!this.runtimeId) return;
    const next = await this.colab.getConnectionInfo(this.runtimeId);
    this.conn = next;
    this.status.tokenRefreshes += 1;
    this.cb.onTokenRefreshed(next);
    this.emit();
  }

  async triggerCheckpoint(): Promise<void> {
    if (!this.liveBaseUrl) return;
    try {
      const res = await fetch(`${this.liveBaseUrl}/api/handover`, {
        method: 'POST',
        headers: this.targetHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ source: 'apk_watchdog' }),
      });
      if (res.ok) {
        this.status.lastCheckpointIso = new Date().toISOString();
        this.emit();
      }
    } catch {
      // Next heartbeat cycle handles disconnects cleanly.
    }
  }
}
