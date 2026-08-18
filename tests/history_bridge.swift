import Foundation

private func require(_ condition: @autoclosure () -> Bool, _ message: String) {
    if !condition() {
        FileHandle.standardError.write(Data("FAIL: \(message)\n".utf8))
        exit(1)
    }
}

private func event(
    id: UUID = UUID(),
    source: String = "Résumé.pdf",
    profile: String = "document",
    excerpt: String = "First second third"
) -> CaptureHistoryEvent {
    CaptureHistoryEvent(
        version: 1,
        id: id,
        capturedAt: "2026-08-17T12:30:00+00:00",
        source: source,
        profile: profile,
        excerpt: excerpt,
        chars: excerpt.count,
        tables: profile == "spreadsheet" ? 1 : 0,
        rich: true,
        warnings: 0
    )
}

private func line(_ event: CaptureHistoryEvent) -> Data {
    var data = try! JSONEncoder().encode(event)
    data.append(0x0A)
    return data
}

@main
struct HistoryBridgeTests {
    @MainActor
    static func main() {
        let first = event(excerpt: "Unicode — नमस्ते")
        let second = event(profile: "spreadsheet", excerpt: "Cells and totals")
        let bytes = line(first) + Data("not json\n".utf8) + line(second)
        let split = bytes.count / 2
        let decoder = JSONLineDecoder()

        let before = decoder.append(bytes.prefix(split))
        let after = decoder.append(bytes.suffix(from: split))
        require(before.count + after.count == 2, "split and malformed lines")
        require((before + after).map(\.excerpt) == [first.excerpt, second.excerpt], "event order")

        var rejected = first
        rejected.version = 2
        require(decoder.append(line(rejected)).isEmpty, "unknown event version")

        let store = HistoryStore(limit: 50)
        let many = (0..<55).map { event(excerpt: "row \($0)") }
        store.ingest(many)
        require(store.records.count == 50, "history cap")
        require(store.records.first?.excerpt == "row 54", "newest first")
        store.ingest([many.last!])
        require(store.records.count == 50, "deduplicate IDs")

        store.ingest([event(source: "Budget.pdf", profile: "spreadsheet", excerpt: "Q4 forecast")])
        require(store.filtered(query: "budget", profile: "All").count == 1, "source search")
        require(store.filtered(query: "forecast", profile: "Spreadsheet").count == 1, "profile filter")
        require(store.filtered(query: "forecast", profile: "Document").isEmpty, "profile exclusion")

        store.clear()
        require(store.records.isEmpty, "clear")

        let fixtureURL = URL(fileURLWithPath: CommandLine.arguments[1])
        let fixture = try! Data(contentsOf: fixtureURL)
        require(JSONLineDecoder().append(fixture).count == 1, "Python contract fixture")
        print("history bridge: ok")
    }
}
