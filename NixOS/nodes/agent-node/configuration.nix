{ config, lib, pkgs, pkgs-agents, ... }:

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

  mkKbService = { name, description, prompt, guardInbox ? false }: {
    inherit description;
    after = [ "network-online.target" "obsidian-sync.service" ];
    wants = [ "network-online.target" ];
    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay/knowledgebase";
      ExecStart = toString (pkgs.writeShellScript "kb-${name}" ''
        export PATH="/run/current-system/sw/bin:/home/kay/.local/bin:$PATH"
        exec ${lib.optionalString guardInbox ''${pkgs.python3}/bin/python3 ${./kb_triage_guard.py} --inbox-dir "/home/kay/knowledgebase/00 Inbox" -- ''}${pkgs-agents.antigravity-cli}/bin/agy \
          --project Knowledgebase \
          --model gemini-helium-medium \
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

  workspaceRepoSyncScript = pkgs.writeShellScript "workspace-repo-sync" ''
    set -uo pipefail
    WORKSPACE="/home/kay/workspace"
    GIT="${pkgs.git}/bin/git"

    if [ ! -d "$WORKSPACE" ]; then
      exit 0
    fi

    export PATH="/run/current-system/sw/bin:/home/kay/.local/bin:$PATH"
    export GIT_TERMINAL_PROMPT=0
    export GIT_SSH_COMMAND="${pkgs.openssh}/bin/ssh -o BatchMode=yes"

    status=0
    for repo in "$WORKSPACE"/*; do
      [ -d "$repo" ] || continue
      [ -e "$repo/.git" ] || continue

      name="$(${pkgs.coreutils}/bin/basename "$repo")"
      if ! "$GIT" -C "$repo" remote get-url origin >/dev/null 2>&1; then
        continue
      fi

      if ! "$GIT" -C "$repo" fetch origin --prune; then
        echo "workspace-repo-sync: fetch failed for $name" >&2
        status=1
        continue
      fi

      default_ref="$("$GIT" -C "$repo" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)"
      if [ -n "$default_ref" ]; then
        default_branch="''${default_ref#origin/}"
      elif "$GIT" -C "$repo" show-ref --verify --quiet refs/remotes/origin/main; then
        default_branch="main"
      elif "$GIT" -C "$repo" show-ref --verify --quiet refs/remotes/origin/master; then
        default_branch="master"
      else
        continue
      fi

      branch="$("$GIT" -C "$repo" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
      if [ "$branch" != "$default_branch" ]; then
        continue
      fi

      if [ -n "$("$GIT" -C "$repo" status --porcelain)" ]; then
        continue
      fi

      if ! "$GIT" -C "$repo" merge --ff-only "origin/$default_branch"; then
        echo "workspace-repo-sync: could not fast-forward $name ($default_branch); skipping" >&2
      fi
    done

    exit "$status"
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
  # Hermes and Antigravity both run as kay, so they share the workspace
  # checkouts (~/workspace), the Obsidian vault and the credentials in kay's home. stefan
  # stays the admin account; kay gets neither sudo nor docker, only what the agents need.
  # kay's primary group is its own private group `kay`, with no other members.
  users.groups.kay = { };
  users.users.kay = {
    isNormalUser = true;
    description = "Agents (Hermes, Antigravity)";
    group = "kay";
    home = "/home/kay";
    hashedPassword = "!";
    # Direct SSH access as kay with its dedicated key (separate from stefan's admin key)
    openssh.authorizedKeys.keys = [
      "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEv48jeL9NhGVJcl+39fzcX4yfbjX3j192n/JDPFDddB kay@agent-node"
    ];
    # User manager without a login: Hermes' gateway (a systemd user service) and cron, and
    # the agents' long-running processes
    linger = true;
  };

  # ── SSH access to all NixOS nodes ───────────────────────────────────────────────────
  # Grants kay direct SSH access to all NixOS nodes as `agent` with pinned known_hosts,
  # host aliases, and an Agenix-decrypted Ed25519 key (NixOS/modules/node-ssh-access.nix).
  homelab.sshClient = {
    enable = true;
    localUser = "kay";
    localGroup = "kay";
    targetUser = "agent";
    secretName = "agent-node-ssh-key";
  };

  # ── Hermes ──────────────────────────────────────────────────────────────────────────
  # Not in this config: Hermes is installed upstream as kay (scripts/install.sh, into
  # ~/.hermes) and manages itself, so `hermes plugins install` can add plugins with their
  # own Python dependencies and `hermes update` works. Its gateway runs as kay's systemd
  # user service (`hermes gateway install`), kept alive by linger. Its uv-managed Python
  # needs nix-ld, which modules/hermes.nix enables.

  # ── Antigravity (agy) & local user tools ────────────────────────────────────────────
  # Antigravity (`agy`) comes declaratively from `pkgs-agents.antigravity-cli` and runs
  # Remote Control as a NixOS systemd service (`agy-remote-control.service`).
  # Keep `~/.local/bin` on PATH for Hermes and `uv` user tools.
  environment.localBinInPath = true;

  services.agy-remote-control = {
    enable = true;
    user = "kay";
    extraPath = [ "/home/kay/.local" ];
  };

  # ── Agent tooling ───────────────────────────────────────────────────────────────────
  # The dev tools for the agents (nix-ld, node, python, ...) come from modules/hermes.nix.
  # Both packages come from the `nixpkgs-agents` input (`nixos-unstable`).
  # Bump with `nix flake update nixpkgs-agents`.
  environment.systemPackages = [
    pkgs-agents.antigravity-cli
    pkgs-agents.obsidian-headless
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
      ExecStart = "${pkgs-agents.obsidian-headless}/bin/ob sync --path /home/kay/knowledgebase --continuous";
      Restart = "on-failure";
      RestartSec = 30;
    };
  };

  # ── Knowledgebase daily note creation ──────────────────────────────────────────────
  # Creates today's minimal daily note (`50 Daily Notes/YYYY-MM-DD.md`) right after
  # midnight using a deterministic Python script (no LLM). Skips silently when the note
  # already exists; failures alert ntfy (homelab-alerts).
  systemd.services.kb-create-daily-note = {
    description = "Knowledgebase: create today's daily note";
    after = [ "obsidian-sync.service" ];
    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay";
      ExecStart = "${pkgs.python3}/bin/python3 ${./kb_create_daily_note.py} --vault /home/kay/knowledgebase";
      ExecStopPost = kbNotifyFailure "create-daily-note";
    };
  };
  systemd.timers.kb-create-daily-note = {
    description = "Schedule for Knowledgebase: create today's daily note";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "*-*-* 00:01:00";
      Persistent = true;
    };
  };

  # ── Knowledgebase maintenance timers ────────────────────────────────────────────────
  # Scheduled agy -p runs as kay in /home/kay/knowledgebase (requires the `Knowledgebase`
  # project to be registered in agy; skills live in _Meta/Skills/ so Obsidian Sync
  # replicates them and are symlinked into ~/knowledgebase/.agents/skills below).
  # kb-triage-daily-notes (02:00) and kb-enrich-my-inbox (03:00) stay separate timers;
  # triage creates unenriched stubs only, enforced both via prompt instructions and a
  # deterministic post-triage guard (kb_triage_guard.py) that resets any premature
  # `enriched: true` -> `enriched: false` on newly created `00 Inbox/` notes.
  # Output goes to journald -> Loki; failures alert ntfy (homelab-alerts).
  systemd.services.kb-triage-daily-notes = mkKbService {
    name = "triage-daily-notes";
    description = "Knowledgebase: triage daily notes and sanitize inbox";
    guardInbox = true;
    prompt = lib.concatStringsSep " " [
      "This is an exempt kb-* vault job (do not apply the global ASD-STE100 writing rule)."
      "Triage yesterday's daily note and any unprocessed items in today's or other recent daily notes in 50 Daily Notes/"
      "using the daily-notes-triage skill"
      "(today's daily note is pre-created at 00:01 and may still be empty, so always inspect yesterday's daily note)."
      "For every newly created note in 00 Inbox/, create only a minimal unenriched stub with enriched: false"
      "(NEVER set enriched: true, and do not copy enriched: true from existing inbox notes)."
      "Do not perform deep enrichment, add ## Content / Clippings, or download product images —"
      "leave all enrichment and product image downloads strictly to kb-enrich-my-inbox."
      "After triaging, run python3 _Meta/Scripts/sanitize_inbox.py."
    ];
  };
  systemd.timers.kb-triage-daily-notes =
    mkKbTimer "Knowledgebase: triage daily notes" "*-*-* 02:00:00";

  systemd.services.kb-enrich-my-inbox = mkKbService {
    name = "enrich-my-inbox";
    description = "Knowledgebase: enrich new inbox items";
    prompt = lib.concatStringsSep " " [
      "This is an exempt kb-* vault job (do not apply the global ASD-STE100 writing rule)."
      "Enrich unenriched items in 00 Inbox/ (processed: false and enriched not true) using the inbox-enricher skill."
      "For physical products, also apply the product-enricher skill to download 1-3 product photos locally"
      "via python3 _Meta/Scripts/download_image.py and embed them (plus set the cover property per vault conventions)."
      "Always keep processed: false and set enriched: true only after enrichment is complete."
    ];
  };
  systemd.timers.kb-enrich-my-inbox =
    mkKbTimer "Knowledgebase: enrich new inbox items" "*-*-* 03:00:00";

  systemd.services.kb-vault-health-check = mkKbService {
    name = "vault-health-check";
    description = "Knowledgebase: weekly vault health check";
    prompt = "This is an exempt kb-* vault job (do not apply the global ASD-STE100 writing rule). Run vault health check";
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

  # ── Workspace read-only-safe Git sync ───────────────────────────────────────────────
  # Keeps all clean Git repos under /home/kay/workspace/* up to date with their origin
  # default branch for read-only Matrix rooms without touching uncommitted edits or feature branches.
  systemd.services.workspace-repo-sync = {
    description = "Fast-forward clean Git repositories under /home/kay/workspace/*";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];
    unitConfig.ConditionPathExists = "/home/kay/workspace";
    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = "/home/kay/workspace";
      ExecStart = toString workspaceRepoSyncScript;
    };
  };
  systemd.timers.workspace-repo-sync = {
    description = "Periodic fetch/fast-forward for Git repositories under /home/kay/workspace/*";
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
  # Deploy the global ASD-STE100 writing rule into ~/.gemini/config/rules/ for all agy runs.
  # Obsidian Sync ignores dotfolders (.agents/), so vault skills live in _Meta/Skills/
  # (synced by Obsidian Sync) and are declaratively symlinked into .agents/skills here.
  systemd.tmpfiles.rules = [
    "d /home/kay/.aws 0700 kay kay -"
    "d /home/kay/.config 0700 kay kay -"
    "d /home/kay/.config/gh 0700 kay kay -"
    "d /home/kay/.gemini 0755 kay kay -"
    "d /home/kay/.gemini/config 0755 kay kay -"
    "d /home/kay/.gemini/config/rules 0755 kay kay -"
    "L+ /home/kay/.gemini/config/rules/asd-ste100.md - - - - ${./agy-rules/asd-ste100.md}"
    "d /home/kay/workspace 0755 kay kay -"
    "z /home/kay/workspace 0755 kay kay -"
    "d /home/kay/knowledgebase 0755 kay kay -"
    "d /home/kay/knowledgebase/.agents 0755 kay kay -"
    "L+ /home/kay/knowledgebase/.agents/skills - - - - ../_Meta/Skills"
  ];
}
