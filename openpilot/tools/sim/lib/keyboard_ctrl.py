import os
import select
import sys
import termios
import time

from multiprocessing import Queue
from termios import (BRKINT, CS8, CSIZE, ECHO, ICANON, ICRNL, IEXTEN, INPCK,
                     ISTRIP, IXON, PARENB, VMIN, VTIME)
from typing import NoReturn

from openpilot.tools.sim.bridge.common import QueueMessage, control_cmd_gen

# Indexes for termios list.
IFLAG = 0
OFLAG = 1
CFLAG = 2
LFLAG = 3
ISPEED = 4
OSPEED = 5
CC = 6


KEYBOARD_HELP = """
  | key  |   functionality       |
  |------|-----------------------|
  |  1   | Cruise Resume / Accel |
  |  2   | Cruise Set    / Decel |
  |  3   | Cruise Cancel         |
  |  r   | Reset Simulation      |
  |  i   | Toggle Ignition       |
  |  q   | Exit all              |
  | wasd | Control manually      |
"""

# one-shot: fired once per keypress (key repeat still re-fires, matching the
# original getch loop). continuous: held-state — emit every tick while held,
# stop ~HELD_TIMEOUT after release. steer ramps with hold duration so a/d is
# actually visible (bridge multiplies steer by -40, so ±0.15 = ±6° — too small;
# ramping to ±1.0 = ±40° gives usable manual steering).
ONE_SHOT = {
  '1': 'cruise_up',
  '2': 'cruise_down',
  '3': 'cruise_cancel',
  'i': 'ignition',
  'r': 'reset',
  'z': 'blinker_left',
  'x': 'blinker_right',
}
CONTINUOUS_FULL = {'w': 'throttle_1.0', 's': 'brake_1.0'}  # full-on while held
STEER_KEYS = {'a': -1.0, 'd': 1.0}  # sign matches legacy steer_-0.15 / steer_0.15
STEER_RAMP_TIME = 0.5  # seconds held -> full steer
HELD_TIMEOUT = 0.5  # must exceed OS initial key-repeat delay (~300-500ms)
TICK = 0.05


def print_keyboard_help():
  print(f"Keyboard Commands:\n{KEYBOARD_HELP}")

def keyboard_poll_thread(q: 'Queue[QueueMessage]') -> None:
  print_keyboard_help()
  debug = bool(os.environ.get("DEBUG_KBD"))

  stdin_fd = sys.stdin.fileno()
  old_settings = termios.tcgetattr(stdin_fd)
  try:
    mode = old_settings.copy()
    mode[IFLAG] &= ~(BRKINT | ICRNL | INPCK | ISTRIP | IXON)
    mode[CFLAG] &= ~(CSIZE | PARENB)
    mode[CFLAG] |= CS8
    mode[LFLAG] &= ~(ECHO | ICANON | IEXTEN)
    mode[CC][VMIN] = 0
    mode[CC][VTIME] = 0
    termios.tcsetattr(stdin_fd, termios.TCSAFLUSH, mode)

    # key -> (first_seen, last_seen) monotonic
    held: dict[str, tuple[float, float]] = {}

    while True:
      # drain all available chars (OS key repeat produces a burst)
      while select.select([stdin_fd], [], [], 0.0)[0]:
        ch = os.read(stdin_fd, 1).decode(errors='ignore')
        if not ch:
          break
        if ch == 'q':
          q.put(control_cmd_gen("quit"))
          return
        if debug:
          print(f"[kbd] recv {ch!r}", flush=True)
        if ch in ONE_SHOT:
          q.put(control_cmd_gen(ONE_SHOT[ch]))
        now = time.monotonic()
        if ch in CONTINUOUS_FULL or ch in STEER_KEYS:
          prev = held.get(ch)
          held[ch] = (prev[0] if prev else now, now)

      now = time.monotonic()
      for ch in list(held):
        if now - held[ch][1] > HELD_TIMEOUT:
          del held[ch]

      for ch, cmd in CONTINUOUS_FULL.items():
        if ch in held:
          q.put(control_cmd_gen(cmd))
          if debug:
            print(f"[kbd] emit {cmd}", flush=True)
      for ch, sign in STEER_KEYS.items():
        if ch in held:
          mag = min((now - held[ch][0]) / STEER_RAMP_TIME, 1.0)
          q.put(control_cmd_gen(f"steer_{sign * mag}"))
          if debug:
            print(f"[kbd] emit steer_{sign * mag:.2f}", flush=True)

      time.sleep(TICK)
  finally:
    termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_settings)

def test(q: 'Queue[str]') -> NoReturn:
  while True:
    print([q.get_nowait() for _ in range(q.qsize())] or None)
    time.sleep(0.25)

if __name__ == '__main__':
  # ponytail: verify coverage — union of ONE_SHOT + CONTINUOUS + 'q' matches the
  # documented key set, so no documented key silently does nothing.
  documented = set("123riqxzwasd")
  handled = set(ONE_SHOT) | set(CONTINUOUS_FULL) | set(STEER_KEYS) | {'q'}
  assert handled == documented, f"key coverage mismatch: {documented ^ handled}"
  print("key coverage OK:", sorted(handled))

  from multiprocessing import Process, Queue
  q: 'Queue[QueueMessage]' = Queue()
  p = Process(target=test, args=(q,))
  p.daemon = True
  p.start()

  keyboard_poll_thread(q)
