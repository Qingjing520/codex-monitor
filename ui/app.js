const $=x=>document.getElementById(x),esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))

// Resolve the local theme before first paint, even on the locked page.
function readPreference(key){
  try{return localStorage.getItem(key)}catch{return null}
}
function savePreference(key,value){
  try{localStorage.setItem(key,value);window.dispatchEvent(new Event('monitor-pref'))}catch{}
}

function initTheme(){
  const modeKey='codex-monitor-theme'
  const timeKey='codex-monitor-theme-times'
  const defaults={light:'07:00',dark:'19:00'}
  const validTime=value=>typeof value==='string' && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value)
  const validMode=value=>['light','dark','auto'].includes(value)?value:'auto'
  function readTimes(){
    try{
      const times=JSON.parse(readPreference(timeKey))
      if(validTime(times?.light)&&validTime(times?.dark)&&times.light!==times.dark)return times
    }catch{}
    return defaults
  }
  const asMinutes=value=>Number(value.slice(0,2))*60+Number(value.slice(3))
  let mode=validMode(readPreference(modeKey))
  let times=readTimes(),timer,picker
  function apply(){
    clearTimeout(timer)
    let effective=mode
    if(mode==='auto'){
      const now=new Date()
      const minute=now.getHours()*60+now.getMinutes()
      const day=asMinutes(times.light),night=asMinutes(times.dark)
      const isDay=day<night ? minute>=day&&minute<night : minute>=day||minute<night
      effective=isDay?'light':'dark'
      // Recheck at the next local minute, independently of data refresh.
      timer=setTimeout(apply,60000-now.getSeconds()*1000-now.getMilliseconds())
    }
    const root=document.documentElement
    if(root.dataset.theme!==effective){
      root.dataset.theme=effective
      if(window.monitorDesktop)window.chrome?.webview?.postMessage(effective)
    }
    if(!picker)return
    picker.querySelector('input[value="'+mode+'"]').checked=true
    const status=times.light+' 切换白天，'+times.dark+' 切换黑夜（本机时间）'
    $('autoTheme').title=status
    const info=status+(mode==='auto'?'，当前为'+(effective==='light'?'白天':'黑夜')+'模式':'')
    if($('themeStatus').textContent!==info)$('themeStatus').textContent=info
  }
  apply()
  window.addEventListener('storage',event=>{
    if(event.key===modeKey||event.key===null)mode=validMode(readPreference(modeKey))
    if(event.key===timeKey||event.key===null)times=readTimes()
    if([null,modeKey,timeKey].includes(event.key))apply()
  })
  window.addEventListener('pageshow',apply)
  window.addEventListener('focus',apply)
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)apply()})
  document.addEventListener('DOMContentLoaded',()=>{
    picker=$('themePicker')
    const dialog=$('themeSchedule')
    function fill(value){
      $('lightStart').value=value.light
      $('darkStart').value=value.dark
      $('scheduleError').hidden=true
    }
    picker.onchange=event=>{
      if(event.target.name!=='theme')return
      mode=validMode(event.target.value)
      savePreference(modeKey,mode)
      apply()
    }
    $('themeSettings').onclick=()=>{fill(times);dialog.showModal()}
    $('resetTimes').onclick=()=>fill(defaults)
    $('cancelTimes').onclick=()=>dialog.close()
    $('scheduleForm').oninput=()=>{$('scheduleError').hidden=true}
    $('scheduleForm').onsubmit=event=>{
      event.preventDefault()
      const light=$('lightStart').value,dark=$('darkStart').value
      if(!validTime(light)||!validTime(dark))return
      if(light===dark){
        $('scheduleError').hidden=false
        $('darkStart').focus()
        return
      }
      times={light,dark}
      mode='auto'
      savePreference(timeKey,JSON.stringify(times))
      savePreference(modeKey,mode)
      apply()
      dialog.close()
    }
    apply()
  })
}
initTheme()

document.addEventListener('DOMContentLoaded',function initMonitor(){
const states={archived:'已归档',busy:'执行中',tool:'工具运行中',waiting:'等待用户',recent:'近期活动',quiet:'长时间无更新',done:'已完成',retry:'自动重试',failed:'请求失败',offline:'未确认在线',stop:'已中断'}
const tags={task_started:'任务开始',task_complete:'本轮完成',task_failed:'本轮失败',user_message:'收到输入',turn_aborted:'任务中断',error:'错误事件',retrying:'自动重试'}
const fmt=t=>new Date(t*1000).toLocaleTimeString('zh-CN',{hour12:false}),stamp=t=>new Date(t*1000).toLocaleString('zh-CN',{hour12:false})
const active=r=>['busy','recent','retry','quiet','waiting','tool'].includes(r.status)
const needsAttention=r=>!r.archived&&['quiet','retry','failed','waiting'].includes(r.status)
const pendingReviews=new Map()
let reviewRevision=0
const acknowledged=r=>needsAttention(r)&&!!r.attentionMarker&&
 (pendingReviews.get(key(r)+'/'+r.attentionMarker)??r.acknowledged)===true
const alerting=r=>needsAttention(r)&&!acknowledged(r)
const tabs={'全部':r=>!r.archived,'进行中':r=>!r.archived&&active(r),'需关注':alerting,'有重试':r=>!r.archived&&r.retry.length,'已结束':r=>['done','stop'].includes(r.status),'收藏':r=>!r.archived&&meta(r).star,'已归档':r=>r.archived}
let d,tab='全部',page=0,chosen='',paused=false,loading=false,timer,stopped=false
let notify=readPreference('notify')==='on'&&window.Notification?.permission==='granted'
let desktop=null,changingNotice=false
function toast(s){$('toast').textContent=s;$('toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('toast').hidden=true,4500)}
const pill=r=>'<span class="pill '+r.status+'">'+states[r.status]+'</span>'+(acknowledged(r)?'<span class="reviewMark">已确认</span>':'')
const age=t=>{let n=Math.max(0,d.now-t);return n<60?n+' 秒前':n<3600?Math.floor(n/60)+' 分钟前':n<86400?Math.floor(n/3600)+' 小时前':Math.floor(n/86400)+' 天前'}
const key=r=>r.root+'/'+r.id
const icons=['M4 5h16v12H4z M8 21h8 M12 17v4','M3 12h4l3-8 4 16 3-8h4','M12 3L2 21h20z M12 10v4 M12 17v.3','M4 9a8 8 0 1 1 1 9 M4 3v6h6']
// Usage scans run separately from the status poll so a cold cache cannot delay history.
const tokenFormat=new Intl.NumberFormat('en-US')
const tokenNumber=n=>Number.isSafeInteger(n)&&n>=0?tokenFormat.format(n):'—'
const periods=[['day','近 24 小时'],['week','近 7 天'],['year','近 365 天']]
const metrics=[['total','总计'],['input','输入'],['cached','其中缓存输入'],['output','输出'],['reasoning','其中推理输出']]
let usageData=null,usageRequest=null,usageError=false,usageTimer
const channelKey='codex-monitor-usage-channel'
const channelNames={all:'全部',cli:'CLI',app:'App',ide:'IDE',other:'未识别'}
const channelTitles={all:'全部会话',cli:'Codex 命令行',app:'Codex 桌面应用',ide:'编辑器或 IDE 集成'}
const channelOrder=['cli','app','ide']
const channelColors={cli:'var(--chart-blue)',app:'var(--meter-green)',ide:'var(--chart-orange)',other:'var(--chart-other)'}
const savedChannel=readPreference(channelKey)
let usageChannel=channelOrder.includes(savedChannel)?savedChannel:'all'

// Count the whole local inventory, including archived sessions without token data.
// Changing a search term, status tab or time range must not hide filter options.
function sourceChoices(hasSessions){
  return ['all',...channelOrder.filter(hasSessions)]
}
function sessionOptions(){
  const select=$('source'),previous=select.value
  const clients=new Set((d?.rows||[]).map(row=>row.client))
  const choices=sourceChoices(k=>clients.has(channelNames[k]))
  if(select.options.length===choices.length&&choices.every((k,i)=>select.options[i].text===channelNames[k]))return
  select.replaceChildren(...choices.map(k=>new Option(channelNames[k],k==='all'?'':channelNames[k])))
  if(previous&&clients.has(previous))select.value=previous
  else page=0
}
function usageOptions(){
  const group=$('usageChannels')
  const choices=sourceChoices(k=>usageData?.channels?.[k]?.sessions>0)
  if(usageData&&!choices.includes(usageChannel)){
    usageChannel='all'
    savePreference(channelKey,'all')
  }
  if(group.childElementCount!==choices.length||choices.some((k,i)=>group.children[i].dataset.channel!==k)){
    group.replaceChildren(...choices.map(k=>{
      const btn=document.createElement('button')
      btn.dataset.channel=k
      btn.textContent=channelNames[k]
      btn.title=channelTitles[k]
      return btn
    }))
  }
  for(const btn of group.children){
    btn.setAttribute('aria-pressed',String(btn.dataset.channel===(usageData?usageChannel:'all')))
  }
}
function usageView(){
  if(!usageData||usageChannel==='all')return usageData
  const selected=usageData.channels?.[usageChannel]
  return selected?{...selected,now:usageData.now,unavailable:usageData.unavailable}:null
}
$('usageChannels').onclick=e=>{
  const btn=e.target.closest('button[data-channel]')
  if(!btn||btn.disabled||btn.dataset.channel===usageChannel)return
  usageChannel=btn.dataset.channel
  savePreference(channelKey,usageChannel)
  usageOverview()
  if(showTokens){hideTip();drawChart();if(!paused)loadUsage()}
}
$('showAllUsage').onclick=()=>$('usageChannels').querySelector('[data-channel="all"]')?.click()
function tokenTable(headers,records,fields){
  return '<table class="usageTable"><thead><tr><th>Token</th>'+headers.map(x=>'<th>'+x+'</th>').join('')+'</tr></thead><tbody>'+
    fields.map(([field,label])=>{
      const cls=field==='total'?'tokenTotal':field==='cached'||field==='reasoning'?'part':''
      return '<tr class="'+cls+'"><td>'+label+'</td>'+records.map(r=>'<td>'+tokenNumber(r?.[field])+'</td>').join('')+'</tr>'
    }).join('')+'</tbody></table>'
}
function usageOverview(){
  usageOptions()
  const report=usageView()
  const totals=periods.map(([id])=>report?.summary[id])
  const noUsage=report&&report.sessions===report.missing
  $('usageTotals').innerHTML=periods.map(([id,title],i)=>{
    const value=!report&&!usageError?'…':tokenNumber(noUsage?null:totals[i]?.total)
    return '<div><span>'+title+'</span><b>'+value+'</b></div>'
  }).join('')
  const note=$('usageNote'),details=$('usageBreakdown')
  $('usageToggle').disabled=!report
  note.toggleAttribute('data-warning',usageError||!!report?.unavailable)
  note.textContent=usageError?(report?'用量更新失败，暂时显示上次统计。':'暂时无法统计用量，请稍后刷新。'):
    !report?'正在读取本机用量记录…':report.unavailable?'部分会话目录读取失败，汇总可能不完整。':
    noUsage?'该渠道暂无可按时间统计的用量记录。':
    report.missing||report.partial?'已统计 '+tokenNumber(report.sessions-report.missing)+' / '+tokenNumber(report.sessions)+' 个会话'+
      (report.missing?' · '+tokenNumber(report.missing)+' 个无可用时间记录':'')+
      (report.partial?' · '+tokenNumber(report.partial)+' 个记录不完整':''):''
  note.hidden=!note.textContent
  if(!report)return
  const other=usageChannel==='all'?usageData.channels?.other?.sessions:0
  const extra=other?'另有 '+tokenNumber(other)+' 个来源未识别的会话，仅计入“全部”。':''
  const horizontal=details.querySelector('.scroll')?.scrollLeft||0
  details.innerHTML='<div class="scroll">'+tokenTable(periods.map(p=>p[1]),noUsage?[null,null,null]:totals,
    [...metrics,['agent','其中子代理']])+'</div>'+
    '<p>'+channelNames[usageChannel]+' · 统计至 '+stamp(report.now)+' · '+tokenNumber(report.sessions)+' 个会话，含 '+tokenNumber(report.archived)+' 个已归档、'+tokenNumber(report.agents)+' 个子代理。'+extra+'按调用时间滚动统计，近 7 天为过去 168 小时，不受列表筛选影响。<br>缓存输入和推理输出已计入对应项目。子代理用量包含在总计中。数据来自本机保留的记录，不代表实际费用。</p>'
  if(horizontal)details.querySelector('.scroll').scrollLeft=horizontal
}
$('usageToggle').onclick=()=>{
  const box=$('usageBreakdown')
  box.hidden=!box.hidden
  $('usageToggle').setAttribute('aria-expanded',String(!box.hidden))
}
function usageCell(id){
  const row=usageData?.rows[id]
  const total=!usageData&&!usageError?'…':tokenNumber(row?.total?.total)
  const last=tokenNumber(row?.last?.total)
  return '<button class="tokenLink" title="查看本会话的 Token 明细">'+total+'<small>最近 '+last+'</small></button>'
}
function usageDetail(id){
  const info=usageData?.rows[id]
  const channel=channelNames[info?.channel]
  const when=info?.at&&info.last?'最近一次模型调用 · '+stamp(info.at):'最近一次模型调用的用量或时间未记录'
  const msg=!usageData&&usageError?'暂时无法读取用量，请稍后刷新。':!usageData?'正在统计…':!info?.total?'没有可用的用量记录。':when+
    (info.partial?' · 部分记录不完整':'')+'。仅统计本会话，不含独立子代理。'
  return '<h2>Token 用量'+(channel?' · '+channel:'')+'</h2><div class="usageTableWrap">'+
    tokenTable(['本会话总计','最近一次'],[info?.total,info?.last],metrics)+
    '</div><p class="tokenExplain">'+msg+'</p>'
}
// The status poll can slow down to 20 s when idle. Keep only the visible
// short-range chart current without increasing the general polling rate.
function scheduleUsage(){
  clearTimeout(usageTimer)
  if(!access||paused||stopped||document.hidden||$('dashboard').hidden||
     !showTokens||period.value!=='15m'||!(d?.refreshSeconds>5))return
  usageTimer=setTimeout(loadUsage,5000)
}
async function loadUsage(){
  if(usageRequest||!access||stopped)return
  clearTimeout(usageTimer)
  if(!usageData)usageOverview()
  const ctl=usageRequest=new AbortController()
  try{
    const response=await localRequest('/api/usage',{signal:AbortSignal.any([ctl.signal,AbortSignal.timeout(90000)])})
    if(!response.ok)throw Error()
    const report=await response.json()
    if(!report?.summary||!report.rows)throw Error()
    if(!access||stopped||ctl.signal.aborted)return
    usageData=report
    usageError=false
  }catch{
    if(!access||stopped||ctl.signal.aborted)return
    usageError=true
  }finally{usageRequest=null;scheduleUsage()}
  usageOverview()
  if(showTokens)drawChart()
  // Usage can arrive after the status refresh and change which rows belong on this page.
  if(d&&sortByTokens())return render()
  for(const tr of $('rows').querySelectorAll('[data-key]')){
    const cell=tr.querySelector('.usageCell')
    const html=usageCell(tr.dataset.key)
    if(cell&&cell.innerHTML!==html)cell.innerHTML=html
  }
  if(chosen&&$('usageDetail'))$('usageDetail').innerHTML=usageDetail(chosen)
}
function clearUsage(){
  clearTimeout(usageTimer)
  usageRequest?.abort()
  usageData=null
  usageError=false
  for(const id of ['usageTotals','usageBreakdown','usageNote'])$(id).replaceChildren()
  $('usageBreakdown').hidden=true
  $('usageToggle').setAttribute('aria-expanded','false')
}

// Both charts share the same pointer, touch and keyboard controls.
const chart=$('chart'),tip=$('chartTip'),period=$('period')
const chartPref='codex-monitor-chart'
let showTokens=readPreference(chartPref)==='tokens'
const savedPeriod=readPreference(chartPref+'-period')
let tokenPeriod=['15m','1','6','24','7d'].includes(savedPeriod)?savedPeriod:'24',retryPeriod='24'
let columns=[],activeBar=null
const dailyOption=new Option('近 7 天','7d'),liveOption=new Option('近 15 分钟','15m')
const dayLabel=t=>{
  const date=new Date(t*1000)
  return (date.getMonth()+1)+'/'+date.getDate()
}
const clockRange=(start,end)=>dayLabel(start)+' '+fmt(start)+' – '+
  (dayLabel(start)===dayLabel(end)?'':dayLabel(end)+' ')+fmt(end)
const sum=values=>values.reduce((a,b)=>a+b,0)
// Only known labels and numeric HTTP status codes reach the chart.
const retryKinds=[
  ['超时','请求超时','var(--chart-timeout)'],
  ['流式响应异常','流式响应异常','var(--chart-stream)'],
  ['连接中断','连接中断','var(--meter-green)'],
  ['连接失败','连接失败','var(--chart-connect)'],
  ['网络传输异常','网络传输异常','var(--meter-mint)'],
  ['域名解析失败','域名解析失败','var(--chart-dns)'],
  ['TLS 握手失败','TLS 握手失败','var(--chart-tls)'],
  ['502','502','var(--chart-blue)'],
  ['503','503','var(--chart-orange)'],
  ['504','504','var(--chart-504)'],
  ['500','500','var(--chart-500)'],
  ['429','429 限流','var(--chart-limit)'],
  ['请求限流','请求限流','var(--purple)'],
  ['http','其他 HTTP','var(--chart-http)'],
  ['历史未分类','历史未分类','var(--chart-history)'],
  ['其他','其他','var(--chart-other)']
]
const retryMap=new Map(retryKinds.map(([code,label],i)=>[code,{label,i}]))
function retryKind(code){
  return retryMap.get(code)||retryMap.get(/^[1-5][0-9]{2}$/.test(code)?'http':'其他')
}
function retryText(code){
  return retryMap.get(code)?.label||(/^[1-5][0-9]{2}$/.test(code)?'HTTP '+code:'其他')
}
const retryColors=retryKinds.map(k=>k[2])
const legendItem=(color,label,n)=>'<span><i style="background:'+color+'"></i>'+label+' <b>'+tokenNumber(n)+'</b></span>'
const scaleNumber=n=>n>=1e8?+(n/1e8).toFixed(2)+'亿':n>=1e4?+(n/1e4).toFixed(2)+'万':String(n)

function hideTip(){
  activeBar?.classList.remove('active')
  activeBar=null
  tip.hidden=true
  tip.replaceChildren()
}
function positionTip(){
  if(!activeBar)return
  const bar=activeBar.getBoundingClientRect()
  const w=tip.offsetWidth,h=tip.offsetHeight
  const {clientWidth,clientHeight}=document.documentElement
  const clamp=(v,max)=>Math.max(8,Math.min(v,max-8))
  const right=bar.right+12,left=bar.left-w-12
  let x=right+w+8<=clientWidth?right:left
  let y=(bar.top+bar.bottom-h)/2
  if(x<8){
    x=(bar.left+bar.right-w)/2
    y=bar.top>h+18?bar.top-h-10:bar.bottom+10
  }
  tip.style.left=clamp(x,clientWidth-w)+'px'
  tip.style.top=clamp(y,clientHeight-h)+'px'
}
function showTip(bar){
  const column=columns[bar.dataset.index]
  if(!column)return
  activeBar?.classList.remove('active')
  activeBar=bar
  bar.classList.add('active')
  tip.innerHTML='<time>'+esc(column.time)+'</time>'+column.lines.map(([label,n,cls,color])=>
    '<div class="'+(cls||'')+'"><span>'+(color?'<i style="background:'+color+'"></i>':'')+esc(label)+'</span><b>'+tokenNumber(n)+'</b></div>').join('')
  tip.hidden=false
  positionTip()
}
function selectBar(event){
  const bar=event.target.closest('.bar')
  if(bar)showTip(bar)
}
chart.onpointerover=e=>{if(e.pointerType!=='touch')selectBar(e)}
chart.onpointerleave=e=>{if(e.pointerType!=='touch')hideTip()}
chart.onclick=selectBar
chart.addEventListener('focusin',selectBar)
chart.addEventListener('focusout',hideTip)
chart.onkeydown=e=>{
  const bar=e.target.closest('.bar')
  if(!bar)return
  const i=Number(bar.dataset.index)
  const next={ArrowRight:i+1,ArrowLeft:i-1,Home:0,End:columns.length-1}[e.key]
  if(next===undefined)return
  e.preventDefault()
  const target=chart.children[Math.max(0,Math.min(columns.length-1,next))]
  bar.tabIndex=-1
  target.tabIndex=0
  target.focus()
}
document.addEventListener('pointerdown',e=>{if(!chart.contains(e.target))hideTip()})
document.addEventListener('keydown',e=>{if(e.key==='Escape')hideTip()})
window.addEventListener('resize',positionTip)
window.addEventListener('scroll',()=>{if(activeBar)hideTip()},{passive:true})

function usageTimes(report,bins){
  const box=$('usageFreshness')
  box.hidden=!showTokens||!report
  const last=$('usageLatest'),checked=$('usageChecked')
  last.replaceChildren()
  checked.textContent=''
  $('showAllUsage').hidden=true
  if(box.hidden)return
  box.toggleAttribute('data-warning',usageError)
  checked.textContent=(usageError?'更新失败 · 上次刷新 ':paused?'暂停中 · 上次刷新 ':'刷新于 ')+fmt(report.now)
  const event=report.latest
  if(event){
    const amount=document.createElement('b')
    amount.textContent='+'+tokenNumber(event.total)
    last.append('最近记录 '+dayLabel(event.at)+' '+fmt(event.at)+' · ',amount,' Token')
  }else last.textContent='还没有带时间的用量记录'
  $('showAllUsage').hidden=usageChannel==='all'||!bins||bins.some(b=>b.total)||
    !usageData.trend[period.value]?.some(b=>b.total)
}
function clearChart(message=''){
  hideTip()
  columns=[]
  usageTimes(null)
  for(const id of ['chart','scale','legend','axis'])$(id).replaceChildren()
  $('chartNote').textContent=message
  $('chartNote').hidden=!message
}
function drawChart(){
  const report=showTokens?usageView():d
  const daily=period.value==='7d'
  const bins=showTokens?report?.trend?.[period.value]:null
  if(!report)return clearChart(showTokens&&usageError?'暂时无法读取用量':'正在读取记录…')
  if(showTokens&&(!bins||report.sessions===report.missing)){
    clearChart('暂无可按时间统计的用量记录')
    usageTimes(report,bins)
    return
  }
  usageTimes(report,bins)
  $('chartNote').hidden=true
  const count=showTokens?bins.length:36
  const seconds=daily?0:period.value==='15m'?900:Number(period.value)*3600
  const start=report.now-seconds,step=seconds/count
  let colors=retryColors
  if(showTokens){
    // All channel series share the same cutoff and bin boundaries as the total.
    const combined=usageChannel==='all'
    const series=(combined?[...channelOrder,'other']:[usageChannel]).map(key=>{
      const values=usageData.channels[key].trend[period.value].map(b=>b.total)
      return {label:channelNames[key],color:channelColors[key],values,total:sum(values)}
    }).filter(s=>!combined||s.total>0)
    colors=series.map(s=>s.color)
    columns=bins.map((b,i)=>({
      time:daily?dayLabel(b.start)+(i===count-1?' · 今天截至 '+fmt(report.now):' · 全天'):
        clockRange(start+step*i,start+step*(i+1)),
      total:b.total,parts:series.map(s=>s.values[i]),
      lines:[['Token 总计',b.total,'tipTotal'],
        ...(combined?series.map(s=>[s.label,s.values[i],'',s.color]):[]),
        ['输入',b.input],['其中缓存输入',b.cached,'part'],
        ['输出',b.output],['其中推理输出',b.reasoning,'part'],['其中子代理',b.agent]]
    }))
    const hint=daily?'按自然日 · 含今天':step===30?'每柱 30 秒':step===100?'每柱 1 分 40 秒':'每柱 '+step/60+' 分钟'
    const total=combined?'<span>Token 总计 <b>'+tokenNumber(sum(bins.map(b=>b.total)))+'</b></span>':''
    $('legend').innerHTML=total+series.map(s=>legendItem(s.color,s.label,s.total)).join('')+'<span>'+hint+'</span>'
  }else{
    const retries=Array.from({length:count},()=>retryKinds.map(()=>0))
    for(const row of report.rows){
      if(row.archived)continue
      for(const [at,code] of row.retry){
        if(at<start||at>report.now)continue
        const index=Math.min(count-1,Math.floor((at-start)/step))
        retries[index][retryKind(code).i]++
      }
    }
    columns=retries.map((parts,i)=>({
      time:clockRange(start+step*i,start+step*(i+1)),total:sum(parts),parts,
      lines:[['重试总次数',sum(parts),'tipTotal'],...retryKinds.flatMap(([,label],j)=>parts[j]?[[label,parts[j],'',colors[j]]]:[])]
    }))
    const totals=retryKinds.map((_,j)=>sum(retries.map(b=>b[j])))
    $('legend').innerHTML='<span>重试总次数 <b>'+tokenNumber(sum(totals))+'</b></span>'+
      retryKinds.map(([,label,color],j)=>totals[j]?legendItem(color,label,totals[j]):'').join('')
  }
  $('legend').classList.toggle('wide',$('legend').childElementCount>3)
  $('axis').classList.toggle('daily',daily)
  $('axis').innerHTML=(daily?bins.map(b=>dayLabel(b.start)):[0,1,2,3,4].map(i=>fmt(start+i*seconds/4).slice(0,5)))
    .map(t=>'<span>'+t+'</span>').join('')
  const peak=Math.max(1,...columns.map(c=>c.total))
  const unit=10**Math.max(0,Math.floor(Math.log10(peak))-1)
  const max=peak===1?1:Math.ceil(peak/(unit*2))*unit*2
  $('scale').innerHTML=(max===1?[1,0]:[max,max/2,0]).map(v=>'<span>'+scaleNumber(v)+'</span>').join('')
  chart.setAttribute('aria-label',(showTokens?channelNames[usageChannel]+' Token 用量':'请求重试趋势')+' · '+period.selectedOptions[0].text+'，用左右方向键逐柱查看')
  chart.classList.toggle('daily',daily)
  // Keep the same DOM nodes across polls, including the hovered or focused bar.
  if(chart.childElementCount!==count){
    hideTip()
    chart.replaceChildren(...columns.map((_,i)=>{
      const bar=document.createElement('button')
      bar.className='bar'
      bar.dataset.index=i
      bar.tabIndex=i===0?0:-1
      return bar
    }))
  }
  columns.forEach(({time,total,parts,lines},i)=>{
    const bar=chart.children[i]
    bar.setAttribute('aria-label',time+'，'+lines.map(([k,n])=>k+' '+tokenNumber(n)).join('，'))
    if(showTokens){
      // Apply the minimum visible height once to the column, not once per source.
      const stack=parts.map((n,k)=>n?'<i style="flex:'+n+';background:'+colors[k]+'"></i>':'').join('')
      bar.innerHTML=total?'<span class="tokenStack" style="height:'+total/max*100+'%">'+stack+'</span>':''
    }else{
      bar.innerHTML=parts.map((n,k)=>n?'<i style="height:'+n/max*100+'%;background:'+colors[k]+'"></i>':'').join('')
    }
  })
  if(activeBar)showTip(activeBar)
}
function setChart(tokens){
  hideTip()
  showTokens=tokens
  $('tokenMode').setAttribute('aria-pressed',String(tokens))
  $('retryMode').setAttribute('aria-pressed',String(!tokens))
  if(tokens)period.append(liveOption,dailyOption)
  else{liveOption.remove();dailyOption.remove()}
  period.value=tokens?tokenPeriod:retryPeriod
  if(d||usageData){
    drawChart()
    if(tokens&&!paused)loadUsage()
    else scheduleUsage()
  }
}
$('retryMode').onclick=()=>{savePreference(chartPref,'retry');setChart(false)}
$('tokenMode').onclick=()=>{savePreference(chartPref,'tokens');setChart(true)}
period.onchange=()=>{
  hideTip()
  if(showTokens){
    tokenPeriod=period.value
    savePreference(chartPref+'-period',tokenPeriod)
    if(!paused)loadUsage()
  }else retryPeriod=period.value
  drawChart()
}
setChart(showTokens)

function renderClaims(claims=[]){
 const title=$('collab'),panel=title.closest('details')
 panel.hidden=!claims.length
 if(panel.hidden){
  panel.open=false
  title.textContent=''
  $('claims').replaceChildren()
  return
 }
 title.textContent='跨端协作 · '+claims.length+(language==='en'&&claims.length===1?' claim':' 项认领')
 $('claims').innerHTML=claims.map(c=>'<p class="between"><span style="overflow-wrap:anywhere">'+esc(c.owner)+' · '+esc(c.task)+'</span><small>'+esc(c.project)+' · '+c.count+' 个路径 · '+esc(c.start)+'</small></p>').join('')
}
const memoryDialog=$('memoryDialog'),memoryButton=$('memoryOptimize'),memoryGo=$('memoryGo')
let memoryTimer,memoryPending=false,memoryRunning=false
const ramGB=n=>Number.isFinite(n)?(n/1073741824).toFixed(2)+' GB':'—'
let memoryStatus=null,appRequest=0,rankDirection='decreased',lastRank=null
const modeNames={light:'轻度',smart:'智能',deep:'深度'}
const modeHints={
 light:'仅清空 Monitor 的全文搜索内存缓存，并收缩监控服务自身的工作集。下次搜索时会重建缓存。',
 smart:'仅处理你勾选的后台应用。跳过可见窗口、活跃应用和未列入候选范围的程序，包括科研工具、代码编辑器和终端。',
 deep:'影响整台电脑，包括科研任务。确认后按需申请管理员权限，收缩工作集、写回内存页并清理待机缓存。可能短暂卡顿，请避开训练和大型任务。'
}
const modeValue=()=>memoryDialog.querySelector('[name=memMode]:checked').value
const selectedApps=()=>[...$('memoryApps').querySelectorAll(':checked')].map(v=>v.value)
const memSize=n=>n>=1073741824?ramGB(n):n<1048576?(n/1024).toFixed(0)+' KB':(n/1048576).toFixed(1)+' MB'
function updateMemoryControls(){
 const smart=modeValue()==='smart'
 const blocked=memoryPending||memoryRunning||!memoryStatus
 $('memoryModes').disabled=memoryRunning||memoryPending
 $('refreshApps').disabled=memoryRunning||memoryPending
 for(const input of $('memoryApps').querySelectorAll('input'))input.disabled=memoryRunning||memoryPending
 memoryGo.disabled=blocked||memoryStatus.cooldown>0||(smart&&!selectedApps().length)
 memoryGo.textContent=memoryRunning?'优化中…':memoryStatus?.cooldown>0?'请稍候'+' ('+memoryStatus.cooldown+'s)':
  smart?'确认优化'+' ('+selectedApps().length+')':modeValue()==='deep'?'确认深度优化':'确认优化'
}
async function fetchMemoryApps(){
 const request=++appRequest
 const box=$('memoryApps')
 box.replaceChildren()
 $('memoryTip').textContent='正在检查后台应用…'
 updateMemoryControls()
 try{
  const r=await localRequest('/api/memory/candidates',{signal:AbortSignal.timeout(8000)})
  if(!r.ok)throw Error()
  const apps=await r.json()
  if(!access||request!==appRequest)return
  $('memoryTip').textContent=apps.length?'按应用分组。执行前会再次检查，已退出或变活跃的进程会跳过。':'暂无合适的后台应用。可将应用最小化后刷新。'
  for(const app of apps){
   const row=document.createElement('label'),input=document.createElement('input')
   input.type='checkbox';input.value=app.id
   const title=document.createElement('strong'),note=document.createElement('small')
   title.textContent=app.name
   note.textContent=app.exe+' × '+app.count
   title.append(note);row.append(input,title,memSize(app.size));box.append(row)
  }
 }catch{
  if(access&&request===appRequest)$('memoryTip').textContent='无法读取候选列表，请刷新。'
 }
}
function changeMemoryMode(){
 const mode=modeValue()
 memoryDialog.dataset.mode=mode
 $('memoryHint').textContent=modeHints[mode]
 $('memorySmart').hidden=mode!=='smart'
 appRequest++
 $('memoryApps').replaceChildren()
 if(mode==='smart')fetchMemoryApps()
 updateMemoryControls()
}
function showMemoryRank(state){
 const box=$('memoryRows')
 const hide=state.compared==null
 $('memoryRank').hidden=hide
 if(hide){box.replaceChildren();lastRank=null;return}
 const key=state.finished+'/'+rankDirection
 if(key===lastRank)return
 lastRank=key
 $('memoryScope').textContent=modeNames[state.mode]+' · '+'已对比进程数'+' '+state.compared
 $('memoryDown').setAttribute('aria-pressed',String(rankDirection==='decreased'))
 $('memoryUp').setAttribute('aria-pressed',String(rankDirection==='increased'))
 box.dataset.direction=rankDirection
 box.replaceChildren()
 for(const row of state[rankDirection]){
  const line=document.createElement('div'),name=document.createElement('strong'),pid=document.createElement('small')
  const values=document.createElement('span'),change=document.createElement('b')
  line.className='memRow'
  name.textContent=state.mode==='light'?'Codex Monitor':row.name
  pid.textContent=(state.mode==='light'?row.name+' · ':'')+'PID '+row.pid;name.append(pid)
  values.textContent=memSize(row.before)+' → '+memSize(row.after)
  change.textContent=(row.delta>0?'+':'−')+memSize(Math.abs(row.delta))
  line.append(name,values,change);box.append(line)
 }
 if(!box.childElementCount)box.textContent='本次没有可显示的进程变化。'
 box.scrollTop=0
}
$('memoryModes').onchange=()=>{
 changeMemoryMode()
 if(memoryStatus?.finished)$('lastMemory').open=memoryStatus.mode===modeValue()
}
$('memoryApps').onchange=updateMemoryControls
$('refreshApps').onclick=fetchMemoryApps
$('memoryDown').onclick=()=>{rankDirection='decreased';showMemoryRank(memoryStatus)}
$('memoryUp').onclick=()=>{rankDirection='increased';showMemoryRank(memoryStatus)}
const memoryMessages={
 cacheOnly:'已清理搜索缓存，未能收缩工作集。',partial:'部分完成',skipped:'目标已退出、处于活动状态或无操作权限，已跳过。',
 done:'优化完成',cancelled:'已取消 Windows 授权，未执行优化。',denied:'未获得所需的管理员权限，未执行优化。',
 unsupported:'当前系统不支持此项操作。',failed:'无法完成优化，请检查本机组件及系统权限。',
 busy:'其他窗口正在优化内存。',working:'无法收缩进程工作集，已停止。',
 modified:'已收缩工作集，写回内存页失败，未清理待机缓存。',standby:'前两步已完成，未能清理待机缓存。'
}
function showMemory(state){
 const changed=state.finished!==memoryStatus?.finished||state.state!==memoryStatus?.state
 memoryStatus=state
 $('lastMemory').hidden=state.state==='idle'
 if(changed)$('lastMemory').open=true
 const running=state.state==='running',cooling=state.cooldown>0
 if(running)rankDirection='decreased'
 const result=memoryMessages[state.state]||''
 const finished=result&&state.finished?stamp(state.finished)+' · ':''
 const delta=state.after!=null&&state.before!=null?state.after-state.before:null
 const change=delta===null?'':(delta>0?'+':delta<0?'−':'')+ramGB(Math.abs(delta))
 let message=running?(state.mode==='deep'?'正在申请权限或优化内存，请留意 Windows 授权提示。':'正在处理，请稍候'):finished+(result?modeNames[state.mode]+' · '+result:'')
 if(state.processed!=null)message+=' · '+'已处理'+' '+state.processed+' · '+'跳过'+' '+state.skipped
 if(state.cacheBytes!=null)message+=' · '+'清理缓存'+' '+memSize(state.cacheBytes)
 showMemoryRank(state)
 $('memoryState').textContent=message
 $('memoryState').hidden=!message
 $('memoryState').dataset.tone=state.state==='done'?'good':running?'busy':'warn'
 $('memoryValues').hidden=delta===null
 $('memoryBefore').textContent=ramGB(state.before)
 $('memoryAfter').textContent=ramGB(state.after)
 $('memoryDelta').textContent=change
 $('memoryClose').textContent=running||result?'关闭':'取消'
 memoryButton.setAttribute('aria-busy',String(running))
 $('memoryLabel').textContent=running?'优化中…':'内存优化'
 if(d&&Number.isFinite(state.available)){
  d.ram=state.percent
  d.availableRam=state.available
  $('memoryPreview').textContent=ramGB(state.available)
  renderResources()
 }
 if(memoryRunning&&!running){
  if(!memoryDialog.open)toast(result+(change?' · '+change:''))
  if(state.mode==='smart'){
   appRequest++
   $('memoryApps').replaceChildren()
   $('memoryTip').textContent='下次操作前请刷新列表。'
  }
 }
 memoryRunning=running
 if(running||(cooling&&memoryDialog.open))memoryTimer=setTimeout(()=>memoryRequest(false),1000)
}
async function memoryRequest(start){
 if(memoryPending||!access)return
 clearTimeout(memoryTimer)
 memoryPending=true
 if(start||!memoryStatus)updateMemoryControls()
 const mode=modeValue(),targets=mode==='smart'?selectedApps():[]
 try{
  const r=await localRequest(start?'/api/memory/optimize':'/api/memory',start?
   {method:'POST',headers:{'X-Monitor':'memory','Content-Type':'application/json'},body:JSON.stringify({action:'optimize',mode,targets}),signal:AbortSignal.timeout(8000)}:
   {signal:AbortSignal.timeout(8000)})
  if(start&&r.status===410){
   $('memoryApps').replaceChildren()
   $('memoryTip').textContent='候选列表已过期，请刷新后重新选择。'
   return
  }
  if(start&&r.status===409){memoryTimer=setTimeout(()=>memoryRequest(false),100);return}
  if(!r.ok)throw Error()
  const state=await r.json()
  if(access)showMemory(state)
 }catch{
  if(!access)return
  $('lastMemory').hidden=false
  $('lastMemory').open=true
  $('memoryState').hidden=false
  $('memoryState').dataset.tone='warn'
  $('memoryState').textContent='无法确认优化状态，请重新打开此窗口核对。'
  $('memoryValues').hidden=true
  memoryButton.removeAttribute('aria-busy')
  $('memoryLabel').textContent='内存优化'
  memoryRunning=false
  memoryStatus=null
  showMemoryRank({})
 }finally{memoryPending=false;updateMemoryControls()}
}
memoryButton.onclick=()=>{
 if(!access||!d)return
 memoryDialog.querySelector('[value=light]').checked=true
 rankDirection='decreased'
 memoryStatus=null
 $('lastMemory').hidden=$('memoryState').hidden=$('memoryValues').hidden=true
 showMemoryRank({})
 changeMemoryMode()
 $('memoryPreview').textContent=ramGB(d.availableRam)
 memoryDialog.showModal()
 memoryDialog.scrollTop=0
 memoryRequest(false)
}
memoryDialog.onclose=()=>{appRequest++;$('memoryApps').replaceChildren()}
$('memoryClose').onclick=()=>memoryDialog.close()
memoryGo.onclick=()=>{if(memoryDialog.open&&!memoryGo.disabled)memoryRequest(true)}
function overview(){
 renderClaims(d.claims)
 const all=d.rows.filter(tabs['全部'])
 const counts={'全部':all.length,'进行中':all.filter(tabs['进行中']).length,'需关注':all.filter(tabs['需关注']).length,
  '有重试':all.reduce((sum,r)=>sum+r.retry.length,0)}
 const stats=$('stats')
 if(!stats.childElementCount)stats.innerHTML=[
  ['全部','主会话','未归档 · 全部项目','blue','查看全部未归档会话'],
  ['进行中','进行中','含重试和长时间无更新','green','查看进行中的会话'],
  ['需关注','需关注','等待、异常或无更新','orange','查看需关注的会话'],
  ['有重试','自动重试','过去 24 小时 · 次','purple','查看过去 24 小时有重试的会话']
 ].map(([target,label,sub,tone,hint],i)=>'<button type="button" class="card" aria-controls="sessionList" title="'+hint+'" data-tab="'+target+'" data-tone="'+tone+'"><span>'+label+'</span><i><svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="'+icons[i]+'"/></svg></i><b></b><small>'+sub+'</small></button>').join('')
 for(const card of stats.children)card.querySelector('b').textContent=counts[card.dataset.tab]
 if(!showTokens)drawChart()
 renderResources()
}
function renderResources(){
 $('procs').textContent=d.processes+' 个 Codex 进程'
 $('memoryFoot').hidden=!d.memoryAvailable
 $('memoryCapacity').textContent='可用内存'+' '+ramGB(d.availableRam)
 if(!memoryRunning&&memoryDialog.open)$('memoryPreview').textContent=ramGB(d.availableRam)
 const g=d.gpu
 $('resources').innerHTML=[['CPU',d.cpu],['内存',d.ram],['GPU 0',g?.[0]],['显存',g?g[1]/g[2]*100:null,g?(g[1]/1024).toFixed(1)+' / '+(g[2]/1024).toFixed(1)+' GB':null]].map(([label,n,txt],i)=>'<div class="meter"><div class="between"><small>'+label+'</small><b>'+(txt??(n==null?'不可用':Math.round(n)+'%'))+'</b></div><div class="track"><div style="width:'+(n||0)+'%;background:'+(n>90?'var(--chart-orange)':['var(--chart-blue)','var(--meter-blue)','var(--meter-green)','var(--meter-mint)'][i])+'"></div></div></div>').join('')
}
function duration(seconds){
 if(seconds==null)return '—'
 if(seconds>0&&seconds<1)return '不足 1 秒'
 seconds=Math.floor(seconds)
 const h=Math.floor(seconds/3600),m=Math.floor(seconds/60)%60,s=seconds%60
 return h?h+' 小时 '+m+' 分':m?m+' 分 '+s+' 秒':s+' 秒'
}
function switchPage(network){
 $('network').hidden=!network
 $('dashboard').hidden=network
 $('dashboardTab').setAttribute('aria-pressed',String(!network))
 $('networkTab').setAttribute('aria-pressed',String(network))
 if(network)drawHealth()
 else if(d)drawChart()
 scheduleUsage()
}
$('dashboardTab').onclick=()=>switchPage(false)
$('networkTab').onclick=()=>switchPage(true)
$('provider').onchange=$('healthPeriod').onchange=drawHealth
// Only enhance project rows when the browser supports native rich selects.
function projectChoices(items){
 const button=document.createElement('button')
 button.type='button'
 button.append(document.createElement('selectedcontent'))
 const rows=items.map(([value,label])=>{
  const option=new Option(label,value)
  const icon=document.createElementNS('http://www.w3.org/2000/svg','svg')
  icon.setAttribute('viewBox','0 0 24 24')
  icon.setAttribute('aria-hidden','true')
  const path=document.createElementNS(icon.namespaceURI,'path')
  path.setAttribute('d',value?'M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M3 10h18':'M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z')
  path.setAttribute('fill','none')
  path.setAttribute('stroke','currentColor')
  path.setAttribute('stroke-width','1.7')
  path.setAttribute('stroke-linejoin','round')
  icon.append(path)
  const name=label.split(/[\\/]/).filter(Boolean).pop()
  if(value&&name&&name!==label&&!/^[a-z]:$/i.test(name)){
   const item=document.createElement('span'),full=document.createElement('span')
   item.className='folderItem'
   item.dataset.name=name
   full.className='folderPath'
   full.textContent=label
   item.append(full)
   option.replaceChildren(item)
   option.setAttribute('aria-label',label)
  }
  option.prepend(icon)
  return option
 })
 return [button,...rows]
}
function options(select,items){
 if(select.options.length===items.length&&items.every(([v,t],i)=>select.options[i].value===v&&select.options[i].text===t))return
 const old=select.value
 const rich=select.id==='projects'&&CSS.supports('(appearance:base-select) and selector(::picker(select))')&&'HTMLSelectedContentElement' in window
 select.replaceChildren(...(rich?projectChoices(items):items.map(([v,t])=>new Option(t,v))))
 if(items.some(([v])=>v===old))select.value=old
}
function drawHealth(){
 if(!d||$('network').hidden)return
 const data=[...(d.network||[])].sort((a,b)=>b.incidents-a.incidents||b.retries-a.retries),select=$('provider')
 options(select,data.map(p=>[p.provider,p.provider]))
 const p=data.find(v=>v.provider===select.value)
 $('healthRows').innerHTML=data.map(v=>{
  const tone=({'已恢复':'busy','近期完成':'busy','波动':'retry','恢复未确认':'quiet'})[v.state]||''
  return '<tr data-provider="'+esc(v.provider)+'" class="'+(v===p?'selected':'')+'"><td><button class="plain">'+esc(v.provider)+'</button></td><td><span class="pill '+tone+'">'+esc(v.state)+'</span></td>'+
   [v.retries,v.codes['502'],v.codes['503'],v.codes['超时'],v.incidents,duration(v.average),v.longest?duration(v.longest):'—'].map(n=>'<td>'+n+'</td>').join('')+'</tr>'
 }).join('')||'<tr><td colspan="9">暂无可关联的服务商记录</td></tr>'
 const plot=$('healthPlot')
 plot.replaceChildren()
 for(const id of ['timeline','peak','healthTip','incidentCount'])$(id).replaceChildren()
 if(!p)return
 const range=$('healthPeriod').value,daily=range!=='hour',n=range==='month'?30:daily?7:24
 plot.classList.toggle('month',n===30)
 const fields=Array.from({length:n},(_,i)=>{
   const dt=new Date(d.now*1000)
   if(daily){dt.setHours(0,0,0,0);dt.setDate(dt.getDate()+i+1-n)}
   else{dt.setMinutes(0,0,0);dt.setTime(dt.getTime()+(i+1-n)*3600000)}
   const label=(dt.getMonth()+1)+'/'+dt.getDate(),hour=String(dt.getHours()).padStart(2,'0')
   return {start:dt.getTime()/1000,label:daily?label:hour,title:label+(daily?'':' '+hour+':00'),count:0}
 })
 for(const [bin,count] of Object.entries(p.bins)){
   const field=fields.findLast(f=>f.start<=Number(bin))
   if(field)field.count+=count
 }
 const max=Math.max(1,...fields.map(f=>f.count))
 fields.forEach((f,i)=>{
  const b=document.createElement('button')
  b.title=f.title+' · '+f.count+' 条异常记录'
  b.setAttribute('aria-label',b.title)
  b.onmouseenter=b.onfocus=()=>{$('healthTip').textContent=b.title}
  b.innerHTML=(f.count||'')+'<i style="height:'+Math.max(1,72*f.count/max)+'%;opacity:'+(f.count?1:0.25)+'"></i><small>'+(n===7||i%3===0?f.label:'')+'</small>'
  plot.append(b)
 })
 $('healthTip').textContent=p.provider+' · 此范围共 '+fields.reduce((s,f)=>s+f.count,0)+' 条异常记录'
 const peak=Math.max(0,...Object.values(p.hours))
 $('peak').textContent=peak===1?'近 7 天各时段最多观测到 1 次异常，暂未发现集中时段。':peak?'近 7 天异常最集中的时段为 '+Object.keys(p.hours).filter(k=>p.hours[k]===peak).map(k=>k+':00–'+k+':59').join('、')+'（每个时段开始的异常共 '+peak+' 次）':'近 7 天未观测到异常'
 $('incidentCount').textContent='近 '+(p.days||7)+' 天 · '+p.total+' 次'+(p.total>100?'，显示最近 100 次':'')
 $('timeline').innerHTML=p.episodes.map(e=>{
  const t=e.recovered,span=e.last>e.start?duration(e.last-e.start):'单点记录'
  return '<div class="incident"><div class="between"><b>'+stamp(e.start)+'</b><span>'+(e.recovered?'已恢复 · '+stamp(t):'未确认恢复')+'</span></div><small>'+
    Object.entries(e.codes).map(([k,v])=>esc(k)+' × '+v).join('　')+'　·　重试 '+e.retries+' 次　·　'+span+'　·　最后异常 '+stamp(e.last)+'</small></div>'
 }).join('')||'<p class="muted">暂无异常记录</p>'
}
$('healthRows').onclick=e=>{
 const row=e.target.closest('[data-provider]')
 if(row){$('provider').value=row.dataset.provider;drawHealth()}
}

// Keep message contents out of the local settings.
const libraryKey='codex-monitor-library-v1'
function readLibrary(){
 try{return new Map(JSON.parse(readPreference(libraryKey)||'[]'))}catch{return new Map()}
}
let library=readLibrary()
const meta=r=>library.get(key(r))||{}
// All windows read the same server-owned incident state. Only a deliberate
// click writes a single marker. Refreshing an older profile is read-only.
async function reviewIncident(row,ack){
 const k=key(row),marker=row.attentionMarker,id=k+'/'+marker
 if(!marker||pendingReviews.has(id))return
 pendingReviews.set(id,ack)
 overview();render()
 try{
  const result=await maintenance('attention',{key:k,marker,ack})
  if(result.reviewRevision>=reviewRevision){
   reviewRevision=result.reviewRevision
   const current=d?.rows.find(v=>key(v)===k&&v.attentionMarker===marker)
   if(current)current.acknowledged=ack
  }
 }catch(e){
  if(access){
   toast(e.message==='conflict'?'提醒已变化，请刷新后核对。':'确认未保存，请检查本机备份后重试。')
   if(!paused)load()
  }
 }finally{
  pendingReviews.delete(id)
  if(d&&access){overview();render()}
 }
}
const labels=r=>Array.isArray(meta(r).labels)?meta(r).labels.filter(v=>typeof v?.name==='string'&&/^#[a-f0-9]{6}$/i.test(v.color)):[]
function saveMeta(r,patch){
 const next=readLibrary()
 const info={...next.get(key(r)),...patch}
 if(!info.star&&!info.pin&&!info.labels?.length&&!info.ack)next.delete(key(r))
 else next.set(key(r),info)
 try{localStorage.setItem(libraryKey,JSON.stringify([...next]))}
 catch{return false}
 library=next
 queueBackup()
 render()
 return true
}
window.addEventListener('storage',e=>{
 if(e.key!==libraryKey&&e.key!==null)return
 library=readLibrary()
 if(d){overview();render()}
})
function tagHTML(l){return '<span class="tag" style="border-color:'+l.color+'">'+esc(l.name)+'</span>'}
function editLabels(r){
 function update(list){
  if(!saveMeta(r,{labels:list})){$('labelInfo').textContent='浏览器无法保存标签';return}
  show()
 }
 function show(){
  $('labelList').replaceChildren(...labels(r).map((l,i)=>{
   const b=document.createElement('button')
   b.className='plain';b.innerHTML=tagHTML(l)+' ×'
   b.onclick=()=>update(labels(r).filter((_,k)=>k!==i))
   return b
  }))
 }
 show()
 $('labelText').value=''
 $('labelInfo').textContent='点击标签可移除'
 $('labelForm').onsubmit=e=>{
  e.preventDefault()
  const name=$('labelText').value.trim(),color=$('labelColor').value
  if(!name)return
  update([...labels(r).filter(l=>l.name!==name),{name,color}])
  $('labelText').value=''
 }
 $('labelBox').showModal()
}
$('closeLabels').onclick=()=>$('labelBox').close()
$('labelBox').onclose=()=>{if($('labelBox').open)return;$('labelForm').onsubmit=null;$('labelText').value='';$('labelList').replaceChildren()}
const project=r=>r.cwd||'未记录目录'
const sessionSort=$('sessionSort'),sortPreference='codex-monitor-session-sort'
const sortByTokens=()=>sessionSort.value.startsWith('tokens-')
const savedSort=readPreference(sortPreference)
if([...sessionSort.options].some(o=>o.value===savedSort))sessionSort.value=savedSort
function syncSortHeadings(){
 for(const button of document.querySelectorAll('.sortHeading')){
  const field=button.dataset.sort
  const active=sessionSort.value.startsWith(field+'-')
  const ascending=sessionSort.value.endsWith('-asc')
  if(active)button.parentElement.setAttribute('aria-sort',ascending?'ascending':'descending')
  else button.parentElement.removeAttribute('aria-sort')
  button.querySelector('span').textContent=active?(ascending?'↑':'↓'):'↕'
  const next=field+'-'+(active&&!ascending?'asc':'desc')
  button.title='切换到'+sessionSort.querySelector('[value="'+next+'"]').textContent
  button.onclick=()=>{sessionSort.value=next;sessionSort.onchange()}
 }
}
sessionSort.onchange=()=>{
 savePreference(sortPreference,sessionSort.value)
 syncSortHeadings()
 page=0
 render()
}
syncSortHeadings()
function orderedSessions(rows,group,pinsFirst){
 const tokens=sortByTokens(),direction=sessionSort.value.endsWith('-asc')?1:-1
 const value=r=>tokens?usageData?.rows[key(r)]?.total?.total:r.activity
 // Zero is a valid total. Missing measurements sort last in both directions.
 function compare(a,b){
  if(a==null||b==null)return Number(a==null)-Number(b==null)
  return direction*(a-b)
 }
 const orderWithin=list=>list.sort((a,b)=>{
  const pinned=pinsFirst?Number(!!meta(b).pin)-Number(!!meta(a).pin):0
  return pinned||compare(value(a),value(b))||key(a).localeCompare(key(b))
 })
 if(!group)return orderWithin(rows)
 // Rank each filtered project by the same maximum in either direction.
 // Pins only affect order within a project, never its ranking.
 const groups=new Map()
 for(const row of rows){
  const name=project(row)
  if(!groups.has(name))groups.set(name,{name,peak:null,rows:[]})
  const entry=groups.get(name),n=value(row)
  if(n!=null&&(entry.peak==null||n>entry.peak))entry.peak=n
  entry.rows.push(row)
 }
 return [...groups.values()].sort((a,b)=>compare(a.peak,b.peak)||a.name.localeCompare(b.name))
  .flatMap(entry=>orderWithin(entry.rows))
}
const picked=new Map()
let visible=[]
const batchAction=()=>tab==='已归档'?'unarchive':'archive'
function selection(){
 const action=batchAction()
 const eligible=visible.filter(r=>!blockedReason(r,action))
 const selected=eligible.filter(r=>picked.has(key(r))).length
 $('selectPage').disabled=!eligible.length
 $('selectPage').checked=!!selected&&selected===eligible.length
 $('selectPage').indeterminate=!!selected&&selected!==eligible.length
 $('batch').disabled=!picked.size
 $('batch').textContent='批量'+verbs[action]+(picked.size?'（'+picked.size+'）':'')
 $('clearSelection').hidden=!picked.size
}
$('selectPage').onchange=()=>{
 for(const r of visible)if(!blockedReason(r,batchAction())){
  if($('selectPage').checked)picked.set(key(r),r.version)
  else picked.delete(key(r))
 }
 render()
}
$('clearSelection').onclick=()=>{picked.clear();render()}
$('groupProjects').checked=readPreference('codex-monitor-group')==='on'
$('pinsFirst').checked=readPreference('codex-monitor-pin-order')==='on'
$('projects').onchange=()=>{page=0;picked.clear();render()}
$('groupProjects').onchange=()=>{savePreference('codex-monitor-group',$('groupProjects').checked?'on':'off');$('projects').onchange()}
$('pinsFirst').onchange=()=>{savePreference('codex-monitor-pin-order',$('pinsFirst').checked?'on':'off');page=0;render()}
function render(){
 if(!d)return
 options($('projects'),[['','全部项目'],...[...new Set(d.rows.map(project))].sort().map(p=>[p,p])])
 const q=$('search').value.trim().toLowerCase(),src=$('source').value,folder=$('projects').value,group=$('groupProjects').checked
 const rows=d.rows.filter(r=>(!src||r.client===src)&&(!folder||project(r)===folder)&&[r.name,r.cwd,r.model,r.provider,r.id,r.pid,...labels(r).map(l=>l.name)].join(' ').toLowerCase().includes(q))
 const focusedTab=document.activeElement?.closest('#filters [data-tab]')?.dataset.tab
 $('filters').innerHTML=Object.entries(tabs).map(([t,f])=>'<button data-tab="'+t+'" aria-pressed="'+(t===tab)+'" class="'+(t==tab?'on':'')+'">'+t+' '+rows.filter(f).length+'</button>').join('')
 if(focusedTab)[...$('filters').children].find(b=>b.dataset.tab===focusedTab)?.focus({preventScroll:true})
 const filtered=rows.filter(tabs[tab])
 const narrowed=!!(q||src||folder||tab!==Object.keys(tabs)[0])
 $('clearFilters').hidden=!narrowed
 const noData=!d.rows.length
 const emptyTab=!q&&!src&&!folder&&({'进行中':'暂无进行中的会话','需关注':'暂无需关注的会话','有重试':'过去 24 小时内没有重试记录'})[tab]
 $('emptyTitle').textContent=noData?'还没有可显示的会话':emptyTab||(narrowed?'没有匹配的会话':'所有会话均已归档')
 $('emptyHelp').textContent=noData?'在本机使用 Codex 创建会话后刷新，或查看兼容性信息。':q?'列表只筛选会话信息。查找对话内容可以使用全文搜索。':narrowed?'试试其他分类，或清除当前筛选。':'切换到已归档分类查看。'
 $('emptyCheck').hidden=!noData
 $('emptySearch').hidden=noData||!q
 $('emptyReset').hidden=noData
 $('emptyReset').textContent=narrowed?'查看全部会话':'查看归档'
 const hasPins=filtered.some(r=>meta(r).pin)
 $('pinOrder').hidden=!hasPins
 const pinsFirst=hasPins&&$('pinsFirst').checked
 const list=orderedSessions(filtered,group,pinsFirst)
 const action=batchAction()
 const allowed=new Map(list.filter(r=>!blockedReason(r,action)).map(r=>[key(r),r.version]))
 for(const [k,v] of picked)if(!allowed.has(k)||allowed.get(k)!==v)picked.delete(k)
 let pages=Math.max(1,Math.ceil(list.length/10));page=Math.min(page,pages-1)
 visible=list.slice(page*10,page*10+10)
 const focusedRow=document.activeElement?.closest('#rows [data-key]')
 const focusedIndex=focusedRow?[...focusedRow.querySelectorAll('button,input')].indexOf(document.activeElement):-1
 $('rows').innerHTML=visible.map((r,i)=>{
  const title=group&&(!i||project(visible[i-1])!==project(r))?'<tr class="project"><th colspan="8" scope="rowgroup">'+esc(project(r))+'</th></tr>':''
  const check='<input type="checkbox" aria-label="选择 '+esc(r.name)+'" data-pick '+(picked.has(key(r))?'checked ':'')+(allowed.has(key(r))?'':'disabled title="'+esc(blockedReason(r,action))+'"')+'>'
  const star='<button data-star aria-label="收藏" aria-pressed="'+!!meta(r).star+'">'+(meta(r).star?'★':'☆')+'</button>'
  return title+'<tr data-key="'+esc(key(r))+'"><td><div class="rowName">'+check+star+'<em title="'+esc(r.name)+'">'+(meta(r).pin?'↑ ':'')+esc(r.name)+'</em></div><small title="'+esc(r.cwd)+'">'+labels(r).map(tagHTML).join('')+esc(r.cwd.split(/[\\/]/).filter(Boolean).pop()||'—')+'</small></td>'+
   '<td title="'+esc(r.evidence)+'">'+pill(r)+'<small>'+duration(r.elapsed)+'</small></td><td>'+esc(r.client)+'<small>'+(r.pid?'PID '+r.pid:'—')+'</small></td><td>'+esc(r.model)+'<small>'+esc(r.provider)+' · '+esc(r.effort)+'</small></td><td class="usageCell">'+usageCell(key(r))+'</td><td class="num '+(r.retry.length?'warm':'')+'">'+r.retry.length+'</td><td title="'+(r.activity?stamp(r.activity):'未记录')+'">'+(r.activity?age(r.activity):'—')+'</td><td><div class="rowActions"><button class="plain">查看</button>'+actions(r)+'</div></td></tr>'
 }).join('')
 if(focusedIndex>=0){
  const target=[...$('rows').querySelectorAll('[data-key]')].find(tr=>tr.dataset.key===focusedRow.dataset.key)
  target?.querySelectorAll('button,input')[focusedIndex]?.focus({preventScroll:true})
 }
 selection()
 const groupNote=group?(sortByTokens()?'项目按单会话最高用量排序':'项目按最近活动时间排序'):''
 const usageNote=sortByTokens()&&!usageData?(usageError?'用量暂不可用':'正在统计用量…'):''
 $('count').textContent=['共 '+list.length+' 个会话',groupNote,pinsFirst?'置顶优先':'',sessionSort.selectedOptions[0].text,usageNote].filter(Boolean).join(' · ')
 $('page').textContent=page+1+' / '+pages;$('prev').disabled=!page;$('next').disabled=page+1>=pages;$('empty').hidden=!!list.length
 if(chosen)detail()
}
function showAttention(r){
 const bar=$('attentionBar'),button=$('acknowledge'),note=$('attentionNote')
 bar.hidden=!r||!needsAttention(r)
 if(bar.hidden){
  button.onclick=null
  note.textContent=$('attentionState').textContent=''
  return
 }
 const done=acknowledged(r)
 const text=done?'本次提醒已移出“需关注”。':
  r.status==='waiting'?'仅移出“需关注”，仍需在 Codex 中回复或审批。':
  '确认后从“需关注”移除，不影响任务运行。'
 const state=states[r.status]+(done?' · 已确认':' · 需关注')
 if($('attentionState').textContent!==state)$('attentionState').textContent=state
 if(note.textContent!==text)note.textContent=text
 bar.classList.toggle('reviewed',done)
 button.classList.toggle('primary',!done)
 button.textContent=done?'撤销确认':'已确认'
 button.disabled=pendingReviews.has(key(r)+'/'+r.attentionMarker)
 button.onclick=()=>reviewIncident(r,!done)
}
function detail(){
 const r=d.rows.find(v=>key(v)==chosen)
 if(!r){$('drawer').close();return}
 $('drawerName').textContent=r.name
 showAttention(r)
 if($('drawer').open&&!$('chat').hidden)refreshIfUpdated(r)
 const items=[...r.events.map(([t,k])=>[t,tags[k]]),...r.retry.slice(-12).map(([t,k])=>[t,'自动重试 · '+retryText(k)])]
 if(r.failed)items.push([r.failed,'请求失败'])
 $('details').innerHTML='<h2>'+esc(r.name)+'</h2>'+pill(r)+'<div id="usageDetail">'+usageDetail(key(r))+'</div><section>'+[['项目目录',r.cwd],['模型',r.model+' · '+r.effort],['服务商 / 来源',r.provider+' / '+r.client+' · '+r.home],['关联进程',r.pid||'未匹配到在线进程'],['本轮开始',r.started?stamp(r.started):'未记录'],['本轮耗时',duration(r.elapsed)],['最后有效活动',r.activity?stamp(r.activity):'未记录'],['判断依据',r.evidence],['元数据更新',stamp(r.last)],['会话 ID',r.id]].map(([k,v])=>'<div><small>'+k+'</small>'+esc(v)+'</div>').join('')+'</section><div class="rowActions"><button id="copy">复制会话 ID</button>'+actions(r)+'</div>'+(r.blocked?'<p class="muted">'+esc(r.blocked)+'</p>':'')+'<h2>近期事件</h2>'+items.sort((a,b)=>b[0]-a[0]).map(([t,l])=>'<p class="between"><small>'+stamp(t)+'</small>'+esc(l)+'</p>').join('')+'<p class="muted">只列近期任务标记与最近 12 条重试。日志超过 3 分钟无更新时，任务可能仍在运行。重试次数不等于独立故障次数。</p>'
 if(r.pendingSince){
  const pending=document.createElement('p')
  pending.className='muted'
  pending.textContent=[r.tools?r.tools+' 个工具尚未返回':'',r.requests?r.requests+' 个待回复或审批请求':'',
    (r.requests?'已等待 ':'已运行 ')+duration(Math.max(0,d.now-r.pendingSince))].filter(Boolean).join(' · ')
  $('details').querySelector('.pill').after(pending)
 }
 detailActions(r)
 $('copy').onclick=async()=>{try{await navigator.clipboard.writeText(r.id);$('copy').textContent='已复制'}catch{$('copy').textContent='请手动复制上方 ID'}}
}
async function readWorkspace(path,payload,signal){
 const response=await localRequest('/api/'+path,{method:'POST',headers:{'Content-Type':'application/json','X-Monitor':'history'},body:JSON.stringify(payload),signal})
 const out=await response.json()
 if(!response.ok)throw Error(out.error||'读取失败')
 return out
}
let scan,exporting
$('openSearch').onclick=()=>{
 if(!$('searchBox').open)$('allText').value=$('search').value.slice(0,120)
 $('searchStatus').textContent='含归档会话和进度消息。仅在本机内存中临时缓存可见消息，不保存检索词。'
 $('searchBox').showModal()
 $('allText').select()
}
$('closeSearch').onclick=()=>$('searchBox').close()
$('searchBox').onclose=()=>{
 if($('searchBox').open)return
 stopSearch()
 $('allText').value='';$('results').replaceChildren();$('searchStatus').textContent=''
}
function stopSearch(){
 scan?.abort();scan=null
 $('searchProgress').hidden=$('searchCancel').hidden=true
 $('searchGo').disabled=false
 $('searchGo').textContent='搜索'
}
$('searchCancel').onclick=()=>{
 stopSearch()
 $('searchStatus').textContent='已停止搜索 · 已显示 '+$('results').childElementCount+' 个会话'
}
$('allText').oninput=()=>{
 if(scan)$('searchGo').disabled=!$('allText').value.trim()
}
async function streamMatches(query,signal,update){
 const r=await localRequest('/api/search',{method:'POST',signal,body:JSON.stringify({query}),
  headers:{'Content-Type':'application/json','X-Monitor':'history','Accept':'application/x-ndjson'}})
 if(!r.ok)throw Error((await r.json()).error||'检索失败')
 if(!r.headers.get('content-type')?.includes('application/x-ndjson')){
  update({...await r.json(),done:true})
  return
 }
 const reader=r.body.pipeThrough(new TextDecoderStream()).getReader()
 let buffer=''
 while(true){
  const {value,done}=await reader.read()
  if(done)throw Error('搜索连接中断，目前仅显示部分结果。')
  buffer+=value
  const lines=buffer.split('\n')
  buffer=lines.pop()
  for(const line of lines){
   if(!line)continue
   const chunk=JSON.parse(line)
   update(chunk)
   if(chunk.done)return
  }
 }
}
$('searchForm').onsubmit=async e=>{
 e.preventDefault()
 const query=$('allText').value.trim()
 if(!query||$('searchGo').disabled)return
 stopSearch()
 const controller=scan=new AbortController(),start=performance.now()
 const progress=$('searchProgress')
 progress.hidden=$('searchCancel').hidden=false
 progress.removeAttribute('value')
 $('results').replaceChildren()
 $('searchStatus').textContent='正在核对本地会话…'
 $('searchGo').textContent='重搜'
 $('searchGo').disabled=true
 let total=0,count=0
 const rows=new Map(d.rows.map(r=>[key(r),r]))
 const update=out=>{
  if(scan!==controller||!access||!$('searchBox').open)return
  progress.max=out.total||1
  progress.value=out.processed||0
  const fragment=document.createDocumentFragment()
  for(const hit of out.matches){
   const r=rows.get(key(hit))
   if(!r)continue
   count++;total+=hit.count
   const b=document.createElement('button'),caption=document.createElement('small'),excerpt=document.createElement('span')
   b.textContent=(r.archived?'[归档] ':'')+r.name
   caption.textContent=project(r)+' · '+hit.count+' 条匹配'
   textWithMarks(excerpt,hit.excerpt,query)
   b.append(caption,excerpt)
   b.onclick=()=>{
    if(!d?.rows.some(v=>key(v)===key(r)))return
    chosen=key(r);detail();$('drawer').showModal()
    clearChat();$('findText').value=query;$('progressCheck').checked=true;readerTab(true)
   }
   fragment.append(b)
  }
  $('results').append(fragment)
  const elapsed=Math.round(performance.now()-start)
  const info=out.done?(elapsed<1000?elapsed+' 毫秒':(elapsed/1000).toFixed(2)+' 秒'):'已检查 '+out.processed+' / '+out.total
  $('searchStatus').textContent=count+' 个会话 · '+total+' 条匹配 · '+info+(out.skipped?' · '+out.skipped+' 项记录或目录读取不完整':'')+(count?' · 点击查看匹配消息':'')
 }
 try{
  await streamMatches(query,controller.signal,update)
 }catch(err){if(scan===controller&&access)$('searchStatus').textContent=err.name==='Error'?err.message:'检索未完成，请稍后重试'}
 finally{if(scan===controller)stopSearch()}
}
function detailActions(r){
 const bar=document.createElement('div')
 bar.className='rowActions'
 const note=document.createElement('small')
 note.id='actionNote';note.setAttribute('role','status')
 function add(text,fn){
  const b=document.createElement('button');b.className='plain';b.textContent=text;b.onclick=fn;bar.append(b)
  return b
 }
 for(const [prop,label] of [['star','收藏'],['pin','置顶']]){
  add((meta(r)[prop]?'取消':'')+label,()=>{if(!saveMeta(r,{[prop]:!meta(r)[prop]}))note.textContent='浏览器无法保存设置'})
 }
 add('编辑标签',()=>editLabels(r))
 const profile=/^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$/.test(r.resumeProfile||'')?r.resumeProfile:''
 const command='codex '+(profile?'--profile '+profile+' ':'')+'resume '+r.id
 const copy=add('复制恢复命令',async()=>{
  try{await navigator.clipboard.writeText(command);note.textContent='已复制 '+command+'，请在对应的 Codex 环境中使用。'}
  catch{note.textContent=command}
 })
 copy.title=command
 copy.disabled=!/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(r.id)
 const download=add('导出 Markdown',async()=>{
  if(exporting)return
  const controller=exporting=new AbortController()
  try{
   note.textContent='正在整理可见消息…'
   const out=await readWorkspace('export',{root:r.root,id:r.id},AbortSignal.any([controller.signal,AbortSignal.timeout(90000)]))
   if(!access||controller.signal.aborted||chosen!==key(r))return
   const a=document.createElement('a')
   a.href=URL.createObjectURL(new Blob([out.markdown],{type:'text/markdown;charset=utf-8'}))
   a.download='codex-'+r.id+'.md'
   a.click();setTimeout(()=>URL.revokeObjectURL(a.href),20000)
   note.textContent='已导出 '+out.total+' 条消息。'+(out.skipped?'部分记录无法读取。':'')+'分享前请检查敏感信息。'
  }catch(err){if(access)note.textContent='无法导出，请核对本地记录。'}
  finally{if(exporting===controller)exporting=null}
 })
 download.title='导出所有可见消息，含进度。分享前请检查隐私。'
 const tags=document.createElement('p')
 tags.innerHTML=labels(r).map(tagHTML).join('')
 $('details').querySelector('.rowActions').after(tags,bar,note)
}
let batchList=[],batchRunning=false
$('batch').onclick=()=>{
 if(managing||!picked.size)return
 const action=batchAction()
 batchList=d.rows.filter(r=>picked.get(key(r))===r.version&&!blockedReason(r,action))
 if(!batchList.length)return
 $('batchTitle').textContent='确认'+verbs[action]+' '+batchList.length+' 个会话？'
 $('batchNames').textContent=batchList.map((r,i)=>(i+1)+'. '+r.name+' · '+r.client+' · '+project(r)).join('\n')
 $('batchStatus').textContent='将逐条核对并执行，状态发生变化的会话将跳过。'+(action==='archive'?'可在已归档中恢复。':'恢复后不会自动运行。')
 $('batchGo').textContent='确认'+verbs[action]
 $('batchGo').hidden=false;$('batchBack').textContent='取消'
 $('batchBox').showModal()
}
$('batchBack').onclick=()=>$('batchBox').close()
$('batchBox').oncancel=e=>{if(batchRunning)e.preventDefault()}
$('batchBox').onclose=()=>{if($('batchBox').open)return;batchList=[];$('batchNames').replaceChildren();$('batchStatus').replaceChildren();$('batchTitle').replaceChildren()}
$('batchGo').onclick=async()=>{
 if(managing||batchRunning||!batchList.length)return
 const action=batchAction(),targets=batchList.slice(),errors=[]
 let ok=0
 managing=batchRunning=true
 $('batchBack').disabled=$('batchGo').disabled=true
 try{
  for(const [i,r] of targets.entries()){
   if(!access||stopped)break
   $('batchStatus').textContent='正在处理 '+(i+1)+' / '+targets.length
   try{
    const t=await post('prepare',{root:r.root,id:r.id,action,version:r.version})
    if(!access||t.id!==r.id||t.action!==action)throw Error('会话校验失败')
    const result=await post('commit',{id:r.id,action,token:t.token})
    if(!result.ok)throw Error('未确认结果')
    picked.delete(key(r));ok++
   }catch(err){
    errors.push(r.name+' · '+(err.name==='Error'?err.message:'结果未知，请刷新核对'))
    if(err.name!=='Error')break
   }
  }
  if(!access)return
  $('batchTitle').textContent=verbs[action]+'完成 '+ok+' / '+targets.length
  $('batchNames').textContent=errors.join('\n')||'所有选中会话均已处理。'
  $('batchStatus').textContent=errors.length?'请核对未完成的会话。不会自动重试。':''
  $('batchGo').hidden=true;$('batchBack').textContent='关闭'
 }finally{
  managing=batchRunning=false
  $('batchBack').disabled=$('batchGo').disabled=false
  if(access)await load()
 }
}
function clearWorkspace(){
 showAttention(null)
 scan?.abort();exporting?.abort()
 for(const id of ['batchBox','labelBox','searchBox'])$(id).close()
 for(const id of ['healthRows','healthPlot','healthTip','timeline','provider','projects','peak','incidentCount','results','labelList','batchNames','batchStatus','searchStatus'])$(id).replaceChildren()
 picked.clear();visible=[];batchList=[]
 $('labelText').value=$('allText').value=''
}
function selectSessionTab(next,clearFilters=false){
 if(clearFilters)for(const id of ['search','source','projects'])$(id).value=''
 tab=next;page=0;picked.clear();render()
}
function openSessionList(next){
 selectSessionTab(next,true)
 const list=$('sessionList'),banner=$('powerBanner')
 list.querySelector('.scroll').scrollLeft=0
 $('filters').querySelector('.on')?.focus({preventScroll:true})
 list.style.scrollMarginTop=(banner.hidden?14:banner.getBoundingClientRect().height+20)+'px'
 list.scrollIntoView({block:'start',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'})
}
$('clearFilters').onclick=()=>selectSessionTab('全部',true)
$('emptyReset').onclick=()=>selectSessionTab($('clearFilters').hidden?'已归档':'全部',true)
$('emptySearch').onclick=()=>$('openSearch').click()
$('emptyCheck').onclick=()=>$('openSettings').click()
document.addEventListener('keydown',e=>{
 if(!access||!d||stopped||e.defaultPrevented||e.repeat||e.isComposing||e.altKey||e.shiftKey||document.querySelector('dialog[open]'))return
 const field=e.target.closest('input,textarea,select,[contenteditable]')
 if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&(!field||field===$('search'))){
  e.preventDefault();$('openSearch').click()
 }else if(!e.ctrlKey&&!e.metaKey&&e.key==='/'&&!field){
  e.preventDefault();switchPage(false);$('search').focus();$('search').select()
 }
})
$('retryNow').onclick=()=>load()
function sync(s,off=false){$('sync').textContent=s;$('sync').className=off?'off':''}
async function load(activityOnly=false){
 if(loading||stopped||!access)return
 if(managing){scheduleRefresh();return}
 const priorInterval=d?.refreshSeconds
 loading=true
 $('refresh').setAttribute('aria-busy','true')
 $('retryNow').disabled=true
 if(activityOnly!==true)loadUsage()
 try{
 const res=await localRequest('/api/status',{signal:AbortSignal.timeout(15000)});if(!res.ok)throw Error()
 const n=await res.json()
 if(!access||stopped||(activityOnly===true&&paused))return
 if(failedPolls)toast('已重新连接本地服务')
 failedPolls=0
 $('connectionIssue').hidden=true
 if(!changingNotice)desktop=n.tray
 if((n.reviewRevision??0)<reviewRevision)return
 reviewRevision=n.reviewRevision??0
 if(!n.tray?.available&&notify&&d)for(const r of n.rows){
  const old=d.rows.find(x=>key(x)===key(r))
  if(old&&!r.archived&&active(old)&&old.status!==r.status&&['done','failed','quiet','stop','retry','waiting'].includes(r.status)){
   try{new Notification('Codex · '+states[r.status],{body:r.client+' · '+r.id.slice(0,8),tag:r.id})}catch{}
  }
 }
 if(!n.tray?.available&&notify&&d){
  const recovered=n.network?.some(v=>{
   const old=d.network?.find(o=>o.provider===v.provider)?.episodes[0],next=v.episodes[0]
   return old&&!old.recovered&&next?.recovered&&old.start===next.start&&next.recovered>=d.now
  })
  if(recovered)try{new Notification('Codex · 服务恢复',{body:'受影响会话已正常结束',tag:'network-recovery'})}catch{}
 }
 d=n;button();sessionOptions();overview();render();drawHealth();$('warn').hidden=!d.warnings.length;$('warn').textContent=d.warnings.join(' · ')
 $('time').textContent='最近更新 '+stamp(d.now);sync(paused?'已暂停':'监控中',paused)
 }catch{
  if(!access||stopped)return
  if(++failedPolls>=3)return lockPanel('本地服务连接已中断')
  sync('连接中断',true)
  $('connectionIssue').hidden=false
  $('retryInfo').textContent=(d?'当前显示上次记录 · '+stamp(d.now)+' · ':'')+(paused?'刷新已暂停，可手动重试。':'将在 5 秒后重试。')
 }
 finally{loading=false;$('retryNow').disabled=false;$('refresh').removeAttribute('aria-busy');if(access){
  updateSettings()
  if(activityOnly!==true||failedPolls||!poll||d?.refreshSeconds<priorInterval){scheduleRefresh();scheduleUsage()}
  watchActivity()
 }}
}
document.onclick=e=>{
 const act=e.target.closest('[data-action]')
 if(act){const row=d.rows.find(r=>key(r)===act.dataset.target);if(row&&!blockedReason(row,act.dataset.action))ask(row,act.dataset.action);return}
 const btn=e.target.closest('[data-tab]')
 if(btn){
  if(btn.closest('#stats'))openSessionList(btn.dataset.tab)
  else selectSessionTab(btn.dataset.tab)
  return
 }
 const tr=e.target.closest('[data-key]');if(tr){
   const r=visible.find(v=>key(v)===tr.dataset.key)
   if(!r)return
   if(e.target.closest('[data-pick]')){
    if(e.target.checked)picked.set(key(r),r.version)
    else picked.delete(key(r))
    selection();return
   }
   if(e.target.closest('[data-star]')){
    if(!saveMeta(r,{star:!meta(r).star}))toast('浏览器无法保存收藏')
    return
   }
   chosen=tr.dataset.key
   detail()
   $('drawer').showModal()
   if(e.target.closest('.usageCell')){clearChat();readerTab(false)}
   else openReader()
 }
}
$('drawer').onclose=()=>{if($('drawer').open)return;exporting?.abort();chosen='';showAttention(null);clearChat();$('details').replaceChildren()};$('close').onclick=()=>$('drawer').close()
$('prev').onclick=()=>{page--;render()};$('next').onclick=()=>{page++;render()}
$('search').oninput=$('source').onchange=()=>{picked.clear();page=0;render()}
$('refresh').onclick=load
$('pause').onclick=()=>{
 paused=!paused
 $('pause').textContent=paused?'继续刷新':'暂停刷新'
 if(paused){
  clearTimeout(poll)
  stopActivityWatch()
  clearTimeout(usageTimer)
  sync('已暂停',true)
 }else load()
 if(showTokens)drawChart()
}
function button(){
 const el=$('notice'),native=desktop?.available
 const enabled=native?desktop.enabled:notify
 el.disabled=changingNotice||!d&&!desktop
 el.textContent=(enabled?'关闭':'开启')+(native?'后台通知':'网页通知')
 el.title=native?'与托盘同步，关闭网页后仍可收到 Windows 通知':'系统托盘暂不可用，仅在网页打开时通知'
 el.setAttribute('aria-pressed',String(enabled))
}
$('notice').onclick=async()=>{
 if(changingNotice)return
 changingNotice=true;button()
 try{
  if(desktop?.available){
   const res=await localRequest('/api/notifications',{method:'POST',headers:{'X-Monitor':'notifications'},body:desktop.enabled?'off':'on',signal:AbortSignal.timeout(5000)})
   if(!res.ok)throw Error()
   desktop=await res.json()
   toast(desktop.enabled?'后台通知已开启，关闭网页后仍会提醒':'后台通知已关闭')
  }else{
   if(!notify&&(!window.Notification||await Notification.requestPermission()!=='granted'))return toast('浏览器未允许通知')
   notify=!notify;savePreference('notify',notify?'on':'off')
   toast(notify?'仅在页面开启时通知会话状态变化':'已关闭网页通知')
  }
 }catch{if(access)toast('无法更改通知设置，请刷新后重试')}
 finally{changingNotice=false;button()}
}
// Keep cancellation available even when the dashboard is paused.
let powerState=null,powerTimer,powerCode='',powerBusy=false,powerSeq=0,powerPoll=0
function planDescription(o){
 if(!o)return ''
 return ['倒计时 '+duration(o.grace),o.guard?'独立脚本保护已开启':'',
  o.wait?'等待用户满 '+o.wait+' 分钟可跳过':'',o.cutoff?'等待用户最晚至 '+stamp(o.cutoff):'',
  o.wait||o.cutoff?'仅限明确等待输入的请求':'等待用户不限时'].filter(Boolean).join(' · ')
}
function showBlockers(id,items){
 const el=$(id)
 const html=(items||[]).map(b=>{
  const since=b.pendingSince||b.started
  const info=[b.client,b.archived?'已归档':'',since?'持续 '+duration(Math.max(0,Date.now()/1000-since)):'',
   b.status==='waiting'&&!b.canExpire?'需继续核实，不能跳过':''].filter(Boolean)
  return '<article><span class="pill '+esc(b.status)+'">'+esc(states[b.status]||(b.status==='script'?'脚本保护':'待核实'))+'</span><b>'+esc(b.name)+'</b><small>'+esc([b.reason,...info].join(' · '))+'</small></article>'
 }).join('')
 if(el.innerHTML!==html)el.innerHTML=html
}
function displayPlan(s){
 $('powerActivity').hidden=!s.enabled
 const count=s.blockers?.length||0
 $('powerSummary').textContent='关机计划详情'+(count?' · 仍需等待 '+count+' 项':'')
 $('planDescription').textContent=s.enabled?planDescription(s.options):''
 showBlockers('liveBlockers',s.enabled?s.blockers:[])
 const r=s.report
 $('lastPlan').hidden=!r
 if(!r){$('reportBody').replaceChildren();return}
 const state=['已保存关机前快照，提交结果未知','关机请求已提交','关机请求失败'][r.result]||'结果未知'
 const html='<p>'+stamp(r.started)+' — '+stamp(r.finished)+' · '+state+'</p><div class="reportGrid">'+
  [['监控时长',duration(r.finished-r.started)],['正常结束',r.completed],['失败或中断',r.interrupted],['超时跳过',r.skipped],['观测重试',r.retries],['Token 增量',tokenNumber(r.tokens)]].map(([k,v])=>'<div><small>'+k+'</small><b>'+esc(v)+'</b></div>').join('')+
  '</div><small>按本次计划期间发生变化的会话统计，含子代理，取每个会话最后一次结束结果。Token 为本机会话库计数增量，可能存在延迟。'+(r.partial?'部分计数缺失。':'')+(s.reportError?'报告未能写入磁盘。':'')+'此报告无法证明 Windows 已完成关机。</small>'
 if($('reportBody').innerHTML!==html)$('reportBody').innerHTML=html
}
function showPower(s){
 if(!access||s.revision<(powerState?.revision??-1)||(powerState?.dismissed&&powerState.revision===s.revision))return
 powerState=s
 displayPlan(s)
 const countdown=s.enabled&&s.seconds!==null
 $('powerStart').hidden=s.enabled
 $('powerStart').disabled=false
 $('powerBanner').hidden=!s.enabled&&!s.message
 $('powerBanner').dataset.counting=String(countdown)
 $('powerTitle').textContent=!s.enabled?'自动关机未启用':!countdown?'自动关机已启用':s.seconds>0?s.seconds+' 秒后关机':'正在做关机前的最后检查'
 const message=s.message+(countdown?'。出现新任务将停止倒计时。':'')
 if($('powerMessage').textContent!==message)$('powerMessage').textContent=message
 $('powerCancel').textContent=s.enabled?'取消自动关机':'知道了'
 if(s.enabled&&$('powerDialog').open)$('powerDialog').close()
}
async function powerRequest(action,payload={}){
 const res=await localRequest('/api/power/'+action,{method:'POST',headers:{'X-Monitor':'power','Content-Type':'application/json'},body:JSON.stringify(payload),signal:AbortSignal.timeout(15000)})
 const data=await res.json()
 if(!res.ok)throw Error(data.error||'无法确认自动关机状态')
 return data
}
async function pollPower(){
 clearTimeout(powerTimer)
 const id=++powerPoll
 try{
  const r=await localRequest('/api/power',{signal:AbortSignal.timeout(4000)})
  if(!r.ok)throw Error()
  if(id===powerPoll)showPower(await r.json())
 }catch{
  if(access&&powerState?.enabled)$('powerTitle').textContent='无法确认关机状态，请从托盘取消'
 }finally{
  if(access&&id===powerPoll)powerTimer=setTimeout(pollPower,powerState?.enabled?1000:4000)
 }
}
async function preparePower(){
 if(powerBusy||powerState?.enabled)return
 const seq=++powerSeq
 powerCode=''
 $('powerOptions').disabled=true
 $('planCheck').textContent=''
 showBlockers('preparedBlockers',[])
 $('powerConfirm').disabled=true
 $('powerError').hidden=true
 $('powerInfo').textContent='正在核对会话和子代理…'
 try{
  const options={grace:Number($('grace').value),wait:Number($('waitMinutes').value),guard:$('guardScripts').checked,until:$('waitUntil').value}
  const p=await powerRequest('prepare',options)
  if(seq!==powerSeq||!$('powerDialog').open)return
  powerCode=p.token
  $('planCheck').textContent=planDescription(p.options)
  showBlockers('preparedBlockers',p.blockers)
  $('powerInfo').textContent='已检查 '+p.total+' 个会话（含子代理与归档），'+(p.waiting?'仍需等待或核实 '+p.waiting+' 个。':'当前所有会话均已停止工作。')+'正在重连或重试时会继续等待。重试耗尽、失败结束或中断均视为停止工作，关机计划仍然有效。'
  if(p.options?.guard)$('powerInfo').textContent+=' 另有 '+p.blockers.filter(b=>b.status==='script').length+' 个受保护进程。'
  $('powerConfirm').disabled=false
 }catch(e){
  if(seq===powerSeq)$('powerInfo').textContent=e.message
 }finally{if(seq===powerSeq)$('powerOptions').disabled=false}
}
$('powerStart').onclick=()=>{
 if(powerBusy||powerState?.enabled)return
 $('powerAdvanced').open=false
 $('grace').value='60'
 $('waitMinutes').value='0'
 $('guardScripts').checked=false
 $('waitUntil').value=''
 $('powerDialog').showModal()
 preparePower()
}
$('powerOptions').onchange=preparePower
$('waitUntil').oninput=()=>{
 powerCode=''
 $('powerConfirm').disabled=true
}
$('powerDialog').onclose=()=>{if($('powerDialog').open)return;powerSeq++;powerCode='';$('preparedBlockers').replaceChildren()}
$('powerDialog').oncancel=e=>{if(powerBusy)e.preventDefault()}
$('powerBack').onclick=()=>$('powerDialog').close()
$('powerConfirm').onclick=async()=>{
 if(!powerCode||powerBusy||!$('powerDialog').open)return
 powerBusy=true
 $('powerOptions').disabled=true
 $('powerConfirm').disabled=$('powerBack').disabled=true
 try{
  showPower(await powerRequest('confirm',{token:powerCode}))
  $('powerDialog').close()
 }catch(e){
  $('powerError').textContent=e.message+'。请核对面板或托盘状态。'
  $('powerError').hidden=false
 }finally{
  powerBusy=false
  $('powerOptions').disabled=false
  $('powerBack').disabled=false
  if(access)pollPower()
 }
}
$('powerCancel').onclick=async()=>{
 if($('powerCancel').disabled)return
 if(!powerState?.enabled){$('powerBanner').hidden=true;powerState.dismissed=true;return}
 $('powerCancel').disabled=true
 try{
  const s=await powerRequest('cancel')
  showPower(s)
  toast('已取消自动关机')
 }catch{if(access)toast('未能确认取消，请立即从托盘右键菜单取消')}
 finally{$('powerCancel').disabled=false}
}
$('stop').onclick=async()=>{if(!confirm('停止本地监控服务？这会取消自动关机，不会结束 Codex 任务。'))return
 try{const r=await localRequest('/stop',{method:'POST',headers:{'X-Monitor':'stop'}});if(!r.ok)throw Error();notices?.postMessage('stop');serviceStopped()}catch{toast('未能停止，请检查连接')}}

let managing=false, ticket=null, writing=false, sequence=0
const verbs={archive:'归档',unarchive:'恢复',delete:'永久删除'}
function blockedReason(r,action){
 return action==='unarchive'?(r.restoreBlocked??r.blocked):r.blocked
}
function actions(r){
 function btn(action,label){
  const reason=blockedReason(r,action)
  const attrs=reason?'disabled title="'+esc(reason)+'"':''
  return '<button class="plain'+(action==='delete'?' danger':'')+'" data-action="'+action+'" data-target="'+esc(key(r))+'" '+attrs+'>'+label+'</button>'
 }
 const action=r.archived?'unarchive':'archive'
 return btn(action,verbs[action])+btn('delete','删除')
}
async function post(path,payload){
 const res=await localRequest('/api/'+path,{method:'POST',headers:{'X-Monitor':'manage','Content-Type':'application/json'},body:JSON.stringify(payload),signal:AbortSignal.timeout(42000)})
 const data=await res.json()
 if(!res.ok)throw Error(data.error||'操作未完成，请刷新核对。')
 return data
}
function message(s){$('askError').hidden=false;$('askError').textContent=s}
function check(){
 $('apply').disabled=writing||!ticket
}
async function ask(row,action){
 if(managing||stopped)return
 const serial=++sequence
 managing=true;ticket=null
 const del=action==='delete'
 $('askTitle').textContent=verbs[action]+'这条会话？'
 $('hint').textContent=del?'将通过 Codex 永久删除此会话，无法从归档恢复。若只想移出列表，请选择归档。':action==='archive'?'会话将移至「已归档」，可随时从那里恢复。':'会话将移回未归档列表，不会自动继续执行。'
 $('who').textContent=row.name
 $('where').textContent=row.client+' · '+row.home+' · '+row.cwd
 $('identifier').textContent=row.id
 $('askError').hidden=true;$('apply').disabled=true
 $('apply').className=del?'danger':''
 $('apply').textContent='正在核对…'
 $('confirmBox').showModal()
 try{
  const t=await post('prepare',{root:row.root,id:row.id,action,version:row.version})
  if(serial!==sequence)return
  if(t.id!==row.id||t.action!==action)throw Error('会话不匹配，请重新选择。')
  ticket=t
  $('apply').textContent='确认'+verbs[action]
  check()
 }catch(e){if(serial===sequence){message(e.message);$('apply').textContent='不可操作'}}
}
function dismiss(){
 if(writing)return
 sequence++;ticket=null;managing=false;$('confirmBox').close();watchActivity()
}
$('confirmBox').oncancel=e=>{e.preventDefault();dismiss()}
$('cancel').onclick=dismiss
$('apply').onclick=async()=>{
 if(writing||!ticket||$('apply').disabled)return
 writing=true;$('cancel').disabled=true;$('apply').disabled=true;$('apply').textContent='正在处理…'
 const {id,action,token}=ticket
 ticket=null
 try{
  const out=await post('commit',{id,action,token})
  if(!out.ok)throw Error('请刷新核对结果。')
  writing=false;dismiss()
  if($('drawer').open)$('drawer').close()
  toast(action==='archive'?'已归档，可在「已归档」中恢复':action==='delete'?'会话已永久删除':'会话已恢复至「全部」')
  await load()
 }catch(e){
  message(e.name==='TimeoutError'||e.name==='TypeError'?'未能确认操作结果，请刷新核对。不会自动重试。':e.message)
  $('apply').textContent='请重新选择'
 }finally{writing=false;$('cancel').disabled=false}
}
let chatAbort,searchDelay,chatVersion='',earliest=null,readerBusy=false
function clearChat(){
 clearTimeout(searchDelay);chatAbort?.abort();chatAbort=null
 readerBusy=false;chatVersion='';earliest=null
 $('findText').value='';$('messages').replaceChildren();$('summary').textContent=''
 $('earlier').hidden=true;$('chatStatus').hidden=true;$('latest').textContent='回到最新'
}
function openReader(){
 clearChat()
 readerTab(true)
}
function readerTab(chat){
 $('showChat').setAttribute('aria-pressed',String(chat))
 $('showInfo').setAttribute('aria-pressed',String(!chat))
 $('details').hidden=chat;$('chat').hidden=!chat
 if(chat){
  const row=d.rows.find(r=>key(r)===chosen)
  if(row&&chatVersion!==row.version)readChat()
 }
}
function refreshIfUpdated(row){
 if(chatVersion===row.version||readerBusy||!chatVersion||stopped)return
 const box=$('stream')
 if($('findText').value||box.scrollHeight-box.clientHeight-box.scrollTop>65||window.getSelection()?.toString()){
  $('latest').textContent='查看更新 ↓'
 }else readChat('auto')
}
function chatNotice(text){
 $('chatStatus').textContent=text;$('chatStatus').hidden=!text
}
function textWithMarks(node,text,query){
 if(!query){node.textContent=text;return}
 const rx=new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'giu')
 let i=0,found,count=0
 while((found=rx.exec(text))&&count++<500){
  node.append(text.slice(i,found.index))
  const mark=document.createElement('mark')
  mark.textContent=found[0];node.append(mark);i=rx.lastIndex
 }
 node.append(text.slice(i))
}
function bubble(msg,q){
 const el=document.createElement('article')
 el.className='message '+msg.role+(msg.progress?' progress':'')
 const line=document.createElement('div')
 line.className='byline'
 const author=document.createElement('b'),time=document.createElement('time'),copy=document.createElement('button')
 author.textContent=msg.role==='user'?'你':msg.progress?'Codex · 进度':'Codex'
 time.textContent=msg.ts?stamp(msg.ts):''
 copy.textContent='复制'
 copy.onclick=async()=>{
  try{await navigator.clipboard.writeText(msg.text);copy.textContent='已复制'}
  catch{copy.textContent='请手动复制'}
  setTimeout(()=>copy.textContent='复制',1800)
 }
 line.append(author,time,copy)
 const body=document.createElement('div');body.className='bubble'
 const fence=String.fromCharCode(96).repeat(3)
 const pieces=msg.text.split(fence)
 pieces.forEach((part,i)=>{
  const code=i%2===1&&i!==pieces.length-1
  const node=document.createElement(code?'pre':'span')
  textWithMarks(node,code?part.replace(/^[\w+.-]*\r?\n/,'').replace(/\r?\n$/,''):i%2?fence+part:part,q)
  body.append(node)
 })
 el.append(line,body)
 return el
}
async function readChat(mode='latest'){
 const row=d?.rows.find(r=>key(r)===chosen)
 if(!row||!$('drawer').open||stopped)return
 const older=mode==='older',automatic=mode==='auto'
 clearTimeout(searchDelay)
 chatAbort?.abort()
 const ctl=chatAbort=new AbortController()
 readerBusy=true;$('earlier').disabled=true
 const q=$('findText').value.trim()
 const opts={root:row.root,id:row.id,before:older?String(earliest):'',query:q,progress:$('progressCheck').checked?'show':'hide'}
 if(!older&&!automatic){
  $('messages').replaceChildren();$('earlier').hidden=true
  $('summary').textContent='';chatNotice('正在读取本地对话…')
 }
 try{
  const response=await localRequest('/api/history',{method:'POST',headers:{'Content-Type':'application/json','X-Monitor':'history'},body:JSON.stringify(opts),signal:AbortSignal.any([ctl.signal,AbortSignal.timeout(20000)])})
  const out=await response.json()
  if(ctl.signal.aborted||key(row)!==chosen)return
  if(!response.ok)throw Error(out.error||'读取失败，请重试。')
  const box=$('stream'),beforeHeight=box.scrollHeight,prevTop=box.scrollTop
  if(automatic&&(beforeHeight-box.clientHeight-prevTop>65||window.getSelection()?.toString())){
   $('latest').textContent='查看更新 ↓';return
  }
  const frag=document.createDocumentFragment()
  for(const msg of out.messages)frag.append(bubble(msg,q))
  if(older)$('messages').prepend(frag)
  else $('messages').replaceChildren(frag)
  earliest=out.messages[0]?.no??null
  $('earlier').hidden=!out.more
  chatNotice(!out.total?'这条会话还没有可显示的消息。':!out.matched?'没有匹配的消息。':'')
  const shown=$('messages').childElementCount
  $('summary').textContent=(q?'搜索结果 ':'已显示 ')+shown+' / '+out.matched+' 条'+(out.skipped?' · 部分记录无法读取':'')
  $('latest').textContent='回到最新'
  chatVersion=row.version
  box.scrollTop=older?prevTop+box.scrollHeight-beforeHeight:box.scrollHeight
 }catch(e){
  if(ctl.signal.aborted)return
  if(!older)$('messages').replaceChildren()
  $('summary').textContent='读取失败，请刷新'
  chatNotice(e.name==='Error'?e.message:'无法读取记录，请检查本地服务。')
 }finally{
  if(chatAbort===ctl){readerBusy=false;$('earlier').disabled=false}
 }
}
$('showChat').onclick=()=>readerTab(true)
$('showInfo').onclick=()=>readerTab(false)
$('refreshChat').onclick=()=>readChat()
$('progressCheck').onchange=()=>readChat()
$('earlier').onclick=()=>readChat('older')
$('latest').onclick=()=>{$('findText').value='';readChat()}
$('findText').oninput=()=>{
 clearTimeout(searchDelay);chatAbort?.abort();searchDelay=setTimeout(()=>readChat(),270)
}

// Keep credentials scoped to this browser tab, never in query strings or localStorage.
const authName='codex-monitor-session'
let access='',poll,failedPolls=0,notices,activityWait,activityRetry
// The backup contains only explicitly listed preferences and session metadata.
const prefNames=['theme','theme-times','session-sort','usage-channel','chart','chart-period','group','pin-order','language']
const prefKey=k=>'codex-monitor-'+k
const language=location.pathname==='/en/'?'en':'zh'
let backupFault=false,backupRetries=0
let backups=null,saveTimer,settingsBusy=false,backupPending=false,needsReview=false
const note=message=>{$('maintenanceNote').textContent=message}
function settingsDoc(){
 const settings={}
 for(const k of prefNames){
  const value=readPreference(prefKey(k))
  if(value!==null)settings[k]=k==='theme-times'?JSON.parse(value):value
 }
 return {schema:1,settings,library:[...readLibrary()]}
}
async function maintenance(path,body){
 const options={signal:AbortSignal.timeout(14000)}
 if(body!==undefined)Object.assign(options,{method:'POST',headers:{'X-Monitor':'settings','Content-Type':'application/json'},body:JSON.stringify(body)})
 const r=await localRequest('/api/'+path,options)
 if(!r.ok){
  if(r.status===409)throw Error('conflict')
  throw Error(String(r.status))
 }
 const json=await r.json()
 if(!access)throw Error('locked')
 return json
}
function downloadJSON(name,doc){
 const a=document.createElement('a')
 a.download='codex-monitor-'+name+'.json'
 a.href=URL.createObjectURL(new Blob([JSON.stringify(doc)],{type:'application/json'}))
 a.click();setTimeout(()=>URL.revokeObjectURL(a.href),20000)
}
function updateSettings(){
 const c=d?.compatibility||{}
 const formats=[['stateSchema','会话库'],['logSchema','日志库'],['missingLogs','缺失日志'],['unknownEvents','未知事件'],['unreadable','无法读取']]
 const issues=formats.filter(([k])=>c[k]).map(([k,title])=>title+' × '+c[k])
 $('compatStatus').dataset.bad=String(!!issues.length)
 $('compatStatus').textContent='Codex CLI · '+(c.versions?.join(', ')||'版本未上报')+' · '+(issues.join(' · ')||(d?.rows?.length?'未检测到格式异常':'暂无可核对的记录'))
 $('cadence').textContent='定时刷新间隔 '+(d?.refreshSeconds||5)+' 秒 · 会话日志有变化时提前刷新，活跃时每 5 秒、空闲时每 20 秒定时检查。'
 $('backupHint').hidden=!needsReview&&!backupFault
 $('hintText').textContent=backupFault?'本地备份未更新，请检查设置。':'本机有可恢复的设置备份。'
 $('backupStatus').dataset.failed=String(backupFault||needsReview)
 $('buildVersion').textContent=backups?.version||''
 $('backupStatus').textContent=backupFault?'备份写入失败，浏览器中的更改尚未备份。':saveTimer?'等待备份…':!backups?'备份暂不可用':!backups.backup?'暂无备份':
  (backups.recovered?'最新备份损坏，可恢复上一份':needsReview?'本机备份与浏览器不同，已暂停自动覆盖':'已备份到本机')+' · '+backups.backup.library.length+' 条会话标记'
 if(backups?.savedAt)$('backupStatus').textContent+=' · '+stamp(backups.savedAt)
 $('restorePrevious').title=backups?.previousAt?stamp(backups.previousAt):''
 $('restoreBackup').disabled=!backups?.backup
 $('restorePrevious').disabled=!backups?.previous
}
function mergeReviews(doc,shared){
 const reviews=new Map((shared?.library||[]).filter(([,v])=>v.ack).map(([k,v])=>[k,v.ack]))
 const rows=[]
 for(const [k,v] of doc.library){
  const info={...v}
  delete info.ack
  if(reviews.has(k)){info.ack=reviews.get(k);reviews.delete(k)}
  if(info.ack||info.pin||info.star||info.labels?.length)rows.push([k,info])
 }
 for(const [k,ack] of reviews)rows.push([k,{ack}])
 return {...doc,library:rows}
}
function sameSettings(a,b){
 const sorted=x=>JSON.stringify(x,(_,v)=>v&&typeof v==='object'&&!Array.isArray(v)?
  Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])):v)
 return sorted(mergeReviews(a,null))===sorted(mergeReviews(b,null))
}
async function fetchSettings(){
 const state=await maintenance('settings')
 backups=state
 const doc=settingsDoc()
 needsReview=!!(state.recovered||state.backup&&!sameSettings(state.backup,doc))
 updateSettings()
 if(!backupFault&&!state.backup&&(doc.library.length||Object.keys(doc.settings).length))queueBackup()
}
function queueBackup(retry=false){
 if(!access||needsReview)return
 clearTimeout(saveTimer)
 if(retry!==true)backupRetries=0
 saveTimer=setTimeout(()=>{saveTimer=null;saveSettings(false)},retry===true?3000*backupRetries:400)
 updateSettings()
}
window.addEventListener('monitor-pref',queueBackup)
function settingsAction(fn){
 return async()=>{
  if(!access)return
  if(settingsBusy){note('正在处理，请稍候');return}
  settingsBusy=true
  try{note('');await fn()}
  catch(err){
   if(!access)return
   if(err.message==='conflict'){
    needsReview=true
    await fetchSettings().catch(()=>{})
    if(!needsReview){backupFault=false;return}
    note('其他页面已更新备份，请先核对再保存。')
   }else note('操作未完成，请检查文件格式、存储空间或网络连接。')
  }finally{
   settingsBusy=false
   if(access)updateSettings()
   if(backupPending){backupPending=false;queueBackup()}
  }
 }
}
async function persist(doc,replaceReviews=false){
 if(!backups)await fetchSettings()
 const mode=replaceReviews?{replaceReviews:true}:{preferenceRevision:backups.preferenceRevision}
 backups=await maintenance('settings',{revision:backups.revision,backup:doc,...mode})
 needsReview=false;backupFault=false;backupRetries=0
}
async function saveSettings(manual){
 if(!access||(!manual&&needsReview))return
 if(settingsBusy){if(!manual)backupPending=true;return}
 await settingsAction(async()=>{
  try{
   if(!backups)await fetchSettings()
   if(needsReview&&(!manual||!confirm('使用当前浏览器设置覆盖本机备份？')))return
   await persist(settingsDoc())
  }
  catch(e){
   if(access&&e.message!=='conflict'){
    backupFault=true
    if(!['400','403'].includes(e.message)&&++backupRetries<=2)queueBackup(true)
   }
   throw e
  }
  if(manual)note('已保存到本机')
 })()
}
function remapLibrary(entries){
 // Store hashes include the absolute home path. Relink only unambiguous IDs.
 const rows=d?.rows||[],ids=new Map(),used=new Set(entries.map(([k])=>k)),counts=new Map()
 for(const [k] of entries){
  const id=k.split('/')[1]
  counts.set(id,(counts.get(id)||0)+1)
 }
 for(const r of rows)ids.set(r.id,ids.has(r.id)?null:key(r))
 return entries.map(([k,v])=>{
  const id=k.split('/')[1],target=ids.get(id)
  if(counts.get(id)!==1||!target||used.has(target))return [k,v]
  used.add(target)
  return [target,v]
 })
}
async function applySettings(doc,ask=true){
 if(!doc)return
 const checked=await maintenance('settings/validate',doc)
 const mapped=ask?remapLibrary(checked.library):checked.library
 if(ask){
  const keys=new Set((d?.rows||[]).map(key))
  const linked=mapped.filter(([k])=>keys.has(k)).length
  const preview=['当前会话标记 · '+readLibrary().size,'导入会话标记 · '+mapped.length,
   '可关联本机会话 · '+linked,'收藏 · '+mapped.filter(([,v])=>v.star).length+'  /  '+'置顶 · '+mapped.filter(([,v])=>v.pin).length]
  if(!confirm(preview.join('\n')+'\n\n'+'替换当前偏好、收藏、标签和确认记录并刷新页面？不会改变会话、通知权限或关机计划。'))return
 }
 if(!backups)await fetchSettings()
 const values=new Map(prefNames.map(k=>[prefKey(k),checked.settings[k]]))
 values.set(libraryKey,JSON.stringify(mapped))
 const before=new Map([...values.keys()].map(k=>[k,localStorage.getItem(k)]))
 const wasQueued=!!saveTimer
 clearTimeout(saveTimer);saveTimer=null
 try{
  for(const [k,v] of values){
   if(v===undefined)localStorage.removeItem(k)
   else localStorage.setItem(k,typeof v==='string'?v:JSON.stringify(v))
  }
  await persist(settingsDoc(),ask)
 }catch(e){
  for(const [k,v] of before)v===null?localStorage.removeItem(k):localStorage.setItem(k,v)
  if(wasQueued&&e.message!=='conflict')backupPending=true
  throw e
 }
 location.replace(checked.settings.language==='en'?'/en/':'/')
}
$('language').value=language
$('language').onchange=settingsAction(async()=>{
 const value=$('language').value
 $('language').value=language
 if(!backups)await fetchSettings()
 if(needsReview&&!confirm('浏览器与本机备份不同，切换语言将以当前设置更新备份。继续？'))return
 const doc=settingsDoc();doc.settings.language=value
 await applySettings(doc,false)
})
$('openSettings').onclick=$('reviewBackup').onclick=()=>{
 if(!$('settingsBox').open)$('settingsBox').showModal()
 updateSettings()
 if(!settingsBusy&&!saveTimer)settingsAction(fetchSettings)()
}
$('closeSettings').onclick=()=>$('settingsBox').close()
$('saveBackup').onclick=()=>saveSettings(true)
$('restoreBackup').onclick=settingsAction(()=>applySettings(backups?.backup))
$('restorePrevious').onclick=settingsAction(()=>applySettings(backups?.previous))
$('exportSettings').onclick=settingsAction(async()=>{
 const current=await maintenance('settings')
 const doc=current.backup?mergeReviews(settingsDoc(),current.backup):settingsDoc()
 downloadJSON('settings',await maintenance('settings/validate',doc))
})
$('importSettings').onclick=()=>{$('settingsFile').value='';$('settingsFile').click()}
$('settingsFile').onchange=settingsAction(async()=>{
 const file=$('settingsFile').files[0]
 if(!file)return
 if(file.size>2097152){note('配置文件超过 2 MiB');return}
 await applySettings(JSON.parse((await file.text()).replace(/^\uFEFF/,'')))
})
$('diagnostics').onclick=settingsAction(async()=>downloadJSON('diagnostics',await maintenance('diagnostics')))
$('checkUpdate').onclick=settingsAction(async()=>{
 $('releasePage').hidden=true
 $('updateStatus').textContent='正在检查 GitHub…'
 try{
  const info=await maintenance('update',{})
  $('updateStatus').textContent=info.newer?'发现新版本 '+info.latest:'已是最新版本'
  if(info.newer){$('releasePage').href=info.url;$('releasePage').hidden=false}
 }catch{$('updateStatus').textContent='更新检查失败，请稍后再试。'}
})
// Keep the normal resource and usage timers independent from session changes.
function stopActivityWatch(){
 clearTimeout(activityRetry)
 activityWait?.abort()
 activityWait=null
}
async function watchActivity(){
 if(!access||paused||stopped||loading||failedPolls||managing||document.hidden||
    activityWait||!Number.isSafeInteger(d?.activityRevision))return
 clearTimeout(activityRetry)
 const ctl=activityWait=new AbortController()
 const revision=d.activityRevision
 let changed=false,delay=0
 try{
  const res=await localRequest('/api/changes',{
   headers:{'X-Monitor-Revision':String(revision)},
   signal:AbortSignal.any([ctl.signal,AbortSignal.timeout(16000)])
  })
  if(res.status===200)changed=true
  else if(res.status!==204)delay=5000
 }catch{delay=5000}
 if(ctl!==activityWait)return
 activityWait=null
 if(!access||paused||stopped||document.hidden)return
 if(changed&&revision===d?.activityRevision&&!loading&&!managing){
  await load(true)
 }else activityRetry=setTimeout(watchActivity,delay||100)
}
function scheduleRefresh(){
 clearTimeout(poll)
 if(access&&!paused&&!stopped)poll=setTimeout(()=>{poll=null;load()},failedPolls?5000:(d?.refreshSeconds||5)*1000)
}
document.addEventListener('visibilitychange',()=>{
 if(document.hidden){clearTimeout(usageTimer);stopActivityWatch()}
 else if(access&&!paused&&!loading)load()
})
function serviceStopped(){
 stopped=true
 lockPanel('监控服务已停止')
}
try{
 notices=new BroadcastChannel('codex-monitor-events')
 notices.onmessage=e=>{if(e.data==='stop'&&access)serviceStopped()}
}catch{}
function lockPanel(title){
 clearTimeout(memoryTimer)
 memoryDialog.close()
 memoryStatus=null;appRequest++
 $('memoryApps').replaceChildren();showMemoryRank({})
 for(const id of ['memoryState','memoryBefore','memoryAfter','memoryDelta','memoryPreview','memoryCapacity'])$(id).textContent=''
 $('connectionIssue').hidden=true;$('retryInfo').textContent=''
 clearTimeout(saveTimer);clearTimeout(poll);stopActivityWatch()
 $('settingsBox').close();$('settingsFile').value=''
 backups=null;needsReview=false;backupFault=false;backupRetries=0;saveTimer=null
 for(const id of ['backupStatus','updateStatus','compatStatus','maintenanceNote','cadence'])$(id).replaceChildren()
 clearWorkspace()
 for(const id of ['reportBody','liveBlockers','preparedBlockers','powerSummary','planDescription','planCheck'])$(id).replaceChildren()
 $('lastPlan').hidden=$('powerActivity').hidden=true
 clearTimeout(powerTimer)
 $('powerDialog').close()
 powerCode=''
 powerState=null
 $('powerInfo').textContent=''
 $('powerMessage').textContent=''
 $('powerTitle').textContent=''
 $('powerBanner').hidden=true
 document.title='Codex Monitor · 已锁定'
 clearInterval(poll)
 clearUsage()
 clearChart()
 sequence++
 ticket=null
 chosen=''
 access=''
 try{sessionStorage.removeItem(authName)}catch{}
 $('confirmBox').close()
 $('drawer').close()
 clearChat()
 $('search').value=''
 $('toast').hidden=true
 renderClaims()
 for(const id of ['rows','stats','filters','details','who','where','identifier','drawerName','warn','resources','count','time','procs','askError'])$(id).replaceChildren()
 d=null
 desktop=null
 sessionOptions()
 usageOptions()
 document.querySelector('main').hidden=true
 $('controls').hidden=true
 $('locked').hidden=false
 $('lockInfo').hidden=false
 $('lockTitle').textContent=title
 if(window.monitorDesktop)window.chrome?.webview?.postMessage('locked')
}
async function localRequest(path,options={}){
 if(!access)throw Error('请通过本机启动器重新打开面板。')
 const headers=new Headers(options.headers)
 headers.set('X-Monitor-Token',access)
 if(language==='en')headers.set('X-Monitor-Language','en')
 const r=await fetch(path,{...options,headers,mode:'same-origin',redirect:'error',cache:'no-store'})
 if(r.status===401){
  lockPanel('本次访问已失效')
  throw Error('请通过本机启动器重新打开面板。')
 }
 return r
}
async function authenticate(){
 const code=new URLSearchParams(location.hash.slice(1)).get('login')
 if(location.hash)window.history.replaceState(null,'',location.pathname)
 if(code){
  try{
   const r=await fetch('/api/unlock',{method:'POST',headers:{'X-Monitor-Login':code},mode:'same-origin',redirect:'error',cache:'no-store'})
   if(!r.ok)throw Error()
   access=(await r.json()).token
   try{sessionStorage.setItem(authName,access)}catch{}
  }catch{return lockPanel('启动链接已过期或已使用')}
 }else{
  try{access=sessionStorage.getItem(authName)||''}catch{}
 }
 if(!access)return lockPanel('请从本机启动 Codex Monitor')
 // A fresh desktop profile can adopt the existing, validated local backup.
 // Do not overwrite a profile that already has any preferences or marks.
 if(window.monitorDesktop&&readPreference('desktop-initialized')===null){
  try{
   const state=await maintenance('settings')
   if(state.backup&&!state.recovered&&readPreference(libraryKey)===null&&
      prefNames.every(k=>readPreference(prefKey(k))===null)){
    const written=[]
    try{
     for(const k of prefNames){
      const value=state.backup.settings[k]
      if(value===undefined)continue
      localStorage.setItem(prefKey(k),typeof value==='string'?value:JSON.stringify(value))
      written.push(prefKey(k))
     }
     localStorage.setItem(libraryKey,JSON.stringify(state.backup.library))
     written.push(libraryKey)
     localStorage.setItem('desktop-initialized','1')
     if(sessionStorage.getItem(authName)){
      location.replace(state.backup.settings.language==='en'?'/en/':'/')
      return
     }
    }catch(err){for(const key of written)localStorage.removeItem(key);throw err}
   }
   localStorage.setItem('desktop-initialized','1')
  }catch{}
 }
 const preferred=readPreference('codex-monitor-language')
 if(preferred&&preferred!==language&&['en','zh'].includes(preferred)){
  try{if(sessionStorage.getItem(authName)){location.replace(preferred==='en'?'/en/':'/');return}}catch{}
 }
 document.title='Codex Monitor · 本地会话 ('+location.port+')'
 $('locked').hidden=true
 $('controls').hidden=false
 document.querySelector('main').hidden=false
 pollPower()
 button()
 settingsAction(fetchSettings)()
 await load()
}
authenticate()
})
