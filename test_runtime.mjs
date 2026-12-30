import assert from "node:assert/strict"
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises"
import { join } from "node:path"
import test from "node:test"
import { centerInstall, checkRuntime } from "./runtime.mjs"

const manifest = JSON.parse(await readFile(new URL("./package.json", import.meta.url), "utf8"))

test("插件中心安装自动准备运行环境，本地仓库和免安装包沿用原环境", () => {
  const installed = join("plugins", "node_modules", "magpie-country-proxy")
  assert.equal(centerInstall(installed, manifest), true)
  assert.equal(centerInstall(join("projects", "magpie-country-proxy"), manifest), false)
  assert.equal(centerInstall(installed, { ...manifest, portable: true }), false)
})

test("插件中心展示的图标与页面图标一致", async () => {
  assert.ok(manifest.keywords.includes("magpie-page"))
  const icon = await readFile(new URL("./page/icon.svg", import.meta.url))
  assert.equal(manifest.magpie.icon, "data:image/svg+xml;base64," + icon.toString("base64"))
})

test("拒绝只有同名解释器的残缺缓存", async () => {
  const folder = await mkdtemp("tmp-runtime-")
  try {
    await writeFile(join(folder, "pythonw.exe"), "invalid")
    await assert.rejects(checkRuntime(folder), /运行环境校验失败/)
  } finally {
    await rm(folder, { recursive: true })
  }
})
