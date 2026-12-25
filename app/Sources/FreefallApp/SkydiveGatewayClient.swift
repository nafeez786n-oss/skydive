import Foundation
import SwiftUI

/// Authenticated loopback JSON-RPC client speaking to Python `SkydiveGateway` (M28).
/// Never fabricates success locally: errors and disconnects surface in `lastError`.
@MainActor
public final class SkydiveGatewayClient: ObservableObject {
    @Published public var snapshot = ControlCenterSnapshot()
    @Published public var connected = false
    @Published public var lastError: String?
    @Published public var endpointURL: String
    @Published public var authToken: String

    private let session: URLSession

    public init(endpointURL: String = "http://127.0.0.1:0/rpc", authToken: String = "") {
        self.endpointURL = endpointURL
        self.authToken = authToken
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 10
        cfg.timeoutIntervalForResource = 30
        self.session = URLSession(configuration: cfg)
    }

    private func sendRPC(_ payload: [String: Any]) async -> [String: Any]? {
        guard let url = URL(string: endpointURL), let host = url.host,
              ["127.0.0.1", "localhost", "::1"].contains(host) else {
            lastError = "Gateway endpoint must be loopback (127.0.0.1 / localhost)"
            connected = false
            return nil
        }
        guard !authToken.isEmpty else {
            lastError = "Gateway bearer token is not configured"
            connected = false
            return nil
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
        do {
            req.httpBody = try JSONSerialization.data(withJSONObject: payload)
            let (data, resp) = try await session.data(for: req)
            guard let http = resp as? HTTPURLResponse else {
                lastError = "Invalid response from gateway"
                connected = false
                return nil
            }
            let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
            guard http.statusCode == 200 else {
                lastError = (obj["error"] as? String) ?? "HTTP \(http.statusCode)"
                connected = false
                return nil
            }
            connected = true
            lastError = nil
            return obj
        } catch {
            lastError = "Gateway unreachable: \(error.localizedDescription)"
            connected = false
            return nil
        }
    }

    public func refresh(projectId: String? = nil) async {
        var req: [String: Any] = ["type": "skydive.snapshot"]
        if let projectId, !projectId.isEmpty { req["project_id"] = projectId }
        guard let res = await sendRPC(req), let raw = res["snapshot"] as? [String: Any] else { return }
        let modeRaw = (raw["mode"] as? String) ?? "supervised"
        let mode: SkydiveExecutionMode = switch modeRaw {
        case "guide": .guide
        case "dry_run": .dryRun
        case "autonomous_project": .autonomousProject
        default: .supervised
        }
        let rawTasks = raw["tasks"] as? [[String: Any]] ?? []
        let tasks = rawTasks.compactMap { t -> ControlCenterTask? in
            guard let id = t["id"] as? String, let title = t["title"] as? String else { return nil }
            return ControlCenterTask(
                id: id,
                title: title,
                milestone: (t["milestone"] as? String) ?? "",
                agent: (t["agent"] as? String) ?? "",
                status: (t["status"] as? String) ?? "pending",
                requiresApproval: (t["requires_approval"] as? Bool) ?? false
            )
        }
        let rawApprovals = raw["approvals"] as? [[String: Any]] ?? []
        let approvals = rawApprovals.compactMap { a -> ControlCenterApproval? in
            guard let id = a["id"] as? String else { return nil }
            return ControlCenterApproval(
                id: id,
                action: (a["action"] as? String) ?? "",
                category: (a["category"] as? String) ?? "",
                summary: (a["summary"] as? String) ?? "",
                riskTier: (a["risk_tier"] as? String) ?? "high"
            )
        }
        let models = raw["models"] as? [String] ?? []
        snapshot = ControlCenterSnapshot(
            projectTitle: (raw["project_title"] as? String) ?? "No active project",
            mode: mode,
            activeModel: models.first ?? "Unconfigured",
            modelLocality: models.isEmpty ? "none" : "registered",
            availableRAMGB: (raw["available_ram_gb"] as? Double) ?? 0,
            thermalState: (raw["thermal_state"] as? String) ?? "nominal",
            latestCheckpoint: raw["latest_checkpoint"] as? String,
            tasks: tasks,
            approvals: approvals,
            deliverables: raw["deliverables"] as? [String] ?? [],
            recentLogs: raw["recent_logs"] as? [String] ?? []
        )
    }

    public func submitObjective(_ goal: String, mode: SkydiveExecutionMode) async {
        let modeWire: String = switch mode {
        case .guide: "guide"
        case .dryRun: "dry_run"
        case .supervised: "supervised"
        case .autonomousProject: "autonomous_project"
        }
        _ = await sendRPC(["type": "project.plan", "goal": goal, "mode": modeWire])
        await refresh()
    }

    public func approve(_ id: String) async {
        _ = await sendRPC(["type": "project.approve", "approval_id": id])
        await refresh()
    }

    public func deny(_ id: String) async {
        _ = await sendRPC(["type": "project.deny", "approval_id": id])
        await refresh()
    }

    public func pause() async {
        _ = await sendRPC(["type": "project.pause"])
        await refresh()
    }

    public func resume() async {
        _ = await sendRPC(["type": "project.resume"])
        await refresh()
    }

    public func cancel() async {
        _ = await sendRPC(["type": "project.cancel"])
        await refresh()
    }

    public func emergencyStop() async {
        _ = await sendRPC(["type": "skydive.stop", "reason": "Control Center Emergency Stop"])
        await refresh()
    }
}

/// Hosts `ControlCenterView` wired to a real authenticated `SkydiveGatewayClient` (M28).
public struct ControlCenterHostView: View {
    @StateObject private var client = SkydiveGatewayClient()

    public init() {}

    public var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                TextField("Gateway URL (http://127.0.0.1:PORT/rpc)", text: $client.endpointURL)
                    .textFieldStyle(.roundedBorder)
                SecureField("Bearer token", text: $client.authToken)
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 200)
                Button("Connect") {
                    Task { await client.refresh() }
                }
                Circle()
                    .fill(client.connected ? Color.green : Color.secondary)
                    .frame(width: 8, height: 8)
            }
            .padding([.horizontal, .top], 12)

            if let err = client.lastError {
                Text(err)
                    .font(.caption)
                    .foregroundStyle(.red)
                    .padding(.horizontal, 12)
            }

            ControlCenterView(
                snapshot: client.snapshot,
                onSubmitObjective: { goal, mode in Task { await client.submitObjective(goal, mode: mode) } },
                onApprove: { id in Task { await client.approve(id) } },
                onDeny: { id in Task { await client.deny(id) } },
                onPause: { Task { await client.pause() } },
                onResume: { Task { await client.resume() } },
                onCancel: { Task { await client.cancel() } },
                onEmergencyStop: { Task { await client.emergencyStop() } }
            )
        }
        .frame(minWidth: 680, minHeight: 580)
    }
}
