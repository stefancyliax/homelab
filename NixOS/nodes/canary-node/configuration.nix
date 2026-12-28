{ config, lib, pkgs, ... }:

let
  # Guarded by `pathExists` + `ConditionPathExists` so flake evaluation and Comin
  # keep working until the dummy canary secrets are created with `agenix -e`.
  canarySecretFile = ../../secrets/canary-secret.age;
  hasCanarySecret = builtins.pathExists canarySecretFile;
  canarySecretPath =
    if hasCanarySecret then config.age.secrets."canary-secret".path else "/run/agenix/canary-secret";

  garageRpcSecretFile = ../../secrets/canary-garage-rpc-secret.age;
  hasGarageRpcSecret = builtins.pathExists garageRpcSecretFile;
  garageRpcSecretPath =
    if hasGarageRpcSecret then
      config.age.secrets."canary-garage-rpc-secret".path
    else
      "/run/agenix/canary-garage-rpc-secret";

  # Match storage-node's Samba quota workaround for consistency.
  noQuota = pkgs.writeShellScript "canary-samba-no-quota" ''
    echo 0 0 0 0 0 0 0
  '';

  # Idempotently initializes the single-node Garage layout so /health returns 200
  # and real LMDB metadata lives on disk across flake update switches and reboots.
  garageInitScript = pkgs.writeShellScript "canary-garage-init" ''
    set -euo pipefail
    GARAGE="${pkgs.garage_2}/bin/garage"

    for _ in $(${pkgs.coreutils}/bin/seq 1 30); do
      if "$GARAGE" status >/dev/null 2>&1; then
        break
      fi
      ${pkgs.coreutils}/bin/sleep 1
    done

    if "$GARAGE" layout show 2>/dev/null | ${pkgs.gnugrep}/bin/grep -q "dc1"; then
      exit 0
    fi

    node_id="$("$GARAGE" node id -q | ${pkgs.coreutils}/bin/cut -d@ -f1)"
    if [ -z "$node_id" ]; then
      echo "Could not determine Garage node ID" >&2
      exit 1
    fi

    "$GARAGE" layout assign -z dc1 -c 1G "$node_id"
    "$GARAGE" layout apply --version 1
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

  networking.hostName = "canary-node";

  # Override Comin on canary-node so `testing-canary-node` runs `switch` instead of
  # `test`. This updates systemd-boot entries so reboot tests validate new kernels
  # and post-reboot `/run/agenix` mounts. Poll every 15s for fast canary runs.
  services.comin.remotes = lib.mkForce [{
    name = "origin";
    url = "https://github.com/stefancyliax/homelab.git";
    poller.period = 15;
    branches = {
      main = {
        name = "main";
        operation = "switch";
      };
      testing = {
        name = "testing-canary-node";
        operation = "switch";
      };
    };
    auth.access_token_path = config.age.secrets."github-pat".path;
  }];
  # Silence per-deploy ntfy alerts on canary-node; nixos-flake-updater reports
  # the final canary outcome to the Homelab Matrix room.
  services.comin.postDeploymentCommand = lib.mkForce null;

  # Dummy Agenix secrets for isolated canary workloads (never touch production secrets).
  age.secrets =
    lib.optionalAttrs hasCanarySecret {
      "canary-secret" = {
        file = canarySecretFile;
        owner = "root";
        group = "root";
        mode = "0444";
      };
    }
    // lib.optionalAttrs hasGarageRpcSecret {
      "canary-garage-rpc-secret" = {
        file = garageRpcSecretFile;
        owner = "garage";
        group = "garage";
        mode = "0400";
      };
    };

  # ── Synthetic Workload 1: OCI Container + Agenix Bind-Mount + cAdvisor ───────────────
  # Verifies Docker container startup, `/run/agenix` bind-mounts across reboots, and
  # cAdvisor reporting the real container name (`canary-probe`) on :9280/metrics.
  virtualisation.oci-containers.backend = "docker";
  virtualisation.oci-containers.containers.canary-probe = {
    image = "busybox:1.37";
    ports = [ "127.0.0.1:18080:18080" ];
    volumes = [ "${canarySecretPath}:/run/agenix/canary-secret:ro" ];
    cmd = [
      "sh"
      "-c"
      "mkdir -p /tmp/www && test -s /run/agenix/canary-secret && printf 'ok agenix-bytes=%s\\n' \"$(wc -c < /run/agenix/canary-secret)\" > /tmp/www/health && exec httpd -f -p 18080 -h /tmp/www"
    ];
  };
  systemd.services.docker-canary-probe.unitConfig.ConditionPathExists = canarySecretPath;

  # ── Synthetic Workload 2: Isolated Local Garage (pkgs.garage_2) ──────────────────────
  # Mirrors NixOS/modules/garage.nix on the local VM disk to catch config or LMDB
  # metadata regressions before agent-tools-node upgrades.
  users.users.garage = {
    isSystemUser = true;
    group = "garage";
  };
  users.groups.garage = { };

  services.garage = {
    enable = true;
    package = pkgs.garage_2;
    settings = {
      replication_factor = 1;
      db_engine = "lmdb";
      metadata_dir = "/var/lib/garage/meta";
      data_dir = "/var/lib/garage/data";
      rpc_bind_addr = "127.0.0.1:3901";
      rpc_public_addr = "127.0.0.1:3901";
      rpc_secret_file = garageRpcSecretPath;
      s3_api = {
        api_bind_addr = "127.0.0.1:3900";
        s3_region = "garage";
      };
      s3_web = {
        bind_addr = "127.0.0.1:3902";
        root_domain = ".canary.local";
        index = "index.html";
      };
      admin.api_bind_addr = "127.0.0.1:3903";
    };
  };

  systemd.services.garage = {
    unitConfig.ConditionPathExists = garageRpcSecretPath;
    serviceConfig = {
      DynamicUser = false;
      User = "garage";
      Group = "garage";
    };
  };

  systemd.services.canary-garage-init = {
    description = "Initialize single-node Garage layout on canary-node";
    wantedBy = [ "multi-user.target" ];
    after = [ "garage.service" ];
    requires = [ "garage.service" ];
    unitConfig.ConditionPathExists = garageRpcSecretPath;
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = toString garageInitScript;
    };
  };

  # ── Synthetic Workload 3: Samba (catia fruit streams_xattr) + Avahi ──────────────────
  # Mirrors NixOS/modules/nas-shares.nix VFS options on one loopback-only test share.
  services.samba = {
    enable = true;
    openFirewall = false;
    nmbd.enable = false;
    winbindd.enable = false;
    settings = {
      global = {
        "server string" = "canary-node";
        "security" = "user";
        "map to guest" = "Bad User";
        "hosts allow" = "127.0.0.1 ::1";
        "hosts deny" = "ALL";
        "load printers" = "no";
        "disable spoolss" = "yes";
        "get quota command" = "${noQuota}";
        "vfs objects" = "catia fruit streams_xattr";
        "fruit:metadata" = "stream";
        "fruit:model" = "MacSamba";
        "fruit:posix_rename" = "yes";
        "fruit:veto_appledouble" = "no";
        "fruit:wipe_intentionally_left_blank_rfork" = "yes";
        "fruit:delete_empty_adfiles" = "yes";
      };
      canary-test = {
        "path" = "/var/lib/canary-samba";
        "browseable" = "yes";
        "read only" = "yes";
        "guest ok" = "yes";
      };
    };
  };

  services.avahi = {
    enable = true;
    openFirewall = true;
    publish = {
      enable = true;
      addresses = true;
      userServices = true;
    };
    extraServiceFiles.smb = ''
      <?xml version="1.0" standalone='no'?>
      <!DOCTYPE service-group SYSTEM "avahi-service.dtd">
      <service-group>
        <name replace-wildcards="yes">%h</name>
        <service>
          <type>_smb._tcp</type>
          <port>445</port>
        </service>
      </service-group>
    '';
  };

  systemd.tmpfiles.rules = [
    "d /var/lib/garage 0750 garage garage -"
    "d /var/lib/garage/meta 0750 garage garage -"
    "d /var/lib/garage/data 0750 garage garage -"
    "d /var/lib/canary-samba 0755 root root -"
    "f /var/lib/canary-samba/canary-marker.txt 0644 root root - canary-samba-ok"
  ];

  # ── Canary Health Probe (:18081/health) ──────────────────────────────────────────────
  # Read-only HTTP endpoint queried by Executor's homelab-canary app without SSH.
  systemd.services.canary-health = {
    description = "Read-only HTTP health probe for canary-node workloads";
    wantedBy = [ "multi-user.target" ];
    after = [
      "network-online.target"
      "docker.service"
      "docker-canary-probe.service"
      "garage.service"
      "canary-garage-init.service"
      "samba-smbd.service"
      "avahi-daemon.service"
    ];
    wants = [ "network-online.target" ];
    path = with pkgs; [
      avahi
      coreutils
      samba
      systemd
    ];
    environment = {
      CANARY_HEALTH_HOST = "0.0.0.0";
      CANARY_HEALTH_PORT = "18081";
      EXPECT_CANARY_SECRET = if hasCanarySecret then "1" else "0";
      EXPECT_GARAGE_SECRET = if hasGarageRpcSecret then "1" else "0";
      CANARY_SECRET_PATH = canarySecretPath;
      GARAGE_SECRET_PATH = garageRpcSecretPath;
    };
    serviceConfig = {
      ExecStart = "${pkgs.python3}/bin/python3 ${./canary_health.py}";
      Restart = "on-failure";
      RestartSec = 5;
    };
  };

  networking.firewall.allowedTCPPorts = [ 18081 ];

  # ── Safety Auto-Shutdown Timer (45 minutes) ──────────────────────────────────────────
  # Guarantees canary-node powers itself off if automation crashes or times out.
  systemd.services.canary-auto-shutdown = {
    description = "Safety auto-shutdown for on-demand canary-node";
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${pkgs.systemd}/bin/systemctl poweroff";
    };
  };

  systemd.timers.canary-auto-shutdown = {
    description = "Power off canary-node 45 minutes after boot";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "45min";
      AccuracySec = "30s";
      Unit = "canary-auto-shutdown.service";
    };
  };
}
