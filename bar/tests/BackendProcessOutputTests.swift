import Foundation

@main
struct BackendProcessOutputTests {
    static func main() throws {
        let count = 2 * 1024 * 1024
        if CommandLine.arguments.contains("--child") {
            let output = Data(repeating: 65, count: count)
            let errors = Data(repeating: 66, count: count)
            if CommandLine.arguments.contains("--stdout-first") {
                FileHandle.standardOutput.write(output)
                FileHandle.standardError.write(errors)
            } else {
                FileHandle.standardError.write(errors)
                FileHandle.standardOutput.write(output)
            }
            return
        }

        for stdoutFirst in [false, true] {
            let child = Process()
            child.executableURL = URL(fileURLWithPath: CommandLine.arguments[0])
            child.arguments = ["--child"] + (stdoutFirst ? ["--stdout-first"] : [])
            let output = Pipe(), errors = Pipe()
            child.standardOutput = output
            child.standardError = errors
            try child.run()
            defer { if child.isRunning { child.terminate(); child.waitUntilExit() } }
            let watchdog = DispatchWorkItem { if child.isRunning { child.terminate() } }
            DispatchQueue.global().asyncAfter(deadline: .now() + 10, execute: watchdog)
            let captured: (stdout: Data, stderr: Data)
            if CommandLine.arguments.contains("--legacy-reproducer") {
                captured = (output.fileHandleForReading.readDataToEndOfFile(),
                            errors.fileHandleForReading.readDataToEndOfFile())
            } else {
                captured = BackendProcessOutput.read(stdout: output.fileHandleForReading,
                                                     stderr: errors.fileHandleForReading)
            }
            child.waitUntilExit()
            watchdog.cancel()
            guard child.terminationStatus == 0,
                  captured.stdout == Data(repeating: 65, count: count),
                  captured.stderr == Data(repeating: 66, count: count) else {
                FileHandle.standardError.write(Data("Pipe drain failed or deadlocked\n".utf8))
                exit(1)
            }
        }
        print("2 backend pipe regressions passed; children exited.")
    }
}
