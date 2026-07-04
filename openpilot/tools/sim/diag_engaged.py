#!/usr/bin/env python3
"""Sample selfdriveState/onroadEvents for 8s, report engageable + blocking events.

Usage (from repo root, while sim + bridge are running):
  PYTHONPATH=$PWD python openpilot/tools/sim/diag_engaged.py
"""
import time

from openpilot.cereal import messaging

SERVICES = ['selfdriveState', 'onroadEvents', 'controlsState', 'carState',
            'liveParameters', 'pandaStates', 'livePose', 'liveCalibration',
            'radarState', 'modelV2']


def main():
  sm = messaging.SubMaster(SERVICES)
  t_end = time.monotonic() + 8.0
  last_events = []
  while time.monotonic() < t_end:
    sm.update(100)
    if sm.updated['onroadEvents']:
      last_events = list(sm['onroadEvents'])

  ss = sm['selfdriveState']
  print(f"engageable = {ss.engageable}")
  print(f"enabled    = {ss.enabled}")
  print(f"state      = {ss.state}")
  print(f"alertText  = {ss.alertText1!r} / {ss.alertText2!r}")
  print()
  print(f"{'service':<16} {'alive':<6} {'valid':<6} freq_ok")
  for s in SERVICES:
    print(f"{s:<16} {str(sm.alive[s]):<6} {str(sm.valid[s]):<6} {sm.freq_ok[s]}")
  print()
  if last_events:
    print("onroadEvents:")
    for e in last_events:
      flags = [f for f in ('noEntry', 'immediateDisable', 'softDisable', 'userDisable') if getattr(e, f)]
      print(f"  {e.name} {flags}")
  else:
    print("onroadEvents: (none)")


if __name__ == '__main__':
  main()
