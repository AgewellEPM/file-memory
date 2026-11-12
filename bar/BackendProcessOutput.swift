import Foundation

// Both pipes must drain concurrently: a child filling stderr can otherwise
// block forever while its parent waits for EOF on stdout.
enum BackendProcessOutput {
    private final class Capture: @unchecked Sendable {
        private let lock = NSLock()
        private var bytes = Data()

        func read(_ handle: FileHandle) {
            let value = handle.readDataToEndOfFile()
            lock.lock()
            bytes = value
            lock.unlock()
        }

        func value() -> Data {
            lock.lock()
            defer { lock.unlock() }
            return bytes
        }
    }

    static func read(stdout: FileHandle, stderr: FileHandle) -> (stdout: Data, stderr: Data) {
        let errors = Capture()
        let group = DispatchGroup()
        group.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            errors.read(stderr)
            group.leave()
        }
        let output = stdout.readDataToEndOfFile()
        group.wait()
        return (output, errors.value())
    }
}
