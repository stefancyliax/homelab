{ config, lib, options, pkgs, herdr, ... }:

{
  imports = [
    ../../common.nix
    ./hardware-configuration.nix
    ../../modules/mosh.nix
  ];

  # Bootloader (UEFI)
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = true;

  networking.hostName = "gpu-worker";

  # llama-cpp with CUDA is not in the binary cache and compiles here, which can take longer
  # than Comin's default build timeout of 30 minutes.
  services.comin = {
    buildTimeout = 4 * 60 * 60;
  } // lib.optionalAttrs (options.services.comin ? buildAttemptsLimit) {
    # Newer Comin versions retry a failed build forever by default. The check keeps this
    # evaluating with versions that don't have the option yet.
    buildAttemptsLimit = 3;
  };

  # Enable Tailscale
  services.tailscale.enable = true;

  # ---------------------------------------------------------------------------
  # Nvidia GPU (proprietary drivers)
  # ---------------------------------------------------------------------------
  services.xserver.videoDrivers = [ "nvidia" ];

  hardware.nvidia = {
    modesetting.enable = true;
    open = true;                   # Required for RTX 5060 Ti (Blackwell/GB206)
    nvidiaSettings = true;         # Enable nvidia-settings GUI
    package = config.boot.kernelPackages.nvidiaPackages.stable;
  };

  # Enable OpenGL / GPU acceleration
  hardware.graphics.enable = true;

  # ---------------------------------------------------------------------------
  # Docker + Nvidia Container Toolkit (GPU passthrough for containers)
  # ---------------------------------------------------------------------------
  hardware.nvidia-container-toolkit.enable = true;

  # ---------------------------------------------------------------------------
  # CLI & Development Tools
  # (fzf, yazi, docker-compose, curl, wget, vim already in common.nix)
  # ---------------------------------------------------------------------------
  environment.systemPackages = with pkgs; [
    # Dev & Git
    git
    gh
    neovim

    # Container tooling
    docker-buildx

    # CLI utilities
    tree
    lazydocker
    btop
    ethtool

    # GPU diagnostics
    pciutils         # lspci
    nvtopPackages.nvidia

    # Terminal workspace for coding agents (from the herdr flake input, see flake.nix)
    herdr
  ];

  # Allow unfree packages (required for Nvidia drivers)
  nixpkgs.config.allowUnfree = true;

  # Configure WOL via NetworkManager (udev rules get overridden by NM)
  networking.networkmanager.ensureProfiles.profiles.wol-enp7s0 = {
    connection = {
      id = "wol-enp7s0";
      type = "ethernet";
      interface-name = "enp7s0";
      autoconnect = "true";
    };
    "802-3-ethernet" = {
      wake-on-lan = "64";  # 64 = magic packet
    };
    ipv4 = {
      method = "auto";
    };
    ipv6 = {
      method = "auto";
    };
  };
}
