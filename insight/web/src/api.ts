export type Row = Record<string, string | number | null>
export type Table = {
  metrics: string[]; dimensions: string[]; filters: Record<string, string[]>; rows: Row[]
  period: [string, string]; previous_period: [string, string] | null
  statements: { sql: string; params: string[] }[]; notes: string[]
}
export type Passage = { doc_id: string; title: string; section: string; page: number; date: string; text: string; score: number }
export type Custom = { columns: string[]; rows: (string | number | null)[][]; statements: { sql: string; params: string[] }[]; notes: string[] }
export type Evidence = { id: string; label: string; error?: string; status: 'ok' | 'denied' | 'failed' } & (
  { kind: 'metric'; data: Table } | { kind: 'document'; data: Passage } | { kind: 'sql'; data: Custom })
export type Step = { step: string; ms: number; status?: string; by?: string; task?: string; fallback?: string }
export type Answer = {
  run_id: string; status: string; answer: string; mode: { planner: string; writer: string }; snapshot: string
  evidence: Evidence[]; trace: Step[]; tokens: { input: number; output: number }; ms: number
}
export type Me = {
  role: string; scope: string; finance: boolean; audit: boolean; snapshot: string; coverage: [string, string]; llm: boolean
  metrics: { name: string; label: string; meaning: string }[]
}
export type Overview = { headline: Table; stock: Table; trend: Table; breakdown: Table; units: Record<string, string>; labels: Record<string, string> }
export type Counts = { rows: number; applied: number; rejected: number; ignored: number }
export type DataStatus = {
  snapshot: string
  batches: { batch: string; loaded_at: string; tables: Record<string, Counts>; documents: Record<string, number>; checks: Record<string, boolean> }[]
  rejected: { batch: string; source: string; row: number; reason: string }[]
}
export type Audit = { entries: { user: string; at: string; role: string; question: string; status: string; run_id: string; documents?: string[]; sql?: unknown[]; ms?: number }[]; chains: Record<string, boolean> }
export type Config = { auth: 'dev' | 'cognito'; clientId: string; region: string }

let headers: Record<string, string> = {}
export const useRole = (role: string) => { headers = { 'x-demo-role': role } }
export const useToken = (token: string) => { headers = { authorization: `Bearer ${token}` } }

export async function call<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: { ...headers, ...(body ? { 'content-type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail
    throw new Error(detail || data.message || `The request failed (${response.status}). Try again.`)
  }
  return data
}

export async function signIn(config: Config, email: string, password: string) {
  const response = await fetch(`https://cognito-idp.${config.region}.amazonaws.com/`, {
    method: 'POST',
    headers: { 'content-type': 'application/x-amz-json-1.1', 'x-amz-target': 'AWSCognitoIdentityProviderService.InitiateAuth' },
    body: JSON.stringify({ AuthFlow: 'USER_PASSWORD_AUTH', ClientId: config.clientId, AuthParameters: { USERNAME: email, PASSWORD: password } }),
  })
  const data = await response.json()
  if (data.ChallengeName) throw new Error('Set a permanent password for this account first, then sign in again.')
  if (!response.ok) throw new Error('The email or password is not correct.')
  useToken(data.AuthenticationResult.IdToken)      // held in memory only, so closing the tab signs out
}
