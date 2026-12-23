# Known Benign Log Noise

Patterns listed here are expected in normal homelab operation and should be **filtered out** of daily alerts. Update this file via PR whenever a recurring benign pattern is confirmed.

## Offline / Intermittent Nodes

- **`gpu-worker` (`10.1.23.247` / Tailscale `100.90.253.20`) and `nuc` (`10.1.23.5`) offline:**
  - Both machines are powered off when not in use. Zero logs from either host is completely normal.
  - **`infra-node` / `victoriametrics`:** `cannot scrape target "http://10.1.23.247:..."` and `cannot scrape target "http://10.1.23.5:..."` (`connect: no route to host`, logged hourly via `-promscrape.suppressScrapeErrorsDelay=1h`).
    - *Still flag:* scrape failures for any **always-on** node.
  - **`services-node` / `paperless-gpt`:** `Failed to get response from vision model ... network error: failed to reach API server` and `OCR processing failed ... failed to reach API server` when `gpu-worker` is offline.
    - *Still flag:* if `gpu-worker` was online during the window, or if non-network errors appear (e.g. auth, 500s, crashes).
  - **`agent-tools-node` / `hindsight`:** `openai.APIConnectionError` / connection errors on `reflect` or `qwen3.6-35b` tool calls targeting `http://100.90.253.20:8080/v1` while `gpu-worker` is offline.
- **`hermes-node`:** Being retired in favor of `agent-node`. Being offline or having legacy chatter is expected.

## Routine NixOS / Comin & Docker Stack Restarts

- **All NixOS nodes / `dbus-broker.service`:**
  - `Ignoring duplicate name 'org.freedesktop.PolicyKit1' / 'ModemManager1' / 'nm_priv_helper' / 'nm_dispatcher' / 'wpa_supplicant1' in service file '/nix/store/...'`
  - Emitted 5 lines per Comin configuration switch on every node. **Always ignore regardless of count** (multiple pushes in one day legitimately multiply the count).
- **All NixOS nodes / `systemd-udevd.service`, `systemd-tmpfiles-clean.service`, kernel `overlayfs`:**
  - Isolated warnings during boot, NixOS switches, or Docker container recreates (`overlayfs: upperdir/workdir is in-use`). Flag only if repeating continuously or causing service failure.
- **Self-recovered stack restart cascades (Dockhand / Comin deploys):**
  - When a stack (`infra-stack`, `agent-tools-stack`, `services-stack`, `storage-stack`) restarts cleanly and recovers within ~2 minutes, treat the brief cascade as expected deployment noise (do NOT report each symptom separately):
    - `infra-node/caddy`: brief `dial tcp ... connection refused` / `connection reset by peer`, plus startup/shutdown warnings (`HTTP/2 skipped`, `HTTP/3 skipped`, `Caddyfile input is not formatted`, `exiting; byeee!!`).
    - `infra-node/loki`: brief `Ingester not ready: waiting for 15s`, `error getting ingester clients err="empty ring"`, `scheduler_processor` errors during shutdown/startup, and `Recovered from WAL segments with errors` on restart (flag only if Loki stays unhealthy or fails queries afterwards).
    - `infra-node/grafana`: startup warnings/errors (`can't read alerting provisioning files`, `Failed to read plugin provisioning files`, `Failed to install plugin pluginId=elasticsearch`, `skipped registering status sub-resource`, `job cleanup controller failed: context canceled`).
    - `agent-tools-node/synapse`: startup banner logged at WARNING (`***** STARTING SERVER *****`, `Copyright`, `Licensed under the AGPL`, `Server .../homeserver.py`) and shutdown `PresenceHandler._on_shutdown` DB-closed warnings.
    - `agent-tools-node/hindsight`: brief (<2 min) `APIStatusError` / `APIConnectionError` bursts against `hindsight-llm` (`gemma-4-e2b-it`) during an `agent-tools-stack` restart, plus startup `Reranker[cross-encoder/ms-marco-MiniLM-L-6-v2]: copied ... misaligned` warnings. *(Still flag if errors continue after the restart or persist over >5 minutes!)*

## Application & Reverse Proxy Chatter

- **`infra-node` / `dockhand`:** `suppress_key_server_warning: true` (echoed from Synapse compose config; Loki flags it as `warn` only because the key contains the word `warning`).
- **`agent-tools-node` / `synapse`:** `synapse.http.server - WARNING - Not sending response to request <XForwardedForRequest ... uri='/_matrix/client/.../sync...'>, already disconnected.` (normal mobile/laptop long-poll disconnects).
- **`agent-tools-node` / `chromium`:** `WARNING:ws:No display clients connected. Video pipelines remain stopped.` (normal idle Selkies state).
- **`agent-tools-node` / `executor`:**
  - `workerd/api/per-isolate-bootstrap.c++: warning: NOSENTRY per-isolate bootstrap compile cache failed its compatibility check` (benign startup warning).
  - `workerd/jsg/util.c++: ... workerd/io/io-context.c++: ... failed: script terminated for unknown reasons` (benign `workerd` isolate teardown/recycling in `executor-selfhost` beta; real tool failures surface in calling services/agents).
- **`infra-node` / `authelia`:** `Request timeout occurred while handling request from client ... method=GET path=/ ... status_code=408` from Caddy (`172.19.0.x` on `infra_net`, idle keep-alive socket read timeout in Authelia's `fasthttp` server).
- **`infra-node` / `loki`:** `scheduler_processor.go` (`error processing requests from scheduler ... context canceled`, `error notifying scheduler about finished query ... err=EOF` on `127.0.0.1:9096`) and `QueryShard.astMapperware` canceled warnings — Loki 3.5 single-binary internal shard cancellation when `limit`-bounded queries finish early (including log-review queries themselves).
- **`infra-node` / `caddy`:** `aborting with incomplete response` on `executor.home.stefancyliax.de` `/mcp` (`Mcp-Method: ["subscriptions/listen"]`, `context canceled`) — normal MCP stream close.
- **`agent-tools-node` / `hindsight`:**
  - `hindsight_api.config_resolver - Unknown retain strategy 'conversation', using resolved config as-is`.
  - Occasional `[STUCK_STACK] ... threshold=300s` warnings during bursts of CPU-based `gemma-4-e2b-it` retain/consolidation (flag only if operations keep failing permanently or stall for hours with no progress).
