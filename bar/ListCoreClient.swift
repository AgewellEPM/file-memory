import Foundation

struct ListCoreSourceHealth: Decodable, Sendable {
    let configured: Bool
    let available: Bool
    let mode: String
    let path: String?
}

struct ListCoreHealth: Decodable, Sendable {
    let service: String
    let version: String
    let status: String
    let contractVersions: [String]
    let legacyCatalog: ListCoreSourceHealth
    let projectRoots: [String]
}

struct ListCoreJob: Decodable, Sendable {
    let id: String
    let question: String
    let status: String
    let currentStage: String
    let recordsExamined: Int
    let sourcesConsulted: Int
    let evidenceIds: [String]
    let warnings: [String]
    let answer: String?
}

struct ListCoreDayRankedMetric: Decodable, Sendable {
    let name: String
    let seconds: Int
}

struct ListCoreDayEntry: Decodable, Sendable {
    let id: String
    let location: String
    let title: String
    let summary: String
    let why: String?
    let tags: [String]
    let project: String?
    let savedAt: String
    let thumbnailLocation: String?
    let sourceKind: String
}

struct ListCoreDayTimelineEvent: Decodable, Sendable {
    let id: String
    let eventType: String
    let occurredAt: String
    let label: String
    let detail: String
    let app: String?
    let location: String?
    let project: String?
    let machineId: String?
    let machineName: String?
    let platform: String?
    let inferred: Bool
}

struct ListCoreDayMachineSummary: Decodable, Sendable {
    let machineId: String
    let machineName: String
    let platform: String
    let eventsExamined: Int
    let observedSeconds: Int
    let engagedSeconds: Int
    let focusedSeconds: Int
    let runtimeSeconds: Int
    let sessionSeconds: Int
    let unknownSeconds: Int
    let coveragePercent: Double
    let trackingSince: String?
    let lastObservedAt: String?
    let collectorStatus: String
    let collectorMessage: String
    let apps: [ListCoreDayRankedMetric]
    let projects: [ListCoreDayRankedMetric]
}

struct ListCoreDayReceipt: Decodable, Sendable {
    let mode: String
    let eventsExamined: Int
    let observedSeconds: Int
    let engagedSeconds: Int
    let focusedSeconds: Int
    let runtimeSeconds: Int
    let sessionSeconds: Int
    let unknownSeconds: Int
    let coveragePercent: Double
    let trackingSince: String?
    let lastObservedAt: String?
    let collectorStatus: String
    let collectorMessage: String
    let permissions: [String: Bool]
    let missingPermissions: [String]
    let watchRoots: [String: String]
    let unavailableRoots: [String]
    let sourceRecordsModified: Int
}

struct ListCoreDaySummary: Decodable, Sendable {
    let schemaVersion: String
    let date: String
    let generatedAt: String
    let narrative: String
    let itemsCaptured: Int
    let screenshots: Int
    let conversations: Int
    let notes: Int
    let projectsObserved: Int
    let topTopics: [String]
    let apps: [ListCoreDayRankedMetric]
    let projects: [ListCoreDayRankedMetric]
    let entries: [ListCoreDayEntry]
    let activityTimeline: [ListCoreDayTimelineEvent]
    let machines: [ListCoreDayMachineSummary]
    let receipt: ListCoreDayReceipt
}

enum ListCoreClientError: LocalizedError {
    case invalidResponse
    case server(Int, String)

    var errorDescription: String? {
        switch self {
        case .invalidResponse: return "LIST Core returned an invalid response."
        case let .server(code, detail): return "LIST Core HTTP \(code): \(detail)"
        }
    }
}

/// Backward-compatible bridge from the native Mac client to portable LIST Core.
/// All callbacks return on the main queue so AppKit state is never mutated from
/// URLSession's worker queue.
final class ListCoreClient {
    private let baseURL: URL
    private let session: URLSession

    init(baseURL: URL = URL(string: "http://127.0.0.1:47321/v1")!,
         session: URLSession = .shared) {
        self.baseURL = baseURL
        self.session = session
    }

    func health(completion: @escaping (Result<ListCoreHealth, Error>) -> Void) {
        get("health", as: ListCoreHealth.self, completion: completion)
    }

    func jobs(completion: @escaping (Result<[ListCoreJob], Error>) -> Void) {
        var components = URLComponents(url: baseURL.appendingPathComponent("jobs"),
                                       resolvingAgainstBaseURL: false)
        components?.queryItems = [URLQueryItem(name: "limit", value: "100")]
        guard let url = components?.url else {
            completion(.failure(ListCoreClientError.invalidResponse))
            return
        }
        get(url, as: [ListCoreJob].self, completion: completion)
    }

    func createJob(question: String,
                   completion: @escaping (Result<ListCoreJob, Error>) -> Void) {
        var request = URLRequest(url: baseURL.appendingPathComponent("jobs"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.timeoutInterval = 4
        request.httpBody = try? JSONSerialization.data(withJSONObject: ["question": question])
        perform(request, as: ListCoreJob.self, completion: completion)
    }

    func daySummary(date: String,
                    completion: @escaping (Result<ListCoreDaySummary, Error>) -> Void) {
        let allowed = CharacterSet(charactersIn: "0123456789-")
        guard date.count == 10, date.unicodeScalars.allSatisfy(allowed.contains) else {
            completion(.failure(ListCoreClientError.invalidResponse))
            return
        }
        get("days/\(date)", as: ListCoreDaySummary.self, completion: completion)
    }

    private func get<T: Decodable & Sendable>(_ relative: String, as type: T.Type,
                                   completion: @escaping (Result<T, Error>) -> Void) {
        get(baseURL.appendingPathComponent(relative), as: type, completion: completion)
    }

    private func get<T: Decodable & Sendable>(_ url: URL, as type: T.Type,
                                   completion: @escaping (Result<T, Error>) -> Void) {
        var request = URLRequest(url: url)
        request.timeoutInterval = 2
        perform(request, as: type, completion: completion)
    }

    private func perform<T: Decodable & Sendable>(_ request: URLRequest, as type: T.Type,
                                       completion: @escaping (Result<T, Error>) -> Void) {
        session.dataTask(with: request) { data, response, error in
            let result: Result<T, Error>
            if let error = error {
                result = .failure(error)
            } else if let http = response as? HTTPURLResponse,
                      !(200..<300).contains(http.statusCode) {
                let detail = data.flatMap { String(data: $0, encoding: .utf8) } ?? "request failed"
                result = .failure(ListCoreClientError.server(http.statusCode, detail))
            } else if let data = data {
                do { result = .success(try JSONDecoder().decode(type, from: data)) }
                catch { result = .failure(error) }
            } else {
                result = .failure(ListCoreClientError.invalidResponse)
            }
            DispatchQueue.main.async { completion(result) }
        }.resume()
    }
}
