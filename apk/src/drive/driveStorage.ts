import type { AuthClient } from '../auth/authClient';
import type { DriveStorageMode } from '../colab/types';

const DRIVE_API_BASE = 'https://www.googleapis.com/drive/v3';
const DRIVE_UPLOAD_BASE = 'https://www.googleapis.com/upload/drive/v3';

const PROTECTED_LIVE_FILES = new Set([
  'app_v16.py',
  'valley_v16.html',
  'majorana_brain.py',
  'autosim_engine.py',
  'role_skills_manifest.json',
  'models.json',
  'secrets.json',
  'repos.json',
]);

export interface DriveFileMeta {
  id: string;
  name: string;
  mimeType: string;
  modifiedTime?: string;
}

export interface DriveBackupFileMeta extends DriveFileMeta {
  size?: string;
}

export interface TrashBackupsResult {
  trashed: string[];
  failed: Array<{ id: string; error: string }>;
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

  /**
   * Lists recoverable old backup files prefixed with `deletemenow_` only.
   * Strictly excludes protected live factory files client-side.
   */
  async listOldBackups(): Promise<DriveBackupFileMeta[]> {
    const params = new URLSearchParams({
      spaces: this.spaces,
      q: "trashed = false and name contains 'deletemenow_'",
      fields: 'files(id,name,mimeType,modifiedTime,size)',
      pageSize: '100',
    });
    const res = await fetch(`${DRIVE_API_BASE}/files?${params.toString()}`, {
      headers: await this.headers(),
    });
    if (!res.ok) throw new Error(`Drive backup scan failed: ${res.status}`);
    const data = (await res.json()) as { files?: DriveBackupFileMeta[] };
    return (data.files ?? []).filter(
      (f) =>
        typeof f.name === 'string' &&
        f.name.startsWith('deletemenow_') &&
        !PROTECTED_LIVE_FILES.has(f.name)
    );
  }

  /**
   * Moves ONLY verified `deletemenow_*` files to Google Drive Trash via PATCH `{ trashed: true }`.
   * NEVER issues HTTP DELETE — files remain recoverable in Drive Trash for 30 days.
   */
  async trashOldBackups(fileIds: string[]): Promise<TrashBackupsResult> {
    const verified = await this.listOldBackups();
    const allowedIds = new Set(verified.map((f) => f.id));

    const trashed: string[] = [];
    const failed: Array<{ id: string; error: string }> = [];

    for (const id of fileIds) {
      if (!allowedIds.has(id)) {
        failed.push({ id, error: 'Skipped: not a verified deletemenow_* backup.' });
        continue;
      }
      try {
        const res = await fetch(`${DRIVE_API_BASE}/files/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          headers: await this.headers({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ trashed: true }),
        });
        if (!res.ok) {
          const body = await res.text().catch(() => '');
          failed.push({ id, error: `HTTP ${res.status}: ${body.slice(0, 120)}` });
        } else {
          trashed.push(id);
        }
      } catch (err) {
        failed.push({ id, error: err instanceof Error ? err.message : 'Network error' });
      }
    }

    return { trashed, failed };
  }

  async readTextFile(fileId: string): Promise<string> {
    const res = await fetch(`${DRIVE_API_BASE}/files/${encodeURIComponent(fileId)}?alt=media`, {
      headers: await this.headers(),
    });
    if (!res.ok) throw new Error(`Drive read failed: ${res.status}`);
    return res.text();
  }

  /**
   * Resolves a nested Drive path such as ['colab_agent_workspace', 'config', 'secrets.json']
   * and returns its text content, or null if any segment is missing.
   */
  async readFileByPath(pathParts: string[]): Promise<string | null> {
    if (this.mode === 'app_data_folder' || pathParts.length === 0) return null;
    let parentId: string | null = null;
    for (let i = 0; i < pathParts.length; i++) {
      const seg = pathParts[i];
      const isFolder = i < pathParts.length - 1;
      const escaped = seg.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
      const qParts = [`trashed = false`, `name = '${escaped}'`];
      if (isFolder) {
        qParts.push(`mimeType = 'application/vnd.google-apps.folder'`);
      } else {
        qParts.push(`mimeType != 'application/vnd.google-apps.folder'`);
      }
      if (parentId) {
        qParts.push(`'${parentId}' in parents`);
      }
      const params = new URLSearchParams({
        spaces: 'drive',
        pageSize: '10',
        q: qParts.join(' and '),
        fields: 'files(id,name,mimeType,modifiedTime)',
      });
      const res = await fetch(`${DRIVE_API_BASE}/files?${params.toString()}`, {
        headers: await this.headers(),
      });
      if (!res.ok) return null;
      const data = (await res.json()) as { files?: DriveFileMeta[] };
      const match = (data.files ?? [])[0];
      if (!match) return null;
      if (!isFolder) {
        return this.readTextFile(match.id);
      }
      parentId = match.id;
    }
    return null;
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
