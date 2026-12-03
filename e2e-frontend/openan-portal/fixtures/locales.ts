/**
 * Locale fixtures used for deterministic text assertions.
 *
 * Every value is copied verbatim from the portal / sub-app locale sources and
 * cited with its file. The plan (§6.3) compares rendered labels against these
 * locale files; they are pinned here as constants so the suite does not depend
 * on a sibling checkout of the component repositories at run time. If the
 * upstream locale file changes, this file must be updated in the same PR.
 */

export const en = {
  // openan-portal/portal/src/i18n/base-en.json
  navSettings: 'Settings', // nav.settings
  navSubtitle: 'Open Autonomous Networks', // nav.subtitle
  loginButton: 'Enter', // login.button
  logout: 'Logout', // login.logout
  usersTitle: 'User Management', // users.title
  usersRoleAdmin: 'Admin', // users.role_admin
  changePasswordTitle: 'Change Password', // login.change_password_title
  pluginManagerTitle: 'Plugin Management', // plugin_manager.title
  pluginManagerEnable: 'Enable', // plugin_manager.enable
  pluginManagerDisable: 'Disable', // plugin_manager.disable
  portalPluginFailed: 'Some plugins could not be loaded:', // portal.plugin_failed
} as const;

export const zh = {
  // openan-portal/portal/src/i18n/base-zh.json
  navSettings: '设置', // nav.settings
  navSubtitle: '开放自治网络', // nav.subtitle
} as const;

export const registryApp = {
  // registry-center/registry-center-web/src/locales/{en,zh}.json
  statsTotalEn: 'Total Agents', // registry.stats_total
  statsTotalZh: 'Agent 总数', // registry.stats_total
  toastLoadFailed: 'Failed to load agents.', // toast.load_failed
} as const;

/** Shipped zh nav labels (bundle-loader.js zhNames map, L294-306). */
export const navZh = {
  registryCenter: '注册中心', // zhNames['Registry Center']
} as const;

export const orchestrationApp = {
  // orchestration-center/workflow-designer/src/locales/{en,zh}.json
  buildWorkflowEn: 'Build Workflow', // orchestration.build_workflow
  buildWorkflowZh: '构建工作流', // orchestration.build_workflow
} as const;
