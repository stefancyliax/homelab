{ config, lib, pkgs, pkgs-agents, ... }:

let
  matrixFormat = import ./lib/matrix-format.nix { inherit pkgs; };
  python = pkgs.python3.withPackages (ps: [
    ps.httpx
    ps.pyyaml
    matrixFormat
  ]);

  # Reuses the existing Matrix bot token (`@agy:matrix.home.stefancyliax.de`) for posting
  # PR/clarification/error notifications to the Homelab Matrix room.
  matrixSecretFile = ../secrets/agy-matrix-token.age;
  hasMatrixSecret = builtins.pathExists matrixSecretFile;
  matrixTokenPath =
    if hasMatrixSecret then config.age.secrets.agy-matrix-token.path else "/run/agenix/agy-matrix-token";

  ghHostsPath = "/home/kay/.config/gh/hosts.yml";
  repoDir = "/home/kay/workspace/homelab";
in
{
  systemd.services.agy-github-worker = {
    description = "GitHub issue-to-PR worker for Antigravity (agy)";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];

    # Skip cleanly until GitHub auth, the repo checkout, and Matrix token are provisioned.
    unitConfig.ConditionPathExists = [
      ghHostsPath
      "${repoDir}/.git"
      matrixTokenPath
    ];

    environment = {
      GITHUB_REPO = "stefancyliax/homelab";
      GITHUB_BOT_USER = "bot-stefancyliax";
      GITHUB_ALLOWED_ACTOR = "stefancyliax";
      GH_HOSTS_FILE = ghHostsPath;
      REPO_DIR = repoDir;
      STATE_DIR = "/home/kay/.local/state/agy-github-worker";
      POLL_INTERVAL = "60";
      AGY_BIN = "${pkgs-agents.antigravity-cli}/bin/agy";
      BWRAP_BIN = "${pkgs.bubblewrap}/bin/bwrap";
      AGY_MODEL = "gemini-4-neon-high";
      AGY_TIMEOUT = "20m";
      MATRIX_HOMESERVER = "http://10.1.23.12:8008";
      MATRIX_ROOM_ID = "!fQkrwlJLEGq6B-IqZpI5tiBrEGKKwyJvBY5HS5ISO7w";
    };

    serviceConfig = {
      Type = "simple";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay";
      EnvironmentFile = matrixTokenPath;
      ExecStart = "${python}/bin/python3 ${./agy-github-worker/worker.py}";
      Restart = "always";
      RestartSec = 10;
    };
  };
}
