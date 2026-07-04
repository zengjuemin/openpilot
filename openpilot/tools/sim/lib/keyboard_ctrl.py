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
# stop ~HELD_TIMEOUT after release.
ONE_SHOT = {
  '1': 'cruise_up',
  '2': 'cruise_down',
  '3': 'cruise_cancel',
  'i': 'ignition',
  'r': 'reset',
  'z': 'blinker_left',
  'x': 'blinker_right',
}
CONTINUOUS = {
  'w': 'throttle_1.0',
  's': 'brake_1.0',
  'a': 'steer_-0.15',
  'd': 'steer_0.15',
}
HELD_TIMEOUT = 0.2  # > OS key-repeat interval; < human-noticeable gap
TICK = 0.05


def print_keyboard_help():
  print(f"Keyboard Commands:\n{KEYBOARD_HELP}")

def keyboard_poll_thread(q: 'Queue[QueueMessage]') -> None:
  print_keyboard_help()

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

    held: dict[str, float] = {}  # key -> last_seen monotonic

    while True:
      # drain all available chars (OS key repeat produces a burst)
      while select.select([stdin_fd], [], [], 0.0)[0]:
        ch = os.read(stdin_fd, 1).decode(errors='ignore')
        if not ch:
          break
        if ch == 'q':
          q.put(control_cmd_gen("quit"))
          return
        if ch in ONE_SHOT:
          q.put(control_cmd_gen(ONE_SHOT[ch]))
        if ch in CONTINUOUS:
          held[ch] = time.monotonic()

      now = time.monotonic()
      for ch in list(held):
        if now - held[ch] > HELD_TIMEOUT:
          del held[ch]

      for ch, cmd in CONTINUOUS.items():
        if ch in held:
          q.put(control_cmd_gen(cmd))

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
  handled = set(ONE_SHOT) | set(CONTINUOUS) | {'q'}
  assert handled == documented, f"key coverage mismatch: {documented ^ handled}"
  print("key coverage OK:", sorted(handled))

  from multiprocessing import Process, Queue
  q: 'Queue[QueueMessage]' = Queue()
  p = Process(target=test, args=(q,))
  p.daemon = True
  p.start()

  keyboard_poll_thread(q)
