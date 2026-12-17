// OpenCode Pocket — TUI-плагин OpenCode.
//
// Срабатывает при каждом открытии OpenCode TUI: поднимает сервер Pocket и
// туннель, если они ещё не запущены. Работает в паре с server.js того же
// плагина; оба запускают один и тот же идемпотентный `_autostart`.
//
// Этот файл — шаблон: OpenCode Pocket.bat / TUI подставляет пути ниже при
// установке в ~/.config/opencode/plugins/opencode-pocket-tui/tui.js.

import { spawn } from "node:child_process"
import { Plugin } from "@opencode/plugin/tui"

const POCKET_DIR = __POCKET_DIR__
const POCKET_PYTHON = __POCKET_PYTHON__
const POCKET_PLUGIN_VERSION = __POCKET_VERSION__

const launch = () => {
  try {
    const child = spawn(POCKET_PYTHON, ["-m", "pocket", "_autostart"], {
      cwd: POCKET_DIR,
      detached: true,
      stdio: "ignore",
      windowsHide: true,
      env: { ...process.env, POCKET_AUTOSTART_SOURCE: "opencode-tui-plugin" },
    })
    child.on("error", () => {})
    child.unref()
  } catch {
    // Плагин никогда не должен ломать запуск OpenCode.
  }
}

export default Plugin.define({
  id: "opencode-pocket.tui",
  setup() {
    launch()
    return () => {}
  },
})
