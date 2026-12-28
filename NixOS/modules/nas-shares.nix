{ config, lib, pkgs, ... }:

# SMB file shares of storage-node. Access is per user: every person has a private share
# named after them, `shared` belongs to the `family` group, `media` is read-only for
# everyone but stefan.
#
# Adding a person: add them to `people` below, deploy, then set their share password once
# on the node with `sudo smbpasswd -a <name>`. The accounts have no login shell.
# stefan and homeassistant need the same `smbpasswd -a` once.
let
  # Share users besides stefan, e.g. [ "anna" ]
  people = [ ];

  members = [ "stefan" ] ++ people;

  # Return "no quotas" so smbd skips sys_path_to_bdev() lookups on btrfs subvolumes.
  noQuota = pkgs.writeShellScript "samba-no-quota" ''
    echo 0 0 0 0 0 0 0
  '';
in
{
  users.groups = {
    family = { };
    homeassistant = { };
  };

  users.users = {
    stefan.extraGroups = [ "family" ];
    # Home Assistant's account for its backup share
    homeassistant = {
      isSystemUser = true;
      group = "homeassistant";
    };
  } // lib.genAttrs people (_: {
    isNormalUser = true;
    createHome = false;
    shell = "${pkgs.shadow}/bin/nologin";
    hashedPassword = "!";
    extraGroups = [ "family" ];
  });

  # Not tmpfiles rules: tmpfiles does not wait for the disk and would create the folders
  # underneath the mount point, on the VM disk. Each top-level folder is a btrfs subvolume,
  # so it can be snapshotted on its own.
  systemd.services.nas-share-dirs = {
    description = "Create the share folders on the data disk";
    requiredBy = [ "samba-smbd.service" ];
    before = [ "samba-smbd.service" ];
    unitConfig.RequiresMountsFor = [ "/mnt/data" ];
    path = [ pkgs.btrfs-progs pkgs.coreutils ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      for dir in media shared users ha-backups; do
        [ -e "/mnt/data/$dir" ] || btrfs subvolume create "/mnt/data/$dir"
      done
      install -d -o stefan -g users -m 0755 /mnt/data/media
      install -d -o stefan -g family -m 2770 /mnt/data/shared
      install -d -o homeassistant -g homeassistant -m 0700 /mnt/data/ha-backups
      install -d -o root -g root -m 0755 /mnt/data/users
      for user in ${lib.escapeShellArgs members}; do
        install -d -o "$user" -g users -m 0700 "/mnt/data/users/$user"
      done
    '';
  };

  services.samba = {
    enable = true;
    openFirewall = true;
    nmbd.enable = false; # NetBIOS names, only needed by SMB1 clients
    winbindd.enable = false; # Active Directory
    settings = {
      global = {
        "server string" = "storage-node";
        "security" = "user";
        "map to guest" = "never";
        "load printers" = "no";
        "disable spoolss" = "yes";
        "get quota command" = "${noQuota}";
        # macOS: keep Finder metadata in extended attributes instead of ._ files
        "vfs objects" = "catia fruit streams_xattr";
        "fruit:metadata" = "stream";
        "fruit:model" = "MacSamba";
        "fruit:posix_rename" = "yes";
        "fruit:veto_appledouble" = "no";
        "fruit:wipe_intentionally_left_blank_rfork" = "yes";
        "fruit:delete_empty_adfiles" = "yes";
      };
      # Private folder, shown to each user under their own name (%S)
      homes = {
        "path" = "/mnt/data/users/%S";
        "valid users" = "%S";
        "browseable" = "no";
        "read only" = "no";
        "create mask" = "0600";
        "directory mask" = "0700";
      };
      shared = {
        "path" = "/mnt/data/shared";
        "valid users" = "@family";
        "read only" = "no";
        "force group" = "family";
        "create mask" = "0660";
        "directory mask" = "2770";
      };
      media = {
        "path" = "/mnt/data/media";
        "valid users" = "@family";
        "read only" = "yes";
        "write list" = "stefan";
        "force group" = "users";
        "create mask" = "0644";
        "directory mask" = "0755";
      };
      ha-backups = {
        "path" = "/mnt/data/ha-backups";
        "valid users" = "homeassistant";
        "read only" = "no";
        "create mask" = "0600";
        "directory mask" = "0700";
      };
      scratch = {
        "path" = "/mnt/scratch";
        "valid users" = "stefan";
        # Refuse the share while the disk is missing, instead of filling the VM disk
        "root preexec" = "${pkgs.util-linux}/bin/mountpoint -q /mnt/scratch";
        "root preexec close" = "yes";
        "read only" = "no";
        "create mask" = "0644";
        "directory mask" = "0755";
      };
    };
  };

  # Announce the server over mDNS, so Finder and Linux file managers list it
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
}
