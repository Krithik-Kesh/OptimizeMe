"""Suggest quitting inactive macOS apps with sustained high CPU usage."""

import argparse
from dataclasses import dataclass
import json
import math
import subprocess
import sys
import time


WORKSPACE = r"""
ObjC.import("AppKit");
function run(args) {
    const apps = $.NSWorkspace.sharedWorkspace.runningApplications.js;
    const snapshot = [];
    for (const app of apps) {
        if (Number(app.activationPolicy) !== 0) continue;
        const pid = Number(app.processIdentifier);
        const launched = Number(app.launchDate.timeIntervalSince1970);
        const active = Boolean(app.active);
        if (args.length) {
            if (pid === Number(args[0]) && launched === Number(args[1]) && !active) {
                return app.terminate ? "requested" : "declined";
            }
            continue;
        }
        if (!Number.isFinite(launched)) continue;
        snapshot.push({pid, launched, active, name: ObjC.unwrap(app.localizedName)});
    }
    return args.length ? "unavailable" : JSON.stringify(snapshot);
}
"""


def workspace(*args):
    return subprocess.check_output(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", WORKSPACE, *map(str, args)],
        text=True, timeout=10,
    ).strip()


def cpu_usage():
    output = subprocess.check_output(
        ["/bin/ps", "-ax", "-o", "pid=", "-o", "%cpu="], text=True, timeout=5,
    )
    return {int(pid): float(cpu) for pid, cpu in map(str.split, output.splitlines())}


@dataclass
class AppHistory:
    last_active: float
    mean: float = 0.0
    variance: float = 0.0
    samples: int = 0
    streak: int = 0
    last_prompt: float = -math.inf

    def observe(self, cpu, active, now, idle_seconds, floor):
        if active:
            self.last_active = now
        # Learn the usual background CPU level from the first few inactive samples.
        # Score later observations before updating so spikes cannot raise their own bar.
        idle = now - self.last_active >= idle_seconds
        upper = self.mean + 3 * math.sqrt(max(self.variance, 1))
        unusually_high = cpu >= 2 * floor or (self.samples >= 4 and cpu >= floor and cpu > upper)
        self.streak = self.streak + 1 if not active and unusually_high else 0
        if not active and not unusually_high:
            weight = 1 / (self.samples + 1) if self.samples < 4 else 0.15
            delta = cpu - self.mean
            self.mean += weight * delta
            self.variance = (1 - weight) * (self.variance + weight * delta**2)
            self.samples += 1
        return idle and self.streak >= 2 and now - self.last_prompt >= 600


def monitor(args):
    histories = {}
    print("Watching inactive apps. Press Ctrl+C to stop.", flush=True)
    while True:
        apps = json.loads(workspace())
        usage = cpu_usage()
        now = time.monotonic()
        live_keys = {(app["pid"], app["launched"]) for app in apps}
        histories = {key: history for key, history in histories.items() if key in live_keys}
        for app in apps:
            pid, launched = app["pid"], app["launched"]
            key = (pid, launched)
            if pid not in usage:
                continue
            history = histories.setdefault(key, AppHistory(now))
            cpu = usage[pid]
            if not history.observe(cpu, app["active"], now, args.idle_minutes * 60, args.cpu_percent):
                continue
            name = app["name"] or f"PID {pid}"
            name = "".join(char for char in name if char.isprintable())
            idle = (now - history.last_active) / 60
            baseline = (
                f"{history.mean:.1f}%" if history.samples >= 4 else "still learning"
            )
            print(f"{name} is using {cpu:.1f}% CPU (usual background level: "
                  f"{baseline}) and has been out of the foreground "
                  f"for at least {idle:.1f} min.", flush=True)
            history.last_prompt = now
            if args.report_only:
                continue
            if input(f"Ask {name} to quit? [y/N] ").strip().lower() == "y":
                outcome = workspace(pid, launched)
                print({
                    "requested": "Quit requested. The app may ask you to save your work.",
                    "declined": "macOS could not submit the quit request.",
                    "unavailable": "The app is now active or is no longer running.",
                }[outcome], flush=True)
            # A prompt can block for minutes. Refresh telemetry before suggesting another app.
            break
        time.sleep(args.interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=float, default=30, help="seconds between samples")
    parser.add_argument("--idle-minutes", type=float, default=5)
    parser.add_argument("--cpu-percent", type=float, default=25, help="minimum CPU percentage")
    parser.add_argument("--report-only", action="store_true", help="print suggestions without prompting")
    args = parser.parse_args()
    values = (args.interval, args.idle_minutes, args.cpu_percent)
    if not all(math.isfinite(value) and value > 0 for value in values):
        parser.error("Sampling interval, idle time, and CPU threshold must be positive and finite")
    if sys.platform != "darwin":
        parser.error("The app monitor requires macOS")
    if not args.report_only and not sys.stdin.isatty():
        parser.error("Run in an interactive terminal or pass --report-only")
    try:
        monitor(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, subprocess.SubprocessError, ValueError, EOFError) as exc:
        print(f"App monitor stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
