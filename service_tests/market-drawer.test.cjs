const { test } = require('node:test')
const assert = require('node:assert/strict')
require('../skills/market-drawer/assets/market.js')
const { parseQuotes, parseModel, readForecast, session, displayCall, chinaDay, nextFetch } = globalThis.Market

const now = Date.parse('2026-12-14T10:30:00+08:00')
const quote = (id, fields) => 'var hq_str_' + id + '="' + fields.join(',') + '";'
const cn = ['上证指数', '3010', '3000', '2970']
cn[30] = '2026-12-14'
cn[31] = '10:29:55'
const daily = {
  asset:'gold', horizon:'day', target:'2026-12-14', as_of:'2026-12-11',
  generated_at:'2026-12-12T06:30:00.006321+08:00', expires_at:'2026-12-15T06:00:00+08:00',
  p_up:0.54, p_down:0.46, move:{ expected_pct:-0.25 },
}

test('actual index, metal spot and Nasdaq 100 use their respective previous closes', () => {
  const raw = [
    quote('sh000001', cn),
    quote('hf_XAU', [2500, 2450, 2498, 2499, 2510, 2400, '10:29:55', 2460, 2465, 0, 0, 0, '2026-12-14', '伦敦金']),
    quote('gb_ndx', ['纳斯达克100', 20600, 3, '2026-12-12 06:30:00', 600, 20200, 20700, 20001, ...Array(18), 20000]),
    quote('gb_ixic', ['纳斯达克', 18000, 1, '2026-12-12 06:30:00', 21]),
  ].join('\n')
  const result = parseQuotes(raw, now)
  assert.equal(result.sse.price, 2970)
  assert.equal(result.sse.change, -1)
  assert.equal(result.gold.prev, 2450)
  assert.equal(result.ndx.change, 3)
  assert.equal(result.ndx.price, 20600)
  assert.equal(result.ndx.at, Date.parse('2026-12-11T22:30:00Z'))
})

test('ignore malformed, empty, non-positive, future and unrecognized records without executing the feed', () => {
  const future = [...cn]
  future[30]='2026-12-15'
  const text = [quote('sh000001',future), quote('hf_XAU',[0,5]),quote('gb_ndx',[]),
    'globalThis.executed=true;',quote('x',cn),quote('sh000688',cn)].join('\n')
  const result = parseQuotes(text,now)
  assert.equal(result.sse,undefined)
  assert.equal(result.ndx,undefined)
  assert.equal(result.gold,undefined)
  assert.equal(globalThis.executed,undefined)
  assert.equal(result.star50.price,2970)
})

test('real-time status accounts for Shanghai lunch, holidays, weekends and US daylight saving', () => {
  const state = (key,stamp,delay=0,closed=false) => {
    const ms=Date.parse(stamp)
    return session(key, {at:ms-delay*1000},ms,closed)
  }
  assert.equal(state('sse','2026-12-14T10:50:00+08:00'),'盘中')
  assert.equal(state('sse','2026-12-14T12:00:00+08:00'),'午休')
  assert.equal(state('sse','2026-12-14T10:00:00+08:00',3600),'延时')
  assert.equal(state('sse','2026-12-14T10:00:00+08:00',0,true),'休市')
  assert.equal(state('ndx','2026-12-14T22:05:00+08:00'),'休市')
  assert.equal(state('ndx','2026-07-08T22:05:00+08:00'),'盘中')
  assert.equal(state('gold','2026-12-13T09:00:00+08:00'),'休市')
  assert.equal(state('gold','2026-12-14T09:00:00+08:00'),'盘中')
  assert.equal(chinaDay(Date.parse('2026-12-13T16:10Z')), '2026-12-14')
})

test('rolling direction and expected percentage stay separate, even with opposite signs', () => {
  const item=readForecast({markets:{forecasts:[daily]}},'gold','day',now)
  assert.equal(item.status,'ready')
  assert.equal(displayCall(item),'涨 54.0%')
  assert.equal(item.move.expected_pct,-0.25)
  assert.equal(displayCall({...item,p_up:0.5,p_down:0.5}),'各 50%')
  assert.equal(displayCall({...item,p_up:0.257,p_down:0.743}),'跌 74.3%')
  assert.equal(displayCall({...item,p_up:1,p_down:0}),'涨 100%')
})

test('invalid model payloads are rejected before they replace the last usable response', () => {
  for (const doc of [{}, {forecasts:[null]}, {forecasts:[{}]}, {forecasts:'bad'}]) {
    assert.throws(()=>parseModel('markets',JSON.stringify(doc)))
  }
  for (const assets of [{}, {gold:null}, {gold:{forecasts:{today:null}}}, {gold:{forecasts:{}},ndx:null}]) {
    assert.throws(()=>parseModel('forecast',JSON.stringify({assets})))
  }
  const rolling={forecasts:[daily]}
  assert.deepEqual(parseModel('markets', JSON.stringify(rolling)),rolling)
  const timed={assets:{gold:{forecasts:{today:{status:'closed'}}}}}
  assert.deepEqual(parseModel('forecast', JSON.stringify(timed)),timed)
})

test('a wrong asset, bad probability, stale or future record cannot be shown as valid', () => {
  const read=change=>readForecast({markets:{forecasts:[{...daily,...change}]}},'gold','day',now)
  for (const problem of [{asset:'ndx'}, {p_up:null}, {p_down:0.45}, {p_up:1.5,p_down:-0.5},
    {generated_at:'2026-12-14T11:00:00+08:00'}, {expires_at:'2026-12-14T10:30:00+08:00'},
    {target:'2026-12-12'}, {expires_at:null}]) {
    assert.notEqual(read(problem).status,'ready')
  }
})

test('timed calls use the exact horizon and actual close. Never alias Friday to the whole week', () => {
  const f = {
    today:{status:'closed'},tomorrow:{status:'scheduled',scheduled_at:'2026-12-14T14:30:00+08:00'},
    next_friday:{...daily,horizon:'next_friday',status:'ready',symbol:'XAU',target:'2026-12-24',expires_at:'2026-12-25T06:00:00+08:00'},
  }
  const payload={forecast:{server_time:'2026-12-14T10:30:00+08:00',assets:{gold:{symbol:'XAU',forecasts:f}}}}
  const read=slot=>readForecast(payload,'gold',slot,now)
  assert.equal(read('tomorrow').status,'scheduled')
  assert.equal(read('today').status,'closed')
  assert.equal(read('next_friday').target,'2026-12-24')
  assert.notEqual(read('next_week').status,'ready')
  f.next_week={...f.next_friday,horizon:'next_week',p_up:0.25,p_down:0.75}
  assert.equal(displayCall(read('next_week')),'跌 75.0%')
  assert.notEqual(readForecast(payload,'gold','next_week',now+86400000).status,'ready')
})

test('refresh skips hidden panels, respects retry-after and wakes at the forecast cutoff', () => {
  const at=Date.parse('2026-12-14T14:29:53+08:00')
  assert.equal(nextFetch('quotes',at,'hidden'), Infinity)
  assert.ok(nextFetch('quotes',at,'mini') >= at+15000)
  assert.equal(nextFetch('forecast',at,'open'), at+9000)
  assert.equal(nextFetch('markets',at,'open',120),at+120000)
})
