import type { ReactNode } from 'react'

export function Notice({
  kind = 'info',
  children,
  onDismiss,
}: {
  kind?: 'info' | 'success' | 'warning' | 'error'
  children: ReactNode
  onDismiss?: () => void
}) {
  const role = kind === 'error' ? 'alert' : 'status'
  return (
    <div className={`notice notice-${kind}`} role={role}>
      <div className="notice-body">{children}</div>
      {onDismiss && (
        <button
          type="button"
          className="notice-dismiss"
          onClick={onDismiss}
          aria-label="Dismiss message"
        >
          Dismiss
        </button>
      )}
    </div>
  )
}
