export interface ProviderKeys {
  GEMINI_API_KEY?: string;
  NVIDIA_API_KEY?: string;
  OPENROUTER_API_KEY?: string;
  GROQ_API_KEY?: string;
  OPENAI_API_KEY?: string;
  ANTHROPIC_API_KEY?: string;
  [customEnvKey: string]: string | undefined;
}

/**
 * In-memory API key vault with pluggable native secure storage adapter.
 * Keys are NEVER written to Google Drive, GitHub, or localStorage plaintext.
 */
export class SecretVault {
  private keys: ProviderKeys = {};

  setKeys(next: ProviderKeys): void {
    const cleaned: ProviderKeys = {};
    for (const [k, v] of Object.entries(next)) {
      const trimmed = (v ?? '').trim();
      if (trimmed) cleaned[k.toUpperCase()] = trimmed;
    }
    this.keys = cleaned;
  }

  getConfiguredNames(): string[] {
    return Object.keys(this.keys);
  }

  getMaskedSummary(): Record<string, string> {
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(this.keys)) {
      if (!v) continue;
      out[k] = v.length > 8 ? `${v.slice(0, 4)}••••${v.slice(-3)}` : '••••••••';
    }
    return out;
  }

  /** Builds a Python dict literal injected only over the authenticated Colab API channel. */
  toRuntimeEnvSnippet(): string {
    const payload = JSON.stringify(this.keys);
    return [
      'import os, json',
      `_valley_keys = json.loads(${JSON.stringify(payload)})`,
      'for _k, _v in _valley_keys.items():',
      '    if _v:',
      '        os.environ[_k] = _v',
      'print(f"[KEYS] Loaded {len(_valley_keys)} provider key(s) into runtime memory.")',
    ].join('\n');
  }

  clear(): void {
    this.keys = {};
  }
}
