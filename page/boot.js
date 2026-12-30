const message = document.querySelector('p')
const retry = document.getElementById('retry')
const direct = document.getElementById('direct')
const pause = ms => new Promise(resolve => setTimeout(resolve, ms))

// 桌面端的引导页限制了网络请求，只检查本插件目录的就绪标记。
function ready(port) {
  return new Promise(resolve => {
    const img = new Image()
    img.onload = () => resolve(true)
    img.onerror = () => resolve(false)
    img.src = 'manager-ready-' + port + '.svg?t=' + Date.now()
  })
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
    let service = bridge.service
    if (!service) {
      const options = await Promise.race([bridge.options.get(), timeout()])
      const port = Number(options?.port ?? 17389)
      if (!Number.isInteger(port) || port <= 1024 || port > 65535) throw new Error('请检查插件的管理端口设置。')
      service = 'http://127.0.0.1:' + port + '/'
      let found = false
      for (const delay of [0, 250, 500, 1000, 2000, 3000, 4000, 5000]) {
        await pause(delay)
        if (await Promise.race([ready(port), pause(1200)])) {
          found = true
          break
        }
        message.textContent = '正在等待本机管理服务启动…'
      }
      if (!found) {
        message.textContent = '管理服务尚未就绪。请检查 Python 环境、requirements.txt 中的依赖和管理端口。若安装目录只读，可直接尝试打开。'
        direct.onclick = () => navigate(service, bridge)
        retry.hidden = direct.hidden = false
        return
      }
    }
    navigate(service, bridge)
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
