{ config, lib, pkgs, pkgs-agents, ... }:

let
  matrixFormat = import ./lib/matrix-format.nix { inherit pkgs; };
  python = pkgs.python3.withPackages (ps: [
    ps.httpx
    ps.pyyaml
    matrixFormat
  ]);

  # Reuses the existing Matrix bot token (`@agy:matrix.home.stefancyliax.de`) for posting
  # weekly flake update PR summaries to the Homelab Matrix room.
  matrixSecretFile = ../secrets/agy-matrix-token.age;
  hasMatrixSecret = builtins.pathExists matrixSecretFile;
  matrixTokenPath =
    if hasMatrixSecret then config.age.secrets.agy-matrix-token.path else "/run/agenix/agy-matrix-token";

  ghHostsPath = "/home/kay/.config/gh/hosts.yml";
  repoDir = "/home/kay/workspace/homelab";
  stateDir = "/home/kay/.local/state/nixos-flake-updater";

  notifyFailure = toString (pkgs.writeShellScript "nixos-flake-updater-notify" ''
    if [ "$SERVICE_RESULT" != success ]; then
      ${pkgs.curl}/bin/curl -s --max-time 10 \
        -H "Title: Weekly NixOS flake update failed" \
        -H "Tags: x" \
        -H "Priority: high" \
        -d "${config.networking.hostName}: nixos-flake-updater.service ended with $SERVICE_RESULT (exit $EXIT_STATUS). Check Grafana Loki or journalctl -u nixos-flake-updater.service." \
        http://10.1.23.184:2586/homelab-alerts || true
    fi
  '');
in
{
  systemd.tmpfiles.rules = [
    "d ${stateDir} 0700 kay kay -"
  ];

  systemd.services.nixos-flake-updater = {
    description = "Weekly NixOS flake update, breaking-change analysis, and PR automation";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];

    # Skip cleanly until GitHub auth, the repo checkout, and Matrix token are provisioned.
    unitConfig.ConditionPathExists = [
      ghHostsPath
      "${repoDir}/.git"
      matrixTokenPath
    ];

    path = with pkgs; [
      bash
      coreutils
      curl
      gh
      git
      gnugrep
      gnused
      jq
      nix
    ];

    environment = {
      GITHUB_REPO = "stefancyliax/homelab";
      GITHUB_BOT_USER = "bot-stefancyliax";
      PR_BRANCH = "chore/flake-update";
      BASE_BRANCH = "main";
      GH_HOSTS_FILE = ghHostsPath;
      REPO_DIR = repoDir;
      STATE_DIR = stateDir;
      AGY_BIN = "${pkgs-agents.antigravity-cli}/bin/agy";
      AGY_MODEL = "gemini-4-neon-high";
      AGY_TIMEOUT = "15m";
      AGY_CANARY_TIMEOUT = "25m";
      CANARY_ENABLED = "true";
      CANARY_BRANCH = "testing-canary-node";
      CANARY_MAX_FIX_ATTEMPTS = "2";
      CI_CHECK_NAME = "check";
      CI_WAIT_TIMEOUT_SECONDS = "900";
      MATRIX_HOMESERVER = "http://10.1.23.12:8008";
      MATRIX_ROOM_ID = "!fQkrwlJLEGq6B-IqZpI5tiBrEGKKwyJvBY5HS5ISO7w";
    };

    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay";
      EnvironmentFile = matrixTokenPath;
      ExecStart = "${python}/bin/python3 ${./nixos-flake-updater/updater.py}";
      ExecStopPost = notifyFailure;
    };
  };

  systemd.timers.nixos-flake-updater = {
    description = "Weekly schedule for NixOS flake update PR automation";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "Sun *-*-* 08:00:00";
      Persistent = true;
    };
  };
}
