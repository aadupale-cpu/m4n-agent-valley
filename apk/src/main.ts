import releaseManifest from '../release/release_manifest.json';
import { ValleyLauncher } from './app/launcher';
import { VALLEY_API_KEY_NAMES, type ApiKeysMap, type CloudConfig } from './bridge/valleyBridge';
import { buildValleyBootstrapCommand } from './colab/bootstrapScript';
import type { FlavorConfig, FlavorKey } from './colab/types';

declare const __VALLEY_FLAVOR__: FlavorKey;
declare const __VALLEY_FLAVOR_CONFIG__: FlavorConfig;
declare const __GCP_PROJECT_ID__: string | undefined;
declare const __OAUTH_WEB_CLIENT_ID__: string | undefined;

const CLOUD_CONFIG_STORAGE_KEY = 'valley_cloud_cfg_v1';
const API_KEYS_STORAGE_KEY = 'valley_api_keys_v1';

function sanitizeApiKeys(raw: unknown): ApiKeysMap {
  const clean: ApiKeysMap = {};
  if (!raw || typeof raw !== 'object') return clean;
  const obj = raw as Record<string, unknown>;
  for (const name of VALLEY_API_KEY_NAMES) {
    const val = obj[name];
    if (typeof val === 'string' && val.trim().length > 0) {
      clean[name] = val.trim();
    }
  }
  return clean;
}

function readStoredApiKeys(): ApiKeysMap {
  try {
    const raw = window.localStorage.getItem(API_KEYS_STORAGE_KEY);
    if (!raw) return {};
    return sanitizeApiKeys(JSON.parse(raw));
  } catch {
    return {};
  }
}

function saveStoredApiKeys(keys: ApiKeysMap): void {
  try {
    // Stored locally on-device only; never logged.
    window.localStorage.setItem(API_KEYS_STORAGE_KEY, JSON.stringify(sanitizeApiKeys(keys)));
  } catch {
    // Ignore storage quota / private-mode restrictions.
  }
}

function readStoredCloudConfig(): Partial<CloudConfig> {
  try {
    const raw = window.localStorage.getItem(CLOUD_CONFIG_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Partial<CloudConfig>;
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function saveStoredCloudConfig(cfg: CloudConfig): void {
  try {
    // Only non-secret public identifiers are persisted here; OAuth tokens & API keys stay in RAM.
    window.localStorage.setItem(
      CLOUD_CONFIG_STORAGE_KEY,
      JSON.stringify({
        gcpProjectId: cfg.gcpProjectId,
        webClientId: cfg.webClientId,
        releaseBaseUrl: cfg.releaseBaseUrl,
      })
    );
  } catch {
    // Ignore storage quota / private-mode restrictions.
  }
}

function bootstrapNativeBridge(): void {
  const key: FlavorKey = __VALLEY_FLAVOR__ === 'personal' ? 'personal' : 'public';
  const config: FlavorConfig = __VALLEY_FLAVOR_CONFIG__;

  const stored = readStoredCloudConfig();
  const buildGcp = typeof __GCP_PROJECT_ID__ === 'string' ? __GCP_PROJECT_ID__ : '';
  const buildWebClient = typeof __OAUTH_WEB_CLIENT_ID__ === 'string' ? __OAUTH_WEB_CLIENT_ID__ : '';

  const gcpProjectId = (stored.gcpProjectId || buildGcp || '').trim();
  const webClientId = (stored.webClientId || buildWebClient || '').trim();
  const releaseBaseUrl = (stored.releaseBaseUrl || releaseManifest.releaseBaseUrl || '').trim();

  new ValleyLauncher(
    {
      flavorKey: key,
      flavorConfig: config,
      gcpProjectId,
      webClientId,
      releaseBaseUrl,
      bootstrapCommand: buildValleyBootstrapCommand({
        coldFolderPath: config.coldFolderPath,
      }),
      initialApiKeys: readStoredApiKeys(),
      onCloudConfigChanged: saveStoredCloudConfig,
      onApiKeysChanged: saveStoredApiKeys,
    },
    (status) => {
      window.dispatchEvent(new CustomEvent('valley-watchdog-status', { detail: status }));
    },
    (liveUrl, authToken) => {
      let cleanUrl = liveUrl.trim().replace(/\/+$/, '');
      let resolvedToken = (authToken || '').trim();
      try {
        const parsed = new URL(cleanUrl);
        const qTok = parsed.searchParams.get('token');
        if (qTok && !resolvedToken) {
          resolvedToken = qTok;
        }
        if (qTok) {
          parsed.searchParams.delete('token');
          cleanUrl = parsed.toString().replace(/\/+$/, '');
        }
      } catch {
        // Keep cleanUrl as-is if URL parsing fails.
      }
      try {
        window.localStorage.setItem('valley_server_url', cleanUrl);
        if (resolvedToken) {
          window.localStorage.setItem('valley_server_token', resolvedToken);
        } else {
          window.localStorage.removeItem('valley_server_token');
        }
      } catch {
        // Ignore storage errors.
      }
      const otaWin = window as unknown as {
        __valleyOtaHandover?: (url: string, token?: string) => void;
      };
      if (typeof otaWin.__valleyOtaHandover === 'function') {
        otaWin.__valleyOtaHandover(cleanUrl, resolvedToken || undefined);
      } else {
        window.location.href = liveUrl;
      }
    }
  );
}

bootstrapNativeBridge();
