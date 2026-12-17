#!/usr/bin/env node
import { build } from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');

const rawFlavor = (process.argv[2] || process.env.VALLEY_FLAVOR || 'public').toLowerCase();
const flavor = rawFlavor === 'personal' ? 'personal' : 'public';

const flavorsJson = JSON.parse(
  fs.readFileSync(path.join(rootDir, 'config/flavors.config.json'), 'utf8')
);
const selectedConfig = flavorsJson.flavors[flavor];
if (!selectedConfig) {
  throw new Error(`Unknown flavor in flavors.config.json: ${flavor}`);
}

// Never leak local personal env vars into public builds.
const gcpProjectId = flavor === 'personal' ? (process.env.GCP_PROJECT_ID || '') : (process.env.PUBLIC_GCP_PROJECT_ID || '');
const oauthWebClientId = flavor === 'personal' ? (process.env.OAUTH_WEB_CLIENT_ID || '') : (process.env.PUBLIC_OAUTH_WEB_CLIENT_ID || '');

await build({
  entryPoints: [path.join(rootDir, 'src/main.ts')],
  outfile: path.join(rootDir, 'www/valley-bridge.js'),
  bundle: true,
  format: 'iife',
  platform: 'browser',
  target: ['es2022'],
  sourcemap: false,
  minify: flavor === 'public',
  define: {
    __VALLEY_FLAVOR__: JSON.stringify(flavor),
    __VALLEY_FLAVOR_CONFIG__: JSON.stringify(selectedConfig),
    __GCP_PROJECT_ID__: JSON.stringify(gcpProjectId),
    __OAUTH_WEB_CLIENT_ID__: JSON.stringify(oauthWebClientId),
  },
});

console.log(`[OK] Bundled www/valley-bridge.js (flavor=${flavor})`);
