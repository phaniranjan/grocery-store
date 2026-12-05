export const E2E_ORIGIN = process.env.E2E_BASE_URL?.trim() || "http://localhost:3000";
export const E2E_API_ORIGIN = process.env.E2E_API_BASE_URL?.trim() || "http://127.0.0.1:8000";

export const SEED_PRODUCTS = {
  milk: {
    sku: "IE-DAIRY-001",
    name: "Organic Irish Whole Milk 2L",
    unitPriceEur: "2.45",
  },
  eggs: {
    sku: "IE-DAIRY-002",
    name: "Free-Range Large Eggs (6 Pack)",
    unitPriceEur: "2.85",
  },
  sourdough: {
    sku: "IE-BAKE-001",
    name: "Sourdough Country Loaf 800g",
    unitPriceEur: "4.20",
  },
  potatoes: {
    sku: "IE-PROD-001",
    name: "Rooster Potatoes (Sold per kg)",
    unitPriceEur: "1.90",
  },
  water: {
    sku: "IE-DRINK-001",
    name: "Sparkling Wicklow Spring Water 500ml",
    unitPriceEur: "1.50",
  },
  gingerBeer: {
    sku: "IE-DRINK-002",
    name: "Craft Ginger Beer 4x330ml Cans",
    unitPriceEur: "6.40",
  },
} as const;

export const SEED_PROMOS = {
  welcome5: "WELCOME5",
  fresh10: "FRESH10",
} as const;

export const DUBLIN_DELIVERY_ADDRESS = {
  label: "E2E Home",
  line_1: "14 Grafton Street",
  line_2: "Apt 2",
  city: "Dublin 2",
  county: "Dublin",
  eircode: "D02 X285",
  delivery_notes: "Ring doorbell on arrival",
} as const;

export interface CustomerCredentials {
  email: string;
  password: string;
  firstName: string;
  lastName: string;
  phone: string;
}

export function buildUniqueCustomer(prefix = "e2e"): CustomerCredentials {
  const unique = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  return {
    email: `${prefix}.${unique}@local.grocerystore.ie`,
    password: "CustomerE2e123!",
    firstName: "Aoife",
    lastName: "Tester",
    phone: "+353871234567",
  };
}
