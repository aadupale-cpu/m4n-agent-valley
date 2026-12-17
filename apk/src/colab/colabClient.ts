import type { AuthClient } from '../auth/authClient';
import type { ColabConnectionInfo, ColabRuntime } from './types';

const COLAB_API_BASE = 'https://colaboratory.googleapis.com/v1beta';

export interface ColabClientOptions {
  auth: AuthClient;
  gcpProjectId: string;
}

export interface ExecuteCodeResult {
  sessionId: string;
  executionId: string;
  status: 'COMPLETED' | 'RUNNING' | 'ERROR';
  stdout: string;
  stderr: string;
}

/**
 * Headless Google Colab API client (Nov 2026 v1beta).
 * - Always sends Authorization + x-goog-user-project headers.
 * - Handles connectionInfo.token refresh (~45 min proactive interval).
 * - Supports session/executionId reattach past the 600s execute_code cutoff.
 */
export class ColabClient {
  private readonly auth: AuthClient;
  private gcpProjectId: string;

  constructor(opts: ColabClientOptions) {
    this.auth = opts.auth;
    this.gcpProjectId = opts.gcpProjectId.trim();
  }

  setGcpProjectId(gcpProjectId: string): void {
    this.gcpProjectId = gcpProjectId.trim();
  }

  getGcpProjectId(): string {
    return this.gcpProjectId;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    if (!this.gcpProjectId || this.gcpProjectId === 'your-gcp-project-id') {
      throw new Error(
        'Missing GCP Project ID. Open Cloud & OAuth Settings below and enter your Google Cloud Project ID.'
      );
    }
    const token = await this.auth.getAccessToken();
    const headers = new Headers(init.headers);
    headers.set('Authorization', `Bearer ${token}`);
    headers.set('x-goog-user-project', this.gcpProjectId);
    if (init.body && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json');
    }

    const res = await fetch(`${COLAB_API_BASE}${path}`, { ...init, headers });
    if (!res.ok) {
      const body = await res.text().catch(() => '');
      throw new Error(`Colab API ${res.status} ${res.statusText}: ${body.slice(0, 280)}`);
    }
    return (await res.json()) as T;
  }

  async listRuntimes(): Promise<ColabRuntime[]> {
    const data = await this.request<{ runtimes?: ColabRuntime[] }>('/runtimes');
    return data.runtimes ?? [];
  }

  async createRuntime(variant: 'DEFAULT' | 'GPU' | 'TPU' = 'GPU'): Promise<ColabRuntime> {
    return this.request<ColabRuntime>('/runtimes', {
      method: 'POST',
      body: JSON.stringify({ variant }),
    });
  }

  async deleteRuntime(runtimeId: string): Promise<void> {
    await this.request<Record<string, never>>(`/runtimes/${encodeURIComponent(runtimeId)}`, {
      method: 'DELETE',
    });
  }

  async getConnectionInfo(runtimeId: string): Promise<ColabConnectionInfo> {
    const data = await this.request<{ connectionInfo?: ColabConnectionInfo }>(
      `/runtimes/${encodeURIComponent(runtimeId)}:connect`,
      { method: 'POST', body: '{}' }
    );
    if (!data.connectionInfo?.url || !data.connectionInfo?.token) {
      throw new Error(`Runtime ${runtimeId} returned incomplete connectionInfo.`);
    }
    return data.connectionInfo;
  }

  /**
   * Starts or reattaches a remote execution.
   * When an execution exceeds the 600s cutoff, pass the returned sessionId + executionId
   * to reattach cleanly instead of spawning duplicate processes.
   */
  async executeCode(
    runtimeId: string,
    code: string,
    opts?: { sessionId?: string; executionId?: string }
  ): Promise<ExecuteCodeResult> {
    return this.request<ExecuteCodeResult>(
      `/runtimes/${encodeURIComponent(runtimeId)}:executeCode`,
      {
        method: 'POST',
        body: JSON.stringify({
          code,
          sessionId: opts?.sessionId,
          executionId: opts?.executionId,
        }),
      }
    );
  }

  /** Direct Colab proxy file write (no drive.mount needed for appDataFolder sync). */
  async putProxyFile(
    conn: ColabConnectionInfo,
    remotePath: string,
    content: string
  ): Promise<void> {
    const clean = remotePath.replace(/^\/+/, '');
    const res = await fetch(`${conn.url.replace(/\/$/, '')}/api/contents/${clean}`, {
      method: 'PUT',
      headers: {
        Authorization: `token ${conn.token}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        type: 'file',
        format: 'text',
        content,
      }),
    });
    if (!res.ok) {
      throw new Error(`Proxy PUT failed (${res.status}) for ${clean}`);
    }
  }
}
