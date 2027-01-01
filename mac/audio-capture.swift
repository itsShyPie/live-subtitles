// Streams everything playing on this Mac to stdout as 16 kHz mono float32 PCM.
// Exit codes: 3 = no permission, 4 = capture failed or stopped. Ends when stdin closes.
import AVFoundation
import CoreGraphics
import Foundation
import ScreenCaptureKit

func fail(_ code: Int32, _ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(code)
}

final class Capture: NSObject, SCStreamOutput, SCStreamDelegate {
    var stream: SCStream?
    let queue = DispatchQueue(label: "audio")

    func start() async throws {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        guard let display = content.displays.first else { fail(4, "No display found") }
        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.excludesCurrentProcessAudio = true
        config.sampleRate = 16000
        config.channelCount = 1
        // Only sound is wanted: keep the unavoidable video stream tiny and never read it.
        config.width = 2
        config.height = 2
        config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
        let filter = SCContentFilter(display: display, excludingApplications: [], exceptingWindows: [])
        let stream = SCStream(filter: filter, configuration: config, delegate: self)
        try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: queue)
        try await stream.startCapture()
        self.stream = stream
        FileHandle.standardError.write("READY\n".data(using: .utf8)!)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, buffer.isValid else { return }
        try? buffer.withAudioBufferList { list, _ in
            guard let first = list.first, let data = first.mData else { return }
            var offset = 0
            while offset < Int(first.mDataByteSize) {
                let n = write(1, data + offset, Int(first.mDataByteSize) - offset)
                if n <= 0 { exit(0) }
                offset += n
            }
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fail(4, "Capture stopped: \(error.localizedDescription)")
    }
}

if !CGPreflightScreenCaptureAccess() {
    if !CommandLine.arguments.contains("--no-prompt") { CGRequestScreenCaptureAccess() }
    fail(3, "No permission to record system audio")
}
Thread.detachNewThread {
    _ = try? FileHandle.standardInput.readToEnd()
    exit(0)
}
let capture = Capture()
Task {
    do { try await capture.start() } catch { fail(4, "Could not start: \(error.localizedDescription)") }
}
dispatchMain()
