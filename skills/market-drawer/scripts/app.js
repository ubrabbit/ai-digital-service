// JavaScript for Automation. The applet owns the native window and a fixed, read-only API boundary.
ObjC.import('AppKit')
ObjC.import('WebKit')

const prefix = 'com.ubrabbit.marketdrawer'
const api = 'https://ubrabbit.online/futu/public/digital/v1/'
const feeds = {
  quotes: 'https://hq.sinajs.cn/list=hf_XAU,gb_ndx,hf_XAG,sh000001,sz399006,sh000688,sh510880,sz399001,sh000300',
  markets: api + 'markets',
  forecast: api + 'forecast',
}
const active = {}, results = {}, callbacks = {}
const notices = $.NSDistributedNotificationCenter.defaultCenter
let listener, panel, web, tray, session
let mode = 'mini', previous = 'mini', height = 540, ready = false

function tellView(method, args) {
  if (!ready) return
  const params = JSON.stringify(args).replace(/\u2028/g,'\\u2028').replace(/\u2029/g,'\\u2029')
  web.evaluateJavaScriptCompletionHandler('window.drawer.' + method + '.apply(null,' + params + ')',
    function(_,error) { if (error && !error.isNil()) console.log(ObjC.unwrap(error.localizedDescription)) })
}

function request(key) {
  if (mode === 'hidden' || !Object.prototype.hasOwnProperty.call(feeds,key) || active[key]) return
  const req = $.NSMutableURLRequest.requestWithURL($.NSURL.URLWithString(feeds[key]))
  if (key === 'quotes') req.setValueForHTTPHeaderField('https://finance.sina.com.cn/', 'Referer')
  const task = session.dataTaskWithRequestCompletionHandler(req, callbacks[key])
  active[key] = task
  task.resume
}

function onResponse(key) {
  return function(data, response, error) {
    delete active[key]
    let code = 0, body = '', retry = 0
    try {
      if (!response.isNil() && error.isNil() && ObjC.unwrap(response.URL.absoluteString) === feeds[key]) {
        code = Number(response.statusCode)
        const header = response.valueForHTTPHeaderField('Retry-After')
        if (!header.isNil()) retry = Number(ObjC.unwrap(header)) || 0
        if (code === 200 && data.length <= 524288) {
          const encoding = key === 'quotes' ? $.CFStringConvertEncodingToNSStringEncoding(0x0632) : $.NSUTF8StringEncoding
          body = ObjC.unwrap($.NSString.alloc.initWithDataEncoding(data,encoding)) || ''
        }
      }
    } catch (e) { console.log('Market data: ' + String(e)) }
    results[key] = {status:code, bytes:body.length, at:Date.now()}
    tellView('receive', [key,body,code,retry])
  }
}

function frame() {
  const space = $.NSScreen.screens.objectAtIndex(0).visibleFrame
  const w = Math.min(space.size.width-24, mode==='open' ? 426 : 222)
  const h = Math.min(space.size.height-24, mode==='open' ? height : 56)
  return $.NSMakeRect(space.origin.x+space.size.width-w-12,space.origin.y+12,w,h)
}

function resize() {
  panel.setFrameDisplay(frame(),true)
  panel.invalidateShadow
}

function show(next) {
  mode = next
  if (next === 'hidden') {
    panel.orderOut($())
  } else {
    previous = next
    resize()
    if (ready) panel.orderFrontRegardless
  }
  tellView('setMode',[mode])
}

function control(command) {
  switch (command) {
    case 'expand': show('open'); break
    case 'collapse': show('mini'); break
    case 'show': show(previous); break
    case 'toggle': show(mode==='hidden' ? previous : 'hidden'); break
    case 'hide': show('hidden'); break
    case 'refresh':
      if (mode==='hidden') show(previous)
      tellView('refresh',[])
      break
    case 'quit':
      session.invalidateAndCancel
      $.NSApplication.sharedApplication.terminate($())
      break
  }
}

function report() {
  const status = {mode,ready,visible:Boolean(panel.visible),window:Number(panel.windowNumber),
    frame:panel.frame,feeds:results}
  notices.postNotificationNameObjectUserInfoDeliverImmediately(prefix+'.status', JSON.stringify(status), $(), true)
}

// Keep the panel nonactivating. A click can still focus WebKit for Tab and Escape.
ObjC.registerSubclass({
  name:'UBMarketPanel', superclass:'NSPanel',
  methods:{
    'canBecomeKeyWindow':{types:['bool',[]], implementation:function(){ return true }},
  },
})

ObjC.registerSubclass({
  name:'UBMarketView', superclass:'WKWebView',
  methods:{
    'acceptsFirstMouse:':{types:['bool',['id']], implementation:function(){ return true }},
  },
})

ObjC.registerSubclass({
  name: 'UBMarketListener',
  methods: {
    'userContentController:didReceiveScriptMessage:': {
      types:['void',['id','id']], implementation:function(_,msg) {
        if (!msg.frameInfo.mainFrame) return
        const cmd = ObjC.unwrap(msg.body)
        if (typeof cmd !== 'string') return
        if (cmd === 'ready') { ready=true; show(mode) }
        else if (cmd.startsWith('load:')) request(cmd.slice(5))
        else if (/^height:\d{3}$/.test(cmd) && mode === 'open') {
          height = Math.max(390,Math.min(625,Number(cmd.slice(7))))
          resize()
        } else if (['expand','collapse','hide'].includes(cmd)) control(cmd)
      },
    },
    'webViewWebContentProcessDidTerminate:': {
      types:['void',['id']], implementation:function() { ready=false; web.reload }
    },
    'externalCommand:': {
      types:['void',['id']], implementation:function(note) {
        const command = ObjC.unwrap(note.object)
        if (command==='status') report()
        else control(command)
      },
    },
    'menuCommand:': {
      types:['void',['id']], implementation:function(item) { control(ObjC.unwrap(item.representedObject)) },
    },
    'screenChanged:': {
      types:['void',['id']], implementation:function() { if (mode!=='hidden') resize() },
    },
    'wake:': {
      types:['void',['id']], implementation:function() {
        if (mode!=='hidden') { resize(); tellView('refresh',[]) }
      },
    },
  },
})

function makeTray() {
  tray = $.NSStatusBar.systemStatusBar.statusItemWithLength($.NSVariableStatusItemLength)
  const image = $.NSImage.imageWithSystemSymbolNameAccessibilityDescription('chart.line.uptrend.xyaxis','行情抽屉')
  if (image.isNil()) tray.button.title = '行情'
  else tray.button.image = image
  tray.button.toolTip = '行情抽屉'
  const menu = $.NSMenu.alloc.initWithTitle('行情抽屉')
  for (const pair of [['展开行情与预测','expand'],['精简为两行','collapse'],['隐藏窗口','hide'],
                      ['刷新行情和预测','refresh'],['退出行情抽屉','quit']]) {
    if (pair[1]==='quit') menu.addItem($.NSMenuItem.separatorItem)
    const item = $.NSMenuItem.alloc.initWithTitleActionKeyEquivalent(pair[0],'menuCommand:','')
    item.target = listener
    item.representedObject = pair[1]
    menu.addItem(item)
  }
  tray.menu = menu
}

function run() {
  if (panel) { show(previous); return }
  const app = $.NSApplication.sharedApplication
  app.setActivationPolicy($.NSApplicationActivationPolicyAccessory)
  listener = $.UBMarketListener.alloc.init
  const cfg = $.NSURLSessionConfiguration.ephemeralSessionConfiguration
  cfg.URLCache = $()
  cfg.HTTPShouldSetCookies = false
  cfg.timeoutIntervalForRequest = 8
  cfg.timeoutIntervalForResource = 12
  session = $.NSURLSession.sessionWithConfigurationDelegateDelegateQueue(cfg,$(),$.NSOperationQueue.mainQueue)
  for (const key of Object.keys(feeds)) callbacks[key] = onResponse(key)

  const conf = $.WKWebViewConfiguration.alloc.init
  conf.websiteDataStore = $.WKWebsiteDataStore.nonPersistentDataStore
  conf.userContentController.addScriptMessageHandlerName(listener, 'market')
  panel = $.UBMarketPanel.alloc.initWithContentRectStyleMaskBackingDefer(frame(),
    $.NSWindowStyleMaskNonactivatingPanel, $.NSBackingStoreBuffered, false)
  panel.opaque = false
  panel.backgroundColor = $.NSColor.clearColor
  panel.hasShadow = true
  panel.hidesOnDeactivate = false
  panel.floatingPanel = true
  panel.level = $.NSFloatingWindowLevel
  panel.collectionBehavior = $.NSWindowCollectionBehaviorCanJoinAllSpaces | $.NSWindowCollectionBehaviorTransient |
    $.NSWindowCollectionBehaviorIgnoresCycle | $.NSWindowCollectionBehaviorFullScreenAuxiliary
  web = $.UBMarketView.alloc.initWithFrameConfiguration($.NSMakeRect(0,0,222,56),conf)
  web.navigationDelegate = listener
  web.setValueForKey($(false),'drawsBackground')
  web.underPageBackgroundColor = $.NSColor.clearColor
  panel.contentView = web
  makeTray()
  notices.addObserverSelectorNameObject(listener,'externalCommand:',prefix+'.control',$())
  $.NSNotificationCenter.defaultCenter.addObserverSelectorNameObject(listener,'screenChanged:',
    $.NSApplicationDidChangeScreenParametersNotification,$())
  $.NSWorkspace.sharedWorkspace.notificationCenter.addObserverSelectorNameObject(listener,'wake:',
    $.NSWorkspaceDidWakeNotification,$())
  const root = $.NSBundle.mainBundle.resourceURL.URLByAppendingPathComponent('assets')
  web.loadFileURLAllowingReadAccessToURL(root.URLByAppendingPathComponent('index.html'), root)
}

function reopen() { if (panel) show(previous) }
function idle() { return 300 }
