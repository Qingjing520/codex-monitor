const $=x=>document.getElementById(x),esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))

// Resolve the local theme before first paint, even on the locked page.
function readPreference(key){
  try{return localStorage.getItem(key)}catch{return null}
}
function savePreference(key,value){
  try{localStorage.setItem(key,value)}catch{}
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
    if(root.dataset.theme!==effective)root.dataset.theme=effective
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
const states={archived:'已归档',busy:'执行中',recent:'近期活动',quiet:'长时间无更新',done:'本轮完成',retry:'重试中',failed:'请求异常',offline:'未确认在线',stop:'已中断'}
const tags={task_started:'任务开始',task_complete:'本轮完成',user_message:'收到输入',turn_aborted:'任务中断',error:'错误事件'}
const fmt=t=>new Date(t*1000).toLocaleTimeString('zh-CN',{hour12:false}),stamp=t=>new Date(t*1000).toLocaleString('zh-CN',{hour12:false})
const active=r=>['busy','recent','retry','quiet'].includes(r.status),alerting=r=>['quiet','retry','failed'].includes(r.status)
const tabs={'全部':r=>!r.archived,'进行中':active,'需关注':alerting,'有重试':r=>!r.archived&&r.retry.length,'已结束':r=>['done','stop'].includes(r.status),'已归档':r=>r.archived}
let d,tab='全部',page=0,chosen='',paused=false,loading=false,timer,stopped=false
let notify=readPreference('notify')==='on'&&window.Notification?.permission==='granted'
function toast(s){$('toast').textContent=s;$('toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('toast').hidden=true,4500)}
const pill=r=>'<span class="pill '+r.status+'">'+states[r.status]+'</span>'
const age=t=>{let n=Math.max(0,d.now-t);return n<60?n+' 秒前':n<3600?Math.floor(n/60)+' 分钟前':n<86400?Math.floor(n/3600)+' 小时前':Math.floor(n/86400)+' 天前'}
const key=r=>r.root+'/'+r.id
const icons=['M4 5h16v12H4z M8 21h8 M12 17v4','M3 12h4l3-8 4 16 3-8h4','M12 3L2 21h20z M12 10v4 M12 17v.3','M4 9a8 8 0 1 1 1 9 M4 3v6h6']
// Usage scans run separately from the status poll so a cold cache cannot delay history.
const tokenFormat=new Intl.NumberFormat('en-US')
const tokenNumber=n=>Number.isSafeInteger(n)&&n>=0?tokenFormat.format(n):'—'
const periods=[['day','近 24 小时'],['week','近 7 天'],['year','近 365 天']]
const metrics=[['total','总计'],['input','输入'],['cached','其中缓存输入'],['output','输出'],['reasoning','其中推理输出']]
let usageData=null,usageRequest=null,usageError=false
const channelKey='codex-monitor-usage-channel'
const channelNames={all:'全部',cli:'CLI',app:'App',ide:'IDE',other:'未识别'}
const channelTitles={all:'全部会话',cli:'Codex 命令行',app:'Codex 桌面应用',ide:'编辑器或 IDE 集成'}
const channelOrder=['cli','app','ide']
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
  if(showTokens){hideTip();drawChart()}
}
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
async function loadUsage(){
  if(usageRequest||!access||stopped)return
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
  }finally{usageRequest=null}
  usageOverview()
  if(showTokens)drawChart()
  for(const tr of $('rows').querySelectorAll('[data-key]')){
    const cell=tr.querySelector('.usageCell')
    const html=usageCell(tr.dataset.key)
    if(cell&&cell.innerHTML!==html)cell.innerHTML=html
  }
  if(chosen&&$('usageDetail'))$('usageDetail').innerHTML=usageDetail(chosen)
}
function clearUsage(){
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
let tokenPeriod=['1','6','24','7d'].includes(savedPeriod)?savedPeriod:'24',retryPeriod='24'
let columns=[],activeBar=null
const dailyOption=new Option('近 7 天','7d')
const dayLabel=t=>{
  const date=new Date(t*1000)
  return (date.getMonth()+1)+'/'+date.getDate()
}
const clockRange=(start,end)=>dayLabel(start)+' '+fmt(start)+' – '+
  (dayLabel(start)===dayLabel(end)?'':dayLabel(end)+' ')+fmt(end)
const sum=values=>values.reduce((a,b)=>a+b,0)
const retryLabels=['502','503','其他']
const retryColors=['var(--chart-blue)','var(--chart-orange)','var(--chart-other)']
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
  tip.innerHTML='<time>'+esc(column.time)+'</time>'+column.lines.map(([label,n,cls])=>
    '<div class="'+(cls||'')+'"><span>'+label+'</span><b>'+tokenNumber(n)+'</b></div>').join('')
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

function clearChart(message=''){
  hideTip()
  columns=[]
  for(const id of ['chart','scale','legend','axis'])$(id).replaceChildren()
  $('chartNote').textContent=message
  $('chartNote').hidden=!message
}
function drawChart(){
  const report=showTokens?usageView():d
  const daily=period.value==='7d'
  const bins=showTokens?report?.trend?.[period.value]:null
  if(!report)return clearChart(showTokens&&usageError?'暂时无法读取用量':'正在读取记录…')
  if(showTokens&&(!bins||report.sessions===report.missing))return clearChart('暂无可按时间统计的用量记录')
  $('chartNote').hidden=true
  const count=daily?7:36
  const seconds=daily?0:Number(period.value)*3600
  const start=report.now-seconds,step=seconds/count
  const colors=showTokens?['var(--meter-green)']:retryColors
  if(showTokens){
    columns=bins.map((b,i)=>({
      time:daily?dayLabel(b.start)+(i===count-1?' · 今天截至 '+fmt(report.now):' · 全天'):
        clockRange(start+step*i,start+step*(i+1)),
      total:b.total,parts:[b.total],
      lines:[['Token 总计',b.total,'tipTotal'],['输入',b.input],['其中缓存输入',b.cached,'part'],
        ['输出',b.output],['其中推理输出',b.reasoning,'part'],['其中子代理',b.agent]]
    }))
    const hint=daily?'按自然日 · 含今天':step===100?'每柱 1 分 40 秒':'每柱 '+step/60+' 分钟'
    $('legend').innerHTML=legendItem(colors[0],channelNames[usageChannel]+'总计',sum(bins.map(b=>b.total)))+'<span>'+hint+'</span>'
  }else{
    const retries=Array.from({length:count},()=>[0,0,0])
    for(const row of report.rows){
      if(row.archived)continue
      for(const [at,code] of row.retry){
        if(at<start||at>report.now)continue
        const index=Math.min(count-1,Math.floor((at-start)/step))
        retries[index][code==='502'?0:code==='503'?1:2]++
      }
    }
    columns=retries.map((parts,i)=>({
      time:clockRange(start+step*i,start+step*(i+1)),total:sum(parts),parts,
      lines:[['重试总次数',sum(parts),'tipTotal'],...retryLabels.map((l,j)=>[l,parts[j]])]
    }))
    $('legend').innerHTML=retryLabels.map((label,j)=>legendItem(colors[j],label,sum(retries.map(b=>b[j])))).join('')
  }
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
  columns.forEach(({time,parts,lines},i)=>{
    const bar=chart.children[i]
    bar.setAttribute('aria-label',time+'，'+lines.map(([k,n])=>k+' '+tokenNumber(n)).join('，'))
    bar.innerHTML=parts.map((n,k)=>n?'<i style="height:'+n/max*100+'%;background:'+colors[k]+'"></i>':'').join('')
  })
  if(activeBar)showTip(activeBar)
}
function setChart(tokens){
  hideTip()
  showTokens=tokens
  $('tokenMode').setAttribute('aria-pressed',String(tokens))
  $('retryMode').setAttribute('aria-pressed',String(!tokens))
  if(tokens)period.append(dailyOption)
  else dailyOption.remove()
  period.value=tokens?tokenPeriod:retryPeriod
  if(d||usageData)drawChart()
}
$('retryMode').onclick=()=>{savePreference(chartPref,'retry');setChart(false)}
$('tokenMode').onclick=()=>{savePreference(chartPref,'tokens');setChart(true)}
period.onchange=()=>{
  hideTip()
  if(showTokens){
    tokenPeriod=period.value
    savePreference(chartPref+'-period',tokenPeriod)
  }else retryPeriod=period.value
  drawChart()
}
setChart(showTokens)

function overview(){
 $('collab').textContent='跨端协作 · '+d.claims.length+' 项认领'
 $('claims').innerHTML=d.claims.map(c=>'<p class="between"><span style="overflow-wrap:anywhere">'+esc(c.owner)+' · '+esc(c.task)+'</span><small>'+esc(c.project)+' · '+c.count+' 个路径 · '+esc(c.start)+'</small></p>').join('')

 const all=d.rows.filter(r=>!r.archived),tries=all.flatMap(r=>r.retry)
 $('stats').innerHTML=[['主会话',all.length,'未归档 · 全部项目','blue'],['进行中',all.filter(active).length,'含重试和长时间无更新','green'],['需关注',all.filter(alerting).length,'异常、重试或无更新','orange'],['自动重试',tries.length,'过去 24 小时 · 次','purple']].map(([label,n,sub,tone],i)=>'<button class="card" data-tab="'+Object.keys(tabs)[i]+'" data-tone="'+tone+'"><span>'+label+'</span><i><svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="'+icons[i]+'"/></svg></i><b>'+n+'</b><small>'+sub+'</small></button>').join('')
 if(!showTokens)drawChart()
 $('procs').textContent=d.processes+' 个 Codex 进程'
 const g=d.gpu
 $('resources').innerHTML=[['CPU',d.cpu],['内存',d.ram],['GPU 0',g?.[0]],['显存',g?g[1]/g[2]*100:null,g?(g[1]/1024).toFixed(1)+' / '+(g[2]/1024).toFixed(1)+' GB':null]].map(([label,n,txt],i)=>'<div class="meter"><div class="between"><small>'+label+'</small><b>'+(txt??(n==null?'不可用':Math.round(n)+'%'))+'</b></div><div class="track"><div style="width:'+(n||0)+'%;background:'+(n>90?'var(--chart-orange)':['var(--chart-blue)','var(--meter-blue)','var(--meter-green)','var(--meter-mint)'][i])+'"></div></div></div>').join('')
}
function render(){
 if(!d)return
 const q=$('search').value.trim().toLowerCase(),src=$('source').value
 const rows=d.rows.filter(r=>(!src||r.client===src)&&[r.name,r.cwd,r.model,r.provider,r.id,r.pid].join(' ').toLowerCase().includes(q))
 $('filters').innerHTML=Object.entries(tabs).map(([t,f])=>'<button data-tab="'+t+'" class="'+(t==tab?'on':'')+'">'+t+' '+rows.filter(f).length+'</button>').join('')
 const list=rows.filter(tabs[tab]).sort((a,b)=>tab==='已归档'?(b.archivedAt||b.last)-(a.archivedAt||a.last):Number(active(b))-Number(active(a))||b.last-a.last)
 let pages=Math.max(1,Math.ceil(list.length/10));page=Math.min(page,pages-1)
 $('rows').innerHTML=list.slice(page*10,page*10+10).map(r=>'<tr data-key="'+esc(key(r))+'"><td><em>'+esc(r.name)+'</em><small title="'+esc(r.cwd)+'">'+esc(r.cwd.split(/[\\/]/).filter(Boolean).pop()||'—')+'</small></td><td>'+pill(r)+'</td><td>'+esc(r.client)+'<small>'+(r.pid?'PID '+r.pid:'—')+'</small></td><td>'+esc(r.model)+'<small>'+esc(r.provider)+' · '+esc(r.effort)+'</small></td><td class="usageCell">'+usageCell(key(r))+'</td><td class="num '+(r.retry.length?'warm':'')+'">'+r.retry.length+'</td><td title="'+stamp(r.last)+'">'+age(r.last)+'</td><td><div class="rowActions"><button class="plain">查看</button>'+actions(r)+'</div></td></tr>').join('')
 $('count').textContent='共 '+list.length+' 个会话 · '+(tab==='已归档'?'按归档时间排序':'未归档，进行中的会话优先')
 $('page').textContent=page+1+' / '+pages;$('prev').disabled=!page;$('next').disabled=page+1>=pages;$('empty').hidden=!!list.length
 if(chosen)detail()
}
function detail(){
 const r=d.rows.find(v=>key(v)==chosen)
 if(!r){$('drawer').close();return}
 $('drawerName').textContent=r.name
 if($('drawer').open&&!$('chat').hidden)refreshIfUpdated(r)
 const items=[...r.events.map(([t,k])=>[t,tags[k]]),...r.retry.slice(-12).map(([t,k])=>[t,'自动重试 · '+k])]
 if(r.failed)items.push([r.failed,'请求失败'])
 $('details').innerHTML='<h2>'+esc(r.name)+'</h2>'+pill(r)+'<div id="usageDetail">'+usageDetail(key(r))+'</div><section>'+[['项目目录',r.cwd],['模型',r.model+' · '+r.effort],['服务商 / 来源',r.provider+' / '+r.client+' · '+r.home],['关联进程',r.pid||'未匹配到在线进程'],['最近活动',stamp(r.last)],['会话 ID',r.id]].map(([k,v])=>'<div><small>'+k+'</small>'+esc(v)+'</div>').join('')+'</section><div class="rowActions"><button id="copy">复制会话 ID</button>'+actions(r)+'</div>'+(r.blocked?'<p class="muted">'+esc(r.blocked)+'</p>':'')+'<h2>近期事件</h2>'+items.sort((a,b)=>b[0]-a[0]).map(([t,l])=>'<p class="between"><small>'+stamp(t)+'</small>'+esc(l)+'</p>').join('')+'<p class="muted">只列近期任务标记与最近 12 条重试。日志超过 3 分钟无更新时，任务可能仍在运行。重试次数不等于独立故障次数。</p>'
 $('copy').onclick=async()=>{try{await navigator.clipboard.writeText(r.id);$('copy').textContent='已复制'}catch{$('copy').textContent='请手动复制上方 ID'}}
}
function sync(s,off=false){$('sync').textContent=s;$('sync').className=off?'off':''}
async function load(){
 if(loading||stopped||managing)return;loading=true
 loadUsage()
 try{
 const res=await localRequest('/api/status',{signal:AbortSignal.timeout(15000)});if(!res.ok)throw Error()
 const n=await res.json()
 if(!access||stopped)return
 failedPolls=0
 if(notify&&d)for(const r of n.rows){
  const old=d.rows.find(x=>key(x)===key(r))
  if(old&&!r.archived&&active(old)&&old.status!==r.status&&['done','failed','quiet','stop','retry'].includes(r.status)){
   try{new Notification('Codex · '+states[r.status],{body:r.client+' · '+r.id.slice(0,8),tag:r.id})}catch{}
  }
 }
 d=n;sessionOptions();overview();render();$('warn').hidden=!d.warnings.length;$('warn').textContent=d.warnings.join(' · ')
 $('time').textContent='最近更新 '+stamp(d.now);sync(paused?'已暂停':'监控中',paused)
 }catch{
  if(!access||stopped)return
  if(++failedPolls>=3)return lockPanel('本地服务连接已中断')
  sync('连接中断',true);$('warn').hidden=false;$('warn').textContent='无法连接本地服务，保留上次结果。请检查 Codex Monitor 是否运行。'}
 finally{loading=false}
}
document.onclick=e=>{
 const act=e.target.closest('[data-action]')
 if(act){const row=d.rows.find(r=>key(r)===act.dataset.target);if(row&&!blockedReason(row,act.dataset.action))ask(row,act.dataset.action);return}
 const btn=e.target.closest('[data-tab]');if(btn){tab=btn.dataset.tab;page=0;if(btn.classList.contains('card')){$('source').value='';$('search').value=''}render()}
 const tr=e.target.closest('[data-key]');if(tr){
   chosen=tr.dataset.key
   detail()
   $('drawer').showModal()
   if(e.target.closest('.usageCell')){clearChat();readerTab(false)}
   else openReader()
 }
}
$('drawer').onclose=()=>{chosen='';clearChat();$('details').replaceChildren()};$('close').onclick=()=>$('drawer').close()
$('prev').onclick=()=>{page--;render()};$('next').onclick=()=>{page++;render()}
$('search').oninput=$('source').onchange=()=>{page=0;render()}
$('refresh').onclick=load;$('pause').onclick=()=>{paused=!paused;$('pause').textContent=paused?'继续刷新':'暂停刷新';if(paused)sync('已暂停',true);else load()}
function button(){$('notice').textContent=notify?'关闭通知':'开启通知'}
$('notice').onclick=async()=>{if(!notify&&(!window.Notification||await Notification.requestPermission()!=='granted'))return toast('浏览器未允许通知');notify=!notify;savePreference('notify',notify?'on':'off');button();toast(notify?'页面开启时通知会话状态变化':'已关闭通知')}
$('stop').onclick=async()=>{if(!confirm('停止本地监控服务？不会结束 Codex 任务。'))return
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
 sequence++;ticket=null;managing=false;$('confirmBox').close()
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
let access='',poll,failedPolls=0,notices
function serviceStopped(){
 stopped=true
 lockPanel('监控服务已停止')
}
try{
 notices=new BroadcastChannel('codex-monitor-events')
 notices.onmessage=e=>{if(e.data==='stop'&&access)serviceStopped()}
}catch{}
function lockPanel(title){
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
 for(const id of ['rows','claims','stats','filters','details','who','where','identifier','drawerName','warn','resources','count','time','procs','askError'])$(id).replaceChildren()
 d=null
 sessionOptions()
 usageOptions()
 document.querySelector('main').hidden=true
 $('controls').hidden=true
 $('locked').hidden=false
 $('lockInfo').hidden=false
 $('lockTitle').textContent=title
}
async function localRequest(path,options={}){
 if(!access)throw Error('请通过本机启动器重新打开面板。')
 const headers=new Headers(options.headers)
 headers.set('X-Monitor-Token',access)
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
 $('locked').hidden=true
 $('controls').hidden=false
 document.querySelector('main').hidden=false
 button()
 await load()
 if(access)poll=setInterval(()=>{if(!paused)load()},5000)
}
authenticate()
})
