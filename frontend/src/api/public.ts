import { api } from './client';
import type { ChatResponse, ConversationSession, MessageHistoryItem } from '../types';

export async function createChatSession() {
  const { data } = await api.post<ConversationSession>('/chat/sessions');
  return data;
}

export async function getChatHistory(conversationId: string, token: string) {
  const { data } = await api.get<MessageHistoryItem[]>(`/chat/sessions/${conversationId}/messages`, {
    headers: { 'X-Conversation-Token': token },
  });
  return data;
}

export async function askQuestion(payload: {
  conversation_id: string;
  question: string;
  top_k?: number;
  academic_year?: string;
  cohort?: string;
  major_group?: string;
  as_of?: string;
}, token: string) {
  const { data } = await api.post<ChatResponse>('/chat/ask', payload, {
    headers: { 'X-Conversation-Token': token },
  });
  return data;
}

export async function submitFeedback(
  messageId: string,
  token: string,
  payload: { conversation_id: string; rating: number; comment?: string },
) {
  const { data } = await api.post(`/chat/messages/${messageId}/feedback`, payload, {
    headers: { 'X-Conversation-Token': token },
  });
  return data;
}
