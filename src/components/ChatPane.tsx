import { useState } from "react";
import { extrasApi } from "../api/extras";
import { callMcpTool } from "../api/mcp";
import { useVoice } from "../hooks/useVoice";
import type { ToolTraceEntry } from "../types/twiggy";

interface Message {
  id: string;
  role: "user" | "assistant";
  text: string;
}

interface ChatPaneProps {
  pendingPreviewId: string | null;
  onPendingPreviewChange: (previewId: string | null) => void;
  onOrderCreated: (orderId: string) => void;
  onCartUpdated: () => void;
  onConfirmPreview: (confirmationId: string) => Promise<string>;
  onTrace: (entry: ToolTraceEntry) => void;
}

function extractIds(payload: Record<string, unknown> | undefined): {
  confirmationId?: string;
  orderId?: string;
} {
  if (!payload) return {};
  const confirmationId =
    (payload.confirmation_id as string | undefined) ||
    ((payload.preview as Record<string, unknown> | undefined)?.confirmation_id as
      | string
      | undefined);
  const orderId =
    (payload.order_id as string | undefined) ||
    ((payload.order as Record<string, unknown> | undefined)?.order_id as string | undefined);
  return { confirmationId, orderId };
}

export function ChatPane({
  pendingPreviewId,
  onPendingPreviewChange,
  onOrderCreated,
  onCartUpdated,
  onConfirmPreview,
  onTrace,
}: ChatPaneProps) {
  const [input, setInput] = useState("");
  const [hinglishMode, setHinglishMode] = useState(true);
  const [busy, setBusy] = useState(false);
  const [messages, setMessages] = useState<Message[]>([
    {
      id: "welcome",
      role: "assistant",
      text: "Ask for dishes, preview checkout, or reply 'yes' when a confirmation_id is waiting.",
    },
  ]);

  const voice = useVoice((transcript) => setInput(transcript));

  const appendMessage = (role: "user" | "assistant", text: string) => {
    setMessages((prev) => [...prev, { id: `${Date.now()}-${Math.random()}`, role, text }]);
  };

  const runMcp = async (toolName: string, args: Record<string, unknown>) => {
    const traceId = `${toolName}-${Date.now()}`;
    onTrace({ id: traceId, tool: `mcp:${toolName}`, status: "running" });
    try {
      const res = await callMcpTool(toolName, args);
      const ids = extractIds(res.structured);
      if (ids.confirmationId) onPendingPreviewChange(ids.confirmationId);
      if (ids.orderId) {
        onPendingPreviewChange(null);
        onOrderCreated(ids.orderId);
      }
      onCartUpdated();
      onTrace({
        id: traceId,
        tool: `mcp:${toolName}`,
        status: res.isError ? "blocked" : "ok",
        detail: res.text.slice(0, 240),
      });
      return res.text;
    } catch (err) {
      const msg = err instanceof Error ? err.message : "MCP call failed";
      onTrace({ id: traceId, tool: `mcp:${toolName}`, status: "error", detail: msg });
      throw err;
    }
  };

  const handleSend = async () => {
    const raw = input.trim();
    if (!raw || busy) return;
    setInput("");
    setBusy(true);
    appendMessage("user", raw);

    try {
      let effective = raw;
      if (hinglishMode) {
        const traceId = `hinglish-${Date.now()}`;
        onTrace({ id: traceId, tool: "POST /api/nlp/normalize-hinglish", status: "running" });
        try {
          const res = await extrasApi.normalizeHinglish(raw);
          effective = res.normalized || raw;
          onTrace({
            id: traceId,
            tool: "POST /api/nlp/normalize-hinglish",
            status: "ok",
            detail: effective,
          });
        } catch {
          onTrace({ id: traceId, tool: "POST /api/nlp/normalize-hinglish", status: "error" });
        }
      }

      if (pendingPreviewId && /^(yes|confirm|pakka|haan)$/i.test(effective.trim())) {
        const traceId = `confirm-${Date.now()}`;
        onTrace({ id: traceId, tool: "confirm_order", status: "running", detail: pendingPreviewId });
        const summary = await onConfirmPreview(pendingPreviewId);
        onPendingPreviewChange(null);
        onTrace({ id: traceId, tool: "confirm_order", status: "ok", detail: summary });
        appendMessage("assistant", summary);
        voice.speak(summary);
        return;
      }

      const lower = effective.toLowerCase();
      let reply: string;
      if (lower.includes("preview") || lower.includes("checkout")) {
        reply = await runMcp("preview_order", {});
      } else if (lower.includes("cart")) {
        reply = await runMcp("get_cart", {});
      } else {
        reply = await runMcp("search_dishes", { query: effective });
      }

      appendMessage("assistant", reply);
      voice.speak(reply.slice(0, 220));
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Request failed";
      appendMessage("assistant", msg);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card p-3 d-grid gap-3">
      <div className="d-flex gap-2 align-items-center flex-wrap">
        <div className="form-check m-0">
          <input
            id="hinglish-toggle"
            className="form-check-input"
            type="checkbox"
            checked={hinglishMode}
            onChange={(e) => setHinglishMode(e.target.checked)}
          />
          <label className="form-check-label small" htmlFor="hinglish-toggle">
            Normalize Hinglish
          </label>
        </div>

        <button
          type="button"
          className="btn btn-outline-secondary btn-sm"
          onClick={voice.startListening}
          disabled={voice.listening || busy}
        >
          {voice.listening ? "Listening…" : "Voice Input"}
        </button>

        <button
          type="button"
          className="btn btn-outline-secondary btn-sm"
          onClick={() => voice.setMuted(!voice.muted)}
        >
          {voice.muted ? "Unmute TTS" : "Mute TTS"}
        </button>

        {pendingPreviewId ? (
          <span className="badge rounded-pill text-bg-warning text-dark">
            Pending preview: {pendingPreviewId} (reply &quot;yes&quot;)
          </span>
        ) : null}
      </div>

      <div
  className="border rounded-3 p-3 d-grid gap-2 bg-body-tertiary chat-log overflow-hidden"
  role="log"
  aria-live="polite"
>
  {messages.map((m) => (
    <div
      key={m.id}
      className={`d-flex min-w-0 ${
        m.role === "user" ? "justify-content-end" : "justify-content-start"
      }`}
    >
      <pre
        className={`m-0 px-3 py-2 rounded-3 msg-bubble mw-100 ${
          m.role === "user" ? "bg-dark text-white" : "bg-white border text-dark"
        }`}
      >
        {m.text}
      </pre>
    </div>
  ))}
</div>

      <div className="input-group">
        <input
          type="text"
          className="form-control"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && handleSend()}
          placeholder="e.g. mujhe kam teekha paneer bowl chahiye, preview checkout, or yes"
          disabled={busy}
        />
        <button
          type="button"
          className="btn btn-primary px-4"
          onClick={handleSend}
          disabled={busy}
        >
          {busy ? "Running…" : "Send"}
        </button>
      </div>
    </section>
  );
}