import Combine
import Foundation

struct CaptureHistoryEvent: Codable, Identifiable, Equatable {
    var version: Int
    var id: UUID
    var capturedAt: String
    var source: String
    var profile: String
    var excerpt: String
    var chars: Int
    var tables: Int
    var rich: Bool
    var warnings: Int

    enum CodingKeys: String, CodingKey {
        case version, id, source, profile, excerpt, chars, tables, rich, warnings
        case capturedAt = "captured_at"
    }
}

final class JSONLineDecoder {
    private var buffer = Data()
    private let decoder = JSONDecoder()

    func append(_ chunk: Data) -> [CaptureHistoryEvent] {
        buffer.append(chunk)
        var events: [CaptureHistoryEvent] = []

        while let newline = buffer.firstIndex(of: 0x0A) {
            let line = Data(buffer[..<newline])
            buffer.removeSubrange(...newline)
            guard !line.isEmpty,
                  let event = try? decoder.decode(CaptureHistoryEvent.self, from: line),
                  event.version == 1 else {
                continue
            }
            events.append(event)
        }
        return events
    }
}

@MainActor
final class HistoryStore: ObservableObject {
    static let shared = HistoryStore()

    @Published private(set) var records: [CaptureHistoryEvent] = []
    private let limit: Int

    init(limit: Int = 50) {
        self.limit = max(1, limit)
    }

    func ingest(_ events: [CaptureHistoryEvent]) {
        for event in events {
            records.removeAll { $0.id == event.id }
            records.insert(event, at: 0)
        }
        if records.count > limit {
            records.removeLast(records.count - limit)
        }
    }

    func filtered(query: String, profile: String) -> [CaptureHistoryEvent] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines)
        return records.filter { event in
            let matchesProfile = profile == "All"
                || event.profile.caseInsensitiveCompare(profile) == .orderedSame
            let matchesQuery = needle.isEmpty
                || event.source.localizedCaseInsensitiveContains(needle)
                || event.excerpt.localizedCaseInsensitiveContains(needle)
            return matchesProfile && matchesQuery
        }
    }

    func clear() {
        records.removeAll()
    }
}
