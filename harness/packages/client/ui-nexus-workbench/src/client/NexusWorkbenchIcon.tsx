/** Decorative left-sidebar glyph for Nexus Research Workbench. */
import type { PropsRuntime } from '@deepseek-ai/dsh-client-ui-slots/client'
import type {} from '@deepseek-ai/dsh-client-ui-sidebar/client'

/**
 * Direct `<svg>` child matching `TaskManagerIcon` / `PluginsPanelIcon` so the
 * sidebar's icon alignment stays identical to built-in panels.
 */
export function NexusWorkbenchIcon({ size }: PropsRuntime<'sidebar.panellist'>) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="3" />
      <ellipse cx="12" cy="12" rx="9" ry="4.2" transform="rotate(-28 12 12)" />
      <ellipse cx="12" cy="12" rx="9" ry="4.2" transform="rotate(28 12 12)" />
    </svg>
  )
}
