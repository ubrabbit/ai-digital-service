// Local commands only. No Apple events, network listener, or persistent state.
ObjC.import('AppKit')
const name = 'com.ubrabbit.marketdrawer'
const notices = $.NSDistributedNotificationCenter.defaultCenter
let reply

ObjC.registerSubclass({
  name:'UBMarketReply',
  methods:{
    'received:':{types:['void',['id']], implementation:function(note) {
      reply = JSON.parse(ObjC.unwrap(note.object))
    }},
  },
})

function run(args) {
  const command=args[0] || 'show'
  if (!['show','expand','collapse','toggle','hide','refresh','quit','status'].includes(command)) {
    throw Error('可用命令为 show、expand、collapse、toggle、hide、refresh、quit、status')
  }
  const running=()=>Number($.NSRunningApplication.runningApplicationsWithBundleIdentifier(name).count)>0
  const wait=sec=>$.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(sec))
  const post=cmd=>notices.postNotificationNameObjectUserInfoDeliverImmediately(name+'.control',cmd,$(),true)
  const receiver=$.UBMarketReply.alloc.init
  notices.addObserverSelectorNameObject(receiver,'received:',name+'.status',$())
  const started=!running()
  if (started) {
    if (['status','quit','hide'].includes(command)) return '{"mode":"stopped"}'
    const file=$.NSHomeDirectory().stringByAppendingPathComponent('Applications/行情抽屉.app')
    if (!$.NSWorkspace.sharedWorkspace.openURL($.NSURL.fileURLWithPath(file))) throw Error('未能打开行情抽屉')
  }
  function status() {
    reply=undefined
    const deadline=Date.now()+5500
    while (Date.now()<deadline) {
      post('status')
      wait(.08)
      if (reply && reply.ready) return reply
    }
    throw Error('未收到行情抽屉的响应')
  }
  const current=status()
  if (command==='status' || (started && ['toggle','show'].includes(command))) return JSON.stringify(current)
  post(command)
  if (command==='quit') {
    const deadline=Date.now()+4000
    while (running() && Date.now()<deadline) wait(.08)
    if (running()) throw Error('应用仍在运行')
    return '{"mode":"stopped"}'
  }
  wait(.1)
  return JSON.stringify(status())
}
