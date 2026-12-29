{ config, lib, pkgs, pkgs-claude, ... }:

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

  # Keep PCIe root ports out of runtime power management. On this NUC8, empty USB-C
  # boots drop the Thunderbolt bridge (0000:00:1c.4) and xHCI controller (0000:6c:00.0),
  # which causes headless boot hangs and "PCI post-resume error -19".
  boot.kernelParams = [ "pcie_port_pm=off" ];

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

  # Development tools. Claude Code from its own nixos-unstable input (nixpkgs-claude): it
  # ships new versions far more often than the stable channel picks them up, and it can't
  # self-update from the Nix store. Bump with `nix flake update nixpkgs-claude`.
  environment.systemPackages = [
    pkgs.git
    pkgs-claude.claude-code
    pkgs.ethtool
    pkgs.lm_sensors # `sensors`, to see which chips and fans the board exposes
  ];
}
