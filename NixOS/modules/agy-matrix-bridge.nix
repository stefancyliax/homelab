{ config, lib, pkgs, ... }:

let
  python = pkgs.python3.withPackages (ps: [ ps.httpx ]);

  # Agenix secret holding `MATRIX_ACCESS_TOKEN=<token>` for `@agy:matrix.home.stefancyliax.de`.
  # Guarded by `pathExists` + `ConditionPathExists` so flake evaluation and Comin keep working
  # until the secret has been created with `agenix -e secrets/agy-matrix-token.age`.
  secretFile = ../secrets/agy-matrix-token.age;
  hasSecret = builtins.pathExists secretFile;
  tokenPath =
    if hasSecret then config.age.secrets.agy-matrix-token.path else "/run/agenix/agy-matrix-token";
in
{
  age.secrets = lib.mkIf hasSecret {
    agy-matrix-token = {
      file = secretFile;
      owner = "kay";
      group = "kay";
      mode = "0400";
    };
  };

  systemd.services.agy-matrix-bridge = {
    description = "Matrix capture bridge for Antigravity (agy)";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-online.target" "obsidian-sync.service" ];
    wants = [ "network-online.target" ];

    # Skip cleanly until the Agenix token file is provisioned and deployed.
    unitConfig.ConditionPathExists = tokenPath;

    environment = {
      MATRIX_HOMESERVER = "http://10.1.23.12:8008";
      MATRIX_ALLOWED_USER = "@stefan:matrix.home.stefancyliax.de";
      SPEACHES_URL = "http://10.1.23.12:8000/v1/audio/transcriptions";
      SPEACHES_MODEL = "deepdml/faster-whisper-large-v3-turbo-ct2";
      AGY_BIN = "/home/kay/.local/bin/agy";
      AGY_PROJECT = "Knowledgebase";
      AGY_MODEL = "gemini-4-hydrogen-medium";
      AGY_TIMEOUT = "5m";
      CAPTURE_SKILL = "capture-to-knowledgebase";
      VAULT_DIR = "/home/kay/knowledgebase";
      STATE_DIR = "/home/kay/.local/state/agy-matrix-bridge";
      NTFY_ALERT_URL = "http://10.1.23.184:2586/homelab-alerts";
    };

    serviceConfig = {
      Type = "simple";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay/knowledgebase";
      EnvironmentFile = tokenPath;
      ExecStart = "${python}/bin/python3 ${./agy-matrix-bridge/bridge.py}";
      Restart = "always";
      RestartSec = 5;
    };
  };
}
