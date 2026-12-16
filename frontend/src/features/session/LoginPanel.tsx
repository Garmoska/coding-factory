import type { ReadinessResponse } from '../../api/client'
import { Notice } from '../../components/Notice'

export function LoginPanel({
  identity,
  loading,
  busy,
  error,
  onLogin,
}: {
  identity: ReadinessResponse['identity'] | null
  loading: boolean
  busy: boolean
  error: string | null
  onLogin: () => void
}) {
  const localDisabled = identity !== null && identity.status !== 'ok'
  return (
    <section className="card login-card" aria-labelledby="login-heading">
      <p className="eyebrow">Code Factory</p>
      <h2 id="login-heading">Sign in to Code Factory</h2>
      <p className="muted">
        Open-source deployments use a configured local user. This is not corporate
        SSO. Enterprise OIDC/SSO is reported as not configured until an adapter is
        enabled.
      </p>

      {identity && (
        <p className="muted">
          Identity mode:{' '}
          <strong>
            {identity.mode === 'local'
              ? 'local user (open-source default, not SSO)'
              : 'OIDC/SSO'}
          </strong>{' '}
          — status <strong>{identity.status}</strong>.
        </p>
      )}

      {localDisabled && (
        <Notice kind="warning">
          Local authentication is disabled on this instance. Configure the
          OIDC/SSO adapter, or enable local authentication for trusted local use.
        </Notice>
      )}

      {error && <Notice kind="error">{error}</Notice>}

      <button
        type="button"
        className="primary"
        onClick={onLogin}
        disabled={loading || busy || localDisabled}
      >
        {busy ? 'Signing in…' : 'Sign in as local user'}
      </button>
    </section>
  )
}
