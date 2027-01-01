{ config, lib, pkgs-agents, ... }:

let
  cfg = config.services.agy-remote-control;
in
{
  options.services.agy-remote-control = {
    enable = lib.mkEnableOption "Antigravity (agy) Remote Control daemon";

    user = lib.mkOption {
      type = lib.types.str;
      description = "System user that runs the Antigravity Remote Control daemon.";
    };

    group = lib.mkOption {
      type = lib.types.str;
      default = config.users.users.${cfg.user}.group;
      description = "System group for the Antigravity Remote Control daemon.";
    };

    homeDir = lib.mkOption {
      type = lib.types.str;
      default = config.users.users.${cfg.user}.home;
      description = "Home directory containing `.gemini/antigravity-cli` state and OAuth token.";
    };

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs-agents.antigravity-cli;
      description = "Antigravity CLI package providing the `agy` binary.";
    };

    extraPath = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Extra directories appended to the service PATH (each gets `/bin` added by NixOS).";
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.agy-remote-control = {
      description = "Antigravity (agy) Remote Control daemon";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];

      # Skip cleanly on unauthenticated nodes until the user completes `agy` login.
      unitConfig = {
        ConditionPathExistsGlob = "${cfg.homeDir}/.gemini/antigravity-cli/antigravity-oauth-token*";
        StartLimitIntervalSec = 0;
      };

      # Expose setuid wrappers (sudo), system packages, and optional user-local tools.
      path = [
        "/run/wrappers"
        "/run/current-system/sw"
      ] ++ cfg.extraPath;

      serviceConfig = {
        Type = "simple";
        User = cfg.user;
        Group = cfg.group;
        WorkingDirectory = cfg.homeDir;
        ExecStart = "${cfg.package}/bin/agy remote-control serve";
        Restart = "on-failure";
        RestartSec = "10s";
        RestartPreventExitStatus = 3;
        TimeoutStopSec = "30s";
        StandardOutput = "journal";
        StandardError = "journal";
      };
    };
  };
}
