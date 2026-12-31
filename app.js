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
const states={archived:'已归档',busy:'执行中',tool:'工具运行中',waiting:'等待用户',recent:'近期活动',quiet:'长时间无更新',done:'已完成',retry:'自动重试',failed:'请求失败',offline:'未确认在线',stop:'已中断'}
const tags={task_started:'任务开始',task_complete:'本轮完成',task_failed:'本轮失败',user_message:'收到输入',turn_aborted:'任务中断',error:'错误事件',retrying:'自动重试'}
const fmt=t=>new Date(t*1000).toLocaleTimeString('zh-CN',{hour12:false}),stamp=t=>new Date(t*1000).toLocaleString('zh-CN',{hour12:false})
const active=r=>['busy','recent','retry','quiet','waiting','tool'].includes(r.status)
const needsAttention=r=>!r.archived&&['quiet','retry','failed','waiting'].includes(r.status)
const acknowledged=r=>needsAttention(r)&&meta(r).ack===attentionMarker(r)
const alerting=r=>needsAttention(r)&&!acknowledged(r)
const tabs={'全部':r=>!r.archived,'进行中':active,'需关注':alerting,'有重试':r=>!r.archived&&r.retry.length,'已结束':r=>['done','stop'].includes(r.status),'收藏':r=>!r.archived&&meta(r).star,'已归档':r=>r.archived}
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
 $('stats').innerHTML=[['主会话',all.length,'未归档 · 全部项目','blue'],['进行中',all.filter(active).length,'含重试和长时间无更新','green'],['需关注',all.filter(alerting).length,'等待、异常或无更新','orange'],['自动重试',tries.length,'过去 24 小时 · 次','purple']].map(([label,n,sub,tone],i)=>'<button class="card" data-tab="'+Object.keys(tabs)[i]+'" data-tone="'+tone+'"><span>'+label+'</span><i><svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="'+icons[i]+'"/></svg></i><b>'+n+'</b><small>'+sub+'</small></button>').join('')
 if(!showTokens)drawChart()
 $('procs').textContent=d.processes+' 个 Codex 进程'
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
}
$('dashboardTab').onclick=()=>switchPage(false)
$('networkTab').onclick=()=>switchPage(true)
$('provider').onchange=$('healthPeriod').onchange=drawHealth
function options(select,items){
 if(select.options.length===items.length&&items.every(([v,t],i)=>select.options[i].value===v&&select.options[i].text===t))return
 const old=select.value
 select.replaceChildren(...items.map(([v,t])=>new Option(t,v)))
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

// Persist only user-created metadata in this browser. No message index.
const libraryKey='codex-monitor-library-v1'
function readLibrary(){
 try{return new Map(JSON.parse(readPreference(libraryKey)||'[]'))}catch{return new Map()}
}
let library=readLibrary()
const meta=r=>library.get(key(r))||{}
function attentionMarker(r){
 // One continuous series of retries stays acknowledged across attempts.
 // File revisions and poll times do not identify a new incident.
 let at=r.activity||r.events[0]?.[0]||r.last
 if(r.status==='waiting'&&r.pendingSince)at=r.pendingSince
 if(r.status==='retry'&&r.retry.length){
  let i=r.retry.length-1
  while(i>0&&r.retry[i][0]-r.retry[i-1][0]<=180&&r.retry[i-1][0]>=(r.started||0))i--
  at=r.retry[i][0]
 }
 return [r.status,r.started||0,at].join('/')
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
 if('ack' in patch)overview()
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
$('projects').onchange=$('groupProjects').onchange=()=>{page=0;picked.clear();render()}
$('pinsFirst').onchange=()=>{page=0;render()}
function render(){
 if(!d)return
 options($('projects'),[['','全部项目'],...[...new Set(d.rows.map(project))].sort().map(p=>[p,p])])
 const q=$('search').value.trim().toLowerCase(),src=$('source').value,folder=$('projects').value,group=$('groupProjects').checked
 const rows=d.rows.filter(r=>(!src||r.client===src)&&(!folder||project(r)===folder)&&[r.name,r.cwd,r.model,r.provider,r.id,r.pid,...labels(r).map(l=>l.name)].join(' ').toLowerCase().includes(q))
 $('filters').innerHTML=Object.entries(tabs).map(([t,f])=>'<button data-tab="'+t+'" class="'+(t==tab?'on':'')+'">'+t+' '+rows.filter(f).length+'</button>').join('')
 const filtered=rows.filter(tabs[tab])
 const hasPins=filtered.some(r=>meta(r).pin)
 $('pinOrder').hidden=!hasPins
 const pinsFirst=hasPins&&$('pinsFirst').checked
 const list=orderedSessions(filtered,group,pinsFirst)
 const action=batchAction()
 const allowed=new Map(list.filter(r=>!blockedReason(r,action)).map(r=>[key(r),r.version]))
 for(const [k,v] of picked)if(!allowed.has(k)||allowed.get(k)!==v)picked.delete(k)
 let pages=Math.max(1,Math.ceil(list.length/10));page=Math.min(page,pages-1)
 visible=list.slice(page*10,page*10+10)
 $('rows').innerHTML=visible.map((r,i)=>{
  const title=group&&(!i||project(visible[i-1])!==project(r))?'<tr class="project"><th colspan="8" scope="rowgroup">'+esc(project(r))+'</th></tr>':''
  const check='<input type="checkbox" aria-label="选择 '+esc(r.name)+'" data-pick '+(picked.has(key(r))?'checked ':'')+(allowed.has(key(r))?'':'disabled title="'+esc(blockedReason(r,action))+'"')+'>'
  const star='<button data-star aria-label="收藏" aria-pressed="'+!!meta(r).star+'">'+(meta(r).star?'★':'☆')+'</button>'
  return title+'<tr data-key="'+esc(key(r))+'"><td><div class="rowName">'+check+star+'<em title="'+esc(r.name)+'">'+(meta(r).pin?'↑ ':'')+esc(r.name)+'</em></div><small title="'+esc(r.cwd)+'">'+labels(r).map(tagHTML).join('')+esc(r.cwd.split(/[\\/]/).filter(Boolean).pop()||'—')+'</small></td>'+
   '<td title="'+esc(r.evidence)+'">'+pill(r)+'<small>'+duration(r.elapsed)+'</small></td><td>'+esc(r.client)+'<small>'+(r.pid?'PID '+r.pid:'—')+'</small></td><td>'+esc(r.model)+'<small>'+esc(r.provider)+' · '+esc(r.effort)+'</small></td><td class="usageCell">'+usageCell(key(r))+'</td><td class="num '+(r.retry.length?'warm':'')+'">'+r.retry.length+'</td><td title="'+(r.activity?stamp(r.activity):'未记录')+'">'+(r.activity?age(r.activity):'—')+'</td><td><div class="rowActions"><button class="plain">查看</button>'+actions(r)+'</div></td></tr>'
 }).join('')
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
 button.onclick=()=>{
  if(!saveMeta(r,{ack:done?null:attentionMarker(r)})){
   note.textContent='浏览器无法保存，请允许本地存储后重试。'
  }
 }
}
function detail(){
 const r=d.rows.find(v=>key(v)==chosen)
 if(!r){$('drawer').close();return}
 $('drawerName').textContent=r.name
 showAttention(r)
 if($('drawer').open&&!$('chat').hidden)refreshIfUpdated(r)
 const items=[...r.events.map(([t,k])=>[t,tags[k]]),...r.retry.slice(-12).map(([t,k])=>[t,'自动重试 · '+k])]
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
 $('allText').value=$('search').value.slice(0,120)
 $('searchStatus').textContent='只搜索本机可见消息和进度，检索词和结果不会写入索引。'
 $('searchBox').showModal()
}
$('closeSearch').onclick=()=>$('searchBox').close()
$('searchBox').onclose=()=>{
 if($('searchBox').open)return
 scan?.abort()
 $('allText').value='';$('results').replaceChildren();$('searchStatus').textContent='';$('searchGo').disabled=false
}
$('searchForm').onsubmit=async e=>{
 e.preventDefault()
 const query=$('allText').value.trim()
 if(!query||$('searchGo').disabled)return
 const controller=scan=new AbortController()
 $('results').replaceChildren()
 $('searchStatus').textContent='正在逐条检索本地对话…'
 $('searchGo').disabled=true
 try{
  const out=await readWorkspace('search',{query},AbortSignal.any([controller.signal,AbortSignal.timeout(180000)]))
  if(controller.signal.aborted||!access)return
  const rows=new Map(d.rows.map(r=>[key(r),r]))
  let total=0,count=0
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
   $('results').append(b)
  }
  $('searchStatus').textContent=count+' 个会话 · '+total+' 条匹配'+(out.skipped?' · '+out.skipped+' 项记录或目录读取不完整':'')+' · 点击查看匹配消息'
 }catch(err){if(!controller.signal.aborted&&access)$('searchStatus').textContent=err.name==='Error'?err.message:'检索未完成，请稍后重试'}
 finally{if(scan===controller)$('searchGo').disabled=false}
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
function sync(s,off=false){$('sync').textContent=s;$('sync').className=off?'off':''}
async function load(){
 if(loading||stopped||managing)return;loading=true
 loadUsage()
 try{
 const res=await localRequest('/api/status',{signal:AbortSignal.timeout(15000)});if(!res.ok)throw Error()
 const n=await res.json()
 if(!access||stopped)return
 failedPolls=0
 if(!changingNotice)desktop=n.tray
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
  sync('连接中断',true);$('warn').hidden=false;$('warn').textContent='无法连接本地服务，保留上次结果。请检查 Codex Monitor 是否运行。'}
 finally{loading=false}
}
document.onclick=e=>{
 const act=e.target.closest('[data-action]')
 if(act){const row=d.rows.find(r=>key(r)===act.dataset.target);if(row&&!blockedReason(row,act.dataset.action))ask(row,act.dataset.action);return}
 const btn=e.target.closest('[data-tab]');if(btn){picked.clear();tab=btn.dataset.tab;page=0;if(btn.classList.contains('card')){$('source').value='';$('search').value='';$('projects').value=''}render()}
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
$('refresh').onclick=load;$('pause').onclick=()=>{paused=!paused;$('pause').textContent=paused?'继续刷新':'暂停刷新';if(paused)sync('已暂停',true);else load()}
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
 for(const id of ['rows','claims','stats','filters','details','who','where','identifier','drawerName','warn','resources','count','time','procs','askError'])$(id).replaceChildren()
 d=null
 desktop=null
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
 document.title='Codex Monitor · 本地会话 ('+location.port+')'
 $('locked').hidden=true
 $('controls').hidden=false
 document.querySelector('main').hidden=false
 pollPower()
 button()
 await load()
 if(access)poll=setInterval(()=>{if(!paused)load()},5000)
}
authenticate()
})
