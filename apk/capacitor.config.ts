import type { CapacitorConfig } from '@capacitor/cli';
import flavorsJson from './config/flavors.config.json';

type FlavorKey = 'personal' | 'public';
const rawFlavor = (process.env.VALLEY_FLAVOR ?? 'personal').toLowerCase();
const flavor: FlavorKey = rawFlavor === 'public' ? 'public' : 'personal';
const selected = flavorsJson.flavors[flavor];

const config: CapacitorConfig = {
  appId: selected.appId,
  appName: selected.appName,
  webDir: 'www',
  server: {
    androidScheme: 'https',
    cleartext: false,
    allowNavigation: [
      '*.prod.colab.dev',
      '*.*.prod.colab.dev',
      '*.prod.r.colab.dev',
      '*.*.prod.r.colab.dev',
      '*.r.colab.dev',
      '*.colab.dev',
      '*.googleusercontent.com',
      '*.*.googleusercontent.com',
      '*.colab.research.google.com',
      'colab.research.google.com',
      '*.trycloudflare.com',
      '*.ngrok-free.app',
      '*.ngrok.io',
      '*.run.app',
    ],
  },
  android: {
    allowMixedContent: false,
    captureInput: true,
    webContentsDebuggingEnabled: flavor === 'personal',
  },
};

export default config;
