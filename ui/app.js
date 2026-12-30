'use strict'
const $ = id => document.getElementById(id)
const auth = document.querySelector('meta[name=manager]').content
const selected = new Set(), expanded = new Set(), tests = new Map()
let data, tab = 'accounts', busy = false, testing = false, cancelTests = false
let draft, changed = false, primary = '', section = 'ports'
const accountView = () => ['accounts','own','inherit'].includes(tab)
const icons = new Map()
const folded = {accounts:false, status:true}
let lastIcons = 0, iconRequest = 0, retryTimer, retryCount = 0, needsReload = false
// 搜索和单独设置筛选临时展开，离开后恢复全部账号原有的展开状态。
const collapsedResults = new Set()
const filtering = () => tab==='own' || !!$('search').value.trim()
$('brand').hidden = parent!==window
const proxies = new Map(), nodes = new Map(), clients = new Map()
const safe = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c])
const matches = (...values) => values.join(' ').toLowerCase().includes($('search').value.toLowerCase().trim())
const option = (value, label) => '<option value="'+safe(value)+'">'+safe(label)+'</option>'
// 图标随页面提供，切换供应商时无需向外部站点请求资源。
const paths = {
  refresh:'M20 11a8 8 0 0 0-14-4l-2 3m0-6v6h6M4 13a8 8 0 0 0 14 4l2-3m0 6v-6h-6',
  layers:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
  users:'M15 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2m10-13a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0m4-3a3.5 3.5 0 0 1 0 6.5M18 15a5 5 0 0 1 4 5v1',
  globe:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M3 12h18M12 3c5 5 5 13 0 18-5-5-5-13 0-18Z',
  route:'M8 6a3 3 0 1 1-6 0 3 3 0 0 1 6 0m14 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0M8 6h8a3 3 0 0 1 0 6H8a3 3 0 0 0 0 6h8',
  port:'M4 3h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Zm0 11h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1ZM7 6.5h.01M7 17.5h.01',
  settings:'m10.3 2-.5 2.2-2.1 1.2-2.2-.6-2.1 3.6L5 10v3.8l-1.6 1.8L5.5 19l2.2-.6 2.1 1.2.5 2.4h3.4l.5-2.4 2.1-1.2 2.2.6 2.1-3.4-1.6-1.8V10l1.6-1.6-2.1-3.6-2.2.6-2.1-1.2-.5-2.2ZM15.3 12a3.3 3.3 0 1 1-6.6 0 3.3 3.3 0 0 1 6.6 0',
  sliders:'M3 7h3m6 0h9m-3 10h3M3 17h9M12 7a3 3 0 1 1-6 0 3 3 0 1 1 6 0m6 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  expand:'m7 9 5-5 5 5M7 15l5 5 5-5',
  collapse:'m7 4 5 5 5-5M7 20l5-5 5 5',
  search:'M17.5 10.5a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5L21 21',
  close:'m6 6 12 12M18 6 6 18',
  info:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 16v-4h-1m1-4h.01',
  pulse:'M2 12h5l3-9 4 18 3-9h5',
  arrow:'m9 6 6 6-6 6',
  edit:'m4 16 12-12a2 2 0 0 1 3 0l1 1a2 2 0 0 1 0 3L8 20l-5 1 1-5Zm10-10 4 4',
  trash:'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
  folder:'M3 19V5a1 1 0 0 1 1-1h6l2 3h8a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1Z',
  history:'M3 12a9 9 0 1 0 2-6L3 8m0-5v5h5m4-1v5l3 2',
  check:'m4 12 5 5L20 6',
  stop:'M6 6h12v12H6z',
  lock:'M5 11h14v10H5zM8 11V7a4 4 0 1 1 8 0v4'
}
function icon(key) {
  return '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[key]+'"/></svg>'
}
if (new URLSearchParams(location.search).get('dark')==='1') document.documentElement.dataset.theme='dark'
for (const el of document.querySelectorAll('[data-icon]')) el.insertAdjacentHTML('afterbegin',icon(el.dataset.icon))

function nativeIcons() {
  if (parent===window) return Promise.resolve([])
  // 服务页跳转后桥对象已卸载，通过原来的父窗口读取已声明的权限。
  return new Promise(resolve=>{
    const id = crypto.getRandomValues(new Uint32Array(1))[0] || 1
    const timer = setTimeout(()=>finish([]),3500)
    function finish(list) {
      clearTimeout(timer)
      removeEventListener('message',receive)
      resolve(list)
    }
    function receive(e) {
      const m=e.data
      if (e.source===parent && m?.magpie===1 && m.id===id)
        finish(Array.isArray(m.result)?m.result:[])
    }
    addEventListener('message',receive)
    parent.postMessage({magpie:1,id,method:'read',params:{name:'providers:list',params:{}}},'*')
  })
}

async function loadIcons() {
  const request=++iconRequest
  lastIcons=Date.now()
  const [native,local]=await Promise.all([nativeIcons(),api('icons').catch(()=>null)])
  if (request!==iconRequest || (!native.length && !local)) return
  const byId=new Map(native.filter(p=>p?.id).map(p=>[p.id,p.icon]))
  for (const g of data.groups) {
    const cached=local?.[g.provider]
    const pics=[byId.get(g.provider),cached,cached?.fallback].filter(pic=>
      typeof pic?.src==='string' && pic.src.length<=360000 &&
      /^data:image\/(?:png|svg\+xml|webp|jpe?g|x-icon|vnd\.microsoft\.icon)(?:;[^,]*)?,/i.test(pic.src))
    icons.set(g.provider,pics.filter((pic,i)=>pics.findIndex(other=>other.src===pic.src)===i))
  }
  // 只替换图标，保持账号行焦点、复选框和滚动位置。
  for (const el of $('list').querySelectorAll('[data-provider]')) paintIcon(el)
}
function paintIcon(el, index=0) {
  const pic=icons.get(el.dataset.provider)?.[index]
  if (!pic) {
    el.innerHTML=icon('layers')
    return
  }
  if (el.firstElementChild?.getAttribute('src')===pic.src) {
    el.firstElementChild.classList.toggle('mono',!!pic.mono)
    return
  }
  const img=new Image()
  img.alt=''
  img.className=pic.mono?'mono':''
  img.onerror=()=>{ if (img.parentNode===el) paintIcon(el,index+1) }
  img.src=pic.src
  el.replaceChildren(img)
}

const button = (type,id,label,glyph,disabled=false) =>
  '<button data-'+type+'="'+safe(id)+'" '+(disabled?'disabled':'')+'>'+icon(glyph)+safe(label)+'</button>'
const badge = (label, warn=false) => '<span class="badge'+(warn?' alert':'')+'">'+safe(label)+'</span>'
function notice(message='', warn=false) {
  $('notice').className = warn ? 'alert' : ''
  $('notice').textContent = message
}
async function api(method, body={}) {
  const response = await fetch(method, {method:'POST', cache:'no-store', credentials:'omit',
    headers:{'Content-Type':'application/json','X-Manager':auth}, body:JSON.stringify(body),
    signal:AbortSignal.timeout(method==='icons'?5000:method==='state'?22000:65000)})
  if (response.status===403) throw new Error('管理服务已重启或拒绝访问，请重新连接', {cause:403})
  if (!response.headers.get('Content-Type')?.includes('application/json')) throw new Error('本机管理服务未返回数据，请检查插件端口')
  const result = await response.json()
  if (!response.ok) throw new Error(result.error || '服务已重启，请刷新整个页面')
  return result
}
function sourceOptions() {
  return option('', '全部来源') + [...clients].map(([id,v]) => option(id, v.name+' · '+v.count+' 条')).join('')
}
function update(next, force=false) {
  const same = data && JSON.stringify(next)===JSON.stringify(data)
  if (same && !force) return
  data = next
  nodes.clear(); proxies.clear(); clients.clear()
  for (const p of data.proxies) proxies.set(p.id, p)
  for (const n of data.nodes) {
    nodes.set(n.id,n)
    if (!clients.has(n.source)) clients.set(n.source,{name:n.client,count:0})
    clients.get(n.source).count++
  }
  const src = $('source').value
  $('source').innerHTML = sourceOptions()
  $('source').value = clients.has(src) ? src : ''
  const rows = data.groups.flatMap(g => g.rows)
  for (const k of selected) if (!rows.some(r => r.id===k && r.editable)) selected.delete(k)
  $('online').className = data.paused ? 'paused' : 'live'
  $('online').textContent = data.paused ? '已暂停代理' : '已连接'
  $('online').title = data.paused ? '已手动暂停代理' : 'Magpie 已连接，自动同步中'
  $('version').hidden = !data.pluginVersion
  $('version').textContent = 'v'+data.pluginVersion
  const own = rows.filter(r=>r.proxy).length
  $('total').textContent=rows.length
  $('ownCount').textContent=own
  $('inheritCount').textContent=rows.length-own
  $('nodeCount').textContent=nodes.size
  if (tab!=='status' || force || !document.activeElement?.matches('#path')) render()
}
async function refresh(force=false, scan=false) {
  if (busy || $('edit').open || testing) return
  busy = true
  const trigger = $(scan?'scan':'refresh')
  if (force) trigger.setAttribute('aria-busy','true')
  try {
    const next = await api(scan?'rescan':'state')
    const external = data && next.version!==data.version
    if (external) for (const key of proxies.keys()) tests.delete(key)
    if (scan) tests.clear()
    clearTimeout(retryTimer)
    retryCount=0
    needsReload=false
    $('problem').hidden=true
    $('list').hidden=false
    if (!data && next.folded) Object.assign(folded,next.folded)
    if (force || external || changed || !data || Date.now()-lastIcons>=60000) loadIcons()
    update(next,force || changed)
    if (force || external || changed) notice(external?'已同步 Magpie 的最新设置':scan?'已重新读取本地配置':'')
    changed = false
  } catch(e) {
    if (scan) return notice(e.message,true)
    changed = true
    $('online').textContent = '等待重新连接'
    $('online').className = ''
    needsReload=e.cause===403
    $('problem').hidden=false
    $('list').hidden=$('tools').hidden=true
    $('reason').textContent=['TypeError','TimeoutError'].includes(e.name)?'本机管理服务未响应，请检查插件是否正在运行。':e.message
    clearTimeout(retryTimer)
    if (!needsReload && ++retryCount<=3) retryTimer=setTimeout(()=>refresh(),retryCount*1000)
  } finally { busy = false; trigger.removeAttribute('aria-busy') }
}
function routeLabel(row) {
  const p=proxies.get(row.proxy)
  const active = p?.status?.includes(' · 备用') ? p?.route?.backup : p?.route?.primary
  const name = p?.owned && nodes.get(active)?.name
  const state = p?.status?.includes(' · 备用')?'备用节点':p?.ready?'':'入口未就绪'
  const content = name ? '<b>'+safe(name)+'</b>'+(state?'<small>'+state+'</small>':'') : safe(row.label)
  return '<div class="route'+(row.proxy?' custom':'')+'">'+icon(row.proxy?'route':'globe')+
    '<div>'+content+(row.changed?' '+badge('原生设置已变更',true):'')+'</div></div>'
}
function batch() {
  $('batch').disabled = !selected.size
  $('selected').hidden = !selected.size
  $('selected').textContent = selected.size
  $('clear').hidden = !accountView() || !selected.size
}
function table(kind, headings, body) {
  if (!body) return ''
  return '<div class="box '+kind+'"><div class="columns">'+headings.map(h=>'<span>'+h+'</span>').join('')+'</div>'+body+'</div>'
}
function showAccounts() {
  batch()
  let groups=0, count=0, opened=0
  const content = data.groups.map(g=>{
    const rows = g.rows.filter(r=>(tab==='accounts' || (tab==='own')===!!r.proxy) && matches(g.name,r.name,r.label,nodes.get(proxies.get(r.proxy)?.route?.primary)?.name))
    if (!rows.length) return ''
    groups++; count+=rows.length
    const open = filtering()?!collapsedResults.has(g.id):expanded.has(g.id)
    if (open) opened++
    const own=rows.filter(r=>r.proxy).length
    return '<details data-group="'+safe(g.id)+'" '+(open?'open':'')+'><summary>'+
      '<div class="provider">'+icon('arrow')+'<span class="avatar" aria-hidden="true" data-provider="'+safe(g.provider)+'"></span>'+
      '<span class="name" title="'+safe(g.name)+'">'+safe(g.name)+'</span><span class="count">'+rows.length+'</span>'+
      (own?'<span class="badge own">单独设置 '+own+'</span>':'')+'</div>'+routeLabel(g)+
      '<div class="ops">'+button('assign',g.id,'默认代理','sliders',!g.editable)+'</div></summary>'+
      rows.map(r=>'<div class="row account"><label class="identity"><input type="checkbox" aria-label="选择 '+safe(r.name)+'" data-select="'+safe(r.id)+'" '+
        (selected.has(r.id)?'checked ':'')+(r.editable?'':'disabled')+'><span class="name">'+safe(r.name)+
        (!r.on?' '+badge('已停用',true):'')+(!r.editable?'<small>无法唯一匹配原生配置</small>':'')+'</span></label>'+
        routeLabel(r)+'<div class="ops">'+button('assign',r.id,r.editable?'配置':'只读',r.editable?'edit':'lock',!r.editable)+'</div></div>').join('')+'</details>'
  }).join('')
  $('meta').textContent=groups+' 家供应商 · '+count+' 个账号'
  $('expand').hidden=!groups
  expandLabel(opened===groups)
  return table('accounts',['供应商与账号','当前代理','操作'],content)
}
function engine(node, mode='auto') {
  if (!node) return ''
  if (node.local && (mode==='auto' || mode==='local')) return '本地联动'
  if (mode==='local') return ''
  if (mode==='auto' || mode==='independent') return node.engine
  return node.engines?.find(v=>v.toLowerCase()===mode) || ''
}
const testKey=(n,mode)=>n.id+':'+engine(n,mode)
const currentNodes = () => [...nodes.values()].filter(n=>(!$('source').value || $('source').value===n.source) && matches(n.name,n.client,n.group,n.kind))
function testLabel(key) {
  const t = tests.get(key)
  return t ? badge(t.label,t.warn) : '<small>尚未检测</small>'
}
function showNodes() {
  const rows = currentNodes()
  $('meta').textContent=rows.length+' 条节点 · '+clients.size+' 个来源'
  const content = rows.map(n=>{
    const disabled = !n.local && !n.engine
    return '<div class="row"><div class="node"><b>'+safe(n.name)+'</b><small>'+safe(n.client+' / '+n.group)+
      '</small></div><div class="route">'+safe(n.kind)+' · '+(disabled?'暂不支持':engine(n)==='本地联动'?'本地联动':'独立代理')+'</div>'+
      '<div class="result">'+(disabled?'—':testLabel(testKey(n,'auto')))+'</div><div class="ops">'+button('probe',n.id,'检测','pulse',disabled||testing)+'</div></div>'
  }).join('')
  return (data.errors?'<p class="info alert">有 '+Number(data.errors)+' 份配置读取失败。</p>':'')+
    table('nodes',['节点 / 来源','连接方式','检测结果','操作'],content)
}
function showPorts() {
  $('meta').textContent=proxies.size+' 个已保存代理'
  const content = [...proxies.values()].sort((a,b)=>Number(!!b.route)-Number(!!a.route)).map(p=>{
    const r=p.route, target=r && nodes.get(r.primary)
    if (!matches(p.name,p.region,r?.port,target?.name)) return ''
    const desc=r ? [r.port,p.status,p.owned?(target?.name||'请重新选择节点'):'',p.owned&&r.backup?'备用 '+(nodes.get(r.backup)?.name||'已失效'):''].filter(Boolean).join(' · ') :
      p.region?'127.0.0.1:'+p.region+' · 地区 Xray':'Magpie 已保存代理'
    return '<div class="row"><div class="node"><b>'+safe(p.name)+'</b><small>'+safe(desc)+'</small></div>'+
      '<span class="count">'+Number(p.count)+' 处引用</span><div class="result">'+(p.test?testLabel(p.id):'—')+'</div><div class="ops">'+
      (p.test?button('check',p.id,'检测','pulse',testing):'')+(p.owned&&!p.count?button('remove',p.id,'移除','trash',testing):'')+'</div></div>'
  }).join('')
  return table('ports',['代理入口','引用情况','检测结果','操作'],content)+data.missing.map(p=>'<div class="missing alert">端口 '+Number(p.port)+' 的代理已在原生设置删除'+button('remove',p.id,'忘记入口','trash',testing)+'</div>').join('')
}
function showSources() {
  return '<div class="settings"><div class="box info"><h3>'+icon('folder')+'本地配置</h3><p>自动发现 v2rayN、Clash 与 Mihomo 配置。可另外指定安装目录、guiNDB.db 或 YAML 文件。留空恢复自动发现。</p>'+
    '<div class="line"><input id="path" aria-label="本机配置路径" placeholder="附加本机路径" value="'+safe(data.path)+'">'+button('path','save','应用路径','check')+'</div>'+
    [...clients.values()].map(v=>'<div class="client"><span>'+safe(v.name)+'</span>'+badge(v.count+' 条')+'</div>').join('')+
    '<p>读取失败 '+Number(data.errors)+' 份 · 全局代理 '+safe(data.globalName)+'</p></div>'+
    '</div>'
}
function showRuntime() {
  const own=data.proxies.filter(p=>p.owned)
  const regional=data.paused?'已暂停':data.regional==null?'未接入':data.regional+' / 14 个端口监听中'
  return '<div class="settings"><div class="box info"><h3>'+icon('pulse')+'运行状态</h3>'+
    '<div class="client">管理服务'+badge('已连接')+'</div><div class="client">地区代理'+badge(regional,data.regional!==14)+'</div>'+
    '<div class="client">专属入口'+badge(own.filter(p=>p.ready).length+' / '+own.length+' 个就绪',own.some(p=>!p.ready))+'</div></div>'+
    '<div class="box info"><h3>'+icon('route')+'分流与检测</h3><p>自动推荐优先使用已验证的节点专属端口，否则启动独立 Xray 或 Mihomo。每个专属入口可指定一个备用节点，约每 90 秒检测主备连通性，优先使用首选。</p>'+
    '<p>检测通过 Cloudflare 获取出口地区和请求耗时。查询失败后通过 Google 检查 HTTPS 连通性。检测结果仅代表当次请求。移除插件前请先解除专属绑定。</p></div>'+
    '<div class="box info events"><h3>'+icon('history')+'最近运行记录</h3>'+(data.events.map(t=>'<p>'+safe(t)+'</p>').join('')||'<p>暂无运行记录</p>')+'</div></div>'
}
function render() {
  updateNav()
  if (!data || !$('problem').hidden) return
  const accounts=accountView(), advanced=tab==='status'
  $('batch').hidden = !accounts
  $('clear').hidden = !accounts || !selected.size
  for (const id of ['source','scan','testAll']) $(id).hidden = tab!=='nodes'
  $('tools').hidden = advanced && section!=='ports'
  $('expand').hidden=!accounts
  $('title').textContent=advanced?document.querySelector('[data-section="'+section+'"]').textContent:
    {accounts:'全部账号',own:'单独设置',inherit:'跟随供应商',nodes:'本地节点'}[tab]
  $('meta').textContent=''
  $('tools').classList.toggle('node-tools',tab==='nodes')
  $('search').placeholder = accounts?'搜索供应商、脱敏账号或节点':tab==='nodes'?'搜索节点、来源或协议':'搜索代理名称、地区或端口'
  const content = accounts?showAccounts():advanced?{ports:showPorts,sources:showSources,runtime:showRuntime}[section]():showNodes()
  $('list').innerHTML = content || '<div class="empty">'+icon('search')+'没有匹配的记录</div>'
  if (accounts) for (const el of $('list').querySelectorAll('[data-provider]')) paintIcon(el)
}
function selectedMode() {
  return $('mode').value==='local'?'local':$('core').value || $('mode').value
}
function plan() {
  const n=nodes.get(primary), b=nodes.get($('backup').value), mode=selectedMode()
  const core=engine(n,mode), failover=engine(b,mode)
  const test=n && tests.get(testKey(n,mode))
  $('core').disabled=$('mode').value==='local'
  for (const opt of $('core').options) opt.disabled=!!(opt.value && n && !engine(n,opt.value))
  $('advice').textContent=(core?'首选使用 '+core+'。':'')+(b?'备用使用 '+(failover||'不可用')+'，切换后出口地区可能改变。':'选择备用节点后自动检测主备，首选恢复后切回。')
  const conflict=n===b && n?'主备节点不能相同':b&&!failover?'备用节点不支持当前连接方式':''
  $('plan').textContent=!n?'请选择首选节点':conflict||n.name+' · '+(!core?'当前方式不可用':test?.label || (core==='本地联动'?core:'插件独立代理'))
  $('try').disabled=!core||testing
  $('apply').disabled=testing || $('choice').value==='node' && (!core || !!conflict)
}
function picks() {
  const q=$('filter').value.trim().toLowerCase(), src=$('client').value
  const subset=[...nodes.values()].filter(n=>(!src||n.source===src) && [n.name,n.group,n.kind,n.client].join(' ').toLowerCase().includes(q))
  const mode=selectedMode()
  const top=$('picks').scrollTop
  $('picks').innerHTML=subset.map(n=>{
    const usable=!!engine(n,mode)
    return '<label class="pick"><input type="radio" name="primary" value="'+safe(n.id)+'" '+(n.id===primary?'checked ':'')+(usable?'':'disabled')+'>'+
      '<span>'+safe(n.name)+'<small>'+safe(n.kind+' · '+n.client+' / '+n.group)+'</small></span>'+
      (usable?testLabel(testKey(n,mode)):'<small>当前方式不可用</small>')+'</label>'
  }).join('') || '<p>没有匹配的节点</p>'
  $('picks').scrollTop=top
  plan()
}
function choice() {
  $('chooseNode').hidden=$('choice').value!=='node'
  $('chooseSaved').hidden=$('choice').value!=='saved'
  plan()
}
function open(ids) {
  const list=data.groups.flatMap(g=>[g,...g.rows]).filter(r=>ids.includes(r.id))
  if (!list.length || list.length!==ids.length) return notice('请重新选择账号',true)
  const row=list.length===1?list[0]:null
  draft={version:data.version,targets:ids}
  const p = proxies.get(row?.proxy)
  const r = p?.owned && p.route.owner===row?.id ? p.route : null
  primary=r?.primary||''
  const parentGroup=data.groups.find(g=>g.rows.includes(row))
  $('heading').textContent=row?(row.rows?'供应商 · ':parentGroup.name+' · ')+row.name:'批量配置 '+ids.length+' 个账号'
  $('context').textContent=row?'当前 · '+row.label:list.map(r=>r.name).join('、')
  $('choice').options[0].textContent=row?.rows?'跟随全局':'跟随供应商'
  $('choice').value=r || !row?'node':p?'saved':row.proxy==='direct'?'direct':row.proxy?'node':'inherit'
  $('client').innerHTML=sourceOptions()
  $('client').value=nodes.get(primary)?.source || ''
  const forced=['xray','mihomo'].includes(r?.mode)
  $('mode').value=forced?'independent':r?.mode||'auto'
  $('core').value=forced?r.mode:''
  $('filter').value=''
  $('backup').innerHTML=option('','不启用故障切换')+[...nodes.values()].map(n=>option(n.id,n.name+' · '+n.kind+' · '+n.client+' / '+n.group)).join('')
  $('backup').value=r?.backup||''
  $('advanced').open=!!(forced || r?.backup)
  $('saved').innerHTML=option('','选择已保存代理')+[...proxies.values()].map(x=>option(x.id,x.name)).join('')
  $('saved').value=p?.id||''
  $('message').textContent=''
  $('warning').textContent='保存前请关闭同一供应商的原生编辑窗口，保存后刷新原生设置。'+(r?.backup&&!nodes.has(r.backup)?' 旧备用节点已失效，请重新选择。':'')
  $('bind').hidden=false
  $('apply').className='primary'
  $('apply').innerHTML=icon('check')+'保存并同步'
  picks()
  choice()
  $('edit').showModal()
  $('picks').scrollTop=0
  $('picks').querySelector(':checked')?.scrollIntoView({block:'nearest'})
  document.querySelector('.form').scrollTop=0
}
function remove(id) {
  draft={version:data.version,remove:id}
  $('heading').textContent='移除专属入口'
  $('context').textContent=proxies.get(id)?.name || '原生代理已移除'
  $('warning').textContent='将删除此专属入口和对应的已保存代理，不影响本机节点。'
  $('bind').hidden=true
  $('message').textContent=''
  $('apply').disabled=false
  $('apply').className='primary danger'
  $('apply').innerHTML=icon('trash')+'确认移除'
  $('edit').showModal()
}
async function save(action,body) {
  if (busy || testing) {
    if ($('edit').open) $('message').textContent='请等当前操作结束'
    else notice('请等当前操作结束',true)
    return
  }
  busy=true
  $('apply').disabled=true
  $('message').textContent='正在校验并同步…'
  try {
    const next=await api(action,body)
    $('edit').close()
    selected.clear()
    for (const key of proxies.keys()) tests.delete(key)
    update(next,true)
    notice(action==='apply'?'绑定已保存。请刷新已打开的 Magpie 原生设置。':action==='path'?'已更新本地来源':'入口已移除')
  } catch(e) {
    if ($('edit').open) $('message').textContent=e.message
    else notice(e.message,true)
  } finally {
    busy=false
    $('apply').disabled=false
  }
}
async function check(ids, saved=false, mode='auto') {
  if (testing||busy) return
  testing=true
  cancelTests=false
  $('testAll').innerHTML=icon('stop')+'停止检测'
  let done=0, ok=0
  for (const id of ids) {
    if (cancelTests) break
    const key=saved?id:testKey(nodes.get(id),mode)
    tests.set(key,{label:'检测中'})
    if ($('edit').open) picks()
    else render()
    try {
      const v=await api('probe',saved?{saved:id}:{node:id,mode})
      const label=v.ok?(v.country || '已连通，地区未知')+' · '+v.ms+' ms':v.reason || '检测失败'
      tests.set(key,{label,warn:!v.ok||!v.country})
      if (v.ok) ok++
    } catch(e) {
      tests.set(key,{label:e.message || '不可用',warn:true})
      if ($('edit').open) $('message').textContent=e.message
      else notice(e.message,true)
    }
    done++
    if (ids.length>1) notice('检测进度 '+done+' / '+ids.length+'，通过 '+ok+' 条')
  }
  testing=false
  $('testAll').innerHTML=icon('pulse')+'检测列表'
  if ($('edit').open) picks()
  else render()
}
function expandLabel(allOpen) {
  $('expand').innerHTML=allOpen?icon('collapse')+'全部收起':icon('expand')+'全部展开'
}
function rememberGroup(el) {
  const id=el.dataset.group
  if (filtering()) collapsedResults[el.open?'delete':'add'](id)
  else expanded[el.open?'add':'delete'](id)
}
$('list').addEventListener('toggle',e=>{
  if (!e.target.matches('details[data-group]') || !e.target.isConnected) return
  rememberGroup(e.target)
  expandLabel(!$('list').querySelector('details:not([open])'))
},true)
$('expand').onclick=()=>{
  const open=!!$('list').querySelector('details:not([open])')
  for (const group of $('list').querySelectorAll('details[data-group]')) {
    group.open=open
    rememberGroup(group)
  }
  expandLabel(open)
}
$('list').onchange=e=>{
  const id=e.target.dataset.select
  if (id) { selected[e.target.checked?'add':'delete'](id); batch() }
}
$('list').onclick=e=>{
  const b=e.target.closest('button')
  if (!b) return
  e.preventDefault()
  const a=b.dataset
  if (a.assign) open([a.assign])
  if (a.probe) check([a.probe])
  if (a.check) check([a.check],true)
  if (a.remove && !testing) remove(a.remove)
  if (a.path) save('path',{version:data.version,path:$('path').value})
}
// 在长列表中切换页签或筛选时，从工具栏下方的第一条结果开始显示。
function renderResults() {
  render()
  const offset = document.querySelector('.workspace').getBoundingClientRect().top
  if (offset < -1) window.scrollBy(0,offset)
}
function updateNav() {
  for (const b of document.querySelectorAll('nav [data-tab],nav [data-section]')) {
    const active=b.dataset.section?tab==='status' && section===b.dataset.section:b.dataset.tab===tab
    b.classList.toggle('active',active || b.dataset.tab==='accounts' && accountView())
    if (active && b.dataset.tab!=='status') b.setAttribute('aria-current','page')
    else b.removeAttribute('aria-current')
  }
  for (const b of document.querySelectorAll('[data-fold]')) {
    const shut=folded[b.dataset.fold], sub=$(b.getAttribute('aria-controls'))
    b.setAttribute('aria-expanded',String(!shut))
    for (const child of sub.children) child.hidden=shut && !child.classList.contains('active')
    sub.hidden=!sub.querySelector('button:not([hidden])')
  }
}
let navSave=Promise.resolve()
function fold(key,shut) {
  folded[key]=shut
  updateNav()
  const prefs={...folded}
  navSave=navSave.then(()=>api('navigation',prefs)).catch(()=>notice('折叠状态仅在本次页面生效',true))
}
document.querySelector('nav').onclick=e=>{
  const b=e.target.closest('button')
  if (!b || !data || !$('problem').hidden) return
  const key=b.dataset.fold || b.dataset.tab
  if (b.dataset.fold || (key===tab && key in folded)) return fold(key,!folded[key])
  if (testing && tab==='nodes') cancelTests=true
  tab=b.dataset.section?'status':key
  section=b.dataset.section || 'ports'
  if (key==='status' && folded.status) fold('status',false)
  selected.clear()
  collapsedResults.clear()
  $('search').value=''
  notice()
  renderResults()
}
$('choice').onchange=choice
$('filter').oninput=()=>{ $('picks').scrollTop=0; picks() }
$('client').onchange=()=>{
  $('filter').value=''
  if ($('client').value && $('client').value!==nodes.get(primary)?.source) primary=''
  $('picks').scrollTop=0
  picks()
}
$('picks').onchange=e=>{ primary=e.target.value; plan() }
$('backup').onchange=plan
$('mode').onchange=()=>{ if ($('mode').value!=='independent') $('core').value=''; picks() }
$('core').onchange=()=>{ if ($('core').value) $('mode').value='independent'; picks() }
$('search').oninput=()=>{ collapsedResults.clear(); renderResults() }
$('source').onchange=renderResults
$('batch').onclick=()=>open([...selected])
$('clear').onclick=()=>{selected.clear();render()}
$('retry').onclick=()=>{
  if (needsReload) return location.reload()
  retryCount=0
  clearTimeout(retryTimer)
  refresh(true)
}
$('refresh').onclick=()=> $('problem').hidden ? refresh(true) : $('retry').click()
$('scan').onclick=()=>refresh(true,true)
$('try').onclick=()=>check([primary],false,selectedMode())
$('testAll').onclick=()=>{if(testing) cancelTests=true; else check(currentNodes().filter(n=>n.local||n.engine).map(n=>n.id))}
$('edit').oncancel=e=>{if(busy)e.preventDefault()}
$('cancel').onclick=$('close').onclick=()=>{if (!busy) $('edit').close()}
$('apply').onclick=()=>{
  if (draft.remove) return save('remove',{version:draft.version,saved:draft.remove})
  if ($('choice').value==='saved'&&!$('saved').value) { $('message').textContent='请选择已保存代理';return }
  save('apply',{...draft,choice:$('choice').value,primary,backup:$('backup').value,mode:selectedMode(),saved:$('saved').value})
}
refresh(true)
setInterval(()=>{ if (!document.hidden && $('problem').hidden) refresh() },5000)
