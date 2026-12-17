import { Capacitor } from '@capacitor/core';
import { GoogleSignIn } from '@capawesome/capacitor-google-sign-in';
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
 * Credential Manager OAuth wrapper for Capacitor (@capawesome/capacitor-google-sign-in).
 * Keeps OAuth tokens strictly in memory (never written to localStorage).
 */
export class AuthClient {
  private session: AuthSession | null = null;
  private readonly flavor: FlavorConfig;
  private webClientId: string;

  constructor(opts: AuthClientOptions) {
    this.flavor = opts.flavor;
    this.webClientId = opts.webClientId.trim();
  }

  setWebClientId(webClientId: string): void {
    this.webClientId = webClientId.trim();
  }

  getWebClientId(): string {
    return this.webClientId;
  }

  async signIn(): Promise<AuthSession> {
    if (!Capacitor.isNativePlatform()) {
      throw new Error(
        'Native Google Sign-In requires running inside the installed Android APK (or call setDevToken() in browser dev mode).'
      );
    }

    if (!this.webClientId || this.webClientId.includes('your-web-client-id')) {
      throw new Error(
        'Missing OAuth Web Client ID. Open Cloud & OAuth Settings below and paste your Google Cloud Web Client ID (*.apps.googleusercontent.com).'
      );
    }

    await GoogleSignIn.initialize({
      clientId: this.webClientId,
      scopes: this.flavor.oauthScopes,
    });

    const res = await GoogleSignIn.signIn();
    if (!res.accessToken) {
      throw new Error(
        'Google Sign-In succeeded without an OAuth access token. Ensure Colab/Drive scopes are enabled on your Google Cloud OAuth consent screen.'
      );
    }

    // Access tokens typically live ~1 hour; proactively refresh before expiry.
    const ttlMs = 50 * 60_000;
    this.session = {
      accessToken: res.accessToken,
      email: res.email ?? null,
      expiresAtMs: Date.now() + ttlMs,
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
    if (Capacitor.isNativePlatform()) {
      await GoogleSignIn.signOut();
    }
  }
}
