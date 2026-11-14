"""``scripts/demo.sh`` = ``python -m piad_ec.ops``:

  check                                   environment, configuration, models, demo data, GPU, ports, disk
  reset INSTANCE --confirm INSTANCE       archive data/app/INSTANCE (fresh database next start; nothing deleted)
  up [INSTANCE] [--port P --cloud-port Q --quick --foreground --llm --llm-port R]
                                          start cloud service, (optional) local language model, then backend;
                                          wait for readiness; print summary
  down [INSTANCE]                         stop backend (drains active work), language model, then cloud service
  cloud-stop [INSTANCE] / cloud-start [INSTANCE]
                                          stop / restart only the cloud service (genuine outage for the demonstration)
  present [INSTANCE] [--filter --interval-ms N]
                                          presenter sequence of the main video (pre-recorded Parts images, genuine
                                          cloud outage); Enter advances each step
  status [INSTANCE]                       what is running, readiness, active session
  validate-session INSTANCE SESSION_ID    stored-record report of one acquisition session (camera validation)
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import time

from piad_ec.ops.core import (OpsError, check, cloud_start, cloud_stop, down, for_platform, llm_checks, reset, status,
                              up, validate_session)

SYM = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}


def _print_check(results) -> bool:
    for r in results:
        print(f"[{SYM[r['status']]}] {r['name']}: {r['detail']}" + (f"\n        fix: {for_platform(r['fix'])}" if r["fix"] and r["status"] != "ok" else ""))
    fails = sum(r["status"] == "fail" for r in results)
    warns = sum(r["status"] == "warn" for r in results)
    print(f"\n{len(results)} checks: {fails} failed, {warns} warnings")
    return fails == 0


def _summary(st: dict) -> None:
    s = st["summary"]
    print("\n" + "=" * 72)
    print(f" PIAD Inspect is ready (instance '{st['instance']}', start-up {st['startup_s']['total']} s)")
    print(f" Dashboard:   {st['dashboard_url']}")
    print(for_platform(f" From a laptop: ssh -N -L {st['app_port']}:127.0.0.1:{st['app_port']} <user>@<workstation>   then open "
                       f"http://localhost:{st['app_port']}/app/"))
    print(f" Edge models: {'; '.join(s['edge_models'])}   (EXPERIMENTAL pilot)")
    print(f" Cloud:       PatchCore service {s['cloud']}")
    print(f" Routing:     {'; '.join(s['routing'])}   (DEMO policy, not a calibrated production policy)")
    print(f" Assistant:   {s['assistant']}")
    if s.get("timing"):
        print(f" Timing:      {s['timing']}")
    print(" Actuator:    simulated (no physical actuator is driven)")
    print(for_platform(f" Stop:        scripts/demo.sh down {st['instance']}"))
    print("=" * 72)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts/demo.sh", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--quick", action="store_true", help="do not re-hash the checkpoints")
    c.add_argument("--port", type=int, default=8000)
    c.add_argument("--cloud-port", type=int, default=8001)
    c.add_argument("--llm", action="store_true", help="also check the optional local language model")
    c.add_argument("--llm-port", type=int, default=8002)
    c.add_argument("--app-config", default="configs/app/default.yaml", help="backend configuration to check")
    r = sub.add_parser("reset")
    r.add_argument("instance")
    r.add_argument("--confirm", default=None, help="repeat the instance name to confirm")
    u = sub.add_parser("up")
    u.add_argument("instance", nargs="?", default="demo")
    u.add_argument("--port", type=int, default=8000)
    u.add_argument("--cloud-port", type=int, default=8001)
    u.add_argument("--categories", default=None, help="cloud categories to load (default: all configured)")
    u.add_argument("--quick", action="store_true", help="skip checkpoint re-hashing in the pre-start checks")
    u.add_argument("--foreground", action="store_true", help="stay attached; Ctrl-C stops the stack gracefully")
    u.add_argument("--llm", action="store_true", help="also start the optional local language model for the assistant")
    u.add_argument("--llm-port", type=int, default=8002)
    u.add_argument("--app-config", default="configs/app/default.yaml",
                   help="backend configuration (default configs/app/default.yaml; Windows CPU demo: "
                        "configs/app/windows_cpu_demo.yaml)")
    for name in ("cloud-stop", "cloud-start"):
        x = sub.add_parser(name)
        x.add_argument("instance", nargs="?", default="demo")
    pr = sub.add_parser("present")
    pr.add_argument("instance", nargs="?", default="demo")
    pr.add_argument("--filter", action="store_true", help="include the EXPERIMENTAL Filter lighting segment")
    pr.add_argument("--interval-ms", type=int, default=1500, help="time between images of the Parts line (default 1500)")
    pr.add_argument("--outage-interval-ms", type=int, default=800,
                    help="time between images during the cloud outage step (default 800)")
    d = sub.add_parser("down")
    d.add_argument("instance", nargs="?", default="demo")
    s = sub.add_parser("status")
    s.add_argument("instance", nargs="?", default="demo")
    v = sub.add_parser("validate-session")
    v.add_argument("instance")
    v.add_argument("session_id")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "check":
            res = check(app_config=a.app_config, app_port=a.port, cloud_port=a.cloud_port, verify_checkpoints=not a.quick)
            return 0 if _print_check(res + (llm_checks(a.llm_port) if a.llm else [])) else 1
        if a.cmd == "reset":
            if a.confirm is None and sys.stdin.isatty():
                try:
                    a.confirm = input(f"Archive data/app/{a.instance}/ (a fresh database is used next start; nothing is deleted).\n"
                                      f"Type the instance name to confirm: ").strip()
                except EOFError:                 # no input (Windows reports the NUL device as a terminal): not confirmed
                    a.confirm = None
            print(json.dumps(reset(a.instance, a.confirm), indent=1))
            return 0
        if a.cmd == "up":
            st = up(a.instance, app_port=a.port, cloud_port=a.cloud_port, categories=a.categories, quick=a.quick,
                    llm=a.llm, llm_port=a.llm_port, app_config=a.app_config)
            _summary(st)
            if a.foreground:
                stop = {"flag": False}
                signal.signal(signal.SIGINT, lambda *x: stop.update(flag=True))
                signal.signal(signal.SIGTERM, lambda *x: stop.update(flag=True))
                print("(foreground: Ctrl-C stops the stack gracefully)")
                while not stop["flag"] and status(a.instance).get("backend_alive"):
                    time.sleep(1)
                print("stopping ...")
                print(json.dumps(down(a.instance), indent=1))
            return 0
        if a.cmd == "down":
            print("stopping the backend (active acquisition is drained first), then the cloud service ...")
            print(json.dumps(down(a.instance), indent=1))
            return 0
        if a.cmd == "present":
            from piad_ec.ops.present import run_sequence
            st = status(a.instance)
            if not st.get("running"):
                raise OpsError(f"instance '{a.instance}' is not running", f"scripts/demo.sh up {a.instance}")

            def pause(title):
                print("\n" + "-" * 72 + f"\n{title}")
                input("   Press Enter to start this step ... ")
            out = run_sequence(a.instance, st["app_port"], pause=pause, interval_ms=a.interval_ms, with_filter=a.filter,
                               outage_interval_ms=a.outage_interval_ms)
            print("\nSequence finished. Examples:", json.dumps(out["examples"], indent=1))
            return 0
        if a.cmd == "cloud-stop":
            print(json.dumps(cloud_stop(a.instance), indent=1))
            return 0
        if a.cmd == "cloud-start":
            print(json.dumps(cloud_start(a.instance), indent=1))
            return 0
        if a.cmd == "status":
            print(json.dumps(status(a.instance), indent=1))
            return 0
        if a.cmd == "validate-session":
            print(json.dumps(validate_session(a.instance, a.session_id), indent=1, default=str))
            return 0
    except OpsError as e:
        print(f"ERROR: {for_platform(e.message)}" + (f"\n  what to do: {for_platform(e.fix)}" if e.fix else ""),
              file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
