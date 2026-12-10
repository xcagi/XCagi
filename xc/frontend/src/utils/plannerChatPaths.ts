/** Desktop, enterprise web and admin share the host conversation transport.
 * A Planner Mod may supply pages, not a separate execution or receipt path.
 * Mobile uses the same host chat endpoints.
 */
export function resolvePlannerChatPath(): string {
  return '/api/ai/chat'
}

export function resolvePlannerChatStreamPath(): string {
  return '/api/ai/chat/stream'
}

export function resolvePlannerChatBatchPath(): string {
  return '/api/ai/chat/batch'
}

export function resolvePlannerIntentTestPath(): string {
  return '/api/ai/intent/test'
}
