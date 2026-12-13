'use strict'

const { assets, ids, horizons, parseQuotes, parseModel, readForecast, session, nextFetch, displayCall,
        probability, clock, shortDay, chinaDay } = Market
const $ = selector => document.querySelector(selector)
const send = message => window.webkit.messageHandlers.market.postMessage(message)
const instruments = ids.filter(id=>assets[id].symbol)
const rows = {}, mini = {}, indices = {}, tabs = {}
const data = {quotes:{}}
const feeds = {quotes:{}, markets:{}, forecast:{}}
let mode = 'hidden', selected = 'gold', horizon = 'day'
let lastPaint = 0, interval, nextManual = 0, layout = ''
const formatters = [2,3].map(digits => new Intl.NumberFormat('en-US', {
  minimumFractionDigits:digits, maximumFractionDigits:digits,
}))
const price = (id, n) => Number.isFinite(n) ? formatters[assets[id].digits===3 ? 1 : 0].format(n) : '—'
const stamp = ms => shortDay(chinaDay(ms))+' '+clock(ms)
const pct = n => !Number.isFinite(n) ? '—' : (n>0 ? '+' : n<0 ? '−' : '')+Math.abs(n).toFixed(2)+'%'
function color(node,n) {
  node.classList.toggle('rise', n>0)
  node.classList.toggle('fall', n<0)
}
function copy(template, parent) {
  const child=$('#'+template).content.firstElementChild.cloneNode(true)
  $(parent).append(child)
  return child
}

for (const [key, title] of Object.entries(horizons)) {
  const button=document.createElement('button')
  button.textContent=title
  button.title=({day:'最近完整日线到下一交易日',week:'最近完整周线到下一周收盘',
    today:'北京时间 09:00 发布',tomorrow:'北京时间 14:30 发布，休市顺延',
    next_monday:'下周首个交易日的单日预测',next_friday:'下周最后交易日的单日预测',
    next_week:'下周一整周相对本周末的涨跌'})[key]
  button.onclick=()=>{ horizon=key; render() }
  $('#periods').append(button)
  tabs[key]=button
}
for (const id of ['gold','ndx']) {
  const button=copy('ticker','#mini-list')
  button.querySelector('b').textContent=assets[id].name
  button.onclick=()=>{ selected=id; horizon='day'; send('expand') }
  mini[id]=button
}
for (const id of instruments) {
  const button=copy('instrument','#list')
  button.querySelector('.name').textContent=id==='ndx' ? '纳指 100' : assets[id].name
  button.onclick=()=>{ selected=id; render() }
  rows[id]=button
}
for (const id of ['szse','csi300']) {
  const node=copy('index','#indices')
  node.querySelector('span').textContent=assets[id].name
  indices[id]=node
}
for (const button of document.querySelectorAll('[data-command]')) {
  button.onclick=()=>button.dataset.command==='refresh' ? poll(true) : send(button.dataset.command)
}
document.addEventListener('keydown', event=>{
  if (event.key==='Escape') send(mode==='open' ? 'collapse' : 'hide')
})
document.addEventListener('contextmenu', event=>event.preventDefault())

function quoteState(id, now) {
  const today=data.forecast?.assets?.[id]?.forecasts?.today
  const closed=today?.status==='closed' && today.requested_date===chinaDay(now)
  if (feeds.quotes.error || feeds.quotes.missing?.includes(id)) return data.quotes[id] ? '缓存' : '暂无'
  return session(id, data.quotes[id], now, closed)
}
function quoteTitle(id, now) {
  const q=data.quotes[id], item=assets[id]
  if (!q) return item.long+'行情暂缺'
  return item.long+' · '+quoteState(id,now)+'　'+price(id,q.price)+' '+(item.unit||'点')+
    '　昨收 '+price(id,q.prev)+'\n新浪行情 · '+chinaDay(q.at)+' '+clock(q.at)+' 北京时间'
}
function unavailable(row) {
  if (row.status==='closed') return '休市'
  if (row.status==='scheduled') return clock(row.due)+' 发布'
  return (feeds[horizon==='day' || horizon==='week' ? 'markets':'forecast'].busy ? '读取中' : '暂缺')
}
function renderMini(now) {
  for (const [id,button] of Object.entries(mini)) {
    const quote=data.quotes[id], row=readForecast(data,id,'day',now)
    const state=quoteState(id,now)
    const tag=button.querySelector('.tag')
    tag.textContent=({休市:'休',延时:'迟',午休:'午',缓存:'旧',暂无:'',盘中:''})[state]
    tag.classList.toggle('slow',state==='缓存'||state==='延时')
    const change=button.querySelector('strong'), prediction=button.querySelector('.prediction')
    change.textContent=pct(quote?.change)
    change.classList.toggle('wide',change.textContent.length>6)
    color(change,quote?.change)
    prediction.textContent=row.status==='ready'
      ? (row.p_up===0.5 ? '涨跌各 50%' : (row.p_up>0.5 ? '上涨概率 ' : '下跌概率 ')+probability(Math.max(row.p_up,row.p_down)))
      : '日预测 —'
    color(prediction,row.p_up-.5)
    button.title=quoteTitle(id,now)+(row.status==='ready'
      ? '\n日线预测 · '+row.target+' '+displayCall(row)+'，预计 '+pct(row.move?.expected_pct)
      : '\n日线预测暂缺')+'\n点击展开'
    button.setAttribute('aria-label',button.title)
  }
}
function renderDetail(now) {
  const row=readForecast(data,selected,horizon,now)
  const q=data.quotes[selected], item=assets[selected], ready=row.status==='ready'
  $('#name').textContent=item.long+(item.unit ? ' · '+item.unit : '')
  $('#stamp').textContent='新浪'+(q ? ' · '+stamp(q.at)+' '+quoteState(selected,now) : ' · 行情暂缺')
  $('#stamp').title=quoteTitle(selected,now)
  $('#target').textContent=ready
    ? shortDay(row.comparison_date||row.as_of)+' → '+shortDay(row.target)+(row.calendar_provisional ? ' · 暂定' : '')
    : horizons[horizon]+'预测'
  $('#probabilities').hidden=!ready
  $('#note').hidden=ready
  $('#model-time').textContent=ready ? 'Digital · '+stamp(Date.parse(row.generated_at))+(row.refresh_pending?' 待更新':' 预测') : '时间均为北京时间'
  $('#model-time').title=ready ? '北京时间 · '+(row.refresh_pending?'等待新收盘数据 · ':'')+
    '预测于 '+new Date(row.generated_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}) : ''
  if (!ready) {
    $('#note').textContent=({closed:'今日休市，切换至日线可查看下一交易日预测。',scheduled:'本期将在北京时间 '+(row.due ? clock(row.due) : '')+' 发布。'+(row.target?'目标交易日 '+shortDay(row.target)+'。':''),
      unavailable:'本期暂无可用预测，可稍后刷新或切换其他周期。'})[row.status]
    return
  }
  $('#up').textContent='上涨 '+probability(row.p_up)
  $('#down').textContent='下跌 '+probability(row.p_down)
  $('.bar i').style.transform='scaleX('+row.p_up+')'
  const m=row.move
  $('#expectation').textContent=Number.isFinite(m?.expected_close)
    ? '预计收盘 '+price(selected,m.expected_close) : '预计涨跌 '+pct(m?.expected_pct)
  $('#interval').textContent=Number.isFinite(m?.p10_pct) && Number.isFinite(m?.p90_pct)
    ? '区间 '+pct(m.p10_pct)+' 至 '+pct(m.p90_pct) : ''
  $('#interval').title='预计涨跌幅的第 10 至第 90 百分位'
  const risk=row.risk
  $('#risk').hidden=!Number.isFinite(risk?.probability_abs_move_ge_2pct)
  if (!$('#risk').hidden) {
    $('#risk').textContent='波动 ≥ 2% 概率 '+probability(risk.probability_abs_move_ge_2pct)+
      '　情绪 '+(risk.emotion_level??'—')+'　VIX '+(Number.isFinite(risk.vix?.value) ? risk.vix.value.toFixed(2):'—')
  }
}
function render() {
  if (mode==='hidden') return
  const now=Date.now()
  lastPaint=now
  renderMini(now)
  if (mode==='mini') return
  const hasWeek=!!data.forecast?.assets?.gold?.forecasts?.next_week
  tabs.next_week.hidden=!hasWeek
  if (!hasWeek && horizon==='next_week') horizon='week'
  for (const [key,b] of Object.entries(tabs)) b.setAttribute('aria-pressed',String(key===horizon))
  const hasDividend=!!data.forecast?.assets?.dividend || data.markets?.forecasts.some(r=>r.asset==='dividend')
  rows.dividend.hidden=!hasDividend
  if (rows[selected].hidden) selected='gold'
  const onlyPrices=!instruments.some(id=>readForecast(data,id,horizon,now).status==='ready')
  $('.labels span:nth-child(4)').textContent=onlyPrices ? '昨收' : '预测概率'
  $('.labels span:nth-child(5)').textContent=onlyPrices ? '报价时间' : '预计涨跌'
  for (const [id,button] of Object.entries(rows)) {
    const q=data.quotes[id], row=readForecast(data,id,horizon,now)
    const change=button.querySelector('.change'), prediction=button.querySelector('.prediction')
    const estimate=button.querySelector('.estimate'), shown=row.status==='ready'
    button.setAttribute('aria-pressed',String(selected===id))
    button.title=quoteTitle(id,now)+(shown ? '\n目标日 '+row.target+' · '+displayCall(row) : '')
    button.querySelector('.price').textContent=price(id,q?.price)
    change.textContent=pct(q?.change)
    color(change,q?.change)
    prediction.classList.toggle('pending',!onlyPrices && !shown)
    prediction.classList.toggle('reference',onlyPrices)
    prediction.textContent=onlyPrices ? price(id,q?.prev) : shown ? displayCall(row) : unavailable(row)
    color(prediction,row.p_up-.5)
    estimate.hidden=!onlyPrices && !shown
    estimate.textContent=onlyPrices ? (q ? clock(q.at) : '—') : pct(row.move?.expected_pct)
    estimate.classList.toggle('reference',onlyPrices)
    color(estimate,row.move?.expected_pct)
  }
  for (const [id,node] of Object.entries(indices)) {
    const q=data.quotes[id]
    node.querySelector('b').textContent=price(id,q?.price)
    node.querySelector('strong').textContent=pct(q?.change)
    color(node.querySelector('strong'),q?.change)
    node.title=quoteTitle(id,now)
  }
  const states=ids.map(id=>quoteState(id,now))
  const anyError=Object.values(feeds).some(feed=>feed.error)
  const state=$('#market-status')
  state.classList.toggle('slow',anyError || states.includes('延时'))
  state.textContent=anyError ? (feeds.quotes.error ? '行情更新失败' : '预测更新失败') :
    !feeds.quotes.at ? '读取中' : states.includes('缓存') || states.includes('暂无') ? '部分行情暂缺' :
    states.includes('延时') ? '部分行情延时' : states.includes('盘中') ? '更新 '+clock(feeds.quotes.at) : '休市 · 最近报价'
  state.title='北京时间 · 新浪行情可能延迟，点击标的可查看该笔报价的时间'
  const busy=Object.values(feeds).some(f=>f.busy)
  $('#refresh-button').setAttribute('aria-busy',String(busy))
  $('#refresh-button').disabled=busy || now<nextManual
  renderDetail(now)
  const withRisk=!$('#risk').hidden && !$('#probabilities').hidden
  const height=540+(hasDividend?37:0)+(withRisk?24:0)
  if (height!==layout) { layout=height; send('height:'+height) }
}

function poll(force=false) {
  if (mode==='hidden') return
  const now=Date.now()
  if (force && now<nextManual) return
  if (force) nextManual=now+5500
  let dirty=false
  for (const [name,feed] of Object.entries(feeds)) {
    if (feed.busy || now<feed.blockedUntil || (!force && now<feed.next)) continue
    feed.busy=true
    dirty=true
    send('load:'+name)
  }
  if (dirty || now-lastPaint>=5000 || ($('#refresh-button').disabled && now>=nextManual)) render()
}
function receive(source,body,status,retry) {
  const feed=feeds[source], now=Date.now()
  feed.busy=false
  feed.next=nextFetch(source,now,'open')
  try {
    if (status!==200) throw new Error('request')
    if (source==='quotes') {
      const quotes=parseQuotes(body,now)
      if (!Object.keys(quotes).length) throw new Error('empty')
      feed.missing=ids.filter(id=>!quotes[id])
      Object.assign(data.quotes,quotes)
    } else {
      const payload=parseModel(source, body)
      data[source]=payload
      if (source==='forecast' && Object.values(payload.assets).some(a=>Object.values(a.forecasts||{}).some(row=>
        row.status==='unavailable' && now-Date.parse(row.scheduled_at)<300000))) feed.next=now+30000
    }
    feed.at=now
    feed.error=false
  } catch {
    feed.error=true
    const wait=retry || (status===429 || status===503 ? 60 : 30)
    feed.next=feed.blockedUntil=nextFetch(source,now,'open',wait)
    if (source!=='quotes' && status===429) {
      feeds.markets.blockedUntil=feeds.forecast.blockedUntil=feed.next
    }
  }
  render()
}
function setMode(next) {
  clearInterval(interval)
  const wasHidden=mode==='hidden'
  mode=next
  if (mode==='hidden') return
  $('#mini').hidden=mode!=='mini'
  $('#drawer').hidden=mode!=='open'
  $('#mini').classList.toggle('enter',mode==='mini' && !wasHidden)
  $('#drawer').classList.toggle('enter',mode==='open')
  setTimeout(()=>{ $('#drawer').classList.remove('enter'); $('#mini').classList.remove('enter') },300)
  if (mode==='mini') layout=''
  poll()
  render()
  interval=setInterval(poll,1000)
}
window.drawer={setMode, receive, refresh:()=>poll(true)}
send('ready')
