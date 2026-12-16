import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ConfigRequest } from '../../api/client'
import { ConfigurationPanel } from './ConfigurationPanel'

afterEach(() => {
  cleanup()
})

const REQUEST: ConfigRequest = {
  request_id: 'req-12345678',
  execution_id: 'exec-1',
  target_file: '.env',
  template_file: '.env.example',
  reason: 'The workflow needs credentials.',
  status: 'pending',
  secret_bearing: true,
  classification_reasons: ['secret_key_name'],
  applied_parameters: [],
  excluded_from_git: false,
  parameters: [
    {
      name: 'API_KEY',
      description: 'Service API key.',
      secret: true,
      required: true,
      type: 'string',
      has_value: true,
      input_type: 'password',
    },
    {
      name: 'LOG_LEVEL',
      description: '',
      secret: false,
      required: false,
      type: 'string',
      has_value: false,
      input_type: 'text',
    },
  ],
  created_at: '2026-01-01T00:00:00+00:00',
  updated_at: '2026-01-01T00:00:00+00:00',
  resolved_at: null,
  error: null,
  generated_by: 'RUNTIME',
}

describe('ConfigurationPanel', () => {
  it('never displays an existing secret and submits the entered value once', async () => {
    const user = userEvent.setup()
    const onSubmit = vi.fn().mockResolvedValue(undefined)

    render(
      <ConfigurationPanel
        requests={[REQUEST]}
        onSubmit={onSubmit}
        submitting={false}
        error={null}
      />,
    )

    const secret = screen.getByLabelText('API_KEY (required)') as HTMLInputElement
    expect(secret.type).toBe('password')
    expect(secret.value).toBe('')
    expect(secret.getAttribute('autocomplete')).toBe('new-password')
    expect(screen.getByText(/An existing value is set/)).toBeInTheDocument()
    expect(screen.queryByDisplayValue(/.+/)).not.toBeInTheDocument()

    await user.type(secret, 'super-secret')
    await user.click(screen.getByRole('button', { name: 'Submit values' }))

    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onSubmit).toHaveBeenCalledWith('req-12345678', { API_KEY: 'super-secret' })

    await waitFor(() => expect(secret.value).toBe(''))
    expect(screen.queryByText('super-secret')).not.toBeInTheDocument()
  })

  it('blocks a missing required value without calling the API', async () => {
    const user = userEvent.setup()
    const onSubmit = vi.fn().mockResolvedValue(undefined)

    render(
      <ConfigurationPanel
        requests={[REQUEST]}
        onSubmit={onSubmit}
        submitting={false}
        error={null}
      />,
    )

    await user.click(screen.getByRole('button', { name: 'Submit values' }))

    expect(onSubmit).not.toHaveBeenCalled()
    expect(screen.getByText('Field "API_KEY" is required.')).toBeInTheDocument()
  })
})
