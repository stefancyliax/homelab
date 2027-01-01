{ config, lib, pkgs, pkgs-agents, ... }:

let
  matrixFormat = import ./lib/matrix-format.nix { inherit pkgs; };
  python = pkgs.python3.withPackages (ps: [
    ps.cryptography
    ps.httpx
    ps.pyjwt
    ps.pytest
    ps.pyyaml
    matrixFormat
  ]);

  # Reuses the existing Matrix bot token (`@agy:matrix.home.stefancyliax.de`) for posting
  # PR/clarification/error notifications to the Homelab Matrix room.
  matrixSecretFile = ../secrets/agy-matrix-token.age;
  hasMatrixSecret = builtins.pathExists matrixSecretFile;
  matrixTokenPath =
    if hasMatrixSecret then config.age.secrets.agy-matrix-token.path else "/run/agenix/agy-matrix-token";

  # Guarded by `builtins.pathExists` so flake evaluation and Comin keep working
  # until `NixOS/secrets/gh-app-reviewer.age` is created with `agenix -e`.
  ghAppSecretFile = ../secrets/gh-app-reviewer.age;
  hasGhAppSecret = builtins.pathExists ghAppSecretFile;
  ghAppKeyPath =
    if hasGhAppSecret then
      config.age.secrets.gh-app-reviewer.path
    else
      "/run/agenix/gh-app-reviewer";

  ghHostsPath = "/home/kay/.config/gh/hosts.yml";
  repoDir = "/home/kay/workspace/homelab";
in
{
  age.secrets = lib.mkIf hasGhAppSecret {
    gh-app-reviewer = {
      file = ghAppSecretFile;
      owner = "kay";
      group = "kay";
      mode = "0400";
    };
  };

  systemd.services.agy-github-worker = {
    description = "GitHub issue-to-PR worker for Antigravity (agy)";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];

    # Skip cleanly until GitHub auth, the repo checkout, and Matrix token are provisioned.
    # Do not gate startup on `ghAppKeyPath` so the worker keeps operating before `homelab-reviewer` is provisioned.
    unitConfig.ConditionPathExists = [
      ghHostsPath
      "${repoDir}/.git"
      matrixTokenPath
    ];

    path = with pkgs; [
      bash
      coreutils
      gh
      git
      gnugrep
      gnused
      nix
    ];

    environment = {
      GITHUB_REPO = "stefancyliax/homelab";
      GITHUB_BOT_USER = "bot-stefancyliax";
      GITHUB_ALLOWED_ACTOR = "stefancyliax";
      GH_HOSTS_FILE = ghHostsPath;
      # Set the numeric GitHub App ID after creating `homelab-reviewer` on GitHub.
      GH_APP_REVIEWER_ID = "";
      GH_APP_REVIEWER_PRIVATE_KEY_FILE = ghAppKeyPath;
      REPO_DIR = repoDir;
      STATE_DIR = "/home/kay/.local/state/agy-github-worker";
      POLL_INTERVAL = "60";
      AGY_BIN = "${pkgs-agents.antigravity-cli}/bin/agy";
      BWRAP_BIN = "${pkgs.bubblewrap}/bin/bwrap";
      AGY_SPEC_MODEL = "gemini-4-neon-high";
      AGY_IMPL_MODEL = "gemini-4-neon-high";
      AGY_REVIEW_MODEL = "claude-opus-5-5-high";
      AGY_REVIEW_FALLBACK_MODEL = "gemini-4-neon-xhigh";
      MAX_FIX_LOOPS = "3";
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
