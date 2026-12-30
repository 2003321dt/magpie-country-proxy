const message = document.querySelector('p')
const retry = document.getElementById('retry')
const direct = document.getElementById('direct')
const pause = ms => new Promise(resolve => setTimeout(resolve, ms))

// 桌面端的引导页限制了网络请求，只检查本插件目录的就绪标记。
function marker(port, state) {
  const loaded = new Promise(resolve => {
    const img = new Image()
    img.onload = () => resolve(true)
    img.onerror = () => resolve(false)
    img.src = 'manager-' + state + '-' + port + '.svg?t=' + Date.now()
  })
  return Promise.race([loaded, pause(1200).then(() => false)])
}

async function connect() {
  retry.hidden = direct.hidden = true
  message.textContent = '正在连接本机管理服务…'
  try {
    const bridge = window.magpie
    const timeout = () => pause(5000).then(() => { throw new Error('Magpie 响应超时，请重试。') })
    if (!bridge) {
      retry.onclick = () => location.reload()
      throw new Error('无法加载 Magpie 页面桥，请重新连接。')
    }
    await Promise.race([bridge.ready, timeout()])
    const options = await Promise.race([bridge.options.get(), timeout()])
    const port = Number(options?.port ?? 17389)
    if (!Number.isInteger(port) || port <= 1024 || port > 65535) throw new Error('请检查插件的管理端口设置。')
    const service = bridge.service || 'http://127.0.0.1:' + port + '/'
    const start = Date.now()
    let lastSetup = start
    while (Date.now() - start < 330_000) {
      if (await marker(port, 'ready')) return navigate(service, bridge)
      if (await marker(port, 'failed')) {
        message.textContent = '运行环境准备失败。请确认使用 Windows x64，检查 GitHub 下载连接和缓存完整性，重启 Magpie 网关后再试。也可下载完整免安装版。'
        retry.hidden = false
        return
      }
      if (await marker(port, 'setup')) {
        lastSetup = Date.now()
        message.textContent = '正在准备并校验运行环境。首次启动需从 GitHub 下载约 54 MB，请稍候…'
      } else {
        if (Date.now() - lastSetup > 15_000) break
        message.textContent = '正在等待本机管理服务启动…'
      }
      await pause(Date.now() - start < 2000 ? 350 : 2000)
    }
    message.textContent = '管理服务尚未就绪。请检查下载进度和管理端口。免安装版请确认已完整解压，源码版请检查 Python 和依赖。若目录只读，可直接尝试打开。'
    direct.onclick = () => navigate(service, bridge)
    retry.hidden = direct.hidden = false
  } catch (err) {
    message.textContent = (err.message || '无法获取 Magpie 的插件设置。') +
      ' 若刚更换了插件目录，请重新加载整个 Magpie 窗口，再从侧栏打开代理管理器。'
    retry.hidden = false
  }
}

function navigate(service, bridge) {
  const target = new URL(service, location.href)
  if (!target.pathname.endsWith('/')) target.pathname += '/'
  if (bridge.theme?.dark) target.searchParams.set('dark', '1')
  location.replace(target.href)
}

retry.onclick = connect
connect()
