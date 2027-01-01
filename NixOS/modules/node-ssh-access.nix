{ config, lib, ... }:

let
  cfg = config.homelab.sshClient;

  # Single source of truth for all NixOS nodes managed by this flake.
  # Host public keys match NixOS/secrets.nix; Proxmox hosts (phil, vault) are excluded.
  nixosNodes = {
    agent-node = {
      ip = "10.1.23.34";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGWjCs8EFuAJTflQqVl91Noi7r/AtPasD70vd9yx2Toh";
    };
    agent-tools-node = {
      ip = "10.1.23.12";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN8/bila9Zj1kB1204Jv72H/bX+9j6j/6xr71+bgJ1h4";
    };
    canary-node = {
      ip = "10.1.23.208";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAfyCidBw5r3SeUgsGW5qphpuZeZv7UIMD+uml9G8JqN";
    };
    dev-node = {
      ip = "10.1.23.111";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINLE9+xCzf8QBtdN44zQ5qibagcLsdCbY2Ta+mPwotPK";
    };
    frigate-node = {
      ip = "10.1.23.122";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDrdRmrQ21s1wYCd/PmvPa5HqfEASqkyE6MB2sCGRBxh";
    };
    gpu-worker = {
      ip = "10.1.23.247";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJQLhHjz+3k2fbirx8RX3vVpGzI0To7S1abDf9M22dyk";
    };
    infra-node = {
      ip = "10.1.23.184";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHjYs+UlG1KAEDQSawTdliumatYyEaCfWBEMr7ksGfMC";
    };
    nuc = {
      ip = "10.1.23.5";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIbdbrcniZxx/XIZXm0NzZnd+ard2In1X7pZ4RnQkU7C";
    };
    runner-node = {
      ip = "10.1.23.16";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMkWzerz/OZieg2eiqYnRL4UO4aRxiD2XIXQrGfjWKwG";
    };
    services-node = {
      ip = "10.1.23.224";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINRRVU8zF8sW1JZhed7j4BszcAuUpEalL+nr0ZWOntfA";
    };
    storage-node = {
      ip = "10.1.23.65";
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEOJWfTUuyHHOb6AHYpTLj6tJ9dzGLFMzTgslK5Fdr5C";
    };
  };

  readPubKey = path:
    if builtins.pathExists path then
      let
        trimmed = lib.strings.trim (builtins.readFile path);
      in
      if trimmed != "" then trimmed else null
    else
      null;

  # Guarded by `builtins.pathExists` so flake evaluation and Comin keep working
  # before the public/private key pairs are generated and committed.
  agentNodePubKey = readPubKey ../secrets/agent-node-ssh-key.pub;
  devNodePubKey = readPubKey ../secrets/dev-node-ssh-key.pub;

  clientSecretFile = ../secrets + "/${cfg.secretName}.age";
  hasClientSecret = cfg.enable && builtins.pathExists clientSecretFile;
  clientIdentityPath =
    if hasClientSecret then
      config.age.secrets.${cfg.secretName}.path
    else
      "/run/agenix/${cfg.secretName}";

  nodeNames = builtins.attrNames nixosNodes;
  hostAliasBlocks = lib.concatMapStringsSep "\n" (name: ''
    Host ${name}
      HostName ${nixosNodes.${name}.ip}
  '') nodeNames;
  matchHostPatterns = lib.concatStringsSep "," (
    lib.concatMap (name: [ name nixosNodes.${name}.ip ]) nodeNames
  );
in
{
  options.homelab.sshClient = {
    enable = lib.mkEnableOption "declarative SSH client access to all NixOS nodes";

    localUser = lib.mkOption {
      type = lib.types.str;
      default = "";
      description = "Local user that initiates SSH connections to other NixOS nodes.";
    };

    localGroup = lib.mkOption {
      type = lib.types.str;
      default = "users";
      description = "Primary group of localUser (used for Agenix private key ownership).";
    };

    targetUser = lib.mkOption {
      type = lib.types.str;
      default = "";
      description = "Remote SSH user on target NixOS nodes.";
    };

    secretName = lib.mkOption {
      type = lib.types.str;
      default = "";
      description = "Agenix secret name and filename stem under NixOS/secrets/<secretName>.age.";
    };
  };

  config = lib.mkMerge [
    # ── Target side (all NixOS nodes via NixOS/common.nix) ────────────────────────────
    {
      # Dedicated target user for agents connecting from agent-node (10.1.23.34).
      users.users.agent = {
        isNormalUser = true;
        description = "Homelab AI Agent (agent-node)";
        extraGroups = [ "wheel" "docker" ];
        hashedPassword = "!";
        openssh.authorizedKeys.keys = lib.optional (agentNodePubKey != null)
          ''from="${nixosNodes.agent-node.ip}",no-agent-forwarding,no-X11-forwarding ${agentNodePubKey}'';
      };

      # Grant passwordless sudo to the dedicated `agent` target user.
      security.sudo.extraRules = [
        {
          users = [ "agent" ];
          commands = [
            {
              command = "ALL";
              options = [ "NOPASSWD" ];
            }
          ];
        }
      ];

      # Authorize dev-node's dedicated Ed25519 key for `stefan` alongside personal keys.
      users.users.stefan.openssh.authorizedKeys.keys = lib.optional (devNodePubKey != null)
        ''from="${nixosNodes.dev-node.ip}",no-agent-forwarding,no-X11-forwarding ${devNodePubKey}'';
    }

    # ── Client side (enabled on agent-node and dev-node) ──────────────────────────────
    (lib.mkIf cfg.enable {
      age.secrets = lib.optionalAttrs hasClientSecret {
        ${cfg.secretName} = {
          file = clientSecretFile;
          owner = cfg.localUser;
          group = cfg.localGroup;
          mode = "0400";
        };
      };

      programs.ssh.knownHosts = lib.mapAttrs (name: node: {
        hostNames = [ name node.ip ];
        publicKey = node.publicKey;
      }) nixosNodes;

      programs.ssh.extraConfig = ''
        ${hostAliasBlocks}
        Match localuser ${cfg.localUser} host ${matchHostPatterns}
          User ${cfg.targetUser}
          IdentityFile ${clientIdentityPath}
          IdentitiesOnly yes
          StrictHostKeyChecking yes
      '';
    })
  ];
}
