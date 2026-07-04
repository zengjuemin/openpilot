#!/usr/bin/env python3
"""Headless bridge driver: no TTY needed (run_bridge's keyboard thread requires one).
Starts the MetaDrive bridge, waits for the world, then auto-engages cruise
(Set then Resume), equivalent to pressing '2' then '1' in run_bridge.

If stdin is a real TTY (run in the foreground), keyboard control is enabled
after auto-engage: same keys as run_bridge (1/2/3 cruise, wasd manual, r reset,
i ignition, q quit). Run in the background (redirected stdin) for pure headless.

Usage (from repo root):
  OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES PYTHONPATH=$PWD \
    python openpilot/tools/sim/run_bridge_headless.py
"""
import sys
import time

from openpilot.tools.sim.run_bridge import create_bridge
from openpilot.tools.sim.bridge.common import control_cmd_gen


def main():
  queue, proc, bridge = create_bridge(dual_camera=True, high_quality=False)

  t0 = time.monotonic()
  while not bridge.started.value:
    if time.monotonic() - t0 > 300:
      print("TIMEOUT waiting for world", flush=True)
      bridge.shutdown()
      raise SystemExit(1)
    time.sleep(1)
  print("WORLD RUNNING (headless)", flush=True)

  # let openpilot settle before engaging
  time.sleep(15)
  print("sending cruise_down (Set)", flush=True)
  queue.put(control_cmd_gen("cruise_down"))
  time.sleep(2)
  print("sending cruise_up (Resume)", flush=True)
  queue.put(control_cmd_gen("cruise_up"))
  print("engage commands sent; bridge stays up.", flush=True)

  if sys.stdin.isatty():
    # foreground with a real TTY: hand over to the normal keyboard loop ('q' quits)
    from openpilot.tools.sim.lib.keyboard_ctrl import keyboard_poll_thread
    keyboard_poll_thread(queue)
    bridge.shutdown()

  proc.join()


# macOS uses the spawn start method: the __main__ guard is required,
# otherwise child processes re-import this module and crash.
if __name__ == '__main__':
  main()
