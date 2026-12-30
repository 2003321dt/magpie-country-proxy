(async () => {
  const bridge = window.magpie
  const timeout = ms => new Promise(resolve => setTimeout(resolve, ms))
  await Promise.race([bridge?.ready, timeout(1800)])
  const options = await Promise.race([bridge?.options?.get?.(), timeout(900)]).catch(() => null)
  const port = Number(options?.port) || 17389
  // Web 由 Magpie 代理页面服务。桌面端由 WebView 直接打开本机端口。
  const service = bridge?.service || "http://127.0.0.1:" + port + "/"
  const target = new URL(service, location.href)
  if (!target.pathname.endsWith("/")) target.pathname += "/"
  if (bridge?.dark) target.searchParams.set("dark", "1")
  location.replace(target.href)
})().catch(() => {
  document.querySelector("p").textContent = "无法连接代理管理器。请检查本机服务，再重新打开插件。"
})
