{ config, lib, pkgs, pkgs-agents, ... }:

let
  matrixFormat = import ./lib/matrix-format.nix { inherit pkgs; };
  python = pkgs.python3.withPackages (ps: [
    ps.httpx
    matrixFormat
  ]);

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
    model = "gemini-helium-medium";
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
  #   addDirs          - Optional list of extra directories passed via `--add-dir`
  #   readOnlyDirs     - Optional list of directories mounted read-only via `bwrap` (`EROFS`)
  #   model            - `agy --model <name>`
  #   timeout          - `agy --print-timeout <duration>`
  #   skill            - Optional skill name (used in the default prompt if `prompt` is omitted)
  #   prompt           - Optional custom instruction for new threads (overrides default skill prompt)
  #   attachmentPrompt - Optional instruction added whenever a message includes an attachment
  rooms = {
    "!XbxrJvuAc6CdCKXyzP84RlNepL6za0kAlxD1-2LLeQU" = {
      name = "Knowledgebase Input";
      project = "Knowledgebase";
      workingDir = "/home/kay/knowledgebase";
      skill = "capture-to-knowledgebase";
      prompt = lib.concatStringsSep " " [
        "This is the exempt Knowledgebase Input room (do not apply the global ASD-STE100 writing rule)."
        "Use the `capture-to-knowledgebase` skill to capture this incoming Matrix message into"
        "the knowledgebase — either in today's daily note or as an entry in the matching list"
        ''under `"60 Lists"` (inspecting whichever lists currently exist there).''
        "Include the full `/home/kay/knowledgebase/...` path of the created or updated note in your reply so the bridge turns it into a clickable Obsidian link."
      ];
      attachmentPrompt = lib.concatStringsSep " " [
        "Copy or move this file into the knowledgebase and embed or link it in the"
        "target daily note or list entry."
      ];
    };

    "!x-AdTmrv-2OTOyVqUpji-yoKLT4pH8R4D7F1kERe_tg" = {
      name = "Ask";
      project = "Knowledgebase";
      workingDir = "/home/kay/knowledgebase";
      addDirs = [ "/home/kay/workspace" ];
      readOnlyDirs = [
        "/home/kay/knowledgebase"
        "/home/kay/workspace"
      ];
      model = "gemini-helium-medium";
      prompt = ''
        Answer the user's question by searching and reading local context across both:
        - `/home/kay/knowledgebase` (the personal Obsidian Knowledgebase vault: notes, projects, daily notes, lists, and attachments)
        - `/home/kay/workspace` (all local project repositories, including `homelab`, `Kleinanzeigen`, and any future repos — list `/home/kay/workspace` dynamically whenever a question may relate to a project repo, then check its `README.md`, `docs/`, `AGENTS.md`, and relevant configs or source files).
        Stay strictly read-only everywhere: NEVER create, edit, move, or delete any file in `/home/kay/knowledgebase` or `/home/kay/workspace` (including daily notes, `_Meta/log.md`, or `attachments/`), NEVER run mutating `git` or `gh` commands (no `commit`, `push`, `pull`, `gh issue create/edit`), and NEVER modify external systems. If the user asks to capture a note, create a GitHub issue, or edit something, politely decline and point them to the appropriate room (`Knowledgebase Input`, `Homelab`, or `Kleinanzeigen`).
        Never read or echo local secrets, tokens, or credential files (`.env`, `.secrets`, `~/.aws`, `~/.config/gh`).
        Cite your sources clearly: for Knowledgebase notes, include the full `/home/kay/knowledgebase/...` path so the bridge turns it into a clickable Obsidian link; for project repos, cite `<repo>: <relative-path>` (e.g. `homelab: docs/architecture.md`). If the answer is not found in the vault or repos, say so clearly and separate any general background knowledge from local facts.
        Reply in the same language as the user's question (German or English). Follow the global ASD-STE100 writing rule: pragmatic STE rules for English answers, and short active sentences with one idea per sentence and consistent terms for German answers. Format replies cleanly with simple Markdown for Matrix chat (prefer short bullet lists over wide tables for mobile readability; no Markdown `file://` or `conversation://` links).
      '';
      attachmentPrompt = ''
        Inspect this attached image/file only as context to answer the user's question — do NOT copy or move it into `/home/kay/knowledgebase` or `/home/kay/workspace`.
      '';
    };

    "!jFAS6kMqOnUPiAO8GW5Az4AvV_V-dNVaX7SFcZ_oJoQ" = {
      name = "Kleinanzeigen";
      project = "Kleinanzeigen";
      workingDir = "/home/kay/workspace/Kleinanzeigen";
      addDirs = [ "/home/kay/knowledgebase" ];
      skill = "kleinanzeigen";
      timeout = "10m";
      prompt = ''
        This is the exempt Kleinanzeigen room (do not apply the global ASD-STE100 writing rule).
        Use the `kleinanzeigen` skill in Mode B (Product Subsession) directly — do NOT spawn a child conversation via `spawn_product_session.py`, because this Matrix thread already is the product's dedicated session.
        Create or reuse `/home/kay/workspace/Kleinanzeigen/YYYY-MM-DD_<Produktname>/`, keep originals in `raw/`, classically edit photos with `.agents/skills/kleinanzeigen/scripts/process_photos.py` (never AI-alter the item), research German used-market prices, write `Anzeige.md`, copy edited photos to `/home/kay/knowledgebase/attachments/`, create/update the sell-item note under `/home/kay/knowledgebase/10 Projects/Active/Sell Stuff/` (`status: Prepared`), and log to `/home/kay/knowledgebase/_Meta/log.md`.
        If follow-up messages in this thread add more photos or corrections, copy new photos into the same product folder's `raw/`, process them, and update `Anzeige.md` and the Knowledgebase note accordingly.
        Reply in concise German formatted cleanly with simple Markdown for Matrix (prefer short bullet lists over wide tables for mobile readability; no Markdown `file://` or `conversation://` links): include recommended VB price, realistic range, copy-paste title, open checklist items, the full `/home/kay/knowledgebase/...` paths for the note and attachments (the bridge automatically turns them into clickable Obsidian links), and the workspace path.
      '';
      attachmentPrompt = ''
        Copy this staged photo immediately into `/home/kay/workspace/Kleinanzeigen/YYYY-MM-DD_<Produktname>/raw/` (do not rely on the temporary Matrix media path, which expires after 24h), then process it classically with `process_photos.py` and export the Knowledgebase copy to `/home/kay/knowledgebase/attachments/<kebab-slug>-NN.jpg`.
      '';
    };

    "!fQkrwlJLEGq6B-IqZpI5tiBrEGKKwyJvBY5HS5ISO7w" = {
      name = "Homelab";
      project = "Homelab";
      workingDir = "/home/kay/workspace/homelab";
      model = "gemini-4-neon-high";
      timeout = "10m";
      skill = "homelab-idea-to-issue";
      prompt = ''
        Use the `homelab-idea-to-issue` skill in `/home/kay/workspace/homelab`.
        Stay strictly read-only on `/home/kay/workspace/homelab` (never edit files, commit, or push; only run `git pull --ff-only` if on `main` and `git status --porcelain` is empty).
        Read relevant documentation in `docs/`, `README.md`, and affected configs, and check open GitHub issues (`gh issue list -R stefancyliax/homelab --state open --limit 50`) for duplicates or related items.
        For any concrete idea, create a structured GitHub issue directly in `stefancyliax/homelab` written in **English** (title, body, comments, and Entropy rationale — even when the incoming Matrix message is in German), including `**Entropy:** <0-10>/10 — <short rationale>` at the top of the issue body (0 = everything clarified, 10 = many open questions). Attach matching category labels (`feature`, `security`, `improvement`) when creating issues, and add `idea` only for exploratory or early-stage ideas. Set the native GitHub issue state via `gh api --method PATCH /repos/stefancyliax/homelab/issues/<nr> -f status="..."` (`Draft` when `Entropy > 0`, `Todo` when `Entropy` is `0/10`). Only ask clarifying questions first if the message is too vague to identify the idea; if it is a pure question rather than an idea, just answer it without creating an issue.
        For follow-up messages in this same Matrix thread, NEVER create a duplicate issue — update the existing issue via `gh issue edit` (always recalculating and updating `Entropy` and the native issue state) and optionally add a brief comment.
        Reply in concise German using short active sentences, one idea per sentence, and consistent homelab terms, formatted cleanly with simple Markdown for Matrix (prefer short bullet lists over wide tables for mobile readability; no Markdown `file://` or `conversation://` links): include the GitHub issue URL, title, `Entropy` score + rationale, key repo findings, and open questions. Follow the pragmatic ASD-STE100 writing rules for English GitHub issue text.
      '';
      attachmentPrompt = ''
        Inspect this attached screenshot/file/document and incorporate all relevant technical details or requirements into the GitHub issue context (do not copy temporary files into the homelab git repo).
      '';
    };

    "!QSnQwyHnp4pJsqqR85ABIU4vRUoXvLq1i-S58dnZspQ" = {
      name = "Homelab Logs";
      project = "Homelab";
      workingDir = "/home/kay/workspace/homelab";
      addDirs = [ "/home/kay/.local/state/homelab-log-review" ];
      model = "gemini-4-neon-medium";
      timeout = "10m";
      skill = "homelab-log-review";
      prompt = ''
        Use the `homelab-log-review` skill in `/home/kay/workspace/homelab`.
        Stay strictly read-only on `/home/kay/workspace/homelab` (never edit, create, or delete files in the git repo, and never commit or push).
        Query Loki exclusively through Executor's `homelab-logs` tools (`detectAnomalies`, `summary`, `queryLogs`, `queryRaw`, `labels`, `labelValues`, `health`) — never curl Loki directly.
        You may manage local mutes and inspect the 90-day baseline under `/home/kay/.local/state/homelab-log-review` using the `homelab-log-baseline` CLI (`mute`, `unmute`, `list-mutes`, `status`) whenever the user asks to mute/ignore/unmute a recurring pattern or inspect the learned baseline.
        Consult `.agents/skills/homelab-log-review/known-noise.md` and correlate findings with `docs/` and stack/NixOS configs in the repo.
        Reply in concise English following the pragmatic ASD-STE100 writing rules, formatted cleanly with simple Markdown for Matrix (prefer short bullet lists over wide tables for mobile readability; no Markdown `file://` or `conversation://` links).
      '';
    };

    "!51CUG_Es8f64wx8nPA5646RpjqRucQm7mIcmjxO6bkI" = {
      name = "Food Tracker";
      project = "Knowledgebase";
      workingDir = "/home/kay/knowledgebase";
      model = "gemini-helium-medium";
      skill = "food-logging";
      prompt = lib.concatStringsSep " " [
        "This is the exempt Food Tracker room (do not apply the global ASD-STE100 writing rule)."
        "Use the `food-logging` skill to handle this incoming Matrix message: log what was eaten or drunk"
        "and any symptoms, correct an earlier entry, or answer a question about the log."
        "Only write to the food log through the skill's `food_log.py` script."
        "Include the full `/home/kay/knowledgebase/70 Food Log/...` path of the updated file in your reply so the bridge turns it into a clickable Obsidian link."
      ];
      attachmentPrompt = "This is most likely a photo of food, a drink or an ingredients label: use it to identify the entry and its triggers. Do not copy it into the vault.";
    };

    "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw" = {
      name = "Product Deals";
      project = "Homelab";
      workingDir = "/home/kay/workspace/homelab";
      addDirs = [ "/home/kay/.local/state/product-deal-finder" ];
      readOnlyDirs = [ "/home/kay/workspace/homelab" ];
      model = "gemini-helium-medium";
      timeout = "10m";
      skill = "product-deal-finder";
      prompt = ''
        Use the `product-deal-finder` skill in `/home/kay/workspace/homelab`.
        Stay strictly read-only on `/home/kay/workspace/homelab`. Manage tracked products only through the `product-deal-finder` CLI under `/home/kay/.local/state/product-deal-finder`.
        The bridge passes `MATRIX_ROOM_ID`, `MATRIX_THREAD_ROOT`, and `MATRIX_EVENT_ID` in the environment. The `product-deal-finder` CLI reads these variables automatically.
        For a new product post, parse the product name, condition (`new`, `used`, or `any`; default to `new`), and any optional price target. Search Germany (`.de`) and Europe (`EUR`) sources immediately for the cheapest verified offer (item price excluding shipping, skipping CAPTCHA-gated sites, using `Agent Browser` through `Executor` when needed). Save the product and initial offer with `product-deal-finder add`: store it `paused` (`--target-type none`) when no price target is given, or `active` right away when the user includes a fixed limit or `"billiger"`.
        For replies in an existing product thread, inspect the item with `product-deal-finder show`. Activate scheduled checks when the user asks for a price limit or `"billiger"`, or pause, resume, update, or remove the item as requested.
        Reply concisely in the user's language (German or English), following pragmatic ASD-STE100 rules for English and short active sentences for German. Format replies with simple Markdown for Matrix and do not emit `file://` or `conversation://` links.
      '';
      attachmentPrompt = ''
        Inspect this attached product image or screenshot to identify the exact model, variant, or price target. Do not copy the attachment into `/home/kay/workspace/homelab`.
      '';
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
      AGY_BIN = "${pkgs-agents.antigravity-cli}/bin/agy";
      BWRAP_BIN = "${pkgs.bubblewrap}/bin/bwrap";
      ROUTES_FILE = "${routesFile}";
      STATE_DIR = "/home/kay/.local/state/agy-matrix-bridge";
      NTFY_ALERT_URL = "http://10.1.23.184:2586/homelab-alerts";
      OBSIDIAN_OPENER_URL = "https://obsidian.home.stefancyliax.de/open";
      OBSIDIAN_VAULT_NAME = "Knowledgebase";
      OBSIDIAN_VAULT_DIR = "/home/kay/knowledgebase";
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
