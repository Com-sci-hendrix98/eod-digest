import type { Batch, BatchClientSummaries, BatchInfo, BatchRepeatedBlockers, ManualCorrection, ManualCorrectionInput } from './types'

let csrfToken: string | null = null

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers)
  if (options?.method && options.method !== 'GET' && csrfToken) headers.set('X-CSRF-Token', csrfToken)
  const response = await fetch(path.startsWith('/auth/') ? path : '/api' + path, { ...options, headers, credentials: 'same-origin' })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : 'Request failed. Please try again.')
  }
  return response.json() as Promise<T>
}
export type AuthSession = { auth_enabled: boolean; authenticated: boolean; email?: string; csrf_token: string | null }
export async function getAuthSession() {
  const session = await request<AuthSession>('/auth/session')
  csrfToken = session.csrf_token
  return session
}
export const logout = () => request<{ status: string }>('/auth/logout', { method: 'POST' })
export const listBatches = () => request<BatchInfo[]>('/batches')
export const getBatch = (id: string) => request<Batch>('/batches/' + encodeURIComponent(id))
export const getClientSummaries = (id: string) => request<BatchClientSummaries>(`/batches/${encodeURIComponent(id)}/summaries`)
export const getRepeatedBlockers = (id: string) => request<BatchRepeatedBlockers>(`/batches/${encodeURIComponent(id)}/repeated-blockers`)
export const pasteBatch = (text: string) => request<Batch>('/batches', {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
})
export function uploadBatch(file: File) {
  const body = new FormData()
  body.append('file', file)
  return request<Batch>('/batches/upload', { method: 'POST', body })
}
export const saveManualCorrection = (updateId: number, correction: ManualCorrectionInput) =>
  request<ManualCorrection>(`/updates/${updateId}/corrections`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(correction),
  })
