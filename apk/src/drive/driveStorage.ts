import type { AuthClient } from '../auth/authClient';
import type { DriveStorageMode } from '../colab/types';

const DRIVE_API_BASE = 'https://www.googleapis.com/drive/v3';
const DRIVE_UPLOAD_BASE = 'https://www.googleapis.com/upload/drive/v3';

export interface DriveFileMeta {
  id: string;
  name: string;
  mimeType: string;
  modifiedTime?: string;
}

/**
 * Dual-mode Drive REST v3 adapter:
 * - personal: visible `colab_agent_workspace/factory` (COLD)
 * - public: hidden `appDataFolder` (zero Drive clutter)
 */
export class DriveStorage {
  private readonly auth: AuthClient;
  private readonly mode: DriveStorageMode;

  constructor(auth: AuthClient, mode: DriveStorageMode) {
    this.auth = auth;
    this.mode = mode;
  }

  private get spaces(): string {
    return this.mode === 'app_data_folder' ? 'appDataFolder' : 'drive';
  }

  private async headers(extra?: Record<string, string>): Promise<Headers> {
    const token = await this.auth.getAccessToken();
    const h = new Headers(extra);
    h.set('Authorization', `Bearer ${token}`);
    return h;
  }

  async listFiles(nameContains?: string): Promise<DriveFileMeta[]> {
    const qParts = ['trashed = false'];
    if (nameContains) {
      qParts.push(`name contains '${nameContains.replace(/'/g, "\\'")}'`);
    }
    const params = new URLSearchParams({
      spaces: this.spaces,
      pageSize: '50',
      q: qParts.join(' and '),
      fields: 'files(id,name,mimeType,modifiedTime)',
    });
    const res = await fetch(`${DRIVE_API_BASE}/files?${params.toString()}`, {
      headers: await this.headers(),
    });
    if (!res.ok) throw new Error(`Drive list failed: ${res.status}`);
    const data = (await res.json()) as { files?: DriveFileMeta[] };
    return data.files ?? [];
  }

  async readTextFile(fileId: string): Promise<string> {
    const res = await fetch(`${DRIVE_API_BASE}/files/${encodeURIComponent(fileId)}?alt=media`, {
      headers: await this.headers(),
    });
    if (!res.ok) throw new Error(`Drive read failed: ${res.status}`);
    return res.text();
  }

  async upsertTextFile(name: string, content: string, existingId?: string): Promise<DriveFileMeta> {
    const boundary = `m4n_${Date.now()}`;
    const metadata: Record<string, unknown> = existingId
      ? { name }
      : {
          name,
          parents: this.mode === 'app_data_folder' ? ['appDataFolder'] : undefined,
        };

    const body =
      `--${boundary}\r\n` +
      `Content-Type: application/json; charset=UTF-8\r\n\r\n` +
      `${JSON.stringify(metadata)}\r\n` +
      `--${boundary}\r\n` +
      `Content-Type: text/plain; charset=UTF-8\r\n\r\n` +
      `${content}\r\n` +
      `--${boundary}--`;

    const url = existingId
      ? `${DRIVE_UPLOAD_BASE}/files/${encodeURIComponent(existingId)}?uploadType=multipart`
      : `${DRIVE_UPLOAD_BASE}/files?uploadType=multipart`;

    const res = await fetch(url, {
      method: existingId ? 'PATCH' : 'POST',
      headers: await this.headers({
        'Content-Type': `multipart/related; boundary=${boundary}`,
      }),
      body,
    });
    if (!res.ok) throw new Error(`Drive upsert failed: ${res.status}`);
    return (await res.json()) as DriveFileMeta;
  }
}
