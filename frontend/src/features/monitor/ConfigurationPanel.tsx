import { useState } from 'react'
import type { FormEvent } from 'react'

import { describeError } from '../../api/client'
import { Notice } from '../../components/Notice'
import { StatusBadge } from '../../components/StatusBadge'
import { formatDateTime, publicationTone } from '../../format'
import type { ConfigRequest } from './types'

function emptyValuesFor(request: ConfigRequest): Record<string, string> {
  const values: Record<string, string> = {}
  for (const field of request.parameters) {
    values[field.name] = ''
  }
  return values
}

export function ConfigurationPanel({
  requests,
  onSubmit,
  submitting,
  error,
}: {
  requests: ConfigRequest[]
  onSubmit: (requestId: string, values: Record<string, string>) => Promise<void>
  submitting: boolean
  error: string | null
}) {
  const [values, setValues] = useState<Record<string, Record<string, string>>>({})
  const [localErrors, setLocalErrors] = useState<Record<string, string | null>>({})

  function valuesFor(request: ConfigRequest): Record<string, string> {
    return values[request.request_id] ?? emptyValuesFor(request)
  }

  function updateField(request: ConfigRequest, fieldName: string, value: string) {
    setValues((previous) => ({
      ...previous,
      [request.request_id]: {
        ...(previous[request.request_id] ?? emptyValuesFor(request)),
        [fieldName]: value,
      },
    }))
  }

  function setLocalError(requestId: string, message: string | null) {
    setLocalErrors((previous) => ({ ...previous, [requestId]: message }))
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>, request: ConfigRequest) {
    event.preventDefault()
    setLocalError(request.request_id, null)
    const current = valuesFor(request)
    const missing = request.parameters.find(
      (field) => field.required && (current[field.name] ?? '').trim() === '',
    )
    if (missing) {
      setLocalError(request.request_id, `Field "${missing.name}" is required.`)
      return
    }

    const payload: Record<string, string> = {}
    for (const field of request.parameters) {
      const value = current[field.name]
      if (value !== undefined && value !== '') {
        payload[field.name] = value
      }
    }

    try {
      await onSubmit(request.request_id, payload)
      setValues((previous) => ({
        ...previous,
        [request.request_id]: emptyValuesFor(request),
      }))
    } catch (submitError) {
      setLocalError(request.request_id, describeError(submitError))
    }
  }

  return (
    <section className="card" aria-labelledby="configuration-heading">
      <h2 id="configuration-heading">Configuration requests</h2>
      <p className="muted">
        Values are written by the backend into the Execution Workspace. Secret
        values are never returned to the browser, agent, reports, or Git.
      </p>
      {error && <Notice kind="error">{error}</Notice>}

      {requests.map((request) => {
        const pending = request.status === 'pending'
        const errorForRequest = localErrors[request.request_id]
        return (
          <article key={request.request_id} className="configuration-request">
            <div className="section-heading">
              <h3>Request {request.request_id.slice(0, 8)}</h3>
              <StatusBadge
                label={request.status}
                tone={publicationTone(request.status)}
              />
              {request.secret_bearing && <StatusBadge label="secret-bearing" tone="warn" />}
              {request.excluded_from_git && (
                <StatusBadge label="excluded from Git" tone="warn" />
              )}
            </div>

            <dl className="kv compact">
              <div className="kv-row">
                <dt>Target file</dt>
                <dd className="mono">{request.target_file}</dd>
              </div>
              <div className="kv-row">
                <dt>Template</dt>
                <dd className="mono">{request.template_file ?? '—'}</dd>
              </div>
              <div className="kv-row">
                <dt>Reason</dt>
                <dd>{request.reason}</dd>
              </div>
              <div className="kv-row">
                <dt>Created</dt>
                <dd>{formatDateTime(request.created_at)}</dd>
              </div>
              {request.applied_parameters.length > 0 && (
                <div className="kv-row">
                  <dt>Applied</dt>
                  <dd>{request.applied_parameters.join(', ')}</dd>
                </div>
              )}
            </dl>

            {request.classification_reasons.length > 0 && (
              <p className="muted">
                Classification: {request.classification_reasons.join('; ')}
              </p>
            )}

            <ul className="parameter-list">
              {request.parameters.map((field) => (
                <li key={field.name}>
                  <strong>{field.name}</strong>{' '}
                  <span className="muted">
                    ({field.type}
                    {field.secret ? ', secret' : ''}
                    {field.required ? ', required' : ''})
                  </span>
                  {field.description && <p className="hint">{field.description}</p>}
                  {field.secret && field.has_value && (
                    <p className="hint">
                      An existing value is set. Enter a new value to replace it; the
                      current value is never displayed.
                    </p>
                  )}
                </li>
              ))}
            </ul>

            {pending ? (
              <form
                className="stack"
                onSubmit={(event) => handleSubmit(event, request)}
                noValidate
              >
                <div className="form-grid">
                  {request.parameters.map((field) => {
                    const inputId = `${request.request_id}-${field.name}`
                    const current = valuesFor(request)[field.name] ?? ''
                    return (
                      <div className="field" key={field.name}>
                        <label htmlFor={inputId}>
                          {field.name}
                          {field.required ? ' (required)' : ''}
                        </label>
                        {field.type === 'boolean' ? (
                          <select
                            id={inputId}
                            value={current}
                            onChange={(event) =>
                              updateField(request, field.name, event.target.value)
                            }
                          >
                            <option value="">Select…</option>
                            <option value="true">true</option>
                            <option value="false">false</option>
                          </select>
                        ) : (
                          <input
                            id={inputId}
                            type={
                              field.input_type === 'password'
                                ? 'password'
                                : field.input_type === 'number'
                                  ? 'number'
                                  : 'text'
                            }
                            value={current}
                            onChange={(event) =>
                              updateField(request, field.name, event.target.value)
                            }
                            autoComplete={field.secret ? 'new-password' : 'off'}
                            spellCheck={field.secret ? false : undefined}
                          />
                        )}
                      </div>
                    )
                  })}
                </div>

                {errorForRequest && <Notice kind="error">{errorForRequest}</Notice>}
                <div className="actions">
                  <button type="submit" className="primary" disabled={submitting}>
                    {submitting ? 'Submitting…' : 'Submit values'}
                  </button>
                </div>
              </form>
            ) : (
              request.error && (
                <Notice kind="error">
                  {request.error.message ?? request.error.code ?? 'Configuration failed.'}
                </Notice>
              )
            )}
          </article>
        )
      })}
    </section>
  )
}
