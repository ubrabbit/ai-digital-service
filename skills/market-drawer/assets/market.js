// Each entry links one model instrument to the same underlying on the quote feed.
globalThis.Market = (() => {
  const assets = {
    gold:     { name:'黄金', long:'黄金现货', code:'hf_XAU', symbol:'XAU', unit:'美元/盎司' },
    ndx:      { name:'纳指', long:'纳斯达克 100', code:'gb_ndx', symbol:'NASDAQ100' },
    silver:   { name:'白银', long:'白银现货', code:'hf_XAG', symbol:'XAG', digits:3, unit:'美元/盎司' },
    sse:      { name:'上证', long:'上证综指', code:'sh000001', symbol:'sh000001' },
    chinext:  { name:'创业板', long:'创业板指', code:'sz399006', symbol:'sz399006' },
    star50:   { name:'科创 50', long:'科创 50', code:'sh000688', symbol:'sh000688' },
    dividend: { name:'红利 ETF', long:'红利 ETF · 510880', code:'sh510880', symbol:'sh510880', digits:3, unit:'元' },
    szse:     { name:'深成指', long:'深证成指', code:'sz399001' },
    csi300:   { name:'沪深 300', long:'沪深 300', code:'sh000300' },
  }
  const ids = Object.keys(assets)
  const keys = new Map(ids.map(id => [assets[id].code, id]))
  const horizons = {day:'日线', week:'周线', today:'今日', tomorrow:'明日', next_monday:'下周一', next_friday:'下周五', next_week:'下周整周'}
  const ny = new Intl.DateTimeFormat('en-US', {
    timeZone:'America/New_York', year:'numeric', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', hourCycle:'h23',
  })
  const china = ms => new Date(ms + 8 * 3600000)
  const chinaDay = ms => china(ms).toISOString().slice(0,10)
  const clock = ms => china(ms).toISOString().slice(11,16)
  const shortDay = value => value ? value.slice(5,10).replace('-', '/') : '—'
  function newYork(ms) {
    const parts = Object.fromEntries(ny.formatToParts(ms).map(p => [p.type,p.value]))
    const date = [parts.year,parts.month,parts.day].join('-')
    return {date, day:new Date(date).getUTCDay(), minutes:Number(parts.hour)*60 + Number(parts.minute)}
  }

  function parseQuotes(raw, now) {
    // Sina returns assignment-shaped text. Only extract quoted fields, never run code.
    const result = {}
    for (const m of raw.matchAll(/^\s*var hq_str_(\w+)="([^"\n\r]*)";?\s*$/gm)) {
      const id = keys.get(m[1])
      if (!id) continue
      const f = m[2].split(',')
      let price, prev, stamp
      if (id === 'gold' || id === 'silver') {
        price=Number(f[0]); prev=Number(f[1]); stamp=f[12]+' '+f[6]
      } else if (id === 'ndx') {
        price=Number(f[1]); prev=Number(f[26]); stamp=f[3]
      } else {
        price=Number(f[3]); prev=Number(f[2]); stamp=f[30]+' '+f[31]
      }
      if (!/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(stamp)) continue
      const at=Date.parse(stamp.replace(' ','T')+'+08:00')
      if (!Number.isFinite(at) || at > now+60000 || chinaDay(at) !== stamp.slice(0,10)) continue
      if (![price, prev].every(n=>Number.isFinite(n) && n>0)) continue
      result[id]={ price, prev, change:100*(price-prev)/prev, at }
    }
    return result
  }

  function session(id, quote, now, holiday=false) {
    if (!quote) return '暂无'
    let active
    if (id==='ndx' || id==='gold' || id==='silver') {
      const { day, minutes, date }=newYork(now)
      if (id==='ndx') {
        active=day>=1 && day<=5 && minutes>=570 && minutes<960 && !(holiday && date===chinaDay(now))
      } else {
        active=day!==6 && !(day===0 && minutes<1080) && !(day===5 && minutes>=1020)
          && (minutes<1020 || minutes>=1080)
      }
    } else {
      const local=china(now)
      const minute=local.getUTCHours()*60 + local.getUTCMinutes()
      if (holiday || [0,6].includes(local.getUTCDay())) return '休市'
      if (minute>=690 && minute<780) return '午休'
      active=minute>=570 && minute<900
    }
    if (!active) return '休市'
    return now-quote.at>120000 ? '延时' : '盘中'
  }

  function parseModel(source, body) {
    const payload=JSON.parse(body)
    const valid=source==='markets'
      ? Array.isArray(payload?.forecasts) && payload.forecasts.every(row=>row?.asset && row.horizon)
      : payload?.assets?.gold && Object.values(payload.assets).every(item=>
          item?.forecasts && Object.values(item.forecasts).every(row=>row?.status))
    if (!valid) throw new Error('Invalid forecast response')
    return payload
  }

  const missing = {status:'unavailable'}
  function readForecast(data, id, horizon, now) {
    if (!assets[id].symbol) return {status:'unsupported'}
    let row
    if (horizon==='day' || horizon==='week') {
      row=data.markets?.forecasts?.find(item=>item?.asset===id && item.horizon===horizon)
    } else {
      const doc=data.forecast
      const stamp=Date.parse(doc?.server_time)
      const asset=doc?.assets?.[id]
      if (!Number.isFinite(stamp) || chinaDay(stamp)!==chinaDay(now) || asset?.symbol!==assets[id].symbol) return missing
      row=asset.forecasts?.[horizon]
      if (row?.status==='closed') return {status:'closed'}
      if (row?.status==='scheduled') {
        const due=Date.parse(row.scheduled_at)
        return Number.isFinite(due) && due>now ? {status:'scheduled',due,target:row.target} : missing
      }
      if (row?.status!=='ready' || row.symbol!==asset.symbol) return missing
    }
    if (!row || row.asset!==id || row.horizon!==horizon) return missing
    const {p_up,p_down}=row
    const issued=Date.parse(row.generated_at)
    const expires=Date.parse(row.expires_at)
    if (!(issued<=now && now<expires)) return missing
    const closeDay=assets[id].code.startsWith('sh') || assets[id].code.startsWith('sz')
      ? chinaDay(expires) : newYork(expires).date
    if (row.target!==closeDay || ![p_up,p_down].every(n=>Number.isFinite(n) && n>=0 && n<=1)
        || Math.abs(p_up+p_down-1)>0.000001) return missing
    return {...row,status:'ready'}
  }

  const probability = value => (100*value).toFixed(1).replace(/^100\.0$/,'100')+'%'
  function displayCall(row) {
    if (row.status!=='ready') return '—'
    if (row.p_up===0.5) return '各 50%'
    return (row.p_up>0.5 ? '涨 ' : '跌 ')+probability(Math.max(row.p_up,row.p_down))
  }

  function nextFetch(source, now, mode, retryAfter=0) {
    if (mode==='hidden') return Infinity
    if (retryAfter>0) return now+retryAfter*1000
    if (source==='quotes') {
      const trading=ids.some(id=>session(id,{at:now},now)==='盘中')
      return now+(trading ? 15000 : 300000)
    }
    // Wake just after the Beijing issue boundaries, independent of launch time.
    const elapsed=now-Date.parse(chinaDay(now)+'T00:00:00+08:00')
    const boundary=[9,14.5,24].map(h=>h*3600000+2000).find(t=>t>elapsed)
    return now+Math.min(300000,boundary-elapsed)
  }
  return { assets, ids, horizons, chinaDay, clock, newYork, shortDay, parseQuotes, parseModel, session, readForecast, displayCall, probability, nextFetch }
})()
