# AVTARA — Multi-Tenant Meetings + Salesforce SaaS

See [ARCHITECTURE.md](./ARCHITECTURE.md) for the system diagram, chat response flow, live voice flow, and meeting-bot flow.

A clean, multi-tenant SaaS platform where:
- **Voice / Talking** is fixed on **AVTARA's Gemini Live** (`gemini-3.8-live`) — companies don't need to configure voice.
- **Tasks, Summaries & Salesforce AI Chat** use **each company's own AI API key** (**Anthropic Claude**, **OpenAI ChatGPT**, or **Google Gemini**), stored encrypted per `org_id`.
- **Database & Auth:** **Supabase** (Postgres + Auth + Row-Level Security) with a local SQLite fallback for zero-config dev/testing.

---

## Two Platforms: Staging & Production

Run **two completely isolated environments** from this same repo:

| Environment | `APP_ENV` | Env file | Supabase Project | Deploy Target |
|---|---|---|---|---|
| **Staging** | `staging` | `.env.staging` | `avtara-staging` | `staging-api.avtara...` |
| **Production** | `prod` | `.env.prod` | `avtara-prod` | `api.avtara...` |

### 1. Create Two Supabase Projects
1. Create `avtara-staging` and `avtara-prod` in Supabase.
2. Run [`supabase/migrations/001_init_avtara.sql`](supabase/migrations/001_init_avtara.sql) in the SQL Editor of **both** projects.
3. Copy `.env.staging.example` -> `.env.staging` and `.env.prod.example` -> `.env.prod` with each project's `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, a unique `ENCRYPTION_KEY`, and your platform `GOOGLE_API_KEY`.

### 2. Run Locally (Staging or Prod)
```bash
cd backend
pip install -r requirements.txt
APP_ENV=staging uvicorn app.main:app --host 0.0.0.0 --port 8000
```
Open `http://localhost:8000` (the header badge automatically shows `STAGING` or `PROD`).

### 3. Deploy Container (Cloud Run / Railway / Fly.io)
```bash
docker build -t avtara-saas .
docker run -p 8000:8000 --env-file .env.staging avtara-saas
```
