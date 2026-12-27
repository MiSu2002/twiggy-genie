import type { ToolTraceEntry } from "../types/twiggy";

interface ToolTraceProps {
  entries: ToolTraceEntry[];
}

function getStatusBadgeClass(status: ToolTraceEntry["status"]): string {
  switch (status) {
    case "ok":
      return "text-bg-success";
    case "running":
      return "text-bg-primary";
    case "blocked":
      return "text-bg-warning text-dark";
    case "error":
      return "text-bg-danger";
    default:
      return "text-bg-secondary";
  }
}

export function ToolTrace({ entries }: ToolTraceProps) {
  return (
    <aside className="card p-3 d-grid gap-2">
      <div className="d-flex justify-content-between align-items-center">
        <h3 className="h6 m-0">Tool Trace</h3>
        <span className="badge rounded-pill text-bg-light border text-dark">
          {entries.length}
        </span>
      </div>

      {entries.length === 0 ? (
        <p className="text-body-secondary small m-0">No tool calls yet.</p>
      ) : (
        <ul className="list-group list-group-flush">
          {entries.map((entry) => (
            <li key={entry.id} className="list-group-item px-0 py-2">
              <div className="d-flex justify-content-between align-items-center gap-2">
                <strong className="small text-break">{entry.tool}</strong>
                <span className={`badge text-uppercase ${getStatusBadgeClass(entry.status)}`}>
                  {entry.status}
                </span>
              </div>
              {entry.detail ? (
                <div className="text-body-secondary small mt-1 text-break">
                  {entry.detail}
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </aside>
  );
}