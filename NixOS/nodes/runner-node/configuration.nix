{ config, pkgs, ... }:

{
  imports = [
    ../../common.nix
    ./hardware-configuration.nix
  ];

  # Bootloader
  boot.loader.grub.enable = true;
  boot.loader.grub.device = "/dev/sda";
  boot.loader.grub.useOSProber = true;

  networking.hostName = "runner-node";

  # A job that outgrows the RAM must not freeze the VM: without swap the kernel thrashes
  # on its page cache instead of killing anything. zram gives it room to breathe and
  # earlyoom kills the largest process before the system stops responding.
  zramSwap.enable = true;
  services.earlyoom.enable = true;

  # Defense-in-depth egress isolation: allow outbound traffic to the internet,
  # local DHCP/DNS/NTP, and the required infra-node endpoints only (Dockhand
  # webhooks :3000, ntfy :2586, Loki :3100). Reject all other outbound traffic
  # to RFC 1918, Tailscale/CGNAT, link-local, and IPv6 ULA ranges.
  networking.firewall.extraCommands = ''
    iptables -w -N runner-egress 2>/dev/null || iptables -w -F runner-egress
    iptables -w -C OUTPUT -j runner-egress 2>/dev/null || iptables -w -I OUTPUT 1 -j runner-egress

    # Loopback and replies to inbound connections (SSH, VictoriaMetrics scrapes)
    iptables -w -A runner-egress -o lo -j RETURN
    iptables -w -A runner-egress -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN

    # Local network essentials (DHCP, DNS, NTP)
    iptables -w -A runner-egress -p udp --sport 68 --dport 67 -j RETURN
    iptables -w -A runner-egress -p udp --dport 53 -j RETURN
    iptables -w -A runner-egress -p tcp --dport 53 -j RETURN
    iptables -w -A runner-egress -p udp --dport 123 -j RETURN

    # Required infra-node endpoints: Dockhand webhooks, ntfy, Loki
    iptables -w -A runner-egress -d 10.1.23.184 -p tcp --dport 3000 -j RETURN
    iptables -w -A runner-egress -d 10.1.23.184 -p tcp --dport 2586 -j RETURN
    iptables -w -A runner-egress -d 10.1.23.184 -p tcp --dport 3100 -j RETURN

    # Reject all other outbound traffic to private, Tailscale/CGNAT, and link-local ranges
    iptables -w -A runner-egress -d 10.0.0.0/8 -j REJECT --reject-with icmp-admin-prohibited
    iptables -w -A runner-egress -d 172.16.0.0/12 -j REJECT --reject-with icmp-admin-prohibited
    iptables -w -A runner-egress -d 192.168.0.0/16 -j REJECT --reject-with icmp-admin-prohibited
    iptables -w -A runner-egress -d 100.64.0.0/10 -j REJECT --reject-with icmp-admin-prohibited
    iptables -w -A runner-egress -d 169.254.0.0/16 -j REJECT --reject-with icmp-admin-prohibited

    # IPv6 private ULA egress block (keeps link-local fe80::/10 intact for NDP)
    ip6tables -w -N runner-egress 2>/dev/null || ip6tables -w -F runner-egress
    ip6tables -w -C OUTPUT -j runner-egress 2>/dev/null || ip6tables -w -I OUTPUT 1 -j runner-egress
    ip6tables -w -A runner-egress -o lo -j RETURN
    ip6tables -w -A runner-egress -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
    ip6tables -w -A runner-egress -p udp --dport 53 -j RETURN
    ip6tables -w -A runner-egress -p tcp --dport 53 -j RETURN
    ip6tables -w -A runner-egress -p udp --dport 123 -j RETURN
    ip6tables -w -A runner-egress -d fc00::/7 -j REJECT --reject-with icmp6-adm-prohibited
  '';

  networking.firewall.extraStopCommands = ''
    while iptables -w -D OUTPUT -j runner-egress 2>/dev/null; do :; done
    iptables -w -F runner-egress 2>/dev/null || true
    iptables -w -X runner-egress 2>/dev/null || true

    while ip6tables -w -D OUTPUT -j runner-egress 2>/dev/null; do :; done
    ip6tables -w -F runner-egress 2>/dev/null || true
    ip6tables -w -X runner-egress 2>/dev/null || true
  '';
}
