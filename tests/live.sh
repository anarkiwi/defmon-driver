#!/bin/sh
# Run every live script against asid-vice. Usage: tests/live.sh DISK_DIR [PYTHON...]
# One verdict line per script; each script's output goes to DISK_DIR/<script>.log.
set -u
disks=$1
shift
[ $# -gt 0 ] || set -- python
plain="$disks/defmon-20201008.d64"
tunes="$disks/defmon-withtunes.d64"
failed=0
run() {
    name=$1
    shift
    start=$(date +%s)
    if "$@" >"$disks/$name.log" 2>&1; then verdict=PASS; else verdict=FAIL failed=1; fi
    echo "$verdict $name $(($(date +%s) - start))s"
    [ "$verdict" = PASS ] || tail -40 "$disks/$name.log"
}
run smoke "$@" -m defmon_driver.smoke "$plain"
run smoke_checkpoint_cpuhistory "$@" -m defmon_driver.smoke_checkpoint_cpuhistory "$plain"
run smoke_note_chord "$@" -m defmon_driver.smoke_note_chord "$plain"
run smoke_sidcall "$@" -m defmon_driver.smoke_sidcall "$plain"
run smoke_flush "$@" -m defmon_driver.smoke_flush "$plain"
run smoke_coverage "$@" -m defmon_driver.smoke_coverage "$plain"
run bootstrap_keycodes "$@" -m defmon_driver.bootstrap_keycodes --d64 "$tunes" --out "$disks/keycodes.json"
run calibrate_sidtab "$@" -m defmon_driver.calibrate_sidtab --d64 "$tunes" --out "$disks/sidtab.json"
run smoke_sidtab "$@" -m defmon_driver.smoke_sidtab --d64 "$tunes" --cal "$disks/sidtab.json"
exit $failed
