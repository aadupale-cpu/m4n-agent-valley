import { buildValleyBootstrapCommand, extractLiveUrl } from '../colab/bootstrapScript';
import type { ColabClient } from '../colab/colabClient';
import type { ColabConnectionInfo } from '../colab/types';
import type { DriveStorage } from '../drive/driveStorage';
import type { SecretVault } from './secretVault';

export type ProvisionStepId =
  | 'env_check'
  | 'private_storage'
  | 'inject_keys'
  | 'pull_stack'
  | 'self_test'
  | 'register_watchdog'
  | 'launch_server';

export interface ProvisionProgress {
  stepIndex: number; // 1..7
  totalSteps: number; // 7
  id: ProvisionStepId;
  label: string;
  state: 'running' | 'done' | 'error';
  detail?: string;
}

export interface AutoProvisionOptions {
  colab: ColabClient;
  drive: DriveStorage;
  vault: SecretVault;
  runtimeId: string;
  conn: ColabConnectionInfo;
  releaseBaseUrl: string;
  onProgress: (p: ProvisionProgress) => void;
}

const STEPS: Array<{ id: ProvisionStepId; label: string }> = [
  { id: 'env_check', label: 'Checking GPU & disk' },
  { id: 'private_storage', label: 'Preparing private app storage' },
  { id: 'inject_keys', label: 'Passing your API keys securely' },
  { id: 'pull_stack', label: 'Fetching Agent Valley stack' },
  { id: 'self_test', label: 'Running health self-test' },
  { id: 'register_watchdog', label: 'Enabling watchdog heartbeat' },
  { id: 'launch_server', label: 'Launching floating glass island' },
];

/**
 * Zero-touch public onboarding: executes the Cells 1-6 + One-Time Run sequence
 * automatically inside the user's Colab runtime so they never open Drive, GitHub, or Colab.
 */
export async function runAutoProvision(opts: AutoProvisionOptions): Promise<string> {
  const emit = (idx: number, state: ProvisionProgress['state'], detail?: string) => {
    const s = STEPS[idx];
    opts.onProgress({
      stepIndex: idx + 1,
      totalSteps: STEPS.length,
      id: s.id,
      label: s.label,
      state,
      detail,
    });
  };

  // Step 1 — Environment & GPU Check (Cell 1)
  emit(0, 'running');
  const envCheck = await opts.colab.executeCode(
    opts.runtimeId,
    [
      'import os, shutil, sys',
      'os.makedirs("/content/hot", exist_ok=True)',
      'os.makedirs("/content/cold", exist_ok=True)',
      'free_gb = shutil.disk_usage("/content/hot").free / (1024**3)',
      'print(f"py={sys.version.split()[0]} free_gb={free_gb:.1f}")',
    ].join('\n')
  );
  if (envCheck.status === 'ERROR') {
    emit(0, 'error', envCheck.stderr || 'Environment check failed');
    throw new Error(envCheck.stderr || 'Environment check failed');
  }
  emit(0, 'done', envCheck.stdout.trim());

  // Step 2 — Private appDataFolder init (Cell 2 — zero manual Drive setup)
  emit(1, 'running');
  const existing = await opts.drive.listFiles('valley_state.json');
  if (existing.length === 0) {
    await opts.drive.upsertTextFile(
      'valley_state.json',
      JSON.stringify({ initializedAt: new Date().toISOString(), version: 'v16' }, null, 2)
    );
  }
  emit(1, 'done', existing.length === 0 ? 'Initialized private storage' : 'Existing state detected');

  // Step 3 — Inject user API keys into runtime RAM only (Cell 3)
  emit(2, 'running');
  const keyNames = opts.vault.getConfiguredNames();
  if (keyNames.length === 0) {
    emit(2, 'error', 'Add at least one API key before launching.');
    throw new Error('At least one API key is required.');
  }
  const keyRes = await opts.colab.executeCode(opts.runtimeId, opts.vault.toRuntimeEnvSnippet());
  if (keyRes.status === 'ERROR') {
    emit(2, 'error', keyRes.stderr || 'Key injection failed');
    throw new Error(keyRes.stderr || 'Key injection failed');
  }
  emit(2, 'done', `${keyNames.length} provider key(s) loaded in RAM`);

  // Step 4 — Fetch core stack from public GitHub raw / pinned release (Cell 4)
  emit(3, 'running');
  const pullCode = [
    'import os, shutil, urllib.request',
    'raw_base = "https://raw.githubusercontent.com/aadupale-cpu/m4n-agent-valley/main/factory"',
    'os.makedirs("/content/cold/factory/web", exist_ok=True)',
    'assets = {',
    '    "majorana_brain.py": "/content/cold/factory/majorana_brain.py",',
    '    "autosim_engine.py": "/content/cold/factory/autosim_engine.py",',
    '    "role_skills_manifest.json": "/content/cold/factory/role_skills_manifest.json",',
    '    "app_v16.py": "/content/cold/factory/app_v16.py",',
    '    "web/valley_v16.html": "/content/cold/factory/web/valley_v16.html",',
    '}',
    'for rel, dst in assets.items():',
    '    if not os.path.exists(dst) or os.path.getsize(dst) == 0:',
    '        urllib.request.urlretrieve(f"{raw_base}/{rel}", dst)',
    'shutil.copy2("/content/cold/factory/web/valley_v16.html", "/content/cold/factory/valley_v16.html")',
    'print(f"ready={len(assets)}")',
  ].join('\n');
  const pullRes = await opts.colab.executeCode(opts.runtimeId, pullCode);
  if (pullRes.status === 'ERROR') {
    emit(3, 'error', pullRes.stderr || 'Failed to fetch stack');
    throw new Error(pullRes.stderr || 'Failed to fetch stack');
  }
  emit(3, 'done', 'Factory stack staged');

  // Step 5 — Health self-test (Cell 5)
  emit(4, 'running');
  const testRes = await opts.colab.executeCode(
    opts.runtimeId,
    [
      'import py_compile',
      'for f in ["majorana_brain.py", "autosim_engine.py", "app_v16.py"]:',
      '    py_compile.compile(f"/content/cold/factory/{f}", doraise=True)',
      'print("SELF_TEST_OK")',
    ].join('\n')
  );
  if (testRes.status === 'ERROR') {
    emit(4, 'error', testRes.stderr || 'Self-test failed');
    throw new Error(testRes.stderr || 'Self-test failed');
  }
  emit(4, 'done', 'All Python modules passed');

  // Step 6 — Register watchdog metadata (Cell 6)
  emit(5, 'running');
  await opts.colab.putProxyFile(
    opts.conn,
    'hot/watchdog_meta.json',
    JSON.stringify({ runtimeId: opts.runtimeId, startedAt: new Date().toISOString() }, null, 2)
  );
  emit(5, 'done', 'Heartbeat armed');

  // Step 7 — One-Time Run detached launch + cloudflared HTTPS tunnel
  emit(6, 'running');
  const launchRes = await opts.colab.executeCode(
    opts.runtimeId,
    buildValleyBootstrapCommand({ coldFolderPath: null })
  );
  if (launchRes.status === 'ERROR') {
    emit(6, 'error', launchRes.stderr || 'Server launch failed');
    throw new Error(launchRes.stderr || 'Server launch failed');
  }
  const liveUrl = extractLiveUrl(launchRes.stdout);
  if (!liveUrl) {
    emit(6, 'error', 'Tunnel URL not returned');
    throw new Error(`Tunnel URL missing from launch output: ${launchRes.stdout.slice(0, 240)}`);
  }
  emit(6, 'done', 'Live!');
  return liveUrl;
}
