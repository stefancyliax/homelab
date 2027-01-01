{ config, lib, pkgs, pkgs-agents, ... }:

{
  imports = [
    ../../common.nix
    ./hardware-configuration.nix
  ];

  # Bootloader (UEFI)
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = true;

  networking.hostName = "nuc";

  # Bare metal: no hypervisor to talk to, so drop the guest agent from common.nix.
  services.qemuGuest.enable = lib.mkForce false;

  # CPU microcode and the firmware blobs for the iGPU and NIC. The node runs on Ethernet
  # only: Wi-Fi dropped out under USB 3 interference and broke routing next to Ethernet.
  hardware.enableRedistributableFirmware = true;
  hardware.cpu.intel.updateMicrocode = true;

  # Disable deep idle power states and PCIe power management. This NUC8 hard-freezes
  # ~20-30 s after going idle when no active USB device keeps the CPU/PCH awake.
  boot.kernelParams = [
    "pcie_port_pm=off"
    "pcie_aspm=off"
    "intel_idle.max_cstate=1"
    "i915.enable_dc=0"
  ];

  # Disable SmartPowerDown on the Intel I219-V (e1000e) NIC.
  boot.extraModprobeConfig = ''
    options e1000e SmartPowerDownEnable=0
  '';

  # Disable Energy-Efficient Ethernet (EEE) on eno1. The Intel I219-V flaps between
  # 1000 Mbps, 100 Mbps, and Link Down on Unifi switches when EEE is active.
  systemd.services.nuc-nic-disable-eee = {
    description = "Disable Energy-Efficient Ethernet (EEE) on eno1";
    after = [ "sys-subsystem-net-devices-eno1.device" ];
    wants = [ "sys-subsystem-net-devices-eno1.device" ];
    before = [ "NetworkManager.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${pkgs.ethtool}/bin/ethtool --set-eee eno1 eee off";
    };
  };

  # Hardware sensors for node_exporter's hwmon collector (Host Hardware dashboard).
  # coretemp and the NVMe temperature load on their own; drivetemp adds a SATA drive.
  boot.kernelModules = [ "drivetemp" ];

  # Webcam (/dev/video*) and ESP32 serial port (/dev/ttyUSB*, /dev/ttyACM*) without sudo.
  # The tools for them (v4l-utils, esptool, ...) come from nix-shell when needed.
  users.users.stefan.extraGroups = [ "video" "dialout" ];

  # Development and hardware inspection tools. `antigravity-cli` comes from its own
  # nixos-unstable input (`nixpkgs-agents`) because it ships new versions faster than
  # stable and cannot self-update from the Nix store. Bump with `nix flake update nixpkgs-agents`.
  environment.systemPackages = [
    pkgs.git
    pkgs-agents.antigravity-cli
    pkgs.ethtool
    pkgs.lm_sensors # `sensors`, to see which chips and fans the board exposes
  ];

  # Declarative Antigravity Remote Control daemon; skipped until `stefan` signs in with `agy`.
  services.agy-remote-control = {
    enable = true;
    user = "stefan";
  };
}
