import { MASK_TEXT } from '../lib/usePrivacy'

interface PathTextProps {
  value: string
  privacyMode?: boolean
  maskText?: string
  className?: string
  label?: string
}

export function PathText({
  value,
  privacyMode = false,
  maskText = MASK_TEXT,
  className = '',
  label,
}: PathTextProps) {
  const display = privacyMode ? maskText : value
  return (
    <span className={`path-wrap ${className}`.trim()} title={privacyMode ? undefined : value}>
      {label && <span className="path-wrap__label">{label}</span>}
      <span>{display}</span>
    </span>
  )
}
