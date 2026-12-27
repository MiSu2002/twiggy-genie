// frontend/src/api/extras.ts
import { apiFetch, getToken } from "./client";
import type { OrderStreamEvent, UserProfile } from "../types/twiggy";

export const authApi = {
  me: () => apiFetch<{ user_id: string; profile: UserProfile }>("/api/auth/me"),
  login: (email: string, password: string) =>
    apiFetch<{ token: string; user_id: string; profile: UserProfile }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  signup: (payload: Record<string, unknown>) =>
    apiFetch<{ token: string; user_id: string; profile: UserProfile }>("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  evalToken: (payload: Record<string, unknown>) =>
    apiFetch<{ token: string; user_id: string; profile: UserProfile }>("/api/eval/token", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateProfile: (patch: Partial<UserProfile>) =>
    apiFetch<{ profile: UserProfile }>("/api/auth/profile", {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
};

export const extrasApi = {
  memory: () => apiFetch<Record<string, unknown>>("/api/preferences/memory"),
  reorderUsual: () =>
    apiFetch<Record<string, unknown>>("/api/preferences/reorder-usual", { method: "POST" }),
  suggestions: (weather = "clear", city?: string) =>
    apiFetch<Record<string, unknown>>(
      `/api/suggestions?weather=${encodeURIComponent(weather)}${
        city ? `&city=${encodeURIComponent(city)}` : ""
      }`
    ),
  normalizeHinglish: (text: string) =>
    apiFetch<{ original: string; normalized: string }>("/api/nlp/normalize-hinglish", {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  createGroupOrder: (title: string, city?: string) =>
    apiFetch<Record<string, unknown>>("/api/group-orders", {
      method: "POST",
      body: JSON.stringify({ title, city }),
    }),
  syncGroupOrder: (groupId: string) =>
    apiFetch<Record<string, unknown>>(`/api/group-orders/${groupId}/sync-to-cart`, {
      method: "POST",
    }),
};

export function subscribeOrderStream(
  orderId: string,
  onStatus: (ev: OrderStreamEvent) => void,
  onError?: (err: unknown) => void
): () => void {
  const token = getToken();
  const url = `/api/orders/${encodeURIComponent(orderId)}/stream${
    token ? `?token=${encodeURIComponent(token)}` : ""
  }`;
  const es = new EventSource(url);

  es.addEventListener("status", (evt) => {
    try {
      const data = JSON.parse((evt as MessageEvent).data) as OrderStreamEvent;
      onStatus(data);
    } catch (e) {
      onError?.(e);
    }
  });

  es.onerror = (err) => {
    onError?.(err);
  };

  return () => es.close();
}