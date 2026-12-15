import { randomUUID, sha256Hex } from './secureCrypto'

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) { super(message) }
}

export class ApiClient {
  csrf: string | null = null
  // Keep a retry key only while the outcome of that exact logical request is unknown.
  private readonly pending = new Map<string, string>()

  clear() {
    this.csrf = null
    this.pending.clear()
  }

  get<T>(path: string, signal?: AbortSignal) { return this.request<T>(path, 'GET', undefined, signal) }

  post<T>(path: string, body?: object, signal?: AbortSignal) { return this.request<T>(path, 'POST', body, signal) }

  private async request<T>(path: string, method: 'GET' | 'POST', body?: object, signal?: AbortSignal): Promise<T> {
    const json = body === undefined ? undefined : JSON.stringify(body)
    const headers = new Headers({ Accept: 'application/json' })
    let fingerprint: string | undefined
    if (method === 'POST') {
      if (json !== undefined) headers.set('Content-Type', 'application/json')
      if (path !== '/auth/login') {
        if (!this.csrf) throw new ApiError(401, 'AUTH_REQUIRED', '请先登录。')
        headers.set('X-CSRF-Token', this.csrf)
      }
      if (!path.startsWith('/auth/') && !path.endsWith('/ask/context-preview') && path !== '/knowledge/search') {
        fingerprint = `${path}\n${json ?? ''}`
        if (path.startsWith('/me/model-config') || path.startsWith('/me/memories') || path === '/admin/users') {
          // Keep secrets and private memory text out of the pending retry map.
          // sha256Hex falls back when crypto.subtle is missing on plain HTTP LAN origins.
          fingerprint = await sha256Hex(fingerprint)
        }
        let key = this.pending.get(fingerprint)
        if (!key) {
          key = randomUUID()
          if (this.pending.size >= 32) {
            const oldest = this.pending.keys().next().value
            if (oldest !== undefined) this.pending.delete(oldest)
          }
          this.pending.set(fingerprint, key)
        }
        headers.set('Idempotency-Key', key)
      }
    }
    let response: Response
    try {
      response = await fetch(`/api/v1${path}`, { method, headers, body: json, credentials: 'same-origin', signal })
    } catch (error) {
      if (signal?.aborted) throw error
      throw new ApiError(0, 'NETWORK', fingerprint ? '连接中断。原样重试会沿用本次请求的幂等键。' : '连接中断，请重试。')
    }
    if (response.status === 204) {
      if (fingerprint) this.pending.delete(fingerprint)
      return undefined as T
    }
    let value
    try {
      value = await response.json()
    } catch {
      throw new ApiError(response.status, 'BAD_RESPONSE', '服务器返回了无法解析的响应。')
    }
    if (!response.ok) {
      if (fingerprint && response.status < 500) this.pending.delete(fingerprint)
      throw new ApiError(response.status, value.error?.code ?? 'HTTP_ERROR',
        value.error?.message ?? `请求失败（${response.status}）。`)
    }
    if (fingerprint) this.pending.delete(fingerprint)
    return value as T
  }
}
