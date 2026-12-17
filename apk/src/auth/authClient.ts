import type { FlavorConfig } from '../colab/types';

export interface AuthSession {
  accessToken: string;
  email: string | null;
  expiresAtMs: number;
  scopes: string[];
}

export interface AuthClientOptions {
  flavor: FlavorConfig;
  webClientId: string;
}

/**
 * Credential Manager OAuth wrapper for Capacitor.
 * Keeps OAuth tokens strictly in memory (never written to localStorage).
 */
export class AuthClient {
  private session: AuthSession | null = null;
  private readonly flavor: FlavorConfig;
  private readonly webClientId: string;

  constructor(opts: AuthClientOptions) {
    this.flavor = opts.flavor;
    this.webClientId = opts.webClientId;
  }

  async signIn(): Promise<AuthSession> {
    const cap = (window as unknown as {
      Capacitor?: {
        Plugins?: {
          GoogleSignIn?: {
            initialize: (cfg: { clientId: string; scopes: string[] }) => Promise<void>;
            signIn: () => Promise<{ accessToken?: string; email?: string; expiresIn?: number }>;
            signOut: () => Promise<void>;
          };
        };
      };
    }).Capacitor;

    const plugin = cap?.Plugins?.GoogleSignIn;
    if (!plugin) {
      throw new Error(
        'Native GoogleSignIn plugin unavailable. Run inside the Capacitor Android build or provide a dev OAuth token via setDevToken().'
      );
    }

    await plugin.initialize({
      clientId: this.webClientId,
      scopes: this.flavor.oauthScopes,
    });
    const res = await plugin.signIn();
    if (!res.accessToken) {
      throw new Error('Google Sign-In completed without an access token.');
    }

    const ttlMs = ((res.expiresIn ?? 3300) - 120) * 1000;
    this.session = {
      accessToken: res.accessToken,
      email: res.email ?? null,
      expiresAtMs: Date.now() + Math.max(ttlMs, 60_000),
      scopes: this.flavor.oauthScopes,
    };
    return this.session;
  }

  /** Local browser/testing helper only. */
  setDevToken(accessToken: string, ttlSeconds = 3300, email: string | null = null): void {
    this.session = {
      accessToken,
      email,
      expiresAtMs: Date.now() + Math.max(ttlSeconds - 120, 60) * 1000,
      scopes: this.flavor.oauthScopes,
    };
  }

  async getAccessToken(): Promise<string> {
    if (!this.session || Date.now() >= this.session.expiresAtMs) {
      await this.signIn();
    }
    return this.session!.accessToken;
  }

  getEmail(): string | null {
    return this.session?.email ?? null;
  }

  async signOut(): Promise<void> {
    this.session = null;
    const cap = (window as unknown as {
      Capacitor?: { Plugins?: { GoogleSignIn?: { signOut: () => Promise<void> } } };
    }).Capacitor;
    await cap?.Plugins?.GoogleSignIn?.signOut?.();
  }
}
