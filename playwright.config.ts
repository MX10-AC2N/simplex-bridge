import { defineConfig, devices } from '@playwright/test';

/**
 * Tests de bout en bout.
 *
 * Ils sont exécutés sur le **build de production**, pas sur le serveur de
 * développement : ce qui part en ligne est ce qui est testé. Le serveur est
 * lancé par Playwright lui-même (webServer), sur un port fixe.
 *
 * Variables d'environnement :
 *  - E2E_BASE_URL : tester une application déjà en ligne (déploiement) ;
 *  - E2E_PORT     : port du serveur local (4173 par défaut).
 */

const PORT = Number(process.env.E2E_PORT ?? 4173);
const baseURL = process.env.E2E_BASE_URL ?? `http://127.0.0.1:${PORT}`;

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/*.spec.ts',
  // Une application dense : on laisse le temps au rendu des graphiques.
  timeout: 60_000,
  expect: { timeout: 15_000 },
  // Les tests partagent le même serveur : on les exécute l'un après l'autre.
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI
    ? [['github'], ['html', { open: 'never', outputFolder: 'e2e/rapport' }]]
    : [['list']],
  use: {
    baseURL,
    // Les montants et les dates sont ceux de la France, pas de la machine.
    locale: 'fr-FR',
    timezoneId: 'Europe/Paris',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `npm run build && npx vite preview --port ${PORT} --strictPort --host 127.0.0.1`,
    url: baseURL,
    env: { BASE_PATH: './' },
    reuseExistingServer: !process.env.CI,
    timeout: 300_000,
  },
});
