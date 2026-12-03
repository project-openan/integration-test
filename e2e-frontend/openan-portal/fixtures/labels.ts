import type { TestAnnotation } from '@playwright/test';

/**
 * Mandatory label set per case (test-plan §5.3; skills/e2e-test-code-gen/references/js.md).
 * Rendered as Playwright test.describe/test annotations.
 */
export function caseLabels(
  caseId: string,
  opts: { priority: 'P0' | 'P1' | 'P2'; execution: 'smoke' | 'full'; components: string },
): TestAnnotation[] {
  return [
    { type: 'feature', description: 'openan-portal' },
    { type: 'environment', description: 'with-workload-cluster' },
    { type: 'components', description: opts.components },
    { type: 'priority', description: opts.priority },
    { type: 'execution', description: opts.execution },
    { type: 'case_id', description: caseId },
    { type: 'milestone', description: '26-winter' },
  ];
}
