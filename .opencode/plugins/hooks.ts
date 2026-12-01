import { spawn } from "node:child_process"
import { resolve } from "node:path"

import { Plugin } from "@opencode/plugin"

const FORMATTABLE_TOOLS = new Set(["write", "edit"])
const SHELL_TOOLS = new Set(["bash", "shell"])
const PROTECTED_PATHS = ["spendly.db", ".env", "migrations/"]
const DESTRUCTIVE_COMMAND = /\b(rm|unlink|truncate|del|erase|rmdir|remove-item)\b/i

function filePathFrom(input: unknown): string | undefined {
  const candidate = input as { path?: unknown; filePath?: unknown; file_path?: unknown }
  if (typeof candidate.path === "string") return candidate.path
  if (typeof candidate.filePath === "string") return candidate.filePath
  if (typeof candidate.file_path === "string") return candidate.file_path
  return undefined
}

function runBlack(file: string, cwd: string): Promise<void> {
  return new Promise((done, fail) => {
    const child = spawn("python", ["-m", "black", "--quiet", file], { cwd })
    let stderr = ""

    child.stderr.on("data", (chunk) => {
      stderr += String(chunk)
    })
    child.on("error", fail)
    child.on("close", (code) => {
      if (code === 0) {
        done()
        return
      }
      fail(new Error(stderr.trim() || `black exited with code ${code}`))
    })
  })
}

export default Plugin.define({
  id: "expense-tracker.hooks",

  async setup(ctx) {
    const directory = ctx.location.directory

    await ctx.tool.hook("execute.after", async (event) => {
      if (event.status !== "completed") return
      if (!FORMATTABLE_TOOLS.has(event.tool)) return

      const file = filePathFrom(event.input)
      if (!file || !file.endsWith(".py")) return

      try {
        console.log(`[HOOK] Formatting Python file: ${file}`)
        await runBlack(resolve(directory, file), directory)
        console.log("[HOOK] Black formatting completed!")
      } catch (error) {
        console.error("[HOOK] Black formatting failed:", error)
      }
    })

    await ctx.tool.hook("execute.before", (event) => {
      if (!SHELL_TOOLS.has(event.tool)) return

      const command = (event.input as { command?: unknown }).command
      if (typeof command !== "string") return
      if (!DESTRUCTIVE_COMMAND.test(command)) return

      const lowered = command.toLowerCase()
      for (const protectedPath of PROTECTED_PATHS) {
        if (lowered.includes(protectedPath.toLowerCase())) {
          const message = `BLOCKED: Destructive operation on protected path: ${protectedPath}`
          console.error(`[HOOK] ${message}`)
          throw new Error(message)
        }
      }
    })
  },
})
