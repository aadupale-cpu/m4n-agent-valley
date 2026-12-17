import flavorsJson from '../../config/flavors.config.json';
import type { FlavorConfig, FlavorKey } from '../colab/types';

export function resolveFlavorConfig(raw: string | undefined): { key: FlavorKey; config: FlavorConfig } {
  const key: FlavorKey = (raw ?? 'personal').toLowerCase() === 'public' ? 'public' : 'personal';
  return {
    key,
    config: flavorsJson.flavors[key] as FlavorConfig,
  };
}
