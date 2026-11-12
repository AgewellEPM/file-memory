import Foundation

@main
struct JournalPresentationTests {
    static func main() throws {
        let day = "2026-11-07"
        let empty: [String: Any] = [
            "date": day, "generated_at": "2026-11-07T13:45:00", "narrative": "No captures.",
            "items_captured": 0, "screenshots": 0, "conversations": 0, "notes": 0,
            "active_seconds": 0, "active_time": "—", "focus_level": "Unobserved",
            "top_topics": [], "commits": 0, "working_changes": 0, "entries": [],
        ]
        let data = try JSONSerialization.data(withJSONObject: empty)
        guard case .success(let digest) = JournalPresentation.decode(data, backendError: nil, expectedDate: day) else {
            fatalError("A genuine empty day is valid, unlike an unavailable day")
        }
        precondition(digest.items_captured == 0)
        guard case .failure(let failed) = JournalPresentation.decode(data, backendError: "database locked", expectedDate: day) else {
            fatalError("A backend failure must not be displayed as a successful empty day")
        }
        precondition(failed.message == "database locked")
        guard case .failure = JournalPresentation.decode(data, backendError: nil, expectedDate: "2026-11-08") else {
            fatalError("The wrong day must never populate the selected date")
        }
        var malformed = empty
        malformed["items_captured"] = "unknown"
        let bad = try JSONSerialization.data(withJSONObject: malformed)
        guard case .failure(let error) = JournalPresentation.decode(bad, backendError: nil, expectedDate: day) else {
            fatalError("Invalid counts must remain unavailable, not become zero")
        }
        precondition(error.message.contains("items_captured"))
        precondition(JournalPresentation.snapshotLabel(generatedAt: digest.generated_at, isToday: true) == "MANUAL SNAPSHOT · 13:45")
        print("Journal presentation checks passed: empty, failed, malformed and wrong-day results remain distinct.")
    }
}
