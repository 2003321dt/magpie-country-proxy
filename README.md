# Magpie 代理管理器

在 Windows 上为 Magpie 的供应商或单个账号分配代理。插件从本机 v2rayN、Clash 或 Mihomo 配置中读取节点，支持批量分配、出口检测和主备切换。换节点时，已有的独享入口会尽量保留原端口。

## 在 Windows 上加载

本版已在 Magpie 0.1.8045 和 64 位 Python 3.11.8 下验证。需要系统 `curl.exe`。独立代理模式还需要支持所选节点的 Xray 或 Mihomo，以及可用的物理 IPv4 网卡。

1. 将仓库放在可信目录。Magpie 可以直接加载包含 `package.json` 的仓库根目录。独立使用无需地区脚本。若未配置 `local/paths.json`，插件会沿用旧版布局，发现上级目录的 `ports.py` 时会执行它来维护地区入口。
2. 在仓库根目录打开 PowerShell，创建虚拟环境并安装 [Python 依赖](requirements.txt)。以下命令只为当前终端及其子进程指定 Python。

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   $env:MAGPIE_PROXY_PYTHON = (Resolve-Path .\.venv\Scripts\pythonw.exe).Path
   ```

3. 插件可从运行中的 v2rayN 查找内核。使用其他安装位置时，在启动 Magpie 前将 `MAGPIE_XRAY` 或 `MAGPIE_MIHOMO` 设为可信内核的可执行文件绝对路径。
4. 在同一终端运行 `magpie plugin add "$($PWD.Path)"` 添加本地插件。确认 Magpie 网关从设置好环境变量的环境启动。以后从桌面启动时，也要让启动器能找到同一个 Python 环境。插件以 Python 隔离模式运行，无法读取仅安装在用户站点的包。

## 直接从仓库运行

只在 Magpie 中注册一次仓库根目录。前端改动刷新页面即可查看，插件入口和 Python 改动需重载插件。切换分支或拉取代码也会影响运行中的插件。

可在仓库根目录创建仅本机使用的 `local/paths.json`。以下示例中的路径请换成可信的绝对路径。

```json
{
  "python": "D:/Python311/pythonw.exe",
  "v2rayN": "D:/Apps/v2rayN"
}
```

两个字段均可省略。环境变量 `MAGPIE_PROXY_PYTHON` 优先于文件中的 Python 路径。v2rayN 目录应包含 `guiConfigs/guiNDB.db` 和 `bin`，以便客户端退出后仍能读取节点和查找内核。

配置文件存在时，插件只在 `local/` 中查找地区脚本 `ports.py` 和状态 `running.json`。只使用可信脚本。若地区脚本从 `paths.json` 读取 v2rayN 目录，请保留 `v2rayN` 字段。

Git 会忽略整个 `local/` 目录。克隆仓库不会携带本机路径、地区脚本、运行数据或备份。迁移或清理仓库前，请单独备份该目录。

## 首页与连接

- 点击「全部账号」下的「单独设置」或「跟随供应商」筛选账号。再次点击当前一级标题或点击箭头可折叠子项，当前选中项始终可见。折叠偏好单独保存在 Magpie 配置目录的 `country-proxy/navigation.json`。
- 供应商默认收起，名称旁显示账号数和单独设置的数量。点击供应商行查看账号，也可全部展开。搜索会展开匹配结果，清空后恢复原来的展开状态。
- 内嵌页优先使用 Magpie 提供的图标，独立管理页使用本机图标。缺图时按供应商匹配 [Magpie 0.1.8045 的品牌图标](https://github.com/yetone/magpie/tree/v0.1.8045/internal/gui/assets/icons)，见[许可说明](ui/brands/LICENSE)。页面会在配置变化、手动刷新时以及可见且空闲时约每分钟更新图标。
- 桌面端打开时会等待管理服务生成 `page/manager-ready-端口号.svg`。只读目录无法生成标记时，可点击「直接尝试打开」。如果内嵌窗口仍无法显示，请使用下方本机管理页。
- 页面断线后最多自动重试三次。管理服务重启时，点击「重新连接」重新加载页面，未保存的选择会重置。

## 分配代理

1. 打开 Magpie 侧栏的「代理管理器」。网关运行时，也可访问 [本机管理页](http://127.0.0.1:17389/)。如果修改过插件的 `port` 选项，请使用实际端口。
2. 在「本地节点」查看来源。需要时到「高级设置 → 节点来源」添加本机目录、`guiNDB.db` 或包含 `proxies` 列表的 YAML。订阅由原客户端更新，更新后可点「重新扫描」。
3. 关闭同一供应商的原生编辑窗口，防止旧内容覆盖新绑定。展开供应商，点击账号旁的「配置」，选择「指定本地节点」，搜索节点并点击「检测首选」。确认出口后再点击「保存并同步」。无法唯一匹配的账号只读。
4. 可在「高级选项」选择内核或备用节点。请分别核实主备地区。切换只影响新连接，已经建立的连接可能继续使用原出口。

自动模式优先复用能确认归属的 Mihomo 单节点回环监听，其余情况使用独立内核。检测会通过所选代理访问 Cloudflare Trace 或 Google `generate_204`。配置备用节点后会定期探测主备连通性。显示「已连通，地区未知」时无法确认出口地区。

## 配置与停用

- 本机管理端口适用于可信的单用户环境，请勿转发到外网。插件通过 Magpie 的 `providers:list` 权限读取供应商图标。
- 确认保存后，插件会按需更新 Magpie 配置目录下的 `settings.json`、`providers.json` 和 `country-proxy/routes.json`。专属入口使用 `127.0.0.1` 的 12001 至 13000 端口。下次写入会替换 Windows DPAPI 加密的备份 `country-proxy/previous.dpapi`。
- 请勿提交或分享账号配置、节点数据库、订阅、日志或备份。停用插件前，先将使用专属入口的账号和供应商改回继承或其他可用代理，再移除未引用的入口。

## 本地验证

在仓库根目录运行以下命令。单元测试使用临时目录和模拟账号。JavaScript 语法检查需要 Node.js。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest -v test_manager
node --check index.mjs
node --check page/boot.js
node --check ui/app.js
```
