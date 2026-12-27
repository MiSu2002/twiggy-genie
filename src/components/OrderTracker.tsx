import { useEffect, useState } from "react";
import { subscribeOrderStream } from "../api/extras";
import type { OrderStreamEvent } from "../types/twiggy";

interface OrderTrackerProps {
  orderId: string | null;
  onEvent?: (ev: OrderStreamEvent) => void;
}

const STAGES = ["confirmed", "preparing", "out_for_delivery", "delivered"] as const;

function getProgressPercent(ev: OrderStreamEvent | null): number {
  if (!ev) return 10;
  if (ev.cancelled) return 100;
  const idx = STAGES.indexOf(ev.status.toLowerCase() as (typeof STAGES)[number]);
  if (idx === -1) return 35;
  return Math.round(((idx + 1) / STAGES.length) * 100);
}

export function OrderTracker({ orderId, onEvent }: OrderTrackerProps) {
  const [latest, setLatest] = useState<OrderStreamEvent | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!orderId) return;
    setError(null);
    return subscribeOrderStream(
      orderId,
      (ev) => {
        setLatest(ev);
        onEvent?.(ev);
      },
      () => setError("SSE stream disconnected")
    );
  }, [orderId, onEvent]);

  if (!orderId) {
    return (
      <div className="card p-3">
        <div className="text-body-secondary small">No active order stream.</div>
      </div>
    );
  }

  const progress = getProgressPercent(latest);
  const badgeClass = latest?.cancelled
    ? "text-bg-danger"
    : latest?.status.toLowerCase() === "delivered"
      ? "text-bg-success"
      : "text-bg-info";

  return (
    <div className="card p-3 d-grid gap-2">
      <div className="d-flex justify-content-between align-items-center gap-2 flex-wrap">
        <div className="small">
          <strong>Order:</strong> <code className="user-select-all">{orderId}</code>
        </div>
        {latest ? (
          <span className={`badge ${badgeClass}`}>
            {latest.status}
            {latest.cancelled ? " · Cancelled" : ""}
          </span>
        ) : (
          <span className="badge text-bg-secondary">Connecting…</span>
        )}
      </div>

      <div
        className="progress"
        role="progressbar"
        aria-valuenow={progress}
        aria-valuemin={0}
        aria-valuemax={100}
        style={{ height: 8 }}
      >
        <div
          className={`progress-bar ${
            latest?.cancelled
              ? "bg-danger"
              : latest?.status.toLowerCase() === "delivered"
                ? "bg-success"
                : "progress-bar-striped progress-bar-animated"
          }`}
          style={{ width: `${progress}%` }}
        />
      </div>

      {!latest && !error ? (
        <div className="text-body-secondary small">Waiting for SSE status…</div>
      ) : null}

      {typeof latest?.total === "number" ? (
        <div className="small text-body-secondary">
          Total: <strong>₹{latest.total}</strong>
        </div>
      ) : null}

      {error ? (
        <div className="alert alert-danger py-1 px-2 mb-0 small" role="alert">
          {error}
        </div>
      ) : null}
    </div>
  );
}