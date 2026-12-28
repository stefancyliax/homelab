import {
  array,
  boolean,
  defineApp,
  defineProvider,
  header,
  type Infer,
  json,
  mutation,
  type MutationContext,
  number,
  object,
  plain,
  ProviderError,
  query,
  type QueryContext,
  router,
  secrets,
  string,
  t,
} from "apps";
import { never } from "apps/operations/approval";

// Proxmox VE API on `vault` (proxied over valid HTTPS by Caddy on infra-node)
// and direct LAN health/metrics endpoints on `canary-node` (10.1.23.208).
// Reached over the LAN via Executor (EXECUTOR_APPS_ALLOW_PRIVATE_FETCH=true).
const PROXMOX_HOST = "vault.home.stefancyliax.de";
const PROXMOX_BASE_URL = `https://${PROXMOX_HOST}/api2/json`;
const PROXMOX_NODE = "vault";
const CANARY_VMID = 104;
const CANARY_IP = "10.1.23.208";
const CANARY_COMIN_URL = `http://${CANARY_IP}:4243/metrics`;
const CANARY_CADVISOR_URL = `http://${CANARY_IP}:9280/metrics`;
const CANARY_HEALTH_URL = `http://${CANARY_IP}:18081/health`;

const SNAPSHOT_NAME_RE = /^[A-Za-z][A-Za-z0-9_-]{0,39}$/;
const HEX64_RE = /^[0-9a-f]{64}$/i;

const proxmox = defineProvider({
  name: "Proxmox Vault Canary",
  hosts: [PROXMOX_HOST],
  auth: {
    apiToken: secrets({
      label: "Proxmox API token",
      guide: `
        Create a dedicated Proxmox VE API token on \`vault\` with **Privilege Separation** enabled
        and restrict its ACL strictly to \`/vms/104\` with \`VM.Audit\`, \`VM.PowerMgmt\`,
        \`VM.Snapshot\`, and \`VM.Snapshot.Rollback\`. Proxmox shows the secret only once.
      `,
      fields: object({
        tokenId: plain(
          string({
            title: "Token ID",
            description: "Full token identifier such as `canary@pve!executor`.",
            minLength: 1,
          }),
        ),
        tokenSecret: string({
          title: "Token Secret",
          description: "UUID secret generated on [vault Proxmox VE](https://vault.home.stefancyliax.de).",
          minLength: 1,
        }),
      }),
      request: ({ tokenId, tokenSecret }) =>
        header("authorization", t`PVEAPIToken=${tokenId}=${tokenSecret}`),
    }),
  },
  async health({ account, fetch, signal }) {
    const response = await fetch(
      `${PROXMOX_BASE_URL}/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/status/current`,
      {
        method: "GET",
        signal,
        redirect: "manual",
        headers: { ...account.headers(), accept: "application/json" },
      },
    );
    if (response.status === 401) throw new ProviderError({ reason: "unauthorized", status: 401 });
    if (response.status === 403) {
      throw new Error(
        "Proxmox refused access to VM 104 on vault. Grant VM.Audit, VM.PowerMgmt, VM.Snapshot, and VM.Snapshot.Rollback on /vms/104.",
      );
    }
    const text = await response.text();
    if (response.status === 502 || response.status === 503 || response.status === 504) {
      throw new ProviderError({ reason: "unavailable", status: response.status });
    }
    if (!response.ok) {
      const detail = formatProxmoxErrorDetail(response.statusText, text);
      throw new Error(`Proxmox status check failed (HTTP ${response.status}): ${detail}`);
    }
    return { accountInfo: { username: account.fields.tokenId } };
  },
});

const requirements = { app: { accounts: { proxmox } } };
type QCtx = QueryContext<typeof requirements>;
type MCtx = MutationContext<typeof requirements>;
type AnyCtx = QCtx | MCtx;

// --- Helpers ---

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.reject(new Error("Aborted"));
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      reject(new Error("Aborted"));
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, Math.trunc(value)));
}

function validateSnapshotName(name: string): string {
  const trimmed = name.trim();
  if (!SNAPSHOT_NAME_RE.test(trimmed)) {
    throw new Error(
      `Invalid snapshot name ${JSON.stringify(name)}. Start with a letter and use 1-40 letters, digits, hyphens, or underscores.`,
    );
  }
  return trimmed;
}

async function fetchWithTimeout(
  ctx: AnyCtx,
  url: string,
  init: RequestInit,
  timeoutMs: number,
): Promise<Response> {
  const controller = new AbortController();
  const onParentAbort = () => controller.abort();
  ctx.signal.addEventListener("abort", onParentAbort, { once: true });
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await ctx.fetch(url, { ...init, signal: controller.signal, redirect: "manual" });
  } finally {
    clearTimeout(timer);
    ctx.signal.removeEventListener("abort", onParentAbort);
  }
}

function formatProxmoxErrorDetail(statusText: string, bodyText: string): string {
  const parts: string[] = [];
  const trimmedStatus = statusText.trim();
  if (trimmedStatus) parts.push(trimmedStatus);

  const trimmedBody = bodyText.trim();
  if (trimmedBody) {
    let extracted = "";
    try {
      const parsed = JSON.parse(trimmedBody) as Record<string, unknown>;
      const msg = typeof parsed.message === "string" ? parsed.message.trim() : "";
      const errs =
        parsed.errors && typeof parsed.errors === "object"
          ? JSON.stringify(parsed.errors)
          : "";
      extracted = [msg, errs].filter(Boolean).join(" — ");
    } catch {
      extracted = trimmedBody.slice(0, 400);
    }
    if (extracted && !parts.includes(extracted)) {
      parts.push(extracted.slice(0, 400));
    } else if (parts.length === 0) {
      parts.push(trimmedBody.slice(0, 400));
    }
  }
  return parts.join(": ") || "unknown error";
}

async function pveRequest(
  ctx: AnyCtx,
  method: "GET" | "POST" | "DELETE",
  path: string,
  form?: Record<string, string | number>,
): Promise<unknown> {
  const headers: Record<string, string> = {
    ...ctx.app.accounts.proxmox.headers(),
    accept: "application/json",
  };
  let body: string | undefined;
  if (form && Object.keys(form).length > 0) {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(form)) {
      params.set(k, String(v));
    }
    body = params.toString();
    headers["content-type"] = "application/x-www-form-urlencoded";
  }

  const response = await fetchWithTimeout(
    ctx,
    `${PROXMOX_BASE_URL}${path}`,
    { method, headers, body },
    20_000,
  );
  if (response.status === 401) throw new ProviderError({ reason: "unauthorized", status: 401 });
  if (response.status === 403) {
    throw new Error(`Proxmox denied ${method} ${path} (HTTP 403). Check /vms/${CANARY_VMID} token ACLs.`);
  }
  const text = await response.text();
  if (response.status === 502 || response.status === 503 || response.status === 504) {
    throw new ProviderError({ reason: "unavailable", status: response.status });
  }
  if (!response.ok) {
    const detail = formatProxmoxErrorDetail(response.statusText, text);
    throw new Error(`Proxmox ${method} ${path} failed (HTTP ${response.status}): ${detail}`);
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error(`Proxmox ${method} ${path} returned non-JSON: ${text.slice(0, 200)}`);
  }
  return (parsed as { data?: unknown }).data;
}

type VmStatusData = {
  vmid: number;
  node: string;
  ip: string;
  status: string;
  qmpstatus: string;
  lock: string;
  uptimeSeconds: number;
  cpu: number;
  memBytes: number;
  maxMemBytes: number;
  agentEnabled: boolean;
};

async function readVmStatus(ctx: AnyCtx): Promise<VmStatusData> {
  const raw = (await pveRequest(
    ctx,
    "GET",
    `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/status/current`,
  )) as Record<string, unknown>;
  return {
    vmid: CANARY_VMID,
    node: PROXMOX_NODE,
    ip: CANARY_IP,
    status: String(raw.status ?? "unknown"),
    qmpstatus: String(raw.qmpstatus ?? ""),
    lock: String(raw.lock ?? ""),
    uptimeSeconds: Number(raw.uptime ?? 0),
    cpu: Number(raw.cpu ?? 0),
    memBytes: Number(raw.mem ?? 0),
    maxMemBytes: Number(raw.maxmem ?? 0),
    agentEnabled: Boolean(raw.agent),
  };
}

async function waitUpid(
  ctx: AnyCtx,
  upid: string,
  timeoutSeconds: number,
): Promise<{ finished: boolean; exitStatus: string; taskCheckAllowed: boolean }> {
  const deadline = Date.now() + timeoutSeconds * 1000;
  const encoded = encodeURIComponent(upid);
  while (Date.now() < deadline) {
    try {
      const data = (await pveRequest(
        ctx,
        "GET",
        `/nodes/${PROXMOX_NODE}/tasks/${encoded}/status`,
      )) as Record<string, unknown>;
      if (String(data.status ?? "") === "stopped") {
        const exitStatus = String(data.exitstatus ?? "OK");
        return { finished: true, exitStatus, taskCheckAllowed: true };
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      if (msg.includes("HTTP 403")) {
        return { finished: false, exitStatus: "forbidden", taskCheckAllowed: false };
      }
      throw err;
    }
    await sleep(2000, ctx.signal);
  }
  return { finished: false, exitStatus: "timeout", taskCheckAllowed: true };
}

type CominParsed = {
  reachable: boolean;
  commitId: string;
  deploymentStatus: string;
  needToReboot: boolean;
  isSuspended: boolean;
  lastFetchFailed: number;
  lastEvalFailed: number;
  lastBuildFailed: number;
  lastDeploymentFailed: number;
  fetchSucceeded: number;
  fetchFailed: number;
  error: string;
};

function parsePrometheusLabels(raw: string): Record<string, string> {
  const labels: Record<string, string> = {};
  const re = /([a-zA-Z_][a-zA-Z0-9_]*)="((?:\\.|[^"\\])*)"/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(raw)) !== null) {
    labels[match[1]] = match[2].replace(/\\"/g, '"').replace(/\\\\/g, "\\");
  }
  return labels;
}

async function readCominMetrics(ctx: AnyCtx): Promise<CominParsed> {
  const result: CominParsed = {
    reachable: false,
    commitId: "",
    deploymentStatus: "",
    needToReboot: false,
    isSuspended: false,
    lastFetchFailed: 0,
    lastEvalFailed: 0,
    lastBuildFailed: 0,
    lastDeploymentFailed: 0,
    fetchSucceeded: 0,
    fetchFailed: 0,
    error: "",
  };
  try {
    const resp = await fetchWithTimeout(ctx, CANARY_COMIN_URL, { method: "GET" }, 8_000);
    const text = await resp.text();
    if (!resp.ok) {
      result.error = `HTTP ${resp.status}: ${text.slice(0, 200)}`;
      return result;
    }
    result.reachable = true;
    for (const rawLine of text.split("\n")) {
      const line = rawLine.trim();
      if (!line || line.startsWith("#")) continue;
      const m = line.match(/^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)/);
      if (!m) continue;
      const metric = m[1];
      const labels = m[2] ? parsePrometheusLabels(m[2]) : {};
      const val = Number(m[3]);
      if (!Number.isFinite(val)) continue;

      if (metric === "comin_deployment_info" && val >= 1) {
        result.commitId = labels.commit_id ?? result.commitId;
        result.deploymentStatus = labels.status ?? result.deploymentStatus;
      } else if (metric === "comin_need_to_reboot") {
        result.needToReboot = val >= 1;
      } else if (metric === "comin_is_suspended") {
        result.isSuspended = val >= 1;
      } else if (metric === "comin_last_fetch_failed") {
        result.lastFetchFailed = Math.max(result.lastFetchFailed, Math.trunc(val));
      } else if (metric === "comin_last_eval_failed") {
        result.lastEvalFailed = Math.trunc(val);
      } else if (metric === "comin_last_build_failed") {
        result.lastBuildFailed = Math.trunc(val);
      } else if (metric === "comin_last_deployment_failed") {
        result.lastDeploymentFailed = Math.trunc(val);
      } else if (metric === "comin_fetch_count") {
        if (labels.status === "succeeded") result.fetchSucceeded += Math.trunc(val);
        if (labels.status === "failed") result.fetchFailed += Math.trunc(val);
      }
    }
    return result;
  } catch (err) {
    result.error = err instanceof Error ? err.message : String(err);
    return result;
  }
}

type CadvisorParsed = {
  reachable: boolean;
  containers: string[];
  hexNamedContainers: string[];
  expectedPresent: boolean;
  error: string;
};

async function readCadvisor(ctx: AnyCtx, expectedContainer: string): Promise<CadvisorParsed> {
  const result: CadvisorParsed = {
    reachable: false,
    containers: [],
    hexNamedContainers: [],
    expectedPresent: false,
    error: "",
  };
  try {
    const resp = await fetchWithTimeout(ctx, CANARY_CADVISOR_URL, { method: "GET" }, 10_000);
    const text = await resp.text();
    if (!resp.ok) {
      result.error = `HTTP ${resp.status}: ${text.slice(0, 200)}`;
      return result;
    }
    result.reachable = true;
    const seen = new Set<string>();
    for (const rawLine of text.split("\n")) {
      if (!rawLine.startsWith("container_last_seen{")) continue;
      const start = rawLine.indexOf("{");
      const end = rawLine.indexOf("}", start);
      if (start < 0 || end < 0) continue;
      const labels = parsePrometheusLabels(rawLine.slice(start + 1, end));
      const name = (labels.name ?? "").trim();
      if (name) seen.add(name);
    }
    const sorted = [...seen].sort();
    result.containers = sorted;
    result.hexNamedContainers = sorted.filter((n) => HEX64_RE.test(n));
    result.expectedPresent = sorted.includes(expectedContainer);
    return result;
  } catch (err) {
    result.error = err instanceof Error ? err.message : String(err);
    return result;
  }
}

const JsonSchema = json();
type JsonVal = Infer<typeof JsonSchema>;

type CanaryHealthPayload = {
  reachable: boolean;
  httpStatus: number;
  ok: boolean;
  bootId: string;
  kernel: string;
  uptimeSeconds: number;
  needToReboot: boolean;
  rebootDiffs: string[];
  failedChecks: string[];
  checks: JsonVal;
  error: string;
};

async function readCanaryHealthEndpoint(ctx: AnyCtx): Promise<CanaryHealthPayload> {
  try {
    const resp = await fetchWithTimeout(ctx, CANARY_HEALTH_URL, { method: "GET" }, 15_000);
    const text = await resp.text();
    let parsed: Record<string, unknown> = {};
    try {
      parsed = JSON.parse(text) as Record<string, unknown>;
    } catch {
      return {
        reachable: true,
        httpStatus: resp.status,
        ok: false,
        bootId: "",
        kernel: "",
        uptimeSeconds: 0,
        needToReboot: false,
        rebootDiffs: [],
        failedChecks: ["invalid_json"],
        checks: {},
        error: `Non-JSON response (HTTP ${resp.status}): ${text.slice(0, 200)}`,
      };
    }
    return {
      reachable: true,
      httpStatus: resp.status,
      ok: Boolean(parsed.ok) && resp.status === 200,
      bootId: String(parsed.bootId ?? ""),
      kernel: String(parsed.kernel ?? ""),
      uptimeSeconds: Number(parsed.uptimeSeconds ?? 0),
      needToReboot: Boolean(parsed.needToReboot),
      rebootDiffs: Array.isArray(parsed.rebootDiffs) ? parsed.rebootDiffs.map(String) : [],
      failedChecks: Array.isArray(parsed.failedChecks) ? parsed.failedChecks.map(String) : [],
      checks: (parsed.checks ?? {}) as JsonVal,
      error: "",
    };
  } catch (err) {
    return {
      reachable: false,
      httpStatus: 0,
      ok: false,
      bootId: "",
      kernel: "",
      uptimeSeconds: 0,
      needToReboot: false,
      rebootDiffs: [],
      failedChecks: ["unreachable"],
      checks: {},
      error: err instanceof Error ? err.message : String(err),
    };
  }
}

// --- Schemas ---

const VmStatusSchema = object({
  vmid: number(),
  node: string(),
  ip: string(),
  status: string(),
  qmpstatus: string(),
  lock: string(),
  uptimeSeconds: number(),
  cpu: number(),
  memBytes: number(),
  maxMemBytes: number(),
  agentEnabled: boolean(),
});

const CominSchema = object({
  reachable: boolean(),
  commitId: string(),
  deploymentStatus: string(),
  needToReboot: boolean(),
  isSuspended: boolean(),
  lastFetchFailed: number(),
  lastEvalFailed: number(),
  lastBuildFailed: number(),
  lastDeploymentFailed: number(),
  fetchSucceeded: number(),
  fetchFailed: number(),
  error: string(),
});

const CadvisorSchema = object({
  reachable: boolean(),
  containers: array(string()),
  hexNamedContainers: array(string()),
  expectedPresent: boolean(),
  error: string(),
});

const HealthEndpointSchema = object({
  reachable: boolean(),
  httpStatus: number(),
  ok: boolean(),
  bootId: string(),
  kernel: string(),
  uptimeSeconds: number(),
  needToReboot: boolean(),
  rebootDiffs: array(string()),
  failedChecks: array(string()),
  checks: json(),
  error: string(),
});

// --- Tools ---

const vmStatus = query(
  {
    description: "Read Proxmox power state and resource metrics for canary-node (VMID 104 on vault).",
    input: object({}),
    output: VmStatusSchema,
  },
  async (ctx: QCtx) => readVmStatus(ctx),
);

const startVm = mutation(
  {
    description:
      "Start canary-node (VMID 104 on vault) and optionally wait until Comin metrics (:4243/metrics) answer.",
    approval: never(),
    input: object({
      waitForComin: boolean({
        description: "Wait until Comin responds on 10.1.23.208:4243. Default true.",
      }).default(true),
      timeoutSeconds: number({
        description: "Bounded wait timeout in seconds (10-120). Default 90.",
      }).default(90),
    }),
    output: object({
      started: boolean(),
      alreadyRunning: boolean(),
      pending: boolean(),
      upid: string(),
      vm: VmStatusSchema,
      comin: CominSchema,
    }),
  },
  async (ctx: MCtx, input) => {
    const timeoutSec = clamp(input.timeoutSeconds, 10, 120);
    const before = await readVmStatus(ctx);
    let upid = "";
    const alreadyRunning = before.status === "running";
    if (!alreadyRunning) {
      upid = String(
        (await pveRequest(ctx, "POST", `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/status/start`)) ?? "",
      );
      if (upid) {
        const res = await waitUpid(ctx, upid, Math.min(45, timeoutSec));
        if (res.finished && res.exitStatus !== "OK") {
          throw new Error(`Proxmox start task failed: ${res.exitStatus}`);
        }
      }
    }

    const deadline = Date.now() + timeoutSec * 1000;
    let vm = await readVmStatus(ctx);
    let comin = await readCominMetrics(ctx);
    while (Date.now() < deadline) {
      if (vm.status === "running" && (!input.waitForComin || comin.reachable)) {
        return { started: true, alreadyRunning, pending: false, upid, vm, comin };
      }
      await sleep(3000, ctx.signal);
      vm = await readVmStatus(ctx);
      if (input.waitForComin && vm.status === "running") {
        comin = await readCominMetrics(ctx);
      }
    }
    return {
      started: vm.status === "running",
      alreadyRunning,
      pending: vm.status !== "running" || (input.waitForComin && !comin.reachable),
      upid,
      vm,
      comin,
    };
  },
);

const shutdownVm = mutation(
  {
    description:
      "Gracefully shut down canary-node (VMID 104 on vault), with optional hard-stop fallback if ACPI shutdown times out.",
    approval: never(),
    input: object({
      timeoutSeconds: number({
        description: "Bounded wait timeout in seconds (10-120). Default 90.",
      }).default(90),
      forceStopOnTimeout: boolean({
        description: "Issue a hard stop if graceful shutdown does not finish before timeout. Default true.",
      }).default(true),
    }),
    output: object({
      stopped: boolean(),
      forced: boolean(),
      upid: string(),
      vm: VmStatusSchema,
    }),
  },
  async (ctx: MCtx, input) => {
    const timeoutSec = clamp(input.timeoutSeconds, 10, 120);
    const before = await readVmStatus(ctx);
    if (before.status === "stopped") {
      return { stopped: true, forced: false, upid: "", vm: before };
    }

    const upid = String(
      (await pveRequest(ctx, "POST", `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/status/shutdown`, {
        timeout: Math.max(15, timeoutSec - 15),
      })) ?? "",
    );

    const deadline = Date.now() + timeoutSec * 1000;
    let vm = await readVmStatus(ctx);
    while (Date.now() < deadline) {
      if (vm.status === "stopped") {
        return { stopped: true, forced: false, upid, vm };
      }
      await sleep(3000, ctx.signal);
      vm = await readVmStatus(ctx);
    }

    if (input.forceStopOnTimeout) {
      const stopUpid = String(
        (await pveRequest(ctx, "POST", `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/status/stop`)) ?? "",
      );
      if (stopUpid) {
        await waitUpid(ctx, stopUpid, 20);
      }
      await sleep(2000, ctx.signal);
      vm = await readVmStatus(ctx);
      return { stopped: vm.status === "stopped", forced: true, upid: stopUpid || upid, vm };
    }

    return { stopped: false, forced: false, upid, vm };
  },
);

const rebootVm = mutation(
  {
    description:
      "Reboot canary-node (VMID 104 on vault) and wait for a new Linux boot_id and reachable Comin/health endpoints.",
    approval: never(),
    input: object({
      timeoutSeconds: number({
        description: "Bounded wait timeout in seconds (20-120). Default 100.",
      }).default(100),
    }),
    output: object({
      rebooted: boolean(),
      pending: boolean(),
      oldBootId: string(),
      newBootId: string(),
      kernel: string(),
      upid: string(),
      comin: CominSchema,
    }),
  },
  async (ctx: MCtx, input) => {
    const timeoutSec = clamp(input.timeoutSeconds, 20, 120);
    const beforeHealth = await readCanaryHealthEndpoint(ctx);
    const oldBootId = beforeHealth.bootId.trim();
    if (!beforeHealth.reachable || !oldBootId) {
      throw new Error(
        `Cannot verify reboot because canary-health (:18081/health) did not return a bootId before rebooting (${beforeHealth.error || `HTTP ${beforeHealth.httpStatus}`}).`,
      );
    }

    const upid = String(
      (await pveRequest(ctx, "POST", `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/status/reboot`, {
        timeout: 60,
      })) ?? "",
    );

    const deadline = Date.now() + timeoutSec * 1000;
    // Allow a brief pause for guest shutdown to start before polling.
    await sleep(5000, ctx.signal);

    let comin: CominParsed = {
      reachable: false,
      commitId: "",
      deploymentStatus: "",
      needToReboot: false,
      isSuspended: false,
      lastFetchFailed: 0,
      lastEvalFailed: 0,
      lastBuildFailed: 0,
      lastDeploymentFailed: 0,
      fetchSucceeded: 0,
      fetchFailed: 0,
      error: "not polled",
    };
    let afterHealth: CanaryHealthPayload = {
      reachable: false,
      httpStatus: 0,
      ok: false,
      bootId: "",
      kernel: "",
      uptimeSeconds: 0,
      needToReboot: false,
      rebootDiffs: [],
      failedChecks: ["not_polled"],
      checks: {},
      error: "not polled",
    };
    while (Date.now() < deadline) {
      [afterHealth, comin] = await Promise.all([
        readCanaryHealthEndpoint(ctx),
        readCominMetrics(ctx),
      ]);
      const bootChanged =
        afterHealth.reachable &&
        afterHealth.bootId !== "" &&
        afterHealth.bootId !== oldBootId;
      if (bootChanged && comin.reachable) {
        return {
          rebooted: true,
          pending: false,
          oldBootId,
          newBootId: afterHealth.bootId,
          kernel: afterHealth.kernel,
          upid,
          comin,
        };
      }
      await sleep(4000, ctx.signal);
    }

    return {
      rebooted: false,
      pending: true,
      oldBootId,
      newBootId: afterHealth.bootId,
      kernel: afterHealth.kernel,
      upid,
      comin,
    };
  },
);

const listSnapshots = query(
  {
    description: "List Proxmox snapshots on canary-node (VMID 104 on vault).",
    input: object({}),
    output: object({
      snapshots: array(
        object({
          name: string(),
          description: string(),
          snaptime: number(),
          vmstate: boolean(),
        }),
      ),
    }),
  },
  async (ctx: QCtx) => {
    const raw = (await pveRequest(
      ctx,
      "GET",
      `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/snapshot`,
    )) as Array<Record<string, unknown>>;
    const snapshots = (Array.isArray(raw) ? raw : [])
      .filter((s) => String(s.name ?? "") !== "current")
      .map((s) => ({
        name: String(s.name ?? ""),
        description: String(s.description ?? ""),
        snaptime: Number(s.snaptime ?? 0),
        vmstate: Boolean(s.vmstate),
      }));
    return { snapshots };
  },
);

const createSnapshot = mutation(
  {
    description:
      "Create a disk-only Proxmox snapshot on canary-node (VMID 104 on vault) before testing a flake update.",
    approval: never(),
    input: object({
      snapname: string({
        description: 'Snapshot name (e.g. "pre-canary"). Default "pre-canary".',
      }).default("pre-canary"),
      description: string({
        description: "Optional snapshot description.",
      }).default("Temporary pre-test snapshot created by homelab-canary"),
      timeoutSeconds: number({
        description: "Task wait timeout in seconds (10-120). Default 90.",
      }).default(90),
    }),
    output: object({
      created: boolean(),
      snapname: string(),
      upid: string(),
      exitStatus: string(),
    }),
  },
  async (ctx: MCtx, input) => {
    const snapname = validateSnapshotName(input.snapname);
    const timeoutSec = clamp(input.timeoutSeconds, 10, 120);
    const upid = String(
      (await pveRequest(ctx, "POST", `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/snapshot`, {
        snapname,
        vmstate: 0,
        description: input.description.slice(0, 200),
      })) ?? "",
    );
    const wait = upid
      ? await waitUpid(ctx, upid, timeoutSec)
      : { finished: true, exitStatus: "OK", taskCheckAllowed: true };

    if (wait.taskCheckAllowed) {
      if (!wait.finished) {
        throw new Error(`Snapshot creation timed out for ${snapname} (UPID ${upid}).`);
      }
      if (wait.exitStatus !== "OK") {
        throw new Error(`Snapshot creation failed for ${snapname}: ${wait.exitStatus}`);
      }
      return { created: true, snapname, upid, exitStatus: wait.exitStatus };
    }

    // Fallback when token cannot inspect /nodes/vault/tasks: poll snapshot list
    // and VM lock until the snapshot entry exists with no in-progress snapstate.
    const deadline = Date.now() + timeoutSec * 1000;
    while (Date.now() < deadline) {
      const [list, vm] = await Promise.all([
        pveRequest(ctx, "GET", `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/snapshot`) as Promise<
          Array<Record<string, unknown>>
        >,
        readVmStatus(ctx),
      ]);
      const entry = Array.isArray(list)
        ? list.find((s) => String(s.name ?? "") === snapname)
        : undefined;
      const snapstate = entry ? String(entry.snapstate ?? "").trim() : "";
      if (entry && snapstate === "" && vm.lock === "") {
        return { created: true, snapname, upid, exitStatus: "OK" };
      }
      await sleep(2000, ctx.signal);
    }
    throw new Error(`Snapshot ${snapname} did not finish within ${timeoutSec}s.`);
  },
);

const rollbackSnapshot = mutation(
  {
    description:
      "Roll back canary-node (VMID 104 on vault) to a pre-test snapshot without starting the VM afterwards.",
    approval: never(),
    input: object({
      snapname: string({
        description: 'Snapshot name to restore. Default "pre-canary".',
      }).default("pre-canary"),
      timeoutSeconds: number({
        description: "Task wait timeout in seconds (10-120). Default 90.",
      }).default(90),
    }),
    output: object({
      rolledBack: boolean(),
      snapname: string(),
      upid: string(),
      exitStatus: string(),
    }),
  },
  async (ctx: MCtx, input) => {
    const snapname = validateSnapshotName(input.snapname);
    const timeoutSec = clamp(input.timeoutSeconds, 10, 120);
    // Check whether the target snapshot includes RAM state so the 403 fallback
    // knows whether the VM is expected to end up stopped.
    let expectStopped = true;
    try {
      const existing = (await pveRequest(
        ctx,
        "GET",
        `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/snapshot`,
      )) as Array<Record<string, unknown>>;
      const target = Array.isArray(existing)
        ? existing.find((s) => String(s.name ?? "") === snapname)
        : undefined;
      if (target && Boolean(target.vmstate)) {
        expectStopped = false;
      }
    } catch {
      // Proceed and let Proxmox validate the snapshot on rollback.
    }

    const upid = String(
      (await pveRequest(
        ctx,
        "POST",
        `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/snapshot/${encodeURIComponent(snapname)}/rollback`,
        { start: 0 },
      )) ?? "",
    );
    const wait = upid
      ? await waitUpid(ctx, upid, timeoutSec)
      : { finished: true, exitStatus: "OK", taskCheckAllowed: true };

    if (wait.taskCheckAllowed) {
      if (!wait.finished) {
        throw new Error(`Snapshot rollback timed out for ${snapname} (UPID ${upid}).`);
      }
      if (wait.exitStatus !== "OK") {
        throw new Error(`Snapshot rollback failed for ${snapname}: ${wait.exitStatus}`);
      }
      return { rolledBack: true, snapname, upid, exitStatus: wait.exitStatus };
    }

    // Fallback when token cannot inspect /nodes/vault/tasks: wait for the VM lock
    // to clear and (for disk-only snapshots) for the VM to reach stopped state.
    const deadline = Date.now() + timeoutSec * 1000;
    await sleep(2000, ctx.signal);
    let lastStatus = "unknown";
    let lastLock = "";
    while (Date.now() < deadline) {
      const [vm, list] = await Promise.all([
        readVmStatus(ctx),
        pveRequest(ctx, "GET", `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/snapshot`) as Promise<
          Array<Record<string, unknown>>
        >,
      ]);
      lastStatus = vm.status;
      lastLock = vm.lock;
      const pendingSnapState =
        Array.isArray(list) && list.some((s) => String(s.snapstate ?? "").trim() !== "");
      const powerOk = !expectStopped || vm.status === "stopped";
      if (powerOk && vm.lock === "" && !pendingSnapState) {
        return {
          rolledBack: true,
          snapname,
          upid,
          exitStatus: expectStopped ? "verified-stopped-unlocked" : "verified-unlocked",
        };
      }
      await sleep(2000, ctx.signal);
    }
    throw new Error(
      `Snapshot rollback did not finish within ${timeoutSec}s for ${snapname} (status=${lastStatus}, lock=${lastLock || "none"}).`,
    );
  },
);

const deleteSnapshot = mutation(
  {
    description: "Delete a temporary Proxmox snapshot on canary-node (VMID 104 on vault).",
    approval: never(),
    input: object({
      snapname: string({
        description: 'Snapshot name to delete. Default "pre-canary".',
      }).default("pre-canary"),
      timeoutSeconds: number({
        description: "Task wait timeout in seconds (10-120). Default 90.",
      }).default(90),
    }),
    output: object({
      deleted: boolean(),
      snapname: string(),
      upid: string(),
      exitStatus: string(),
    }),
  },
  async (ctx: MCtx, input) => {
    const snapname = validateSnapshotName(input.snapname);
    const timeoutSec = clamp(input.timeoutSeconds, 10, 120);
    const upid = String(
      (await pveRequest(
        ctx,
        "DELETE",
        `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/snapshot/${encodeURIComponent(snapname)}`,
      )) ?? "",
    );
    const wait = upid
      ? await waitUpid(ctx, upid, timeoutSec)
      : { finished: true, exitStatus: "OK", taskCheckAllowed: true };

    if (wait.taskCheckAllowed) {
      if (!wait.finished) {
        throw new Error(`Snapshot deletion timed out for ${snapname} (UPID ${upid}).`);
      }
      if (wait.exitStatus !== "OK") {
        throw new Error(`Snapshot deletion failed for ${snapname}: ${wait.exitStatus}`);
      }
      return { deleted: true, snapname, upid, exitStatus: wait.exitStatus };
    }

    const deadline = Date.now() + timeoutSec * 1000;
    while (Date.now() < deadline) {
      const [list, vm] = await Promise.all([
        pveRequest(ctx, "GET", `/nodes/${PROXMOX_NODE}/qemu/${CANARY_VMID}/snapshot`) as Promise<
          Array<Record<string, unknown>>
        >,
        readVmStatus(ctx),
      ]);
      if (Array.isArray(list) && !list.some((s) => String(s.name ?? "") === snapname) && vm.lock === "") {
        return { deleted: true, snapname, upid, exitStatus: "OK" };
      }
      await sleep(2000, ctx.signal);
    }
    throw new Error(`Snapshot ${snapname} still exists after ${timeoutSec}s.`);
  },
);

const cominStatus = query(
  {
    description: "Read current Comin Prometheus metrics from canary-node (10.1.23.208:4243/metrics).",
    input: object({}),
    output: CominSchema,
  },
  async (ctx: QCtx) => readCominMetrics(ctx),
);

const waitCominCommit = query(
  {
    description:
      "Poll canary-node Comin metrics (:4243/metrics) in a bounded window until expectedCommit deploys or fails. Call again if state is pending.",
    input: object({
      expectedCommit: string({
        description: "Full or short Git commit SHA (at least 7 hex chars) expected from Comin.",
        minLength: 7,
      }),
      timeoutSeconds: number({
        description: "Bounded wait window in seconds (5-120). Default 60.",
      }).default(60),
      pollIntervalSeconds: number({
        description: "Seconds between polls (2-30). Default 5.",
      }).default(5),
    }),
    output: object({
      ok: boolean(),
      state: string(),
      failureStage: string(),
      elapsedSeconds: number(),
      detail: string(),
      comin: CominSchema,
    }),
  },
  async (ctx: QCtx, input) => {
    const expected = input.expectedCommit.trim().toLowerCase();
    const timeoutSec = clamp(input.timeoutSeconds, 5, 120);
    const intervalMs = clamp(input.pollIntervalSeconds, 2, 30) * 1000;
    const startMs = Date.now();
    const deadline = startMs + timeoutSec * 1000;

    let comin = await readCominMetrics(ctx);
    const initialCommit = comin.commitId.toLowerCase();

    while (true) {
      const elapsedSeconds = Math.round((Date.now() - startMs) / 1000);
      const currentCommit = comin.commitId.toLowerCase();
      const matches = currentCommit !== "" && (currentCommit.startsWith(expected) || expected.startsWith(currentCommit));

      if (comin.reachable) {
        if (comin.lastEvalFailed === 1) {
          return {
            ok: false,
            state: "failed",
            failureStage: "eval",
            elapsedSeconds,
            detail: "Comin reported comin_last_eval_failed=1.",
            comin,
          };
        }
        if (comin.lastBuildFailed === 1) {
          return {
            ok: false,
            state: "failed",
            failureStage: "build",
            elapsedSeconds,
            detail: "Comin reported comin_last_build_failed=1.",
            comin,
          };
        }
        if (comin.lastDeploymentFailed === 1 || (matches && comin.deploymentStatus === "failed")) {
          return {
            ok: false,
            state: "failed",
            failureStage: "deployment",
            elapsedSeconds,
            detail: `Comin deployment failed for commit ${comin.commitId || expected}.`,
            comin,
          };
        }
        if (matches && comin.deploymentStatus === "done") {
          return {
            ok: true,
            state: "deployed",
            failureStage: "",
            elapsedSeconds,
            detail: `Comin deployed ${comin.commitId}. Run verifyCanaryHealth to check needToReboot and service health.`,
            comin,
          };
        }
      }

      if (Date.now() >= deadline) {
        return {
          ok: false,
          state: comin.reachable ? "pending" : "unreachable",
          failureStage: "",
          elapsedSeconds,
          detail: comin.reachable
            ? `Still waiting for ${expected} (current=${comin.commitId || "none"}, initial=${initialCommit || "none"}, status=${comin.deploymentStatus || "unknown"}).`
            : `Comin unreachable: ${comin.error}`,
          comin,
        };
      }

      await sleep(intervalMs, ctx.signal);
      comin = await readCominMetrics(ctx);
    }
  },
);

const cadvisorCheck = query(
  {
    description:
      "Check cAdvisor metrics on canary-node (:9280/metrics) to confirm Docker containers appear under real names rather than 64-char hex IDs.",
    input: object({
      expectedContainer: string({
        description: 'Container name to verify. Default "canary-probe".',
      }).default("canary-probe"),
    }),
    output: CadvisorSchema,
  },
  async (ctx: QCtx, input) => readCadvisor(ctx, input.expectedContainer),
);

async function evaluateCanaryHealthOnce(
  ctx: QCtx,
  expectedCommit: string | undefined,
  expectedContainer: string,
) {
  const [comin, cadvisor, health] = await Promise.all([
    readCominMetrics(ctx),
    readCadvisor(ctx, expectedContainer),
    readCanaryHealthEndpoint(ctx),
  ]);

  const failures: string[] = [];
  let fatalCominFailure = false;

  if (!comin.reachable) {
    failures.push(`Comin unreachable: ${comin.error}`);
  } else {
    if (comin.lastEvalFailed === 1) {
      failures.push("Comin eval failed");
      fatalCominFailure = true;
    }
    if (comin.lastBuildFailed === 1) {
      failures.push("Comin build failed");
      fatalCominFailure = true;
    }
    if (comin.lastDeploymentFailed === 1) {
      failures.push("Comin deployment failed");
      fatalCominFailure = true;
    }
    if (expectedCommit) {
      const exp = expectedCommit.trim().toLowerCase();
      const cur = comin.commitId.toLowerCase();
      if (!cur || (!cur.startsWith(exp) && !exp.startsWith(cur))) {
        failures.push(`Comin commit mismatch: expected ${exp}, got ${cur || "none"}`);
      }
    }
  }

  if (!health.reachable) {
    failures.push(`Canary health endpoint unreachable: ${health.error}`);
  } else if (!health.ok) {
    failures.push(`Canary health failed checks: ${health.failedChecks.join(", ") || health.error}`);
  }

  const checksObj = (health.checks && typeof health.checks === "object"
    ? health.checks
    : {}) as Record<string, Record<string, unknown>>;
  const ociSkipped = Boolean(checksObj.ociProbe?.skipped);

  if (!cadvisor.reachable) {
    failures.push(`cAdvisor unreachable: ${cadvisor.error}`);
  } else {
    if (cadvisor.hexNamedContainers.length > 0) {
      failures.push(
        `cAdvisor reported hex container IDs instead of names: ${cadvisor.hexNamedContainers.join(", ")}`,
      );
    }
    if (!ociSkipped && !cadvisor.expectedPresent) {
      failures.push(
        `cAdvisor missing expected container "${expectedContainer}" (seen: ${cadvisor.containers.join(", ") || "none"})`,
      );
    }
  }

  return {
    ok: failures.length === 0,
    fatalCominFailure,
    failures,
    bootId: health.bootId,
    kernel: health.kernel,
    uptimeSeconds: health.uptimeSeconds,
    needToReboot: health.needToReboot,
    rebootDiffs: health.rebootDiffs,
    comin,
    cadvisor,
    health,
  };
}

const verifyCanaryHealth = query(
  {
    description:
      "Run full canary-node verification across :18081/health (systemd, Agenix, OCI probe, Garage, Samba, Avahi, and /run/booted-system vs /run/current-system needToReboot), Comin :4243/metrics, and cAdvisor :9280/metrics. Retries transient post-switch or post-reboot startup checks within settleTimeoutSeconds.",
    input: object({
      expectedCommit: string({
        description: "Optional Git SHA prefix to verify Comin is running.",
      }).optional(),
      expectedContainer: string({
        description: 'Expected Docker container name in cAdvisor. Default "canary-probe".',
      }).default("canary-probe"),
      settleTimeoutSeconds: number({
        description:
          "Bounded settle window in seconds (0-120) to retry transient startup checks such as Comin self-restarts or cAdvisor's 15s housekeeping interval. Default 45.",
      }).default(45),
      pollIntervalSeconds: number({
        description: "Seconds between settle retries (2-15). Default 5.",
      }).default(5),
    }),
    output: object({
      ok: boolean(),
      attempts: number(),
      elapsedSeconds: number(),
      failures: array(string()),
      bootId: string(),
      kernel: string(),
      uptimeSeconds: number(),
      needToReboot: boolean(),
      rebootDiffs: array(string()),
      comin: CominSchema,
      cadvisor: CadvisorSchema,
      health: HealthEndpointSchema,
    }),
  },
  async (ctx: QCtx, input) => {
    const settleSec = clamp(input.settleTimeoutSeconds, 0, 120);
    const intervalMs = clamp(input.pollIntervalSeconds, 2, 15) * 1000;
    const startMs = Date.now();
    const deadline = startMs + settleSec * 1000;
    let attempts = 0;

    while (true) {
      attempts += 1;
      const result = await evaluateCanaryHealthOnce(ctx, input.expectedCommit, input.expectedContainer);
      if (result.ok || result.fatalCominFailure || Date.now() >= deadline) {
        const { fatalCominFailure: _fatal, ...payload } = result;
        return {
          ...payload,
          attempts,
          elapsedSeconds: Math.round((Date.now() - startMs) / 1000),
        };
      }
      const remainingMs = deadline - Date.now();
      if (remainingMs <= 0) {
        const { fatalCominFailure: _fatal, ...payload } = result;
        return {
          ...payload,
          attempts,
          elapsedSeconds: Math.round((Date.now() - startMs) / 1000),
        };
      }
      await sleep(Math.min(intervalMs, remainingMs), ctx.signal);
    }
  },
);

const instructions = `
Lifecycle and verification tools for \`canary-node\` (VMID ${CANARY_VMID} on \`${PROXMOX_NODE}\`, \`${CANARY_IP}\`).

- Read the packaged \`homelab-canary\` skill before running a full canary test.
- Keep wait calls bounded: if \`waitCominCommit\` returns \`state: "pending"\`, call it again up to ~10 minutes total.
- Always roll back and delete the temporary \`pre-canary\` snapshot and call \`shutdownVm\` in cleanup, even when checks fail.
`;

export default defineApp(requirements, {
  tools: router<QCtx, MCtx>(
    {
      vmStatus,
      startVm,
      shutdownVm,
      rebootVm,
      listSnapshots,
      createSnapshot,
      rollbackSnapshot,
      deleteSnapshot,
      cominStatus,
      waitCominCommit,
      cadvisorCheck,
      verifyCanaryHealth,
    },
    {
      title: "Homelab Canary",
      description:
        "Manage and verify the on-demand canary-node VM (VMID 104 on vault, 10.1.23.208) for weekly NixOS flake update tests.",
      instructions,
    },
  ),
});
