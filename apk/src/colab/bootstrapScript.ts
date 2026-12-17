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
 * 3. Starts app_v16.py on port 8765 via reparented nohup daemon and waits for /api/health == 200.
 * 4. Starts or reuses a cloudflared quick tunnel (--protocol http2 over TCP/443, reparented daemon),
 *    waits for "Registered tunnel connection" AND live HTTP 200 on /api/health, and prints
 *    VALLEY_LIVE_URL=<https://...>.
 */
export function buildValleyBootstrapCommand(opts: BootstrapScriptOptions): string {
  const driveCold = opts.coldFolderPath
    ? `/content/drive/MyDrive/${opts.coldFolderPath.replace(/\/factory\/?$/, '')}`
    : '';
  const rawBase = (opts.rawFactoryBaseUrl || DEFAULT_RAW_FACTORY_BASE).replace(/\/$/, '');

  return [
    'import os, re, shlex, shutil, stat, subprocess, sys, time, urllib.request',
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
    'def http_ok(url, timeout=4):',
    '    try:',
    '        req = urllib.request.Request(url, headers={"User-Agent": "m4n-valley-probe/16", "Cache-Control": "no-cache"})',
    '        with urllib.request.urlopen(req, timeout=timeout) as r:',
    '            return 200 <= r.status < 300',
    '    except Exception:',
    '        return False',
    'def spawn_detached(cmd, cwd, env, log_path):',
    '    quoted = " ".join(shlex.quote(c) for c in cmd)',
    '    shell_cmd = f"nohup {quoted} </dev/null >{shlex.quote(log_path)} 2>&1 &"',
    '    subprocess.Popen(["/bin/bash", "-c", shell_cmd], cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)',
    'if not http_ok("http://127.0.0.1:8765/api/health", 2) and not http_ok("http://127.0.0.1:8765/", 2):',
    '    env = dict(os.environ)',
    '    env["COLD"] = COLD',
    '    env["HOT"] = HOT',
    '    env["VALLEY_COLD"] = FACTORY',
    '    env["VALLEY_HOT"] = HOT',
    '    spawn_detached([sys.executable, os.path.join(FACTORY, "app_v16.py")], FACTORY, env, "/tmp/valley_app.log")',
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
    'def read_cf_log():',
    '    return open(cf_log, "r", errors="ignore").read() if os.path.exists(cf_log) else ""',
    'def read_cf_url():',
    '    m = re.findall(r"https://[a-z0-9-]+\\.trycloudflare\\.com", read_cf_log())',
    '    return m[-1] if m else ""',
    'def cf_running():',
    '    return subprocess.run(["pgrep", "-f", "cloudflared tunnel"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0',
    'live_url = read_cf_url() if cf_running() else ""',
    'if not (live_url and (http_ok(f"{live_url}/api/health", 4) or http_ok(f"{live_url}/", 4))):',
    '    cf_bin = shutil.which("cloudflared") or "/tmp/cloudflared"',
    '    if not os.path.exists(cf_bin):',
    '        urllib.request.urlretrieve("https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64", cf_bin)',
    '        os.chmod(cf_bin, os.stat(cf_bin).st_mode | stat.S_IEXEC)',
    '    live_url = ""',
    '    for attempt in range(2):',
    '        subprocess.run(["pkill", "-f", "cloudflared tunnel"], check=False)',
    '        time.sleep(0.6)',
    '        spawn_detached([cf_bin, "tunnel", "--protocol", "http2", "--url", "http://127.0.0.1:8765", "--no-autoupdate"], "/tmp", dict(os.environ), cf_log)',
    '        cand = ""',
    '        connected = False',
    '        for _ in range(50):',
    '            txt = read_cf_log()',
    '            m = re.findall(r"https://[a-z0-9-]+\\.trycloudflare\\.com", txt)',
    '            if m: cand = m[-1]',
    '            if cand and ("Registered tunnel connection" in txt or "registered tunnel connection" in txt.lower()):',
    '                connected = True',
    '                break',
    '            time.sleep(0.5)',
    '        if cand:',
    '            for _ in range(24):',
    '                if http_ok(f"{cand}/api/health", 4) or http_ok(f"{cand}/", 4):',
    '                    live_url = cand',
    '                    break',
    '                time.sleep(1.0)',
    '        if live_url:',
    '            break',
    '    if not live_url:',
    '        tail = read_cf_log()[-900:]',
    '        raise RuntimeError(f"cloudflared tunnel did not become reachable (avoiding Error 1033). Running={cf_running()} Log:\\n{tail}")',
    'print(f"VALLEY_LIVE_URL={live_url}")',
  ].join('\n');
}

export function extractLiveUrl(stdout: string): string | null {
  const m = stdout.match(/VALLEY_LIVE_URL=(https:\/\/[^\s"'<>]+)/);
  return m ? m[1].replace(/\/$/, '') : null;
}
