const DEFAULT_RAW_FACTORY_BASE =
  'https://raw.githubusercontent.com/aadupale-cpu/m4n-agent-valley/main/factory';

export interface BootstrapScriptOptions {
  coldFolderPath: string | null;
  rawFactoryBaseUrl?: string;
}

/**
 * Generates a self-contained Python bootstrap script executed inside the Colab runtime:
 * 1. Resolves COLD workspace (mounted Drive if available, otherwise /content/cold).
 * 2. Ensures factory stack files exist (downloads from public GitHub raw if missing).
 * 3. Starts app_v16.py on port 8765 and waits until /api/health responds HTTP 200.
 * 4. Starts or reuses a cloudflared quick tunnel to port 8765 and prints VALLEY_LIVE_URL=<https://...>.
 */
export function buildValleyBootstrapCommand(opts: BootstrapScriptOptions): string {
  const driveCold = opts.coldFolderPath
    ? `/content/drive/MyDrive/${opts.coldFolderPath.replace(/\/factory\/?$/, '')}`
    : '';
  const rawBase = (opts.rawFactoryBaseUrl || DEFAULT_RAW_FACTORY_BASE).replace(/\/$/, '');

  return [
    'import os, re, shutil, stat, subprocess, sys, time, urllib.request',
    `DRIVE_COLD = ${JSON.stringify(driveCold)}`,
    `RAW_BASE = ${JSON.stringify(rawBase)}`,
    'COLD = DRIVE_COLD if (DRIVE_COLD and os.path.isdir(DRIVE_COLD)) else "/content/cold"',
    'HOT = "/content/hot"',
    'FACTORY = os.path.join(COLD, "factory")',
    'WEB_DIR = os.path.join(FACTORY, "web")',
    'os.makedirs(HOT, exist_ok=True)',
    'os.makedirs(WEB_DIR, exist_ok=True)',
    'assets = [',
    '    ("majorana_brain.py", os.path.join(FACTORY, "majorana_brain.py")),',
    '    ("autosim_engine.py", os.path.join(FACTORY, "autosim_engine.py")),',
    '    ("role_skills_manifest.json", os.path.join(FACTORY, "role_skills_manifest.json")),',
    '    ("app_v16.py", os.path.join(FACTORY, "app_v16.py")),',
    '    ("web/valley_v16.html", os.path.join(WEB_DIR, "valley_v16.html")),',
    ']',
    'for rel, dst in assets:',
    '    if not os.path.exists(dst) or os.path.getsize(dst) == 0:',
    '        urllib.request.urlretrieve(f"{RAW_BASE}/{rel}", dst)',
    'v16_web = os.path.join(WEB_DIR, "valley_v16.html")',
    'v16_sib = os.path.join(FACTORY, "valley_v16.html")',
    'if os.path.exists(v16_web) and not os.path.exists(v16_sib):',
    '    shutil.copy2(v16_web, v16_sib)',
    'def http_ok(url, timeout=3):',
    '    try:',
    '        with urllib.request.urlopen(url, timeout=timeout) as r:',
    '            return 200 <= r.status < 400',
    '    except Exception:',
    '        return False',
    'if not http_ok("http://127.0.0.1:8765/api/health", 2) and not http_ok("http://127.0.0.1:8765/", 2):',
    '    env = dict(os.environ)',
    '    env["COLD"] = COLD',
    '    env["HOT"] = HOT',
    '    env["VALLEY_COLD"] = FACTORY',
    '    env["VALLEY_HOT"] = HOT',
    '    log_f = open("/tmp/valley_app.log", "wb")',
    '    subprocess.Popen([sys.executable, os.path.join(FACTORY, "app_v16.py")], cwd=FACTORY, env=env, stdout=log_f, stderr=subprocess.STDOUT, start_new_session=True)',
    '    ready = False',
    '    for _ in range(30):',
    '        if http_ok("http://127.0.0.1:8765/api/health", 1) or http_ok("http://127.0.0.1:8765/", 1):',
    '            ready = True',
    '            break',
    '        time.sleep(0.5)',
    '    if not ready:',
    '        tail = open("/tmp/valley_app.log", "r", errors="ignore").read()[-1200:] if os.path.exists("/tmp/valley_app.log") else ""',
    '        raise RuntimeError(f"app_v16.py failed to start on port 8765. Log:\\n{tail}")',
    'cf_log = "/tmp/valley_cf.log"',
    'def read_cf_url():',
    '    if not os.path.exists(cf_log): return ""',
    '    txt = open(cf_log, "r", errors="ignore").read()',
    '    m = re.findall(r"https://[a-z0-9-]+\\.trycloudflare\\.com", txt)',
    '    return m[-1] if m else ""',
    'live_url = read_cf_url()',
    'if not (live_url and http_ok(f"{live_url}/", 4)):',
    '    cf_bin = shutil.which("cloudflared") or "/tmp/cloudflared"',
    '    if not os.path.exists(cf_bin):',
    '        urllib.request.urlretrieve("https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64", cf_bin)',
    '        os.chmod(cf_bin, os.stat(cf_bin).st_mode | stat.S_IEXEC)',
    '    subprocess.run(["pkill", "-f", "cloudflared tunnel"], check=False)',
    '    cf_f = open(cf_log, "wb")',
    '    subprocess.Popen([cf_bin, "tunnel", "--url", "http://127.0.0.1:8765", "--no-autoupdate"], stdout=cf_f, stderr=subprocess.STDOUT, start_new_session=True)',
    '    live_url = ""',
    '    for _ in range(50):',
    '        live_url = read_cf_url()',
    '        if live_url:',
    '            break',
    '        time.sleep(0.5)',
    '    if not live_url:',
    '        tail = open(cf_log, "r", errors="ignore").read()[-800:] if os.path.exists(cf_log) else ""',
    '        raise RuntimeError(f"cloudflared tunnel failed to emit public URL. Log:\\n{tail}")',
    '    for _ in range(20):',
    '        if http_ok(f"{live_url}/", 3):',
    '            break',
    '        time.sleep(0.5)',
    'print(f"VALLEY_LIVE_URL={live_url}")',
  ].join('\n');
}

export function extractLiveUrl(stdout: string): string | null {
  const m = stdout.match(/VALLEY_LIVE_URL=(https:\/\/[^\s"'<>]+)/);
  return m ? m[1].replace(/\/$/, '') : null;
}
