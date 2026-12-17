import AVFoundation
import AppKit

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

func timestamp(_ value: CMTime) -> String {
    let ms = Int((value.seconds * 1000).rounded())
    return String(format: "%02d:%02d:%02d.%03d", ms/3600000, ms/60000%60, ms/1000%60, ms%1000)
}

let args = CommandLine.arguments
guard args.count == 3 else { fail("用法：swift shot_sheet.swift 视频路径 输出.jpg") }
let output = URL(fileURLWithPath: args[2])
guard !FileManager.default.fileExists(atPath: output.path) else { fail("输出文件已存在，请换一个文件名。") }
let asset = AVURLAsset(url: URL(fileURLWithPath: args[1]))

do {
    guard let video = try await asset.loadTracks(withMediaType: .video).first else { fail("未找到视频轨。") }
    let duration = try await asset.load(.duration)
    let (size, transform, range) = try await video.load(.naturalSize, .preferredTransform, .timeRange)
    let rect = CGRect(origin: .zero, size: size).applying(transform)
    let audio = try await !asset.loadTracks(withMediaType: .audio).isEmpty
    guard duration.seconds.isFinite, range.duration.seconds.isFinite, range.duration.seconds > 0 else {
        fail("无法读取视频时长。")
    }
    print("时长 \(timestamp(duration))  尺寸 \(Int(rect.width))×\(Int(rect.height))  音轨 \(audio ? "有" : "无")")

    let generator = AVAssetImageGenerator(asset: asset)
    generator.appliesPreferredTrackTransform = true
    generator.maximumSize = CGSize(width: 480, height: 480)
    generator.requestedTimeToleranceBefore = .zero
    generator.requestedTimeToleranceAfter = .zero
    let w = rect.height > rect.width ? 286 : 460
    let h = rect.height > rect.width ? 520 : 304
    guard let ctx = CGContext(data: nil, width: w*3, height: h*2, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
        else { fail("无法建立画布。") }
    ctx.setFillColor(CGColor(gray: 0.09, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w*3, height: h*2))
    for i in 0..<6 {
        let seconds = range.start.seconds + range.duration.seconds * (Double(i)+0.5)/6
        let (frame, time) = try await generator.image(at: CMTime(seconds: seconds, preferredTimescale: 60000))
        let scale = min(CGFloat(w-12)/CGFloat(frame.width), CGFloat(h-42)/CGFloat(frame.height))
        let width = CGFloat(frame.width)*scale, height = CGFloat(frame.height)*scale
        let x = CGFloat(i%3*w), y = CGFloat((1-i/3)*h)
        ctx.draw(frame, in: CGRect(x: x+(CGFloat(w)-width)/2, y: y+(CGFloat(h)+30-height)/2, width: width, height: height))
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(cgContext: ctx, flipped: false)
        let label = NSAttributedString(string: timestamp(time), attributes: [
            .font: NSFont.monospacedDigitSystemFont(ofSize: 17, weight: .medium), .foregroundColor: NSColor.white])
        label.draw(at: CGPoint(x: x+(CGFloat(w)-label.size().width)/2, y: y+7))
        NSGraphicsContext.restoreGraphicsState()
    }
    guard let image = ctx.makeImage(), let data = NSBitmapImageRep(cgImage: image)
        .representation(using: .jpeg, properties: [.compressionFactor: 0.9]) else { fail("JPEG 编码失败。") }
    try data.write(to: output, options: .withoutOverwriting)
    print(output.path)
} catch {
    fail("生成索引图失败，\(error.localizedDescription)")
}
