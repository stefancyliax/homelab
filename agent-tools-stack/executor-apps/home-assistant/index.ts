import {
  array,
  bearer,
  boolean,
  defineApp,
  defineProvider,
  json,
  mutation,
  type MutationContext,
  number,
  object,
  ProviderError,
  query,
  type QueryContext,
  record,
  router,
  secrets,
  string,
  toolAnnotations,
  withApprovals,
} from "apps";
import { mcpHealth, mcpRouter } from "apps/mcp";
import { always } from "apps/operations/approval";

// Home Assistant native Model Context Protocol Server (/api/mcp) and REST API (/api/*),
// proxied over HTTPS by Caddy on infra-node to the HAOS VM (10.1.23.162:8123).
const HOST = "homeassistant.home.stefancyliax.de";
const BASE_URL = `https://${HOST}`;
const MCP_URL = `${BASE_URL}/api/mcp`;

const ENTITY_ID_RE = /^[a-z0-9_]+\.[a-z0-9_]+$/;
const AUTOMATION_ID_RE = /^[A-Za-z0-9_-]{1,128}$/;
const SCRIPT_ID_RE = /^[a-z0-9_]{1,128}$/;
const DEFAULT_ENTITY_LIMIT = 50;
const MAX_ENTITY_LIMIT = 500;
const DEFAULT_SERVICE_LIMIT = 30;
const MAX_SERVICE_LIMIT = 200;

// Fixed read-only Jinja2 template to enrich /api/states with area, device, and label metadata.
// User input is never interpolated into this template.
const ALL_ENTITY_METADATA_TEMPLATE = `{%- set ns = namespace(items=[]) -%}
{%- for s in states -%}
  {%- set eid = s.entity_id -%}
  {%- set area = area_name(eid) -%}
  {%- set dev = device_attr(eid, 'name_by_user') or device_attr(eid, 'name') -%}
  {%- set lns = namespace(v=[]) -%}
  {%- for lid in labels(eid) -%}
    {%- set lname = label_name(lid) -%}
    {%- set lns.v = lns.v + [lname if lname else lid] -%}
  {%- endfor -%}
  {%- if area or dev or lns.v -%}
    {%- set ns.items = ns.items + [[eid, area, dev, lns.v]] -%}
  {%- endif -%}
{%- endfor -%}
{{ ns.items | tojson }}`;

const homeAssistant = defineProvider({
  name: "Home Assistant",
  hosts: [HOST],
  auth: {
    token: secrets({
      label: "Long-Lived Access Token",
      guide: `
        Create a dedicated long-lived access token in Home Assistant for Executor's
        Model Context Protocol Server (\`/api/mcp\`) and REST API (\`/api/*\`) access.
        Home Assistant shows the token only once, so copy it before closing the dialog.
      `,
      fields: object({
        token: string({
          title: "Long-Lived Access Token",
          description:
            "Create one in [Home Assistant Security settings](https://homeassistant.home.stefancyliax.de/profile/security) under **Long-lived access tokens**.",
          minLength: 1,
        }),
      }),
      request: ({ token }) => bearer(token),
    }),
  },
  health: (check) =>
    mcpHealth(check, {
      url: MCP_URL,
      headers: check.account.headers(),
    }),
});

const requirements = { app: { accounts: { homeAssistant } } };
type QCtx = QueryContext<typeof requirements>;
type MCtx = MutationContext<typeof requirements>;
type Context = QCtx | MCtx;

// --- Home Assistant REST helpers ---

type HaState = {
  entity_id: string;
  state: string;
  attributes?: Record<string, unknown>;
  last_changed?: string;
  last_updated?: string;
};

type EntityMetadata = {
  area?: string;
  device?: string;
  labels: string[];
};

type HaServiceDefinition = {
  name?: string;
  description?: string;
  target?: unknown;
  fields?: Record<string, unknown>;
};

type HaServiceDomain = {
  domain: string;
  services: Record<string, HaServiceDefinition>;
};

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, Math.trunc(value)));
}

function splitDomain(entityId: string): string {
  const dot = entityId.indexOf(".");
  return dot > 0 ? entityId.slice(0, dot) : "";
}

function stringAttr(attrs: Record<string, unknown> | undefined, key: string): string | undefined {
  const value = attrs?.[key];
  return typeof value === "string" && value.trim() !== "" ? value : undefined;
}

async function haRequest(ctx: Context, path: string, init: RequestInit): Promise<Response> {
  const response = await ctx.fetch(`${BASE_URL}${path}`, {
    ...init,
    signal: ctx.signal,
    redirect: "manual",
    headers: {
      ...ctx.app.accounts.homeAssistant.headers(),
      ...(init.headers ?? {}),
    },
  });
  if (response.status === 401) throw new ProviderError({ reason: "unauthorized", status: 401 });
  if (response.status >= 500) throw new ProviderError({ reason: "unavailable", status: response.status });
  return response;
}

async function haGetJson<T>(ctx: Context, path: string): Promise<T> {
  const response = await haRequest(ctx, path, {
    method: "GET",
    headers: { accept: "application/json" },
  });
  const text = await response.text();
  if (response.status === 404) {
    throw new Error(`Home Assistant resource not found: ${path}`);
  }
  if (!response.ok) {
    throw new Error(`Home Assistant GET ${path} failed (HTTP ${response.status}): ${text.slice(0, 300)}`);
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new Error(`Home Assistant GET ${path} returned non-JSON response: ${text.slice(0, 300)}`);
  }
}

async function haSendJson<T>(ctx: Context, method: "POST" | "DELETE", path: string, body?: unknown): Promise<T> {
  const response = await haRequest(ctx, path, {
    method,
    headers: {
      accept: "application/json",
      ...(body !== undefined ? { "content-type": "application/json" } : {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  const text = await response.text();
  if (response.status === 404) {
    throw new Error(`Home Assistant resource not found: ${path}`);
  }
  if (!response.ok) {
    throw new Error(`Home Assistant ${method} ${path} failed (HTTP ${response.status}): ${text.slice(0, 500)}`);
  }
  if (text.trim() === "") return {} as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new Error(`Home Assistant ${method} ${path} returned non-JSON response: ${text.slice(0, 300)}`);
  }
}

function validateAutomationId(raw: string): string {
  const id = raw.trim();
  if (!AUTOMATION_ID_RE.test(id)) {
    throw new Error(
      `Invalid automation id ${JSON.stringify(raw)}. Use 1-128 letters, digits, underscores, or hyphens (not the "automation." entity_id).`,
    );
  }
  return id;
}

function validateScriptId(raw: string): string {
  const id = raw.trim();
  if (id.startsWith("script.")) {
    throw new Error(
      `Invalid script id ${JSON.stringify(raw)}. Pass only the object_id without the "script." prefix (for example ${JSON.stringify(id.slice("script.".length))}).`,
    );
  }
  if (!SCRIPT_ID_RE.test(id)) {
    throw new Error(`Invalid script id ${JSON.stringify(raw)}. Use 1-128 lowercase letters, digits, or underscores.`);
  }
  return id;
}

async function haRenderTemplateJson<T>(ctx: Context, template: string): Promise<T> {
  const response = await haRequest(ctx, "/api/template", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      accept: "application/json, text/plain",
    },
    body: JSON.stringify({ template }),
  });
  const text = await response.text();
  if (!response.ok) {
    throw new Error(`Home Assistant POST /api/template failed (HTTP ${response.status}): ${text.slice(0, 300)}`);
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new Error(`Home Assistant POST /api/template returned non-JSON output: ${text.slice(0, 300)}`);
  }
}

async function fetchAllEntityMetadata(ctx: Context, required: boolean): Promise<Map<string, EntityMetadata>> {
  try {
    const rows = await haRenderTemplateJson<Array<[string, string | null, string | null, string[] | null]>>(
      ctx,
      ALL_ENTITY_METADATA_TEMPLATE,
    );
    const map = new Map<string, EntityMetadata>();
    if (!Array.isArray(rows)) return map;
    for (const row of rows) {
      if (!Array.isArray(row) || typeof row[0] !== "string") continue;
      const [entityId, area, device, labels] = row;
      map.set(entityId, {
        ...(typeof area === "string" && area.trim() !== "" ? { area } : {}),
        ...(typeof device === "string" && device.trim() !== "" ? { device } : {}),
        labels: Array.isArray(labels) ? labels.filter((l): l is string => typeof l === "string" && l.trim() !== "") : [],
      });
    }
    return map;
  } catch (err) {
    if (required) throw err;
    return new Map();
  }
}

async function fetchSingleEntityMetadata(ctx: Context, entityId: string): Promise<EntityMetadata> {
  // entityId is validated against ENTITY_ID_RE before reaching this helper.
  const template = `{%- set eid = '${entityId}' -%}
{%- set area = area_name(eid) -%}
{%- set dev = device_attr(eid, 'name_by_user') or device_attr(eid, 'name') -%}
{%- set lns = namespace(v=[]) -%}
{%- for lid in labels(eid) -%}
  {%- set lname = label_name(lid) -%}
  {%- set lns.v = lns.v + [lname if lname else lid] -%}
{%- endfor -%}
{{ [area, dev, lns.v] | tojson }}`;
  try {
    const row = await haRenderTemplateJson<[string | null, string | null, string[] | null]>(ctx, template);
    if (!Array.isArray(row)) return { labels: [] };
    const [area, device, labels] = row;
    return {
      ...(typeof area === "string" && area.trim() !== "" ? { area } : {}),
      ...(typeof device === "string" && device.trim() !== "" ? { device } : {}),
      labels: Array.isArray(labels) ? labels.filter((l): l is string => typeof l === "string" && l.trim() !== "") : [],
    };
  } catch {
    return { labels: [] };
  }
}

// --- Read-only REST query tools ---

const EntitySummary = object({
  entity_id: string(),
  domain: string(),
  friendly_name: string().optional(),
  state: string(),
  area: string().optional(),
  device: string().optional(),
  labels: array(string()),
  device_class: string().optional(),
  unit_of_measurement: string().optional(),
  last_changed: string().optional(),
});

const searchEntities = query(
  {
    description:
      "Search and list Home Assistant entities with their exact entity_id, friendly_name, domain, state, area, device, and labels. Covers all entities in Home Assistant, not only those exposed to Assist.",
    input: object({
      query: string({
        description:
          "Optional space-separated keywords matched case-insensitively against entity_id, friendly_name, area, device, and labels.",
      }).optional(),
      domain: string({
        description: 'Optional exact domain filter such as "light", "sensor", "binary_sensor", "automation", or "script".',
      }).optional(),
      area: string({
        description: 'Optional case-insensitive area name filter such as "Wohnzimmer".',
      }).optional(),
      label: string({
        description: "Optional case-insensitive label filter.",
      }).optional(),
      state: string({
        description: 'Optional exact state filter (case-insensitive) such as "on", "off", or "unavailable".',
      }).optional(),
      includeUnavailable: boolean({
        description: 'Include entities whose state is "unavailable" or "unknown". Default true.',
      }).default(true),
      limit: number({
        description: `Maximum entities to return (1-${MAX_ENTITY_LIMIT}). Default ${DEFAULT_ENTITY_LIMIT}.`,
      }).default(DEFAULT_ENTITY_LIMIT),
      offset: number({
        description: "Zero-based pagination offset. Default 0.",
      }).default(0),
    }),
    output: object({
      total: number(),
      offset: number(),
      limit: number(),
      hasMore: boolean(),
      domains: array(object({ domain: string(), count: number() })),
      entities: array(EntitySummary),
    }),
  },
  async (ctx: Context, input) => {
    const needsMetadata = Boolean(input.area?.trim() || input.label?.trim());
    const [states, metadata] = await Promise.all([
      haGetJson<HaState[]>(ctx, "/api/states"),
      fetchAllEntityMetadata(ctx, needsMetadata),
    ]);

    const domainFilter = input.domain?.trim().toLowerCase();
    const areaFilter = input.area?.trim().toLowerCase();
    const labelFilter = input.label?.trim().toLowerCase();
    const stateFilter = input.state?.trim().toLowerCase();
    const queryTokens = (input.query ?? "")
      .trim()
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);

    const matched = [];
    const domainCounts = new Map<string, number>();

    for (const item of states) {
      if (!item || typeof item.entity_id !== "string") continue;
      const domain = splitDomain(item.entity_id);
      if (domainFilter && domain.toLowerCase() !== domainFilter) continue;

      const stateStr = String(item.state ?? "");
      const stateLower = stateStr.toLowerCase();
      if (!input.includeUnavailable && (stateLower === "unavailable" || stateLower === "unknown")) continue;
      if (stateFilter && stateLower !== stateFilter) continue;

      const meta = metadata.get(item.entity_id) ?? { labels: [] };
      if (areaFilter && !(meta.area?.toLowerCase().includes(areaFilter) ?? false)) continue;
      if (labelFilter && !meta.labels.some((l) => l.toLowerCase().includes(labelFilter))) continue;

      const friendlyName = stringAttr(item.attributes, "friendly_name");
      if (queryTokens.length > 0) {
        const haystack = [item.entity_id, friendlyName ?? "", meta.area ?? "", meta.device ?? "", ...meta.labels]
          .join(" ")
          .toLowerCase();
        if (!queryTokens.every((token) => haystack.includes(token))) continue;
      }

      domainCounts.set(domain, (domainCounts.get(domain) ?? 0) + 1);
      const deviceClass = stringAttr(item.attributes, "device_class");
      const unit = stringAttr(item.attributes, "unit_of_measurement");
      matched.push({
        entity_id: item.entity_id,
        domain,
        ...(friendlyName ? { friendly_name: friendlyName } : {}),
        state: stateStr,
        ...(meta.area ? { area: meta.area } : {}),
        ...(meta.device ? { device: meta.device } : {}),
        labels: meta.labels,
        ...(deviceClass ? { device_class: deviceClass } : {}),
        ...(unit ? { unit_of_measurement: unit } : {}),
        ...(item.last_changed ? { last_changed: item.last_changed } : {}),
      });
    }

    matched.sort((a, b) => a.entity_id.localeCompare(b.entity_id));
    const limit = clamp(input.limit, 1, MAX_ENTITY_LIMIT);
    const offset = clamp(input.offset, 0, Math.max(0, matched.length));
    const domains = [...domainCounts.entries()]
      .map(([domain, count]) => ({ domain, count }))
      .sort((a, b) => b.count - a.count || a.domain.localeCompare(b.domain));

    return {
      total: matched.length,
      offset,
      limit,
      hasMore: offset + limit < matched.length,
      domains,
      entities: matched.slice(offset, offset + limit),
    };
  },
);

const getEntity = query(
  {
    description:
      "Get the full current state, all attributes, area, device, and labels for one Home Assistant entity by exact entity_id.",
    input: object({
      entity_id: string({
        description: 'Exact entity_id such as "light.wohnzimmer" or "sensor.travel_time_to_work".',
        minLength: 3,
      }),
    }),
    output: object({
      entity_id: string(),
      domain: string(),
      friendly_name: string().optional(),
      state: string(),
      area: string().optional(),
      device: string().optional(),
      labels: array(string()),
      attributes: record(json()),
      last_changed: string().optional(),
      last_updated: string().optional(),
    }),
  },
  async (ctx: Context, input) => {
    const entityId = input.entity_id.trim();
    if (!ENTITY_ID_RE.test(entityId)) {
      throw new Error(`Invalid entity_id ${JSON.stringify(entityId)}. Expected format "domain.object_id".`);
    }
    const [stateObj, meta] = await Promise.all([
      haGetJson<HaState>(ctx, `/api/states/${entityId}`),
      fetchSingleEntityMetadata(ctx, entityId),
    ]);
    const attrs = (stateObj.attributes && typeof stateObj.attributes === "object" ? stateObj.attributes : {}) as Record<
      string,
      unknown
    >;
    const friendlyName = stringAttr(attrs, "friendly_name");
    return {
      entity_id: stateObj.entity_id,
      domain: splitDomain(stateObj.entity_id),
      ...(friendlyName ? { friendly_name: friendlyName } : {}),
      state: String(stateObj.state ?? ""),
      ...(meta.area ? { area: meta.area } : {}),
      ...(meta.device ? { device: meta.device } : {}),
      labels: meta.labels,
      attributes: attrs,
      ...(stateObj.last_changed ? { last_changed: stateObj.last_changed } : {}),
      ...(stateObj.last_updated ? { last_updated: stateObj.last_updated } : {}),
    };
  },
);

const ServiceSummary = object({
  action: string(),
  domain: string(),
  service: string(),
  name: string().optional(),
  description: string().optional(),
  target: json().optional(),
  fields: record(json()).optional(),
});

const listServices = query(
  {
    description:
      "List Home Assistant services (actions) and their parameter schemas, optionally filtered by domain or keyword. Use when writing automations or scripts.",
    input: object({
      domain: string({
        description: 'Optional exact domain filter such as "light", "notify", or "homeassistant".',
      }).optional(),
      query: string({
        description: "Optional space-separated keywords matched case-insensitively against action name and description.",
      }).optional(),
      includeFields: boolean({
        description: "Include full parameter field schemas and target selectors. Default true.",
      }).default(true),
      limit: number({
        description: `Maximum services to return (1-${MAX_SERVICE_LIMIT}). Default ${DEFAULT_SERVICE_LIMIT}.`,
      }).default(DEFAULT_SERVICE_LIMIT),
      offset: number({
        description: "Zero-based pagination offset. Default 0.",
      }).default(0),
    }),
    output: object({
      total: number(),
      offset: number(),
      limit: number(),
      hasMore: boolean(),
      domains: array(string()),
      services: array(ServiceSummary),
    }),
  },
  async (ctx: Context, input) => {
    const rawDomains = await haGetJson<HaServiceDomain[]>(ctx, "/api/services");
    const domainFilter = input.domain?.trim().toLowerCase();
    const queryTokens = (input.query ?? "")
      .trim()
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);

    const matched = [];
    const matchedDomains = new Set<string>();

    for (const entry of rawDomains) {
      if (!entry || typeof entry.domain !== "string" || !entry.services || typeof entry.services !== "object") continue;
      if (domainFilter && entry.domain.toLowerCase() !== domainFilter) continue;

      for (const [serviceName, def] of Object.entries(entry.services)) {
        const action = `${entry.domain}.${serviceName}`;
        const name = typeof def?.name === "string" && def.name.trim() !== "" ? def.name : undefined;
        const description =
          typeof def?.description === "string" && def.description.trim() !== "" ? def.description : undefined;

        if (queryTokens.length > 0) {
          const haystack = [action, name ?? "", description ?? ""].join(" ").toLowerCase();
          if (!queryTokens.every((token) => haystack.includes(token))) continue;
        }

        matchedDomains.add(entry.domain);
        matched.push({
          action,
          domain: entry.domain,
          service: serviceName,
          ...(name ? { name } : {}),
          ...(description ? { description } : {}),
          ...(input.includeFields && def?.target !== undefined ? { target: def.target } : {}),
          ...(input.includeFields && def?.fields && typeof def.fields === "object" ? { fields: def.fields } : {}),
        });
      }
    }

    matched.sort((a, b) => a.action.localeCompare(b.action));
    const limit = clamp(input.limit, 1, MAX_SERVICE_LIMIT);
    const offset = clamp(input.offset, 0, Math.max(0, matched.length));

    return {
      total: matched.length,
      offset,
      limit,
      hasMore: offset + limit < matched.length,
      domains: [...matchedDomains].sort(),
      services: matched.slice(offset, offset + limit),
    };
  },
);

// --- Automation & Script config tools (automations.yaml / scripts.yaml) ---

const getAutomation = query(
  {
    description:
      "Read the configuration of a UI-managed Home Assistant automation (automations.yaml) by its config id. Find an existing automation's config id via getEntity on automation.<name> (attributes.id).",
    input: object({
      id: string({
        description: 'Automation config id (from attributes.id, such as "1712345678901" or "commute_updates").',
        minLength: 1,
      }),
    }),
    output: object({
      id: string(),
      config: record(json()),
    }),
  },
  async (ctx: QCtx, input) => {
    const id = validateAutomationId(input.id);
    const config = await haGetJson<Record<string, unknown>>(ctx, `/api/config/automation/config/${id}`);
    return { id, config };
  },
);

const saveAutomation = mutation(
  {
    description:
      "Create or overwrite a UI-managed Home Assistant automation in automations.yaml and hot-reload it immediately. Requires approval. Cannot edit automations defined in packages or custom YAML includes.",
    approval: always(),
    input: object({
      id: string({
        description:
          'Unique automation config id (letters, digits, underscores, or hyphens). Reuse an existing id from attributes.id to update it.',
        minLength: 1,
      }),
      config: record(json(), {
        description:
          "Full Home Assistant automation configuration object (alias, description, triggers/trigger, conditions/condition, actions/action, mode, or use_blueprint). The id field is set automatically.",
      }),
    }),
    output: object({
      id: string(),
      saved: boolean(),
      result: json(),
    }),
  },
  async (ctx: MCtx, input) => {
    const id = validateAutomationId(input.id);
    const payload = { ...input.config, id };
    const result = await haSendJson<unknown>(ctx, "POST", `/api/config/automation/config/${id}`, payload);
    return { id, saved: true, result };
  },
);

const deleteAutomation = mutation(
  {
    description:
      "Delete a UI-managed Home Assistant automation from automations.yaml and hot-reload. Requires approval.",
    approval: always(),
    input: object({
      id: string({
        description: "Automation config id (from attributes.id) to delete.",
        minLength: 1,
      }),
    }),
    output: object({
      id: string(),
      deleted: boolean(),
      result: json(),
    }),
  },
  async (ctx: MCtx, input) => {
    const id = validateAutomationId(input.id);
    const result = await haSendJson<unknown>(ctx, "DELETE", `/api/config/automation/config/${id}`);
    return { id, deleted: true, result };
  },
);

const getScript = query(
  {
    description:
      "Read the configuration of a UI-managed Home Assistant script (scripts.yaml) by its object_id (the part after script.).",
    input: object({
      id: string({
        description: 'Script object_id without the "script." prefix (for example "goodnight_routine").',
        minLength: 1,
      }),
    }),
    output: object({
      id: string(),
      entity_id: string(),
      config: record(json()),
    }),
  },
  async (ctx: QCtx, input) => {
    const id = validateScriptId(input.id);
    const config = await haGetJson<Record<string, unknown>>(ctx, `/api/config/script/config/${id}`);
    return { id, entity_id: `script.${id}`, config };
  },
);

const saveScript = mutation(
  {
    description:
      "Create or overwrite a UI-managed Home Assistant script in scripts.yaml and hot-reload it immediately. Requires approval. Cannot edit scripts defined in packages or custom YAML includes.",
    approval: always(),
    input: object({
      id: string({
        description:
          'Script object_id without the "script." prefix (lowercase letters, digits, underscores). Creates or updates script.<id>.',
        minLength: 1,
      }),
      config: record(json(), {
        description:
          "Full Home Assistant script configuration object (alias, sequence, optional description, fields, mode, icon).",
      }),
    }),
    output: object({
      id: string(),
      entity_id: string(),
      saved: boolean(),
      result: json(),
    }),
  },
  async (ctx: MCtx, input) => {
    const id = validateScriptId(input.id);
    const result = await haSendJson<unknown>(ctx, "POST", `/api/config/script/config/${id}`, input.config);
    return { id, entity_id: `script.${id}`, saved: true, result };
  },
);

const deleteScript = mutation(
  {
    description: "Delete a UI-managed Home Assistant script from scripts.yaml and hot-reload. Requires approval.",
    approval: always(),
    input: object({
      id: string({
        description: 'Script object_id without the "script." prefix to delete.',
        minLength: 1,
      }),
    }),
    output: object({
      id: string(),
      entity_id: string(),
      deleted: boolean(),
      result: json(),
    }),
  },
  async (ctx: MCtx, input) => {
    const id = validateScriptId(input.id);
    const result = await haSendJson<unknown>(ctx, "DELETE", `/api/config/script/config/${id}`);
    return { id, entity_id: `script.${id}`, deleted: true, result };
  },
);

const instructions = `
Home Assistant access (\`${BASE_URL}\`) combining REST discovery, automation/script management, and the native Assist MCP server.

- Use \`searchEntities\` to look up exact \`entity_id\` values, areas, devices, labels, and states across all Home Assistant entities (including entities not exposed to Assist).
- Use \`getEntity\` with an exact \`entity_id\` to inspect all attributes (including \`attributes.id\` for existing automations) when building triggers, conditions, or templates.
- Use \`listServices\` to check exact \`domain.service\` action names, target rules, and field schemas for automations and scripts.
- Use \`getAutomation\` / \`getScript\` to inspect existing UI-managed configs (\`automations.yaml\` / \`scripts.yaml\`), and \`saveAutomation\` / \`deleteAutomation\` / \`saveScript\` / \`deleteScript\` (all require user approval) to install, update, or remove them.
- Use \`assist.*\` tools for Assist live context, controlling devices, broadcasting messages, and managing to-do lists.
`;

export default defineApp(requirements, async ({ app, cache, signal }) => {
  const account = app.accounts.homeAssistant;
  const assist = router(
    withApprovals(
      await mcpRouter(
        {
          url: MCP_URL,
          account,
          headers: account.headers(),
          cache,
          signal,
        },
        {
          homeassistant__GetLiveContext: "query",
          llm__GetDateTime: "query",
          todo__get_items: "query",
        },
      ),
      (tool) => (toolAnnotations(tool)?.destructiveHint === true ? always() : undefined),
    ),
    {
      title: "Assist MCP",
      description:
        "Home Assistant native Model Context Protocol Server (/api/mcp) for Assist live context, device control, and to-do lists.",
    },
  );

  return {
    tools: router(
      {
        searchEntities,
        getEntity,
        listServices,
        getAutomation,
        saveAutomation,
        deleteAutomation,
        getScript,
        saveScript,
        deleteScript,
        assist,
      },
      {
        title: "Home Assistant",
        description:
          "Home Assistant entity/service discovery, automation and script management (REST API), and Assist MCP tools (https://homeassistant.home.stefancyliax.de).",
        instructions,
      },
    ),
  };
});
