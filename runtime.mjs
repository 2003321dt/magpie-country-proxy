import { createHash } from "node:crypto"
import { createReadStream } from "node:fs"
import { lstat, mkdir, mkdtemp, readdir, rename, rm } from "node:fs/promises"
import { basename, dirname, join, resolve } from "node:path"

// 更新时一起核对 Release 附件、解压后的文件清单和 package.json 的内核版本。
const archiveHash = "4f89fb137df20c9e4df23ac8f01f8a44c2f20a4a8b318fd2077c73bf139a4d9c"
const runtimeHash = "890e2dda9f3f99da2717fcbab2166fd12fa495196ad2ae387b18741832ba3d44"

export function centerInstall(folder, manifest) {
  const root = resolve(folder)
  return !manifest.portable && basename(dirname(root)) === "node_modules" && basename(root) === manifest.name
}

async function sha256(file) {
  const hash = createHash("sha256")
  for await (const chunk of createReadStream(file)) hash.update(chunk)
  return hash.digest("hex")
}

export async function checkRuntime(root) {
  if (!(await lstat(root)).isDirectory()) throw new Error("运行目录无效")
  const files = []
  async function list(folder) {
    for (const item of await readdir(join(root, folder), { withFileTypes: true })) {
      const name = folder + item.name
      if (item.isDirectory()) await list(name + "/")
      else if (item.isFile()) files.push(name)
      else throw new Error("运行目录中存在链接或特殊文件")
    }
  }
  await list("")
  const hash = createHash("sha256")
  for (const name of files.sort()) hash.update(name + "\0" + await sha256(join(root, name)) + "\n")
  if (hash.digest("hex") !== runtimeHash) throw new Error("运行环境校验失败")
}

async function run(program, args) {
  const exe = join(process.env.SystemRoot, "System32", program)
  const proc = Bun.spawn([exe, ...args], {
    stdin: "ignore", stdout: "ignore", stderr: "ignore", windowsHide: true,
  })
  if (await proc.exited !== 0) throw new Error(program + " 执行失败")
}

export async function prepareRuntime(directory, repository) {
  if (process.platform !== "win32" || process.arch !== "x64") throw new Error("仅支持 Windows x64")
  if (!/^https:\/\/github\.com\/[a-zA-Z0-9_-]+\/magpie-country-proxy$/.test(repository)) {
    throw new Error("发行地址无效")
  }
  const parent = join(directory, "country-proxy")
  const root = join(parent, "runtime-" + runtimeHash.slice(0, 12))
  try {
    await checkRuntime(root)
    return root
  } catch (error) {
    if (error.code !== "ENOENT") throw error
  }
  await mkdir(parent, { recursive: true })
  const work = await mkdtemp(join(parent, "setup-"))
  try {
    const zip = join(work, "release.zip")
    const url = repository + "/releases/download/v2.5.0/magpie-country-proxy-v2.5.0-windows-x64.zip"
    await run("curl.exe", ["-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
      "--connect-timeout", "20", "--max-time", "300", "--max-filesize", "54123726", "-o", zip, url])
    if (await sha256(zip) !== archiveHash) throw new Error("发行包校验失败")
    await run("tar.exe", ["-xf", zip, "-C", work, "magpie-country-proxy/runtime"])
    const extracted = join(work, "magpie-country-proxy", "runtime")
    await checkRuntime(extracted)
    await rename(extracted, root)
    return root
  } finally {
    await rm(work, { recursive: true, force: true, maxRetries: 3 })
  }
}
