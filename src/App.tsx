import { useCallback, useEffect, useMemo, useState } from "react";
import { getToken, setToken } from "./api/client";
import { authApi, extrasApi } from "./api/extras";
import { callMcpTool } from "./api/mcp";
import { ChatPane } from "./components/ChatPane";
import { OrderTracker } from "./components/OrderTracker";
import { ToolTrace } from "./components/ToolTrace";
import type { OrderStreamEvent, ToolTraceEntry, UserProfile } from "./types/twiggy";

const DEFAULT_EMAIL = "admin@twiggy.com";
const DEFAULT_PASSWORD = "admintest";

const API_BASE = (
  import.meta.env.VITE_API_BASE ||
  import.meta.env.VITE_TWIGGY_API_BASE ||
  ""
).replace(/\/$/, "");

const CITY_OPTIONS = [
  "Bengaluru",
  "Mumbai",
  "Delhi",
  "Hyderabad",
  "Chennai",
  "Pune",
];

const DIET_OPTIONS = [
  "veg",
  "nonveg",
  "vegan",
  "eggetarian",
  "jain",
  "gluten-free",
];

const ALLERGEN_OPTIONS = [
  "dairy",
  "egg",
  "gluten",
  "peanut",
  "tree_nut",
  "soy",
  "shellfish",
];

type BackendDietPayload = {
  diet: string;
  allergens?: string[];
  jain_friendly: "yes" | "no";
};

type ExtrasResultEntry = {
  id: string;
  label: string;
  status: "ok" | "error";
  timestamp: string;
  data: unknown;
};

type RestaurantRow = {
  id: string;
  name?: string;
  city?: string;
  cuisine?: string;
  is_open?: boolean;
  estimated_eta_minutes?: number;
};

type RawDishRow = {
  id: string;
  name: string;
  price?: number;
  veg_type?: string;
  allergens?: string[] | string;
  eligible?: boolean;
  exclusion_reasons?: string[];
  jain_friendly?: boolean | string | number | null;
};

type MenuRow = {
  is_open?: boolean;
  dishes?: RawDishRow[];
};

type DishSearchResultRow = {
  restaurantId: string;
  restaurantName: string;
  city: string;
  cuisine: string;
  isOpen: boolean;
  etaMinutes?: number;
  dishId: string;
  dishName: string;
  price: number;
  vegType?: string;
  jainFriendly?: boolean;
  jainUnverified?: boolean;
  allergens: string[];
  eligible: boolean;
  exclusionReasons: string[];
};

function buildApiUrl(path: string, params?: URLSearchParams): string {
  const qs = params && params.toString() ? `?${params.toString()}` : "";
  return `${API_BASE}${path}${qs}`;
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init);
  const text = await resp.text();
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status} from ${url}: ${text.slice(0, 160)}`);
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new Error(
      `Expected JSON from ${url} (check VITE_API_BASE or dev-server proxy), got: ${text.slice(0, 160)}`
    );
  }
}

function parseMcpJson(raw: unknown): unknown {
  if (!raw) return null;
  if (typeof raw === "object") return raw;
  if (typeof raw === "string") {
    try {
      return JSON.parse(raw);
    } catch {
      return null;
    }
  }
  return null;
}

function unwrapMcpPayload(mcpRes: unknown): unknown {
  if (!mcpRes || typeof mcpRes !== "object") return parseMcpJson(mcpRes);
  const obj = mcpRes as Record<string, unknown>;
  if ("structuredContent" in obj && obj.structuredContent) {
    return parseMcpJson(obj.structuredContent);
  }
  if ("text" in obj) {
    return parseMcpJson(obj.text);
  }
  return obj;
}

function extractRestaurants(payload: unknown): RestaurantRow[] | null {
  if (Array.isArray(payload)) return payload as RestaurantRow[];
  if (!payload || typeof payload !== "object") return null;
  const obj = payload as Record<string, unknown>;
  if (Array.isArray(obj.restaurants)) return obj.restaurants as RestaurantRow[];
  if (obj.result && typeof obj.result === "object") {
    return extractRestaurants(obj.result);
  }
  return null;
}

function extractMenu(payload: unknown): MenuRow | null {
  if (Array.isArray(payload)) {
    return { dishes: payload as RawDishRow[] };
  }
  if (!payload || typeof payload !== "object") return null;
  const obj = payload as Record<string, unknown>;
  if (Array.isArray(obj.dishes)) return obj as MenuRow;
  if (Array.isArray(obj.items)) {
    return { is_open: obj.is_open as boolean | undefined, dishes: obj.items as RawDishRow[] };
  }
  if (obj.menu && typeof obj.menu === "object") {
    return extractMenu(obj.menu);
  }
  if (obj.result && typeof obj.result === "object") {
    return extractMenu(obj.result);
  }
  return null;
}

function isJainFriendlyValue(val: unknown): boolean {
  if (val === true || val === 1) return true;
  if (typeof val === "string") {
    const n = val.trim().toLowerCase();
    return n === "true" || n === "yes" || n === "1";
  }
  return false;
}

function normalizeDietKey(selectedDiet?: string | null): string {
  return (selectedDiet ?? "").trim().toLowerCase().replace(/\s+/g, "-");
}

function isJainDiet(selectedDiet?: string | null): boolean {
  const n = normalizeDietKey(selectedDiet);
  return n === "jain" || n === "jain-friendly" || n === "jain_friendly";
}

function getDietAutoAllergens(selectedDiet?: string | null): string[] {
  const normalized = normalizeDietKey(selectedDiet);
  if (normalized === "vegan") return ["dairy", "egg"];
  if (
    normalized === "gluten-free" ||
    normalized === "gluten_free" ||
    normalized === "glutenfree"
  ) {
    return ["gluten"];
  }
  return [];
}

function mapDietForBackend(selectedDiet?: string | null): BackendDietPayload {
  const normalized = normalizeDietKey(selectedDiet);
  const jainFriendly: "yes" | "no" = isJainDiet(normalized) ? "yes" : "no";

  if (normalized === "vegan") {
    return {
      diet: "veg",
      allergens: ["dairy", "egg"],
      jain_friendly: jainFriendly,
    };
  }

  if (jainFriendly === "yes") {
    return {
      diet: "veg",
      jain_friendly: "yes",
    };
  }

  if (
    normalized === "gluten-free" ||
    normalized === "gluten_free" ||
    normalized === "glutenfree"
  ) {
    return {
      diet: "veg",
      allergens: ["gluten"],
      jain_friendly: jainFriendly,
    };
  }

  if (normalized === "eggetarian" || normalized === "egg") {
    return {
      diet: "egg",
      jain_friendly: jainFriendly,
    };
  }

  return {
    diet: normalized || "veg",
    jain_friendly: jainFriendly,
  };
}

function matchesDietStrict(
  selectedDiet: string,
  vegType?: string,
  jainFriendly?: boolean
): boolean {
  const key = normalizeDietKey(selectedDiet);
  const dishType = (vegType ?? "").trim().toLowerCase();
  if (!dishType) return true;

  if (key === "nonveg") {
    return dishType === "nonveg";
  }
  if (key === "eggetarian" || key === "egg") {
    return dishType === "egg";
  }
  if (isJainDiet(key)) {
    return dishType === "veg" && jainFriendly !== false;
  }
  return dishType === "veg";
}

function inferUiDietFromProfile(profile?: UserProfile | null): string | null {
  if (!profile?.diet) return null;
  const raw = profile as UserProfile & {
    allergens?: string[];
    jain_friendly?: boolean | string;
  };
  const dietLower = profile.diet.trim().toLowerCase();
  const allergens = (raw.allergens ?? []).map((a) => a.toLowerCase());
  const isJain = isJainFriendlyValue(raw.jain_friendly);

  if (dietLower === "veg" && isJain) return "jain";
  if (dietLower === "veg" && allergens.includes("dairy") && allergens.includes("egg")) {
    return "vegan";
  }
  if (dietLower === "veg" && allergens.includes("gluten")) return "gluten-free";

  return profile.diet;
}

export default function App() {
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [userId, setUserId] = useState<string | null>(null);
  const [email, setEmail] = useState(DEFAULT_EMAIL);
  const [password, setPassword] = useState(DEFAULT_PASSWORD);
  const [city, setCity] = useState("Bengaluru");
  const [diet, setDiet] = useState("veg");
  const [blockedAllergens, setBlockedAllergens] = useState<string[]>([]);
  const [weather, setWeather] = useState("clear");
  const [groupTitle, setGroupTitle] = useState("Team Lunch");
  const [activeGroupId, setActiveGroupId] = useState<string | null>(null);

  const [dishSearchQuery, setDishSearchQuery] = useState("paneer");
  const [includeIneligible, setIncludeIneligible] = useState(false);
  const [searchResults, setSearchResults] = useState<DishSearchResultRow[]>([]);
  const [loadingSearch, setLoadingSearch] = useState(false);

  const [pendingPreviewId, setPendingPreviewId] = useState<string | null>(null);
  const [activeOrderId, setActiveOrderId] = useState<string | null>(null);
  const [traces, setTraces] = useState<ToolTraceEntry[]>([]);
  const [resultsHistory, setResultsHistory] = useState<ExtrasResultEntry[]>([]);
  const [statusMsg, setStatusMsg] = useState<string>("");
  const [busyAuth, setBusyAuth] = useState(false);
  const [busyExtras, setBusyExtras] = useState(false);

  const cityOptions = useMemo(() => {
    const merged = [...CITY_OPTIONS];
    for (const candidate of [profile?.city, city]) {
      const trimmed = candidate?.trim();
      if (trimmed && !merged.some((item) => item.toLowerCase() === trimmed.toLowerCase())) {
        merged.push(trimmed);
      }
    }
    return merged;
  }, [profile?.city, city]);

  const dietOptions = useMemo(() => {
    const merged = [...DIET_OPTIONS];
    for (const candidate of [profile?.diet, diet]) {
      const trimmed = candidate?.trim();
      if (trimmed && !merged.some((item) => item.toLowerCase() === trimmed.toLowerCase())) {
        merged.push(trimmed);
      }
    }
    return merged;
  }, [profile?.diet, diet]);

  const handleDietChange = useCallback((nextDiet: string) => {
    setDiet(nextDiet);
    setBlockedAllergens(getDietAutoAllergens(nextDiet));
  }, []);

  const toggleAllergen = useCallback((allergen: string) => {
    setBlockedAllergens((prev) =>
      prev.includes(allergen) ? prev.filter((a) => a !== allergen) : [...prev, allergen]
    );
  }, []);

  const addTrace = useCallback((entry: ToolTraceEntry) => {
    setTraces((prev) => [entry, ...prev].slice(0, 40));
  }, []);

  const pushResult = useCallback((id: string, label: string, status: "ok" | "error", data: unknown) => {
    setResultsHistory((prev) => [
      {
        id,
        label,
        status,
        timestamp: new Date().toLocaleTimeString(),
        data,
      },
      ...prev,
    ]);
  }, []);

  const loadMe = useCallback(async () => {
    if (!getToken()) return;
    try {
      const me = await authApi.me();
      setUserId(me.user_id);
      setProfile(me.profile);
      if (me.profile?.city) setCity(me.profile.city);
      const uiDiet = inferUiDietFromProfile(me.profile);
      if (uiDiet) {
        setDiet(uiDiet);
        setBlockedAllergens(getDietAutoAllergens(uiDiet));
      } else {
        setBlockedAllergens([]);
      }
      setStatusMsg(`Authenticated as ${me.user_id}`);
    } catch {
      setToken(null);
      setProfile(null);
      setUserId(null);
      setStatusMsg("Session expired — please log in again");
    }
  }, []);

  useEffect(() => {
    loadMe();
  }, [loadMe]);

  const handleAuth = async (mode: "login" | "signup") => {
    if (busyAuth) return;
    setBusyAuth(true);
    const cleanEmail = email.trim().toLowerCase();
    const mappedDiet = mapDietForBackend(diet);
    const effectiveAllergens = Array.from(
      new Set([...getDietAutoAllergens(diet), ...blockedAllergens])
    );
    const traceId = `auth-${Date.now()}`;
    const label = `POST /api/auth/${mode}`;
    try {
      const res =
        mode === "login"
          ? await authApi.login(cleanEmail, password)
          : await authApi.signup({
              email: cleanEmail,
              password,
              name: cleanEmail === DEFAULT_EMAIL ? "Twiggy Admin" : "Genie User",
              city,
              ...mappedDiet,
              ...(effectiveAllergens.length ? { allergens: effectiveAllergens } : {}),
            });
      setToken(res.token);
      setUserId(res.user_id);
      setProfile(res.profile);
      if (res.profile?.city) setCity(res.profile.city);
      const uiDiet = inferUiDietFromProfile(res.profile);
      if (uiDiet) {
        setDiet(uiDiet);
        setBlockedAllergens(getDietAutoAllergens(uiDiet));
      }
      setStatusMsg(`Signed in (${mode}) as ${res.user_id}`);
      pushResult(traceId, label, "ok", res);
      addTrace({
        id: traceId,
        tool: label,
        status: "ok",
        detail: res.user_id,
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Auth failed";
      setStatusMsg(msg);
      pushResult(traceId, label, "error", msg);
      addTrace({
        id: traceId,
        tool: label,
        status: "error",
        detail: msg,
      });
    } finally {
      setBusyAuth(false);
    }
  };

  const runExtrasAction = async (label: string, fn: () => Promise<Record<string, unknown>>) => {
    setBusyExtras(true);
    const traceId = `${label}-${Date.now()}`;
    addTrace({ id: traceId, tool: label, status: "running" });
    try {
      const res = await fn();
      const gid = (res.group_id || res.id) as string | undefined;
      if (gid) setActiveGroupId(gid);
      pushResult(traceId, label, "ok", res);
      addTrace({ id: traceId, tool: label, status: "ok" });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Request failed";
      pushResult(traceId, label, "error", msg);
      addTrace({ id: traceId, tool: label, status: "error", detail: msg });
    } finally {
      setBusyExtras(false);
    }
  };

  const handleSearchDishesAndRestaurants = useCallback(
    async (overrides?: { city?: string; diet?: string; query?: string }) => {
      if (loadingSearch) return;
      setLoadingSearch(true);
      const traceId = `search-${Date.now()}`;
      const label = "search_restaurants + get_menu";
      addTrace({ id: traceId, tool: label, status: "running" });

      const activeCity = overrides?.city?.trim() || city;
      const activeDiet = overrides?.diet?.trim() || diet;
      const activeQuery = overrides?.query !== undefined ? overrides.query : dishSearchQuery;

      const effectiveDiet = isJainDiet(activeDiet) ? "veg" : activeDiet;
      const mapped = mapDietForBackend(activeDiet);
      const jainMode = mapped.jain_friendly === "yes";
      const effectiveBlocked = Array.from(
        new Set([...getDietAutoAllergens(activeDiet), ...blockedAllergens])
      );
      const queryLower = activeQuery.trim().toLowerCase();

      try {
        let restaurants: RestaurantRow[] = [];
        let usedMcp = false;
        let rawMenuSample: unknown = null;

        if (getToken()) {
          try {
            const restMcp = await callMcpTool("search_restaurants", {
              city: activeCity,
              veg_only: mapped.diet === "veg" && normalizeDietKey(activeDiet) !== "nonveg",
              open_only: false,
              jain_friendly: mapped.jain_friendly,
            });
            const parsedRestaurants = extractRestaurants(unwrapMcpPayload(restMcp));
            if (parsedRestaurants) {
              restaurants = parsedRestaurants;
              usedMcp = true;
            }
          } catch {
            // Fall through to REST fetchJson below
          }
        }

        const token = getToken();
        const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
        if (!usedMcp) {
          const restParams = new URLSearchParams({
            city: activeCity,
            jain_friendly: mapped.jain_friendly,
          });
          restaurants = await fetchJson<RestaurantRow[]>(
            buildApiUrl("/restaurants", restParams),
            { headers }
          );
        }

        const menuParams = new URLSearchParams({
          diet: mapped.diet,
          jain_friendly: mapped.jain_friendly,
          ...(effectiveBlocked.length ? { blocked_allergens: effectiveBlocked.join(",") } : {}),
        });

        const rows: DishSearchResultRow[] = [];
        await Promise.all(
          restaurants.map(async (r, idx) => {
            let menuData: MenuRow | null = null;

            if (usedMcp) {
              try {
                const menuMcp = await callMcpTool("get_menu", {
                  restaurant_id: r.id,
                  jain_friendly: mapped.jain_friendly,
                });
                const unwrapped = unwrapMcpPayload(menuMcp);
                if (idx === 0) rawMenuSample = unwrapped;
                menuData = extractMenu(unwrapped);
              } catch {
                menuData = null;
              }
            }

            if (!menuData) {
              menuData = await fetchJson<MenuRow>(
                buildApiUrl(`/restaurants/${encodeURIComponent(r.id)}/menu`, menuParams),
                { headers }
              );
            }

            const isOpen = menuData.is_open ?? r.is_open ?? true;
            const restaurantName = r.name ?? r.id;
            const cuisine = r.cuisine ?? "";

            for (const d of menuData.dishes ?? []) {
              const rawAllergens = Array.isArray(d.allergens)
                ? d.allergens
                : typeof d.allergens === "string"
                  ? d.allergens.split(/[;|,]/)
                  : [];
              const dishAllergens = rawAllergens
                .map((a) => String(a).trim().toLowerCase())
                .filter(Boolean);

              const allergenConflict = effectiveBlocked.filter((a) => dishAllergens.includes(a));
              const hasJainField = d.jain_friendly !== undefined && d.jain_friendly !== null;
              const parsedJain = hasJainField ? isJainFriendlyValue(d.jain_friendly) : undefined;
              const dietMatch = matchesDietStrict(effectiveDiet, d.veg_type, parsedJain);

              let eligible = d.eligible ?? true;
              const reasons = [...(d.exclusion_reasons ?? [])];

              if (!dietMatch) {
                eligible = false;
                reasons.push(`diet:${d.veg_type || "mismatch"}`);
              }

              if (allergenConflict.length > 0) {
                eligible = false;
                reasons.push(`allergen:${allergenConflict.join(",")}`);
              }

              if (jainMode && hasJainField && parsedJain === false) {
                eligible = false;
                reasons.push("not_jain_friendly");
              }

              if (!includeIneligible && !eligible) continue;

              const matchesQuery =
                !queryLower ||
                d.name.toLowerCase().includes(queryLower) ||
                d.id.toLowerCase().includes(queryLower) ||
                restaurantName.toLowerCase().includes(queryLower) ||
                cuisine.toLowerCase().includes(queryLower);

              if (!matchesQuery) continue;

              rows.push({
                restaurantId: r.id,
                restaurantName,
                city: r.city ?? activeCity,
                cuisine,
                isOpen,
                etaMinutes: r.estimated_eta_minutes,
                dishId: d.id,
                dishName: d.name,
                price: Number(d.price ?? 0),
                vegType: d.veg_type,
                jainFriendly: parsedJain === true,
                jainUnverified: jainMode && !hasJainField,
                allergens: dishAllergens,
                eligible,
                exclusionReasons: reasons,
              });
            }
          })
        );

        setSearchResults(rows);
        pushResult(traceId, usedMcp ? label : "GET /restaurants + menus", "ok", {
          transport: usedMcp ? "mcp" : "rest",
          city: activeCity,
          diet: effectiveDiet,
          jain_friendly: mapped.jain_friendly,
          blocked_allergens: effectiveBlocked,
          query: activeQuery.trim() || null,
          restaurants_searched: restaurants.length,
          dishes_found: rows.length,
          ...(rows.length === 0 && rawMenuSample ? { sample_menu_payload: rawMenuSample } : {}),
        });
        addTrace({
          id: traceId,
          tool: usedMcp ? label : "GET /restaurants + menus",
          status: "ok",
          detail: `${rows.length} dishes / ${restaurants.length} restaurants`,
        });
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Dish search failed";
        pushResult(traceId, label, "error", msg);
        addTrace({ id: traceId, tool: label, status: "error", detail: msg });
      } finally {
        setLoadingSearch(false);
      }
    },
    [addTrace, blockedAllergens, city, diet, dishSearchQuery, includeIneligible, loadingSearch, pushResult]
  );

  const handleAgentTrace = useCallback(
    (entry: ToolTraceEntry) => {
      // Guard against models/adapters emitting the non-existent `search_dishes` tool name
      if (entry.tool === "search_dishes" && entry.status === "error") {
        addTrace({
          ...entry,
          id: `${entry.id}-alias`,
          tool: "search_dishes -> search_restaurants+get_menu",
          status: "running",
          detail: "Redirected to MCP search_restaurants + get_menu",
        });
        void handleSearchDishesAndRestaurants();
        return;
      }
      addTrace(entry);
    },
    [addTrace, handleSearchDishesAndRestaurants]
  );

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

  const agentContext = useMemo(
    () => ({
      user_id: userId,
      city,
      diet,
      jain_friendly: mapDietForBackend(diet).jain_friendly,
      blocked_allergens: blockedAllergens,
      query: dishSearchQuery.trim() || null,
      available_tools: ["search_restaurants", "get_menu", "preview_order", "confirm_order"],
    }),
    [blockedAllergens, city, diet, dishSearchQuery, userId]
  );

  return (
    <main className="container-xl py-4 d-grid gap-3">
      <header className="card p-3">
        <div className="d-flex justify-content-between align-items-center gap-3 flex-wrap">
          <div>
            <div className="d-flex align-items-center gap-2">
              <h1 className="h3 m-0">Twiggy Genie</h1>
              {userId ? (
                <span className="badge text-bg-success">{userId}</span>
              ) : (
                <span className="badge text-bg-secondary">Guest</span>
              )}
            </div>
            <div className="text-body-secondary small">{statusMsg || "Ready"}</div>
          </div>

          <div className="d-flex gap-2 flex-wrap align-items-center">
            <input
              type="email"
              className="form-control form-control-sm"
              style={{ width: 200 }}
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="email"
              disabled={busyAuth}
            />
            <input
              type="password"
              className="form-control form-control-sm"
              style={{ width: 150 }}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="password"
              disabled={busyAuth}
            />
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => handleAuth("login")}
              disabled={busyAuth}
            >
              {busyAuth ? "Working…" : "Login"}
            </button>
            <button
              type="button"
              className="btn btn-outline-primary btn-sm"
              onClick={() => handleAuth("signup")}
              disabled={busyAuth}
            >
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

      <section className="card p-2 d-grid gap-2">
        <div className="d-flex gap-2 flex-wrap align-items-center">
          <select
            aria-label="city"
            className="form-select form-select-sm"
            style={{ width: 145 }}
            value={city}
            onChange={(e) => setCity(e.target.value)}
          >
            {cityOptions.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>

          <select
            aria-label="diet"
            className="form-select form-select-sm"
            style={{ width: 135 }}
            value={diet}
            onChange={(e) => handleDietChange(e.target.value)}
          >
            {dietOptions.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>

          <input
            type="text"
            className="form-control form-control-sm"
            style={{ width: 180 }}
            value={dishSearchQuery}
            onChange={(e) => setDishSearchQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void handleSearchDishesAndRestaurants();
            }}
            placeholder="Search dish (e.g. paneer)"
          />

          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => void handleSearchDishesAndRestaurants()}
            disabled={loadingSearch || busyExtras}
          >
            {loadingSearch ? "Searching…" : "Search Dishes"}
          </button>

          <label className="form-check form-check-inline m-0 small">
            <input
              type="checkbox"
              className="form-check-input"
              checked={includeIneligible}
              onChange={(e) => setIncludeIneligible(e.target.checked)}
            />
            <span className="form-check-label">Show ineligible</span>
          </label>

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
            aria-label="weather"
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

        <div className="d-flex gap-2 flex-wrap align-items-center px-1">
          <span className="small text-body-secondary">Exclude allergens:</span>
          {ALLERGEN_OPTIONS.map((allergen) => (
            <label key={allergen} className="form-check form-check-inline m-0 small">
              <input
                type="checkbox"
                className="form-check-input"
                checked={blockedAllergens.includes(allergen)}
                onChange={() => toggleAllergen(allergen)}
              />
              <span className="form-check-label">{allergen}</span>
            </label>
          ))}
          {blockedAllergens.length > 0 ? (
            <button
              type="button"
              className="btn btn-link btn-sm p-0 text-decoration-none"
              onClick={() => setBlockedAllergens([])}
            >
              Reset
            </button>
          ) : null}
        </div>
      </section>

      {searchResults.length > 0 || resultsHistory.length > 0 ? (
        <section className="card p-3">
          <div className="d-flex justify-content-between align-items-center mb-2 flex-wrap gap-2">
            <div className="d-flex align-items-center gap-2">
              <strong className="small">Results</strong>
              {searchResults.length > 0 ? (
                <span className="badge text-bg-primary">{searchResults.length} dishes</span>
              ) : null}
              {resultsHistory.length > 0 ? (
                <span className="badge text-bg-secondary">{resultsHistory.length} calls</span>
              ) : null}
              {activeGroupId ? (
                <span className="badge text-bg-light border text-dark">{activeGroupId}</span>
              ) : null}
            </div>
            <div className="d-flex gap-2">
              {searchResults.length > 0 ? (
                <button
                  type="button"
                  className="btn btn-outline-secondary btn-sm"
                  onClick={() => setSearchResults([])}
                >
                  Clear Dishes
                </button>
              ) : null}
              {resultsHistory.length > 0 ? (
                <button
                  type="button"
                  className="btn btn-outline-secondary btn-sm"
                  onClick={() => setResultsHistory([])}
                >
                  Clear Log
                </button>
              ) : null}
            </div>
          </div>

          {searchResults.length > 0 ? (
            <div className="table-responsive mb-3" style={{ maxHeight: 300, overflowY: "auto" }}>
              <table className="table table-sm table-striped align-middle m-0 small">
                <thead>
                  <tr>
                    <th>Dish</th>
                    <th>Restaurant</th>
                    <th>Cuisine</th>
                    <th>Type</th>
                    <th>Status</th>
                    <th>Price</th>
                    <th>ETA</th>
                    <th>Allergens</th>
                  </tr>
                </thead>
                <tbody>
                  {searchResults.map((row) => (
                    <tr key={`${row.restaurantId}-${row.dishId}`}>
                      <td>
                        <strong>{row.dishName}</strong>{" "}
                        <span className="text-body-secondary">({row.dishId})</span>
                        {row.jainFriendly ? (
                          <span className="badge text-bg-info ms-1">jain</span>
                        ) : row.jainUnverified ? (
                          <span className="badge text-bg-light border text-dark ms-1">jain?</span>
                        ) : null}
                        {!row.eligible ? (
                          <span className="badge text-bg-warning ms-1">
                            {row.exclusionReasons.join(", ") || "ineligible"}
                          </span>
                        ) : null}
                      </td>
                      <td>
                        {row.restaurantName}{" "}
                        <span className="text-body-secondary">({row.restaurantId})</span>
                      </td>
                      <td>{row.cuisine || "—"}</td>
                      <td>{row.vegType || "—"}</td>
                      <td>
                        <span
                          className={`badge ${
                            row.isOpen ? "text-bg-success" : "text-bg-secondary"
                          }`}
                        >
                          {row.isOpen ? "open" : "closed"}
                        </span>
                      </td>
                      <td>₹{row.price}</td>
                      <td>{row.etaMinutes != null ? `${row.etaMinutes}m` : "—"}</td>
                      <td>{row.allergens.length ? row.allergens.join(", ") : "none"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}

          {resultsHistory.length > 0 ? (
            <div className="row g-2" style={{ maxHeight: 320, overflowY: "auto" }}>
              {resultsHistory.map((item) => (
                <div key={item.id} className="col-md-6">
                  <div className="border rounded-2 p-2 h-100 bg-body-tertiary">
                    <div className="d-flex justify-content-between align-items-center mb-1 gap-2">
                      <code className="small">{item.label}</code>
                      <div className="d-flex align-items-center gap-1">
                        <span
                          className={`badge ${
                            item.status === "ok" ? "text-bg-success" : "text-bg-danger"
                          }`}
                        >
                          {item.status}
                        </span>
                        <span className="text-body-secondary small">{item.timestamp}</span>
                      </div>
                    </div>
                    <pre
                      className="m-0 small json-box"
                      style={{ maxHeight: 180, overflow: "auto" }}
                    >
                      {typeof item.data === "string"
                        ? item.data
                        : JSON.stringify(item.data, null, 2)}
                    </pre>
                  </div>
                </div>
              ))}
            </div>
          ) : null}
        </section>
      ) : null}

      <div className="row g-3 align-items-start">
        <div className="col-lg-8">
          <ChatPane
            pendingPreviewId={pendingPreviewId}
            onPendingPreviewChange={setPendingPreviewId}
            onOrderCreated={(oid) => setActiveOrderId(oid)}
            onCartUpdated={() => {}}
            onConfirmPreview={handleConfirmPreview}
            onTrace={handleAgentTrace}
            {...({ context: agentContext } as Record<string, unknown>)}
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
              <pre
                className="m-0 small bg-body-tertiary p-2 rounded-2 json-box"
                style={{ maxHeight: 220, overflow: "auto" }}
              >
                {JSON.stringify(profile, null, 2)}
              </pre>
            </div>
          ) : null}
        </div>
      </div>
    </main>
  );
}