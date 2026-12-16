import type { Tone } from '../format'

export function StatusBadge({
  label,
  tone = 'neutral',
  title,
}: {
  label: string
  tone?: Tone
  title?: string
}) {
  return (
    <span className={`status-badge status-${tone}`} title={title}>
      {label}
    </span>
  )
}
