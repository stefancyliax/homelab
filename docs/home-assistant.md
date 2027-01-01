# Home Assistant

This document details the smart home layer of the homelab, built around Home Assistant.

## Architecture

Unlike other services which run as Docker containers on NixOS VMs, Home Assistant runs as a dedicated **HAOS (Home Assistant Operating System) Virtual Machine** on Proxmox. This grants it direct Supervisor access and native Add-on support.

| Aspect | Detail |
|---|---|
| Status | ✅ Actively running |
| VM Type | Dedicated HAOS VM |
| Network | Attached to the IoT VLAN |
| URL | `https://homeassistant.home.stefancyliax.de` (via Caddy proxy to HAOS VM `10.1.23.162:8123` on Proxmox) |

### Reverse Proxy Configuration (Caddy)

When accessing Home Assistant through Caddy (`https://homeassistant.home.stefancyliax.de`), Home Assistant's built-in HTTP security requires Caddy's IP (`10.1.23.184`) to be explicitly trusted in Home Assistant's `configuration.yaml`. Without this, Home Assistant rejects proxied requests with HTTP `400 Bad Request`.

Add the following to `configuration.yaml` inside the HAOS VM (`10.1.23.162`) and restart Home Assistant:

```yaml
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - 10.1.23.184 # Caddy reverse proxy (infra-node)
```

## Single Sign-On (Authelia OIDC)

`HAOS` signs browser and Companion App users in through `Authelia` over OpenID Connect (OIDC). The `hass-oidc-auth` custom integration from HACS provides this login flow.

`Caddy` proxies `https://homeassistant.home.stefancyliax.de` directly without `forward_auth`. This keeps the Long-Lived Access Token for `Executor` working on `/api/mcp` and `/api/*`.

| Aspect | Detail |
|---|---|
| Integration | `hass-oidc-auth` (HACS custom integration) |
| Client ID | `homeassistant` (confidential client in `infra-stack/authelia/configuration.yml`) |
| Auth method & PKCE | `client_secret_post`, PKCE `S256`, `one_factor` policy for all household accounts |
| Redirect URI | `https://homeassistant.home.stefancyliax.de/auth/oidc/callback` |
| Scopes | `openid`, `profile`, `email`, `groups` |
| Role mapping | OIDC group `admins` grants admin privileges; all other household users receive standard access |
| Local fallback | Keep the built-in `homeassistant` provider enabled; open `https://homeassistant.home.stefancyliax.de/?skip_oidc_redirect=true` to bypass OIDC |

### Secret Setup

1. Generate a client secret and PBKDF2 hash with `Authelia`:

   ```bash
   docker run --rm authelia/authelia:latest authelia crypto hash generate pbkdf2 \
     --variant sha512 --random --random.length 72 --random.charset rfc3986
   ```

2. Replace `client_secret` for `homeassistant` in `infra-stack/authelia/configuration.yml` with the PBKDF2 digest.
3. Deploy `infra-stack` with `Dockhand`.
4. Save the plain-text password in `HAOS` `secrets.yaml`:

   ```yaml
   oidc_client_secret: "<plain-text-secret>"
   ```

### HAOS Configuration

1. Install `hass-oidc-auth` through HACS in `HAOS`.
2. Add the `auth_oidc` block to `configuration.yaml` in `HAOS`:

   ```yaml
   auth_oidc:
     client_id: "homeassistant"
     client_secret: !secret oidc_client_secret
     discovery_url: "https://auth.home.stefancyliax.de/.well-known/openid-configuration"
     display_name: "Authelia"
     groups_scope: "groups"
     features:
       automatic_user_linking: true
       include_groups_scope: true
       default_redirect: false  # Set to true after verifying OIDC login
     claims:
       display_name: "name"
       username: "preferred_username"
       groups: "groups"
     roles:
       admin: "admins"
   ```

3. Restart Home Assistant.
4. Sign in from a browser to link your existing account through `automatic_user_linking`.
5. Set `default_redirect: true` after browser login succeeds.
6. Restart Home Assistant.
7. Sign in with the Android or iOS Companion App.
   Complete the `/auth/oidc/device` prompt in a browser if the app shows a code.
8. Test emergency local login at `https://homeassistant.home.stefancyliax.de/?skip_oidc_redirect=true`.
9. Run `mcpHealth` in `Executor` to verify that agent access still works.

> [!NOTE]
> Usernames in `Authelia` and `HAOS` must match for `automatic_user_linking` to link an existing account. `hass-oidc-auth` applies `roles` only when creating a new user. Existing linked accounts keep their current Home Assistant role.

## Supporting Tools

While Home Assistant runs autonomously, several peripheral services support its data and physical capabilities:

### ESPHome

Manages firmware for smart switches and physical microcontrollers (ESP32/ESP8266). ESPHome devices connect to Home Assistant over the local network.

### VictoriaMetrics

Dedicated long-term time-series storage for offloading Home Assistant sensor metrics. The built-in Home Assistant recorder has limited retention — VictoriaMetrics provides high-resolution historical data with long retention (36 months) and superior compression. Home Assistant streams metrics either via its `influxdb` integration (to `http://10.1.23.184:8428/write`) or via the native `prometheus:` integration.

### Grafana

Visualization and dashboards built on top of VictoriaMetrics metrics. Used for analyzing trends in temperature, energy usage, and other sensor data over time.

See [monitoring.md](monitoring.md) for the broader monitoring stack that also uses Grafana and VictoriaMetrics.

### Frigate

Security and CCTV integration with AI-powered object detection. Frigate processes camera feeds and sends detection events to Home Assistant for automations (e.g., notifications, recording triggers).

Planned as a dedicated `frigate-node` VM on `phil`, next to HAOS, with the Iris Xe iGPU and a dedicated 512 GB SSD. See [architecture.md](architecture.md#frigate-node-nixos-vm).

## Commute Travel Time

Two sensors from the **Google Maps Travel Time** integration track the drive to work and back: `sensor.travel_time_to_work` and `sensor.travel_time_nach_hause`. Their values land in VictoriaMetrics as `min_value` (travel time in minutes) and `min_distance` (km) and feed the Commute Time dashboard in Grafana.

To stay in Google's free tier, the Google Cloud project behind the API key has a per-day request quota of about 165 requests (APIs & Services → the Maps API → Quotas & System Limits). The quota resets at midnight Pacific time, which is 08:00 or 09:00 German time depending on daylight saving time. Once it's used up, the sensors go unavailable until the reset.

The updates are scheduled so they fit inside that quota:

- **Polling is off** for both integration entries (Settings → Devices & services → Google Maps Travel Time → ⋮ → System options → "Enable polling for updates").
- **The automation "Commute travel time updates"** refreshes both sensors every 15 minutes from 03:00 until 23:00: 2 × 80 = 160 requests per day.

```yaml
alias: Commute travel time updates
triggers:
  - trigger: time_pattern
    minutes: /15
conditions:
  - condition: time
    after: "03:00:00"
    before: "23:00:00"
actions:
  - action: homeassistant.update_entity
    target:
      entity_id:
        - sensor.travel_time_to_work
        - sensor.travel_time_nach_hause
mode: single
```

## Agent Access (MCP and REST via Executor)

`Executor` exposes Home Assistant to AI agents as the `home-assistant` app (source in `agent-tools-stack/executor-apps/home-assistant/`). See [architecture.md](architecture.md#agent-tools-node-nixos-vm) for the `Executor` setup.

The app combines three tool groups over one shared Long-Lived Access Token:

- **Read-only REST queries (`searchEntities`, `getEntity`, `listServices`):** Query `/api/states`, `/api/states/<entity_id>`, `/api/template`, and `/api/services`. These tools return exact `entity_id` values, areas, devices, labels, full attributes, and action schemas for all entities.
- **Automation and script config tools (`getAutomation`, `saveAutomation`, `deleteAutomation`, `getScript`, `saveScript`, `deleteScript`):** Read, save, and delete UI-managed items in `automations.yaml` and `scripts.yaml` via `/api/config/automation/config/<id>` and `/api/config/script/config/<id>`. Home Assistant hot-reloads changes immediately. These tools cannot edit items in `packages/` or custom YAML includes.
- **Assist MCP tools (`assist.*`):** Proxy Home Assistant's native Model Context Protocol Server (`/api/mcp`). Home Assistant's Assist API omits `entity_id` values and covers only Assist-exposed entities.

| Aspect | Detail |
|---|---|
| Upstream endpoints | `https://homeassistant.home.stefancyliax.de/api/mcp` and `/api/*` via `Caddy` (no `Authelia` `forward_auth`) |
| Authentication | Shared app-level Long-Lived Access Token (`Authorization: Bearer <token>`), restricted to `homeassistant.home.stefancyliax.de` and verified by `mcpHealth` |
| Approvals | `Executor` requires approval for `saveAutomation`, `deleteAutomation`, `saveScript`, `deleteScript`, and `assist.*` tools with `destructiveHint: true`. All read tools (`searchEntities`, `getEntity`, `listServices`, `getAutomation`, `getScript`, `homeassistant__GetLiveContext`, `llm__GetDateTime`, `todo__get_items`) run as queries |

## IoT VLAN

The HAOS VM is attached to a dedicated IoT VLAN managed by the Unifi controller. This isolates IoT device traffic from the main network. The routing of service traffic across this VLAN boundary is still being defined.
