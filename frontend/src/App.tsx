import { useCallback, useEffect, useState } from "react";
import { getToken, setToken } from "./api/client";
import { authApi, extrasApi } from "./api/extras";
import { callMcpTool } from "./api/mcp";
import { ChatPane } from "./components/ChatPane";
import { OrderTracker } from "./components/OrderTracker";
import { ToolTrace } from "./components/ToolTrace";
import type { OrderStreamEvent, ToolTraceEntry, UserProfile } from "./types/twiggy";

export default function App() {
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [userId, setUserId] = useState<string | null>(null);
  const [email, setEmail] = useState("demo@twiggy.local");
  const [password, setPassword] = useState("Password123!");
  const [city, setCity] = useState("Bengaluru");
  const [diet, setDiet] = useState("veg");
  const [weather, setWeather] = useState("clear");
  const [groupTitle, setGroupTitle] = useState("Team Lunch");
  const [activeGroupId, setActiveGroupId] = useState<string | null>(null);

  const [pendingPreviewId, setPendingPreviewId] = useState<string | null>(null);
  const [activeOrderId, setActiveOrderId] = useState<string | null>(null);
  const [traces, setTraces] = useState<ToolTraceEntry[]>([]);
  const [extrasOutput, setExtrasOutput] = useState<string>("");
  const [statusMsg, setStatusMsg] = useState<string>("");
  const [busyExtras, setBusyExtras] = useState(false);

  const addTrace = useCallback((entry: ToolTraceEntry) => {
    setTraces((prev) => [entry, ...prev].slice(0, 40));
  }, []);

  const loadMe = useCallback(async () => {
    if (!getToken()) return;
    try {
      const me = await authApi.me();
      setUserId(me.user_id);
      setProfile(me.profile);
      if (me.profile?.city) setCity(me.profile.city);
      if (me.profile?.diet) setDiet(me.profile.diet);
      setStatusMsg(`Authenticated as ${me.user_id}`);
    } catch {
      setToken(null);
      setProfile(null);
      setUserId(null);
    }
  }, []);

  useEffect(() => {
    loadMe();
  }, [loadMe]);

  const handleAuth = async (mode: "login" | "signup") => {
    try {
      const res =
        mode === "login"
          ? await authApi.login(email, password)
          : await authApi.signup({ email, password, name: "Genie User", city, diet });
      setToken(res.token);
      setUserId(res.user_id);
      setProfile(res.profile);
      setStatusMsg(`Signed in (${mode}) as ${res.user_id}`);
      addTrace({
        id: `auth-${Date.now()}`,
        tool: `POST /api/auth/${mode}`,
        status: "ok",
        detail: res.user_id,
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Auth failed";
      setStatusMsg(msg);
      addTrace({ id: `auth-${Date.now()}`, tool: `POST /api/auth/${mode}`, status: "error", detail: msg });
    }
  };

  const handleSaveProfile = async () => {
    try {
      const res = await authApi.updateProfile({ city, diet });
      setProfile(res.profile);
      setStatusMsg("Profile updated via PATCH /api/auth/profile");
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : "Profile update failed");
    }
  };

  const runExtrasAction = async (label: string, fn: () => Promise<Record<string, unknown>>) => {
    setBusyExtras(true);
    const traceId = `${label}-${Date.now()}`;
    addTrace({ id: traceId, tool: label, status: "running" });
    try {
      const res = await fn();
      setExtrasOutput(JSON.stringify(res, null, 2));
      const gid = (res.group_id || res.id) as string | undefined;
      if (gid) setActiveGroupId(gid);
      addTrace({ id: traceId, tool: label, status: "ok" });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Request failed";
      setExtrasOutput(msg);
      addTrace({ id: traceId, tool: label, status: "error", detail: msg });
    } finally {
      setBusyExtras(false);
    }
  };

  const handleConfirmPreview = async (confirmationId: string) => {
    const res = await callMcpTool("confirm_order", { confirmation_id: confirmationId });
    return res.text;
  };

  const handleOrderStreamEvent = useCallback(
    (ev: OrderStreamEvent) => {
      addTrace({
        id: `sse-${ev.order_id}-${ev.status}`,
        tool: `sse:${ev.order_id}`,
        status: ev.cancelled ? "blocked" : "ok",
        detail: `status=${ev.status}`,
      });
    },
    [addTrace]
  );

  return (
    <main className="container-xl py-4 d-grid gap-3">
      <header className="card p-3">
        <div className="d-flex justify-content-between align-items-center gap-3 flex-wrap">
          <div>
            <h1 className="h3 m-0">Twiggy Genie</h1>
            <div className="text-body-secondary small">{statusMsg || "Ready"}</div>
          </div>

          <div className="d-flex gap-2 flex-wrap align-items-center">
            <input
              type="email"
              className="form-control form-control-sm"
              style={{ width: 190 }}
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="email"
            />
            <input
              type="password"
              className="form-control form-control-sm"
              style={{ width: 150 }}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="password"
            />
            <button type="button" className="btn btn-primary btn-sm" onClick={() => handleAuth("login")}>
              Login
            </button>
            <button type="button" className="btn btn-outline-primary btn-sm" onClick={() => handleAuth("signup")}>
              Signup
            </button>
            {userId ? (
              <button
                type="button"
                className="btn btn-outline-secondary btn-sm"
                onClick={() => {
                  setToken(null);
                  setUserId(null);
                  setProfile(null);
                  setActiveGroupId(null);
                  setStatusMsg("Logged out");
                }}
              >
                Logout
              </button>
            ) : null}
          </div>
        </div>
      </header>

      <section className="card p-2">
        <div className="d-flex gap-2 flex-wrap align-items-center">
          <input
            type="text"
            className="form-control form-control-sm"
            style={{ width: 140 }}
            value={city}
            onChange={(e) => setCity(e.target.value)}
            placeholder="city"
          />
          <input
            type="text"
            className="form-control form-control-sm"
            style={{ width: 120 }}
            value={diet}
            onChange={(e) => setDiet(e.target.value)}
            placeholder="diet"
          />
          <button
            type="button"
            className="btn btn-outline-secondary btn-sm"
            onClick={handleSaveProfile}
            disabled={!userId || busyExtras}
          >
            Save Profile
          </button>

          <div className="vr d-none d-sm-block" />

          <button
            type="button"
            className="btn btn-outline-secondary btn-sm"
            onClick={() => runExtrasAction("GET /api/preferences/memory", () => extrasApi.memory())}
            disabled={!userId || busyExtras}
          >
            Preference Memory
          </button>

          <select
            className="form-select form-select-sm"
            style={{ width: 125 }}
            value={weather}
            onChange={(e) => setWeather(e.target.value)}
          >
            <option value="clear">clear</option>
            <option value="rain">rain</option>
            <option value="monsoon">monsoon</option>
          </select>

          <button
            type="button"
            className="btn btn-outline-secondary btn-sm"
            onClick={() =>
              runExtrasAction("GET /api/suggestions", () => extrasApi.suggestions(weather, city))
            }
            disabled={!userId || busyExtras}
          >
            Suggestions
          </button>

          <button
            type="button"
            className="btn btn-outline-secondary btn-sm"
            onClick={() =>
              runExtrasAction("POST /api/preferences/reorder-usual", () => extrasApi.reorderUsual())
            }
            disabled={!userId || busyExtras}
          >
            Reorder Usual
          </button>

          <div className="vr d-none d-sm-block" />

          <input
            type="text"
            className="form-control form-control-sm"
            style={{ width: 150 }}
            value={groupTitle}
            onChange={(e) => setGroupTitle(e.target.value)}
            placeholder="Group order title"
          />
          <button
            type="button"
            className="btn btn-outline-secondary btn-sm"
            onClick={() =>
              runExtrasAction("POST /api/group-orders", () =>
                extrasApi.createGroupOrder(groupTitle, city)
              )
            }
            disabled={!userId || busyExtras}
          >
            New Group Order
          </button>
          <button
            type="button"
            className="btn btn-outline-secondary btn-sm"
            onClick={() =>
              activeGroupId &&
              runExtrasAction("POST /api/group-orders/sync-to-cart", () =>
                extrasApi.syncGroupOrder(activeGroupId)
              )
            }
            disabled={!userId || !activeGroupId || busyExtras}
          >
            Sync Group Cart
          </button>
        </div>
      </section>

      <div className="row g-3 align-items-start">
        <div className="col-lg-8">
          <ChatPane
            pendingPreviewId={pendingPreviewId}
            onPendingPreviewChange={setPendingPreviewId}
            onOrderCreated={(oid) => setActiveOrderId(oid)}
            onCartUpdated={() => {}}
            onConfirmPreview={handleConfirmPreview}
            onTrace={addTrace}
          />
        </div>

        <div className="col-lg-4 d-grid gap-3">
          <OrderTracker orderId={activeOrderId} onEvent={handleOrderStreamEvent} />
          <ToolTrace entries={traces} />

          {profile ? (
            <div className="card p-3">
              <div className="d-flex justify-content-between align-items-center mb-2">
                <strong className="small">Active Profile</strong>
                <span className="badge text-bg-light border text-dark">{userId}</span>
              </div>
              <pre className="m-0 small bg-body-tertiary p-2 rounded-2 json-box" style={{ maxHeight: 220, overflow: "auto" }}>
                {JSON.stringify(profile, null, 2)}
              </pre>
            </div>
          ) : null}

          {extrasOutput ? (
            <div className="card p-3">
              <div className="d-flex justify-content-between align-items-center mb-2">
                <strong className="small">Extras Response</strong>
                {activeGroupId ? (
                  <span className="badge text-bg-secondary">{activeGroupId}</span>
                ) : null}
              </div>
              <pre className="m-0 small bg-body-tertiary p-2 rounded-2 json-box" style={{ maxHeight: 260, overflow: "auto" }}>
                {extrasOutput}
              </pre>
            </div>
          ) : null}
        </div>
      </div>
    </main>
  );
}