import type { AuthClient } from '../auth/authClient';
import type { ColabConnectionInfo, ColabRuntime, RuntimeSpecEntry, RuntimeSpecKey } from './types';

const COLAB_API_BASE = 'https://colaboratory.googleapis.com/v1beta';
const COLAB_MCP_URL = 'https://colaboratory.googleapis.com/mcp';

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

interface RawConnectionInfo {
  url?: string;
  token?: string;
  expireTime?: string;
  expiresAtIso?: string;
}

interface RawRuntime {
  name?: string;
  runtimeId?: string;
  version?: string;
  runtimeSpec?: RuntimeSpecKey;
  connectionInfo?: RawConnectionInfo;
}

interface RawOperation {
  name?: string;
  done?: boolean;
  error?: { code?: number; message?: string };
  response?: RawRuntime & { '@type'?: string };
}

function normalizeConnectionInfo(raw?: RawConnectionInfo): ColabConnectionInfo | undefined {
  if (!raw?.url || !raw?.token) return undefined;
  const iso = raw.expireTime || raw.expiresAtIso || new Date(Date.now() + 55 * 60_000).toISOString();
  return {
    url: raw.url,
    token: raw.token,
    expireTime: raw.expireTime || iso,
    expiresAtIso: iso,
  };
}

function normalizeVariant(spec?: RuntimeSpecKey): 'DEFAULT' | 'GPU' | 'TPU' {
  const v = (spec?.variant || '').toUpperCase();
  if (v.includes('GPU')) return 'GPU';
  if (v.includes('TPU')) return 'TPU';
  return 'DEFAULT';
}

function normalizeRuntime(raw: RawRuntime): ColabRuntime {
  const fullName = raw.name || (raw.runtimeId ? `runtimes/${raw.runtimeId}` : '');
  const runtimeId = raw.runtimeId || fullName.replace(/^runtimes\//, '');
  const conn = normalizeConnectionInfo(raw.connectionInfo);
  return {
    name: fullName,
    runtimeId,
    state: conn ? 'RUNNING' : 'CREATING',
    variant: normalizeVariant(raw.runtimeSpec),
    runtimeSpec: raw.runtimeSpec,
    connectionInfo: conn,
  };
}

function makeUuid(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === 'x' ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

/**
 * Headless Google Colab API client (colaboratory.googleapis.com/v1beta + /mcp).
 * - Sends Authorization + x-goog-user-project headers.
 * - Uses official RuntimeSpec keys via GET /v1beta/runtimespecs + LRO polling on POST /v1beta/runtimes.
 * - Refreshes connectionInfo via GET /v1beta/runtimes/{id}.
 * - Authenticates proxy requests via X-Colab-Runtime-Proxy-Token.
 * - Executes Python code via Colab MCP (/mcp tools/call -> execute_code).
 */
export class ColabClient {
  private readonly auth: AuthClient;
  private gcpProjectId: string;
  private mcpSessionId: string | null = null;
  private mcpReqSeq = 1;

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
      throw new Error(`Colab API ${res.status} ${res.statusText}: ${body.slice(0, 320)}`);
    }
    return (await res.json()) as T;
  }

  async listRuntimeSpecs(): Promise<RuntimeSpecEntry[]> {
    const data = await this.request<{ runtimeSpecs?: RuntimeSpecEntry[] }>('/runtimespecs');
    return data.runtimeSpecs ?? [];
  }

  async listRuntimes(): Promise<ColabRuntime[]> {
    const data = await this.request<{ runtimes?: RawRuntime[] }>('/runtimes');
    return (data.runtimes ?? []).map(normalizeRuntime);
  }

  async getRuntime(runtimeIdOrName: string): Promise<ColabRuntime> {
    const id = runtimeIdOrName.replace(/^runtimes\//, '');
    const data = await this.request<RawRuntime>(`/runtimes/${encodeURIComponent(id)}`);
    return normalizeRuntime(data);
  }

  private pickRuntimeSpec(
    specs: RuntimeSpecEntry[],
    preferred: 'DEFAULT' | 'GPU' | 'TPU'
  ): RuntimeSpecKey {
    const eligible = specs.filter((s) => s.eligible !== false && s.key);
    const pool = eligible.length > 0 ? eligible : specs.filter((s) => !!s.key);
    const wantedVariant =
      preferred === 'GPU' ? 'VARIANT_GPU' : preferred === 'TPU' ? 'VARIANT_TPU' : 'VARIANT_CPU';

    const byVariant = pool.filter((s) => s.key.variant === wantedVariant);
    if (byVariant.length > 0) {
      if (preferred === 'GPU') {
        const t4 = byVariant.find(
          (s) => s.key.accelerator === 'T4' && s.key.shape === 'SHAPE_STANDARD'
        );
        if (t4) return t4.key;
      }
      const std = byVariant.find((s) => s.key.shape === 'SHAPE_STANDARD');
      return (std ?? byVariant[0]).key;
    }

    const cpuFallback = pool.find((s) => s.key.variant === 'VARIANT_CPU');
    if (cpuFallback) return cpuFallback.key;
    if (pool.length > 0) return pool[0].key;

    if (preferred === 'GPU') {
      return { variant: 'VARIANT_GPU', accelerator: 'T4', shape: 'SHAPE_STANDARD' };
    }
    return { variant: 'VARIANT_CPU', accelerator: 'NONE', shape: 'SHAPE_STANDARD' };
  }

  private async waitForOperation(op: RawOperation, timeoutMs = 120_000): Promise<RawOperation> {
    let current = op;
    const deadline = Date.now() + timeoutMs;

    while (!current.done) {
      if (!current.name) {
        throw new Error('Colab createRuntime operation did not return an operation name.');
      }
      if (Date.now() > deadline) {
        throw new Error(`Timed out waiting for Colab runtime operation ${current.name}.`);
      }

      const opPath = `/${current.name.replace(/^\/+/, '')}`;
      try {
        current = await this.request<RawOperation>(`${opPath}:wait?timeout=30s`);
      } catch {
        await new Promise((r) => setTimeout(r, 1500));
        current = await this.request<RawOperation>(opPath);
      }
    }

    if (current.error) {
      throw new Error(
        `Colab runtime creation failed (${current.error.code ?? 'ERROR'}): ${current.error.message ?? 'unknown error'}`
      );
    }
    return current;
  }

  async createRuntime(variant: 'DEFAULT' | 'GPU' | 'TPU' = 'GPU'): Promise<ColabRuntime> {
    let runtimeSpec: RuntimeSpecKey;
    try {
      const specs = await this.listRuntimeSpecs();
      runtimeSpec = this.pickRuntimeSpec(specs, variant);
    } catch {
      runtimeSpec =
        variant === 'GPU'
          ? { variant: 'VARIANT_GPU', accelerator: 'T4', shape: 'SHAPE_STANDARD' }
          : { variant: 'VARIANT_CPU', accelerator: 'NONE', shape: 'SHAPE_STANDARD' };
    }

    const requestId = makeUuid();
    const op = await this.request<RawOperation>(
      `/runtimes?requestId=${encodeURIComponent(requestId)}`,
      {
        method: 'POST',
        body: JSON.stringify({ runtimeSpec }),
      }
    );

    const finished = await this.waitForOperation(op);
    if (finished.response?.name) {
      const rt = normalizeRuntime(finished.response);
      if (rt.connectionInfo) return rt;
      return this.getRuntime(rt.name);
    }

    const runtimes = await this.listRuntimes();
    if (runtimes.length > 0) return runtimes[0];
    throw new Error('Colab runtime operation completed without returning a runtime.');
  }

  async deleteRuntime(runtimeId: string): Promise<void> {
    const id = runtimeId.replace(/^runtimes\//, '');
    await this.request<Record<string, never>>(`/runtimes/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
  }

  async getConnectionInfo(runtimeId: string): Promise<ColabConnectionInfo> {
    const rt = await this.getRuntime(runtimeId);
    if (!rt.connectionInfo?.url || !rt.connectionInfo?.token) {
      throw new Error(`Runtime ${runtimeId} returned incomplete connectionInfo.`);
    }
    return rt.connectionInfo;
  }

  private async mcpCall<T>(method: string, params: Record<string, unknown>): Promise<T> {
    if (!this.gcpProjectId || this.gcpProjectId === 'your-gcp-project-id') {
      throw new Error('Missing GCP Project ID for Colab MCP request.');
    }
    const token = await this.auth.getAccessToken();
    const headers: Record<string, string> = {
      Authorization: `Bearer ${token}`,
      'x-goog-user-project': this.gcpProjectId,
      'Content-Type': 'application/json',
      Accept: 'application/json, text/event-stream',
    };
    if (this.mcpSessionId) {
      headers['Mcp-Session-Id'] = this.mcpSessionId;
    }

    const res = await fetch(COLAB_MCP_URL, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        jsonrpc: '2.0',
        id: this.mcpReqSeq++,
        method,
        params,
      }),
    });

    const sid = res.headers.get('mcp-session-id') || res.headers.get('Mcp-Session-Id');
    if (sid) this.mcpSessionId = sid;

    const rawText = await res.text();
    if (!res.ok) {
      throw new Error(`Colab MCP ${res.status} ${res.statusText}: ${rawText.slice(0, 320)}`);
    }

    let payload: { result?: T; error?: { code?: number; message?: string } } | null = null;
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('text/event-stream') || rawText.trimStart().startsWith('data:')) {
      const dataLines = rawText
        .split(/\r?\n/)
        .filter((l) => l.startsWith('data:'))
        .map((l) => l.slice(5).trim())
        .filter((l) => l && l !== '[DONE]');
      for (let i = dataLines.length - 1; i >= 0; i--) {
        try {
          payload = JSON.parse(dataLines[i]);
          break;
        } catch {
          // try earlier SSE frame
        }
      }
    } else if (rawText.trim()) {
      payload = JSON.parse(rawText);
    }

    if (payload?.error) {
      throw new Error(`Colab MCP error (${payload.error.code ?? 'ERR'}): ${payload.error.message ?? 'unknown'}`);
    }
    return (payload?.result ?? {}) as T;
  }

  private async ensureMcpInitialized(): Promise<void> {
    if (this.mcpSessionId) return;
    try {
      await this.mcpCall('initialize', {
        protocolVersion: '2025-03-26',
        capabilities: {},
        clientInfo: { name: 'm4n-agent-valley', version: '16.0.0' },
      });
    } catch {
      // Some MCP gateways allow direct tools/call without initialize; proceed cleanly.
    }
  }

  /**
   * Starts or reattaches a remote Python execution via Colab MCP `execute_code`.
   */
  async executeCode(
    runtimeId: string,
    code: string,
    opts?: { sessionId?: string; executionId?: string }
  ): Promise<ExecuteCodeResult> {
    await this.ensureMcpInitialized();

    const cleanRuntimeId = runtimeId.replace(/^runtimes\//, '');
    const executionId = opts?.executionId || makeUuid();
    const args: Record<string, unknown> = {
      code,
      executionId,
    };
    if (opts?.sessionId) {
      args.session = opts.sessionId.startsWith('runtimes/')
        ? opts.sessionId
        : `runtimes/${cleanRuntimeId}/sessions/${opts.sessionId}`;
    } else {
      args.runtime = `runtimes/${cleanRuntimeId}`;
    }

    const res = await this.mcpCall<{
      isError?: boolean;
      content?: Array<{ type?: string; text?: string }>;
      structuredContent?: {
        session?: string;
        executionId?: string;
        status?: string;
        stdout?: string;
        stderr?: string;
      };
    }>('tools/call', {
      name: 'execute_code',
      arguments: args,
    });

    const textParts = (res.content ?? [])
      .map((c) => c.text || '')
      .filter(Boolean)
      .join('\n');
    const sc = res.structuredContent;

    // Colab MCP often returns a JSON object string inside content[0].text containing
    // stdout/stderr/executionError even when isError is false.
    let parsedText: {
      session?: string;
      executionId?: string;
      stdout?: string;
      stderr?: string;
      output?: string;
      executionError?: { name?: string; value?: string; traceback?: string[] };
    } | null = null;
    if (textParts.trim().startsWith('{')) {
      try {
        parsedText = JSON.parse(textParts);
      } catch {
        parsedText = null;
      }
    }

    const execErr = parsedText?.executionError;
    const errSummary = execErr
      ? (() => {
          const tb = Array.isArray(execErr.traceback)
            ? execErr.traceback.map((l) => l.replace(/\x1b\[[0-9;]*m/g, '').trim()).filter(Boolean)
            : [];
          const tail = tb.length > 0 ? tb[tb.length - 1] : '';
          return execErr.value || tail || `${execErr.name || 'ExecutionError'}`;
        })()
      : '';

    const isErr = !!res.isError || sc?.status === 'ERROR' || !!execErr;
    const resolvedStdout = sc?.stdout ?? parsedText?.stdout ?? parsedText?.output ?? (isErr ? '' : textParts);
    const resolvedStderr =
      sc?.stderr ??
      (execErr ? errSummary : parsedText?.stderr) ??
      (isErr ? textParts : '');

    return {
      sessionId: sc?.session || parsedText?.session || opts?.sessionId || '',
      executionId: sc?.executionId || parsedText?.executionId || executionId,
      status: isErr ? 'ERROR' : 'COMPLETED',
      stdout: resolvedStdout,
      stderr: resolvedStderr,
    };
  }

  /** Direct Colab proxy file write using official X-Colab-Runtime-Proxy-Token header. */
  async putProxyFile(
    conn: ColabConnectionInfo,
    remotePath: string,
    content: string
  ): Promise<void> {
    const clean = remotePath.replace(/^\/+/, '');
    const res = await fetch(`${conn.url.replace(/\/$/, '')}/api/contents/${clean}`, {
      method: 'PUT',
      headers: {
        'X-Colab-Runtime-Proxy-Token': conn.token,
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
