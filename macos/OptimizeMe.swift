import AppKit
import IOKit.ps

struct Reading {
    let app: NSRunningApplication
    let cpu: Double
    let average: Double?
    let idle: Int
    let flagged: Bool
}

// An exponentially weighted background CPU baseline for one running app.
struct History {
    var lastActive: TimeInterval
    var mean = 0.0
    var variance = 0.0
    var samples = 0
    var streak = 0

    mutating func sample(cpu: Double, active: Bool, now: TimeInterval) -> Bool {
        if active { lastActive = now }
        let high = cpu >= 50 || (samples >= 4 && cpu >= 25 && cpu > mean + 3 * sqrt(max(variance, 1)))
        streak = !active && high ? streak + 1 : 0
        if !active && !high {
            let weight = samples < 4 ? 1 / Double(samples + 1) : 0.15
            let delta = cpu - mean
            mean += weight * delta
            variance = (1 - weight) * (variance + weight * delta * delta)
            samples += 1
        }
        return now - lastActive >= 300 && streak >= 2
    }
}

struct Arm: Decodable {
    let inverse: [[Double]]
    let rewards: [Double]

    func score(_ context: [Double]) -> Double {
        zip(inverse, rewards).reduce(0) { total, row in
            total + row.1 * zip(row.0, context).reduce(0) { $0 + $1.0 * $1.1 }
        }
    }
}

struct Model: Decodable {
    let arms: [String: Arm]
}

func power() -> (charge: Int?, onBattery: Bool) {
    let info = IOPSCopyPowerSourcesInfo().takeRetainedValue()
    let sources = IOPSCopyPowerSourcesList(info).takeRetainedValue() as Array
    for source in sources {
        guard let values = IOPSGetPowerSourceDescription(info, source)?.takeUnretainedValue()
                as? [String: Any],
              let capacity = values[kIOPSCurrentCapacityKey] as? Int,
              let maximum = values[kIOPSMaxCapacityKey] as? Int, maximum > 0 else { continue }
        return (100 * capacity / maximum,
                values[kIOPSPowerSourceStateKey] as? String == kIOPSBatteryPowerValue)
    }
    return (nil, false)
}

func loadPerCore() -> Double {
    var load = 0.0
    return getloadavg(&load, 1) == 1
        ? load / Double(max(1, ProcessInfo.processInfo.activeProcessorCount)) : 0
}

func cpuReadings() -> [pid_t: Double] {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/bin/ps")
    process.arguments = ["-ax", "-o", "pid=", "-o", "%cpu="]
    let output = Pipe()
    process.standardOutput = output
    process.standardError = FileHandle.nullDevice
    do { try process.run() } catch { return [:] }
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    guard process.terminationStatus == 0 else { return [:] }
    var readings: [pid_t: Double] = [:]
    for line in String(decoding: data, as: UTF8.self).split(separator: "\n") {
        let parts = line.split(whereSeparator: \.isWhitespace)
        if parts.count == 2, let pid = pid_t(parts[0]), let cpu = Double(parts[1]) {
            readings[pid] = cpu
        }
    }
    return readings
}

@inline(never) func burn(_ count: Int) -> UInt32 {
    var total: UInt32 = 0
    for number in 0..<UInt32(count) { total = total &+ (number &* number) }
    return total
}

final class Dashboard: NSObject, NSApplicationDelegate, NSTableViewDataSource, NSTableViewDelegate {
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 760, height: 510),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
    let table = NSTableView()
    let overview = NSTextField(labelWithString: "Reading Mac activity…")
    let notice = NSTextField(labelWithString: "Select a flagged app to review its CPU use.")
    let result = NSTextField(labelWithString: "")
    let review = NSButton(title: "Review App Quit…", target: nil, action: nil)
    let run = NSButton(title: "Run Sample Jobs", target: nil, action: nil)
    let policy = NSPopUpButton()
    var readings: [Reading] = []
    var histories: [NSRunningApplication: History] = [:]
    var timer: Timer?
    var sampling = false
    let model: Model? = Bundle.main.url(forResource: "model", withExtension: "json")
        .flatMap { try? Data(contentsOf: $0) }.flatMap { try? JSONDecoder().decode(Model.self, from: $0) }

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "OptimizeMe"
        window.contentMinSize = NSSize(width: 760, height: 400)
        window.isReleasedWhenClosed = false

        let menu = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu(title: "OptimizeMe")
        appMenu.addItem(withTitle: "Quit OptimizeMe", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        menu.addItem(appItem)
        NSApp.mainMenu = menu

        func place(_ view: NSView, _ x: CGFloat, _ y: CGFloat, _ width: CGFloat, _ height: CGFloat,
                   resize: NSView.AutoresizingMask = []) {
            view.frame = NSRect(x: x, y: y, width: width, height: height)
            view.autoresizingMask = resize
            window.contentView?.addSubview(view)
        }
        let title = NSTextField(labelWithString: "OptimizeMe!")
        title.font = .boldSystemFont(ofSize: 30)
        place(title, 22, 452, 716, 38, resize: [.width, .minYMargin])
        place(overview, 24, 420, 712, 24, resize: [.width, .minYMargin])

        for (key, title, width) in [("name", "App", 230), ("cpu", "CPU now", 100),
                                    ("average", "Usual background CPU", 174), ("state", "Activity", 182)] {
            let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier(key))
            column.title = title
            column.width = CGFloat(width)
            table.addTableColumn(column)
        }
        table.dataSource = self
        table.delegate = self
        table.rowHeight = 26
        table.usesAlternatingRowBackgroundColors = true
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        place(scroll, 24, 110, 712, 299, resize: [.width, .height])

        review.target = self
        review.action = #selector(reviewQuit)
        review.isEnabled = false
        place(review, 20, 77, 151, 26)
        place(notice, 180, 77, 550, 24, resize: [.width])
        policy.addItems(withTitles: ["Hand-written rules", "LinUCB", "Fixed concurrency"])
        policy.menu?.autoenablesItems = false
        policy.item(at: 1)?.isEnabled = model != nil
        place(policy, 20, 41, 164, 26)
        run.target = self
        run.action = #selector(runDemo)
        place(run, 190, 41, 144, 26)
        place(result, 24, 12, 712, 22, resize: [.width])

        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in self?.refresh() }
        timer?.tolerance = 2
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func refresh() {
        guard !sampling else { return }
        sampling = true
        DispatchQueue.global(qos: .utility).async {
            let usages = cpuReadings()
            let battery = power()
            let load = loadPerCore()
            DispatchQueue.main.async {
                self.sampling = false
                let now = ProcessInfo.processInfo.systemUptime
                let selected = self.selection?.app
                var current: [NSRunningApplication: History] = [:]
                self.readings = NSWorkspace.shared.runningApplications.compactMap { app in
                    guard app.activationPolicy == .regular, let cpu = usages[app.processIdentifier] else { return nil }
                    var history = self.histories[app] ?? History(lastActive: now)
                    let flagged = history.sample(cpu: cpu, active: app.isActive, now: now)
                    current[app] = history
                    return Reading(app: app, cpu: cpu, average: history.samples >= 4 ? history.mean : nil,
                                   idle: Int(now - history.lastActive), flagged: flagged)
                }.sorted { $0.flagged == $1.flagged ? $0.cpu > $1.cpu : $0.flagged }
                self.histories = current
                self.table.deselectAll(nil)
                self.table.reloadData()
                if let row = self.readings.firstIndex(where: { $0.app == selected }) {
                    self.table.selectRowIndexes(IndexSet(integer: row), byExtendingSelection: false)
                }
                self.review.isEnabled = self.selection?.flagged == true
                let charge = battery.charge.map { "Battery  \($0)%" } ?? "Battery unavailable"
                let alerts = self.readings.filter(\.flagged).count
                self.overview.stringValue = "\(charge)   ·   Load per core  \(String(format: "%.2f", load))   ·   CPU alerts  \(alerts)"
            }
        }
    }

    var selection: Reading? {
        readings.indices.contains(table.selectedRow) ? readings[table.selectedRow] : nil
    }

    func numberOfRows(in tableView: NSTableView) -> Int { readings.count }

    func tableView(_ tableView: NSTableView, objectValueFor tableColumn: NSTableColumn?, row: Int) -> Any? {
        let reading = readings[row]
        switch tableColumn?.identifier.rawValue {
        case "name": return reading.app.localizedName ?? "Unnamed app"
        case "cpu": return String(format: "%.1f%%", reading.cpu)
        case "average": return reading.average.map { String(format: "%.1f%%", $0) } ?? "Learning"
        default:
            if reading.flagged { return "Review CPU use" }
            return reading.app.isActive ? "Foreground" : "Background · \(reading.idle / 60) min"
        }
    }

    func tableViewSelectionDidChange(_ notification: Notification) {
        review.isEnabled = selection?.flagged == true
    }

    @objc func reviewQuit() {
        guard let reading = selection, reading.flagged else { return }
        let alert = NSAlert()
        alert.messageText = "Ask \(reading.app.localizedName ?? "this app") to quit?"
        alert.informativeText = "The app may ask you to save your work."
        alert.addButton(withTitle: "Cancel")
        alert.addButton(withTitle: "Request Quit")
        alert.beginSheetModal(for: window) { response in
            guard response == .alertSecondButtonReturn else { return }
            let app = reading.app
            let requested = !app.isActive && !app.isTerminated && app.terminate()
            self.notice.stringValue = requested ? "Quit requested." : "The app is active, closed, or declined the request."
        }
    }

    @objc func runDemo() {
        let choice = policy.indexOfSelectedItem
        let powerState = power()
        let load = loadPerCore()
        let capacity = min(4, max(1, ProcessInfo.processInfo.activeProcessorCount))
        let limits = [1, (capacity + 1) / 2, capacity]
        let names = ["conserve", "balance", "boost"]
        let lowBattery = powerState.onBattery && (powerState.charge ?? 100) <= 25
        var profile = 1
        if lowBattery || (choice == 0 && load >= 0.9) {
            profile = 0
        } else if choice == 0 && !powerState.onBattery && load < 0.6 {
            profile = 2
        } else if choice == 1, let model = model {
            let discharge = powerState.charge.map { 1 - Double($0) / 100 } ?? 0
            let context = [1, min(load, 2), powerState.onBattery ? 1 : 0, discharge, 0.5, 0]
            var bestScore = -Double.infinity
            for index in names.indices {
                let score = model.arms[names[index]]?.score(context) ?? -Double.infinity
                if score > bestScore {
                    bestScore = score
                    profile = index
                }
            }
        }

        let workers = limits[profile]
        let profileName = names[profile].capitalized
        run.isEnabled = false
        result.stringValue = "Running sample jobs…  \(profileName) · \(workers) workers"
        let started = ProcessInfo.processInfo.systemUptime
        let queue = OperationQueue()
        queue.qualityOfService = .utility
        queue.maxConcurrentOperationCount = workers
        DispatchQueue.global(qos: .utility).async {
            for index in 0..<6 {
                queue.addOperation {
                    // Keep the work observable so the optimizer cannot drop it.
                    print("Sample job \(index + 1) checksum: \(burn(100_000_000 + index))")
                }
            }
            queue.waitUntilAllOperationsAreFinished()
            DispatchQueue.main.async {
                let elapsed = ProcessInfo.processInfo.systemUptime - started
                self.result.stringValue = "\(profileName) · \(workers) workers · 6 jobs · \(String(format: "%.2f", elapsed)) s"
                self.run.isEnabled = true
            }
        }
    }
}

let app = NSApplication.shared
let dashboard = Dashboard()
app.setActivationPolicy(.regular)
app.delegate = dashboard
app.run()
