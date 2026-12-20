#!/usr/bin/env bash
# Run as the intended mount owner. No mount, network connection or config changes.
set -eu
failed=0
for tool in ssh sshfs fusermount3; do
    if ! command -v "$tool"; then
        printf 'Missing command: %s\n' "$tool" >&2
        failed=1
    fi
done
if [[ ! -c /dev/fuse ]]; then
    echo 'Missing FUSE character device: /dev/fuse' >&2
    failed=1
elif ! (exec 3<>/dev/fuse); then
    echo 'Cannot open /dev/fuse. Check container and device permissions.' >&2
    failed=1
else
    echo 'FUSE device opened successfully.'
fi
if (( failed )); then exit 1; fi
echo 'Local prerequisites passed. A real mount still needs to be tested.'
