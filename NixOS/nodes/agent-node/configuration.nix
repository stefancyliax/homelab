{ config, lib, pkgs, pkgs-claude, ... }:

let
  # Notify ntfy on failure of a scheduled knowledgebase agent run.
  kbNotifyFailure = name: toString (pkgs.writeShellScript "kb-${name}-notify" ''
    if [ "$SERVICE_RESULT" != success ]; then
      ${pkgs.curl}/bin/curl -s --max-time 10 \
        -H "Title: Knowledgebase job failed: ${name}" \
        -H "Tags: x" \
        -H "Priority: high" \
        -d "${config.networking.hostName}: kb-${name}.service ended with $SERVICE_RESULT (exit $EXIT_STATUS). Check Grafana Loki or journalctl -u kb-${name}.service." \
        http://10.1.23.184:2586/homelab-alerts || true
    fi
  '');

  mkKbService = { name, description, prompt }: {
    inherit description;
    after = [ "network-online.target" "obsidian-sync.service" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay/knowledgebase";
      ExecStart = toString (pkgs.writeShellScript "kb-${name}" ''
        export PATH="/home/kay/.local/bin:/run/current-system/sw/bin:$PATH"
        exec /home/kay/.local/bin/agy \
          --project Knowledgebase \
          --model gemini-4-hydrogen-medium \
          --dangerously-skip-permissions \
          --print-timeout 15m \
          -p ${lib.escapeShellArg prompt}
      '');
      ExecStopPost = kbNotifyFailure name;
    };
  };

  mkKbTimer = description: onCalendar: {
    description = "Schedule for ${description}";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = onCalendar;
    };
  };

  # Guarded by `pathExists` + `ConditionPathExists` so flake evaluation and Comin keep working
  # until `NixOS/secrets/kb-backup-deploy-key.age` is created with `agenix -e`.
  kbBackupKeySecret = ../../secrets/kb-backup-deploy-key.age;
  hasKbBackupKey = builtins.pathExists kbBackupKeySecret;
  kbBackupKeyPath =
    if hasKbBackupKey then
      config.age.secrets.kb-backup-deploy-key.path
    else
      "/run/agenix/kb-backup-deploy-key";

  kayGhHostsSecret = ../../secrets/kay-gh-hosts.age;
  hasKayGhHosts = builtins.pathExists kayGhHostsSecret;
  kayGhHostsPath = "/home/kay/.config/gh/hosts.yml";

  homelabRepoSyncScript = pkgs.writeShellScript "homelab-repo-sync" ''
    set -euo pipefail
    REPO="/home/kay/workspace/homelab"
    GIT="${pkgs.git}/bin/git"

    if [ ! -d "$REPO/.git" ]; then
      exit 0
    fi

    export PATH="/run/current-system/sw/bin:$PATH"
    "$GIT" -C "$REPO" fetch origin --prune

    BRANCH="$("$GIT" -C "$REPO" rev-parse --abbrev-ref HEAD)"
    if [ "$BRANCH" = "main" ] && [ -z "$("$GIT" -C "$REPO" status --porcelain)" ]; then
      "$GIT" -C "$REPO" merge --ff-only origin/main
    fi
  '';

  githubKnownHosts = pkgs.writeText "github-known-hosts" ''
    github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
  '';

  kbGitBackupScript = pkgs.writeShellScript "kb-git-backup" ''
    set -euo pipefail

    VAULT="/home/kay/knowledgebase"
    STATE_DIR="/home/kay/.local/state/kb-git-backup"
    REPO="$STATE_DIR/repo"
    REMOTE="git@github.com:stefancyliax/knowledgebase.git"

    # Guard against pushing an empty vault if obsidian-sync hasn't populated it yet
    if [ ! -f "$VAULT/AGENTS.md" ]; then
      echo "Vault check failed: $VAULT/AGENTS.md is missing; aborting backup." >&2
      exit 1
    fi

    export GIT_SSH_COMMAND="${pkgs.openssh}/bin/ssh -i ${kbBackupKeyPath} -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${githubKnownHosts}"
    GIT="${pkgs.git}/bin/git"

    ${pkgs.coreutils}/bin/mkdir -p "$STATE_DIR"
    if [ ! -d "$REPO/.git" ]; then
      "$GIT" clone --branch main "$REMOTE" "$REPO"
    fi

    "$GIT" -C "$REPO" fetch origin main
    "$GIT" -C "$REPO" reset --hard origin/main
    "$GIT" -C "$REPO" clean -fd

    "$GIT" -C "$REPO" config user.name "stefancyliax (agent-node)"
    "$GIT" -C "$REPO" config user.email "agent-node@home.stefancyliax.de"
    "$GIT" -C "$REPO" config core.fileMode false

    # Mirror vault content read-only into the backup clone while preserving dotfiles
    # (.obsidian/, .gitignore, .agents/) that obsidian-sync does not replicate to agent-node.
    ${pkgs.rsync}/bin/rsync -a --delete \
      --exclude='.git/' \
      --exclude='.obsidian/' \
      --exclude='.agents/' \
      --exclude='.claude/' \
      --exclude='.gitignore' \
      --exclude='.DS_Store' \
      --exclude='__pycache__/' \
      --exclude='*.py[cod]' \
      "$VAULT/" "$REPO/"

    "$GIT" -C "$REPO" add -A
    if "$GIT" -C "$REPO" diff --cached --quiet; then
      echo "No changes to back up."
      exit 0
    fi

    TODAY="$(${pkgs.coreutils}/bin/date +%Y-%m-%d)"
    "$GIT" -C "$REPO" commit -m "backup $TODAY"
    "$GIT" -C "$REPO" push origin main
  '';
in
{
  imports = [
    ../../common.nix
    ./hardware-configuration.nix
  ];

  # Bootloader (OVMF/UEFI)
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = true;

  networking.hostName = "agent-node";

  # No doc outputs in the system profile. Headless VM, nobody reads them here, and the
  # python311 from modules/hermes.nix pulls python3.11-doc, which isn't in the binary cache
  # and whose Sphinx build fails on 26.05 (docutils 0.22).
  documentation.doc.enable = false;

  # ── kay: the agents' shared user ────────────────────────────────────────────────────
  # Hermes, Claude Code and Antigravity all run as kay, so they share the workspace
  # checkouts (~/workspace), the Obsidian vault and the credentials in kay's home. stefan
  # stays the admin account; kay gets neither sudo nor docker, only what the agents need.
  # kay's primary group is its own private group `kay`, with no other members.
  users.groups.kay = { };
  users.users.kay = {
    isNormalUser = true;
    description = "Agents (Hermes, Claude Code, Antigravity)";
    group = "kay";
    home = "/home/kay";
    hashedPassword = "!";
    # The herdr desktop app connects to the node over SSH as kay, with its own key (not
    # stefan's, which would also open the admin account with its passwordless sudo)
    openssh.authorizedKeys.keys = [
      "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEv48jeL9NhGVJcl+39fzcX4yfbjX3j192n/JDPFDddB herdr → kay@agent-node"
    ];
    # User manager without a login: Hermes' gateway (a systemd user service) and cron, and
    # the agents' long-running processes
    linger = true;
  };

  # ── Hermes ──────────────────────────────────────────────────────────────────────────
  # Not in this config: Hermes is installed upstream as kay (scripts/install.sh, into
  # ~/.hermes) and manages itself, so `hermes plugins install` can add plugins with their
  # own Python dependencies and `hermes update` works. Its gateway runs as kay's systemd
  # user service (`hermes gateway install`), kept alive by linger. Its uv-managed Python
  # needs nix-ld, which modules/hermes.nix enables.

  # ── Antigravity (agy) ───────────────────────────────────────────────────────────────
  # Not in this config: installed upstream as kay
  # (`curl -fsSL https://antigravity.google/cli/install.sh | bash`, into ~/.local/bin/agy)
  # so its built-in background auto-updater keeps it current without waiting on
  # nixpkgs-claude. Its prebuilt binary runs through nix-ld (modules/hermes.nix).
  environment.localBinInPath = true;

  # ── Agent tooling ───────────────────────────────────────────────────────────────────
  # The dev tools for the agents (nix-ld, node, python, ...) come from modules/hermes.nix.
  # Claude Code comes from its own nixos-unstable input (nixpkgs-claude): it ships new
  # versions far more often than the stable channel picks them up, and can't self-update
  # from the Nix store. Bump with `nix flake update nixpkgs-claude`.
  # No herdr package: the herdr desktop app brings its own backend (herdr-core).
  environment.systemPackages = [
    pkgs-claude.claude-code
    # Obsidian Sync without the desktop app (`ob` CLI). Only in nixos-unstable so far,
    # so it comes from nixpkgs-claude too.
    pkgs-claude.obsidian-headless
  ];

  # ── Obsidian vault ──────────────────────────────────────────────────────────────────
  # Keeps /home/kay/knowledgebase in sync with the "Knowledgebase" vault, both ways, so
  # notes the agents write go back to the other devices. Set up once as kay with:
  #   ob login
  #   ob sync-setup --vault Knowledgebase --path ~/knowledgebase --device-name agent-node
  #   ob sync-config --path ~/knowledgebase --file-types image,audio,video,pdf,unsupported
  # (`unsupported` is needed so _Meta/Scripts/*.py and other non-media files sync too.)
  # ob keeps the login and the vault link in kay's home.
  systemd.services.obsidian-sync = {
    description = "Obsidian Sync for kay's knowledgebase vault";
    wantedBy = [ "multi-user.target" ];
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay/knowledgebase";
      ExecStart = "${pkgs-claude.obsidian-headless}/bin/ob sync --path /home/kay/knowledgebase --continuous";
      Restart = "on-failure";
      RestartSec = 30;
    };
  };

  # ── Knowledgebase maintenance timers ────────────────────────────────────────────────
  # Scheduled agy -p runs as kay in /home/kay/knowledgebase (requires the `Knowledgebase`
  # project to be registered in agy; skills live in _Meta/Skills/ so Obsidian Sync
  # replicates them and are symlinked into ~/knowledgebase/.agents/skills below).
  # Output goes to journald -> Loki; failures alert ntfy (homelab-alerts).
  systemd.services.kb-triage-daily-notes = mkKbService {
    name = "triage-daily-notes";
    description = "Knowledgebase: triage daily notes and sanitize inbox";
    prompt = "Triage daily notes and after this run the sanitize inbox script";
  };
  systemd.timers.kb-triage-daily-notes =
    mkKbTimer "Knowledgebase: triage daily notes" "*-*-* 02:00:00";

  systemd.services.kb-enrich-my-inbox = mkKbService {
    name = "enrich-my-inbox";
    description = "Knowledgebase: enrich new inbox items";
    prompt = "Enrich the new items in my inbox";
  };
  systemd.timers.kb-enrich-my-inbox =
    mkKbTimer "Knowledgebase: enrich new inbox items" "*-*-* 03:00:00";

  systemd.services.kb-vault-health-check = mkKbService {
    name = "vault-health-check";
    description = "Knowledgebase: weekly vault health check";
    prompt = "Run vault health check";
  };
  systemd.timers.kb-vault-health-check =
    mkKbTimer "Knowledgebase: weekly vault health check" "Sun *-*-* 06:00:00";

  # ── Knowledgebase daily Git backup ──────────────────────────────────────────────────
  # Replaces the Mac Obsidian Git plugin's daily push. Mirrors /home/kay/knowledgebase into a
  # dedicated clone under ~/.local/state/kb-git-backup/repo (preserving .obsidian/ and
  # .gitignore on GitHub) and pushes `backup YYYY-MM-DD` at 04:00, after the 02:00/03:00 jobs.
  systemd.services.kb-git-backup = {
    description = "Knowledgebase: daily Git backup to GitHub";
    after = [ "network-online.target" "obsidian-sync.service" ];
    wants = [ "network-online.target" ];
    unitConfig.ConditionPathExists = kbBackupKeyPath;
    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay";
      ExecStart = toString kbGitBackupScript;
      ExecStopPost = kbNotifyFailure "git-backup";
    };
  };
  systemd.timers.kb-git-backup =
    mkKbTimer "Knowledgebase: daily Git backup" "*-*-* 04:00:00";

  # ── Homelab workspace read-only-safe sync ───────────────────────────────────────────
  # Keeps /home/kay/workspace/homelab up to date with origin/main for the read-only Matrix
  # idea room without ever touching uncommitted edits or feature branches.
  systemd.services.homelab-repo-sync = {
    description = "Fast-forward /home/kay/workspace/homelab when clean on main";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    unitConfig.ConditionPathExists = [
      "/home/kay/workspace/homelab/.git"
      kayGhHostsPath
    ];
    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay/workspace/homelab";
      ExecStart = toString homelabRepoSyncScript;
    };
  };
  systemd.timers.homelab-repo-sync = {
    description = "Periodic fetch/fast-forward for /home/kay/workspace/homelab";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "2m";
      OnUnitActiveSec = "15m";
    };
  };

  # Garage S3 write key for the `artifacts` bucket: an AWS credentials file with a
  # [garage] profile, which is where the publish-s3 skill looks for it
  age.secrets = {
    garage-agent-node-key = {
      file = ../../secrets/garage-agent-node-key.age;
      path = "/home/kay/.aws/credentials";
      owner = "kay";
      group = "kay";
    };
  } // lib.optionalAttrs hasKbBackupKey {
    kb-backup-deploy-key = {
      file = kbBackupKeySecret;
      owner = "kay";
      group = "kay";
      mode = "0400";
    };
  } // lib.optionalAttrs hasKayGhHosts {
    kay-gh-hosts = {
      file = kayGhHostsSecret;
      path = kayGhHostsPath;
      owner = "kay";
      group = "kay";
      mode = "0400";
    };
  };

  # Agenix creates ~/.aws and ~/.config/gh as root; hand them (and ~/workspace) to kay.
  # Obsidian Sync ignores dotfolders (.agents/), so vault skills live in _Meta/Skills/
  # (synced by Obsidian Sync) and are declaratively symlinked into .agents/skills here.
  systemd.tmpfiles.rules = [
    "d /home/kay/.aws 0700 kay kay -"
    "d /home/kay/.config 0700 kay kay -"
    "d /home/kay/.config/gh 0700 kay kay -"
    "d /home/kay/workspace 0755 kay kay -"
    "z /home/kay/workspace 0755 kay kay -"
    "d /home/kay/knowledgebase 0755 kay kay -"
    "d /home/kay/knowledgebase/.agents 0755 kay kay -"
    "L+ /home/kay/knowledgebase/.agents/skills - - - - ../_Meta/Skills"
  ];
}
