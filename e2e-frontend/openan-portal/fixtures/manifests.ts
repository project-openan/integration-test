import { expect, type APIRequestContext } from '@playwright/test';

/**
 * Plugin manifest reader + nav model.
 *
 * The nav model replicates the shell's own generation logic so cases assert
 * the *contract* (manifest-driven nav) instead of a hard-coded label list:
 *  - PortalApp.jsx loadAllPlugins: bundle manifests sorted by menu[0].order,
 *    duplicate id/route rejection
 *  - header/index.jsx menuItems: flatten menu[] sorted by `order`, group
 *    items sharing a `group` label into a dropdown positioned by the group's
 *    minimal child order
 *  - bundle-loader.js: labelKey containing ':' is rewritten to
 *    `label ?? manifest.name` (bundle manifests ship no locale files)
 */

export const ENABLED_BUNDLE_IDS = [
  'registry-center',
  'orchestration-center',
  'observation-center',
  'virtual-showroom',
  'an-ontology',
  'scenario-showcase',
] as const;

/**
 * Source plugins enabled by plugins/plugin-overrides.json. They compile into
 * the main bundle (no /plugins/<id>/ manifest), so their menu entries enter
 * the nav model as pinned definitions from plugins/<id>/plugin.manifest.js
 * (execution-center 0.2.4: two menu entries in group "Execution Center").
 * labelKey carries the resolved label (no ':' → passes the rewrite unchanged).
 */
export const SOURCE_PLUGIN_MENUS: Array<Pick<PluginManifest, 'id' | 'name' | 'menu'>> = [
  {
    id: 'execution-center',
    name: 'Execution Center',
    menu: [
      { id: 'execution', labelKey: 'Workflow Execution', order: 3, route: '/execution', group: 'Execution Center' },
      { id: 'execution-stats', labelKey: 'Execution Statistics', order: 4, route: '/execution-stats', group: 'Execution Center' },
    ],
  },
  {
    id: 'skill-center',
    name: 'Skill Center',
    menu: [{ id: 'skills', labelKey: 'Skill Center', order: 6, route: '/skills' }],
  },
];

export interface MenuItem {
  id: string;
  labelKey?: string;
  label?: string;
  order?: number;
  route: string;
  group?: string;
  permissions?: string[];
}

export interface PluginManifest {
  id: string;
  name: string;
  version: string;
  menu?: MenuItem[];
  routes?: Array<{ path: string; menuId?: string; componentExport?: string; keepMounted?: boolean; permissions?: string[] }>;
  backend?: { gateway?: string; authScope?: string };
  entry?: string;
  css?: string;
  [key: string]: unknown;
}

export const manifestUrl = (portalBase: string, id: string): string =>
  `${portalBase}/plugins/${id}/plugin.manifest.json`;

export const MANIFEST_PATTERN = /\/plugins\/([^/]+)\/plugin\.manifest\.json/;

export async function fetchManifest(request: APIRequestContext, portalBase: string, id: string): Promise<{ status: number; manifest: PluginManifest | null }> {
  const resp = await request.get(manifestUrl(portalBase, id));
  if (resp.status() !== 200) return { status: resp.status(), manifest: null };
  const manifest = (await resp.json()) as PluginManifest;
  return { status: resp.status(), manifest };
}

/** All six enabled bundle manifests of the deployed portal, fetched fresh. */
export async function fetchEnabledManifests(request: APIRequestContext, portalBase: string): Promise<PluginManifest[]> {
  const manifests: PluginManifest[] = [];
  for (const id of ENABLED_BUNDLE_IDS) {
    const { manifest } = await fetchManifest(request, portalBase, id);
    expect(manifest, `manifest of ${id} must be served`).toBeTruthy();
    manifests.push(manifest as PluginManifest);
  }
  return manifests;
}

export interface NavEntryFlat {
  kind: 'flat';
  label: string;
  order: number;
}

export interface NavEntryGroup {
  kind: 'group';
  label: string;
  order: number;
  children: Array<{ label: string; route: string }>;
}

export type NavEntry = NavEntryFlat | NavEntryGroup;

/** bundle-loader.js L309-314: rewrite namespaced labelKeys to a plain label. */
function rewriteLabel(manifest: PluginManifest, item: MenuItem): string {
  const labelKey = item.labelKey ?? '';
  if (labelKey.includes(':')) return item.label ?? manifest.name;
  return labelKey;
}

/**
 * Compute the expected nav entries (flat + grouped, ordered) from the served
 * bundle manifests, mirroring header/index.jsx L71-97.
 */
export function computeNavModel(bundleManifests: PluginManifest[]): NavEntry[] {
  interface Item extends MenuItem {
    label: string;
    pluginId: string;
    owner: PluginManifest;
  }
  const inputs = [
    ...bundleManifests,
    ...SOURCE_PLUGIN_MENUS.map((s) => ({ id: s.id, name: s.name, version: '0.1.0', menu: s.menu, routes: [] as Array<{ path: string }> })),
  ];
  const items: Item[] = inputs.flatMap((m) =>
    (m.menu ?? []).map((mi) => ({ ...mi, label: rewriteLabel(m, mi), pluginId: m.id, owner: m })),
  );
  items.sort((a, b) => (a.order ?? 999) - (b.order ?? 999));
  const flat: Item[] = [];
  const groupMap = new Map<string, Item[]>();
  for (const item of items) {
    if (item.group) {
      if (!groupMap.has(item.group)) groupMap.set(item.group, []);
      groupMap.get(item.group)?.push(item);
    } else {
      flat.push(item);
    }
  }
  const entries: NavEntry[] = flat.map((i) => ({ kind: 'flat', label: i.label, order: i.order ?? 999 }));
  for (const [label, children] of groupMap.entries()) {
    entries.push({
      kind: 'group',
      label,
      order: Math.min(...children.map((c) => c.order ?? 999)),
      children: children
        .sort((a, b) => (a.order ?? 999) - (b.order ?? 999))
        .map((c) => ({ label: rewriteLabel(c.owner, c), route: c.route })),
    });
  }
  return entries.sort((a, b) => a.order - b.order);
}

/**
 * Nav labels in DOM order, replicating the entries container of the header
 * (flat buttons are direct <button> children; groups are div.relative > button).
 */
export async function readNavOrder(page: import('@playwright/test').Page): Promise<string[]> {
  return page.evaluate(() => {
    const navEl = document.querySelector('nav');
    if (!navEl) return [];
    const containers = Array.from(navEl.children).filter(
      (el) => el instanceof HTMLElement && el.querySelector('button'),
    );
    // Brand block has no buttons; the entries container precedes the right controls.
    const entriesContainer = containers[0];
    if (!entriesContainer) return [];
    return Array.from((entriesContainer as HTMLElement).children)
      .map((child) => {
        const button = child instanceof HTMLButtonElement ? child : child.querySelector('button');
        return button?.textContent?.trim() ?? '';
      })
      .filter((label) => label.length > 0);
  });
}
