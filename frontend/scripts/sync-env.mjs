import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootEnvPath = path.resolve(__dirname, '../../.env');
const outPath = path.resolve(__dirname, '../src/assets/env.js');

const KEYS = ['APP_NAME', 'APP_LOGO_PATH', 'APP_FAVICON_PATH', 'API_URL', 'WS_URL'];
const env = {};

if (fs.existsSync(rootEnvPath)) {
  const lines = fs.readFileSync(rootEnvPath, 'utf-8').split(/\r?\n/);
  for (const raw of lines) {
    const line = raw.trim();
    if (!line || line.startsWith('#') || !line.includes('=')) continue;
    const idx = line.indexOf('=');
    const key = line.slice(0, idx).trim();
    const val = line.slice(idx + 1).trim();
    if (KEYS.includes(key)) env[key] = val;
  }
}

fs.mkdirSync(path.dirname(outPath), { recursive: true });
fs.writeFileSync(
  outPath,
  `// Auto-generated from root .env by scripts/sync-env.mjs\nwindow.__ENV__ = ${JSON.stringify(env, null, 2)};\n`,
  'utf-8'
);
console.log('[sync-env] Updated src/assets/env.js from root .env');
