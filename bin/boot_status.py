"""Classify the first recorded SSHFS start job in the current boot."""
import json
import subprocess
import sys

# systemd sd-messages.h: UNIT_STARTING, UNIT_STARTED, UNIT_FAILED
START = "7d4958e842da4a758f6c1cdc7b36dcc5"
OK = "39f53479d3a045ac8e11786248231fbf"
FAIL = "be02cf6855d2428ba40df7e9d022f03d"
NET = "networking.service"


def classify(unit, records):
    starts, ends, network = [], [], []
    for row in records:
        name, kind = row.get("UNIT"), row.get("MESSAGE_ID")
        if row.get("_PID") != "1" or name not in (unit, NET):
            continue
        if kind not in (START, OK, FAIL):
            continue
        stamp = int(row["__MONOTONIC_TIMESTAMP"])
        if stamp <= 0:
            return 5, "UNKNOWN: invalid journal timestamp"
        if name == NET:
            if kind == OK:
                network.append(stamp)
        elif kind == START:
            starts.append(stamp)
        else:
            ends.append((stamp, kind))

    if not starts or not network or not ends:
        return 5, "UNKNOWN: need network completion, mount start and mount result"
    first = starts[0]
    if ends[0][0] < first:
        return 5, "UNKNOWN: incomplete first job in retained journal"
    delta = first - network[0]
    repeated = len(starts) > 1 or any(k == FAIL for _, k in ends)
    detail = f"first mount minus network completion = {delta} us"
    if delta < 0:
        suffix = " (failure or repeat also recorded)" if repeated else ""
        return 3, f"EARLY: {detail}{suffix}"
    if repeated or len(ends) != 1:
        return 4, f"REVIEW: failure or multiple mount jobs recorded, {detail}"
    return 0, f"OK: one recorded successful mount job, {detail}"


def main(unit):
    try:
        props = subprocess.check_output(
            ["systemctl", "show", unit, "-p", "ActiveState", "-p", "Type"],
            text=True, timeout=15)
        if "ActiveState=active" not in props.splitlines():
            return 1, "INACTIVE: mount unit is not active"
        if "Type=fuse.sshfs" not in props.splitlines():
            return 5, "UNKNOWN: expected a fuse.sshfs mount"
        lines = subprocess.check_output(
            ["journalctl", "-b", "--no-pager", "-o", "json", "_PID=1",
             "UNIT=" + NET, "UNIT=" + unit], text=True, timeout=30)
        return classify(unit, (json.loads(line) for line in lines.splitlines()))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return 5, f"UNKNOWN: cannot read boot evidence ({type(exc).__name__})"


if __name__ == "__main__":
    code, message = main(sys.argv[1])
    print(message)
    sys.exit(code)
