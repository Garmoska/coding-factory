export interface HealthResponse {
  status: string
  service: string
  environment: string
  version: string
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const response = await fetch('/api/health', { signal })

  if (!response.ok) {
    throw new Error(`Health request failed: ${response.status}`)
  }

  return (await response.json()) as HealthResponse
}
