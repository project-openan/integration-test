// One-shot repair: fix GBK-mangled em-dashes in spec files + move captures before goto.
import fs from 'node:fs';

const base = 'C:/Users/c30085341/projects/OpenAN/integration-test/e2e-frontend/openan-portal/';

function fixFile(rel, replacements) {
  const p = base + rel;
  let c = fs.readFileSync(p, 'utf8');
  const before = c;
  c = c.replaceAll('\u9885?', '—'); // GBK double-encoded em-dash
  for (const [from, to] of replacements) {
    if (!c.includes(from)) throw new Error(`NOT FOUND in ${rel}: ${from.slice(0, 80)}`);
    c = c.replace(from, to);
  }
  fs.writeFileSync(p, c, 'utf8');
  console.log(`${rel}: ${before === c ? 'no change' : 'updated'}`);
}

fixFile('test-plugin-registry.spec.ts', [
  [
    `    // Step 1 — intercept the manifest before the first navigation, then sign in (see result 1)\n    await page.route('**/plugins/observation-center/plugin.manifest.json', (route) =>`,
    `    // Step 1 — intercept the manifest before the first navigation, then sign in (see result 1)\n    // The login redirect already mounts /registry, so capture from the start.\n    const { responses: bootResponses } = captureResponses(page, new RegExp(\`\${MANAGE_PATTERN.source}|\${WORKFLOWS_PATTERN.source}\`));\n    await page.route('**/plugins/observation-center/plugin.manifest.json', (route) =>`,
  ],
  [
    `    const { responses: bootResponses } = captureResponses(page, new RegExp(\`\${MANAGE_PATTERN.source}|\${WORKFLOWS_PATTERN.source}\`));\n    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();\n    await expect(page).toHaveURL(/\\/registry$/);\n    await expectManageOk(bootResponses);\n    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();`,
    `    await nav(page).getByRole('button', { name: 'Registry Center', exact: true }).click();\n    await expect(page).toHaveURL(/\\/registry$/);\n    await expectManageOk(bootResponses);\n    await nav(page).getByRole('button', { name: 'Orchestration Center', exact: true }).click();`,
  ],
]);
