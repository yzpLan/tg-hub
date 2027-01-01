# TG Hub project engineering rules

## UI consistency (required for every change)
- Maintain the existing TG Hub visual identity in dark and light themes. Reuse design tokens in static/style.css (background, panel, text, muted, accent, danger, border and radius); never hard-code page-specific colors or create a competing UI system.
- Use the existing card, toolbar, form-field, field-action-row, badge, table, record-pagination, dialog, and unified select adapter (static/ui.js) components. Retain native select form semantics but use the shared themed accessible dropdown for single-choice menus. Align labels/inputs/buttons along the same grid and baseline. Main form action rows use 44px control height; regular toolbar buttons use the shared button styles; compact row actions use one shared size. Use primary only for the main action, normal for secondary, danger only for destructive actions.
- Keep spacing consistent: prefer shared 8–12px gaps within control groups, 16–20px between groups, shared card padding and borders. Do not add redundant headings, excessive vertical whitespace, duplicate information or arbitrary local margin overrides.
- Selection uses a normal square checkbox (including checked, unchecked and indeterminate) with its label aligned beside it. On/off settings use switches, never switches for selecting records. Batch actions must state their scope; pagination selection is current-page only unless explicitly designed otherwise. Default to hidden checkboxes; use the small shared batch selection icon to enter/exit selection mode, reveal select-all and show action controls only when applicable.
- Lists with unbounded records must use server-side pagination and stable ordering; show total/current count, centered previous/next, page jump, and configurable page size. Keep filtering and page sizes consistent, reset out-of-range pages, do not lose selections during automatic refresh on the same page.
- Use TG Hub's existing in-app dialog template for confirmation, cancellation and deletion. No native window.alert/confirm/prompt. Use station-internal dialogs for confirmation and text entry. Use clear action/secondary cancel labels and explain the actual effect, especially whether files are retained. Failed actions stay in the dialog with an error; disable repeat submission.
- Phone layout must fit 320/375/390/430px widths without horizontal page overflow; use responsive cards for wide tables, aligned/wrapping action groups, readable labels and 16px mobile inputs. Preserve desktop multi-column layout. Test dark and light themes, keyboard focus, interaction states and long Chinese text/path wrapping.
- Keep terminology concise and consistent across pages and Telegram Bot: 下载, 取消, 保存设置, 清除记录. Avoid unnecessarily repeating NAS or host path information when row details provide it.
- Before release, visually verify affected desktop and mobile pages, use realistic synthetic data including empty/overflow/multi-page states, and test the actual actions. Do not deploy solely on syntax checks.

## Release and data safety
- Bump app/version.py and compose.yml together for every released change; run relevant automated tests and isolated UI checks, then deploy the existing Portainer stack. Keep existing mounts, accounts, Telegram sessions and downloaded files unless the user explicitly requests an operation that changes them.
- Maintain account isolation, do not include secrets/session files or user data in Git, and do not add new containers/dependencies unnecessarily.

## 系统设置页面顺序

固定顺序：聊天归档设置 → AI 设置 → MCP 设置 → 配置备份与迁移 → 数据清理 → 关于。未来新增的常用设置卡片插入 MCP 设置之后、配置备份与迁移之前；最后三张卡片保持在页面底部及原有顺序。
