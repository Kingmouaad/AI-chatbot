// Talks to the FastAPI backend (api/). Browser-side only -- there is no Next.js server code
// in the request path, so NEXT_PUBLIC_API_URL ends up in the client bundle (it is a URL, not a secret).
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type ChatReply = {
  reply: string;
  suggestions: string[];
  intent: string | null;
  source: string;
  message_id: number;
};

export type Rating = 1 | -1 | null;

// The API reads who is asking (and their role) from the Better Auth session cookie, so every call
// sends credentials; it answers 403 to outsiders.
export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function sendChat(message: string): Promise<ChatReply> {
  const res = await fetch(`${API_URL}/chat`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message }),
  });
  if (!res.ok) throw new ApiError(res.status, `POST /chat failed: ${res.status}`);
  return res.json();
}

export async function sendRating(messageId: number, rating: Rating): Promise<void> {
  const res = await fetch(`${API_URL}/chat/${messageId}/rating`, {
    method: "PUT",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rating }),
  });
  if (!res.ok) throw new Error(`PUT /chat/${messageId}/rating failed: ${res.status}`);
}
