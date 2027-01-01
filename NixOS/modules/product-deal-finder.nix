{ config, lib, pkgs, pkgs-agents, ... }:

let
  matrixFormat = import ./lib/matrix-format.nix { inherit pkgs; };
  python = pkgs.python3.withPackages (ps: [
    ps.httpx
    matrixFormat
  ]);

  # Reuses the existing Matrix bot token (`@agy:matrix.home.stefancyliax.de`) provisioned
  # by `modules/agy-matrix-bridge.nix` via Agenix.
  matrixSecretFile = ../secrets/agy-matrix-token.age;
  hasMatrixSecret = builtins.pathExists matrixSecretFile;
  matrixTokenPath =
    if hasMatrixSecret then config.age.secrets.agy-matrix-token.path else "/run/agenix/agy-matrix-token";

  repoDir = "/home/kay/workspace/homelab";
  stateDir = "/home/kay/.local/state/product-deal-finder";

  productDealFinderScripts = pkgs.runCommand "product-deal-finder-scripts" { } ''
    mkdir -p "$out"
    install -Dm644 ${./product-deal-finder/watchlist.py} "$out/watchlist.py"
    install -Dm644 ${./product-deal-finder/runner.py} "$out/runner.py"
  '';

  productDealFinderCli = pkgs.writeShellScriptBin "product-deal-finder" ''
    export PRODUCT_DEAL_STATE_DIR="${stateDir}"
    exec ${python}/bin/python3 ${productDealFinderScripts}/watchlist.py "$@"
  '';

  notifyFailure = toString (pkgs.writeShellScript "product-deal-finder-notify" ''
    if [ "$SERVICE_RESULT" != success ]; then
      ${pkgs.curl}/bin/curl -s --max-time 10 \
        -H "Title: Product deal finder failed" \
        -H "Tags: x" \
        -H "Priority: high" \
        -d "${config.networking.hostName}: product-deal-finder.service ended with $SERVICE_RESULT (exit $EXIT_STATUS). Check Grafana Loki or journalctl -u product-deal-finder.service." \
        http://10.1.23.184:2586/homelab-alerts || true
    fi
  '');
in
{
  environment.systemPackages = [ productDealFinderCli ];

  systemd.tmpfiles.rules = [
    "d ${stateDir} 0700 kay kay -"
  ];

  systemd.services.product-deal-finder = {
    description = "Twice-daily sequential product deal finder via Antigravity (agy) -> Matrix";
    after = [ "network-online.target" ];
    wants = [ "network-online.target" ];

    unitConfig.ConditionPathExists = [
      "${repoDir}/.git"
      matrixTokenPath
    ];

    environment = {
      AGY_BIN = "${pkgs-agents.antigravity-cli}/bin/agy";
      BWRAP_BIN = "${pkgs.bubblewrap}/bin/bwrap";
      AGY_PROJECT = "Homelab";
      AGY_MODEL = "gemini-helium-medium";
      AGY_TIMEOUT = "10m";
      WORK_DIR = repoDir;
      STATE_DIR = stateDir;
      MATRIX_HOMESERVER = "http://10.1.23.12:8008";
      MATRIX_ROOM_ID = "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw";
    };

    serviceConfig = {
      Type = "oneshot";
      User = "kay";
      Group = "kay";
      WorkingDirectory = repoDir;
      EnvironmentFile = matrixTokenPath;
      ExecStart = "${python}/bin/python3 ${productDealFinderScripts}/runner.py";
      ExecStopPost = notifyFailure;
    };
  };

  systemd.timers.product-deal-finder = {
    description = "Twice-daily 07:00 and 17:00 schedule for product deal finder";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = [
        "*-*-* 07:00:00"
        "*-*-* 17:00:00"
      ];
      Persistent = true;
    };
  };
}
