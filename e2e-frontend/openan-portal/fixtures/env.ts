/**
 * Environment contract for the openan-portal FIT suite.
 *
 * Values come from the process environment (CI injects them; locally source
 * e2e/.env). Hardcoding credentials or hosts is forbidden
 * (openan-portal-test-plan.md §6.3/§6.4).
 */

function required(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(
      `Missing required environment variable ${name}. Copy e2e/.env.template to e2e/.env, ` +
        `fill it in, and load it before running this suite (see e2e-frontend/openan-portal/README.md).`,
    );
  }
  return value.replace(/\/+$/, '');
}

function optional(name: string): string | undefined {
  const value = process.env[name];
  return value && value.trim() ? value : undefined;
}

export const env = {
  /** Portal entry, e.g. http://<ingress-host>:8080 */
  portalUrl: (): string => required('PORTAL_URL'),
  /** Built-in admin account of the deployed orchestration-center user store */
  adminUser: (): string => required('PORTAL_ADMIN_USER'),
  adminPassword: (): string => required('PORTAL_ADMIN_PASSWORD'),
  /**
   * Registry Center API base used for AgentCard fixtures
   * (`/rest/v1/registry-center` is appended by the fixture client).
   * Falls back to the shared REGISTRY_CENTER_URL of the backend suites.
   */
  registryApiUrl: (): string => {
    const url = optional('REGISTRY_API_URL') ?? optional('REGISTRY_CENTER_URL');
    if (!url) {
      throw new Error(
        'Missing environment variable REGISTRY_API_URL (or REGISTRY_CENTER_URL fallback) for AgentCard fixtures.',
      );
    }
    return url.replace(/\/+$/, '');
  },
  /** Optional mTLS client certificate for registry fixture calls (owner isolation) */
  registryClientCert: (): string | undefined => optional('REGISTRY_CLIENT_CERT'),
  registryClientKey: (): string | undefined => optional('REGISTRY_CLIENT_KEY'),
  /**
   * Password for the disposable self-registered non-admin fixture account.
   * This is NOT a real credential — the account is created and deleted by the
   * case itself (FIT-openan-portal-portal-shell-008 / plugin-registry-009).
   */
  testUserPassword: (): string => optional('PORTAL_TEST_USER_PASSWORD') ?? 'FitPortal#2026x',
  /**
   * Environment-provider-provisioned non-admin account; when set, the
   * non-admin cases use it instead of self-registering fit-nonadmin
   * (CSV precondition 2 of portal-shell-008).
   */
  nonAdminUser: (): string | undefined => optional('PORTAL_NONADMIN_USER'),
  nonAdminPassword: (): string | undefined => optional('PORTAL_NONADMIN_PASSWORD'),
};
