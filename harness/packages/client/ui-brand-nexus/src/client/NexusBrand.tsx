import { useId } from 'react'
import type { SidebarBrandMarkOwnerProps } from '@deepseek-ai/dsh-client-ui-sidebar/client'

/**
 * Render the Nexus squircle + 4-point diamond star + orbital ring mark.
 * Uses `useId()` for SVG gradient ids so multiple instances never collide.
 */
export function NexusBrandMark({ size = 24 }: Partial<SidebarBrandMarkOwnerProps>) {
  const uid = useId().replace(/:/g, '')
  const bgId = `nx-bg-${uid}`
  const glowId = `nx-glow-${uid}`
  const starId = `nx-star-${uid}`
  const ringId = `nx-ring-${uid}`

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width={size}
      height={size}
      viewBox="0 0 512 512"
      fill="none"
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={bgId} x1="56" y1="36" x2="464" y2="476" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#1A2744" />
          <stop offset="52%" stopColor="#111A30" />
          <stop offset="100%" stopColor="#0B1120" />
        </linearGradient>
        <radialGradient id={glowId} cx="50%" cy="38%" r="54%">
          <stop offset="0%" stopColor="#60A5FA" stopOpacity="0.34" />
          <stop offset="65%" stopColor="#3B82F6" stopOpacity="0.06" />
          <stop offset="100%" stopColor="#0B1120" stopOpacity="0" />
        </radialGradient>
        <linearGradient id={starId} x1="156" y1="112" x2="360" y2="404" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#F8FAFC" />
          <stop offset="55%" stopColor="#DBEAFE" />
          <stop offset="100%" stopColor="#93C5FD" />
        </linearGradient>
        <linearGradient id={ringId} x1="104" y1="360" x2="408" y2="152" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#38BDF8" stopOpacity="0.95" />
          <stop offset="50%" stopColor="#818CF8" stopOpacity="0.88" />
          <stop offset="100%" stopColor="#F59E0B" stopOpacity="0.96" />
        </linearGradient>
      </defs>

      <rect x="8" y="8" width="496" height="496" rx="116" fill={`url(#${bgId})`} />
      <rect x="8" y="8" width="496" height="496" rx="116" fill={`url(#${glowId})`} />
      <rect x="12" y="12" width="488" height="488" rx="112" stroke="#93C5FD" strokeOpacity="0.22" strokeWidth="4" />

      <circle cx="256" cy="256" r="134" stroke="#93C5FD" strokeOpacity="0.24" strokeWidth="5" />
      <path
        d="M256 104v20M256 388v20M104 256h20M388 256h20"
        stroke="#93C5FD"
        strokeOpacity="0.45"
        strokeWidth="6"
        strokeLinecap="round"
      />

      <g transform="translate(256 256) rotate(-34)">
        <path
          d="M-164 0 A164 56 0 0 1 164 0"
          stroke="#60A5FA"
          strokeOpacity="0.34"
          strokeWidth="8"
          strokeLinecap="round"
        />
      </g>

      <path
        d="M256 96 C272 214 298 240 416 256 C298 272 272 298 256 416 C240 298 214 272 96 256 C214 240 240 214 256 96 Z"
        fill={`url(#${starId})`}
      />
      <path
        d="M256 96 C272 214 298 240 416 256 H256 Z M256 416 C240 298 214 272 96 256 H256 Z"
        fill="#FFFFFF"
        fillOpacity="0.28"
      />

      <g transform="translate(256 256) rotate(-34)">
        <path d="M-164 0 A164 56 0 0 0 164 0" stroke="#0B1120" strokeWidth="22" strokeLinecap="round" />
        <path d="M-164 0 A164 56 0 0 0 164 0" stroke={`url(#${ringId})`} strokeWidth="9" strokeLinecap="round" />
        <circle cx="152" cy="18" r="12" fill="#F59E0B" stroke="#0B1120" strokeWidth="4" />
      </g>

      <circle cx="256" cy="256" r="22" fill="#0F172A" />
      <circle cx="256" cy="256" r="11" fill="#F59E0B" />
    </svg>
  )
}

/** Render the Nexus wordmark in the sidebar brand row. */
export function NexusBrandName() {
  return (
    <span style={{ display: 'inline-flex', alignItems: 'baseline', gap: '6px', letterSpacing: '-0.02em' }}>
      <span style={{ fontWeight: 650, fontSize: '15px', lineHeight: 1 }}>Nexus</span>
      <span style={{ fontWeight: 500, fontSize: '11px', opacity: 0.62, lineHeight: 1 }}>Research</span>
    </span>
  )
}

/** Render the Nexus brand mark on the empty conversation hero. */
export function NexusHeroMark({ size = 34 }: { size?: number }) {
  return <NexusBrandMark size={size} />
}
