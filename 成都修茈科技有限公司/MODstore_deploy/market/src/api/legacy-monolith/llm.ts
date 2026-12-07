// Compatibility surface only. All model requests use the modular API.
// Preserve old positional request IDs and omission of allow_failover.
import { llm } from '../llm'

export const llmEndpoints = {
  llmStatus: llm.llmStatus,
  llmResolveChatDefault: llm.llmResolveChatDefault,
  llmCatalog: llm.llmCatalog,
  llmSaveCredentials: llm.llmSaveCredentials,
  llmDeleteCredentials: llm.llmDeleteCredentials,
  llmSavePreferences: llm.llmSavePreferences,
  llmPricing: llm.llmPricing,
  llmUsage: llm.llmUsage,
  llmConversations: llm.llmConversations,
  llmConversationDetail: llm.llmConversationDetail,
  llmAdminSavePrice: llm.llmAdminSavePrice,
  llmAdminModelCapabilities: llm.llmAdminModelCapabilities,
  llmAdminModelCapabilityReview: llm.llmAdminModelCapabilityReview,
  llmChat: (provider: string, model: string, messages: unknown[], maxTokens: number | null = null, conversationId: number | null = null, clientRequestId: string = crypto.randomUUID()) =>
    llm.llmChat(provider, model, messages, maxTokens, conversationId, null, clientRequestId),
  llmChatStream: (provider: string, model: string, messages: unknown[], maxTokens: number | null = null, conversationId: number | null = null, signal?: AbortSignal, clientRequestId: string = crypto.randomUUID()) =>
    llm.llmChatStream(provider, model, messages, maxTokens, conversationId, signal, null, clientRequestId),
  llmGenerateImage: llm.llmGenerateImage,
  llmGenerateVideo: llm.llmGenerateVideo,
  llmGeneratePptxBlob: llm.llmGeneratePptxBlob,
}
