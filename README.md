# SSHFS boot timing fix for Debian and Proxmox LXC

An SSHFS mount fails during boot, then succeeds on the first manual retry. Check **when the first mount attempt starts** relative to the service that configures the local network interface.

On Debian guests using ifupdown2, `network-online.target` can become active while `networking.service` is still configuring the interface. If the journal confirms this ordering, add [one drop-in](systemd/80-network-order.conf) to the affected mount.

```ini
[Unit]
Wants=networking.service
After=networking.service
```

This keeps the existing SSHFS options, application configuration and network stack intact. No fixed delay is needed on a healthy boot.

**Already have a working mount?** [Diagnose the first attempt](#diagnose-the-first-attempt) and use only the [ordering fix](#apply-to-one-mount). For a new setup, follow the [complete configuration](#complete-configuration) below.

## Symptoms and requirements

- Debian with systemd and SSHFS, working FUSE access and non-interactive SSH authentication.
- The guest uses a **oneshot** `networking.service` to configure the relevant interface. The reference environment is Debian 13 with systemd 257 and ifupdown2.
- Run the commands **inside the machine that owns the SSHFS mount**. For an in-guest LXC mount, use the container shell. A host bind mount belongs to the host.
- A reset, timeout or unreachable host alone cannot identify the cause. Check the sequence first.

## FUSE prerequisites

SSHFS uses **FUSE** on the SSHFS client. On Debian 13, `sshfs` pulls in `fuse3`. The filesystem type used below is `fuse.sshfs`. No separate package named `fusefs` is required. The remote server needs SFTP access to the data.

### Proxmox host (only for an in-guest mount)

Inspect the existing configuration on the **host**.

```bash
read -r -p 'Container ID: ' ct
pct config "$ct" | grep -E '^(features|unprivileged|mp[0-9]+):'
```

For the standard in-guest setup, look for `fuse=1` in `features`. If missing, use **Container → Options → Features → FUSE**. Preserve all other feature flags. Schedule a full stop and start of the guest after changing this setting. Avoid replacing the entire features list with a single flag.

> [!WARNING]
> Proxmox warns that freezing a container with active FUSE mounts can cause I/O deadlocks. Review snapshot and suspend backup arrangements before enabling FUSE. Where appropriate, mount on the host and pass the directory into the guest as a bind mount. In that case the SSHFS ordering fix belongs on the host. A guest cannot directly depend on a host systemd unit.

### Debian SSHFS client

Run [the local FUSE check](bin/check-fuse.sh) as the account that will mount the share, usually root for a system fstab entry.

```bash
bash bin/check-fuse.sh
```

The check opens and immediately closes `/dev/fuse`. It makes no SSH connection and changes no settings. If the commands are missing, install the packages on the client as root.

```bash
apt-get update && apt-get install --no-install-recommends sshfs openssh-client
```

A missing device or an access denial requires local troubleshooting first. For a non-root mount using `allow_other`, check the `user_allow_other` policy in `/etc/fuse.conf`. The root-mounted example needs no global policy change. Confirm that the mount works manually once the network is ready before investigating boot timing.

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

## Complete configuration

The example uses a Debian guest with an existing application and a background worker. Both need the same remote directory. Pick a storage path and service names once, then use them consistently across the files below.

```mermaid
flowchart TD
    N["networking.service finishes"] --> M["SSHFS mount attempt"]
    M -->|Success| G["Check mount and expected file"]
    G -->|Pass| A["Application and worker"]
    G -->|Fail| S["Block affected service startup"]
    M -->|Failure| R["Optional retry after 30 seconds"]
    R -->|Request services again| M
```

### 1. Define the mount in /etc/fstab

[Copyable fstab example](examples/fstab.sshfs) · **One line, one entry per mount point.** Keep a copy of the current file before editing. If an entry already exists, compare options in place. Do not append a duplicate or replace the entire file.

```fstab
backup@storage.example.com:/srv/data /mnt/remote-data fuse.sshfs rw,_netdev,noauto,nofail,allow_other,default_permissions,uid=1000,gid=1000,IdentityFile=/etc/ssh/sshfs_key,UserKnownHostsFile=/etc/ssh/sshfs_known_hosts,IdentitiesOnly=yes,StrictHostKeyChecking=yes,BatchMode=yes,ConnectTimeout=10,ServerAliveInterval=15,ServerAliveCountMax=3,nosuid,nodev,noexec,x-systemd.mount-timeout=30s 0 0
```

| Field or option | What to adapt |
|---|---|
| `backup@storage.example.com:/srv/data` | Use the account and path visible inside the SFTP session. A server-side chroot may expose a different path. |
| `/mnt/remote-data` | Use a dedicated local directory. Check for local files first. Mounting hides them until unmount. |
| `fuse.sshfs` and `_netdev` | Select SSHFS and mark this as a network filesystem. |
| `noauto,nofail` | The application requests the mount. Boot can proceed without the share. With no enabled consumer, `noauto` leaves the share unmounted. |
| `allow_other,default_permissions,uid=1000,gid=1000` | Example for a root-mounted share accessed by another local account. Check `id` for the service user. Local mapping cannot grant the remote SSH account additional rights. Restrict access to other local users where needed. |
| `IdentityFile` and `UserKnownHostsFile` | Use existing root-readable files. Keep the private key restricted and verify the host fingerprint independently before provisioning the host key. |
| `IdentitiesOnly=yes,StrictHostKeyChecking=yes,BatchMode=yes` | Select the configured identity, verify the host and fail without interactive prompts. |
| `ConnectTimeout=10,x-systemd.mount-timeout=30s` | Limit the SSH connection and the systemd mount job respectively. These are time limits, not boot delays. |
| `ServerAliveInterval=15,ServerAliveCountMax=3` | Detect an unresponsive SSH session. Keepalives do not remount a disconnected share. |
| `rw,nosuid,nodev,noexec` | Example for writable data. Use `ro` if possible. Check application requirements before adopting these flags. |

Run `findmnt --verify` after editing and review any warnings. Run `systemctl daemon-reload` to regenerate units. The following commands derive the unit name and show the effective definition.

```bash
path=/mnt/remote-data
unit=$(systemd-escape --path --suffix=mount "$path")
systemctl cat "$unit"
systemctl show "$unit" -p FragmentPath -p Type -p Wants -p After
```

For this path, systemd generates `mnt-remote\x2ddata.mount`. Do not edit the generated file under `/run`. Put customizations in `/etc/systemd/system`.

### 2. Connect the drop-ins

| Repository file | Destination relative to `/etc/systemd/system/` |
|---|---|
| [80-network-order.conf](systemd/80-network-order.conf) | `mnt-remote\x2ddata.mount.d/80-network-order.conf` |
| [90-sshfs-guard.conf](systemd/90-sshfs-guard.conf) | `example-app.service.d/90-sshfs-guard.conf` and `example-worker.service.d/90-sshfs-guard.conf` |
| [sshfs-data-retry.service](systemd/sshfs-data-retry.service) | `sshfs-data-retry.service` (optional) |
| [90-sshfs-retry.conf](systemd/90-sshfs-retry.conf) | `mnt-remote\x2ddata.mount.d/90-sshfs-retry.conf` (optional) |

1. [Install the ordering fix](#apply-to-one-mount) for the mount. Use the actual interface manager for your guest.
2. During a maintenance window, stop writers before changing the backing path. Install the [guard](#protect-dependent-services) for every consumer. Substitute the real service names, mount and known file. Keep existing service dependencies.
3. For automatic recovery from a failed mount, install the [retry pair](#optional-retry-after-a-mount-failure). Leave the oneshot service disabled. Its trigger is `OnFailure=`.
4. Run `systemctl daemon-reload`. Check the dependencies below before starting consumers. At least one guarded service must be enabled or requested at boot.
5. Start the intended consumers together with `systemctl start example-app.service example-worker.service` after replacing both names. Verify the expected source and application behavior. Then [test a clean boot](#verify-after-a-clean-restart).

```bash
unit=$(systemd-escape --path --suffix=mount /mnt/remote-data)
systemctl show "$unit" -p Wants -p After -p OnFailure -p DropInPaths
systemctl show example-app.service example-worker.service -p Id -p BindsTo -p After -p DropInPaths
```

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

Use the [application drop-in](systemd/90-sshfs-guard.conf) for each writer. The example expects an existing, nonempty regular file unique to the share. For a writer, add `ExecStartPre=/usr/bin/test -w /mnt/remote-data` and check any file that must be writable. A permissions check alone cannot prove that a remote write will succeed.

```ini
[Unit]
BindsTo=mnt-remote\x2ddata.mount
After=mnt-remote\x2ddata.mount

[Service]
ExecStartPre=/usr/bin/mountpoint -q /mnt/remote-data
ExecStartPre=/usr/bin/test -f /mnt/remote-data/known-file
ExecStartPre=/usr/bin/test -s /mnt/remote-data/known-file
ExecStartPre=/usr/bin/test -r /mnt/remote-data/known-file
```

Apply the guard to each independent writer. Reload systemd after editing units. A service dependency can pull in a `noauto` mount. A mount marked `nofail` lets boot proceed even when that mount fails. An automount defers the attempt until first access, which may still occur early.

## Optional retry after a mount failure

The [mount drop-in](systemd/90-sshfs-retry.conf) uses `OnFailure=sshfs-data-retry.service`. The [oneshot service](systemd/sshfs-data-retry.service) waits 30 seconds, then queues start jobs for both consumers. Their `BindsTo=` dependencies request the mount again. The normal start path has no sleep.

Use only services intended to start together. The retry can start a previously stopped worker. Stop pending retries before maintenance. Repeated failures can cause repeated connection attempts, including on authentication errors. This example has no retry budget and does not guarantee recovery after every outage.

Check both journals. An inactive oneshot after boot may already have run.

```bash
unit=$(systemd-escape --path --suffix=mount /mnt/remote-data)
journalctl -b --no-pager -o short-monotonic -u "$unit" -u sshfs-data-retry.service
```

## Troubleshooting

- **Storage host starts later.** A separate retry policy can start the dependent services again after a failed mount. Test it with the server unavailable. A mount's `OnFailure=` does not cover a mounted share with missing files.
- **Mount active but I/O fails.** A stale FUSE mount can remain active. Check actual file access. SSHFS reconnect does not restore already open file handles.
- **Remote bind mounts.** Verify the server's backing filesystem and the directory visible over SFTP. A reachable empty directory can be the underlying mount point.
- **Database files.** Ordering cannot guarantee file locking or durability over SSHFS. Check application support before storing live databases on remote filesystems.
- **Dependency cycle.** Inspect the boot journal and remove this drop-in if the network service itself depends on the share.

## Rollback

**Full example.** Stop any pending retry and all affected writers. Remove the retry trigger first, reload systemd, then remove the optional retry service and the guard files you installed. Stop the mount unit before restoring its previous `fstab` entry. Remove only this project's ordering file using the block below. Reload systemd and verify the original mount source before restarting writers. Leave unrelated drop-ins in place.

**Timing fix only.** Run this block from the repository root with the same mount path. The current mount stays in place.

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

- [Proxmox container features and FUSE warning](https://github.com/proxmox/pve-container/blob/master/src/PVE/LXC/Config.pm)
- [Debian 13 SSHFS dependencies](https://packages.debian.org/trixie/sshfs)
- [systemd.mount on Debian 13](https://manpages.debian.org/trixie/systemd/systemd.mount.5.en.html)
- [systemd.unit dependency semantics](https://manpages.debian.org/trixie/systemd/systemd.unit.5.en.html)
- [SSHFS options and reconnect behavior](https://manpages.debian.org/trixie/sshfs/sshfs.1.en.html)
- [SQLite over a network](https://www.sqlite.org/useovernet.html)
