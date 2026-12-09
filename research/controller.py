"""Adaptive concurrency for a queue of user-supplied commands on macOS."""

import argparse
from collections import deque
import json
import math
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import time

ACTIONS = ("conserve", "balance", "boost")

# Read power source and charge from macOS. Missing values mean the reading is unknown.
def battery():
    try:
        report = subprocess.check_output(
            ["/usr/bin/pmset", "-g", "batt"], text=True, timeout=1,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    percent = re.search(r"(\d+)%", report)
    return "Battery Power" in report.splitlines()[0] if report else None, (
        int(percent[1]) if percent else None
    )


# Keep the feature order identical during training and live decisions.
def features(load, on_battery, charge, queued, responsiveness):
    return [
        1.0, min(load, 2.0), float(on_battery is True),
        (1 - charge / 100) if charge is not None else 0.0,
        min(queued / 12, 1.0), min(responsiveness, 2.0),
    ]


def dot(left, right):
    return sum(a * b for a, b in zip(left, right, strict=True))


class LinUCB:
    """Disjoint LinUCB with a rank-one update of each arm's inverse matrix."""

    def __init__(self):
        size = len(features(0, None, None, 0, 0))
        self.arms = {
            arm: {
                "inverse": [[float(i == j) for j in range(size)] for i in range(size)],
                "rewards": [0.0] * size,
            } for arm in ACTIONS
        }

    def choose(self, context, exploration=0.0):
        # Score each profile by its expected reward plus a bonus for uncertainty.
        def score(arm):
            state = self.arms[arm]
            projected = [dot(row, context) for row in state["inverse"]]
            uncertainty = math.sqrt(max(0, dot(context, projected)))
            return dot(state["rewards"], projected) + exploration * uncertainty

        return max(ACTIONS, key=score)

    def learn(self, arm, context, reward):
        state = self.arms[arm]
        inverse = state["inverse"]
        projected = [dot(row, context) for row in inverse]
        # Update the inverse directly so each observation avoids a matrix inversion.
        divisor = 1 + dot(context, projected)
        for i, row in enumerate(inverse):
            for j in range(len(row)):
                row[j] -= projected[i] * projected[j] / divisor
            state["rewards"][i] += reward * context[i]


def rule(context):
    _, load, on_battery, discharge, backlog, pressure = context
    if pressure >= 1 or load >= 0.9 or (on_battery and discharge >= 0.75):
        return "conserve"
    if on_battery or load >= 0.6 or backlog < 0.5:
        return "balance"
    return "boost"


def action_limits(max_workers):
    return dict(zip(ACTIONS, (1, (max_workers + 1) // 2, max_workers), strict=True))


def select(policy, context, model=None, exploration=0):
    if policy == "learned":
        return model.choose(context, exploration)
    if policy == "rules":
        return rule(context)
    return "balance"


class JobQueue:
    def __init__(self, jobs):
        self.pending = deque(jobs)
        self.running = []
        self.completed = 0
        self.failed = 0
        self.peak = 0

    def reap(self):
        active = []
        for job in self.running:
            status = job.poll()
            if status is None:
                active.append(job)
            elif status == 0:
                self.completed += 1
            else:
                self.failed += 1
        self.running = active

    def fill(self, limit):
        # A lower limit delays new jobs while existing jobs finish naturally.
        while self.pending and len(self.running) < limit:
            command = self.pending.popleft()
            try:
                self.running.append(subprocess.Popen(command))
            except OSError as exc:
                self.failed += 1
                print(f"Unable to launch {command[0]}: {exc}", file=sys.stderr)
        self.peak = max(self.peak, len(self.running))

    def close(self):
        for job in self.running:
            if job.poll() is None:
                job.terminate()
        for job in self.running:
            try:
                job.wait(timeout=1)
            except subprocess.TimeoutExpired:
                job.kill()
                job.wait()


def run(args):
    jobs = json.loads(args.jobs.read_text())
    if not isinstance(jobs, list) or not all(
        isinstance(job, list) and job and all(
            isinstance(arg, str) and "\0" not in arg for arg in job
        ) for job in jobs
    ):
        raise ValueError("Expected a JSON array of nonempty command argument arrays")
    model = None
    if args.policy == "learned":
        if args.model is None:
            raise ValueError("Learned policy requires --model")
        model = LinUCB()
        model.arms = json.loads(args.model.read_text())["arms"]
    queue = JobQueue(jobs)
    start = time.monotonic()
    cpu_start = time.process_time()
    mode = None
    next_sample = next_change = next_battery_read = 0
    on_battery = charge = None
    limits = action_limits(args.max_workers)
    try:
        while queue.pending or queue.running:
            queue.reap()
            now = time.monotonic()
            if queue.pending and now >= next_sample:
                # Cache the battery reading to avoid launching pmset on every sample.
                if now >= next_battery_read:
                    on_battery, charge = battery()
                    next_battery_read = now + 15
                load = os.getloadavg()[0] / (os.cpu_count() or 1)
                # The live runner has no responsiveness probe, so it supplies zero.
                context = features(load, on_battery, charge, len(queue.pending), 0)
                desired = select(args.policy, context, model)
                if on_battery and charge is not None and charge <= 25:
                    desired = "conserve"
                # The cooldown prevents rapid switches between profiles.
                if desired != mode and now >= next_change:
                    mode = desired
                    next_change = now + args.cooldown
                    print(json.dumps({
                        "profile": mode, "load_per_core": round(load, 2),
                        "battery_percent": charge, "on_battery": on_battery,
                        "queued": len(queue.pending), "worker_limit": limits[mode],
                    }), file=sys.stderr, flush=True)
                next_sample = now + args.interval
            if queue.pending:
                queue.fill(limits[mode])
            if queue.running:
                time.sleep(min(args.interval, 0.25))
    finally:
        queue.close()
    elapsed = time.monotonic() - start
    rss_unit = 2**20 if sys.platform == "darwin" else 1024
    print(json.dumps({
        "completed": queue.completed, "failed": queue.failed,
        "peak_concurrency": queue.peak, "elapsed_seconds": round(elapsed, 2),
        "controller_cpu_percent": round(100 * (time.process_time() - cpu_start) / elapsed, 2),
        "controller_peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / rss_unit, 2),
    }), file=sys.stderr)
    return int(queue.failed > 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jobs", type=Path)
    parser.add_argument("--policy", choices=("rules", "fixed", "learned"), default="rules")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--max-workers", type=int, default=min(os.cpu_count() or 1, 4))
    parser.add_argument("--interval", type=float, default=2)
    parser.add_argument("--cooldown", type=float, default=6)
    args = parser.parse_args()
    if not (args.max_workers >= 1 and args.interval > 0 and args.cooldown >= 0):
        parser.error("Provide positive worker and sample limits and a nonnegative cooldown")
    try:
        return run(args)
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
