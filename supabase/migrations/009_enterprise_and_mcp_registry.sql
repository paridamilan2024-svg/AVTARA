-- Enterprise connectors, approval-gated write log, and dynamic MCP / OpenAPI tool registry

CREATE TABLE IF NOT EXISTS public.enterprise_connectors (
  org_id TEXT NOT NULL,
  system_key TEXT NOT NULL,
  enabled BOOLEAN NOT NULL DEFAULT TRUE,
  base_url TEXT NOT NULL DEFAULT '',
  auth_type TEXT NOT NULL DEFAULT 'bearer',
  product_variant TEXT NOT NULL DEFAULT '',
  credentials_enc TEXT NOT NULL DEFAULT '',
  scopes_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'not_configured',
  last_checked_at TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (org_id, system_key)
);

CREATE TABLE IF NOT EXISTS public.enterprise_action_approvals (
  id BIGSERIAL PRIMARY KEY,
  org_id TEXT NOT NULL,
  system_key TEXT NOT NULL,
  operation TEXT NOT NULL,
  target_id TEXT NOT NULL,
  summary TEXT NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'pending',
  requested_by TEXT NOT NULL DEFAULT '',
  approved_by TEXT NOT NULL DEFAULT '',
  result_json TEXT NOT NULL DEFAULT '{}',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  decided_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_enterprise_approvals_org
  ON public.enterprise_action_approvals (org_id, id DESC);

CREATE TABLE IF NOT EXISTS public.plugin_sources (
  id BIGSERIAL PRIMARY KEY,
  org_id TEXT NOT NULL,
  name TEXT NOT NULL,
  source_type TEXT NOT NULL,
  base_url TEXT NOT NULL,
  auth_type TEXT NOT NULL DEFAULT 'none',
  credentials_enc TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'connected',
  last_synced_at TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_plugin_sources_org
  ON public.plugin_sources (org_id, id DESC);

CREATE TABLE IF NOT EXISTS public.registry_tools (
  id BIGSERIAL PRIMARY KEY,
  org_id TEXT NOT NULL,
  source_id BIGINT NOT NULL REFERENCES public.plugin_sources(id) ON DELETE CASCADE,
  source_type TEXT NOT NULL,
  source_name TEXT NOT NULL,
  tool_name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  input_schema_json TEXT NOT NULL DEFAULT '{}',
  http_method TEXT NOT NULL DEFAULT 'POST',
  http_path TEXT NOT NULL DEFAULT '',
  enabled BOOLEAN NOT NULL DEFAULT TRUE,
  approval_required BOOLEAN NOT NULL DEFAULT FALSE,
  allowed_roles_json TEXT NOT NULL DEFAULT '["owner","admin","member"]',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_registry_tools_org_name
  ON public.registry_tools (org_id, tool_name);

ALTER TABLE public.enterprise_connectors ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.enterprise_action_approvals ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.plugin_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.registry_tools ENABLE ROW LEVEL SECURITY;
