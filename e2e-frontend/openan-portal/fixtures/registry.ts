import { request as playwrightRequest, expect, type APIRequestContext } from '@playwright/test';
import { env } from './env';

/**
 * AgentCard fixture client for the Registry Center (test-plan §6.3).
 *
 * The card shape mirrors the sample fixture of the openan-installation suite
 * (e2e/openan-installation/utils/agentcard.py): a minimal a2a AgentCard.
 * Base URL comes from REGISTRY_API_URL (fallback REGISTRY_CENTER_URL); the
 * optional mTLS client certificate (REGISTRY_CLIENT_CERT/KEY) is applied for
 * deployments running owner isolation in strict mode.
 */

export const FIXTURE_ORG = 'FITPortal';

export interface FixtureAgentCard {
  name: string;
  description: string;
  version: string;
  provider: { organization: string };
  capabilities: Record<string, never>;
  defaultInputModes: string[];
  defaultOutputModes: string[];
  skills: Array<{ id: string; name: string; description: string; tags: string[] }>;
}

export function makeFixtureCard(name: string, organization: string = FIXTURE_ORG): FixtureAgentCard {
  return {
    name,
    description: `Fixture AgentCard created by the openan-portal FIT suite (${name})`,
    version: '1.0.0',
    provider: { organization },
    capabilities: {},
    defaultInputModes: ['text'],
    defaultOutputModes: ['text'],
    skills: [
      {
        id: 'fit-portal-verify',
        name: 'fit-portal-verify',
        description: 'Portal FIT fixture verification skill',
        tags: ['fit'],
      },
    ],
  };
}

export interface RegistryApi {
  context: APIRequestContext;
  baseURL: string;
}

export async function openRegistryApi(): Promise<RegistryApi> {
  const baseURL = env.registryApiUrl();
  const clientCertificates = [];
  const certPath = env.registryClientCert();
  const keyPath = env.registryClientKey();
  if (certPath && keyPath) {
    clientCertificates.push({ origin: new URL(baseURL).origin, certPath, keyPath });
  }
  const context = await playwrightRequest.newContext({ baseURL, clientCertificates, ignoreHTTPSErrors: true });
  return { context, baseURL };
}

const cardPath = (card: FixtureAgentCard): string =>
  `/rest/v1/registry-center/agent-cards/${encodeURIComponent(card.provider.organization)}/${encodeURIComponent(card.name)}`;

export async function createAgentCard(registry: RegistryApi, card: FixtureAgentCard): Promise<number> {
  const resp = await registry.context.post('/rest/v1/registry-center/agent-cards', {
    data: { agentCards: [card] },
  });
  // 409 = identical leftover card of a previously aborted run; teardown
  // deletes it either way, so the create is treated as idempotent.
  expect([201, 409], 'AgentCard fixture registration must return 201 (or 409 for a leftover fixture)').toContain(resp.status());
  return resp.status();
}

export async function fetchAgentCard(
  registry: RegistryApi,
  card: FixtureAgentCard,
): Promise<{ status: number; agentCards: Array<Record<string, unknown>> }> {
  const resp = await registry.context.get(cardPath(card));
  const body = (await resp.json().catch(() => ({}))) as { agentCards?: Array<Record<string, unknown>> };
  return { status: resp.status(), agentCards: body.agentCards ?? [] };
}

/** Delete the fixture and assert the deletion took effect (empty detail query). */
export async function deleteAgentCard(registry: RegistryApi, card: FixtureAgentCard): Promise<void> {
  const resp = await registry.context.delete(cardPath(card));
  expect(resp.status(), `DELETE ${card.provider.organization}/${card.name} must return 200`).toBe(200);
  const after = await fetchAgentCard(registry, card);
  expect(after.status, 'post-delete detail query must return 200').toBe(200);
  expect(after.agentCards, 'post-delete detail query must return an empty list').toHaveLength(0);
}
