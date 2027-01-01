{
  description = "Homelab NixOS Hive";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    nixpkgs-unstable.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    # Only provides the github-runner package; bumped independently of the other inputs
    nixpkgs-runner.url = "github:NixOS/nixpkgs/nixos-unstable";
    # Provides fast-moving agent CLIs (antigravity-cli, obsidian-headless) on agent-node,
    # dev-node, and nuc; bumped independently so updating it does not rebuild the CUDA
    # packages that gpu-worker takes from nixpkgs-unstable.
    nixpkgs-agents.url = "github:NixOS/nixpkgs/nixos-unstable";
    agenix.url = "github:ryantm/agenix";
    agenix.inputs.nixpkgs.follows = "nixpkgs";
    comin.url = "github:nlewo/comin";
    comin.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = { self, nixpkgs, nixpkgs-unstable, nixpkgs-runner, nixpkgs-agents, agenix, comin }:
  let
    # Import unstable nixpkgs for packages that need bleeding-edge versions
    pkgs-unstable = import nixpkgs-unstable {
      system = "x86_64-linux";
      config.allowUnfree = true;
    };
    # antigravity-cli and obsidian-headless are unfree
    pkgs-agents = import nixpkgs-agents {
      system = "x86_64-linux";
      config.allowUnfree = true;
    };
    # Reusable baseline for all cluster nodes
    baseModules = [
      { system.configurationRevision = self.rev or self.dirtyRev or null; }
      { nixpkgs.overlays = [ comin.overlays.default ]; }
      agenix.nixosModules.default
      comin.nixosModules.comin
      ./modules/comin.nix
    ];
  in {

    nixosConfigurations = {
      "infra-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = baseModules ++ [
          ./nodes/infra-node/configuration.nix 
          ./modules/dockhand.nix
        ];
      };

      "services-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = baseModules ++ [
          ./nodes/services-node/configuration.nix 
          ./modules/hawser.nix
        ];
      };

      "gpu-worker" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        specialArgs = {
          inherit pkgs-unstable;
        };
        modules = baseModules ++ [
          ./nodes/gpu-worker/configuration.nix
          ./modules/llama-swap.nix
          ./modules/hawser.nix
        ];
      };

      "runner-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        specialArgs = { pkgs-runner = nixpkgs-runner.legacyPackages.x86_64-linux; };
        modules = baseModules ++ [
          ./nodes/runner-node/configuration.nix
          ./modules/github-runner.nix
        ];
      };

      "storage-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = baseModules ++ [
          ./nodes/storage-node/configuration.nix
          ./modules/hawser.nix
        ];
      };

      "agent-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        specialArgs = {
          inherit pkgs-agents;
        };
        modules = baseModules ++ [
          ./nodes/agent-node/configuration.nix
          ./modules/hermes.nix
          ./modules/agy-remote-control.nix
          ./modules/agy-matrix-bridge.nix
          ./modules/agy-github-worker.nix
          ./modules/homelab-log-review.nix
          ./modules/product-deal-finder.nix
          ./modules/nixos-flake-updater.nix
        ];
      };

      "dev-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        specialArgs = {
          inherit pkgs-agents;
        };
        modules = baseModules ++ [
          ./nodes/dev-node/configuration.nix
          ./modules/hermes.nix
          ./modules/agy-remote-control.nix
        ];
      };

      "agent-tools-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = baseModules ++ [
          ./nodes/agent-tools-node/configuration.nix
          ./modules/hawser.nix
          ./modules/garage.nix
        ];
      };

      "frigate-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = baseModules ++ [
          ./nodes/frigate-node/configuration.nix
          ./modules/hawser.nix
        ];
      };

      # Physical Intel NUC, development machine
      "nuc" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        specialArgs = {
          inherit pkgs-agents;
        };
        modules = baseModules ++ [
          ./nodes/nuc/configuration.nix
          ./modules/agy-remote-control.nix
        ];
      };

      # On-demand canary VM on vault (VMID 104, 10.1.23.208) for testing weekly flake updates
      "canary-node" = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = baseModules ++ [
          ./nodes/canary-node/configuration.nix
        ];
      };

    };
  };
}