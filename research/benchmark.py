"""Train and compare policies on repeatable CPU contention scenarios."""

import argparse
import json
import math
import os
from pathlib import Path
import random
import resource
import statistics
import subprocess
import sys
import time

from controller import JobQueue, LinUCB, action_limits, features, select


def burn(iterations):
    value = 0
    for i in range(iterations):
        value = (value + i * i) & 0xFFFFFFFF
    return value


def command(iterations):
    return [sys.executable, str(Path(__file__).resolve()), "--burn", str(iterations)]


def scenario(iterations, competing, duration, limit):
    background = JobQueue([command(iterations)] * 200)
    # Separate CPU-bound processes simulate other apps competing for CPU time.
    foreground = JobQueue([command(iterations * 8)] * competing)
    delays = []
    start = time.monotonic()
    cpu_start = time.process_time()
    deadline = start + duration
    next_probe = start
    try:
        foreground.fill(competing)
        while time.monotonic() < deadline:
            background.reap()
            background.fill(limit)
            now = time.monotonic()
            # Include both scheduling delay and probe work in the response time.
            if now >= next_probe:
                burn(50_000)
                delays.append((time.monotonic() - next_probe) * 1000)
                # Leave a gap after a late probe so missed ticks do not pile up.
                next_probe = max(next_probe + 0.05, now + 0.01)
            time.sleep(0.005)
        background.reap()
        if background.failed:
            raise RuntimeError("A benchmark workload failed")
        elapsed = time.monotonic() - start
        return {
            "jobs_per_second": background.completed / elapsed,
            "probe_p95_ms": sorted(delays)[math.ceil(0.95 * len(delays)) - 1],
            "controller_and_probe_cpu_percent": 100 * (time.process_time() - cpu_start) / elapsed,
        }
    finally:
        background.close()
        foreground.close()


def evaluate(args):
    model = LinUCB()
    limits = action_limits(args.max_workers)
    rng = random.Random(27)
    cores = os.cpu_count() or 1

    def context(competing, on_battery):
        # Scripted pressure makes each policy see the same held-out contexts.
        return features(competing / cores, on_battery, 40 if on_battery else 100,
                        20, competing / max(cores / 2, 1))

    # Update only the chosen profile using the outcome of that trial.
    for step in range(args.training_rounds):
        competing = rng.choice((0, 1, max(2, cores // 2)))
        on_battery = bool(rng.randrange(2))
        observation = context(competing, on_battery)
        arm = model.choose(observation, exploration=1.5)
        metrics = scenario(550_000, competing, args.seconds, limits[arm])
        # Worker count is a battery-pressure penalty, not an energy measurement.
        reward = metrics["jobs_per_second"] / 30 - metrics["probe_p95_ms"] / 20
        if on_battery:
            reward -= 0.15 * limits[arm]
        model.learn(arm, observation, reward)

    # Freeze learning and compare the policies on separate workloads.
    results = {policy: [] for policy in ("fixed", "rules", "learned")}
    for competing, on_battery in ((0, True), (2, False), (max(3, cores // 2 + 1), True)):
        context_vector = context(competing, on_battery)
        profiles = {policy: select(policy, context_vector, model) for policy in results}
        trials = {policy: [] for policy in results}
        for _ in range(args.repeats):
            # Interleave policies and shuffle each repeat to spread out timing effects.
            policies = list(results)
            rng.shuffle(policies)
            for policy in policies:
                limit = limits[profiles[policy]]
                trials[policy].append(scenario(800_000, competing, args.seconds, limit))

        for policy, runs in trials.items():
            samples = {key: [run[key] for run in runs] for key in runs[0]}
            medians = {key: statistics.median(values) for key, values in samples.items()}
            ranges = {key: [min(values), max(values)] for key, values in samples.items()}
            results[policy].append(dict(
                **medians, ranges=ranges, trials=len(runs),
                competing_processes=competing, simulated_battery=on_battery,
                profile=profiles[policy], worker_limit=limits[profiles[policy]],
            ))
    args.model.write_text(json.dumps({"arms": model.arms}, indent=2) + "\n")
    for policy, runs in results.items():
        averages = {key: round(statistics.mean(run[key] for run in runs), 2)
                    for key in ("jobs_per_second", "probe_p95_ms", "controller_and_probe_cpu_percent")}
        print(json.dumps({"policy": policy, **averages, "scenarios": runs}))
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps({"runner_peak_rss_mib": round(usage / (2**20 if sys.platform == "darwin" else 1024), 2)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--burn", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--training-rounds", type=int, default=24)
    parser.add_argument("--repeats", type=int, default=3, help="evaluation trials per policy and scenario")
    parser.add_argument("--seconds", type=float, default=1)
    parser.add_argument("--max-workers", type=int, default=min(os.cpu_count() or 1, 4))
    parser.add_argument("--model", type=Path, default=Path("model.json"))
    args = parser.parse_args()
    if args.burn is not None:
        burn(args.burn)
        return
    if not (min(args.training_rounds, args.repeats) >= 1 and args.seconds >= 0.2 and args.max_workers >= 1):
        parser.error("Use at least one training round, evaluation repeat, and worker, with at least 0.2 seconds per trial")
    evaluate(args)


if __name__ == "__main__":
    main()
