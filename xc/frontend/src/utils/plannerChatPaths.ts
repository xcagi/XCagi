/** Desktop, enterprise web and admin share the host conversation transport.
 * A Planner Mod may supply pages, not a separate execution or receipt path.
 * Mobile uses the same host chat endpoints.
 */
export function resolvePlannerChatPath(): string {
  return '/api/ai/chat'
}

export function resolvePlannerChatStreamPath(): string {
  const env = (import.meta.env.VITE_CHAT_STREAM_PATH as string | undefined)?.trim()
  return env || '/api/ai/chat/stream'
}

export function resolvePlannerChatBatchPath(): string {
  return '/api/ai/chat/batch'
}

// Retain the public client method names while submitting to one host route.
export const resolvePlannerUnifiedChatPath = resolvePlannerChatPath
export const resolvePlannerUnifiedChatBatchPath = resolvePlannerChatBatchPath

export function resolvePlannerIntentTestPath(): string {
  return '/api/ai/intent/test'
}
