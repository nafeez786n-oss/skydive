import SwiftUI

/// Snapshot models for SKYDIVE's unified desktop Control Center (M15).
/// Kept standalone and value-typed so existing menu-bar popover flows remain untouched
/// until wired to the live Python project/orchestrator API on macOS.
public enum SkydiveExecutionMode: String, CaseIterable, Identifiable, Sendable {
    case guide = "Guide"
    case dryRun = "Dry Run"
    case supervised = "Supervised"
    case autonomousProject = "Autonomous Project"

    public var id: String { rawValue }
}

public struct ControlCenterTask: Identifiable, Sendable {
    public let id: String
    public let title: String
    public let milestone: String
    public let agent: String
    public let status: String
    public let requiresApproval: Bool

    public init(id: String, title: String, milestone: String, agent: String, status: String, requiresApproval: Bool = false) {
        self.id = id
        self.title = title
        self.milestone = milestone
        self.agent = agent
        self.status = status
        self.requiresApproval = requiresApproval
    }
}

public struct ControlCenterApproval: Identifiable, Sendable {
    public let id: String
    public let action: String
    public let category: String
    public let summary: String
    public let riskTier: String

    public init(id: String, action: String, category: String, summary: String, riskTier: String) {
        self.id = id
        self.action = action
        self.category = category
        self.summary = summary
        self.riskTier = riskTier
    }
}

public struct ControlCenterSnapshot: Sendable {
    public var projectTitle: String
    public var mode: SkydiveExecutionMode
    public var activeModel: String
    public var modelLocality: String
    public var availableRAMGB: Double
    public var thermalState: String
    public var latestCheckpoint: String?
    public var tasks: [ControlCenterTask]
    public var approvals: [ControlCenterApproval]
    public var deliverables: [String]
    public var recentLogs: [String]

    public init(
        projectTitle: String = "No active project",
        mode: SkydiveExecutionMode = .supervised,
        activeModel: String = "Unconfigured",
        modelLocality: String = "unknown",
        availableRAMGB: Double = 0,
        thermalState: String = "nominal",
        latestCheckpoint: String? = nil,
        tasks: [ControlCenterTask] = [],
        approvals: [ControlCenterApproval] = [],
        deliverables: [String] = [],
        recentLogs: [String] = []
    ) {
        self.projectTitle = projectTitle
        self.mode = mode
        self.activeModel = activeModel
        self.modelLocality = modelLocality
        self.availableRAMGB = availableRAMGB
        self.thermalState = thermalState
        self.latestCheckpoint = latestCheckpoint
        self.tasks = tasks
        self.approvals = approvals
        self.deliverables = deliverables
        self.recentLogs = recentLogs
    }
}

public struct ControlCenterView: View {
    @ViewState private var objectiveText = ""
    @ViewState private var selectedMode: SkydiveExecutionMode = .supervised
    public let snapshot: ControlCenterSnapshot
    public var onSubmitObjective: (String, SkydiveExecutionMode) -> Void = { _, _ in }
    public var onApprove: (String) -> Void = { _ in }
    public var onDeny: (String) -> Void = { _ in }
    public var onPause: () -> Void = {}
    public var onResume: () -> Void = {}
    public var onCancel: () -> Void = {}
    public var onEmergencyStop: () -> Void = {}

    public init(
        snapshot: ControlCenterSnapshot = ControlCenterSnapshot(),
        onSubmitObjective: @escaping (String, SkydiveExecutionMode) -> Void = { _, _ in },
        onApprove: @escaping (String) -> Void = { _ in },
        onDeny: @escaping (String) -> Void = { _ in },
        onPause: @escaping () -> Void = {},
        onResume: @escaping () -> Void = {},
        onCancel: @escaping () -> Void = {},
        onEmergencyStop: @escaping () -> Void = {}
    ) {
        self.snapshot = snapshot
        self.onSubmitObjective = onSubmitObjective
        self.onApprove = onApprove
        self.onDeny = onDeny
        self.onPause = onPause
        self.onResume = onResume
        self.onCancel = onCancel
        self.onEmergencyStop = onEmergencyStop
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                objectiveSection
                controlsBar
                statusStrip
                if !snapshot.approvals.isEmpty {
                    approvalsSection
                }
                tasksSection
                if !snapshot.deliverables.isEmpty {
                    deliverablesSection
                }
                if !snapshot.recentLogs.isEmpty {
                    logsSection
                }
            }
            .padding(16)
        }
        .frame(minWidth: 640, minHeight: 520)
    }

    private var objectiveSection: some View {
        GroupBox("Objective") {
            VStack(alignment: .leading, spacing: 8) {
                TextField("Describe the desired outcome…", text: $objectiveText, axis: .vertical)
                    .lineLimit(2...4)
                    .textFieldStyle(.roundedBorder)
                HStack {
                    Picker("Mode", selection: $selectedMode) {
                        ForEach(SkydiveExecutionMode.allCases) { mode in
                            Text(mode.rawValue).tag(mode)
                        }
                    }
                    .frame(maxWidth: 260)
                    Spacer()
                    Button("Plan Project") {
                        let trimmed = objectiveText.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !trimmed.isEmpty else { return }
                        onSubmitObjective(trimmed, selectedMode)
                    }
                    .buttonStyle(.borderedProminent)
                }
            }
            .padding(4)
        }
    }

    private var controlsBar: some View {
        HStack(spacing: 8) {
            Text(snapshot.projectTitle)
                .font(.headline)
            Spacer()
            Button("Pause", action: onPause)
            Button("Resume", action: onResume)
            Button("Cancel", action: onCancel)
            Button("Emergency Stop", role: .destructive, action: onEmergencyStop)
                .buttonStyle(.borderedProminent)
                .tint(.red)
        }
    }

    private var statusStrip: some View {
        HStack(spacing: 16) {
            Label("\(snapshot.activeModel) (\(snapshot.modelLocality))", systemImage: "cpu")
            Label(String(format: "%.1f GB free", snapshot.availableRAMGB), systemImage: "memorychip")
            Label("Thermal: \(snapshot.thermalState)", systemImage: "thermometer")
            if let cp = snapshot.latestCheckpoint {
                Label("Checkpoint: \(cp)", systemImage: "bookmark")
            }
        }
        .font(.caption)
        .foregroundStyle(.secondary)
    }

    private var approvalsSection: some View {
        GroupBox("Approval Requests (\(snapshot.approvals.count))") {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(snapshot.approvals) { item in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.summary).font(.subheadline.weight(.medium))
                            Text("\(item.category) · risk: \(item.riskTier) · \(item.action)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("Deny") { onDeny(item.id) }
                        Button("Approve") { onApprove(item.id) }
                            .buttonStyle(.borderedProminent)
                    }
                }
            }
            .padding(4)
        }
    }

    private var tasksSection: some View {
        GroupBox("Tasks & Milestones (\(snapshot.tasks.count))") {
            if snapshot.tasks.isEmpty {
                Text("No tasks planned yet.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(4)
            } else {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(snapshot.tasks) { task in
                        HStack {
                            Text(task.status.uppercased())
                                .font(.caption2.monospaced())
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(Color.secondary.opacity(0.15), in: RoundedRectangle(cornerRadius: 4))
                            VStack(alignment: .leading, spacing: 1) {
                                Text(task.title).font(.subheadline)
                                Text("\(task.milestone) · agent: \(task.agent)")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            if task.requiresApproval {
                                Image(systemName: "lock.shield")
                                    .foregroundStyle(.orange)
                            }
                        }
                    }
                }
                .padding(4)
            }
        }
    }

    private var deliverablesSection: some View {
        GroupBox("Deliverables") {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(snapshot.deliverables, id: \.self) { ref in
                    Text(ref).font(.caption.monospaced())
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(4)
        }
    }

    private var logsSection: some View {
        GroupBox("Recent Activity & Audit") {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(Array(snapshot.recentLogs.enumerated()), id: \.offset) { _, line in
                    Text(line).font(.caption2.monospaced()).foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(4)
        }
    }
}
