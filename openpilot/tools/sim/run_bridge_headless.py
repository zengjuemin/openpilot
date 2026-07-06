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
import threading
import time

from openpilot.cereal import messaging
from openpilot.tools.sim.run_bridge import create_bridge
from openpilot.tools.sim.bridge.common import QueueMessageType, control_cmd_gen


class KeyboardGate:
  """Queue proxy for the keyboard thread: '3' (cruise cancel) parks the reengage
  watchdog so manual WASD driving sticks; '1'/'2' hand control back to it."""
  def __init__(self, q, manual):
    self.q = q
    self.manual = manual

  def put(self, msg):
    if msg.type == QueueMessageType.CONTROL_COMMAND:
      if msg.info == "cruise_cancel":
        self.manual.set()
      elif msg.info in ("cruise_up", "cruise_down"):
        self.manual.clear()
    self.q.put(msg)


def reengage_watchdog(queue, manual):
  """Re-engage cruise if openpilot disengages (e.g. after an off-road respawn).
  Without this the car respawns on the road but sits parked forever.
  Paused while `manual` is set (user pressed 3) so it doesn't fight the user."""
  sm = messaging.SubMaster(['selfdriveState'])
  idle = 0
  while True:
    sm.update(1000)
    if manual.is_set():
      idle = 0
    elif sm['selfdriveState'].engageable and not sm['selfdriveState'].active:
      idle += 1
      if idle >= 3:
        print("watchdog: re-engaging cruise", flush=True)
        queue.put(control_cmd_gen("cruise_down"))
        time.sleep(1)
        queue.put(control_cmd_gen("cruise_up"))
        idle = 0
    else:
      idle = 0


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

  manual = threading.Event()
  threading.Thread(target=reengage_watchdog, args=(queue, manual), daemon=True).start()

  if sys.stdin.isatty():
    # foreground with a real TTY: hand over to the normal keyboard loop ('q' quits)
    from openpilot.tools.sim.lib.keyboard_ctrl import keyboard_poll_thread
    keyboard_poll_thread(KeyboardGate(queue, manual))
    bridge.shutdown()

  proc.join()


# macOS uses the spawn start method: the __main__ guard is required,
# otherwise child processes re-import this module and crash.
if __name__ == '__main__':
  main()
