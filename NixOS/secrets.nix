let
  # User SSH Keys (for encrypting/decrypting secrets from your local machine)
  stefan = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHZtmjhoy3eeriptTopsxadZ+LbKX84W8892YEoGF5Iy";
  users = [ stefan ];

  # Machine SSH Keys (Host keys of the nodes so they can decrypt their own secrets on boot)
  infra-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHjYs+UlG1KAEDQSawTdliumatYyEaCfWBEMr7ksGfMC root@nixos-base";
  services-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINRRVU8zF8sW1JZhed7j4BszcAuUpEalL+nr0ZWOntfA root@nixos-base";
  gpu-worker = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJQLhHjz+3k2fbirx8RX3vVpGzI0To7S1abDf9M22dyk root@nixos-base";
  # Kept out of `systems`: the CI runner only needs the Comin PAT
  runner-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMkWzerz/OZieg2eiqYnRL4UO4aRxiD2XIXQrGfjWKwG root@nixos-base";
  
  # Kept out of `systems` like the runner: runs no Hawser, only needs the Comin PAT
  agent-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGWjCs8EFuAJTflQqVl91Noi7r/AtPasD70vd9yx2Toh";
  storage-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEOJWfTUuyHHOb6AHYpTLj6tJ9dzGLFMzTgslK5Fdr5C";
  agent-tools-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN8/bila9Zj1kB1204Jv72H/bX+9j6j/6xr71+bgJ1h4";
  frigate-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDrdRmrQ21s1wYCd/PmvPa5HqfEASqkyE6MB2sCGRBxh";
  # Kept out of `systems` like the runner: only needs the Comin PAT.
  nuc = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIbdbrcniZxx/XIZXm0NzZnd+ard2In1X7pZ4RnQkU7C";
  # Kept out of `systems` like the runner: runs no Hawser, only needs the Comin PAT and its gh hosts.yml.
  dev-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINLE9+xCzf8QBtdN44zQ5qibagcLsdCbY2Ta+mPwotPK";
  # Kept out of `systems`: on-demand canary VM on vault (VMID 104, 10.1.23.208).
  canary-node = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAfyCidBw5r3SeUgsGW5qphpuZeZv7UIMD+uml9G8JqN root@nixos";

  systems = [ infra-node services-node gpu-worker storage-node agent-tools-node frigate-node ];
in
{
  # How this works: The hawser token can be decrypted by Stefan and (eventually) the nodes that run Hawser.
  "secrets/hawser-token.age".publicKeys = users ++ systems;
  "secrets/rclone-conf.age".publicKeys = users ++ [ services-node ];
  "secrets/garage-rpc-secret.age".publicKeys = users ++ [ agent-tools-node ];
  # Dummy secrets for canary-node synthetic workloads
  "secrets/canary-secret.age".publicKeys = users ++ [ canary-node ];
  "secrets/canary-garage-rpc-secret.age".publicKeys = users ++ [ canary-node ];
  # Garage S3 write key of agent-node, as an AWS credentials file with a [garage] profile
  "secrets/garage-agent-node-key.age".publicKeys = users ++ [ agent-node nuc ];
  # Matrix access token (`MATRIX_ACCESS_TOKEN=...`) for the @agy capture bot on agent-node
  "secrets/agy-matrix-token.age".publicKeys = users ++ [ agent-node ];
  # GitHub deploy key (SSH private key, write access) for daily backups of stefancyliax/knowledgebase
  "secrets/kb-backup-deploy-key.age".publicKeys = users ++ [ agent-node ];
  # GitHub CLI hosts.yml (`bot-stefancyliax`, Classic PAT with `repo` scope) for kay on agent-node
  "secrets/kay-gh-hosts.age".publicKeys = users ++ [ agent-node ];
  # GitHub App private key (.pem) for homelab-reviewer[bot] on agent-node
  "secrets/gh-app-reviewer.age".publicKeys = users ++ [ agent-node ];
  # Personal GitHub CLI hosts.yml for stefan on dev-node
  "secrets/dev-gh-hosts.age".publicKeys = users ++ [ dev-node ];
  # Dedicated SSH private key for kay on agent-node (logs in as `agent` on all NixOS nodes)
  "secrets/agent-node-ssh-key.age".publicKeys = users ++ [ agent-node ];
  # Dedicated SSH private key for stefan on dev-node (logs in as `stefan` on all NixOS nodes)
  "secrets/dev-node-ssh-key.age".publicKeys = users ++ [ dev-node ];
  
  # Comin deploy key, readable by the user and all systems that might run Comin
  "secrets/github-pat.age".publicKeys = users ++ systems ++ [ runner-node agent-node nuc dev-node canary-node ];

  # OIDC Secrets (mounted into Authelia container as files)
  "secrets/authelia-oidc-hmac.age".publicKeys = users ++ [ infra-node ];
  "secrets/authelia-oidc-rsa.age".publicKeys = users ++ [ infra-node ];
  "secrets/authelia-session-secret.age".publicKeys = users ++ [ infra-node ];
  "secrets/authelia-storage-key.age".publicKeys = users ++ [ infra-node ];
  "secrets/authelia-jwt-secret.age".publicKeys = users ++ [ infra-node ];
}