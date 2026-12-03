// One-shot patch: zh nav label constant + subapp-008 step-4 click fix.
import fs from 'node:fs';

const base = 'C:/Users/c30085341/projects/OpenAN/integration-test/e2e-frontend/openan-portal/';

const lp = base + 'fixtures/locales.ts';
let c = fs.readFileSync(lp, 'utf8');
if (!c.includes('navRegistryCenterZh')) {
  const anchor = 'export const orchestrationApp = {';
  const ins = `/** Shipped zh nav labels (bundle-loader.js zhNames map, L294-306). */
export const navZh = {
  registryCenter: '注册中心', // zhNames['Registry Center']
} as const;

${anchor}`;
  c = c.replace(anchor, ins);
  fs.writeFileSync(lp, c, 'utf8');
  console.log('locales.ts: navZh added');
}

const sp = base + 'test-subapp-mount.spec.ts';
let s = fs.readFileSync(sp, 'utf8');
const oldS = `    // Step 4 —locale switch reaches a sub-app mounted after the switch (see result 4)
    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();`;
const newS = `    // Step 4 —locale switch reaches a sub-app mounted after the switch; the nav
    // labels are zh now (bundle-loader zhNames), so click the zh label (see result 4)
    await nav(page).getByRole('button', { name: navZh.registryCenter, exact: true }).click();`;
if (!s.includes(oldS)) throw new Error('step4 block not found');
s = s.replace(oldS, newS);
s = s.replace(`import { registryApp, orchestrationApp } from './fixtures/locales';`, `import { registryApp, orchestrationApp, navZh } from './fixtures/locales';`);
fs.writeFileSync(sp, s, 'utf8');
console.log('subapp spec: step4 patched');
