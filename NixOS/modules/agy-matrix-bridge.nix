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

  defaults = {
    project = "Knowledgebase";
    workingDir = "/home/kay/knowledgebase";
    model = "gemini-4-hydrogen-medium";
    timeout = "5m";
  };

  # Matrix Room ID -> Antigravity route.
  # Only rooms listed here are processed; messages in other rooms are ignored.
  # Inviting @agy to a new unencrypted room makes it join and post the room's
  # internal ID once so it can be added below.
  #
  # Per-room fields (unset project/workingDir/model/timeout inherit from `defaults`):
  #   name             - Label shown in logs and alerts (optional)
  #   project          - `agy --project <name>` (set to null to omit `--project`)
  #   workingDir       - Working directory for `agy`
  #   model            - `agy --model <name>`
  #   timeout          - `agy --print-timeout <duration>`
  #   skill            - Optional skill name (used in the default prompt if `prompt` is omitted)
  #   prompt           - Optional custom instruction for new threads (overrides default skill prompt)
  #   attachmentPrompt - Optional instruction added when a new message includes an attachment
  rooms = {
    "!XbxrJvuAc6CdCKXyzP84RlNepL6za0kAlxD1-2LLeQU" = {
      name = "Knowledgebase Input";
      project = "Knowledgebase";
      workingDir = "/home/kay/knowledgebase";
      skill = "capture-to-knowledgebase";
      prompt = lib.concatStringsSep " " [
        "Use the `capture-to-knowledgebase` skill to capture this incoming Matrix message into"
        "the knowledgebase — either in today's daily note or as an entry in the matching list"
        ''under `"60 Lists"` (inspecting whichever lists currently exist there).''
      ];
      attachmentPrompt = lib.concatStringsSep " " [
        "Copy or move this file into the knowledgebase and embed or link it in the"
        "target daily note or list entry."
      ];
    };
  };

  routesFile = pkgs.writeText "agy-matrix-bridge-routes.json" (
    builtins.toJSON {
      inherit defaults rooms;
    }
  );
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
    description = "Matrix bridge for Antigravity (agy)";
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
      ROUTES_FILE = "${routesFile}";
      STATE_DIR = "/home/kay/.local/state/agy-matrix-bridge";
      NTFY_ALERT_URL = "http://10.1.23.184:2586/homelab-alerts";
    };

    serviceConfig = {
      Type = "simple";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay";
      EnvironmentFile = tokenPath;
      ExecStart = "${python}/bin/python3 ${./agy-matrix-bridge/bridge.py}";
      Restart = "always";
      RestartSec = 5;
    };
  };
}
