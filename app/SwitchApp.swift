import AppKit
import SwiftUI

private extension Color {
    init(hex: UInt, alpha: Double = 1) {
        self.init(
            .sRGB,
            red: Double((hex >> 16) & 0xff) / 255,
            green: Double((hex >> 8) & 0xff) / 255,
            blue: Double(hex & 0xff) / 255,
            opacity: alpha
        )
    }

    static let switchInk = Color(hex: 0x20211E)
    static let switchMuted = Color(hex: 0x706F68)
    static let switchCanvas = Color(hex: 0xF7F5EF)
    static let switchSidebar = Color(hex: 0xECEAE2)
    static let switchCard = Color(hex: 0xFFFDFC)
    static let switchLime = Color(hex: 0xDDF477)
    static let switchCoral = Color(hex: 0xFF8067)
    static let switchGreen = Color(hex: 0x2D9A68)
    static let switchLine = Color(hex: 0x20211E, alpha: 0.10)
}

private extension Font {
    static func switchDisplay(_ size: CGFloat, weight: Weight = .semibold) -> Font {
        .custom("Avenir Next", size: size).weight(weight)
    }

    static func switchBody(_ size: CGFloat, weight: Weight = .regular) -> Font {
        .custom("Avenir Next", size: size).weight(weight)
    }
}

extension Notification.Name {
    static let floatingBarPreferenceChanged = Notification.Name("SwitchFloatingBarPreferenceChanged")
}

final class BackendStatus: ObservableObject {
    static let shared = BackendStatus()
    @Published var isRunning = false

    private init() { }
}

@main
struct SwitchDesktopApp: App {
    @NSApplicationDelegateAdaptor(SwitchAppDelegate.self) private var appDelegate

    var body: some Scene {
        WindowGroup {
            RootView()
                .frame(minWidth: 960, minHeight: 650)
                .background(WindowConfigurationView())
        }
        .windowStyle(.hiddenTitleBar)
        .windowToolbarStyle(.unifiedCompact)
        .commands {
            CommandGroup(replacing: .newItem) { }
        }

        Settings {
            SettingsPage()
                .frame(width: 720, height: 560)
        }
    }
}

final class SwitchAppDelegate: NSObject, NSApplicationDelegate {
    private var backend: Process?
    private var backendOutput: Pipe?
    private let historyDecoder = JSONLineDecoder()
    private var floatingBar: FloatingBarController?
    private var floatingObserver: NSObjectProtocol?

    func applicationDidFinishLaunching(_ notification: Notification) {
        launchBackend()
        floatingBar = FloatingBarController()
        updateFloatingBar()
        floatingObserver = NotificationCenter.default.addObserver(
            forName: .floatingBarPreferenceChanged,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.updateFloatingBar()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let floatingObserver {
            NotificationCenter.default.removeObserver(floatingObserver)
        }
        if backend?.isRunning == true {
            backend?.terminate()
        }
        backendOutput?.fileHandleForReading.readabilityHandler = nil
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    private func launchBackend() {
        let backendExecutableName = "SwitchBackend"
        let executable = Bundle.main.bundleURL
            .appendingPathComponent("Contents/MacOS/\(backendExecutableName)")
        guard FileManager.default.isExecutableFile(atPath: executable.path) else {
            return
        }
        let process = Process()
        let output = Pipe()
        process.executableURL = executable
        process.arguments = ["--quiet", "--ui-events-jsonl"]
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else {
                handle.readabilityHandler = nil
                return
            }
            guard let self else { return }
            let events = self.historyDecoder.append(data)
            guard !events.isEmpty else { return }
            DispatchQueue.main.async {
                HistoryStore.shared.ingest(events)
            }
        }
        do {
            try process.run()
            backend = process
            backendOutput = output
            BackendStatus.shared.isRunning = true
            process.terminationHandler = { [weak self] _ in
                DispatchQueue.main.async {
                    self?.backendOutput?.fileHandleForReading.readabilityHandler = nil
                    BackendStatus.shared.isRunning = false
                }
            }
        } catch {
            output.fileHandleForReading.readabilityHandler = nil
            BackendStatus.shared.isRunning = false
            NSLog("Switch could not start its background service: \(error.localizedDescription)")
        }
    }

    private func updateFloatingBar() {
        let defaults = UserDefaults.standard
        let show = defaults.object(forKey: "showFloatingBar") == nil
            ? true
            : defaults.bool(forKey: "showFloatingBar")
        show ? floatingBar?.show() : floatingBar?.hide()
    }
}

private struct WindowConfigurationView: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        DispatchQueue.main.async {
            guard let window = view.window else { return }
            window.title = "Switch"
            window.titlebarAppearsTransparent = true
            window.isMovableByWindowBackground = true
            window.backgroundColor = NSColor(
                calibratedRed: 247 / 255,
                green: 245 / 255,
                blue: 239 / 255,
                alpha: 1
            )
            window.setFrameAutosaveName("SwitchMainWindow")
        }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) { }
}

enum AppSection: String, CaseIterable, Identifiable {
    case home = "Home"
    case copies = "Copies"
    case formats = "Formats"
    case settings = "Settings"

    var id: String { rawValue }

    var icon: String {
        switch self {
        case .home: return "house"
        case .copies: return "clock.arrow.circlepath"
        case .formats: return "slider.horizontal.3"
        case .settings: return "gearshape"
        }
    }
}

struct RootView: View {
    @State private var selection: AppSection = .home

    var body: some View {
        HStack(spacing: 0) {
            Sidebar(selection: $selection)
                .frame(width: 218)

            Group {
                switch selection {
                case .home: HomePage(openCopies: { selection = .copies })
                case .copies: CopiesPage()
                case .formats: FormatsPage()
                case .settings: SettingsPage()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color.switchCanvas)
        }
        .foregroundStyle(Color.switchInk)
        .preferredColorScheme(.light)
    }
}

private struct Sidebar: View {
    @Binding var selection: AppSection
    @ObservedObject private var backendStatus = BackendStatus.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                SwitchMark(size: 34)
                Text("Switch")
                    .font(.switchDisplay(19, weight: .bold))
            }
            .padding(.horizontal, 20)
            .padding(.top, 20)
            .padding(.bottom, 28)

            VStack(spacing: 6) {
                ForEach(AppSection.allCases) { item in
                    Button {
                        selection = item
                    } label: {
                        HStack(spacing: 12) {
                            Image(systemName: item.icon)
                                .font(.system(size: 14, weight: .semibold))
                                .frame(width: 20)
                            Text(item.rawValue)
                                .font(.switchBody(14, weight: .medium))
                            Spacer()
                        }
                        .foregroundStyle(selection == item ? Color.switchInk : Color.switchMuted)
                        .padding(.horizontal, 12)
                        .frame(height: 40)
                        .background(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .fill(selection == item ? Color.switchCard : .clear)
                                .shadow(
                                    color: selection == item ? Color.black.opacity(0.04) : .clear,
                                    radius: 8,
                                    y: 3
                                )
                        )
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(item.rawValue)
                }
            }
            .padding(.horizontal, 12)

            Spacer()

            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    Circle()
                        .fill(Color.switchGreen)
                        .frame(width: 8, height: 8)
                    Text(backendStatus.isRunning ? "Ready in every app" : "Finish setup")
                        .font(.switchBody(12, weight: .semibold))
                }
                Text(
                    backendStatus.isRunning
                        ? "Select text, then use a format shortcut."
                        : "Allow Accessibility access, then reopen Switch."
                )
                    .font(.switchBody(11))
                    .foregroundStyle(Color.switchMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(14)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.switchCard.opacity(0.72))
            )
            .padding(14)
        }
        .background(Color.switchSidebar)
        .overlay(alignment: .trailing) {
            Rectangle().fill(Color.switchLine).frame(width: 1)
        }
    }
}

struct HomePage: View {
    let openCopies: () -> Void

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                PageHeader(
                    eyebrow: "SWITCH IS READY",
                    title: "Good evening",
                    detail: "Keep the structure. Lose the cleanup."
                )

                HeroCard()

                HStack(alignment: .top, spacing: 18) {
                    HowItWorksCard()
                    QuickFormatsCard()
                }

                RecentCopiesSection(openCopies: openCopies)
            }
            .padding(.horizontal, 34)
            .padding(.top, 30)
            .padding(.bottom, 42)
            .frame(maxWidth: 1040)
            .frame(maxWidth: .infinity)
        }
        .background(Color.switchCanvas)
    }
}

private struct PageHeader: View {
    let eyebrow: String
    let title: String
    let detail: String

    var body: some View {
        HStack(alignment: .bottom) {
            VStack(alignment: .leading, spacing: 6) {
                Text(eyebrow)
                    .font(.switchBody(10, weight: .bold))
                    .tracking(1.35)
                    .foregroundStyle(Color.switchGreen)
                Text(title)
                    .font(.switchDisplay(30, weight: .bold))
                Text(detail)
                    .font(.switchBody(13))
                    .foregroundStyle(Color.switchMuted)
            }
            Spacer()
            StatusPill()
        }
    }
}

private struct StatusPill: View {
    @ObservedObject private var backendStatus = BackendStatus.shared

    var body: some View {
        HStack(spacing: 7) {
            Circle()
                .fill(backendStatus.isRunning ? Color.switchGreen : Color.switchCoral)
                .frame(width: 7, height: 7)
            Text(backendStatus.isRunning ? "Background service on" : "Needs Accessibility")
                .font(.switchBody(11, weight: .semibold))
        }
        .padding(.horizontal, 12)
        .frame(height: 30)
        .background(Capsule().fill(Color.switchCard))
        .overlay(Capsule().stroke(Color.switchLine, lineWidth: 1))
        .accessibilityElement(children: .combine)
    }
}

private struct HeroCard: View {
    var body: some View {
        HStack(spacing: 24) {
            VStack(alignment: .leading, spacing: 18) {
                Text("Copy anything. Paste it beautifully.")
                    .font(.switchDisplay(36, weight: .bold))
                    .tracking(-0.7)
                    .fixedSize(horizontal: false, vertical: true)

                Text("Select content in a PDF, preserve its formatting, and paste it into the place you’re already working.")
                    .font(.switchBody(14))
                    .foregroundStyle(Color.switchInk.opacity(0.72))
                    .fixedSize(horizontal: false, vertical: true)

                HStack(spacing: 10) {
                    Text("Option + Shift + C")
                        .font(.switchBody(13, weight: .bold))
                    Text("for documents")
                        .font(.switchBody(12))
                        .foregroundStyle(Color.switchMuted)
                }
                .padding(.horizontal, 14)
                .frame(height: 40)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color.switchCard.opacity(0.8))
                )
            }
            .frame(maxWidth: 550, alignment: .leading)

            Spacer(minLength: 0)

            ZStack {
                Circle()
                    .fill(Color.switchInk.opacity(0.06))
                    .frame(width: 188, height: 188)
                Circle()
                    .stroke(Color.switchInk.opacity(0.12), lineWidth: 1)
                    .frame(width: 146, height: 146)
                SwitchMark(size: 104, inverted: true)
            }
            .frame(width: 210)
            .accessibilityHidden(true)
        }
        .padding(30)
        .background(
            RoundedRectangle(cornerRadius: 24, style: .continuous)
                .fill(Color.switchLime)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 24, style: .continuous)
                .stroke(Color.switchInk.opacity(0.08), lineWidth: 1)
        )
    }
}

private struct HowItWorksCard: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 17) {
            SectionTitle(title: "Three moves. That’s it.", detail: "The app stays out of your way.")
            StepRow(number: "1", title: "Select", detail: "Drag across the content you need.")
            StepRow(number: "2", title: "Switch", detail: "Press the shortcut for your destination.")
            StepRow(number: "3", title: "Paste", detail: "Use Command + V where it belongs.")
        }
        .cardStyle()
        .frame(maxWidth: .infinity)
    }
}

private struct StepRow: View {
    let number: String
    let title: String
    let detail: String

    var body: some View {
        HStack(spacing: 12) {
            Text(number)
                .font(.switchBody(11, weight: .bold))
                .frame(width: 26, height: 26)
                .background(Circle().fill(Color.switchInk))
                .foregroundStyle(Color.switchCard)
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.switchBody(13, weight: .bold))
                Text(detail)
                    .font(.switchBody(11))
                    .foregroundStyle(Color.switchMuted)
                    .lineLimit(1)
            }
        }
    }
}

private struct QuickFormatsCard: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 17) {
            SectionTitle(title: "Choose the landing", detail: "One selection, four clean outputs.")
            MiniFormat(icon: "doc.richtext", name: "Document", key: "C", color: .switchCoral)
            MiniFormat(icon: "doc.text", name: "Google Docs", key: "D", color: .switchLime)
            MiniFormat(icon: "tablecells", name: "Spreadsheet", key: "S", color: Color(hex: 0xA9D7FF))
            MiniFormat(icon: "message", name: "Message", key: "W", color: Color(hex: 0xD7C2FF))
        }
        .cardStyle()
        .frame(maxWidth: .infinity)
    }
}

private struct MiniFormat: View {
    let icon: String
    let name: String
    let key: String
    let color: Color

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: icon)
                .font(.system(size: 12, weight: .semibold))
                .frame(width: 28, height: 28)
                .background(RoundedRectangle(cornerRadius: 8).fill(color))
            Text(name).font(.switchBody(12, weight: .semibold))
            Spacer()
            Text("⌥⇧\(key)")
                .font(.system(size: 11, weight: .medium, design: .rounded))
                .foregroundStyle(Color.switchMuted)
        }
    }
}

private struct RecentCopiesSection: View {
    let openCopies: () -> Void
    @ObservedObject private var history = HistoryStore.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                SectionTitle(title: "Recent copies", detail: "This session, newest first")
                Spacer()
                Button("View all", action: openCopies)
                    .buttonStyle(TextButtonStyle())
            }

            Group {
                if history.records.isEmpty {
                    HistoryEmptyState(
                        title: "No copies yet",
                        detail: "Your next Switch capture will appear here."
                    )
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(history.records.prefix(2).enumerated()), id: \.element.id) { index, record in
                            if index > 0 {
                                Divider().overlay(Color.switchLine)
                            }
                            CopyRow(record: record)
                        }
                    }
                }
            }
            .background(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(Color.switchCard)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .stroke(Color.switchLine, lineWidth: 1)
            )
        }
    }
}

struct CopiesPage: View {
    @State private var query = ""
    @State private var selectedFilter = "All"
    @AppStorage("compactCopyPreview") private var compactCopyPreview = false
    @ObservedObject private var history = HistoryStore.shared

    private var filtered: [CaptureHistoryEvent] {
        history.filtered(query: query, profile: selectedFilter)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            PageHeader(
                eyebrow: "YOUR WORK",
                title: "Copies",
                detail: "Captures from this app session. Nothing is saved after you quit."
            )

            HStack(spacing: 12) {
                HStack(spacing: 9) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(Color.switchMuted)
                    TextField("Search copies…", text: $query)
                        .textFieldStyle(.plain)
                        .font(.switchBody(13))
                }
                .padding(.horizontal, 13)
                .frame(height: 40)
                .background(RoundedRectangle(cornerRadius: 10).fill(Color.switchCard))
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.switchLine))

                Picker("Format", selection: $selectedFilter) {
                    Text("All formats").tag("All")
                    Text("Documents").tag("Document")
                    Text("Tables").tag("Spreadsheet")
                }
                .pickerStyle(.menu)
                .frame(width: 150)

                Button("Clear history") {
                    history.clear()
                }
                .buttonStyle(SecondaryButtonStyle())
                .disabled(history.records.isEmpty)
            }

            if history.records.isEmpty {
                HistoryEmptyState(
                    title: "No copies yet",
                    detail: "Select content, then press Option + Shift + C or S."
                )
                .frame(maxHeight: .infinity)
            } else if filtered.isEmpty {
                HistoryEmptyState(
                    title: "No matching copies",
                    detail: "Try another search or format filter."
                )
                .frame(maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 12) {
                        ForEach(filtered) { record in
                            CopyRecordCard(record: record, compact: compactCopyPreview)
                        }
                    }
                }
            }
        }
        .padding(.horizontal, 34)
        .padding(.top, 30)
        .padding(.bottom, 26)
        .frame(maxWidth: 1040)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.switchCanvas)
    }
}

private struct CopyRecordCard: View {
    let record: CaptureHistoryEvent
    let compact: Bool

    var body: some View {
        HStack(alignment: .top, spacing: 15) {
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(record.color)
                .frame(width: 40, height: 40)
                .overlay(Image(systemName: record.icon).font(.system(size: 15, weight: .semibold)))

            VStack(alignment: .leading, spacing: 7) {
                HStack {
                    Text(record.source).font(.switchBody(12, weight: .bold))
                    Text("·").foregroundStyle(Color.switchMuted)
                    Text(record.displayTime).font(.switchBody(11)).foregroundStyle(Color.switchMuted)
                    Spacer()
                    Text(record.formatName.uppercased())
                        .font(.switchBody(9, weight: .bold))
                        .tracking(0.7)
                        .foregroundStyle(Color.switchMuted)
                }
                Text(record.excerpt)
                    .font(.switchBody(13))
                    .lineLimit(compact ? 1 : 2)
                    .foregroundStyle(Color.switchInk.opacity(0.84))
                HStack(spacing: 6) {
                    Text(record.rich ? "Rich" : "Plain text")
                        .font(.switchBody(9, weight: .bold))
                        .foregroundStyle(record.rich ? Color.switchGreen : Color.switchCoral)
                    Text("\(record.chars.formatted()) characters")
                        .font(.switchBody(9))
                        .foregroundStyle(Color.switchMuted)
                    if record.tables > 0 {
                        Text("\(record.tables) table\(record.tables == 1 ? "" : "s")")
                            .font(.switchBody(9))
                            .foregroundStyle(Color.switchMuted)
                    }
                }
            }
        }
        .padding(compact ? 11 : 16)
        .background(RoundedRectangle(cornerRadius: 15).fill(Color.switchCard))
        .overlay(RoundedRectangle(cornerRadius: 15).stroke(Color.switchLine))
    }
}

private struct CopyRow: View {
    let record: CaptureHistoryEvent

    var body: some View {
        HStack(spacing: 12) {
            RoundedRectangle(cornerRadius: 8)
                .fill(record.color)
                .frame(width: 32, height: 32)
                .overlay(Image(systemName: record.icon).font(.system(size: 12, weight: .semibold)))
            VStack(alignment: .leading, spacing: 2) {
                Text(record.excerpt).font(.switchBody(12, weight: .medium)).lineLimit(1)
                Text("\(record.source) · \(record.displayTime)")
                    .font(.switchBody(10))
                    .foregroundStyle(Color.switchMuted)
            }
            Spacer()
            Text(record.formatName)
                .font(.switchBody(10, weight: .semibold))
                .foregroundStyle(Color.switchMuted)
        }
        .padding(.horizontal, 15)
        .frame(height: 62)
    }
}

private struct HistoryEmptyState: View {
    let title: String
    let detail: String

    var body: some View {
        VStack(spacing: 9) {
            Image(systemName: "clipboard")
                .font(.system(size: 20, weight: .semibold))
                .foregroundStyle(Color.switchMuted)
            Text(title)
                .font(.switchBody(13, weight: .bold))
            Text(detail)
                .font(.switchBody(11))
                .foregroundStyle(Color.switchMuted)
        }
        .frame(maxWidth: .infinity, minHeight: 112)
        .accessibilityElement(children: .combine)
    }
}

private extension CaptureHistoryEvent {
    var formatName: String {
        profile == "spreadsheet" ? "Spreadsheet" : "Document"
    }

    var icon: String {
        profile == "spreadsheet" ? "tablecells" : "doc.richtext"
    }

    var color: Color {
        profile == "spreadsheet" ? Color(hex: 0xA9D7FF) : .switchCoral
    }

    var displayTime: String {
        let parser = ISO8601DateFormatter()
        guard let date = parser.date(from: capturedAt) else { return "Just now" }
        return date.formatted(date: .omitted, time: .shortened)
    }
}

struct FormatsPage: View {
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                PageHeader(
                    eyebrow: "OUTPUTS",
                    title: "Formats",
                    detail: "Use the shortcut that matches where your content is going."
                )

                VStack(spacing: 12) {
                    FormatDetail(
                        icon: "doc.richtext",
                        color: .switchCoral,
                        name: "Document",
                        shortcut: "Option + Shift + C",
                        detail: "Keeps headings, lists, emphasis, spacing, and real tables.",
                        destination: "Pages, Word, Mail, and rich editors"
                    )
                    FormatDetail(
                        icon: "doc.text",
                        color: .switchLime,
                        name: "Google Docs",
                        shortcut: "Option + Shift + D",
                        detail: "Adds the clipboard form Google Docs uses for layout details.",
                        destination: "Google Docs"
                    )
                    FormatDetail(
                        icon: "tablecells",
                        color: Color(hex: 0xA9D7FF),
                        name: "Spreadsheet",
                        shortcut: "Option + Shift + S",
                        detail: "Turns lines and tables into clean rows without blank gaps.",
                        destination: "Numbers, Excel, and Sheets"
                    )
                    FormatDetail(
                        icon: "message",
                        color: Color(hex: 0xD7C2FF),
                        name: "Message",
                        shortcut: "Option + Shift + W",
                        detail: "Creates compact text with message-friendly emphasis and tables.",
                        destination: "Messages, Slack, and WhatsApp"
                    )
                }

                HStack(spacing: 10) {
                    Image(systemName: "info.circle")
                    Text("These are the existing Switch shortcuts. This front-end does not change the processing behind them.")
                        .font(.switchBody(11))
                }
                .foregroundStyle(Color.switchMuted)
                .padding(.horizontal, 4)
            }
            .padding(.horizontal, 34)
            .padding(.top, 30)
            .padding(.bottom, 40)
            .frame(maxWidth: 1040)
            .frame(maxWidth: .infinity)
        }
        .background(Color.switchCanvas)
    }
}

private struct FormatDetail: View {
    let icon: String
    let color: Color
    let name: String
    let shortcut: String
    let detail: String
    let destination: String

    var body: some View {
        HStack(spacing: 18) {
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(color)
                .frame(width: 54, height: 54)
                .overlay(Image(systemName: icon).font(.system(size: 20, weight: .semibold)))

            VStack(alignment: .leading, spacing: 5) {
                Text(name).font(.switchDisplay(16, weight: .bold))
                Text(detail).font(.switchBody(12)).foregroundStyle(Color.switchMuted)
                Text(destination).font(.switchBody(10, weight: .semibold)).foregroundStyle(Color.switchGreen)
            }

            Spacer()

            Text(shortcut)
                .font(.system(size: 11, weight: .semibold, design: .rounded))
                .padding(.horizontal, 12)
                .frame(height: 32)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.switchCanvas))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.switchLine))
        }
        .padding(18)
        .background(RoundedRectangle(cornerRadius: 17).fill(Color.switchCard))
        .overlay(RoundedRectangle(cornerRadius: 17).stroke(Color.switchLine))
    }
}

struct SettingsPage: View {
    @AppStorage("showFloatingBar") private var showFloatingBar = true
    @AppStorage("compactCopyPreview") private var compactCopyPreview = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                PageHeader(
                    eyebrow: "PREFERENCES",
                    title: "Settings",
                    detail: "Shape the interface without changing the copy engine."
                )

                SettingsGroup(title: "Interface") {
                    SettingsToggle(
                        icon: "capsule",
                        title: "Show the floating ready bar",
                        detail: "Keep the format shortcut close while you work.",
                        isOn: $showFloatingBar
                    )
                    Divider().overlay(Color.switchLine)
                    SettingsToggle(
                        icon: "rectangle.compress.vertical",
                        title: "Compact copy previews",
                        detail: "Use tighter rows when the history becomes long.",
                        isOn: $compactCopyPreview
                    )
                }

                SettingsGroup(title: "Access") {
                    HStack(spacing: 13) {
                        Image(systemName: "hand.raised.fill")
                            .font(.system(size: 16, weight: .semibold))
                            .frame(width: 36, height: 36)
                            .background(RoundedRectangle(cornerRadius: 10).fill(Color.switchLime))
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Accessibility permission")
                                .font(.switchBody(13, weight: .bold))
                            Text("Switch needs this to read your selection when you press a shortcut.")
                                .font(.switchBody(11))
                                .foregroundStyle(Color.switchMuted)
                        }
                        Spacer()
                        Button("Open System Settings") {
                            if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
                                NSWorkspace.shared.open(url)
                            }
                        }
                        .buttonStyle(SecondaryButtonStyle())
                    }
                    .padding(15)
                }

                Text("Switch 1.0 · Front-end preview")
                    .font(.switchBody(10, weight: .medium))
                    .foregroundStyle(Color.switchMuted)
                    .frame(maxWidth: .infinity, alignment: .center)
            }
            .padding(.horizontal, 34)
            .padding(.top, 30)
            .padding(.bottom, 40)
            .frame(maxWidth: 1040)
            .frame(maxWidth: .infinity)
        }
        .background(Color.switchCanvas)
        .onChange(of: showFloatingBar) { _ in
            NotificationCenter.default.post(name: .floatingBarPreferenceChanged, object: nil)
        }
    }
}

private struct SettingsGroup<Content: View>: View {
    let title: String
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title.uppercased())
                .font(.switchBody(9, weight: .bold))
                .tracking(1.1)
                .foregroundStyle(Color.switchMuted)
                .padding(.leading, 3)
            VStack(spacing: 0) { content }
                .background(RoundedRectangle(cornerRadius: 16).fill(Color.switchCard))
                .overlay(RoundedRectangle(cornerRadius: 16).stroke(Color.switchLine))
        }
    }
}

private struct SettingsToggle: View {
    let icon: String
    let title: String
    let detail: String
    @Binding var isOn: Bool

    var body: some View {
        HStack(spacing: 13) {
            Image(systemName: icon)
                .font(.system(size: 14, weight: .semibold))
                .frame(width: 32, height: 32)
                .background(RoundedRectangle(cornerRadius: 9).fill(Color.switchCanvas))
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.switchBody(12, weight: .bold))
                Text(detail).font(.switchBody(10)).foregroundStyle(Color.switchMuted)
            }
            Spacer()
            Toggle(title, isOn: $isOn)
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(Color.switchGreen)
                .accessibilityLabel(title)
        }
        .padding(.horizontal, 15)
        .frame(minHeight: 62)
    }
}

private struct SectionTitle: View {
    let title: String
    let detail: String

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.switchDisplay(15, weight: .bold))
            Text(detail).font(.switchBody(10)).foregroundStyle(Color.switchMuted)
        }
    }
}

private struct SwitchMark: View {
    let size: CGFloat
    var inverted = false

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: size * 0.29, style: .continuous)
                .fill(inverted ? Color.switchInk : Color.switchInk)
            Image(systemName: "arrow.left.arrow.right")
                .font(.system(size: size * 0.42, weight: .bold, design: .rounded))
                .foregroundStyle(inverted ? Color.switchLime : Color.switchLime)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

private struct TextButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.switchBody(11, weight: .bold))
            .foregroundStyle(Color.switchInk)
            .padding(.horizontal, 11)
            .frame(height: 30)
            .background(Capsule().fill(configuration.isPressed ? Color.switchSidebar : Color.switchCard))
            .overlay(Capsule().stroke(Color.switchLine))
    }
}

private struct SecondaryButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.switchBody(10, weight: .bold))
            .foregroundStyle(Color.switchInk)
            .padding(.horizontal, 12)
            .frame(height: 32)
            .background(
                RoundedRectangle(cornerRadius: 8)
                    .fill(configuration.isPressed ? Color.switchSidebar : Color.switchCanvas)
            )
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.switchLine))
    }
}

private extension View {
    func cardStyle() -> some View {
        padding(20)
            .background(RoundedRectangle(cornerRadius: 18).fill(Color.switchCard))
            .overlay(RoundedRectangle(cornerRadius: 18).stroke(Color.switchLine))
    }
}

final class FloatingBarController {
    private let panel: NSPanel

    init() {
        panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 272, height: 58),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .floating
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.contentView = NSHostingView(rootView: FloatingReadyBar())
    }

    func show() {
        guard let screen = NSScreen.main else { return }
        let frame = panel.frame
        let x = screen.visibleFrame.midX - frame.width / 2
        let y = screen.visibleFrame.minY + 28
        panel.setFrameOrigin(NSPoint(x: x, y: y))
        panel.orderFrontRegardless()
    }

    func hide() {
        panel.orderOut(nil)
    }
}

private struct FloatingReadyBar: View {
    @ObservedObject private var backendStatus = BackendStatus.shared

    var body: some View {
        Button {
            NSApp.activate(ignoringOtherApps: true)
            NSApp.windows.first(where: { $0.canBecomeMain })?.makeKeyAndOrderFront(nil)
        } label: {
            HStack(spacing: 11) {
                ZStack {
                    Circle().fill(Color.switchLime).frame(width: 34, height: 34)
                    Image(systemName: "arrow.left.arrow.right")
                        .font(.system(size: 13, weight: .bold))
                        .foregroundStyle(Color.switchInk)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(backendStatus.isRunning ? "Switch is ready" : "Finish Switch setup")
                        .font(.switchBody(11, weight: .bold))
                        .foregroundStyle(Color.white)
                    Text(backendStatus.isRunning ? "Option + Shift + C" : "Accessibility is required")
                        .font(.switchBody(9, weight: .medium))
                        .foregroundStyle(Color.white.opacity(0.62))
                }
                Spacer()
                CopyPasteCue()
            }
            .padding(.horizontal, 11)
            .frame(width: 266, height: 52)
            .background(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Color.switchInk)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .stroke(Color.white.opacity(0.12), lineWidth: 1)
            )
        }
        .buttonStyle(.plain)
        .accessibilityLabel(
            backendStatus.isRunning
                ? "Open Switch. Switch is ready. Option Shift C for documents."
                : "Open Switch to finish Accessibility setup."
        )
    }
}

private struct CopyPasteCue: View {
    var body: some View {
        HStack(spacing: 3) {
            Image(systemName: "doc.on.doc")
                .font(.system(size: 10, weight: .semibold))
            Image(systemName: "arrow.right")
                .font(.system(size: 8, weight: .bold))
                .opacity(0.55)
            Image(systemName: "clipboard")
                .font(.system(size: 10, weight: .semibold))
        }
        .foregroundStyle(Color.switchLime)
        .frame(width: 40, height: 24)
        .accessibilityHidden(true)
    }
}
