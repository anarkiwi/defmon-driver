"""Live smoke for :mod:`vice_driver.coverage`.

Boots defMON in asid-vice, installs a Coverage harness over the player
band, and validates per-action attribution:

  - install covers the 176 pages of $1000-$BFFF, a checkpoint per byte
  - play_from_cursor produces non-zero hits AND at least one page in the
    $80-$9F player-loop band lights up
  - stop_playback also produces hits
  - an idle pass of the editor's main loop returns coherent numbers
    (sanity, not a hard threshold)
  - remove() leaves none of the harness's checkpoints behind

This is a wrapper smoke, not a behaviour test — we don't care about
sound, only that page deltas + cpuhistory PCs come back with plausible
shape.

Run:  python -m defmon_driver.smoke_coverage
"""

from __future__ import annotations

import logging
import sys
import traceback
from pathlib import Path

from vice_driver.coverage import ActionCoverage, Coverage, aggregate, union_pcs

from ._smoke_support import section, smoke_main, smoke_result, smoke_session

log = logging.getLogger("test-coverage")

EXPECTED_PAGE_COUNT = 0xC0 - 0x10  # 176 pages over $1000-$BFFF
PLAYER_BAND = range(0x80, 0xA0)  # player loop is in $8xxx-$9xxx
IDLE_TIMEOUT_S = 1.5  # emulated: the main loop scans the keyboard every frame


def fmt_action(ac: ActionCoverage) -> str:
    top_pages = sorted(ac.page_hits.items(), key=lambda kv: kv[1], reverse=True)[:6]
    pages = ", ".join(f"${p:02x}xx={n}" for p, n in top_pages)
    return (
        f"{ac.name:24s} hits={ac.total_hits:>10d}  "
        f"pages={len(ac.page_hits):>3d}  "
        f"exec_pcs={len(ac.executed_pcs):>5d}  "
        f"hist_pcs={len(ac.cpuhistory_pcs):>4d}  "
        f"cycles={ac.cycles_elapsed:>10d}\n"
        f"      hottest: {pages}"
    )


def run(d64_path: Path, port: int) -> int:
    failures: list[str] = []
    try:
        with smoke_session(
            d64_path,
            port=port,
            prefix="defmon-cov-",
            cleanup_workdir=False,
        ) as s:
            bm, d = s.bm, s.d
            section(f"CONTAINER {s.container.container_id} on :{port}")

            section("BOOT")
            head = s.boot_snapshot.lines()[0].strip() if s.boot_snapshot.lines() else ""
            print(f"  boot header: {head!r}")

            section("INSTALL coverage")
            cov = Coverage(bm)
            pre = {cp.checknum for cp in bm.checkpoint_list()}
            cov.install()
            installed = {cp.checknum for cp in bm.checkpoint_list()} - pre
            cov_count = cov.checkpoint_count
            try:
                print(
                    f"  installed {cov_count} checkpoints "
                    f"({cov.granularity}-granular) covering {cov.page_count} "
                    f"pages over ${cov.start:04x}-${cov.end:04x}"
                )
                if cov.page_count != EXPECTED_PAGE_COUNT:
                    failures.append(f"expected {EXPECTED_PAGE_COUNT} pages, got {cov.page_count}")

                section("MEASURE: idle baseline")
                ac_idle = cov.measure(lambda: d.next_scan(IDLE_TIMEOUT_S), "<idle>")
                print("  " + fmt_action(ac_idle))

                section("MEASURE: play_from_cursor")
                ac_play = cov.measure(d.play_from_cursor, "play_from_cursor")
                print("  " + fmt_action(ac_play))
                if ac_play.total_hits == 0:
                    failures.append(
                        "play_from_cursor produced zero hits — player not "
                        "running, or page checkpoints not firing"
                    )
                player_pages = [p for p in ac_play.page_hits if p in PLAYER_BAND]
                if not player_pages:
                    failures.append(
                        "play_from_cursor: no hits in player band $80-$9F — "
                        "page attribution wrong, or player band assumption stale"
                    )
                else:
                    hottest_player = max(player_pages, key=lambda p: ac_play.page_hits[p])
                    print(
                        f"  player band: {len(player_pages)} pages active; "
                        f"hottest ${hottest_player:02x}xx="
                        f"{ac_play.page_hits[hottest_player]}"
                    )

                section("MEASURE: stop_playback")
                ac_stop = cov.measure(d.stop_playback, "stop_playback")
                print("  " + fmt_action(ac_stop))
                if ac_stop.total_hits == 0:
                    failures.append("stop_playback produced zero hits")

                section("MEASURE: aggregate")
                agg = aggregate([ac_idle, ac_play, ac_stop])
                pcs_union = union_pcs([ac_idle, ac_play, ac_stop])
                print(
                    f"  combined: {len(agg)} pages touched, "
                    f"{sum(agg.values())} total hits, "
                    f"{len(pcs_union)} distinct PCs in cpuhistory"
                )
            finally:
                cov.remove()

            # The driver's own stop checkpoints stay, disabled, for reuse.
            leaked = installed & {cp.checknum for cp in bm.checkpoint_list()}
            print(f"  after remove(): {len(leaked)} of {len(installed)} coverage checkpoints live")
            if len(installed) != cov_count:
                failures.append(f"installed {len(installed)} checkpoints, expected {cov_count}")
            if leaked:
                failures.append(f"leak: {len(leaked)} coverage checkpoint(s) remain")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        failures.append(f"top-level: {e}")

    return smoke_result(failures, "coverage harness validated live.")


def main(argv: list[str] | None = None) -> int:
    return smoke_main(run, __doc__, argv)


if __name__ == "__main__":
    sys.exit(main())
