{ config, lib, pkgs, pkgs-agents, ... }:

let
  # Guarded by `pathExists` so flake evaluation and Comin keep working until
  # `NixOS/secrets/dev-gh-hosts.age` is created with `agenix -e`.
  devGhHostsSecret = ../../secrets/dev-gh-hosts.age;
  hasDevGhHosts = builtins.pathExists devGhHostsSecret;
  devGhHostsPath = "/home/stefan/.config/gh/hosts.yml";

  # Declarative Open VSX extension not packaged in nixpkgs.
  gitWorktreeManager = pkgs.vscode-utils.buildVscodeExtension {
    pname = "jackiotyu-git-worktree-manager";
    version = "3.34.2";
    vscodeExtPublisher = "jackiotyu";
    vscodeExtName = "git-worktree-manager";
    vscodeExtUniqueId = "jackiotyu.git-worktree-manager";
    src = pkgs.fetchurl {
      url = "https://open-vsx.org/api/jackiotyu/git-worktree-manager/3.34.2/file/jackiotyu.git-worktree-manager-3.34.2.vsix";
      sha256 = "ad912f307f3b9b91a00920cce7ab85aa3c16fa4098e389daaa6a94438b6bf0f7";
    };
  };

  codeServerExtensions = [
    pkgs.vscode-extensions.eamodio.gitlens
    pkgs.vscode-extensions.mhutchie.git-graph
    gitWorktreeManager
  ];

  codeServerExtensionsJson = pkgs.writeTextFile {
    name = "code-server-extensions-json";
    destination = "/share/vscode/extensions/extensions.json";
    text = pkgs.vscode-utils.toExtensionJson codeServerExtensions;
  };

  codeServerExtensionsDir = pkgs.buildEnv {
    name = "code-server-extensions";
    paths = codeServerExtensions ++ [ codeServerExtensionsJson ];
  };
in
{
  imports = [
    ../../common.nix
    ./hardware-configuration.nix
  ];

  # Bootloader (OVMF/UEFI)
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = true;

  networking.hostName = "dev-node";

  # No doc outputs in the system profile. Headless VM, and python311 from modules/hermes.nix
  # pulls python3.11-doc, which is not in the binary cache and fails to build on 26.05.
  documentation.doc.enable = false;

  # Required by pkgs.vscode-extensions.mhutchie.git-graph.
  nixpkgs.config.allowUnfree = true;

  # Keep stefan's systemd user manager running without a login for user background processes.
  users.users.stefan.linger = true;

  # ── SSH access to all NixOS nodes ───────────────────────────────────────────────────
  # Grants stefan direct SSH access to all NixOS nodes as `stefan` with pinned
  # known_hosts, host aliases, and an Agenix-decrypted Ed25519 key
  # (NixOS/modules/node-ssh-access.nix).
  homelab.sshClient = {
    enable = true;
    localUser = "stefan";
    localGroup = "users";
    targetUser = "stefan";
    secretName = "dev-node-ssh-key";
  };

  # ── Antigravity (agy) & local user tools ────────────────────────────────────────────
  # Antigravity (`agy`) comes declaratively from `pkgs-agents.antigravity-cli` and runs
  # Remote Control as a NixOS systemd service (`agy-remote-control.service`) once `stefan`
  # signs in with `agy`. Keep `~/.local/bin` on PATH for `uv` and user tools.
  environment.localBinInPath = true;

  environment.systemPackages = [
    pkgs-agents.antigravity-cli
  ];

  services.agy-remote-control = {
    enable = true;
    user = "stefan";
    extraPath = [ "/home/stefan/.local" ];
  };

  # ── Browser VS Code (code-server) ───────────────────────────────────────────────────
  # Exposed only through Caddy on infra-node (10.1.23.184) behind Authelia forward_auth
  # (two_factor, group:admins), so code-server disables built-in auth and the firewall
  # allows port 4444 solely from infra-node.
  services.code-server = {
    enable = true;
    user = "stefan";
    group = "users";
    host = "0.0.0.0";
    port = 4444;
    auth = "none";
    userDataDir = "/home/stefan/.local/share/code-server";
    extensionsDir = "${codeServerExtensionsDir}/share/vscode/extensions";
    disableTelemetry = true;
    disableUpdateCheck = true;
    extraArguments = [ "/home/stefan/workspace" ];
  };

  # Expose setuid wrappers (sudo), system packages (including agy), and ~/.local/bin
  # (uv and user tools) to code-server extensions and terminals.
  systemd.services.code-server.path = [
    "/run/wrappers"
    "/run/current-system/sw"
    "/home/stefan/.local"
  ];

  networking.firewall.extraCommands = ''
    iptables -w -A nixos-fw -p tcp --dport 4444 -s 10.1.23.184 -j nixos-fw-accept
  '';

  # Personal GitHub CLI credentials for stefan (encrypted with Agenix).
  age.secrets = lib.optionalAttrs hasDevGhHosts {
    dev-gh-hosts = {
      file = devGhHostsSecret;
      path = devGhHostsPath;
      owner = "stefan";
      group = "users";
      mode = "0400";
    };
  };

  # Ensure ~/.config/gh and ~/workspace exist and belong to stefan.
  systemd.tmpfiles.rules = [
    "d /home/stefan/.config 0700 stefan users -"
    "d /home/stefan/.config/gh 0700 stefan users -"
    "d /home/stefan/workspace 0755 stefan users -"
  ];
}
