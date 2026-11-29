import SwiftUI
import SiaCore

/// What the company is, written once: website, product docs, registration number, customers. Sia
/// reads it in every chat, draft and task, so nobody has to say it again. It stays on this Mac.
struct CompanyPage: View {
    @ObservedObject var settings: SettingsModel
    @State private var fields: [CompanyField] = []
    @State private var enabled = true
    @State private var loaded = false
    @State private var saved = ""
    @State private var message: String?

    /// The one-line details are short; these hold paragraphs.
    private static let long: Set<String> = ["description", "customers", "audience", "notes"]

    var body: some View {
        Page(title: "Company", subtitle: "Tell Sia about your company once. It uses this in chats, drafts and tasks.") {
            Button("Save") { save() }
                .keyboardShortcut("s", modifiers: .command)
                .disabled(!loaded || !enabled || !changed)
        } content: {
            if !loaded {
                ProgressView().frame(maxWidth: .infinity, minHeight: 200)
            } else if !enabled {
                Text("Memory is turned off, so nothing can be kept.").foregroundStyle(.secondary)
            } else {
                Card(title: "Basics") { group(["name", "website", "registration", "address"]) }
                Card(title: "What you do", note: "Sia reads this before it writes anything for you.") {
                    group(["description", "audience", "customers"])
                }
                Card(title: "Links", note: "Where Sia can point people, and what it can read about you.") {
                    group(["product_docs", "youtube", "linkedin", "twitter"])
                }
                Card(title: "More") { group(["notes"]) }
            }
            if let message { Text(message).font(.caption).foregroundStyle(.secondary) }
        }
        .onAppear(perform: load)
    }

    private var changed: Bool { snapshot != saved }

    private var snapshot: String {
        fields.map { "\($0.key)=\($0.value)" }.joined(separator: "\n")
    }

    @ViewBuilder private func group(_ keys: [String]) -> some View {
        let shown = fields.indices.filter { keys.contains(fields[$0].key) }
        ForEach(Array(shown.enumerated()), id: \.element) { position, index in
            VStack(alignment: .leading, spacing: 6) {
                Text(fields[index].label).font(.caption).foregroundStyle(.secondary)
                if Self.long.contains(fields[index].key) {
                    TextEditor(text: $fields[index].value)
                        .font(.body)
                        .scrollContentBackground(.hidden)
                        .frame(minHeight: 70)
                        .padding(.leading, -5)
                } else {
                    TextField("", text: $fields[index].value).textFieldStyle(.plain)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
            if position < shown.count - 1 { Divider().padding(.leading, 16) }
        }
    }

    private func load() {
        Task {
            do {
                let profile = try await settings.client.company()
                fields = profile.fields
                enabled = profile.enabled
                saved = snapshot
                loaded = true
                message = nil
            } catch {
                loaded = true
                message = "Could not load the company details: \(SettingsModel.describe(error))"
            }
        }
    }

    private func save() {
        let values = Dictionary(uniqueKeysWithValues: fields.map { ($0.key, $0.value) })
        Task {
            do {
                let profile = try await settings.client.saveCompany(values)
                fields = profile.fields
                saved = snapshot
                message = "Saved. Sia knows this from the next message on."
            } catch {
                message = "Could not save: \(SettingsModel.describe(error))"
            }
        }
    }
}
