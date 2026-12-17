// OpenCode Pocket — серверный плагин OpenCode.
//
// При старте сервера OpenCode запускает (или переиспользует) сервер Pocket
// и туннель Cloudflare. Пароль и устройства хранятся в состоянии Pocket и не
// затрагиваются. Если пароль ещё не задан, автозапуск просто ничего не делает.
//
// Этот файл — шаблон: OpenCode Pocket.bat / TUI подставляет пути ниже при
// установке в ~/.config/opencode/plugins/opencode-pocket.js.

import { spawn } from "node:child_process"
import { Plugin } from "@opencode/plugin"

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
      env: { ...process.env, POCKET_AUTOSTART_SOURCE: "opencode-server-plugin" },
    })
    child.on("error", () => {})
    child.unref()
  } catch {
    // Плагин никогда не должен ломать запуск OpenCode.
  }
}

export default Plugin.define({
  id: "opencode-pocket",
  async setup() {
    launch()
    return () => {}
  },
})
