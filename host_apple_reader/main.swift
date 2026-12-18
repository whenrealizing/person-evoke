import Foundation
#if canImport(Darwin)
import Darwin
#endif

// Hardcoded, read-only, zero-network, zero-subprocess helper for Person Evoke.
// Reads ONLY:
//   1. ~/Library/DoNotDisturb/DB/Assertions.json & ModeConfigurations.json
//   2. ~/Library/Biome/streams/restricted/App.InFocus/remote
// Writes ONLY:
//   ~/Library/Application Support/PersonEvoke/apple_shared.json

private let macEpochOffset: Double = 978307200.0

private func readUInt32LE(_ data: Data, _ offset: Int) -> UInt32 {
    guard offset >= 0, offset + 4 <= data.count else { return 0 }
    return UInt32(data[offset])
        | (UInt32(data[offset + 1]) << 8)
        | (UInt32(data[offset + 2]) << 16)
        | (UInt32(data[offset + 3]) << 24)
}

private func readUInt64LE(_ data: Data, _ offset: Int) -> UInt64 {
    guard offset >= 0, offset + 8 <= data.count else { return 0 }
    var val: UInt64 = 0
    for idx in 0..<8 {
        val |= UInt64(data[offset + idx]) << (UInt64(idx) * 8)
    }
    return val
}

private func readDoubleLE(_ data: Data, _ offset: Int) -> Double {
    Double(bitPattern: readUInt64LE(data, offset))
}

private func formatLocalMacTimestamp(_ macTs: Double) -> String {
    let date = Date(timeIntervalSince1970: macTs + macEpochOffset)
    let fmt = DateFormatter()
    fmt.locale = Locale(identifier: "en_US_POSIX")
    fmt.timeZone = TimeZone.current
    fmt.dateFormat = "yyyy-MM-dd HH:mm:ss"
    return fmt.string(from: date)
}

private func hexString(_ data: Data) -> String {
    data.map { String(format: "%02x", $0) }.joined()
}

// MARK: - SEGB v1/v2 Parser

private struct SegbRecord {
    let tsMac: Double
    let payload: Data
}

private func parseSegbFile(path: String) -> (format: String, records: [SegbRecord], meta: [String: Any]) {
    guard let buf = try? Data(contentsOf: URL(fileURLWithPath: path), options: .mappedIfSafe) else {
        return ("error", [], ["error": "read_failed"])
    }
    let n = buf.count
    var meta: [String: Any] = [
        "file_size": n,
        "header_hex": hexString(buf.prefix(32)),
        "tail_hex": hexString(buf.suffix(32)),
    ]

    // SEGB v2: 32-byte header starting with "SEGB"
    if n >= 32, buf.prefix(4) == Data([0x53, 0x45, 0x47, 0x42]) {
        let entriesCount = Int(readUInt32LE(buf, 4))
        meta["entries_count"] = entriesCount
        var records: [SegbRecord] = []
        let maxPossible = max(0, (n - 32) / 16)
        if entriesCount > 0 && entriesCount <= maxPossible {
            let trailerStart = n - entriesCount * 16
            var curOff = 32
            for i in 0..<entriesCount {
                let tOff = n - (i + 1) * 16
                let endOffset = Int(readUInt32LE(buf, tOff))
                let state = readUInt32LE(buf, tOff + 4)
                let creationTs = readDoubleLE(buf, tOff + 8)
                let absEnd = 32 + endOffset
                if absEnd < curOff || absEnd > trailerStart {
                    break
                }
                if state == 1 && absEnd >= curOff + 8 {
                    records.append(SegbRecord(tsMac: creationTs, payload: buf.subdata(in: (curOff + 8)..<absEnd)))
                }
                curOff = (absEnd + 3) & ~3
            }
        }
        return ("segb2", records, meta)
    }

    // SEGB v1 fallback: "SEGB" at offset 52..<56
    if n >= 56, buf.subdata(in: 52..<56) == Data([0x53, 0x45, 0x47, 0x42]) {
        var recordsV1: [SegbRecord] = []
        var pos = 56
        while pos + 32 <= n {
            let size = Int(readUInt32LE(buf, pos))
            let state = readUInt32LE(buf, pos + 4)
            let ts1 = readDoubleLE(buf, pos + 8)
            let ts2 = readDoubleLE(buf, pos + 16)
            if size == 0 || pos + 32 + size > n {
                break
            }
            if state == 1 {
                recordsV1.append(SegbRecord(tsMac: ts1 != 0 ? ts1 : ts2, payload: buf.subdata(in: (pos + 32)..<(pos + 32 + size))))
            }
            pos = pos + 32 + ((size + 7) & ~7)
        }
        return ("segb1", recordsV1, meta)
    }

    return ("unknown", [], meta)
}

// MARK: - Minimal Protobuf Wire Decoder

private enum ProtoValue {
    case varint(UInt64)
    case fixed64(Data, Double)
    case bytes(Data)
    case fixed32(Data)

    var wireType: Int {
        switch self {
        case .varint: return 0
        case .fixed64: return 1
        case .bytes: return 2
        case .fixed32: return 5
        }
    }
}

private func decodeProtobufWire(_ data: Data) -> [Int: [ProtoValue]] {
    var fields: [Int: [ProtoValue]] = [:]
    var i = 0
    let n = data.count

    func readVarint() -> UInt64? {
        var val: UInt64 = 0
        var shift: UInt64 = 0
        while i < n && shift < 70 {
            let b = data[i]
            i += 1
            val |= UInt64(b & 0x7F) << shift
            if (b & 0x80) == 0 {
                return val
            }
            shift += 7
        }
        return nil
    }

    while i < n {
        guard let tag = readVarint(), tag != 0 else { break }
        let fnum = Int(tag >> 3)
        let wtype = Int(tag & 0x07)
        if fnum == 0 { break }

        switch wtype {
        case 0:
            guard let v = readVarint() else { return fields }
            fields[fnum, default: []].append(.varint(v))
        case 1:
            guard i + 8 <= n else { return fields }
            let raw8 = data.subdata(in: i..<(i + 8))
            i += 8
            let dbl = readDoubleLE(raw8, 0)
            fields[fnum, default: []].append(.fixed64(raw8, dbl))
        case 2:
            guard let lenU = readVarint() else { return fields }
            let length = Int(clamping: lenU)
            guard length >= 0 && i + length <= n else { return fields }
            let chunk = data.subdata(in: i..<(i + length))
            i += length
            fields[fnum, default: []].append(.bytes(chunk))
        case 5:
            guard i + 4 <= n else { return fields }
            let raw4 = data.subdata(in: i..<(i + 4))
            i += 4
            fields[fnum, default: []].append(.fixed32(raw4))
        default:
            return fields
        }
    }
    return fields
}

// MARK: - App.InFocus Extractor

private struct AppFocusEvent {
    let bundleId: String
    let starting: Bool?
    let tsMac: Double
    let schemaSig: [String: Int]
}

private func isIgnoredSystemBundleId(_ s: String) -> Bool {
    let low = s.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    if low.isEmpty { return true }
    if low.hasPrefix("com.apple.springboard") {
        return true
    }
    let exactOrPrefix: [String] = [
        "com.apple.control-center",
        "com.apple.sleeplockscreen",
        "com.apple.clipviewservice",
        "com.apple.screenshotservicesservice",
        "com.apple.cover-sheet",
        "com.apple.spotlight",
        "com.apple.siri",
        "com.apple.loginwindow",
        "com.apple.screensaver",
    ]
    return exactOrPrefix.contains { low == $0 || low.hasPrefix($0 + ".") }
}

private func isBundleId(_ s: String) -> Bool {
    if s.isEmpty || s.count > 120 || !s.contains(".") || s.contains(" ") {
        return false
    }
    if s.hasPrefix("com.apple.SpringBoard.transitionReason") || s.hasPrefix("/app/") {
        return false
    }
    for scalar in s.unicodeScalars {
        let v = scalar.value
        let ok = (v >= 48 && v <= 57) || (v >= 65 && v <= 90) || (v >= 97 && v <= 122) || v == 46 || v == 95 || v == 45
        if !ok { return false }
    }
    return true
}

private func extractAppInFocusEvent(tsMac: Double, payload: Data) -> AppFocusEvent? {
    let fields = decodeProtobufWire(payload)
    if fields.isEmpty { return nil }

    var bundleId = ""
    for fnum in fields.keys.sorted() {
        for pv in fields[fnum] ?? [] {
            if case .bytes(let raw) = pv, let s = String(data: raw, encoding: .utf8), isBundleId(s) {
                bundleId = s
                break
            }
        }
        if !bundleId.isEmpty { break }
    }

    if bundleId.isEmpty, let f4 = fields[4] {
        for pv in f4 {
            if case .bytes(let raw) = pv {
                let sub = decodeProtobufWire(raw)
                for subF in [3, 1, 2, 4] {
                    for spv in sub[subF] ?? [] {
                        if case .bytes(let sraw) = spv, let s = String(data: sraw, encoding: .utf8), isBundleId(s) {
                            bundleId = s
                            break
                        }
                    }
                    if !bundleId.isEmpty { break }
                }
            }
            if !bundleId.isEmpty { break }
        }
    }

    if bundleId.isEmpty { return nil }

    var starting: Bool? = nil
    for fnum in [3, 5, 6, 1, 2, 4, 7, 8] {
        for pv in fields[fnum] ?? [] {
            if case .varint(let v) = pv, v == 0 || v == 1 {
                starting = (v == 1)
                break
            }
        }
        if starting != nil { break }
    }

    var eventTs = tsMac
    for fnum in fields.keys.sorted() {
        for pv in fields[fnum] ?? [] {
            if case .fixed64(_, let dbl) = pv, dbl.isFinite && dbl >= 6e8 && dbl <= 1.2e9 {
                eventTs = dbl
                break
            }
        }
        if eventTs != tsMac { break }
    }

    var schemaSig: [String: Int] = [:]
    for (k, vals) in fields {
        if let first = vals.first {
            schemaSig[String(k)] = first.wireType
        }
    }

    return AppFocusEvent(bundleId: bundleId, starting: starting, tsMac: eventTs, schemaSig: schemaSig)
}

// MARK: - Readers

private func readFocusMode(dndAssertionsPath: String, dndModesPath: String) -> (readable: Bool, focusMode: [String: Any]?) {
    guard let data = try? Data(contentsOf: URL(fileURLWithPath: dndAssertionsPath)),
          let root = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
        return (false, nil)
    }
    let dataArr = root["data"] as? [[String: Any]] ?? []
    let records = (dataArr.first?["storeAssertionRecords"] as? [[String: Any]]) ?? []
    if records.isEmpty {
        return (true, ["active": false, "mode_id": "", "mode_name": ""])
    }
    let details = records[0]["assertionDetails"] as? [String: Any] ?? [:]
    let modeId = details["assertionDetailsModeIdentifier"] as? String ?? ""
    var modeName = modeId
    if !modeId.isEmpty,
       let mData = try? Data(contentsOf: URL(fileURLWithPath: dndModesPath)),
       let mRoot = (try? JSONSerialization.jsonObject(with: mData)) as? [String: Any] {
        let mArr = mRoot["data"] as? [[String: Any]] ?? []
        let modeCfgs = mArr.first?["modeConfigurations"] as? [String: Any] ?? [:]
        if let cfg = modeCfgs[modeId] as? [String: Any],
           let modeObj = cfg["mode"] as? [String: Any],
           let nm = modeObj["name"] as? String, !nm.isEmpty {
            modeName = nm
        }
    }
    return (true, ["active": true, "mode_id": modeId, "mode_name": modeName])
}

private func readBiomeRemoteAppFocus(baseDir: String, startMacTs: Double) -> (readable: Bool, devices: [[String: Any]], items: [[String: Any]], debug: [String: Any]) {
    let fm = FileManager.default
    var isDir: ObjCBool = false
    guard fm.fileExists(atPath: baseDir, isDirectory: &isDir), isDir.boolValue,
          let devDirs = try? fm.contentsOfDirectory(atPath: baseDir) else {
        return (false, [], [], ["base_exists": false, "devices": [:]])
    }

    var devices: [[String: Any]] = []
    var items: [[String: Any]] = []
    var devDebugMap: [String: Any] = [:]
    let minMtimeUnix = (startMacTs + macEpochOffset) - 86400.0
    let nowMacTs = Date().timeIntervalSince1970 - macEpochOffset

    for devUuid in devDirs.sorted() {
        if devUuid.hasPrefix(".") { continue }
        let devPath = (baseDir as NSString).appendingPathComponent(devUuid)
        var subDir: ObjCBool = false
        guard fm.fileExists(atPath: devPath, isDirectory: &subDir), subDir.boolValue else { continue }

        guard let fnames = try? fm.contentsOfDirectory(atPath: devPath) else {
            devices.append([
                "device_id": devUuid,
                "device_name": "",
                "platform": "apple",
                "last_event_at": "",
            ])
            devDebugMap[devUuid] = ["error": "list_failed"]
            continue
        }

        var fileEntries: [(mtime: Double, path: String)] = []
        for fname in fnames {
            let low = fname.lowercased()
            if fname.hasPrefix(".") || low.contains("lock") || low.contains("tombstone") {
                continue
            }
            let fpath = (devPath as NSString).appendingPathComponent(fname)
            if let attrs = try? fm.attributesOfItem(atPath: fpath),
               let ftype = attrs[.type] as? FileAttributeType, ftype == .typeRegular,
               let mdate = attrs[.modificationDate] as? Date {
                fileEntries.append((mdate.timeIntervalSince1970, fpath))
            }
        }
        fileEntries.sort { $0.mtime > $1.mtime }

        var recentFiles = fileEntries.filter { $0.mtime >= minMtimeUnix }.map { $0.path }
        if recentFiles.isEmpty {
            recentFiles = Array(fileEntries.prefix(3).map { $0.path })
        }

        var rawEvents: [AppFocusEvent] = []
        var totalRecords = 0
        var fmtSeen = ""
        var sampleSchema: [String: Int]? = nil
        var firstMeta: [String: Any]? = nil

        for fpath in recentFiles.prefix(6) {
            let parsed = parseSegbFile(path: fpath)
            if fmtSeen.isEmpty { fmtSeen = parsed.format }
            if firstMeta == nil { firstMeta = parsed.meta }
            totalRecords += parsed.records.count
            for rec in parsed.records {
                if let ev = extractAppInFocusEvent(tsMac: rec.tsMac, payload: rec.payload) {
                    if sampleSchema == nil { sampleSchema = ev.schemaSig }
                    if ev.tsMac >= (startMacTs - 3600.0) {
                        rawEvents.append(ev)
                    }
                }
            }
        }

        rawEvents.sort { $0.tsMac < $1.tsMac }
        var sessions: [(bundleId: String, startTs: Double, endTs: Double)] = []
        let hasStartingFlag = rawEvents.contains { $0.starting != nil }

        if hasStartingFlag {
            var openApp: String? = nil
            var openTs: Double? = nil
            for ev in rawEvents {
                if isIgnoredSystemBundleId(ev.bundleId) {
                    if let prevApp = openApp, let prevTs = openTs, ev.tsMac > prevTs {
                        let dur = min(3600.0, ev.tsMac - prevTs)
                        sessions.append((prevApp, prevTs, prevTs + dur))
                    }
                    openApp = nil
                    openTs = nil
                    continue
                }
                if ev.starting == true {
                    if let prevApp = openApp, let prevTs = openTs, ev.tsMac > prevTs {
                        let dur = min(3600.0, ev.tsMac - prevTs)
                        sessions.append((prevApp, prevTs, prevTs + dur))
                    }
                    openApp = ev.bundleId
                    openTs = ev.tsMac
                } else if ev.starting == false {
                    if openApp == ev.bundleId, let prevTs = openTs, ev.tsMac >= prevTs {
                        let dur = min(3600.0, max(1.0, ev.tsMac - prevTs))
                        sessions.append((ev.bundleId, prevTs, prevTs + dur))
                        openApp = nil
                        openTs = nil
                    }
                }
            }
            if let trailingApp = openApp, let trailingTs = openTs, nowMacTs > trailingTs {
                let dur = min(1800.0, max(10.0, nowMacTs - trailingTs))
                sessions.append((trailingApp, trailingTs, trailingTs + dur))
            }
        } else {
            for idx in 0..<rawEvents.count {
                if isIgnoredSystemBundleId(rawEvents[idx].bundleId) {
                    continue
                }
                let sTs = rawEvents[idx].tsMac
                let eTs: Double
                if idx + 1 < rawEvents.count {
                    eTs = min(sTs + 300.0, max(sTs + 15.0, rawEvents[idx + 1].tsMac))
                } else {
                    eTs = sTs + 30.0
                }
                sessions.append((rawEvents[idx].bundleId, sTs, eTs))
            }
        }

        var lastEventTs: Double? = nil
        var pairedToday = 0
        for sess in sessions {
            if isIgnoredSystemBundleId(sess.bundleId) { continue }
            if lastEventTs == nil || sess.endTs > lastEventTs! {
                lastEventTs = sess.endTs
            }
            if sess.endTs < startMacTs { continue }
            let csTs = max(sess.startTs, startMacTs)
            let durSec = max(1, Int((sess.endTs - csTs).rounded()))
            items.append([
                "source": "biome_remote",
                "device_id": devUuid,
                "device_name": "",
                "platform": "apple",
                "bundle_id": sess.bundleId,
                "domain": "",
                "duration_sec": durSec,
                "first_at": formatLocalMacTimestamp(csTs),
                "last_at": formatLocalMacTimestamp(sess.endTs),
            ])
            pairedToday += 1
        }

        devices.append([
            "device_id": devUuid,
            "device_name": "",
            "platform": "apple",
            "last_event_at": lastEventTs != nil ? formatLocalMacTimestamp(lastEventTs!) : "",
        ])

        var devDbg: [String: Any] = [
            "files_total": fileEntries.count,
            "files_scanned": min(6, recentFiles.count),
            "format": fmtSeen,
            "records_parsed": totalRecords,
            "events_recent": rawEvents.count,
            "sessions_today": pairedToday,
        ]
        if let s = sampleSchema { devDbg["sample_schema"] = s }
        if totalRecords == 0, let fmMeta = firstMeta { devDbg["first_file_meta"] = fmMeta }
        devDebugMap[devUuid] = devDbg
    }

    return (true, devices, items, ["base_exists": true, "devices": devDebugMap])
}

// MARK: - Main Entrypoint

private func run() {
    let home = NSHomeDirectory()
    let dndAssertions = "\(home)/Library/DoNotDisturb/DB/Assertions.json"
    let dndModes = "\(home)/Library/DoNotDisturb/DB/ModeConfigurations.json"
    let biomeRemote = "\(home)/Library/Biome/streams/restricted/App.InFocus/remote"

    let outDir = "\(home)/Library/Application Support/PersonEvoke"
    let outFile = "\(outDir)/apple_shared.json"
    let tmpFile = "\(outDir)/apple_shared.json.tmp"

    let startOfDay = Calendar.current.startOfDay(for: Date())
    let startMacTs = startOfDay.timeIntervalSince1970 - macEpochOffset

    let dndRes = readFocusMode(dndAssertionsPath: dndAssertions, dndModesPath: dndModes)
    let biomeRes = readBiomeRemoteAppFocus(baseDir: biomeRemote, startMacTs: startMacTs)

    let readable: [String: Bool] = [
        "dnd_db": dndRes.readable,
        "biome": biomeRes.readable,
    ]
    let fdaGranted = dndRes.readable || biomeRes.readable

    var payload: [String: Any] = [
        "ok": true,
        "generated_at": formatLocalMacTimestamp(Date().timeIntervalSince1970 - macEpochOffset),
        "reader": "PersonEvokeReader.app",
        "fda_granted": fdaGranted,
        "readable": readable,
        "biome_devices": biomeRes.devices,
        "screen_time_today": biomeRes.items,
        "biome_app_focus_debug": biomeRes.debug,
    ]
    if let fm = dndRes.focusMode {
        payload["focus_mode"] = fm
    } else {
        payload["focus_mode"] = NSNull()
    }

    try? FileManager.default.createDirectory(atPath: outDir, withIntermediateDirectories: true)
    guard let jsonData = try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys]) else {
        return
    }
    let tmpUrl = URL(fileURLWithPath: tmpFile)
    let outUrl = URL(fileURLWithPath: outFile)
    do {
        try jsonData.write(to: tmpUrl, options: .atomic)
        chmod(tmpFile, 0o600)
        if FileManager.default.fileExists(atPath: outFile) {
            _ = try FileManager.default.replaceItemAt(outUrl, withItemAt: tmpUrl)
        } else {
            try FileManager.default.moveItem(at: tmpUrl, to: outUrl)
        }
        chmod(outFile, 0o600)
    } catch {
        fputs("PersonEvokeReader write error: \(error)\n", stderr)
    }
}

run()
