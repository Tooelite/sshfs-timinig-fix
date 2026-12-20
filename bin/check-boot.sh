#!/usr/bin/env bash
# Read-only inspection. No mount, service restart or SSH connection.
set -euo pipefail
export SYSTEMD_PAGER=cat
strict=false
if [[ ${1:-} == --strict ]]; then
    strict=true
    shift
fi
if [[ $# != 1 || $1 != /* || $1 == / ]]; then
    echo "Usage: bash bin/check-boot.sh [--strict] /absolute/mount/path" >&2
    exit 2
fi
unit=$(systemd-escape --path --suffix=mount "$1") || exit 2
if [[ "$unit" == -.mount ]]; then exit 2; fi
if "$strict"; then
    exec python3 "$(dirname -- "$0")/boot_status.py" "$unit"
fi
printf 'Mount unit: %s\n' "$unit"
systemctl show "$unit" -p LoadState -p ActiveState -p Result -p Wants -p After -p OnFailure
systemctl show network-online.target -p Wants -p After
systemctl show networking.service -p LoadState -p Type -p ActiveState -p Result
printf '\nCurrent boot (including failed attempts)\n'
journalctl -b --no-pager -o short-monotonic -u networking.service -u "$unit"
printf '\nLatest activation\n'
done_us=$(systemctl show networking.service -p ActiveEnterTimestampMonotonic --value)
start_us=$(systemctl show "$unit" -p InactiveExitTimestampMonotonic --value)
if [[ $done_us =~ ^[1-9][0-9]*$ && $start_us =~ ^[1-9][0-9]*$ ]]; then
    printf 'Mount start minus network activation: %d microseconds\n' "$((start_us - done_us))"
else
    echo 'No comparable activation timestamps. Inspect the journal above.'
fi
if ! systemctl is-active --quiet "$unit"; then
    echo "Mount unit is inactive." >&2
    exit 1
fi
echo 'An active unit can be the result of a retry. Check the first attempt above.'
