import Foundation

struct JournalLoadError: Error {
    let message: String
}

enum JournalPresentation {
    static func decode(_ data: Data?, backendError: String?, expectedDate: String)
        -> Result<FMDayDigest, JournalLoadError> {
        if let error = backendError {
            return .failure(JournalLoadError(message: String(error.prefix(1600))))
        }
        guard let data = data, !data.isEmpty else {
            return .failure(JournalLoadError(message: "The journal service returned no data."))
        }
        do {
            let digest = try JSONDecoder().decode(FMDayDigest.self, from: data)
            guard digest.date == expectedDate else {
                return .failure(JournalLoadError(message: "The journal service returned a different day. Retry to load the selected date."))
            }
            return .success(digest)
        } catch let DecodingError.keyNotFound(key, context) {
            let path = (context.codingPath.map { $0.stringValue } + [key.stringValue]).joined(separator: ".")
            return .failure(JournalLoadError(message: "Journal data is missing the field \(path)."))
        } catch let DecodingError.typeMismatch(_, context) {
            let path = context.codingPath.map { $0.stringValue }.joined(separator: ".")
            return .failure(JournalLoadError(message: "Journal data has an unexpected value at \(path)."))
        } catch {
            return .failure(JournalLoadError(message: "The journal service returned unreadable data. \(error.localizedDescription)"))
        }
    }

    static func snapshotLabel(generatedAt: String?, isToday: Bool) -> String {
        let prefix = isToday ? "MANUAL SNAPSHOT" : "DAILY RECORD"
        guard let generated = generatedAt, generated.count >= 16 else { return prefix }
        return prefix + " · " + String(generated.dropFirst(11).prefix(5))
    }
}
