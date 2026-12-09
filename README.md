<h1 align="center">OptimizeMe!</h1>
<p align="center"><strong>The adaptive workload controller for macOS</strong></p>
<p align="center">
  See which apps are using CPU, review sustained background activity, and try a research-based scheduler from a local dashboard.
</p>
<p align="center">
  <a href="https://github.com/Krithik-Kesh/OptimizeMe/releases">Releases</a> ·
  <a href="#what-you-can-do">Features</a> ·
  <a href="#the-research-behind-the-scheduler">Research</a> ·
  <a href="#benchmark-results">Benchmark</a> ·
  <a href="#run-from-source">Development</a>
</p>


<p align="center">
  <img src="docs/optimizeme-dashboard.png" alt="OptimizeMe dashboard showing battery status, CPU usage by app, and scheduler controls" width="760">
</p>

---

## Open the app

1. Check [GitHub Releases](https://github.com/Krithik-Kesh/OptimizeMe/releases) for the macOS ZIP. If an asset hasn't been published, see [Build the macOS app](#build-the-macos-app).
2. Unzip it and move **OptimizeMe.app** to **Applications**.
3. Open the app in Finder. The dashboard opens in its own macOS window. Close the window or choose **Quit OptimizeMe** to stop the app.

The app is a compiled Swift executable that uses native macOS controls. The Intel build is approximately 200 KB on disk. The current local build is ad hoc signed. An Apple-notarized release requires Developer ID signing. [Apple’s notarization guide](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)

## What you can do

- **See what’s running.** View system load, battery status, and CPU usage for visible apps on your Mac.
- **Review background CPU alerts.** OptimizeMe learns a typical background CPU level for each app and flags sustained high usage. You decide whether to request a normal quit.
- **Try the workload scheduler.** Run bundled sample jobs with fixed concurrency, hand-written rules, or LinUCB. See the chosen profile, worker limit, jobs completed, and elapsed time.

The dashboard runs locally. App CPU readings cover the main process, so activity in helpers can be missed. An app can still be doing useful work while it’s in the background.

## The research behind the scheduler

> How many background jobs should run at once when faster completion can make the computer feel less responsive?

The research code implements **disjoint LinUCB** from scratch in Python. The Swift app reads the fitted model and scores the three profiles for its bundled scheduler demo. The original paper used the algorithm to choose news articles. Here, the choices are **Conserve** (one job), **Balance** (half capacity, rounded up), and **Boost** (full configured capacity). [Li, Chu, Langford & Schapire, *A Contextual-Bandit Approach to Personalized News Article Recommendation* (2010)](https://arxiv.org/abs/1003.0146)

- **Learn from one action at a time.** Each training round tries one profile under a synthetic workload. The reward favors higher job throughput and lower probe latency. Simulated battery scenarios add a penalty for higher worker limits.
- **Balance exploration and exploitation.** Each profile has a separate ridge-regression model. During training, an uncertainty bonus gives less-tested profiles a chance. A Sherman–Morrison update maintains the inverse matrix as new observations arrive.
- **Use the saved model.** The live learned policy uses system load, battery state, and queue depth to score profiles. It uses the learned reward estimates without updating the model. Hand-written rules are the default, and the live controller applies a low-battery worker cap across policies.

[Scheduler implementation](research/controller.py) · [Training and evaluation](research/benchmark.py)

The **app monitor** uses a separate online anomaly detector. It learns a running mean and variance for each app’s background CPU usage. The dashboard asks for confirmation before asking macOS to quit a flagged app. [App monitor implementation](research/app_monitor.py)

## Benchmark results

In one synthetic run with **45 evaluation trials** (five repeats across three scenarios and three policies), LinUCB completed **3.94 jobs/sec** compared with **2.65 jobs/sec** for the hand-written rules. LinUCB also had higher average p95 probe latency (**54.92 ms** versus **38.25 ms**). In that run it got more background work done, with a cost to responsiveness.

Each scenario reports its median and observed range for throughput, p95 probe latency, and CPU used by the controller and probe. Headline results average the scenario medians. Battery state is simulated, and the live controller lacks the benchmark’s responsiveness input. The results describe synthetic workload performance. Actual battery savings and foreground app responsiveness need separate measurements.

Reproduce the evaluation from the project directory:

```sh
python3 research/benchmark.py --seconds 1 --training-rounds 24 --repeats 5 --model /tmp/optimizeme-model.json
```

## Run from source

The `macos/` directory contains the Swift app. The `research/` directory contains the original Python scheduler, benchmark, and CLI monitor.

<details>
<summary><strong>Python research tools</strong></summary>

Requires macOS and Python 3.10+.

```sh
cd research
python3 controller.py example-jobs.json
python3 benchmark.py
python3 controller.py example-jobs.json --policy learned --model model.json
python3 app_monitor.py --report-only
```

Supply your own job manifest as a JSON array of argument arrays. Lowering the worker limit lets running jobs finish and delays new launches. Use `--max-workers` to set the maximum concurrency.

</details>

## Build the macOS app

Build with the macOS Swift toolchain. The app targets the build Mac’s architecture and macOS 12 or later. The build includes the trained model when `research/model.json` is present.

```sh
./build-app.sh
open dist/OptimizeMe.app
```

The default output is `dist/OptimizeMe.app`. To distribute it on GitHub, create a ZIP containing the entire app bundle and attach it as a release asset. [GitHub release guide](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)
