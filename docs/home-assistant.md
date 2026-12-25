# Home Assistant

Home Assistant controls the smart home. It uses the Home Assistant Operating System (HAOS) in a VM on `phil`. Thus it can use the Supervisor and add-ons. The VM is connected to the IoT VLAN.

| Item | Value |
|---|---|
| Address | `https://homeassistant.home.stefancyliax.de` |
| Direct address | `10.1.23.162:8123` |

## Reverse Proxy

Home Assistant must trust the address of Caddy. If it does not, it rejects all requests with `400 Bad Request`.

1. Add these lines to `configuration.yaml` in Home Assistant:
   ```yaml
   http:
     use_x_forwarded_for: true
     trusted_proxies:
       - 10.1.23.184 # Caddy on infra-node
   ```
2. Restart Home Assistant.

## Metrics

Home Assistant keeps its own data for only a short time. Thus it also sends the sensor data to VictoriaMetrics, and Grafana shows it. See [monitoring.md](monitoring.md#metrics).

## Commute Time

The Google Maps Travel Time integration measures the travel time to work and to home. It has two sensors:

- `sensor.travel_time_to_work`
- `sensor.travel_time_nach_hause`

VictoriaMetrics gets the values as `min_value` (minutes) and `min_distance` (km). The Grafana dashboard "Commute Time" shows them.

The Google Cloud project has a limit of approximately 165 requests each day. This keeps it in the free tier. Above the limit, the sensors are not available until midnight Pacific time (08:00 or 09:00 in Germany). To stay below the limit:

- Automatic polling is off for the two integration entries (**System options → Enable polling for updates**).
- An automation updates the sensors every 15 minutes from 03:00 to 23:00. This makes 160 requests each day.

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

## Agent Access

Agents use the MCP server of Home Assistant (`/api/mcp`) through the [Executor](ai-agents.md#executor) app `home-assistant`.

- The app uses one long-lived access token. Executor sends this token only to `homeassistant.home.stefancyliax.de`.
- Authelia is not in front of this address.
- Tools that Home Assistant marks with `destructiveHint: true` must have your approval. Other tools run without approval.

## Frigate (🔲 Planned)

Frigate will send camera events to Home Assistant for automations. See [architecture.md](architecture.md#frigate-node).
