import { useState } from 'react'
import type { AuthMethodsResponse, ReadinessResponse } from '../../api/client'
import { Notice } from '../../components/Notice'

export function LoginPanel({
  identity,
  loading,
  busy,
  error,
  onLogin,
  methods = null,
  onAccountLogin,
}: {
  identity: ReadinessResponse['identity'] | null
  loading: boolean
  busy: boolean
  error: string | null
  onLogin: () => void
  methods?: AuthMethodsResponse | null
  onAccountLogin?: (username: string, password: string) => void | Promise<void>
}) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const localDisabled = identity !== null && identity.status !== 'ok'
  const showLocalLogin = methods === null ? true : methods.local_login
  const showAccounts = methods?.local_accounts === true
  const noMethods = methods !== null && !methods.local_login && !methods.local_accounts

  return (
    <section className="card login-card" aria-labelledby="login-heading">
      <p className="eyebrow">Code Factory</p>
      <h2 id="login-heading">Sign in to Code Factory</h2>
      <p className="muted">
        Open-source deployments use a configured local user or local accounts. This is
        not corporate SSO. Enterprise OIDC/SSO is reported as not configured until an
        adapter is enabled.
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

      {noMethods && (
        <Notice kind="warning">
          Local sign-in methods are disabled on this instance. Configure local accounts
          or the enterprise identity adapter.
        </Notice>
      )}

      {error && <Notice kind="error">{error}</Notice>}

      {showAccounts && (
        <form
          className="account-login-form"
          onSubmit={(event) => {
            event.preventDefault()
            void onAccountLogin?.(username, password)
          }}
        >
          <label htmlFor="account-username">Username</label>
          <input
            id="account-username"
            name="username"
            type="text"
            autoComplete="username"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            required
          />
          <label htmlFor="account-password">Password</label>
          <input
            id="account-password"
            name="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
          />
          <button type="submit" className="primary" disabled={loading || busy}>
            {busy ? 'Signing in…' : 'Sign in with account'}
          </button>
        </form>
      )}

      {showLocalLogin && (
        <button
          type="button"
          className={showAccounts ? '' : 'primary'}
          onClick={onLogin}
          disabled={loading || busy || localDisabled}
        >
          {busy ? 'Signing in…' : 'Sign in as local user'}
        </button>
      )}
    </section>
  )
}
