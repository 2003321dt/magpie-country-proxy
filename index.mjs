import { copyFile, readFile, unlink } from "node:fs/promises"
import { existsSync } from "node:fs"
import { isAbsolute, join } from "node:path"
import { fileURLToPath } from "node:url"
import { centerInstall, prepareRuntime } from "./runtime.mjs"

const pageFolder = fileURLToPath(new URL("./", import.meta.url))
const local = join(pageFolder, "local")
const pathsFile = join(local, "paths.json")
const interval = 15_000

async function readJSON(path) {
  try {
    return JSON.parse(await readFile(path, "utf8"))
  } catch (error) {
    if (error.code === "ENOENT") return {}
    throw error
  }
}

function alive(pid) {
  if (!Number.isSafeInteger(pid) || pid <= 0) return false
  try {
    return process.kill(pid, 0)
  } catch (error) {
    if (error.code === "ESRCH") return false
    throw error
  }
}

export default async function countryProxy({ client, directory }, options = {}) {
  // 发行包即使解压不完整也不回退到系统 Python 或上级目录的脚本。
  const manifest = await readJSON(join(pageFolder, "package.json"))
  const center = centerInstall(pageFolder, manifest)
  const portable = center || manifest.portable === true
  const standalone = portable || existsSync(pathsFile)
  const folder = standalone ? local : fileURLToPath(new URL("../", import.meta.url))
  const legacy = !center && existsSync(join(folder, "ports.py"))
  const paths = standalone && !center ? await readJSON(pathsFile) : {}
  for (const key of portable ? ["v2rayN"] : ["python", "v2rayN"]) {
    if (paths[key] !== undefined && (typeof paths[key] !== "string" || !isAbsolute(paths[key]))) {
      throw new Error("local/paths.json 中的 " + key + " 必须是绝对路径")
    }
  }
  const bundledPython = join(folder, "../../python/pythonw.exe")
  const venv = join(pageFolder, ".venv", "Scripts", "pythonw.exe")
  let python = portable ? join(pageFolder, "runtime", "pythonw.exe") :
    process.env.MAGPIE_PROXY_PYTHON || paths.python || (existsSync(venv) && venv) ||
    (!standalone && existsSync(bundledPython) ? bundledPython : Bun.which("pythonw.exe"))
  const managerEnv = { ...process.env, MAGPIE_PROXY_REGIONAL_DIR: folder }
  managerEnv.MAGPIE_PROXY_CENTER = center ? "1" : "0"
  if (paths.v2rayN) managerEnv.MAGPIE_V2RAYN_DIR = paths.v2rayN
  const port = Number(options?.port ?? 17389)
  const marker = state => join(pageFolder, "page", "manager-" + state + "-" + port + ".svg")
  const clear = state => unlink(marker(state)).catch(() => {})
  const mark = state => copyFile(join(pageFolder, "page", "icon.svg"), marker(state)).catch(() => {})
  let service
  let retries = []
  let checked = false
  let warned = false
  let verifiedAt = 0
  let unavailableSince = 0

  async function warn(message) {
    if (warned) return
    warned = true
    await client.tui.showToast({ body: { title: "代理管理器", message, variant: "warning" } })
  }

  async function tick() {
    let delay = interval
    try {
      // CLI 也可能临时加载插件。只让当前网关的插件宿主维护代理。
      const gateway = await readJSON(join(directory, "gateway.json"))
      if (gateway.pid !== process.ppid) {
        if (!checked) delay = 2000
        return
      }
      if (center && (!service || service.exitCode !== null)) {
        await clear("ready")
        await clear("failed")
        await mark("setup")
        try {
          python = join(await prepareRuntime(directory, manifest.repository), "pythonw.exe")
        } catch {
          await mark("failed")
          // 故障后等用户重启网关，避免每次轮询都重新下载。
          delay = 0
          await warn("运行环境准备失败。请检查 Windows x64、GitHub 连接和缓存完整性，重启网关后再试。")
          return
        } finally {
          await clear("setup")
        }
      }
      if (!python || !isAbsolute(python) || !existsSync(python)) {
        await warn(portable ? "缺少内置 Python，请重新完整解压 Windows x64 免安装包。" :
          "找不到 Python，请检查仓库的 .venv 或 local/paths.json 中的 Python 路径。")
        return
      }
      if (!service || service.exitCode !== null) {
        retries = retries.filter(t => Date.now() - t < 300_000)
        if (retries.length < 3 && Number.isInteger(port) && port > 1024 && port < 65536) {
          retries.push(Date.now())
          if (service?.exitCode === 78) {
            await warn(portable ? "内置依赖加载失败，请检查系统架构并重新完整解压免安装包。" :
              "Python 无法加载依赖，请在插件使用的环境中按 requirements.txt 安装 psutil、PyYAML 和 pywin32。")
          }
          // 进程异常退出可能留下就绪标记。重启时由新的管理服务重新发布。
          await clear("ready")
          service = Bun.spawn([python, "-I", "-B", "-X", "utf8", join(pageFolder, "manager.py"),
            directory, String(gateway.pid), String(process.pid), String(port)], {
            cwd: pageFolder, env: managerEnv, stdin: "ignore", stdout: "ignore", stderr: "ignore", windowsHide: true,
          })
          delay = 3000
        } else {
          await warn("管理服务未启动，请检查 Python 依赖和本机端口。")
        }
      }
      if (!legacy) return
      const state = await readJSON(join(folder, "running.json"))
      if (checked && state.stopped_at) {
        warned = false
        unavailableSince = 0
        return
      }
      if (checked && state.blocked?.length) {
        await warn("已达到恢复上限，请查看 recovery.log，排除故障后双击「启动代理.cmd」。")
        return
      }
      // 正常轮询只读状态、检查 PID。首次加载和监控丢失时由 Python 核实身份并加锁。
      // 每 5 分钟复核一次进程创建时间，避免 Windows 复用旧 PID 后漏检。
      if (!checked || !alive(state.watch?.pid) || Date.now() - verifiedAt >= 300_000) {
        const child = Bun.spawn([python, "-I", "-B", "-X", "utf8", join(folder, "ports.py"),
          "maintain", String(gateway.pid)], {
          cwd: folder, stdin: "ignore", stdout: "ignore", stderr: "ignore", windowsHide: true,
        })
        if (await child.exited !== 0) throw new Error("maintain")
        verifiedAt = Date.now()
        checked = true
        delay = 3000
      }
      if (alive(state.pid) && alive(state.watch?.pid)) {
        warned = false
        unavailableSince = 0
      } else {
        unavailableSince ||= Date.now()
        if (Date.now() - unavailableSince > 45_000) {
          await warn("代理尚未就绪，请检查物理网络和 recovery.log。")
        }
      }
    } catch {
      await warn("无法检查本地代理，请检查插件目录、Python 和 recovery.log。")
    } finally {
      if (delay) setTimeout(tick, delay).unref()
    }
  }

  void tick()
  return {}
}
