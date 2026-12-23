# Known Benign Log Noise

Patterns listed here are expected in normal homelab operation and should be **filtered out** of daily alerts unless their volume spikes dramatically (>5× baseline) or the underlying error message changes.

Update this file via PR whenever a recurring benign pattern is confirmed.

## Offline / Intermittent Nodes

- **`gpu-worker` (`10.1.23.247` / Tailscale `100.90.253.20`) and `nuc` (`10.1.23.5`) offline:**
  - Both machines are powered off when not in use. Zero logs from either host is completely normal.
  - **`infra-node` / `victoriametrics`:** `cannot scrape target "http://10.1.23.247:..."` and `cannot scrape target "http://10.1.23.5:..."` (`connect: no route to host` logged hourly due to `-promscrape.suppressScrapeErrorsDelay=1h`).
    - *Still flag:* scrape failures for any **always-on** node (`infra-node`, `services-node`, `storage-node`, `agent-node`, `agent-tools-node`, `work-tools-node`, `runner-node`, `frigate-node`).
  - **`services-node` / `paperless-gpt`:** `Failed to get response from vision model ... error="network error: failed to reach API server"` and `OCR processing failed ... failed to reach API server` when `gpu-worker` is offline.
    - *Still flag:* if `gpu-worker` was online during the window, or if `paperless-gpt` logs non-network errors (e.g. auth, 500s, crashes).
  - **`agent-tools-node` / `hindsight`:** `openai.APIConnectionError` / connection errors on `reflect` calls targeting `http://100.90.253.20:8080/v1` while `gpu-worker` is offline.
    - *Still flag:* errors reaching local `hindsight-llm` (`:8081`) or `hindsight-embeddings` (`:8082`), database errors, or workers stuck indefinitely.
- **`hermes-node`:** Being retired in favor of `agent-node`. Being offline or having legacy chatter is expected.

## NixOS Systemd Noise

- **All NixOS nodes / `dbus-broker.service`:**
  - `Ignoring duplicate name 'org.freedesktop.PolicyKit1' / 'org.freedesktop.ModemManager1' / 'org.freedesktop.nm_priv_helper' / 'org.freedesktop.nm_dispatcher' / 'fi.w1.wpa_supplicant1' in service file '/nix/store/...'`
  - Emitted during routine NixOS/Comin configuration reloads; harmless.
- **All NixOS nodes / `systemd-udevd.service` & `systemd-tmpfiles-clean.service`:**
  - Isolated one-off warnings on boot or NixOS switch (flag only if repeating continuously or exiting with failure).

## Application & Reverse Proxy Noise

- **`agent-tools-node` / `synapse`:**
  - `synapse.http.server - WARNING - Not sending response to request <XForwardedForRequest ... uri='/_matrix/client/.../sync...'>, already disconnected.`
  - Normal when Element / mobile clients drop long-poll `/sync` connections (e.g. network switches, phone sleep).
- **`infra-node` / `caddy`:**
  - `aborting with incomplete response` on `executor.home.stefancyliax.de` `/mcp` (`Mcp-Method: ["subscriptions/listen"]`, `error: "reading: context canceled"`) — normal when an MCP client closes its session.
  - Routine container restart/reload warnings: `HTTP/2 skipped because it requires TLS` / `HTTP/3 skipped because it requires TLS` on `:80`, `Caddyfile input is not formatted`, and `exiting; byeee!!` on `SIGTERM`.
- **`infra-node` / `loki`:**
  - Brief `Ingester not ready: waiting for 15s after being ready` immediately after an `infra-stack` restart/redeploy.
- **`agent-tools-node` / `hindsight`:**
  - `hindsight_api.config_resolver - Unknown retain strategy 'conversation', using resolved config as-is` (known benign warning).
  - Occasional `[STUCK_STACK] ... threshold=300s` warnings during bursts of CPU-based `gemma-4-e2b-it` retain/consolidation (normal when queued on 1 concurrent CPU slot; flag only if operations keep failing permanently or stall for hours with no progress).
