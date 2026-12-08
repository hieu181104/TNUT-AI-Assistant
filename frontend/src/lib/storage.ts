const ADMIN_TOKEN_KEY = 'tnut_admin_token';
const CHAT_SESSION_KEY = 'tnut_chat_session';

export const storage = {
  getAdminToken: () => sessionStorage.getItem(ADMIN_TOKEN_KEY),
  setAdminToken: (token: string) => sessionStorage.setItem(ADMIN_TOKEN_KEY, token),
  clearAdminToken: () => sessionStorage.removeItem(ADMIN_TOKEN_KEY),
  getChatSession: () => sessionStorage.getItem(CHAT_SESSION_KEY),
  setChatSession: (value: string) => sessionStorage.setItem(CHAT_SESSION_KEY, value),
  clearChatSession: () => sessionStorage.removeItem(CHAT_SESSION_KEY),
};
