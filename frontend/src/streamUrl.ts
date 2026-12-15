/** EventSource must bypass the Vite proxy; Node's proxy buffers SSE until the stream ends. */
export function streamUrl(path: string): string {
  if (typeof location === 'undefined') return path
  if (location.port !== '5173') return path
  const url = new URL(path, `${location.protocol}//${location.hostname}:8001`)
  return url.toString()
}
