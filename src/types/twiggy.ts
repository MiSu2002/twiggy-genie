export interface UserProfile {
  name?: string;
  email?: string;
  city?: string;
  address?: string;
  diet?: string;
  allergens?: string[];
  budget?: number;
}

export interface CartItem {
  dish_id: string;
  name: string;
  price: number;
  qty: number;
}

export interface OrderStreamEvent {
  order_id: string;
  status: string;
  cancelled: boolean;
  total?: number;
}

export interface ToolTraceEntry {
  id: string;
  tool: string;
  status: "running" | "ok" | "blocked" | "error";
  detail?: string;
}