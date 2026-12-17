import releaseManifest from '../release/release_manifest.json';
import { ValleyLauncher } from './app/launcher';
import type { CloudConfig } from './bridge/valleyBridge';
import type { FlavorConfig, FlavorKey } from './colab/types';

declare const __VALLEY_FLAVOR__: FlavorKey;
declare const __VALLEY_FLAVOR_CONFIG__: FlavorConfig;
declare const __GCP_PROJECT_ID__: string | undefined;
declare const __OAUTH_WEB_CLIENT_ID__: string | undefined;

const CLOUD_CONFIG_STORAGE_KEY = 'valley_cloud_cfg_v1';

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

function buildBootstrapCommand(coldFolderPath: string | null): string {
  const coldDir = coldFolderPath
    ? `/content/drive/MyDrive/${coldFolderPath}`
    : '/content/cold/factory';
  return [
    'import os, subprocess',
    `cold = ${JSON.stringify(coldDir)}`,
    'os.makedirs("/content/hot", exist_ok=True)',
    'os.makedirs(cold, exist_ok=True)',
    'env = dict(os.environ)',
    'env["VALLEY_COLD"] = cold',
    'env["VALLEY_HOT"] = "/content/hot"',
    'subprocess.Popen(["python3", os.path.join(cold, "app_v16.py")], env=env, start_new_session=True)',
    'print("VALLEY_BOOTSTRAPPED")',
  ].join('\n');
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
      bootstrapCommand: buildBootstrapCommand(config.coldFolderPath),
      onCloudConfigChanged: saveStoredCloudConfig,
    },
    (status) => {
      window.dispatchEvent(new CustomEvent('valley-watchdog-status', { detail: status }));
    },
    (liveUrl) => {
      window.location.href = liveUrl;
    }
  );
}

bootstrapNativeBridge();
