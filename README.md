# SSHFS boot timing fix for Debian and Proxmox LXC

An SSHFS mount fails during boot, then succeeds on the first manual retry. Check **when the first mount attempt starts** relative to the service that configures the local network interface.

On Debian guests using ifupdown2, `network-online.target` can become active while `networking.service` is still configuring the interface. If the journal confirms this ordering, add [one drop-in](systemd/80-network-order.conf) to the affected mount.

```ini
[Unit]
Wants=networking.service
After=networking.service
```

This keeps the existing SSHFS options, application configuration and network stack intact. No fixed delay is needed on a healthy boot.

## Symptoms and requirements

- Debian with systemd and an existing SSHFS mount that works after boot.
- The guest uses a **oneshot** `networking.service` to configure the relevant interface. The reference environment is Debian 13 with systemd 257 and ifupdown2.
- Run the commands **inside the machine that owns the SSHFS mount**. For an in-guest LXC mount, use the container shell. A host bind mount belongs to the host.
- A reset, timeout or unreachable host alone cannot identify the cause. Check the sequence first.

## Diagnose the first attempt

Run from the repository root with access to the system journal. Replace the example path throughout.

```bash
bash bin/check-boot.sh /mnt/remote-data
```

The script reads systemd and the journal. Review output for private paths and hostnames before sharing it.

| Boot journal order | Interpretation |
|---|---|
| Mount fails → network setup finishes → retry succeeds | Local startup race is plausible. Check the dependencies below. |
| Network setup finishes → first mount succeeds → application starts | Expected sequence. No timing change needed. |
| Network setup finishes → mount fails | Check routes, DNS, authentication, host keys and remote SFTP availability. |
| Mount succeeds → expected files are absent | Check the remote path, backing storage, bind mounts and SFTP chroot. |

`_netdev` marks a mount as network-dependent. The effective wait depends on what holds back `network-online.target`. For example, a guest with `ifupdown-wait-online.service` ordered before that target can behave differently from a guest where the target only wants `networking.service`.

**Wants** asks systemd to start the service. **After** orders the mount after the service's start job finishes. A failed network job can still be followed by a mount attempt. Neither directive proves that the remote server is ready.

If NetworkManager or systemd-networkd owns the interface, inspect its matching wait-online service instead. Do not start a second network manager for this workaround.

## Apply to one mount

Run as root from this repository after confirming the race. The block checks the generated mount type and refuses to overwrite an existing drop-in. It reloads systemd without restarting networking, remounting storage or rebooting the guest.

```bash
(
    set -eu
    path=/mnt/remote-data
    unit=$(systemd-escape --path --suffix=mount "$path")
    test "$(systemctl show "$unit" -p Type --value)" = fuse.sshfs || {
        echo "Expected a fuse.sshfs mount unit. Inspect systemctl cat first." >&2
        exit 1
    }
    test "$(systemctl show networking.service -p Type --value)" = oneshot
    systemctl is-active --quiet networking.service
    file="/etc/systemd/system/$unit.d/80-network-order.conf"
    test -s systemd/80-network-order.conf
    if test -e "$file" || test -L "$file"; then
        echo "Already exists: $file" >&2
        exit 1
    fi
    install -D -m 0644 systemd/80-network-order.conf "$file"
    systemctl daemon-reload
    systemctl show "$unit" -p Wants -p After -p DropInPaths
)
```

Check that both lists contain `networking.service`. Use `systemd-escape` even for simple paths. A literal hyphen in a path component becomes `\x2d` in the unit name. The display from `systemctl show` may add quotes and escape backslashes.

## Verify after a clean restart

Schedule a maintenance window, finish any writes and restart the guest normally. Let the usual boot process request the mount. Avoid manual mounts during this test.

```bash
path=/mnt/remote-data
unit=$(systemd-escape --path --suffix=mount "$path")
bash bin/check-boot.sh "$path"
systemd-analyze critical-chain "$unit"
findmnt -rn -M "$path" -o TARGET,SOURCE,FSTYPE
```

1. The journal shows network initialization finishing before the **first** mount attempt.
2. The first attempt succeeds without a fallback retry. The latest activation timestamp alone can hide a previous failure.
3. Confirm the expected source and a known file as the application user. Check the application itself after the mount.

The ordering change was observed to prevent a first-attempt failure on a controlled guest restart. A simultaneous storage-server restart and a live network interruption are separate tests.

## Protect dependent services

For applications that must never start on an empty local directory, use an application drop-in like this example. Substitute the exact unit name produced by `systemd-escape` and an existing, readable file unique to the share.

```ini
[Unit]
BindsTo=mnt-remote\x2ddata.mount
After=mnt-remote\x2ddata.mount

[Service]
ExecStartPre=/usr/bin/mountpoint -q /mnt/remote-data
ExecStartPre=/usr/bin/test -r /mnt/remote-data/known-file
```

Apply the guard to each independent writer. Reload systemd after editing units. A service dependency can pull in a `noauto` mount. A mount marked `nofail` lets boot proceed even when that mount fails. An automount defers the attempt until first access, which may still occur early.

## Troubleshooting

- **Storage host starts later.** A separate retry policy can start the dependent services again after a failed mount. Test it with the server unavailable. A mount's `OnFailure=` does not cover a mounted share with missing files.
- **Mount active but I/O fails.** A stale FUSE mount can remain active. Check actual file access. SSHFS reconnect does not restore already open file handles.
- **Remote bind mounts.** Verify the server's backing filesystem and the directory visible over SFTP. A reachable empty directory can be the underlying mount point.
- **Database files.** Ordering cannot guarantee file locking or durability over SSHFS. Check application support before storing live databases on remote filesystems.
- **Dependency cycle.** Inspect the boot journal and remove this drop-in if the network service itself depends on the share.

## Rollback

Remove only the file created above, using the same mount path. The current mount stays in place.

```bash
(
    set -eu
    path=/mnt/remote-data
    unit=$(systemd-escape --path --suffix=mount "$path")
    file="/etc/systemd/system/$unit.d/80-network-order.conf"
    cmp systemd/80-network-order.conf "$file"
    rm -- "$file"
    systemctl daemon-reload
    systemctl show "$unit" -p After -p Wants -p DropInPaths
)
```

## References

- [systemd.mount on Debian 13](https://manpages.debian.org/trixie/systemd/systemd.mount.5.en.html)
- [systemd.unit dependency semantics](https://manpages.debian.org/trixie/systemd/systemd.unit.5.en.html)
- [SSHFS options and reconnect behavior](https://manpages.debian.org/trixie/sshfs/sshfs.1.en.html)
- [SQLite over a network](https://www.sqlite.org/useovernet.html)
