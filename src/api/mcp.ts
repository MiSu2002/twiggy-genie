import { getToken } from "./client";

export interface McpToolResult {
  raw: unknown;
  text: string;
  structured?: Record<string, unknown>;
  isError: boolean;
}

function parseMcpResponseBody(rawText: string): unknown {
  const trimmed = rawText.trim();
  if (!trimmed) return {};

  // Streamable HTTP may return SSE `data: {...}` lines or a single JSON object
  if (trimmed.includes("data:")) {
    const lines = trimmed
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.replace(/^data:\s*/, "").trim())
      .filter((line) => line && line !== "[DONE]");

    for (let i = lines.length - 1; i >= 0; i--) {
      try {
        return JSON.parse(lines[i]);
      } catch {
        // continue scanning
      }
    }
  }

  return JSON.parse(trimmed);
}

export async function callMcpTool(
  name: string,
  args: Record<string, unknown> = {}
): Promise<McpToolResult> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
  };
  const token = getToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  const res = await fetch("/mcp", {
    method: "POST",
    headers,
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: `${name}-${Date.now()}`,
      method: "tools/call",
      params: { name, arguments: args },
    }),
  });

  const textBody = await res.text();
  if (!res.ok) {
    throw new Error(`MCP HTTP ${res.status}: ${textBody}`);
  }

  const parsed = parseMcpResponseBody(textBody) as Record<string, any>;
  if (parsed?.error) {
    throw new Error(parsed.error.message || JSON.stringify(parsed.error));
  }

  const result = parsed?.result ?? parsed;
  const contentList = Array.isArray(result?.content) ? result.content : [];
  const combinedText = contentList
    .map((c: any) => (typeof c?.text === "string" ? c.text : JSON.stringify(c)))
    .join("\n");

  let structured: Record<string, unknown> | undefined =
    result?.structuredContent && typeof result.structuredContent === "object"
      ? result.structuredContent
      : undefined;

  if (!structured && combinedText) {
    try {
      const maybeJson = JSON.parse(combinedText);
      if (maybeJson && typeof maybeJson === "object") {
        structured = maybeJson as Record<string, unknown>;
      }
    } catch {
      // plain text tool response
    }
  }

  return {
    raw: result,
    text: combinedText || JSON.stringify(result),
    structured,
    isError: Boolean(result?.isError),
  };
}