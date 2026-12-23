import {
  array,
  boolean,
  defineApp,
  json,
  number,
  object,
  query,
  record,
  router,
  string,
} from "apps";

// Read-only Loki client for the homelab monitoring stack (infra-node).
// Reached over the LAN via Executor (EXECUTOR_APPS_ALLOW_PRIVATE_FETCH=true).
const LOKI_BASE_URL = "http://10.1.23.184:3100";
const MAX_RANGE_SECONDS = 14 * 24 * 3600; // Loki retention is 14 days (336h)
const DEFAULT_LIMIT = 200;
const MAX_LIMIT = 2000;
const MAX_LINE_CHARS = 1000;

const ERROR_LEVEL_RE = "(?i)(emerg|alert|crit|critical|err|error|fatal|panic)";
const WARN_LEVEL_RE = "(?i)(warn|warning)";
const ERROR_OR_WARN_LEVEL_RE = "(?i)(emerg|alert|crit|critical|err|error|fatal|panic|warn|warning)";

type FetchFn = typeof fetch;
const textEncoder = new TextEncoder();

async function sha256Hex12(input: string): Promise<string> {
  const buf = await crypto.subtle.digest("SHA-256", textEncoder.encode(input));
  const bytes = new Uint8Array(buf);
  let out = "";
  for (let i = 0; i < 6; i++) {
    out += bytes[i].toString(16).padStart(2, "0");
  }
  return out;
}

function parseDurationSeconds(raw: string): number {
  const trimmed = raw.trim();
  const match = trimmed.match(/^(\d+(?:\.\d+)?)\s*([smhd])$/i);
  if (!match) {
    throw new Error(`Invalid duration ${JSON.stringify(raw)}. Use formats like "30m", "24h", or "7d".`);
  }
  const value = Number(match[1]);
  const unit = match[2].toLowerCase();
  const mult = unit === "s" ? 1 : unit === "m" ? 60 : unit === "h" ? 3600 : 86400;
  const seconds = Math.round(value * mult);
  if (!Number.isFinite(seconds) || seconds <= 0) {
    throw new Error(`Duration must be positive: ${JSON.stringify(raw)}`);
  }
  return Math.min(seconds, MAX_RANGE_SECONDS);
}

function parseIsoMs(raw: string, field: string): number {
  const ms = Date.parse(raw);
  if (!Number.isFinite(ms)) {
    throw new Error(`Invalid ISO-8601 timestamp for ${field}: ${JSON.stringify(raw)}`);
  }
  return ms;
}

function resolveWindow(input: { since?: string; start?: string; end?: string }): {
  startMs: number;
  endMs: number;
  rangeSeconds: number;
  startIso: string;
  endIso: string;
} {
  const endMs = input.end ? parseIsoMs(input.end, "end") : Date.now();
  let startMs: number;
  if (input.start) {
    startMs = parseIsoMs(input.start, "start");
  } else {
    const durationSec = parseDurationSeconds(input.since ?? "24h");
    startMs = endMs - durationSec * 1000;
  }
  if (startMs >= endMs) {
    throw new Error(
      `Invalid time window: start (${new Date(startMs).toISOString()}) must be before end (${new Date(endMs).toISOString()}).`,
    );
  }
  const rangeSeconds = Math.max(1, Math.min(MAX_RANGE_SECONDS, Math.round((endMs - startMs) / 1000)));
  const clampedStartMs = endMs - rangeSeconds * 1000;
  return {
    startMs: clampedStartMs,
    endMs,
    rangeSeconds,
    startIso: new Date(clampedStartMs).toISOString(),
    endIso: new Date(endMs).toISOString(),
  };
}

function msToNs(ms: number): string {
  return `${Math.trunc(ms)}000000`;
}

function nsToIso(ns: string): string {
  const ms = Number(ns.length > 6 ? ns.slice(0, -6) : "0");
  return Number.isFinite(ms) ? new Date(ms).toISOString() : ns;
}

function escapeLogqlString(value: string): string {
  return value.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n");
}

function buildStreamSelector(filters: {
  job?: string;
  host?: string;
  unit?: string;
  container?: string;
}): string {
  const matchers: string[] = [];
  if (filters.job) matchers.push(`job="${escapeLogqlString(filters.job)}"`);
  if (filters.host) matchers.push(`host="${escapeLogqlString(filters.host)}"`);
  if (filters.unit) matchers.push(`unit="${escapeLogqlString(filters.unit)}"`);
  if (filters.container) matchers.push(`container="${escapeLogqlString(filters.container)}"`);
  if (matchers.length === 0) {
    matchers.push(`job=~".+"`);
  }
  return `{${matchers.join(", ")}}`;
}

function sourceName(labels: Record<string, string>): string {
  if (labels.container) return labels.container;
  if (labels.unit) return labels.unit;
  if (labels.service_name) return labels.service_name;
  return labels.job || "unknown";
}

function severityFilterExpr(severity: string): string {
  const sev = severity.trim().toLowerCase();
  if (sev === "error") return ` | detected_level=~"${ERROR_LEVEL_RE}"`;
  if (sev === "warning") return ` | detected_level=~"${WARN_LEVEL_RE}"`;
  if (sev === "error_or_warning") return ` | detected_level=~"${ERROR_OR_WARN_LEVEL_RE}"`;
  if (sev === "all") return "";
  throw new Error(`Invalid severity ${JSON.stringify(severity)}. Use "error", "warning", "error_or_warning", or "all".`);
}

function isTracebackNoiseLine(line: string): boolean {
  const t = line.trim();
  return (
    t === "Traceback (most recent call last):" ||
    /^File ".*", line \d+/.test(t) ||
    /^raise\s+\S+/.test(t) ||
    /^During handling of the above exception/.test(t) ||
    /^The above exception was the direct cause/.test(t)
  );
}

function normalizeLineForGrouping(line: string): string {
  return line
    .trim()
    // ISO and Python/syslog timestamps
    .replace(/\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b/g, "<ts>")
    // UUIDs
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, "<uuid>")
    // Synapse sync tokens, txn hex suffixes, and request IDs
    .replace(/\b(?:GET|POST|PUT|DELETE|PATCH|HEAD)-\d+\b/g, "<req>")
    .replace(/\{([a-z0-9_]+)-[0-9a-f]{1,8}\}/gi, "{$1-<hex>}")
    .replace(/\bs\d+(?:_\d+){3,}\b/g, "<sync_tok>")
    .replace(/pos=\d+(?:%2F|\/)<sync_tok>/gi, "pos=<sync_tok>")
    // Hex pointers & long hex/commit/store hashes
    .replace(/\b0x[0-9a-f]+\b/gi, "<hex>")
    .replace(/\/nix\/store\/[a-z0-9]{32}-/g, "/nix/store/<hash>-")
    .replace(/\b[0-9a-f]{12,}\b/gi, "<id>")
    // IPv4 + optional port
    .replace(/\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b/g, "<ip>")
    // Common variable JSON/KV telemetry and retry/batch counters
    .replace(/"(?:ts|duration|remote_port|Content-Length)"\s*:\s*(?:"[^"]*"|\d+(?:\.\d+)?)/g, '"<meta>":<num>')
    .replace(/\b(document_id|document|page|age|stage_age|pid|port|attempt)=\d+/gi, "$1=<num>")
    .replace(/\battempt\s+\d+(?:\/\d+)?\b/gi, "attempt <n>")
    .replace(/\b\d+\/\d+\s+chunks\b/gi, "<n>/<n> chunks")
    .replace(/\bfor\s+\d+\s+memor(?:y|ies)\b/gi, "for <n> memories")
    .replace(/\bdocument \d+\b/gi, "document <num>")
    .replace(/\b\d+(?:\.\d+)?(?:ms|us|µs|ns|s|m|B|KB|MB|GB)\b/g, "<num>")
    .replace(/\b\d+\.\d+\b/g, "<num>")
    .replace(/\b\d{3,}\b/g, "<num>")
    .replace(/\s+/g, " ")
    .slice(0, 220);
}

function truncateLine(line: string): string {
  if (line.length <= MAX_LINE_CHARS) return line;
  return `${line.slice(0, MAX_LINE_CHARS)}… [truncated ${line.length - MAX_LINE_CHARS} chars]`;
}

async function lokiGetJson(
  fetchFn: FetchFn,
  signal: AbortSignal,
  path: string,
  params?: Record<string, string>,
): Promise<Record<string, unknown>> {
  const url = new URL(path, LOKI_BASE_URL);
  if (params) {
    for (const [key, val] of Object.entries(params)) {
      url.searchParams.set(key, val);
    }
  }
  const resp = await fetchFn(url.toString(), { method: "GET", signal });
  const text = await resp.text();
  if (!resp.ok) {
    throw new Error(`Loki ${path} failed (${resp.status}): ${text.slice(0, 500)}`);
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(`Loki ${path} returned non-JSON response: ${text.slice(0, 300)}`);
  }
  if (!parsed || typeof parsed !== "object") {
    throw new Error(`Loki ${path} returned unexpected payload`);
  }
  const obj = parsed as Record<string, unknown>;
  if (obj.status && obj.status !== "success") {
    throw new Error(`Loki ${path} error: ${String(obj.error ?? obj.status)}`);
  }
  return obj;
}

type VectorSample = {
  metric: Record<string, string>;
  value: number;
};

type MatrixSeries = {
  metric: Record<string, string>;
  values: number[];
};

async function runInstantVector(
  fetchFn: FetchFn,
  signal: AbortSignal,
  logql: string,
  timeMs: number,
): Promise<VectorSample[]> {
  const payload = await lokiGetJson(fetchFn, signal, "/loki/api/v1/query", {
    query: logql,
    time: msToNs(timeMs),
    limit: "5000",
  });
  const data = (payload.data ?? {}) as Record<string, unknown>;
  const results = Array.isArray(data.result) ? data.result : [];
  const samples: VectorSample[] = [];
  for (const item of results) {
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    const metricRaw = (rec.metric && typeof rec.metric === "object" ? rec.metric : {}) as Record<string, unknown>;
    const metric: Record<string, string> = {};
    for (const [k, v] of Object.entries(metricRaw)) {
      metric[k] = String(v);
    }
    const valPair = Array.isArray(rec.value) ? rec.value : [];
    const num = Number(valPair[1] ?? 0);
    if (Number.isFinite(num)) {
      samples.push({ metric, value: Math.round(num) });
    }
  }
  return samples;
}

async function runDailyMatrix(
  fetchFn: FetchFn,
  signal: AbortSignal,
  logql: string,
  startMs: number,
  endMs: number,
): Promise<MatrixSeries[]> {
  const payload = await lokiGetJson(fetchFn, signal, "/loki/api/v1/query_range", {
    query: logql,
    start: msToNs(startMs),
    end: msToNs(endMs),
    step: "86400s",
  });
  const data = (payload.data ?? {}) as Record<string, unknown>;
  const results = Array.isArray(data.result) ? data.result : [];
  const out: MatrixSeries[] = [];
  for (const item of results) {
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    const metricRaw = (rec.metric && typeof rec.metric === "object" ? rec.metric : {}) as Record<string, unknown>;
    const metric: Record<string, string> = {};
    for (const [k, v] of Object.entries(metricRaw)) {
      metric[k] = String(v);
    }
    const pairs = Array.isArray(rec.values) ? rec.values : [];
    const values: number[] = [];
    for (const p of pairs) {
      if (Array.isArray(p) && p.length >= 2) {
        const n = Number(p[1]);
        if (Number.isFinite(n)) values.push(Math.round(n));
      }
    }
    out.push({ metric, values });
  }
  return out;
}

type RawLogEntry = {
  tsNs: string;
  timestamp: string;
  dateUtc: string;
  host: string;
  job: string;
  source: string;
  level: string;
  line: string;
};

async function fetchLogEntries(
  fetchFn: FetchFn,
  signal: AbortSignal,
  logql: string,
  startMs: number,
  endMs: number,
  limit: number,
  direction: "backward" | "forward",
): Promise<RawLogEntry[]> {
  const payload = await lokiGetJson(fetchFn, signal, "/loki/api/v1/query_range", {
    query: logql,
    start: msToNs(startMs),
    end: msToNs(endMs),
    limit: String(limit),
    direction,
  });
  const data = (payload.data ?? {}) as Record<string, unknown>;
  const streams = Array.isArray(data.result) ? data.result : [];

  const flat: RawLogEntry[] = [];
  for (const s of streams) {
    if (!s || typeof s !== "object") continue;
    const rec = s as Record<string, unknown>;
    const streamRaw = (rec.stream && typeof rec.stream === "object" ? rec.stream : {}) as Record<string, unknown>;
    const stream: Record<string, string> = {};
    for (const [k, v] of Object.entries(streamRaw)) stream[k] = String(v);
    const host = stream.host || "unknown";
    const job = stream.job || "unknown";
    const source = sourceName(stream);
    const level = stream.detected_level || stream.level || "unknown";
    const values = Array.isArray(rec.values) ? rec.values : [];
    for (const pair of values) {
      if (!Array.isArray(pair) || pair.length < 2) continue;
      const tsNs = String(pair[0]);
      const iso = nsToIso(tsNs);
      flat.push({
        tsNs,
        timestamp: iso,
        dateUtc: iso.slice(0, 10),
        host,
        job,
        source,
        level,
        line: truncateLine(String(pair[1])),
      });
    }
  }
  flat.sort((a, b) => (direction === "forward" ? a.tsNs.localeCompare(b.tsNs) : b.tsNs.localeCompare(a.tsNs)));
  return flat;
}

async function mapWithConcurrency<T, R>(items: readonly T[], concurrency: number, fn: (item: T) => Promise<R>): Promise<R[]> {
  const results = new Array<R>(items.length);
  let nextIdx = 0;
  const workerCount = Math.min(concurrency, items.length);
  await Promise.all(
    Array.from({ length: workerCount }, async () => {
      while (true) {
        const idx = nextIdx++;
        if (idx >= items.length) return;
        results[idx] = await fn(items[idx]);
      }
    }),
  );
  return results;
}

function round1(value: number): number {
  return Math.round(value * 10) / 10;
}

const health = query(
  {
    description: "Check whether the homelab Loki instance is ready and reachable.",
    input: object({}),
    output: object({
      ready: boolean(),
      status: number(),
      body: string(),
      endpoint: string(),
    }),
  },
  async ({ fetch, signal }) => {
    const resp = await fetch(`${LOKI_BASE_URL}/ready`, { method: "GET", signal });
    const body = (await resp.text()).trim();
    return {
      ready: resp.ok,
      status: resp.status,
      body,
      endpoint: LOKI_BASE_URL,
    };
  },
);

const labels = query(
  {
    description: "List available Loki label names over a time window (e.g. job, host, unit, container, level, detected_level).",
    input: object({
      since: string({ description: 'Lookback duration such as "24h" or "7d". Default "24h".' }).default("24h"),
      start: string({ description: "Optional ISO-8601 start timestamp (overrides since)." }).optional(),
      end: string({ description: "Optional ISO-8601 end timestamp (defaults to now)." }).optional(),
    }),
    output: object({
      start: string(),
      end: string(),
      labels: array(string()),
    }),
  },
  async ({ fetch, signal }, input) => {
    const win = resolveWindow(input);
    const payload = await lokiGetJson(fetch, signal, "/loki/api/v1/labels", {
      start: msToNs(win.startMs),
      end: msToNs(win.endMs),
    });
    const list = Array.isArray(payload.data) ? payload.data.map(String).sort() : [];
    return { start: win.startIso, end: win.endIso, labels: list };
  },
);

const labelValues = query(
  {
    description: "List all values for a Loki label (e.g. host, unit, container, job) over a time window.",
    input: object({
      label: string({ description: 'Label name such as "host", "container", "unit", or "job".' }),
      since: string({ description: 'Lookback duration such as "24h" or "7d". Default "24h".' }).default("24h"),
      start: string({ description: "Optional ISO-8601 start timestamp (overrides since)." }).optional(),
      end: string({ description: "Optional ISO-8601 end timestamp (defaults to now)." }).optional(),
    }),
    output: object({
      label: string(),
      start: string(),
      end: string(),
      values: array(string()),
    }),
  },
  async ({ fetch, signal }, input) => {
    const win = resolveWindow(input);
    const safeLabel = encodeURIComponent(input.label.trim());
    const payload = await lokiGetJson(fetch, signal, `/loki/api/v1/label/${safeLabel}/values`, {
      start: msToNs(win.startMs),
      end: msToNs(win.endMs),
    });
    const values = Array.isArray(payload.data) ? payload.data.map(String).sort() : [];
    return { label: input.label, start: win.startIso, end: win.endIso, values };
  },
);

const SourceSummarySchema = object({
  host: string(),
  job: string(),
  source: string(),
  total: number(),
  errors: number(),
  warnings: number(),
  baselineAvgErrors: number(),
  baselineMaxErrors: number(),
  baselineErrorDays: number(),
  baselineAvgWarnings: number(),
  baselineMaxWarnings: number(),
  baselineWarningDays: number(),
  errorDelta: number(),
  warningDelta: number(),
  status: string(),
});

const HostSummarySchema = object({
  host: string(),
  total: number(),
  errors: number(),
  warnings: number(),
  baselineAvgErrors: number(),
  baselineAvgWarnings: number(),
  baselineDaysActive: number(),
});

const summary = query(
  {
    description:
      "Aggregate homelab log volume, error counts, and warning counts per host and per source (systemd unit or Docker container), compared against a multi-day rolling baseline (default 7 days) to flag new or spiking sources and silent hosts.",
    input: object({
      since: string({ description: 'Window duration such as "24h" or "12h". Default "24h".' }).default("24h"),
      start: string({ description: "Optional ISO-8601 start timestamp (overrides since)." }).optional(),
      end: string({ description: "Optional ISO-8601 end timestamp (defaults to now)." }).optional(),
      host: string({ description: "Optional host filter." }).optional(),
      job: string({ description: 'Optional job filter ("systemd-journal" or "docker").' }).optional(),
      compareBaseline: boolean({
        description: "Compute multi-day baseline stats (avg, max, active days) over the preceding baselineDays. Default true.",
      }).default(true),
      baselineDays: number({
        description: "Number of preceding days for rolling baseline (1-12). Default 7.",
      }).default(7),
      onlyWithIssues: boolean({
        description: "When true, only return sources with errors > 0 or warnings > 0. Default false.",
      }).default(false),
      maxSources: number({ description: "Maximum number of sources to return. Default 100." }).default(100),
    }),
    output: object({
      start: string(),
      end: string(),
      rangeSeconds: number(),
      baselineDays: number(),
      totals: object({
        total: number(),
        errors: number(),
        warnings: number(),
        baselineAvgErrors: number(),
        baselineAvgWarnings: number(),
      }),
      hosts: array(HostSummarySchema),
      silentHostsFromBaseline: array(string()),
      sources: array(SourceSummarySchema),
      totalSourcesMatched: number(),
    }),
  },
  async ({ fetch, signal }, input) => {
    const win = resolveWindow(input);
    const selector = buildStreamSelector({ host: input.host, job: input.job });
    const rangeExpr = `${win.rangeSeconds}s`;
    const baselineDays = Math.max(1, Math.min(12, Math.trunc(input.baselineDays)));

    const totalQ = `sum by (host, job, unit, container) (count_over_time(${selector}[${rangeExpr}]))`;
    const errQ = `sum by (host, job, unit, container) (count_over_time(${selector} | detected_level=~"${ERROR_LEVEL_RE}" [${rangeExpr}]))`;
    const warnQ = `sum by (host, job, unit, container) (count_over_time(${selector} | detected_level=~"${WARN_LEVEL_RE}" [${rangeExpr}]))`;

    // Baseline queries evaluate 24h buckets stepped daily across [start - baselineDays*24h, start].
    const baseEndMs = win.startMs;
    const baseStartMs = Math.max(win.endMs - MAX_RANGE_SECONDS * 1000 + 86400 * 1000, baseEndMs - baselineDays * 86400 * 1000);
    const baseDailyTotalQ = `sum by (host) (count_over_time(${selector}[24h]))`;
    const baseDailyErrQ = `sum by (host, job, unit, container) (count_over_time(${selector} | detected_level=~"${ERROR_LEVEL_RE}" [24h]))`;
    const baseDailyWarnQ = `sum by (host, job, unit, container) (count_over_time(${selector} | detected_level=~"${WARN_LEVEL_RE}" [24h]))`;

    const [totalSamples, errSamples, warnSamples, baseHostSeries, baseErrSeries, baseWarnSeries] = await Promise.all([
      runInstantVector(fetch, signal, totalQ, win.endMs),
      runInstantVector(fetch, signal, errQ, win.endMs),
      runInstantVector(fetch, signal, warnQ, win.endMs),
      input.compareBaseline ? runDailyMatrix(fetch, signal, baseDailyTotalQ, baseStartMs, baseEndMs) : Promise.resolve([]),
      input.compareBaseline ? runDailyMatrix(fetch, signal, baseDailyErrQ, baseStartMs, baseEndMs) : Promise.resolve([]),
      input.compareBaseline ? runDailyMatrix(fetch, signal, baseDailyWarnQ, baseStartMs, baseEndMs) : Promise.resolve([]),
    ]);

    type Entry = {
      host: string;
      job: string;
      source: string;
      total: number;
      errors: number;
      warnings: number;
      baselineErrSum: number;
      baselineErrMax: number;
      baselineErrDays: number;
      baselineWarnSum: number;
      baselineWarnMax: number;
      baselineWarnDays: number;
    };

    const bySource = new Map<string, Entry>();
    const touch = (metric: Record<string, string>): Entry => {
      const host = metric.host || "unknown";
      const job = metric.job || "unknown";
      const source = sourceName(metric);
      const key = `${host}\0${job}\0${source}`;
      let entry = bySource.get(key);
      if (!entry) {
        entry = {
          host,
          job,
          source,
          total: 0,
          errors: 0,
          warnings: 0,
          baselineErrSum: 0,
          baselineErrMax: 0,
          baselineErrDays: 0,
          baselineWarnSum: 0,
          baselineWarnMax: 0,
          baselineWarnDays: 0,
        };
        bySource.set(key, entry);
      }
      return entry;
    };

    for (const s of totalSamples) touch(s.metric).total += s.value;
    for (const s of errSamples) touch(s.metric).errors += s.value;
    for (const s of warnSamples) touch(s.metric).warnings += s.value;

    for (const series of baseErrSeries) {
      const e = touch(series.metric);
      for (const v of series.values) {
        if (v > 0) {
          e.baselineErrSum += v;
          if (v > e.baselineErrMax) e.baselineErrMax = v;
          e.baselineErrDays += 1;
        }
      }
    }
    for (const series of baseWarnSeries) {
      const e = touch(series.metric);
      for (const v of series.values) {
        if (v > 0) {
          e.baselineWarnSum += v;
          if (v > e.baselineWarnMax) e.baselineWarnMax = v;
          e.baselineWarnDays += 1;
        }
      }
    }

    const hostBaselineDays = new Map<string, number>();
    for (const series of baseHostSeries) {
      const host = series.metric.host || "unknown";
      const activeDays = series.values.filter((v) => v > 0).length;
      hostBaselineDays.set(host, Math.max(hostBaselineDays.get(host) ?? 0, activeDays));
    }

    const scale = win.rangeSeconds / 86400;
    const byHost = new Map<
      string,
      { host: string; total: number; errors: number; warnings: number; baselineAvgErrors: number; baselineAvgWarnings: number; baselineDaysActive: number }
    >();
    const totals = { total: 0, errors: 0, warnings: 0, baselineAvgErrors: 0, baselineAvgWarnings: 0 };

    const sourcesAll = [...bySource.values()].map((e) => {
      const avgErr = (e.baselineErrSum / baselineDays) * scale;
      const avgWarn = (e.baselineWarnSum / baselineDays) * scale;
      const errDelta = e.errors - avgErr;
      const warnDelta = e.warnings - avgWarn;

      let status = "quiet";
      if (e.errors > 0) {
        if (e.baselineErrDays === 0) status = "new_error_source";
        else if (e.errors >= 5 && e.errors > Math.max(avgErr * 3, e.baselineErrMax * 1.5)) status = "error_spike";
        else if (e.baselineErrDays >= 2) status = "recurring";
        else status = "infrequent";
      } else if (e.warnings > 0) {
        if (e.baselineWarnDays === 0) status = "new_warning_source";
        else if (e.warnings >= 10 && e.warnings > Math.max(avgWarn * 3, e.baselineWarnMax * 1.5)) status = "warning_spike";
        else if (e.baselineWarnDays >= 2) status = "recurring";
        else status = "infrequent";
      }

      totals.total += e.total;
      totals.errors += e.errors;
      totals.warnings += e.warnings;
      totals.baselineAvgErrors += avgErr;
      totals.baselineAvgWarnings += avgWarn;

      let h = byHost.get(e.host);
      if (!h) {
        h = {
          host: e.host,
          total: 0,
          errors: 0,
          warnings: 0,
          baselineAvgErrors: 0,
          baselineAvgWarnings: 0,
          baselineDaysActive: hostBaselineDays.get(e.host) ?? 0,
        };
        byHost.set(e.host, h);
      }
      h.total += e.total;
      h.errors += e.errors;
      h.warnings += e.warnings;
      h.baselineAvgErrors += avgErr;
      h.baselineAvgWarnings += avgWarn;

      return {
        host: e.host,
        job: e.job,
        source: e.source,
        total: e.total,
        errors: e.errors,
        warnings: e.warnings,
        baselineAvgErrors: round1(avgErr),
        baselineMaxErrors: e.baselineErrMax,
        baselineErrorDays: e.baselineErrDays,
        baselineAvgWarnings: round1(avgWarn),
        baselineMaxWarnings: e.baselineWarnMax,
        baselineWarningDays: e.baselineWarnDays,
        errorDelta: round1(errDelta),
        warningDelta: round1(warnDelta),
        status,
      };
    });

    const activeHostsNow = new Set([...byHost.values()].filter((h) => h.total > 0).map((h) => h.host));
    const silentHostsFromBaseline = [...hostBaselineDays.entries()]
      .filter(([host, days]) => days >= 2 && !activeHostsNow.has(host))
      .map(([host]) => host)
      .sort();

    const hosts = [...byHost.values()]
      .filter((h) => h.total > 0)
      .map((h) => ({
        ...h,
        baselineAvgErrors: round1(h.baselineAvgErrors),
        baselineAvgWarnings: round1(h.baselineAvgWarnings),
      }))
      .sort((a, b) => b.errors - a.errors || b.warnings - a.warnings || a.host.localeCompare(b.host));

    let sources = input.onlyWithIssues ? sourcesAll.filter((e) => e.errors > 0 || e.warnings > 0) : sourcesAll;
    const rankStatus = (st: string): number =>
      st === "new_error_source"
        ? 5
        : st === "error_spike"
          ? 4
          : st === "new_warning_source"
            ? 3
            : st === "warning_spike"
              ? 2
              : st === "infrequent"
                ? 1
                : 0;

    sources.sort(
      (a, b) =>
        rankStatus(b.status) - rankStatus(a.status) ||
        b.errors - a.errors ||
        b.errorDelta - a.errorDelta ||
        b.warnings - a.warnings ||
        b.total - a.total,
    );

    const limit = Math.max(1, Math.min(500, Math.trunc(input.maxSources)));
    return {
      start: win.startIso,
      end: win.endIso,
      rangeSeconds: win.rangeSeconds,
      baselineDays: input.compareBaseline ? baselineDays : 0,
      totals: {
        total: totals.total,
        errors: totals.errors,
        warnings: totals.warnings,
        baselineAvgErrors: round1(totals.baselineAvgErrors),
        baselineAvgWarnings: round1(totals.baselineAvgWarnings),
      },
      hosts,
      silentHostsFromBaseline,
      sources: sources.slice(0, limit),
      totalSourcesMatched: sources.length,
    };
  },
);

const PatternAnomalySchema = object({
  signatureId: string(),
  host: string(),
  job: string(),
  source: string(),
  level: string(),
  novelty: string(),
  count: number(),
  expectedCount: number(),
  baselineDaysSeen: number(),
  baselineSampleCount: number(),
  firstSeen: string(),
  lastSeen: string(),
  pattern: string(),
  sample: string(),
});

const detectAnomalies = query(
  {
    description:
      "Compare normalized error/warning log patterns from the target window against the preceding multi-day Loki baseline (default 7 days), per active source so chatty containers never hide new errors elsewhere. Classifies every pattern as new, spike, infrequent, or recurring with a stable signatureId.",
    input: object({
      since: string({ description: 'Target window duration such as "24h". Default "24h".' }).default("24h"),
      start: string({ description: "Optional ISO-8601 start timestamp (overrides since)." }).optional(),
      end: string({ description: "Optional ISO-8601 end timestamp (defaults to now)." }).optional(),
      host: string({ description: "Optional host filter." }).optional(),
      job: string({ description: 'Optional job filter ("systemd-journal" or "docker").' }).optional(),
      severity: string({
        description: 'Severity scope: "error", "warning", or "error_or_warning" (default).',
      }).default("error_or_warning"),
      baselineDays: number({ description: "Days of preceding Loki history to build baseline from (1-12). Default 7." }).default(7),
      maxSourcesToScan: number({ description: "Max active error/warning sources to scan per-source (1-80). Default 40." }).default(40),
      perSourceLimit: number({ description: "Max raw lines fetched per source in the current window (20-500). Default 200." }).default(200),
    }),
    output: object({
      start: string(),
      end: string(),
      baselineDays: number(),
      sourcesScanned: number(),
      activeHosts: array(string()),
      silentHostsFromBaseline: array(string()),
      newPatterns: array(PatternAnomalySchema),
      spikingPatterns: array(PatternAnomalySchema),
      infrequentPatterns: array(PatternAnomalySchema),
      recurringPatterns: array(PatternAnomalySchema),
    }),
  },
  async ({ fetch, signal }, input) => {
    const win = resolveWindow(input);
    const baselineDays = Math.max(1, Math.min(12, Math.trunc(input.baselineDays)));
    const maxSources = Math.max(1, Math.min(80, Math.trunc(input.maxSourcesToScan)));
    const perSourceLimit = Math.max(20, Math.min(500, Math.trunc(input.perSourceLimit)));
    const sevFilter = severityFilterExpr(input.severity);
    const selector = buildStreamSelector({ host: input.host, job: input.job });
    const rangeExpr = `${win.rangeSeconds}s`;

    const baseEndMs = win.startMs;
    const baseStartMs = Math.max(win.endMs - MAX_RANGE_SECONDS * 1000 + 86400 * 1000, baseEndMs - baselineDays * 86400 * 1000);

    // 1. Discover all hosts and every source that emitted errors/warnings in the current window, plus 7-day baseline stats.
    const curHostQ = `sum by (host) (count_over_time(${selector}[${rangeExpr}]))`;
    const curIssueQ = `sum by (host, job, unit, container) (count_over_time(${selector}${sevFilter}[${rangeExpr}]))`;
    const baseHostQ = `sum by (host) (count_over_time(${selector}[24h]))`;
    const baseIssueDailyQ = `sum by (host, job, unit, container) (count_over_time(${selector}${sevFilter}[24h]))`;

    const [curHosts, curIssueSources, baseHostSeries, baseIssueSeries] = await Promise.all([
      runInstantVector(fetch, signal, curHostQ, win.endMs),
      runInstantVector(fetch, signal, curIssueQ, win.endMs),
      runDailyMatrix(fetch, signal, baseHostQ, baseStartMs, baseEndMs),
      runDailyMatrix(fetch, signal, baseIssueDailyQ, baseStartMs, baseEndMs),
    ]);

    const activeHosts = curHosts
      .filter((h) => h.value > 0 && h.metric.host)
      .map((h) => h.metric.host)
      .sort();
    const activeHostSet = new Set(activeHosts);

    const silentHostsFromBaseline = baseHostSeries
      .filter((s) => s.metric.host && s.values.filter((v) => v > 0).length >= 2 && !activeHostSet.has(s.metric.host))
      .map((s) => s.metric.host)
      .sort();

    // Baseline daily metrics per source
    const sourceBaseStats = new Map<string, { dailyAvg: number; dailyMax: number; activeDays: number }>();
    for (const series of baseIssueSeries) {
      const host = series.metric.host || "unknown";
      const job = series.metric.job || "unknown";
      const src = sourceName(series.metric);
      const key = `${host}\0${job}\0${src}`;
      let sum = 0;
      let max = 0;
      let days = 0;
      for (const v of series.values) {
        if (v > 0) {
          sum += v;
          if (v > max) max = v;
          days += 1;
        }
      }
      sourceBaseStats.set(key, { dailyAvg: sum / baselineDays, dailyMax: max, activeDays: days });
    }

    // Deduplicate target sources and prioritize smaller/new sources alongside noisy ones (take all up to maxSources).
    type SourceTarget = {
      host: string;
      job: string;
      unit?: string;
      container?: string;
      source: string;
      currentCount: number;
      baseKey: string;
    };
    const targetsMap = new Map<string, SourceTarget>();
    for (const s of curIssueSources) {
      if (s.value <= 0) continue;
      const host = s.metric.host || "unknown";
      const job = s.metric.job || "unknown";
      const src = sourceName(s.metric);
      const key = `${host}\0${job}\0${src}`;
      const existing = targetsMap.get(key);
      if (existing) {
        existing.currentCount += s.value;
      } else {
        targetsMap.set(key, {
          host,
          job,
          unit: s.metric.unit,
          container: s.metric.container,
          source: src,
          currentCount: s.value,
          baseKey: key,
        });
      }
    }

    const targets = [...targetsMap.values()]
      .sort((a, b) => {
        const aNew = (sourceBaseStats.get(a.baseKey)?.activeDays ?? 0) === 0 ? 1 : 0;
        const bNew = (sourceBaseStats.get(b.baseKey)?.activeDays ?? 0) === 0 ? 1 : 0;
        return bNew - aNew || b.currentCount - a.currentCount;
      })
      .slice(0, maxSources);

    // 2. Scan each active source with bounded concurrency (max 3 concurrent Loki queries)
    // so single-binary Loki is not overwhelmed by parallel shard fan-out.
    const midBaseMs = Math.round((baseStartMs + baseEndMs) / 2);
    const scale = win.rangeSeconds / 86400;

    type PatternResult = {
      signatureId: string;
      host: string;
      job: string;
      source: string;
      level: string;
      novelty: string;
      count: number;
      expectedCount: number;
      baselineDaysSeen: number;
      baselineSampleCount: number;
      firstSeen: string;
      lastSeen: string;
      pattern: string;
      sample: string;
    };

    const perSourcePatterns = await mapWithConcurrency(targets, 3, async (t): Promise<PatternResult[]> => {
      const srcSelector = buildStreamSelector({
        host: t.host,
        job: t.job,
        unit: t.unit,
        container: t.container,
      });
      const logql = `${srcSelector}${sevFilter}`;
      const srcStats = sourceBaseStats.get(t.baseKey) ?? { dailyAvg: 0, dailyMax: 0, activeDays: 0 };

      const curEntries = await fetchLogEntries(fetch, signal, logql, win.startMs, win.endMs, perSourceLimit, "backward");
      const baseSliceA =
        srcStats.activeDays > 0
          ? await fetchLogEntries(fetch, signal, logql, midBaseMs, baseEndMs, 200, "backward")
          : [];
      const baseSliceB =
        srcStats.activeDays > 0 && midBaseMs > baseStartMs
          ? await fetchLogEntries(fetch, signal, logql, baseStartMs, midBaseMs, 200, "backward")
          : [];

      const baseEntries = [...baseSliceA, ...baseSliceB];
      const baseTruncated = baseSliceA.length >= 200 || baseSliceB.length >= 200;
      const curTruncated = curEntries.length >= perSourceLimit;

      const baseBySig = new Map<string, { count: number; days: Set<string>; perDay: Map<string, number> }>();
      for (const e of baseEntries) {
        if (isTracebackNoiseLine(e.line)) continue;
        const pat = normalizeLineForGrouping(e.line);
        let rec = baseBySig.get(pat);
        if (!rec) {
          rec = { count: 0, days: new Set(), perDay: new Map() };
          baseBySig.set(pat, rec);
        }
        rec.count += 1;
        rec.days.add(e.dateUtc);
        rec.perDay.set(e.dateUtc, (rec.perDay.get(e.dateUtc) ?? 0) + 1);
      }

      const curBySig = new Map<
        string,
        { level: string; count: number; firstSeen: string; lastSeen: string; sample: string }
      >();
      for (const e of curEntries) {
        if (isTracebackNoiseLine(e.line)) continue;
        const pat = normalizeLineForGrouping(e.line);
        const existing = curBySig.get(pat);
        if (!existing) {
          curBySig.set(pat, {
            level: e.level,
            count: 1,
            firstSeen: e.timestamp,
            lastSeen: e.timestamp,
            sample: e.line,
          });
        } else {
          existing.count += 1;
          if (e.timestamp < existing.firstSeen) existing.firstSeen = e.timestamp;
          if (e.timestamp > existing.lastSeen) existing.lastSeen = e.timestamp;
        }
      }

      const out: PatternResult[] = [];
      for (const [pat, cur] of curBySig.entries()) {
        const base = baseBySig.get(pat);
        const baseSampleCount = base?.count ?? 0;
        const baseDaysSeen = base?.days.size ?? 0;

        // If current entries were truncated on a very chatty source, scale pattern count proportionally to actual source total.
        const estCurCount =
          curTruncated && curEntries.length > 0
            ? Math.max(cur.count, Math.round((cur.count / curEntries.length) * t.currentCount))
            : cur.count;

        let expectedCount = 0;
        let maxPerDay = 0;
        if (base && baseEntries.length > 0) {
          if (baseTruncated) {
            expectedCount = (baseSampleCount / baseEntries.length) * srcStats.dailyAvg * scale;
            maxPerDay = (baseSampleCount / baseEntries.length) * srcStats.dailyMax * scale;
          } else {
            expectedCount = (baseSampleCount / baselineDays) * scale;
            maxPerDay = Math.max(...base.perDay.values());
          }
        }

        // Effective baseline days: if a noisy source truncated its sample, a dominant recurring pattern
        // present in the sample on a multi-day active source counts as recurring.
        const effectiveBaseDays =
          baseTruncated && baseSampleCount >= 5 && srcStats.activeDays >= 2
            ? Math.max(baseDaysSeen, srcStats.activeDays)
            : baseDaysSeen;

        let novelty: string;
        if (baseSampleCount === 0) {
          novelty = "new";
        } else if (estCurCount >= 5 && estCurCount > Math.max(expectedCount * 3, maxPerDay * 1.5, 4)) {
          novelty = "spike";
        } else if (effectiveBaseDays >= 2) {
          novelty = "recurring";
        } else {
          novelty = "infrequent";
        }

        const signatureId = await sha256Hex12(`${t.host}|${t.job}|${t.source}|${pat}`);
        out.push({
          signatureId,
          host: t.host,
          job: t.job,
          source: t.source,
          level: cur.level,
          novelty,
          count: estCurCount,
          expectedCount: round1(expectedCount),
          baselineDaysSeen: effectiveBaseDays,
          baselineSampleCount: baseSampleCount,
          firstSeen: cur.firstSeen,
          lastSeen: cur.lastSeen,
          pattern: pat,
          sample: cur.sample,
        });
      }
      return out;
    });

    const all = perSourcePatterns.flat();
    const isErr = (lvl: string) => /emerg|alert|crit|err|fatal|panic/i.test(lvl);
    const sortByImpact = (a: PatternResult, b: PatternResult) =>
      Number(isErr(b.level)) - Number(isErr(a.level)) || b.count - a.count || b.lastSeen.localeCompare(a.lastSeen);

    const newPatterns = all.filter((p) => p.novelty === "new").sort(sortByImpact).slice(0, 60);
    const spikingPatterns = all.filter((p) => p.novelty === "spike").sort(sortByImpact).slice(0, 40);
    const infrequentPatterns = all.filter((p) => p.novelty === "infrequent").sort(sortByImpact).slice(0, 40);
    const recurringPatterns = all.filter((p) => p.novelty === "recurring").sort(sortByImpact).slice(0, 60);

    return {
      start: win.startIso,
      end: win.endIso,
      baselineDays,
      sourcesScanned: targets.length,
      activeHosts,
      silentHostsFromBaseline,
      newPatterns,
      spikingPatterns,
      infrequentPatterns,
      recurringPatterns,
    };
  },
);

const queryLogs = query(
  {
    description:
      "Query homelab logs from Loki with structured filters (host, job, unit, container, severity, search/exclude regex). By default deduplicates repeated normalized messages into grouped patterns with stable signatureIds, counts, and timestamps.",
    input: object({
      host: string({ description: 'Exact host label, e.g. "infra-node", "services-node", "agent-node".' }).optional(),
      job: string({ description: 'Exact job label: "systemd-journal" or "docker".' }).optional(),
      unit: string({ description: 'Exact systemd unit label, e.g. "comin.service".' }).optional(),
      container: string({ description: 'Exact Docker container label, e.g. "synapse", "paperless-ngx".' }).optional(),
      severity: string({
        description: 'Severity filter: "error", "warning", "error_or_warning" (default), or "all".',
      }).default("error_or_warning"),
      search: string({ description: "Optional case-insensitive regex to match log lines." }).optional(),
      exclude: string({ description: "Optional case-insensitive regex to exclude log lines." }).optional(),
      since: string({ description: 'Lookback duration such as "24h" or "6h". Default "24h".' }).default("24h"),
      start: string({ description: "Optional ISO-8601 start timestamp (overrides since)." }).optional(),
      end: string({ description: "Optional ISO-8601 end timestamp (defaults to now)." }).optional(),
      limit: number({ description: `Max raw log entries fetched from Loki (1-${MAX_LIMIT}). Default ${DEFAULT_LIMIT}.` }).default(DEFAULT_LIMIT),
      direction: string({ description: '"backward" (newest first, default) or "forward" (oldest first).' }).default("backward"),
      deduplicate: boolean({
        description: "When true (default), collapse similar messages into grouped patterns with signatureId, count, firstSeen, lastSeen, and sample.",
      }).default(true),
      maxGroups: number({ description: "Max deduplicated groups returned when deduplicate=true. Default 60." }).default(60),
    }),
    output: object({
      start: string(),
      end: string(),
      logql: string(),
      entriesFetched: number(),
      truncated: boolean(),
      groups: array(
        object({
          signatureId: string(),
          host: string(),
          job: string(),
          source: string(),
          level: string(),
          count: number(),
          firstSeen: string(),
          lastSeen: string(),
          pattern: string(),
          sample: string(),
        }),
      ),
      entries: array(
        object({
          timestamp: string(),
          host: string(),
          job: string(),
          source: string(),
          level: string(),
          line: string(),
        }),
      ),
    }),
  },
  async ({ fetch, signal }, input) => {
    const win = resolveWindow(input);
    const direction = input.direction === "forward" ? "forward" : "backward";
    const limit = Math.max(1, Math.min(MAX_LIMIT, Math.trunc(input.limit)));

    let logql = buildStreamSelector({
      job: input.job,
      host: input.host,
      unit: input.unit,
      container: input.container,
    });

    if (input.search && input.search.trim()) {
      logql += ` |~ "(?i)${escapeLogqlString(input.search.trim())}"`;
    }
    if (input.exclude && input.exclude.trim()) {
      logql += ` !~ "(?i)${escapeLogqlString(input.exclude.trim())}"`;
    }
    logql += severityFilterExpr(input.severity);

    const flat = await fetchLogEntries(fetch, signal, logql, win.startMs, win.endMs, limit, direction);

    if (!input.deduplicate) {
      return {
        start: win.startIso,
        end: win.endIso,
        logql,
        entriesFetched: flat.length,
        truncated: flat.length >= limit,
        groups: [],
        entries: flat.map(({ timestamp, host, job, source, level, line }) => ({
          timestamp,
          host,
          job,
          source,
          level,
          line,
        })),
      };
    }

    type Group = {
      host: string;
      job: string;
      source: string;
      level: string;
      count: number;
      firstSeen: string;
      lastSeen: string;
      pattern: string;
      sample: string;
    };

    const groupMap = new Map<string, Group>();
    for (const entry of flat) {
      const pattern = normalizeLineForGrouping(entry.line);
      const key = `${entry.host}\0${entry.job}\0${entry.source}\0${entry.level}\0${pattern}`;
      const existing = groupMap.get(key);
      if (!existing) {
        groupMap.set(key, {
          host: entry.host,
          job: entry.job,
          source: entry.source,
          level: entry.level,
          count: 1,
          firstSeen: entry.timestamp,
          lastSeen: entry.timestamp,
          pattern,
          sample: entry.line,
        });
      } else {
        existing.count += 1;
        if (entry.timestamp < existing.firstSeen) existing.firstSeen = entry.timestamp;
        if (entry.timestamp > existing.lastSeen) existing.lastSeen = entry.timestamp;
      }
    }

    const maxGroups = Math.max(1, Math.min(200, Math.trunc(input.maxGroups)));
    const sorted = [...groupMap.values()]
      .sort((a, b) => b.count - a.count || b.lastSeen.localeCompare(a.lastSeen))
      .slice(0, maxGroups);

    const groups = await Promise.all(
      sorted.map(async (g) => ({
        signatureId: await sha256Hex12(`${g.host}|${g.job}|${g.source}|${g.pattern}`),
        ...g,
      })),
    );

    return {
      start: win.startIso,
      end: win.endIso,
      logql,
      entriesFetched: flat.length,
      truncated: flat.length >= limit,
      groups,
      entries: [],
    };
  },
);

const queryRaw = query(
  {
    description:
      "Execute a read-only raw LogQL instant or range query against Loki (/loki/api/v1/query or /loki/api/v1/query_range). Use for custom metric aggregations or deep-dive context lookups.",
    input: object({
      query: string({ description: 'LogQL expression, e.g. `{host="infra-node", container="caddy"} |= "error"`.' }),
      mode: string({ description: '"range" (default, /query_range) or "instant" (/query).' }).default("range"),
      since: string({ description: 'Lookback duration for range queries. Default "24h".' }).default("24h"),
      start: string({ description: "Optional ISO-8601 start timestamp (overrides since)." }).optional(),
      end: string({ description: "Optional ISO-8601 end timestamp (defaults to now; used as evaluation time for instant queries)." }).optional(),
      step: string({ description: 'Optional step duration for matrix range queries, e.g. "15m".' }).optional(),
      limit: number({ description: `Max entries to return (1-${MAX_LIMIT}). Default ${DEFAULT_LIMIT}.` }).default(DEFAULT_LIMIT),
      direction: string({ description: '"backward" (default) or "forward".' }).default("backward"),
    }),
    output: object({
      mode: string(),
      start: string(),
      end: string(),
      resultType: string(),
      result: array(record(json())),
    }),
  },
  async ({ fetch, signal }, input) => {
    const win = resolveWindow(input);
    const limit = Math.max(1, Math.min(MAX_LIMIT, Math.trunc(input.limit)));
    const direction = input.direction === "forward" ? "forward" : "backward";

    if (input.mode === "instant") {
      const payload = await lokiGetJson(fetch, signal, "/loki/api/v1/query", {
        query: input.query,
        time: msToNs(win.endMs),
        limit: String(limit),
        direction,
      });
      const data = (payload.data ?? {}) as Record<string, unknown>;
      return {
        mode: "instant",
        start: win.startIso,
        end: win.endIso,
        resultType: String(data.resultType ?? "unknown"),
        result: (Array.isArray(data.result) ? data.result : []) as Record<string, unknown>[],
      };
    }

    const params: Record<string, string> = {
      query: input.query,
      start: msToNs(win.startMs),
      end: msToNs(win.endMs),
      limit: String(limit),
      direction,
    };
    if (input.step && input.step.trim()) {
      params.step = input.step.trim();
    }

    const payload = await lokiGetJson(fetch, signal, "/loki/api/v1/query_range", params);
    const data = (payload.data ?? {}) as Record<string, unknown>;
    const rawResult = Array.isArray(data.result) ? data.result : [];

    const sanitized = rawResult.map((item) => {
      if (!item || typeof item !== "object") return {};
      const rec = item as Record<string, unknown>;
      if (Array.isArray(rec.values)) {
        return {
          ...rec,
          values: rec.values.map((pair) =>
            Array.isArray(pair) && pair.length >= 2 ? [nsToIso(String(pair[0])), truncateLine(String(pair[1]))] : pair,
          ),
        };
      }
      return rec;
    }) as Record<string, unknown>[];

    return {
      mode: "range",
      start: win.startIso,
      end: win.endIso,
      resultType: String(data.resultType ?? "unknown"),
      result: sanitized,
    };
  },
);

const instructions = `
Read-only access to the homelab Loki log store (\`http://10.1.23.184:3100\`, 14-day retention).

**Schema (Grafana Alloy on all NixOS nodes):**
- \`job="systemd-journal"\`: labels \`host\`, \`unit\`, \`level\` (journald priority) plus Loki's \`detected_level\`. Container stdout/stderr is dropped from journald to avoid duplicates.
- \`job="docker"\`: labels \`host\`, \`container\` plus Loki's \`detected_level\`.

**Recommended workflow for anomaly & daily reviews:**
1. Run \`detectAnomalies\` (default \`since: "24h"\`, \`baselineDays: 7\`) to scan every active error/warning source individually and separate \`newPatterns\` / \`spikingPatterns\` from \`recurringPatterns\`, each with a stable \`signatureId\`.
2. Run \`summary\` for full per-host volume and 7-day rolling averages/maxes.
3. Drill into specific findings with \`queryLogs\` (\`deduplicate: false\`, \`severity: "all"\`) or \`queryRaw\`.
`;

export default defineApp(
  {},
  {
    tools: router(
      { health, labels, labelValues, summary, detectAnomalies, queryLogs, queryRaw },
      {
        title: "Homelab Logs",
        description: "Read-only access to homelab Loki logs with multi-day baseline comparison and pattern novelty detection.",
        instructions,
      },
    ),
  },
);
