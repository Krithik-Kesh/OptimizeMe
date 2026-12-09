# OptimizeMe! The Adaptive Workload Controller

A dependency-free Python CLI for macOS that adjusts how many background jobs it launches based on CPU load, battery state, and queue depth. It manages commands submitted through a JSON manifest and runs in the terminal until the queue drains.

## Try it

Requires Python 3.10 or later. Run from this directory.

```sh
python3 controller.py example-jobs.json
python3 benchmark.py
python3 controller.py example-jobs.json --policy learned --model model.json
```

Replace the sample jobs with independent commands you want to run, such as one image conversion per input file. Each entry is an argument array. Use separate output paths for jobs that can run concurrently. A worker limit controls how many commands are started at once. If the limit falls, current jobs finish naturally and the controller delays new launches. The controller logs profile changes and exits with a failure status if any command fails.

By default, the controller samples workload every two seconds, refreshes battery telemetry every 15 seconds, and waits at least six seconds between profile changes. Conserve runs one job at a time, balance uses half the configured capacity rounded up, and boost allows full capacity. Low battery caps all policies at one job. Use `--max-workers` to choose a capacity that fits the workload.

## Research implementation

The learned policy implements the paper's disjoint LinUCB model. Each profile has its own ridge-regression state. The benchmark updates the inverse covariance with a Sherman–Morrison rank-one update, and uses the confidence bonus when choosing actions during training. The deployed policy scores profiles using the learned reward estimates. The default live policy uses rules. [Li et al., 2010](https://arxiv.org/abs/1003.0146)

## Benchmark

The benchmark trains on short synthetic CPU workloads, saves the fitted model to `model.json`, and evaluates fixed, rules, and learned policies on separate workload configurations. It prints JSON with completed jobs per second, p95 response time for a periodic CPU probe, CPU overhead including the probe, and peak memory for the benchmark runner. Each evaluation policy sees the same scripted competing load and battery scenarios. Battery state is simulated and concurrency acts as a penalty in the training reward. Energy use requires an independent measurement.

Evaluation runs three trials per policy and scenario by default, shuffling policy order each repeat. Each scenario reports the median for each metric and its minimum and maximum under `ranges`. Top-level metrics average the scenario medians. Training still runs once per benchmark invocation.

```sh
python3 benchmark.py --seconds 3 --repeats 5
```

Live CPU pressure comes from the host's one-minute load average. The benchmark uses scripted contention and a probe, so benchmark scores do not establish how the learned policy handles real foreground apps. The live controller supplies zero for the benchmark-only responsiveness feature. The included model training is meant to demonstrate the research workflow. For a real workload, compare policies on repeated runs and measure latency inside the interactive application.

## Background app suggestions

Run `python3 app_monitor.py` in a terminal for opt-in suggestions about CPU-heavy background apps. Add `--report-only` to see suggestions without prompts. By default it samples every 30 seconds, waits until an app has been out of the foreground for at least five minutes, and checks for at least 25% CPU. A reading of 100% represents roughly one fully used logical CPU core.

The monitor uses online anomaly detection. It learns an exponentially weighted mean and variance for each app's main process during background use. It suggests quitting after two qualifying samples above the learned range or above twice the configured CPU threshold. The prompt includes the current CPU reading and learned background average. Typing `y` requests a normal quit through macOS and lets the app handle unsaved work.

Foreground activity is an approximation of use. Downloads, calls, and exports may still matter while an app is in the background. Measurements cover the main process of visible macOS apps, so CPU used by helpers may be missed. This monitor is separate from the LinUCB job scheduler and needs no third-party packages.

## Local dashboard

Run the Python backend on your Mac. It opens the dashboard in your default browser.

```sh
python3 server.py
```

Open `http://127.0.0.1:8765` if the browser doesn't open. Use `--no-browser` to skip automatic launch or `--port` to select another port. The backend binds to the loopback interface and only serves this Mac. Stop it with Ctrl+C.

The dashboard shows battery and load readings, app CPU usage, and background CPU alerts. It asks for confirmation before requesting a normal macOS quit. The scheduler demo runs the bundled sample manifest under your selected policy. To try LinUCB, run `python3 benchmark.py` first to create `model.json`. Your own job manifests can still be run through `controller.py`.

## Build the macOS app

Install PyInstaller in your build environment, then run the spec from the project directory.

```sh
python3 -m pip install pyinstaller
python3 -m PyInstaller OptimizeMe.spec
open dist/OptimizeMe.app
```

Double-click `dist/OptimizeMe.app` in Finder to launch it. The app includes Python and the dashboard assets. It starts a local server on an available port and opens the dashboard in your browser. Use **Quit OptimizeMe** in the dashboard to stop it. To include a trained LinUCB model, run `python3 benchmark.py` before building. The bundle targets the architecture of the Python interpreter used to build it.
