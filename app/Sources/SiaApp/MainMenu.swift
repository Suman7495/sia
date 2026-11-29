import AppKit

/// The menu a Mac app is expected to have. Sia lives in the menu bar and had none, so Command+V, C, X, A
/// and Z did nothing in the dashboard's text boxes (a task's prompt, the Company page, the chat): AppKit
/// sends those keys through the main menu's Edit items. The small bar handles them itself (`BarPanel`).
@MainActor
enum MainMenu {
    static func install() {
        let main = NSMenu()

        let app = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Hide Sia", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Sia", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        app.submenu = appMenu
        main.addItem(app)

        let edit = NSMenuItem()
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        edit.submenu = editMenu
        main.addItem(edit)

        NSApp.mainMenu = main
    }
}
