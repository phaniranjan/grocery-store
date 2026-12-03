# Grocery Store Web (`web/`)

Next.js App Router frontend housing both `(storefront)` (customer storefront) and `(admin)` (store operations portal) route groups.

## Local Setup

1. Install dependencies (Node.js 22+ recommended):
   ```bash
   cd web
   npm install
   ```
2. Configure environment variables:
   ```bash
   cp .env.example .env.local
   ```
   - `NEXT_PUBLIC_API_BASE_URL` defaults to `http://localhost:8000` locally and is required in production builds (`NEXT_PUBLIC_APP_ENV=production`).
3. Run quality checks & development server:
   ```bash
   npm run generate:api
   npm run lint
   npm run typecheck
   npm test
   npm run build
   npm run dev
   ```
   Or from the repository root: `./scripts/generate-clients.sh` (exports FastAPI's OpenAPI 3.1.0 schema and regenerates `web/src/lib/api/generated/schema.d.ts`).
