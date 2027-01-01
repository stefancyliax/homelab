{ config, lib, pkgs, pkgs-agents, ... }:

let
  matrixFormat = import ./lib/matrix-format.nix { inherit pkgs; };
  python = pkgs.python3.withPackages (ps: [
    ps.httpx
    matrixFormat
  ]);

  # Reuses the existing Matrix bot token (`@agy:matrix.home.stefancyliax.de`) provisioned
  # by `modules/agy-matrix-bridge.nix` via Agenix.
  matrixSecretFile = ../secrets/agy-matrix-token.age;
  hasMatrixSecret = builtins.pathExists matrixSecretFile;
  matrixTokenPath =
    if hasMatrixSecret then config.age.secrets.agy-matrix-token.path else "/run/agenix/agy-matrix-token";

  repoDir = "/home/kay/workspace/homelab";
  stateDir = "/home/kay/.local/state/homelab-log-review";

  homelabLogBaseline = pkgs.writeShellScriptBin "homelab-log-baseline" ''
    export HOMELAB_LOG_STATE_DIR="${stateDir}"
    exec ${python}/bin/python3 ${./homelab-log-review/baseline.py} "$@"
  '';

  notifyFailure = toString (pkgs.writeShellScript "homelab-log-review-notify" ''
    if [ "$SERVICE_RESULT" != success ]; then
      ${pkgs.curl}/bin/curl -s --max-time 10 \
        -H "Title: Homelab log review failed" \
        -H "Tags: x" \
        -H "Priority: high" \
        -d "${config.networking.hostName}: homelab-log-review.service ended with $SERVICE_RESULT (exit $EXIT_STATUS). Check Grafana Loki or journalctl -u homelab-log-review.service." \
        http://10.1.23.184:2586/homelab-alerts || true
    fi
  '');
in
{
  environment.systemPackages = [ homelabLogBaseline ];

  systemd.tmpfiles.rules = [
    "d ${stateDir} 0700 kay kay -"
  ];

  systemd.services.homelab-log-review = {
    description = "Daily homelab log review via Antigravity (agy) and Executor -> Matrix";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];

    unitConfig.ConditionPathExists = [
      "${repoDir}/.git"
      matrixTokenPath
    ];

    environment = {
      AGY_BIN = "${pkgs-agents.antigravity-cli}/bin/agy";
      AGY_PROJECT = "Homelab";
      AGY_MODEL = "gemini-4-neon-medium";
      AGY_TIMEOUT = "10m";
      WORK_DIR = repoDir;
      STATE_DIR = stateDir;
      BRIDGE_SEED_DIR = "/home/kay/.local/state/agy-matrix-bridge/external_threads";
      MATRIX_HOMESERVER = "http://10.1.23.12:8008";
      MATRIX_ROOM_ID = "!QSnQwyHnp4pJsqqR85ABIU4vRUoXvLq1i-S58dnZspQ";
    };

    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = repoDir;
      EnvironmentFile = matrixTokenPath;
      ExecStart = "${python}/bin/python3 ${./homelab-log-review/runner.py}";
      ExecStopPost = notifyFailure;
    };
  };

  systemd.timers.homelab-log-review = {
    description = "Daily 07:00 schedule for homelab log review";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 07:00:00";
      Persistent = true;
    };
  };
}
