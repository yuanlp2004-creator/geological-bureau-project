"use strict";
const el = id => document.getElementById(id);
let token = "", authorized = false, serviceOnline = false, state = null, pending = 0, revision = 0, stopPending = false;
let pollPending = false, lastEvent = "", lastDiagnostics = null;
let freshUntil = 0;
let confirmation = null;
let acceptedMove = null;
const hasCurrentReading=()=>Boolean(state?.observation?.fresh && performance.now()<freshUntil);
const driverStationary=s=>s?.velocity===0 && s.position!=null && s.position===s.position_set && !(s.control&0x30);
const inTransition = data => ["scanning","connecting"].includes(data?.connection?.phase);
const errorsZh={motor_stop_pending:"操作已被停止请求中断",motor_commissioning_required:"请先核实机械参数并使用具备写入许可的连接",motor_home_required:"请先确认本次开机零点",motor_not_enabled:"驱动器当前未使能，或处于暂停/限位状态",motor_busy:"电机任务正在执行",motor_driver_fault:"驱动器报告故障，请检查原始状态",motor_geometry_mismatch:"驱动器细分或分辨率与连接配置不一致",motor_port_unavailable:"串口无法打开，请检查蓝牙连接及端口占用",motor_current_out_of_range:"电流设置超出驱动器当前允许范围",motor_parameters_unverified:"驱动参数超出当前调试允许范围",motor_link_uncertain:"通信结果不确定，请检查设备后重新连接",motor_response_timeout:"驱动器响应超时，请检查蓝牙链路及通信设置",motor_angle_out_of_range:"目标角度超出已确认的工作范围",motor_fault_latched:"故障已锁定，请排查后重新连接"};
const labels = {disconnected:"未连接",connected:"已连接",turning:"运动中",idle:"已到位",paused:"已暂停",stopped:"已停止",fault:"故障锁定",completed:"完成",failed:"失败",command_pending:"提交指令",moving:"定位中",settling:"稳定等待"};
const stamp = t => t == null ? "—" : new Date(t * 1000).toLocaleTimeString("zh-CN", {hour12:false}) + "." + String(Math.floor(t * 1000) % 1000).padStart(3,"0");
function notice(message, error=false) { el("notice").textContent=message; el("notice").classList.toggle("error",error); }
function log(message) { const box=el("log"); box.textContent=(stamp(Date.now()/1000)+"  "+message+"\n"+box.textContent).slice(0,10000); }
function number(id, integer=false) { const value=el(id).value.trim(); const n=Number(value); if(!value || !Number.isFinite(n) || (integer && !Number.isSafeInteger(n))) throw new Error("请检查输入："+el(id).parentElement.textContent.trim()); return n; }
async function api(path, method="GET", body) {
  if(!token) throw new Error("请先填写访问令牌并连接服务");
  const controller=new AbortController(); const timer=setTimeout(()=>controller.abort(), method==="GET"?15000:90000);
  try {
    const headers={Authorization:"Bearer "+token,"Content-Type":"application/json"};
    if(state?.session_id && path!=="/stop" && path!=="/status") headers["X-Motor-Session"]=state.session_id;
    const response=await fetch("/api/v1/motors"+path,{method, headers, body:body===undefined?undefined:JSON.stringify(body), signal:controller.signal});
    const data=await response.json();
    if(!response.ok) {
      const detail=data.detail;
      const msg=typeof detail==="string"?detail:Array.isArray(detail)?detail.map(d=>d.loc.join(".")+": "+d.msg).join("；"):(detail?.message||response.statusText)+" ["+(detail?.code||response.status)+"]";
      if(response.status===401) authorized=false;
      const error=new Error(errorsZh[detail?.code]?errorsZh[detail.code]+" ["+detail.code+"]":msg); error.code=detail?.code; throw error;
    }
    return data;
  } catch(error) {
    if(error.name==="AbortError" || error instanceof TypeError) { serviceOnline=false; throw new Error(method==="GET"?"无法获取服务状态，请检查服务是否运行。":"通信未完成，指令执行结果未知。请查询状态；运动或写入请求不会自动重试。"); }
    throw error;
  } finally { clearTimeout(timer); }
}
function controls() {
  const owned=Boolean(state?.capture_control);
  const available=authorized && serviceOnline && !inTransition(state);
  const connected=Boolean(state && state.state!=="disconnected"), active=Boolean(state?.worker_active), paused=state?.state==="paused", fault=state?.state==="fault";
  const writable=connected && !owned && available && state.session_id && hasCurrentReading() && (state.simulated || state.profile?.motion_verified);
  const idle=writable&&!active&&!paused&&!fault&&driverStationary(state.snapshot);
  const ready=idle&&state.reference_valid&&!(state.snapshot.control&0x7C);
  el("authorize").disabled=pending>0; el("profile-fields").disabled=connected||inTransition(state)||pending>0;
  const direct=el("link").value==="ble_direct", virtual=el("link").value==="bluetooth";
  el("ble-row").hidden=el("scan-ble").hidden=!direct;
  el("port-row").hidden=el("scan").hidden=el("ble-manager").hidden=!virtual;
  el("connect").disabled=!available||owned||connected||pending>0||(direct&&!el("ble-device").value);
  el("disconnect").disabled=!available||owned||!connected||active||pending>0;
  for(const id of ["scan","ble-manager","scan-ble"]) el(id).disabled=!available||owned||connected||pending>0;
  for(const id of ["move","return-zero","jog-minus","jog-plus","move-native"]) el(id).disabled=!authorized||!ready||pending>0;
  for(const id of ["enable","free","apply-params","current-set","current-low","velocity-set","velocity-start"]) el(id).disabled=!authorized||!idle||pending>0;
  el("pause").disabled=!authorized||!writable||fault||paused||pending>0;
  el("resume").disabled=!authorized||!writable||fault||!paused||pending>0;
  for(const id of ["read-params","refresh","read-register"]) el(id).disabled=!available||owned||!connected||active||pending>0||state?.connection?.phase==="lost";
  el("diagnostics").disabled=!available||pending>0;
  el("confirm-home").disabled=!authorized||!idle||!!(state?.snapshot?.control&0x7C)||!state?.homing?.required||state?.profile?.home_confirmation!=="operator"||pending>0;
  el("stop").disabled=!authorized||!connected||stopPending;
  el('release-capture').disabled=!available||!owned||state.capture_control.state==='active'||state.capture_control.stop_confirmed!==true||active||stopPending;
  updateConfirmation();
}
function invalidateDisplay(message, expired=false) {
  freshUntil=0;
  if(!serviceOnline||!authorized) {
    serviceOnline=false;
    lastDiagnostics=null;
    fillParameters({});
    for(const id of ["current-a","rpm","pulse-length"]) el(id).textContent="—";
    el("parameter-source").textContent="当前参数无法核实。";
    el("sample-age").textContent="尚无有效读数";
    el("raw").textContent="";
    el("register-result").textContent="未读取";
    el("capture-owner").textContent="摄谱控制权未知";
    el("verified").checked=false;
  }
  if(!expired && el("confirmation").open) el("confirmation").close("cancel");
  if(expired) el("sample-age").textContent="读数已过期，请主动读取状态";
  for (const id of ["angle","position","position-set","target-angle"]) el(id).textContent="—";
  el("state-label").textContent=message;
  el("state-dot").classList.remove("on");
  el("connection-evidence").textContent="没有有效的当前读数。请核对设备和服务状态。";
  el("reference").textContent="参考位置待核实";
  el("phase").textContent="状态未知";
  el("driver-diagnostic").textContent="驱动器状态未知";
  controls();
}
function reflectProfile(p,simulated) {
  el("link").value=simulated?"simulator":p.serial_link;
  if(p.port) el("port").value=p.port;
  for(const [id,key] of Object.entries({address:"address",baud:"baud_rate",teeth:"motor_teeth",resolution:"resolution",
      ppr:"pulses_per_motor_rev",gear:"gear_ratio",direction:"direction",zero:"zero_pulse","max-angle":"max_angle_deg",
      settle:"settle_time_s",timeout:"move_timeout_s",calibration:"calibration_id"})) {
    if(p[key]!=null) el(id).value=String(p[key]);
  }
}
function render(data) {
  const lost=data.connection?.phase==="lost", offline=data.state==="disconnected";
  const changed=!serviceOnline||state?.session_id!==data.session_id;
  const previousPhase=state?.connection?.phase;
  state=data;
  serviceOnline=true;
  const s=offline||lost?{}:data.snapshot||{}, p=data.profile||{}, op=offline?{}:data.operation||{}, d=s.derived_parameters||{};
  freshUntil=data.observation?.fresh ? performance.now()+1000*Math.max(0,data.observation.max_age_s-data.observation.age_s) : 0;
  if(changed || (lost && previousPhase!=="lost")) {
    acceptedMove=null;
    lastDiagnostics=null;
    el("register-result").textContent="未读取";
    el("verified").checked=false;
    fillParameters(s);
    if(!offline && !lost) reflectProfile(p,data.simulated);
    if(el("confirmation").open) el("confirmation").close("cancel");
    if(offline && previousPhase) el("port-note").textContent="电机未连接。连接前请重新核对目标设备。";
  }
  el('capture-owner').textContent=data.capture_control ? '摄谱控制权：'+data.capture_control.owner+' · '+(data.capture_control.state==='active'?'摄谱占用（仅可查看和停止）':'已终止，原因：'+data.capture_control.reason+'；停止'+(data.capture_control.stop_confirmed?'已确认':'未确认')) : '电机未被摄谱占用';
  el("state-label").textContent=labels[data.state]||data.state; el("state-dot").classList.toggle("on", data.state!=="disconnected"&&data.state!=="fault");
  if(data.state!=="disconnected"&&!data.observation?.fresh){el("state-label").textContent="设备状态未知 · 读数已过期";el("state-dot").classList.remove("on");}
  const direct=p.serial_link==="ble_direct";
  if(direct && data.state!=="disconnected" && !data.connection?.ble_connected) el("state-label").textContent="蓝牙已断开 · 故障锁定";
  else if(lost) el("state-label").textContent="驱动器通信异常 · 故障锁定";
  else if(inTransition(data)) el("state-label").textContent=data.connection.phase==="scanning"?"正在搜索蓝牙":"正在连接并核验驱动器";
  const badge=el("mode-badge"); badge.textContent=data.state==="disconnected"?"未连接":data.simulated?"模拟器":direct?"蓝牙直连 · "+p.bluetooth_address:"蓝牙串口 · "+p.port; badge.className="badge "+(data.simulated?"sim":"real");
  el("reference").textContent=data.reference_valid?"参考位置有效":data.reference_established?"参考已建立 · 当前状态待核实":"参考未确认";
  const portInfo=data.connection?.port_information;
  if(direct && data.state!=="disconnected" && (el("link").value!=="ble_direct"||el("ble-device").value!==p.bluetooth_address)){
    el("link").value="ble_direct";
    el("ble-device").replaceChildren(new Option((portInfo?.name||"蓝牙设备")+" · "+p.bluetooth_address,p.bluetooth_address));
    el("port-note").textContent="当前使用共享电机服务的直连会话。";
  }
  const linkText=direct?(data.connection?.ble_connected?"蓝牙链路已建立":"蓝牙链路未连接"):data.simulated?"模拟器传输，不占用真实串口":data.connection?.port_open?"串口已打开":"串口未打开";
  el("connection-evidence").textContent=linkText+"；"+(data.observation?.fresh?"最近有设备应答":"尚无有效的新读数，请在确认现场安全后主动读取")+(portInfo?"；"+(direct?portInfo.name+" · "+portInfo.address:portInfo.description||portInfo.port):"")+"。开环位置为驱动器估算值。";
  el("driver-diagnostic").textContent=data.driver_diagnostic?data.driver_diagnostic.hex+" · "+data.driver_diagnostic.message:"设备故障状态未知";
  el("angle").textContent=!hasCurrentReading()||!data.reference_valid||s.angle_deg==null?"—":Number(s.angle_deg).toFixed(5);
  el("target-angle").textContent=!hasCurrentReading()||op.quantized_angle_deg==null?"—":Number(op.quantized_angle_deg).toFixed(5);
  if (offline) el("connection-evidence").textContent="尚未确认驱动器连接，当前无有效读数。";
  if (lost) el("connection-evidence").textContent="驱动器通信已中断。无法确认实际位置和停止状态，请核实现场。";
  el("position").textContent=data.observation?.fresh?s.position??"—":"—"; el("position-set").textContent=data.observation?.fresh?s.position_set??"—":"—";
  el("phase").textContent=["fault","paused","stopped","disconnected"].includes(data.state)?labels[data.state]:labels[op.phase]||labels[data.state]||"—";
  if(data.state!=="disconnected"&&!data.observation?.fresh) el("phase").textContent="当前状态未知";
  if(data.state==="idle"&&hasCurrentReading()&&!driverStationary(s)){
    el("state-label").textContent="驱动器未静止或目标已变更";
    el("phase").textContent="到位待复核";
  }
  el("current-a").textContent=d.current_set_a==null?"—":d.current_set_a.toFixed(2)+" A";
  el("rpm").textContent=d.run_speed_rpm==null?"—":d.run_speed_rpm.toFixed(4)+" rpm";
  el("pulse-length").textContent=s.pulse_length==null?"—":s.pulse_length+" MMS";
  el("parameter-source").textContent=d.observed_pulses_per_motor_rev==null?"尚无有效的每圈脉冲数读回换算。":
    "驱动器读回换算："+d.observed_pulses_per_motor_rev+" 脉冲/圈；连接配置："+d.configured_pulses_per_motor_rev+
    " 脉冲/圈；"+(d.geometry_matches_profile?"分辨率与细分匹配。":"不匹配，禁止运动，请核实后重新连接。")+
    "齿数 "+d.motor_teeth+" 来自人工配置，以上参数为最近一次读取值。";
  el("task-id").textContent=op.id?op.id.slice(0,12):"无任务";
  const t=op.waypoint_timing?.[op.waypoint_index]||{};
  for(const [id,key] of Object.entries({"time-command":"command_requested_at","time-ack":"command_acknowledged_at","time-arrive":"target_reached_observed_at","time-settle":"settled_at"})) el(id).textContent=stamp(t[key]);
  const intermediate=op.waypoint_count>1 && op.waypoint_index<op.waypoint_count-1;
  el("waypoint").textContent=op.waypoint_count?"途经点 "+(op.waypoint_index+1)+" / "+op.waypoint_count+(intermediate?" · 中间点": " · 目标点"):op.id?"正在核对路径":"无运动任务";
  const complete=op.status==="completed" && op.timing_complete===true && !intermediate && t.settled_at!=null &&
    op.final_settled_at===t.settled_at && Number.isFinite(op.request_to_settled_s) && Number.isFinite(op.first_command_to_settled_s);
  const caption=complete?"整次定位 "+op.request_to_settled_s.toFixed(3)+" 秒（含核验），首次下发至最终稳定 "+op.first_command_to_settled_s.toFixed(3)+" 秒。":
    op.status==="completed"?"时间记录不完整，无法确定最终稳定时间。":
    op.status==="failed"||op.status==="stopped"?"本次定位未完成。":intermediate?"当前仅为中间点，尚未到达最终目标。":"";
  el("timing-note").textContent=caption+"主机观测时间，未与曝光硬件时钟同步。稳定等待不等于光学稳定实测。";
  if(acceptedMove && acceptedMove===op.id && !data.worker_active) {
    acceptedMove=null;
    const success=complete&&data.state==="idle"&&hasCurrentReading()&&data.reference_valid&&
      driverStationary(s)&&op.target_mms===s.position;
    const text=success?"最终目标已到位，软件稳定等待已完成。":
      op.status==="stopped"?"本次定位已停止。":op.status==="failed"?"定位失败，请检查驱动器状态。":"无法确认最终到位，请核对当前状态。";
    log(text);
    notice(text,!success && op.status!=="stopped");
  }
  el("sample-age").textContent=s.observed_at&&Number.isFinite(data.observation?.age_s)?
    "最早状态读数 "+data.observation.age_s.toFixed(2)+" 秒前"+(hasCurrentReading()?"":" · 已过期"):"尚无状态读数";
  el("raw").textContent=JSON.stringify({status:data,diagnostics:lastDiagnostics},null,2);
  const events=data.events||[]; const event=events.at(-1); const key=event?event.time+event.event_type:"";
  if(event&&key!==lastEvent) { lastEvent=key; log(event.event_type+(event.error?" · "+event.error.message:"")); }
  controls();
}
function fillParameters(s) {
  for(const [id,key] of Object.entries({"current-set":"current_set","current-low":"current_low","velocity-set":"velocity_set","velocity-start":"velocity_start"})) el(id).value=s[key]==null?"":id==="current-set"?(s[key]/100).toFixed(2):s[key];
  const names={resolution:"单齿分辨率",pulse_length:"单脉冲长度",current_min:"最小电流原始值",current_max:"最大电流原始值",current_set:"设定电流原始值",current_low:"静止电流百分比",current_low_wait_ms:"降流等待 ms",velocity_set:"运行速度原始值",velocity_start:"启动速度原始值",velocity_factor:"速度系数",velocity_filter:"速度滤波",velocity_filter_com:"通讯滤波",velocity_zero:"回零速度原始值",velocity_filter_zero:"回零滤波",bus_address:"实际站号",bus_baud:"实际总线波特率",bus_watchdog_ms:"总线看门狗 ms",input_type:"输入方式",position_error_alarm:"位置误差报警",position_error_allowed:"到位误差",time_error_allowed:"到位时差"};
  const list=el("parameters"); list.replaceChildren();
  names.port_config="端口配置原始值";
  for(const [key,label] of Object.entries(names)) if(s[key]!=null) { const row=document.createElement("div"), a=document.createElement("span"), b=document.createElement("b"); a.textContent=label; b.textContent=String(s[key]); row.append(a,b); list.append(row); }
}
async function action(description, task, {stop=false}={}) {
  if(pending&&!stop) return; const current=++revision; pending++; if(stop) stopPending=true; controls();
  try {
    const result=await task();
    if (current!==revision || !result) return;
    if (result.state) render(result);
    if (stop && result.stop_confirmed!==true) {
      notice("停止未确认，请核实现场。",true); log("停止未确认");
    } else if(stop && result.state==="fault") {
      notice("驱动器已确认静止，故障仍锁定，请核实现场。",true); log("停止已确认，故障仍锁定");
    } else if(result.operation?.status==="turning" && result.worker_active) {
      acceptedMove=result.operation.id;
      notice("定位指令已受理，正在等待最终到位。"); log(description+" · 已受理");
    } else if (description==="搜索蓝牙设备") {
      notice(el("port-note").textContent,!result.devices.length); log(description);
    } else {notice(description+"：请求成功"); log(description);}
    return result;
  }
  catch(error) {
    if (current===revision) {
      if(!serviceOnline||!authorized) invalidateDisplay(authorized?"服务失联 · 设备状态未知":"等待服务授权");
      else if(state?.session_id) invalidateDisplay("正在重新核对电机状态");
      notice(error.message,error.code!=="motor_stop_pending");
    }
    log(description+"："+error.message);
  }
  finally { pending--; if(stop) stopPending=false; controls(); }
}
function updateConfirmation() {
  if(!confirmation) return;
  const dialog=el("confirmation"), bound=Boolean(confirmation.session);
  if(bound && (!authorized||!serviceOnline||state?.session_id!==confirmation.session||state?.capture_control||
      state?.worker_active||state?.state==="fault"||state?.state==="paused"||state?.connection?.phase==="lost")) {
    el("confirm-ok").disabled=true;
    if(dialog.open) dialog.close("cancel");
    return;
  }
  const needsRead=bound&&!hasCurrentReading();
  const unavailable=bound&&(!driverStationary(state.snapshot)||pending>0||
    (confirmation.requireNote&&(!state.homing?.required||!!(state.snapshot.control&0x7C))));
  el("modal-refresh").hidden=!needsRead;
  el("modal-refresh").disabled=pending>0;
  el("modal-stop").hidden=!bound;
  el("modal-evidence").hidden=!bound;
  el("modal-evidence").textContent=needsRead?"读数已过期。可先重新读取，核对后再确认执行。":
    unavailable?"请先核实驱动器状态。":"当前坐标 "+(state?.snapshot?.position??"—")+" MMS，请核对后确认。";
  el("confirm-ok").disabled=needsRead||unavailable||(confirmation.requireNote&&!el("reference-note").value.trim());
}
function ask(title, description, requireNote=false) {
  return new Promise(resolve=>{
    const dialog=el("confirmation"), note=el("reference-note");
    confirmation={session:state?.session_id,requireNote};
    el("confirm-title").textContent=title;
    el("confirm-description").textContent=description;
    note.value=""; note.parentElement.hidden=!requireNote; note.oninput=updateConfirmation;
    dialog.returnValue="cancel";
    dialog.addEventListener("close",()=>{
      updateConfirmation();
      const accepted=dialog.returnValue==="ok"&&!el("confirm-ok").disabled &&
        (!confirmation.session || (confirmation.session===state?.session_id && hasCurrentReading() &&
          !state.capture_control && !state.worker_active && state.state!=="fault" && authorized && serviceOnline));
      confirmation=null;
      resolve(accepted?(requireNote?note.value.trim():true):null);
    },{once:true});
    dialog.showModal(); updateConfirmation();
  });
}
el("modal-refresh").onclick=()=>action("重新读取状态",()=>api("/refresh","POST"));
el("link").onchange=()=>{
  el("verified").checked=false;
  el("port-note").textContent=el("link").value==="ble_direct"?"无需管理器或虚拟串口。搜索后请核对设备地址，避免其他程序同时连接。":el("link").value==="bluetooth"?"兼容模式需要预先建立蓝牙虚拟串口。":"模拟器不连接真实设备。";
  controls();
};
el("ble-device").onchange=()=>{el("verified").checked=false; controls();};
el("scan-ble").onclick=()=>action("搜索蓝牙设备",async()=>{
  const list=el("ble-device");
  list.replaceChildren(new Option("请先搜索蓝牙设备",""));
  el("verified").checked=false;
  el("port-note").textContent="正在搜索附近的 CH914x 蓝牙模块…";
  try {
    const result=await api("/bluetooth/scan","POST");
    list.replaceChildren(new Option("请选择目标设备",""));
    for(const item of result.devices) list.add(new Option((item.name||item.chip)+" · "+item.address+" · "+item.signal_dbm+" dBm",item.address));
    el("port-note").textContent=result.devices.length?"发现 "+result.devices.length+" 个模块。选择设备并连接后才会核验驱动器应答。":"未发现模块，请检查供电、距离及其他程序的连接占用。";
    return result;
  } catch(error) {el("port-note").textContent=error.message; throw error;}
});
function profile() {
  const simulated=el("link").value==="simulator";
  const endpoint=simulated?{}:el("link").value==="ble_direct"?{bluetooth_address:el("ble-device").value}:{port:el("port").value.trim().toUpperCase()};
  return {transport:simulated?"simulator":"serial",serial_link:simulated?"auto":el("link").value,...endpoint, address:number("address",true),baud_rate:number("baud",true),response_timeout_s:1,resolution:number("resolution",true),motor_teeth:number("teeth",true),pulses_per_motor_rev:number("ppr",true),gear_ratio:number("gear"),direction:number("direction",true),zero_pulse:number("zero",true),min_angle_deg:0,max_angle_deg:number("max-angle"),backlash_pulses:0,reverse_policy:"via_zero",home_confirmation:"operator",home_release_pulses:1000,move_timeout_s:number("timeout"),stop_timeout_s:3,poll_interval_s:.1,settle_time_s:number("settle"),calibration_id:el("calibration").value.trim(),motion_verified:!simulated&&el("verified").checked};
}
el("authorize").onclick=()=>action("连接服务",async()=>{const supplied=el("token").value.trim(); if(!supplied)throw new Error("请输入访问令牌"); token=supplied; authorized=false; const data=await api("/status"); authorized=true; el("token").value=""; return data;});
el("scan").onclick=()=>action("枚举系统串口",async()=>{const data=await api("/ports"); const list=el("ports"); list.replaceChildren(); for(const item of data.ports.filter(p=>p.suggested_link==="bluetooth")){const option=document.createElement("option"); option.value=item.port; option.label=item.description+" · "+item.hwid; list.append(option);} el("port-note").textContent=data.ports.length?data.ports.map(p=>p.port+"："+p.description+(p.suggested_link==="bluetooth"?"（蓝牙候选，需驱动器应答核验）":"（非蓝牙候选，不可连接）")).join("；"):"未发现COM端口，请先在CH9140管理器中连接蓝牙设备。";return data;});
el("ble-manager").onclick=()=>action("启动蓝牙设备管理器",async()=>{const result=await api("/debug/bluetooth-manager","POST"); el("port-note").textContent=result.message;return result;});
el("connect").onclick=()=>action("连接驱动器",async()=>{
  const p=profile();
  el("verified").checked=false;
  if(p.motion_verified&&!await ask("启用真机写入许可","请核对本页机构、方向、范围和标定编号。连接成功后仍需确认本次开机零点。")) return;
  notice("正在连接并核验驱动器，请等待应答。");
  return api("/connect","POST",p);
});
el("disconnect").onclick=()=>action("断开驱动器",()=>{el("verified").checked=false;return api("/disconnect","POST");});
el("read-params").onclick=()=>action("读取驱动参数",async()=>{const p=await api("/parameters"); fillParameters(p.parameters); return api("/status");});
el("refresh").onclick=()=>action("主动读取状态",()=>api("/refresh","POST"));
el("stop").onclick=()=>action("停止运动",()=>api("/stop","POST"),{stop:true});
el('release-capture').onclick=()=>action('确认结束的摄谱控制权',async()=>{await api('/capture/acknowledge','POST');return api('/status');});
el("modal-stop").onclick=()=>{el("confirmation").close("cancel");el("stop").click();};
el("move").onclick=()=>action("绝对角度定位",()=>api("/move","POST",{angle_deg:number("target")}));
el("return-zero").onclick=()=>action("返回已有逻辑零点",()=>api("/move","POST",{angle_deg:0}));
for(const [id,sign] of [["jog-minus",-1],["jog-plus",1]]) el(id).onclick=()=>action("增量角度定位",()=>{const step=number("jog-step"); if(step<=0) throw new Error("增量角度应大于零");return api("/jog","POST",{delta_deg:sign*step});});
for(const id of ["pause","resume","enable"]) el(id).onclick=()=>action(el(id).textContent.trim(),()=>api(id==="enable"?"/control/enable":"/"+id,"POST"));
el("free").onclick=async()=>{if(await ask("释放电机","释放后电机不再保持位置，原点参考将失效；重新使能后需重新确认零点。")) action("释放电机",()=>api("/control/free","POST"));};
el("confirm-home").onclick=async()=>{const note=await ask("确认本次开机零点","请确认已通过现场流程到达挡板，并向工作区退让1000脉冲且停稳。本操作将当前位置定义为逻辑0°。",true);if(note)action("确认开机零点",()=>api("/home/confirm-released","POST",{release_pulses:1000,reference_note:note}));};
el("apply-params").onclick=async()=>{if(await ask("写入驱动参数","将写入当前所填的电流、静止电流比例及速度原始值，并读取核对。不会自动保存到驱动器闪存。")) action("写入驱动参数",async()=>{const result=await api("/parameters","PATCH",{current_set:Math.round(number("current-set")*100),current_low:number("current-low",true),velocity_set:number("velocity-set",true),velocity_start:number("velocity-start",true)});fillParameters(result.snapshot);return result;});};
el("move-native").onclick=()=>action("原生坐标定位",()=>api("/move-native","POST",{unit:el("native-unit").value,value:el("native-value").value.trim()}));
el("diagnostics").onclick=()=>action("读取最近报文",async()=>{lastDiagnostics=await api("/diagnostics"); return api("/status");});
el("read-register").onclick=()=>action("只读工程诊断",async()=>{const result=await api("/registers/"+el("diagnostic-register").value);el("register-result").textContent=JSON.stringify(result.interpretation,null,2);return result;});
async function poll(){
  if(!authorized||pending||pollPending)return;
  pollPending=true; const current=revision;
  try {
    const data=await api("/status");
    if(current===revision) render(data);
  } catch(error) {
    if (current===revision) {
      serviceOnline=false;
      invalidateDisplay(authorized?"服务失联 · 设备状态未知":"等待服务授权");
      notice(error.message,true);
    }
  } finally {pollPending=false;}
}
setInterval(()=>{
  if(freshUntil && performance.now()>=freshUntil) invalidateDisplay("设备状态未知 · 读数已过期",true);
},100);
setInterval(poll,750); controls();
