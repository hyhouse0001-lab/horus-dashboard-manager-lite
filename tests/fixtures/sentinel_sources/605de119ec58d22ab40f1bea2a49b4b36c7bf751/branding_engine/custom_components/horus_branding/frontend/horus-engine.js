/*
 * HORUS Branding Engine — awakening runtime (Project ILLUMINATED)
 * ---------------------------------------------------------------
 * A self-contained overlay that runs ABOVE the Home Assistant frontend. It never
 * modifies Home Assistant's DOM, never calls a service, never stores tokens and
 * never blocks authentication. If anything throws, the overlay removes itself.
 *
 * Hosts:
 *   "ha"     — loaded inside the HA frontend (via frontend.add_extra_js_url)
 *   "kiosk"  — the offline launcher resident on the wall tablet (file://)
 *   "demo"   — design previews with a clearly-labelled simulated system
 *
 * Status lines are bound to real conditions (see STATUS_DEFS). A line is only
 * shown as complete when its condition is actually met; otherwise it reports
 * the real partial/unavailable state. Nothing is fabricated.
 */
(function () {
  "use strict";
  if (window.HorusEngine) return;

  const VERSION = "1.0.9";
  const NS = "http://www.w3.org/2000/svg";
  const now = () => performance.now();
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  // ------------------------------------------------------------------
  // Defaults (overridden by the integration's websocket config)
  // ------------------------------------------------------------------
  const DEFAULTS = {
    household: "Fuller Family Home",
    tagline: "The All-Seeing Intelligence",
    title: "HORUS HOME OS",
    disconnect_grace_ms: 2500,
    settle_timeout_ms: 12000, // max wait for a status before reporting it honestly as partial
    max_overlay_ms: 20000,    // hard ceiling once connected: the dashboard is never held hostage
    awaken_on_load: { kiosk: "full", desktop: "glimpse", mobile: "glimpse" },
    entities: {
      weather: ["weather.home"],
      climate: [
        "climate.nest_learning_thermostat_4th_gen", "climate.living_room_living_room_ac",
        "climate.dining_room_dining_room_ac", "climate.bedroom_my_bedroom_ac",
        "climate.guest_bedroom_guest_room_ac", "climate.herus_room_herus_ac",
      ],
      sensors: ["sensor.basement_dehumidifier_humidity", "sensor.herus_room_herus_nanit_temperature"],
      cameras: [
        "camera.front_of_house_front_door_fluent", "camera.back_of_house_back_door_live",
        "camera.front_of_house_front_door_bell_live", "camera.side_of_the_house_side_of_house_2",
        "camera.driveway_driveway_1_live", "camera.driveway_driveway_2_live",
        "camera.cellar_doors_cellar_doors_live",
      ],
      locks: ["lock.front_of_house_front_door", "lock.back_door"],
      doors: ["binary_sensor.front_door", "binary_sensor.back_door"],
      alarm: ["alarm_control_panel.home_alarm"],
      core_update: ["update.home_assistant_core_update"],
    },
  };

  // The six parts of the wedjat, each bound to one real initialization status.
  // Fractions are the traditional (modern, debated) heqat values of the eye.
  const STATUS_DEFS = [
    { id: "consciousness", part: "half", frac: "1/2", pending: "Establishing consciousness", done: "Consciousness established" },
    { id: "network", part: "quarter", frac: "1/4", pending: "Awakening the network", done: "Network awake" },
    { id: "intelligence", part: "eighth", frac: "1/8", pending: "Synchronizing intelligence", done: "Intelligence synchronized" },
    { id: "environment", part: "sixteenth", frac: "1/16", pending: "Restoring environmental awareness", done: "Environmental awareness restored" },
    { id: "surveillance", part: "thirtysecond", frac: "1/32", pending: "Establishing visual surveillance", done: "Visual surveillance established" },
    { id: "household", part: "sixtyfourth", frac: "1/64", pending: "Synchronizing household systems", done: "Household systems synchronized" },
  ];
  const PART_ANCHOR = {
    half: [-185, -8], quarter: [-30, -22], eighth: [40, -178],
    sixteenth: [175, -14], thirtysecond: [292, 168], sixtyfourth: [-60, 214],
  };
  const PART_FROM = {
    half: [-420, 120, -24], quarter: [0, -360, 0], eighth: [60, -420, 10],
    sixteenth: [440, 60, 18], thirtysecond: [380, 360, 40], sixtyfourth: [-280, 420, -30],
  };

  const BAD = new Set(["unavailable", "unknown", "offline", "disconnected", "", undefined, null]);
  const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));

  // ------------------------------------------------------------------
  // Status evaluation from a real hass object (pure; unit-testable)
  // ------------------------------------------------------------------
  function availability(hass, ids) {
    const list = ids || [];
    let found = 0, ok = 0;
    for (const id of list) {
      const st = hass && hass.states ? hass.states[id] : undefined;
      if (st) { found++; if (!BAD.has(st.state)) ok++; }
    }
    return { total: list.length, found, ok };
  }

  function evaluate(hass, cfg, elapsedMs) {
    const E = cfg.entities;
    const out = {};
    const conn = hass && hass.connection;
    const connected = !!(conn && conn.connected === true && hass.user);
    const cstate = hass && hass.config ? hass.config.state : undefined;
    const running = cstate === "RUNNING";
    const settled = elapsedMs > cfg.settle_timeout_ms;

    out.consciousness = connected
      ? { state: "ok", detail: "Secure session established" }
      : { state: "pending", detail: hass ? "Authenticating…" : "Reaching the HORUS core…" };

    if (!connected) out.network = { state: "pending", detail: "Awaiting core" };
    else if (running) out.network = { state: "ok", detail: `Core ${hass.config.version || ""} · running`.trim() };
    else {
      const n = (hass.config && hass.config.components && hass.config.components.length) || 0;
      const words = { NOT_RUNNING: "starting", STARTING: "starting", STOPPING: "stopping", FINAL_WRITE: "shutting down" };
      out.network = { state: settled ? "partial" : "pending", detail: `Core ${words[cstate] || "starting"} · ${fmt(n)} integrations loaded` };
    }

    const nStates = hass && hass.states ? Object.keys(hass.states).length : 0;
    if (!connected) out.intelligence = { state: "pending", detail: "—" };
    else if (nStates > 0 && running) out.intelligence = { state: "ok", detail: `${fmt(nStates)} entities synchronized` };
    else out.intelligence = { state: settled ? "partial" : "pending", detail: `${fmt(nStates)} entities so far` };

    const group = (key, label, need) => {
      if (!connected) return { state: "pending", detail: "—" };
      const a = availability(hass, need);
      if (a.total === 0) return { state: "partial", detail: `No ${label} configured — unverified` };
      if (a.found === 0) return { state: settled ? "fault" : "pending", detail: settled ? `None of ${a.total} ${label} found` : "Searching…" };
      if (a.ok === a.total) return { state: "ok", detail: `${a.ok} of ${a.total} ${label} online` };
      return { state: settled || running ? (a.ok === 0 ? "fault" : "partial") : "pending", detail: `${a.ok} of ${a.total} ${label} online` };
    };
    const env = group("environment", "climate & weather sources", [...E.weather, ...E.climate, ...E.sensors]);
    out.environment = env;
    out.surveillance = group("surveillance", "cameras", E.cameras);
    out.household = group("household", "locks, doors & alarm", [...E.locks, ...E.doors, ...E.alarm]);
    return out;
  }


  // Required operational signals: distinguish reachable-but-off from unreachable.
  // Alternatives are only used where a powered-down media device has a separate
  // controller. Ring MQTT's commStatus is checked independently of alarm mode.
  const READINESS_CHECKS = {
    network: [
      ["Fios internet", ["binary_sensor.living_room_fios_router_wan_status"], "on"],
    ],
    environment: [
      ["Living room AC link", ["binary_sensor.living_room_living_room_ac_connectivity"], "on"],
      ["Dining room AC link", ["binary_sensor.dining_room_dining_room_ac_connectivity"], "on"],
      ["Bedroom AC link", ["binary_sensor.bedroom_my_bedroom_ac_connectivity"], "on"],
      ["Nursery AC link", ["binary_sensor.herus_room_herus_ac_connectivity"], "on"],
      ["Guest AC link", ["binary_sensor.guest_bedroom_guest_room_ac_connectivity"], "on"],
      ["Basement dehumidifier", ["humidifier.basement_dehumidifier"]],
      ["Nursery humidity", ["sensor.herus_room_herus_nanit_humidity"]],
      ["Washer", ["sensor.basement_washer_machine_current_status"]],
      ["Dryer", ["sensor.basement_dryer_current_status"]],
    ],
    surveillance: [
      ["Nanit camera", ["camera.herus_room_herus_nanit_camera"]],
      ["Back of house camera", ["camera.back_of_house_back_of_house"]],
      ["Blink front camera", ["camera.front_of_house_front_of_house_live"]],
      ["Nanit sleep reporting", ["sensor.horus_nanit_sleep_status"]],
    ],
    household: [
      ["Ring alarm", ["alarm_control_panel.home_alarm"], "alarm"],
      ["Ring base station", ["sensor.home_alarm_info"], "comm"],
      ["Ring bridge", ["sensor.home_bridge_info"], "comm"],
      ["Ring keypad", ["sensor.entryway_keypad_info"], "comm"],
      ["Ring extender", ["sensor.home_range_extender_info"], "comm"],
      ["Ring front door", ["sensor.front_door_info"], "comm"],
      ["Ring back door", ["sensor.back_door_info"], "comm"],
      ["Ring staircase window", ["sensor.front_window_by_staircase_info"], "comm"],
      ["Ring window contact", ["binary_sensor.front_window_by_staircase"]],
      ["Blink alarm", ["alarm_control_panel.blink_home"]],
      ["Master bedroom Alexa", ["binary_sensor.bedroom_master_bdrm_spot_connectivity"], "on"],
      ["Nursery Alexa", ["binary_sensor.herus_room_heru_s_room_echo_dot_connectivity"], "on"],
      ["Kitchen Alexa", ["binary_sensor.kitchen_kitchen_dot_connectivity"], "on"],
      ["Living room Alexa", ["binary_sensor.living_room_living_room_dot_connectivity"], "on"],
      ["Bathroom Alexa", ["binary_sensor.half_bathroom_half_bathroom_dot_connectivity"], "on"],
      ["Guest Alexa", ["binary_sensor.guest_bedroom_guest_bdrm_spot_connectivity"], "on"],
      ["Living room Apple TV", ["remote.living_room_the_tv_in_the_living_room"]],
      // TV endpoints can be unavailable in normal standby. They are not boot prerequisites.
      // Keep their raw availability for device diagnostics; never infer that they are online.
      ["Family kiosk", ["sensor.entryway_fuller_family_kiosk_battery"]],
      ["Living room HomePods", ["remote.living_room_the_homepods_in_the_living_room","remote.living_room_2_the_homepods_in_the_living_room"]],
    ],
    intelligence: [
      ["Knicks feed", ["sensor.new_york_knicks"]],
      ["Nets feed", ["sensor.brooklyn_nets"]],
      ["Yankees feed", ["sensor.new_york_yankees"]],
      ["Mets feed", ["sensor.new_york_mets"]],
      ["Giants calendar", ["calendar.ny_giants"]],
      ["Jets calendar", ["calendar.ny_jets"]],
      ["Household watchdogs", ["sensor.horus_watchdogs"]],
      ["Nanit sound machine", ["media_player.herus_room_herus_nanit_sound_machine"]],
    ],
  };

  // Critical security entities are explicit, not inferred from arbitrary camera names.
  const CRITICAL_CHECKS = {
    surveillance: [
      ["Reolink front camera", ["camera.front_of_house_front_door_fluent"]],
      ["Blink alarm", ["alarm_control_panel.blink_home"]],
      ["Blink front doorbell", ["camera.front_of_house_front_door_bell_live"]],
      ["Blink back door", ["camera.back_of_house_back_door_live"]],
      ["Blink side", ["camera.side_of_the_house_side_of_house_2"]],
      ["Blink driveway left", ["camera.driveway_driveway_1_live"]],
      ["Blink driveway right", ["camera.driveway_driveway_2_live"]],
      ["Blink cellar", ["camera.cellar_doors_cellar_doors_live"]],
      ["Blink back of house", ["camera.back_of_house_back_of_house"]],
    ],
    household: [
      ...READINESS_CHECKS.household.filter(x=>x[0].startsWith("Ring ")),
      ["Front Schlage Encode Plus", ["lock.front_of_house_front_door"], "lock"],
      ["Back Schlage Encode Plus", ["lock.back_door"], "lock"],
      ["Ring front door contact", ["binary_sensor.front_door"]],
      ["Ring front door second contact", ["binary_sensor.front_door_2"]],
      ["Ring back door contact", ["binary_sensor.back_door"]],
    ],
    intelligence: [["Household watchdogs", ["sensor.horus_watchdogs"]]],
  };
  // Project SENTINEL bounded readiness (1.0.9). Battery Blink cameras are individually
  // degradable DEVICES; the Blink Live View integration only carries their streams.
  // Core, critical integrations, Reolink, the Blink alarm, Schlage and Ring stay hard
  // requirements. A degraded item is never counted healthy: the ring shows the true
  // percentage and the kiosk opens labelled degraded; devices then recover on their own.
  const DEGRADABLE_DEVICES = new Set(["Blink front doorbell","Blink back door","Blink side","Blink driveway left","Blink driveway right","Blink cellar","Blink back of house"]);
  const DEVICE_GRACE_MS = 120000;              // after Core connects: Blink coordinator's first refresh plus retries
  const CAMERA_INTEGRATION_GRACE_MS = 180000;  // after Core connects: several HA setup-retry cycles
  const DEGRADABLE_INTEGRATION_PREFIX = "blink_live integration (";
  function sentinelSuspended(hass, ids) {
    const cams = hass?.states?.["sensor.horus_blink_camera_health"]?.attributes?.cameras;
    return !!cams && ids.some(id => cams[id]?.suspend_playback === true);
  }
  function requiredFailures(hass,cfg,integrationReport,elapsed=0) {
    const failures={network:[],environment:[],surveillance:[],household:[],intelligence:[]};
    const degraded={network:[],environment:[],surveillance:[],household:[],intelligence:[]};
    const age=Number.isFinite(elapsed)&&elapsed>0?elapsed:0;
    const base=evaluate(hass,cfg,0);
    let total=3,healthy=["consciousness","network","intelligence"].filter(k=>base[k].state==="ok").length;
    const connected=base.consciousness.state==="ok";
    for(const [group,checks] of Object.entries(CRITICAL_CHECKS)){
      for(const [label,ids,rule] of checks){
        total++;
        const batteryCamera=group==="surveillance"&&DEGRADABLE_DEVICES.has(label);
        const suspended=batteryCamera&&sentinelSuspended(hass,ids);
        const ok=connected&&!suspended&&ids.some(id=>{
          const st=hass?.states?.[id];
          if(!st||BAD.has(st.state))return false;
          // Blink Live View can retain an idle state even while the device is offline.
          // An explicit offline attribute or SENTINEL hold is not healthy readiness.
          if(batteryCamera&&st.attributes?.online===false)return false;
          if(rule==="lock")return ["locked","unlocked","locking","unlocking","jammed","open","opening"].includes(st.state);
          if(rule==="alarm")return ["armed_home","armed_away","armed_night","armed_vacation","armed_custom_bypass","disarmed","arming","pending","triggered","disarming"].includes(st.state);
          if(rule==="comm")return String(st.attributes?.commStatus||"").toLowerCase()==="ok";
          return true;
        });
        if(ok)healthy++;
        else if(connected&&batteryCamera&&(suspended||age>=DEVICE_GRACE_MS))degraded[group].push(label);
        else failures[group].push(label);
      }
    }
    // One fixed inventory slot represents the required integration registry.
    // Sub-progress is the verified loaded/total ratio within that slot.
    // Its denominator never changes when the report first arrives or expires.
    total++;
    const validReport=connected&&integrationReport?.policy===2&&Array.isArray(integrationReport.blockers)&&Number.isInteger(integrationReport.total)&&Number.isInteger(integrationReport.loaded)&&integrationReport.total>0&&integrationReport.loaded>=0&&integrationReport.loaded<=integrationReport.total;
    if(!validReport){
      failures.intelligence.push("Critical integration health unverified");
    }else{
      healthy+=integrationReport.loaded/integrationReport.total;
      for(const b of integrationReport.blockers){
        if(typeof b==="string"&&b.startsWith(DEGRADABLE_INTEGRATION_PREFIX)&&age>=CAMERA_INTEGRATION_GRACE_MS)degraded.intelligence.push("Blink Live View streams");
        else failures.intelligence.push(b);
      }
      if(integrationReport.loaded!==integrationReport.total&&!integrationReport.blockers.length)failures.intelligence.push("Critical integrations still loading");
    }
    return {failures,healthy,total,degraded};
  }
  function strictEvaluate(hass,cfg,elapsed,report){
    const result=evaluate(hass,cfg,elapsed);
    if(result.consciousness.state!=="ok")return result;
    const {failures,degraded}=requiredFailures(hass,cfg,report,elapsed);
    for(const [group,names] of Object.entries(failures)){
      if(names.length)result[group]={state:"partial",detail:names[0]+(names.length>1?" +"+(names.length-1)+" pending":" — unverified"),blockers:names};
      else if(degraded[group].length)result[group]={state:"partial",degraded:true,detail:"Degraded — "+degraded[group][0]+(degraded[group].length>1?" +"+(degraded[group].length-1):"")+" unavailable",blockers:[],unavailable:degraded[group].slice()};
      else if(["environment","surveillance","household"].includes(group))result[group]={state:"ok",detail:group==="environment"?(report?.policy===2?"Optional device status audited":"Optional devices do not block startup"):"Required security checks passed"};
    }
    return result;
  }

  function readinessProgress(hass, cfg, report, statuses, elapsed=0) {
    const {healthy, total, failures, degraded} = requiredFailures(hass, cfg, report, elapsed);
    const complete = STATUS_DEFS.every(s => statuses[s.id]?.state === "ok") && healthy === total && report?.policy===2 && Array.isArray(report.blockers) && report.blockers.length===0;
    const unavailable = Object.values(degraded).flat();
    const releasable = !complete && unavailable.length > 0 && report?.policy===2 && Array.isArray(report.blockers) &&
      Object.values(failures).every(x => x.length === 0) &&
      STATUS_DEFS.every(s => statuses[s.id]?.state === "ok" || statuses[s.id]?.degraded === true);
    return {healthy, total, complete, releasable, unavailable, fraction: complete ? 1 : Math.min(.99, healthy / Math.max(1, total))};
  }

  // Verified target is independent of display pacing. Never skip an integer even after a long frame.
  function nextProgress(shown, fraction, verified, elapsed) {
    const target = verified ? 100 : Math.floor(clamp(Number(fraction)||0,0,.99)*100+1e-9);
    const current = clamp(Number(shown)||0,0,verified?100:99);
    const gap = target-current;
    if(gap<=0)return current;
    const rate=clamp(4+gap*.16,4,12);
    return Math.min(target,current+Math.min(.48,Math.max(0,Math.min(40,elapsed))*rate/1000));
  }
  const PROGRESS_KEY="horus:readiness:checkpoint:v1";
  function readProgressCheckpoint(){
    try{
      const p=JSON.parse(sessionStorage.getItem(PROGRESS_KEY)||"null"),t=Date.now();
      return p&&Number.isInteger(p.percent)&&p.percent>=0&&p.percent<=99&&Number.isFinite(p.at)&&p.at<=t&&t-p.at<900000?p.percent:0;
    }catch(_){return 0;}
  }
  function saveProgressCheckpoint(percent){
    try{sessionStorage.setItem(PROGRESS_KEY,JSON.stringify({percent:Math.min(99,Math.floor(percent)),at:Date.now()}));}catch(_){}
  }
  function clearProgressCheckpoint(){try{sessionStorage.removeItem(PROGRESS_KEY);}catch(_){}}

  function coreUpdateInProgress(hass, cfg) {
    for (const id of cfg.entities.core_update || []) {
      const st = hass && hass.states && hass.states[id];
      if (st && st.attributes && (st.attributes.in_progress === true || typeof st.attributes.in_progress === "number")) return true;
    }
    return false;
  }

  // ------------------------------------------------------------------
  // Styles (scoped in a shadow root; font-face registered on document)
  // ------------------------------------------------------------------
  const CSS = `
  :host{all:initial}
  .root{position:fixed;inset:0;z-index:2147483000;color:#ede1c4;font-family:"Horus Inter",Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
    background:#030204;overflow:hidden;opacity:1;
    -webkit-tap-highlight-color:transparent;user-select:none;cursor:default;contain:strict;transition:opacity .6s ease}
  .root.leaving{pointer-events:none}
  .root::before{content:"";position:absolute;inset:0;background:radial-gradient(120% 90% at 50% 42%,#1a130b 0%,#0a0806 46%,#050407 100%);opacity:0;transition:opacity 2.4s ease}
  .root:not(.phase-darkness):not(.phase-init)::before{opacity:1}
  .tex{position:absolute;inset:-4%;background-size:cover;background-position:center;opacity:0;transition:opacity 3.2s ease;
    -webkit-mask-image:radial-gradient(60% 70% at 50% 48%,transparent 30%,#000 75%);mask-image:radial-gradient(60% 70% at 50% 48%,transparent 30%,#000 75%)}
  .phase-invocation .tex,.phase-eye .tex,.phase-consciousness .tex,.phase-arrival .tex{opacity:.38}
  canvas{position:absolute;inset:0;width:100%;height:100%}
  svg{overflow:visible}
  .stage{position:absolute;left:50%;top:var(--stage-y,47%);width:var(--stage,min(64vh,70vw));aspect-ratio:1;transform:translate(-50%,-50%);transition:top 1.2s cubic-bezier(.6,0,.2,1),width 1.2s cubic-bezier(.6,0,.2,1)}
  .stage svg{width:100%;height:100%;display:block}
  .geometry .ring,.geometry .phi{stroke-dasharray:3000;stroke-dashoffset:3000;transition:stroke-dashoffset 2.6s cubic-bezier(.4,0,.2,1),opacity 1s}
  .geometry .decan,.geometry .hour-star,.geometry .petal{opacity:0;transition:opacity .9s ease}
  .lit .geometry .ring,.lit .geometry .phi{stroke-dashoffset:0}
  .lit .geometry .decan{opacity:1}.lit .geometry .petal{opacity:1}.lit .geometry .hour-star{opacity:1}
  .geo-spin{transform-origin:0 0;animation:spin 240s linear infinite}
  .geo-counter{transform-origin:0 0;animation:spin 360s linear infinite reverse}
  @keyframes spin{to{transform:rotate(360deg)}}
  .wedjat-part{opacity:0;transition:transform 1.25s cubic-bezier(.16,.9,.24,1),opacity .9s ease,filter 1.2s ease}
  .wedjat-part.in{opacity:1}
  .wedjat-part.ok{filter:drop-shadow(0 0 10px rgba(255,181,71,.55)) brightness(1.12)}
  .wedjat-part.partial{filter:drop-shadow(0 0 6px rgba(224,120,42,.6)) brightness(.85)}
  .wedjat-part.fault{filter:drop-shadow(0 0 6px rgba(181,69,42,.7)) brightness(.6) saturate(.6)}
  .wedjat-part.dim{opacity:.28}
  .readiness-build{position:absolute;bottom:12px;right:16px;font-size:10px;letter-spacing:.12em;color:#8f7c5c;pointer-events:none}
  .readiness-ring{opacity:0;transition:opacity .6s;pointer-events:none}
  .readiness-ring.active{opacity:1}
  .readiness-track{fill:none;stroke:#7e6333;stroke-width:5;opacity:.38}
  .readiness-fill{fill:none;stroke:#ffce72;stroke-width:8;stroke-linecap:round;filter:drop-shadow(0 0 12px #e9a832);transition:none}
  .readiness-ring.waiting .readiness-fill{animation:breathe 2.4s ease-in-out infinite}
  .readiness-number{font-size:36px;letter-spacing:3px;fill:#eac780;text-anchor:middle;font-family:system-ui,sans-serif}
  .readiness-complete .readiness-fill{stroke:#fff0b3;filter:drop-shadow(0 0 21px #ffc85a)}
  .readiness-ring.active~.wedjat{filter:drop-shadow(0 0 var(--readiness-glow,0px) rgba(255,190,73,.65))}
  @media(prefers-reduced-motion:reduce){.readiness-fill,.readiness-ring{transition:none}}
  .wedjat-iris{transition:opacity 1.4s ease}
  .ignite .wedjat-iris{opacity:1}
  .ignite .wedjat-glint{opacity:.9}
  .halo{position:absolute;left:50%;top:var(--stage-y,47%);width:var(--stage,min(64vh,70vw));aspect-ratio:1;transform:translate(-50%,-50%) scale(.4);border-radius:50%;
    background:radial-gradient(circle,rgba(255,181,71,.30) 0%,rgba(255,181,71,.10) 28%,transparent 62%);opacity:0;transition:opacity 1.6s ease,transform 2.2s cubic-bezier(.2,.8,.2,1);pointer-events:none}
  .ignite~.halo,.halo.on{opacity:1;transform:translate(-50%,-50%) scale(1)}
  .columns{position:absolute;top:7vh;bottom:9vh;width:clamp(34px,5.2vw,74px);display:flex;flex-direction:column;align-items:center;gap:1.1vh;color:#b8893b}
  .columns.l{left:clamp(14px,3.4vw,56px)}.columns.r{right:clamp(14px,3.4vw,56px)}
  .columns::before,.columns::after{content:"";position:absolute;top:-2vh;bottom:-2vh;width:1px;background:linear-gradient(transparent,rgba(184,137,59,.45),transparent)}
  .columns::before{left:-8px}.columns::after{right:-8px}
  .columns svg{width:100%;flex:0 0 auto;opacity:.10;transition:opacity .8s ease,color .8s ease,filter .8s}
  .columns svg.lit{opacity:.95;color:#f3dfa6;filter:drop-shadow(0 0 6px rgba(255,181,71,.55))}
  .columns svg.ember{opacity:.55;color:#d9b062;filter:none}
  .frieze{position:absolute;left:12vw;right:12vw;height:clamp(18px,2.6vh,30px);color:#b8893b;opacity:0;transition:opacity 1.6s ease;display:flex;justify-content:center}
  .frieze.t{top:2.6vh}.frieze.b{bottom:2.6vh}
  .frieze svg{height:100%}
  .lit-frame .frieze{opacity:.55}
  .status{position:absolute;inset:0;pointer-events:none}
  .node{position:absolute;width:clamp(220px,25vw,380px);opacity:0;transform:translateY(8px);transition:opacity .7s ease,transform .7s ease}
  .node.in{opacity:1;transform:none}
  .node .row{display:flex;align-items:baseline;gap:.6em}
  .node .frac{font-size:clamp(12px,1.15vw,16px);letter-spacing:.08em;color:#b8893b;font-weight:500;min-width:2.6em}
  .node .t{font-size:clamp(13px,1.4vw,19px);letter-spacing:.14em;line-height:1.25;text-transform:uppercase;font-weight:500;color:#988b75;transition:color .8s,text-shadow .8s}
  .node .pip{display:inline-block;width:.55em;height:.55em;border-radius:50%;margin-right:.5em;background:#3a2c16;box-shadow:0 0 0 1px #b8893b inset;vertical-align:middle;transform:translateY(-.1em)}
  .node.ok .pip{background:#ffb547;box-shadow:0 0 10px #ffb547}
  .node.partial .pip,.node.fault .pip{background:#3a2c16;box-shadow:0 0 0 1px #b8893b inset}
  .node.pending .pip{animation:breathe 1.6s ease-in-out infinite}
  .node.ok .t{color:#ffdc78;text-shadow:0 0 12px #e4af55,0 0 24px #c88b3655}
  .node.left{text-align:right}.node.left .row{flex-direction:row-reverse}
  .node.left .pip{margin-right:0;margin-left:.5em}
  @keyframes breathe{50%{opacity:.35}}
  .leaders{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
  .leaders path{fill:none;stroke:#b8893b;stroke-width:1;stroke-opacity:.0;transition:stroke-opacity .8s}
  .leaders path.in{stroke-opacity:.38}
  .leaders path.ok{stroke:#ffb547;stroke-opacity:.6}
  .arrival{position:absolute;left:50%;top:50%;width:min(88vw,1280px);transform:translate(-50%,-50%);opacity:0;transition:opacity 1s ease;pointer-events:none}
  .arrival svg{width:100%;display:block}
  .arrival .feather{transform-box:fill-box;transition:transform 1.3s cubic-bezier(.2,.9,.25,1),opacity .9s}
  .arrival:not(.open) .feather{transform:scaleX(0);opacity:0}
  .arrival .feather[data-side="-1"]{transform-origin:right center}.arrival .feather[data-side="1"]{transform-origin:left center}
  .arrival .wing-band{transition:clip-path 1.2s cubic-bezier(.2,.9,.25,1)}
  .arrival:not(.open) .wing-band{clip-path:inset(0 50% 0 50%)}
  .arrival .wm{opacity:0;transition:opacity 1.3s ease .35s}
  .arrival.open .wm{opacity:1}
  .arrival .wm-letter{stroke-dasharray:420;stroke-dashoffset:420;transition:stroke-dashoffset 1.6s cubic-bezier(.5,0,.2,1)}
  .arrival.open .wm-letter{stroke-dashoffset:0}
  .arrival .sub{opacity:0;transition:opacity 1.1s ease 1.0s}
  .arrival.open .sub{opacity:1}
  .phase-arrival .arrival{opacity:1}
  .root.strict-loading .arrival{visibility:hidden!important;opacity:0!important;transition:none!important;display:none!important}
  .root.no-title .arrival{display:none!important;visibility:hidden!important;opacity:0!important;transition:none!important}
  .phase-arrival .node,.phase-arrival .leaders{opacity:0!important;transition:opacity .6s}
  .stage{transition:top 1.2s cubic-bezier(.6,0,.2,1),width 1.2s cubic-bezier(.6,0,.2,1),opacity .9s ease}
  .phase-arrival .stage{--stage:min(30vh,30vw);--stage-y:46%;opacity:0}
  .phase-arrival .halo{opacity:.0}
  .caption{position:absolute;left:0;right:0;bottom:clamp(40px,8vh,90px);text-align:center;font-size:clamp(12px,1.3vw,17px);letter-spacing:.32em;text-transform:uppercase;color:#d9b062;font-weight:300;opacity:0;transition:opacity .8s}
  .caption.on{opacity:.9}
  .caption .tr{text-transform:none;letter-spacing:.12em;font-style:italic;font-family:"Noto Serif","Noto Sans",Georgia,serif;font-size:1.25em}
  .caption .tl{display:block;margin-top:.7em;font-size:.8em;letter-spacing:.12em;text-transform:none;color:#8f7c5c;font-style:italic}
  .skip{position:absolute;right:clamp(16px,3vw,40px);bottom:clamp(14px,2.4vh,28px);font:inherit;font-size:12px;letter-spacing:.24em;text-transform:uppercase;color:#8f7c5c;background:none;border:1px solid rgba(184,137,59,.3);border-radius:999px;padding:.7em 1.3em;min-height:44px;cursor:pointer;opacity:0;transition:opacity .8s}
  .skip.on{opacity:.8}
  .skip:focus-visible{outline:2px solid #ffb547;outline-offset:3px}
  .sim{position:absolute;left:50%;top:10px;transform:translateX(-50%);font-size:11px;letter-spacing:.2em;text-transform:uppercase;color:#e0782a;border:1px solid rgba(224,120,42,.5);padding:.3em .9em;border-radius:999px;background:rgba(5,4,7,.7)}
  .iris{position:absolute;inset:0;pointer-events:none}
  /* portrait / phone composition */
  @media (max-aspect-ratio:1/1){
    .stage{--stage:min(80vw,42vh);--stage-y:27%}
    .columns{display:none}
    .node{width:43vw}
    .node .t{font-size:clamp(11px,3.1vw,17px);letter-spacing:.1em}
    .node .frac{font-size:clamp(10px,2.6vw,14px);min-width:2.2em}
    .node .d{font-size:clamp(11px,2.9vw,15px);padding-left:calc(2.2em + .6em)}
    .frieze{left:6vw;right:6vw}
  }
  @media (prefers-reduced-motion:reduce){
    *,*::before,*::after{transition-duration:.01ms!important;animation:none!important}
  }`;

  // ------------------------------------------------------------------
  // Small DOM helpers
  // ------------------------------------------------------------------
  function el(tag, attrs, parent) {
    const n = document.createElement(tag);
    if (attrs) for (const k in attrs) {
      if (k === "class") n.className = attrs[k];
      else if (k === "text") n.textContent = attrs[k];
      else n.setAttribute(k, attrs[k]);
    }
    if (parent) parent.appendChild(n);
    return n;
  }
  function svgFrom(markup, viewBox, cls) {
    const wrap = document.createElement("div");
    wrap.innerHTML = `<svg xmlns="${NS}" viewBox="${viewBox}"${cls ? ` class="${cls}"` : ""}>${markup}</svg>`;
    return wrap.firstChild;
  }

  // ------------------------------------------------------------------
  // Particle field (canvas) — motes, convergence, shockwaves, energy pulses
  // ------------------------------------------------------------------
  class Field {
    constructor(canvas, reduced) {
      this.c = canvas; this.g = canvas.getContext("2d", { alpha: true });
      this.reduced = reduced; this.p = []; this.waves = []; this.pulses = [];
      this.attract = 0; this.center = [0, 0]; this.alive = true; this.visible = 0; this.last = now();
      this.resize(); this.seed();
      this._loop = this.loop.bind(this);
      if (!reduced) requestAnimationFrame(this._loop);
    }
    resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      this.dpr = dpr; this.w = this.c.clientWidth || innerWidth; this.h = this.c.clientHeight || innerHeight;
      this.c.width = Math.round(this.w * dpr); this.c.height = Math.round(this.h * dpr);
    }
    seed() {
      const n = Math.round(clamp((this.w * this.h) / 9000, 40, 150));
      this.p = Array.from({ length: n }, () => this.mote(true));
    }
    mote(anywhere) {
      return { x: Math.random() * this.w, y: anywhere ? Math.random() * this.h : this.h + 10, r: Math.random() * 1.6 + 0.3,
        vx: (Math.random() - 0.5) * 0.08, vy: -(Math.random() * 0.16 + 0.03), tw: Math.random() * 6.28, a: Math.random() * 0.6 + 0.2 };
    }
    wave(x, y, max) { this.waves.push({ x, y, r: 0, max: max || Math.max(this.w, this.h) * 0.6, t: 0 }); }
    pulse(x1, y1, x2, y2, color) { this.pulses.push({ x1, y1, x2, y2, t: 0, color: color || "255,181,71" }); }
    loop() {
      if (!this.alive) return;
      const t = now(); const dt = Math.min(48, t - this.last); this.last = t;
      if (!document.hidden) this.draw(dt);
      requestAnimationFrame(this._loop);
    }
    draw(dt) {
      const g = this.g, d = this.dpr;
      g.setTransform(d, 0, 0, d, 0, 0);
      g.clearRect(0, 0, this.w, this.h);
      g.globalCompositeOperation = "lighter";
      const [cx, cy] = this.center;
      for (const m of this.p) {
        if (this.attract > 0) {
          const dx = cx - m.x, dy = cy - m.y, dd = Math.hypot(dx, dy) + 1;
          m.vx += (dx / dd) * 0.02 * this.attract; m.vy += (dy / dd) * 0.02 * this.attract;
          m.vx *= 0.985; m.vy *= 0.985;
          if (dd < 30 && this.attract > 0.5) Object.assign(m, this.mote(false), { y: Math.random() * this.h, x: Math.random() < 0.5 ? -5 : this.w + 5 });
        }
        m.x += m.vx * dt * 0.6; m.y += m.vy * dt * 0.6; m.tw += dt * 0.002;
        if (m.y < -10 || m.x < -20 || m.x > this.w + 20) Object.assign(m, this.mote(false));
        const a = m.a * (0.55 + 0.45 * Math.sin(m.tw)) * this.visible;
        if (a <= 0.01) continue;
        g.fillStyle = `rgba(255,${190 + (m.r * 20) | 0},110,${a})`;
        g.beginPath(); g.arc(m.x, m.y, m.r, 0, 6.283); g.fill();
      }
      for (let i = this.waves.length - 1; i >= 0; i--) {
        const w = this.waves[i]; w.t += dt; w.r = w.max * (1 - Math.pow(1 - Math.min(1, w.t / 1800), 3));
        const a = Math.max(0, 1 - w.t / 1800) * 0.5;
        g.strokeStyle = `rgba(255,190,100,${a})`; g.lineWidth = 2;
        g.beginPath(); g.arc(w.x, w.y, w.r, 0, 6.283); g.stroke();
        if (w.t > 1800) this.waves.splice(i, 1);
      }
      for (let i = this.pulses.length - 1; i >= 0; i--) {
        const p = this.pulses[i]; p.t += dt; const k = Math.min(1, p.t / 900);
        const e = 1 - Math.pow(1 - k, 2);
        const x = p.x1 + (p.x2 - p.x1) * e, y = p.y1 + (p.y2 - p.y1) * e;
        const grd = g.createRadialGradient(x, y, 0, x, y, 14);
        grd.addColorStop(0, `rgba(${p.color},${0.95 * (1 - k * 0.6)})`); grd.addColorStop(1, `rgba(${p.color},0)`);
        g.fillStyle = grd; g.beginPath(); g.arc(x, y, 14, 0, 6.283); g.fill();
        if (k >= 1) this.pulses.splice(i, 1);
      }
      g.globalCompositeOperation = "source-over";
    }
    stop() { this.alive = false; this.p = []; this.waves = []; this.pulses = []; }
  }

  // ------------------------------------------------------------------
  // The overlay
  // ------------------------------------------------------------------
  class Overlay {
    constructor(opts) {
      this.o = opts; this.art = opts.art; this.cfg = opts.cfg;
      this.reduced = !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches) || opts.reducedMotion === true;
      this.t0 = now(); this.phase = "init"; this.statusState = {};
      this.host = document.createElement("horus-awakening");
      this.host.setAttribute("role", "status");
      this.host.setAttribute("aria-label", `${this.cfg.title} is starting`);
      this.shadow = this.host.attachShadow({ mode: "open" });
      el("style", { text: CSS }, this.shadow);
      this.root = el("div", { class: "root" }, this.shadow);
      this.build();
      (document.documentElement || document.body).appendChild(this.host);
      this.layout();
      this._onResize = () => { this.field && this.field.resize(); this.layout(); };
      addEventListener("resize", this._onResize);
      this._onSkip = (e) => { if (e.type === "keydown" && !["Enter", " ", "Escape"].includes(e.key)) return; this.o.onSkip && this.o.onSkip(); };
      this.root.addEventListener("pointerup", this._onSkip);
      this.shadow.addEventListener("keydown", this._onSkip);
    }

    build() {
      const A = this.art, r = this.root;
      this.tex = el("div", { class: "tex" }, r);
      if (this.o.textureUrl) {
        const img = new Image();
        img.onload = () => { this.tex.style.backgroundImage = `url("${this.o.textureUrl}")`; };
        img.src = this.o.textureUrl; // failure simply leaves the CSS-only background
      }
      this.canvas = el("canvas", {}, r);
      // friezes (ankh-djed-was repeated) — temple framing
      for (const pos of ["t", "b"]) {
        const f = el("div", { class: `frieze ${pos}` }, r);
        let m = ""; const reps = 9;
        for (let i = 0; i < reps; i++) m += `<g transform="translate(${i * (A.friezeWidth + 60)},0)">${A.frieze}</g>`;
        f.appendChild(svgFrom(`<defs>${A.defs}</defs><g fill="currentColor" style="color:currentColor">${m}</g>`, `0 0 ${reps * (A.friezeWidth + 60) - 60} 100`));
      }
      // vertical inscription columns: the back-protection formula, sign by sign
      this.colSigns = [];
      const signs = []; A.inscription.replace(/data-sign="([A-Z0-9]+)"/g, (_, c) => signs.push(c));
      for (const side of ["l", "r"]) {
        const col = el("div", { class: `columns ${side}`, "aria-hidden": "true" }, r);
        for (const c of signs) {
          const s = svgFrom(`<defs>${A.defs}</defs><use href="#hg-${c}" width="100" height="100"/>`, "0 0 100 100");
          s.style.color = "#b8893b"; col.appendChild(s); this.colSigns.push(s);
        }
      }
      this.leaders = document.createElementNS(NS, "svg"); this.leaders.setAttribute("class", "leaders"); r.appendChild(this.leaders);
      // central emblem
      this.stage = el("div", { class: "stage" }, r);
      const emblem = `<defs>${A.defs}</defs>
        <g class="geometry"><g class="geo-spin">${A.geometry}</g></g>
        <g class="readiness-ring" aria-hidden="true"><circle class="readiness-track" r="422"/><circle class="readiness-fill" r="422" pathLength="100" stroke-dasharray="0 100" transform="rotate(-90)"/><text class="readiness-number" x="0" y="375">0%</text></g>
        <g class="wedjat">${A.wedjat}</g>`;
      this.svg = svgFrom(emblem, "-500 -500 1000 1000");
      this.stage.appendChild(this.svg);
      this.halo = el("div", { class: "halo" }, r);
      this.parts = {};
      this.svg.querySelectorAll(".wedjat-part").forEach((p) => {
        const id = p.getAttribute("data-part"); this.parts[id] = p;
        const [dx, dy, rot] = PART_FROM[id] || [0, 0, 0];
        p.style.transform = `translate(${dx}px,${dy}px) rotate(${rot}deg) scale(.72)`;
      });
      // status nodes
      this.status = el("div", { class: "status" }, r);
      this.nodes = {};
      STATUS_DEFS.forEach((s, i) => {
        const n = el("div", { class: "node pending " + (i < 3 ? "left" : "right") }, this.status);
        const row = el("div", { class: "row" }, n);
        el("span", { class: "frac", text: s.frac }, row);
        const t = el("span", { class: "t" }, row);
        el("span", { class: "pip" }, t); t.appendChild(document.createTextNode(s.pending));
        this.nodes[s.id] = n;
      });
      // arrival lockup
      this.arrival = el("div", { class: "arrival", "aria-hidden": "true" }, r);
      const W = 1800, wmW = A.wordmarkWidth, tW = A.taglineWidth, hW = A.householdWidth;
      const arr = `<defs>${A.defs}<linearGradient id="hz-glint" gradientUnits="userSpaceOnUse" x1="-420" y1="0" x2="-120" y2="0">
          <stop offset="0" stop-color="#fff4d6" stop-opacity="0"/><stop offset=".5" stop-color="#fffaf0" stop-opacity="1"/><stop offset="1" stop-color="#fff4d6" stop-opacity="0"/>
          <animateTransform class="glint-anim" attributeName="gradientTransform" type="translate" from="0 0" to="${wmW + 700} 0" dur="2.2s" begin="indefinite" fill="freeze"/></linearGradient></defs>
        <g transform="translate(${W / 2},150)">${A.wingedDisk}</g>
        <g class="wm" transform="translate(${(W - wmW) / 2},330)" style="color:#d9b062">${A.wordmark}</g>
        <g class="wm" transform="translate(${(W - wmW) / 2},330)">${A.wordmark.replace(/currentColor/g, "url(#hz-glint)")}</g>
        <g class="sub"><path transform="translate(${(W - tW) / 2},520)" d="${A.tagline}" fill="#ede1c4" fill-opacity=".86"/>
        <path d="M${W / 2 - 260},560 H${W / 2 - 40} M${W / 2 + 40},560 H${W / 2 + 260}" stroke="#b8893b" stroke-opacity=".5" stroke-width="1.5"/>
        <circle cx="${W / 2}" cy="560" r="4" fill="#d9b062"/>
        <path transform="translate(${(W - hW) / 2},612)" d="${A.household}" fill="#d9b062" fill-opacity=".8"/></g>`;
      if (!this.o.strict && !this.o.noTitle) this.arrival.appendChild(svgFrom(arr, `0 0 ${W} 660`));
      else this.arrival.style.display = "none";
      this.caption = el("div", { class: "caption", "aria-live": "polite" }, r);
      if (this.o.strict) el("span", {class:"readiness-build", text:`ILLUMINATED ${VERSION}`}, r);
      this.skipBtn = el("button", { class: "skip", type: "button", text: "Enter" }, r);
      if (this.o.simulated) el("div", { class: "sim", text: "Simulated system — design preview" }, r);
      this.iris = document.createElementNS(NS, "svg"); this.iris.setAttribute("class", "iris"); r.appendChild(this.iris);
      this.field = new Field(this.canvas, this.reduced);
    }

    layout() {
      // position status nodes around the emblem (landscape) or in a grid below it (portrait)
      const vw = innerWidth, vh = innerHeight, portrait = vh > vw;
      const sr = this.stage.getBoundingClientRect();
      const cx = sr.left + sr.width / 2, cy = sr.top + sr.height / 2;
      this.field && (this.field.center = [cx, cy]);
      let rowTop = sr.bottom + Math.max(8, vh * 0.012), rowH = 0;
      STATUS_DEFS.forEach((s, i) => {
        const n = this.nodes[s.id];
        if (portrait) {
          const col = i % 2;
          n.classList.remove("left"); n.classList.add("right");
          if (col === 0 && i > 0) { rowTop += rowH + Math.max(8, vh * 0.014); rowH = 0; }
          n.style.left = `${col === 0 ? 5 : 52}vw`; n.style.top = `${rowTop}px`;
          rowH = Math.max(rowH, n.offsetHeight || 60);
        } else {
          const left = i < 3, row = i % 3;
          const y = cy + (row - 1) * Math.min(sr.height * 0.36, 150) - 20;
          n.style.top = `${y}px`;
          const nw = n.offsetWidth || 280;
          const gap = Math.max(24, sr.width * 0.06);
          if (left) n.style.left = `${Math.max(vw * 0.085, sr.left - gap - nw)}px`;
          else n.style.left = `${Math.min(vw * 0.915 - nw, sr.right + gap)}px`;
        }
      });
      this.drawLeaders();
    }

    anchorScreen(part) {
      const [x, y] = PART_ANCHOR[part];
      const m = this.svg.getScreenCTM && this.svg.getScreenCTM();
      if (!m) return [innerWidth / 2, innerHeight / 2];
      return [m.a * x + m.c * y + m.e, m.b * x + m.d * y + m.f];
    }

    drawLeaders() {
      const L = this.leaders; while (L.firstChild) L.removeChild(L.firstChild);
      this.leaderPaths = {};
      STATUS_DEFS.forEach((s) => {
        const n = this.nodes[s.id]; const b = n.getBoundingClientRect();
        const [ax, ay] = this.anchorScreen(s.part);
        const left = n.classList.contains("left");
        const portrait = innerHeight > innerWidth;
        const tx = portrait ? b.left + 8 : (left ? b.right + 10 : b.left - 10), ty = portrait ? b.top : b.top + 10;
        const mx = portrait ? ax : (ax + tx) / 2;
        const p = document.createElementNS(NS, "path");
        p.setAttribute("d", `M${ax},${ay} C${mx},${ay} ${mx},${ty} ${tx},${ty}`);
        const prev = this.statusState[s.id];
        p.setAttribute("class", (n.classList.contains("in") ? "in " : "") + (prev === "ok" ? "ok" : ""));
        L.appendChild(p); this.leaderPaths[s.id] = { p, ax, ay, tx, ty };
      });
    }

    setPhase(ph) {
      if (ph === "arrival" && (this.o.strict || this.o.noTitle)) return false;
      this.phase = ph;
      this.root.className = `root phase-${ph}` + ["lit-frame","strict-loading","no-title"].filter(c => this.root.classList.contains(c)).map(c => " " + c).join("");
      if (window.__HORUS_BRANDING__) window.__HORUS_BRANDING__.phase = ph;
    }

    progress_(p) {
      const ring=this.svg.querySelector(".readiness-ring");
      if(!ring||this.dead)return;
      ring.classList.add("active");
      this._progressTarget=p.complete?1:clamp(p.fraction,0,.99);
      this._progressVerified=p.complete===true;
      if(this._progressShown==null)this._progressShown=(this.o.strict?readProgressCheckpoint():0)/100;
      if(!this._progressVerified&&this._progressShown>0.99)this._progressShown=.99;
      const paint=()=>{
        const v=this._progressShown*100;
        const n=this._progressVerified&&v===100?100:Math.min(99,Math.floor(v+1e-9));
        ring.querySelector(".readiness-fill").setAttribute("stroke-dasharray",`${this.reduced?n:v} 100`);
        ring.querySelector(".readiness-number").textContent=`${n}%`;
        ring.classList.toggle("readiness-complete",this._progressVerified&&n===100);
        ring.classList.toggle("waiting",!this._progressVerified&&Math.floor(this._progressTarget*100+1e-9)<=n);
        this.svg.style.setProperty("--readiness-glow",`${v*.16}px`);
        if(this.o.strict&&(this._savedPercent!==n||now()-(this._savedAt||0)>1000)){
          saveProgressCheckpoint(n);this._savedPercent=n;this._savedAt=now();
        }
      };
      paint();
      if(this._progressFrame!=null)return;
      let last=now();
      const tick=t=>{
        this._progressFrame=null;
        if(this.dead)return;
        this._progressShown=nextProgress(this._progressShown*100,this._progressTarget,this._progressVerified,t-last)/100;
        last=t;paint();
        const target=this._progressVerified?100:Math.floor(this._progressTarget*100+1e-9);
        if(this._progressShown*100+1e-9<target)this._progressFrame=requestAnimationFrame(tick);
      };
      const target=this._progressVerified?100:Math.floor(this._progressTarget*100+1e-9);
      if(this._progressShown*100+1e-9<target)this._progressFrame=requestAnimationFrame(tick);
    }

    caption_(text, sub, translit) {
      const key = JSON.stringify([text, sub, translit]);
      if (this._captionKey === key) return;
      this._captionKey = key;
      this.caption.textContent = "";
      if (text) el("span", { class: translit ? "tr" : "", text }, this.caption);
      if (sub) { const s = el("span", { class: "tl", text: sub }); this.caption.appendChild(s); }
      this.caption.classList.toggle("on", !!text);
    }

    async darkness(ms) {
      this.setPhase("darkness");
      const f = this.field; const t0 = now();
      while (now() - t0 < ms) { f.visible = clamp((now() - t0) / ms, 0, 1) * 0.8; await sleep(50); }
      f.visible = 0.8;
      this.colSigns.forEach((s, i) => { if (i % 3 === 0) s.classList.add("ember"); });
    }

    async invocation(ms) {
      this.setPhase("invocation");
      this.root.classList.add("lit-frame");
      this.svg.classList.add("lit");
      const half = this.colSigns.length / 2;
      const step = ms / Math.max(1, half);
      for (let i = 0; i < half; i++) {
        this.colSigns[i].classList.add("lit"); this.colSigns[i + half].classList.add("lit");
        setTimeout(() => { this.colSigns[i] && this.colSigns[i].classList.replace("lit", "ember"); this.colSigns[i + half] && this.colSigns[i + half].classList.replace("lit", "ember"); }, 900);
        await sleep(step);
      }
    }

    async eye(ms) {
      this.setPhase("eye");
      this.field.attract = 1;
      const order = ["half", "quarter", "eighth", "sixteenth", "thirtysecond", "sixtyfourth"];
      const step = (ms * 0.7) / order.length;
      for (const id of order) {
        const p = this.parts[id]; p.classList.add("in"); p.style.transform = "none";
        await sleep(step);
      }
      await sleep(ms * 0.3);
      this.field.attract = 0;
      this.svg.classList.add("ignite"); this.halo.classList.add("on");
      const sr = this.stage.getBoundingClientRect();
      this.field.wave(sr.left + sr.width / 2, sr.top + sr.height / 2);
      this.colSigns.forEach((s) => s.classList.replace("ember", "lit"));
      setTimeout(() => this.colSigns.forEach((s) => s.classList.replace("lit", "ember")), 1400);
    }

    revealStatuses(stagger) {
      this.setPhase("consciousness");
      this.layout();
      STATUS_DEFS.forEach((s, i) => setTimeout(() => {
        this.nodes[s.id].classList.add("in");
        const lp = this.leaderPaths[s.id]; lp && lp.p.classList.add("in");
      }, i * stagger));
    }

    applyStatus(results) {
      for (const s of STATUS_DEFS) {
        const r = results[s.id]; if (!r) continue;
        const n = this.nodes[s.id];
        const prev = this.statusState[s.id];
        if (prev !== r.state) {
          n.classList.remove("pending", "ok", "partial", "fault"); n.classList.add(r.state);
          const t = n.querySelector(".t"); t.lastChild.textContent = r.state === "ok" ? s.done : s.pending;
          const part = this.parts[s.part];
          part.classList.remove("ok", "partial", "fault"); if (r.state !== "pending") part.classList.add(r.state);
          const lp = this.leaderPaths && this.leaderPaths[s.id];
          if (lp) {
            lp.p.classList.toggle("ok", r.state === "ok");
            if (r.state !== "pending" && n.classList.contains("in"))
              this.field.pulse(lp.ax, lp.ay, lp.tx, lp.ty, r.state === "ok" ? "255,181,71" : r.state === "partial" ? "224,120,42" : "181,69,42");
          }
          this.statusState[s.id] = r.state;
        }
        if (prev !== r.state) this._dirty = true;
      }
      if (this._dirty && innerHeight > innerWidth) { this._dirty = false; this.layout(); }
    }

    async arrive(ms) {
      if (this.o.strict || this.o.noTitle) return;
      this.setPhase("arrival");
      requestAnimationFrame(() => this.arrival.classList.add("open"));
      setTimeout(() => { const g = this.arrival.querySelector(".glint-anim"); try { g && g.beginElement(); } catch (_) { /* SMIL unsupported */ } }, 700);
      const sr = this.stage.getBoundingClientRect();
      this.field.wave(innerWidth / 2, innerHeight / 2, Math.max(innerWidth, innerHeight));
      this.caption_("");
      await sleep(ms);
    }

    async release(ms) {
      // The eye opens onto the home: an aperture expands from the pupil and reveals the dashboard.
      this.root.classList.add("leaving");
      const fallback = async () => { this.root.style.opacity = "0"; await sleep(this.reduced ? 120 : 600); this.destroy(); };
      if (this.reduced || !(window.CSS && CSS.supports && CSS.supports("clip-path", "path(evenodd,'M0 0Z')"))) return fallback();
      const W = innerWidth, H = innerHeight;
      const sr = this.stage.getBoundingClientRect();
      const ar = this.arrival.getBoundingClientRect();
      const cx = W / 2, cy = this.phase === "arrival" ? ar.top + ar.height * 0.23 : sr.top + sr.height / 2;
      const R = Math.hypot(Math.max(cx, W - cx), Math.max(cy, H - cy)) + 20;
      const t0 = now();
      await new Promise((resolve) => {
        const step = () => {
          const k = clamp((now() - t0) / ms, 0, 1), e = k * k * (3 - 2 * k);
          const r = Math.max(0.5, R * e);
          this.root.style.clipPath = `path(evenodd,"M0 0H${W}V${H}H0Z M${cx - r} ${cy}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0Z")`;
          this.root.style.opacity = String(1 - Math.max(0, (k - 0.7) / 0.3));
          if (k < 1 && !this.dead) requestAnimationFrame(step); else resolve();
        };
        requestAnimationFrame(step);
      });
      this.destroy();
    }

    scatter(dimOnly) {
      // The wounded eye: fragments drift apart (used for reconnection/maintenance)
      for (const id in this.parts) {
        const p = this.parts[id]; const [dx, dy, rot] = PART_FROM[id];
        p.classList.add("in");
        p.classList.remove("ok", "partial", "fault");
        p.style.transform = dimOnly ? "none" : `translate(${dx * 0.18}px,${dy * 0.18}px) rotate(${rot * 0.3}deg)`;
        p.classList.add("dim");
      }
      this.svg.classList.add("lit"); this.svg.classList.remove("ignite"); this.halo.classList.remove("on");
    }

    heal() {
      for (const id in this.parts) { const p = this.parts[id]; p.style.transform = "none"; p.classList.remove("dim"); }
      this.svg.classList.add("ignite"); this.halo.classList.add("on");
      const sr = this.stage.getBoundingClientRect();
      this.field.wave(sr.left + sr.width / 2, sr.top + sr.height / 2);
    }

    destroy() {
      if (this.dead) return; this.dead = true;
      if(this._progressFrame != null) cancelAnimationFrame(this._progressFrame);
      removeEventListener("resize", this._onResize);
      this.field && this.field.stop();
      this.host.remove();
    }
  }

  // ------------------------------------------------------------------
  // Controller: decides what to show and when, from REAL conditions
  // ------------------------------------------------------------------
  class Controller {
    constructor(opts) {
      this.o = opts; this.art = opts.art;
      this.cfg = Object.assign({}, DEFAULTS, opts.config || {});
      this.cfg.entities = Object.assign({}, DEFAULTS.entities, (opts.config && opts.config.entities) || {});
      this.overlay = null; this.skipRequested = false; this.disconnectedAt = null; this.sawUpdate = false;
      this.state = window.__HORUS_BRANDING__ = window.__HORUS_BRANDING__ || {};
      Object.assign(this.state, { version: VERSION, host: opts.host, mode: null, phase: "init", events: [], statuses: {} });
    }
    log(ev, data) { this.state.events.push({ t: Math.round(now()), ev, data }); if (this.state.events.length > 200) this.state.events.shift(); }

    getHass() { try { return this.o.getHass ? this.o.getHass() : null; } catch (_) { return null; } }

    makeOverlay(simulated) {
      const ov = new Overlay({ art: this.art, cfg: this.cfg, textureUrl: this.o.textureUrl, simulated, strict: this.strictKiosk(), noTitle: this.o.host === "ha" || this.o.host === "kiosk", reducedMotion: this.o.reducedMotion,
        onSkip: () => { if (!this.strictKiosk()) { this.skipRequested = true; this.log("skip"); } } });
      return ov;
    }

    async refreshReadiness(hass, force = false) {
      if (!this.strictKiosk() || !hass?.callWS || this._readinessBusy) return;
      if(hass.connection?.connected!==true||!hass.user){this._readinessReport=null;this._readinessAt=0;return;}
      if (!force && this._readinessAt && now() - this._readinessAt < 2000) return;
      this._readinessBusy = true;
      try {
        const r = await Promise.race([hass.callWS({type: "horus_branding/config"}), sleep(2500).then(() => null)]);
        this._readinessReport = r?.readiness || null;
        this._readinessAt = now();
      } catch (_) { this._readinessReport = null; this._readinessAt = now(); }
      finally { this._readinessBusy = false; }
    }

    readinessReport() { return this._readinessAt && now() - this._readinessAt < 6000 ? this._readinessReport : null; }

    strictElapsed() { return Number.isFinite(this._strictConnectedAt) ? now() - this._strictConnectedAt : 0; }

    strictKiosk() { return this.o.host === "ha" && (this.state.deviceClass === "kiosk" || /(?:^|\/)kiosk(?:[-\/]|$)/i.test(location.pathname) || new URLSearchParams(location.search).has("horus_kiosk") || new URLSearchParams(location.search).has("kiosk")); }

    async awaken(mode) {
      // mode: "full" | "glimpse" | "continue" | "recovery"
      this._strictConnectedAt = NaN;   // each awakening measures its own grace from Core connection
      if (this.disabled || this.overlay) return;
      this.skipRequested = false; this._hinted = false;
      this.state.mode = mode; this.log("awaken", mode);
      const ov = this.overlay = this.makeOverlay(this.o.host === "demo");
      const R = ov.reduced; const t0 = now();
      if (this.strictKiosk()) {ov.root.classList.add("strict-loading");ov.progress_({fraction:0,complete:false});}
      if (ov.o.noTitle) ov.root.classList.add("no-title");
      if (!this.strictKiosk()) setTimeout(() => ov.skipBtn && ov.skipBtn.classList.add("on"), 1500);
      const hard = this.strictKiosk() ? null : setTimeout(() => this.forceRelease("ceiling"), this.cfg.max_overlay_ms + 30000); // absolute backstop
      try {
        if (this.strictKiosk()) {
          // Assemble once, then stay on the same live consciousness screen.
          ov.field.visible = .8; ov.root.classList.add("lit-frame"); ov.svg.classList.add("lit", "ignite"); ov.halo.classList.add("on");
          for (const p of Object.values(ov.parts)) { p.style.transform = "none"; p.classList.add("in"); }
        } else if (mode === "full") { await ov.darkness(R ? 0 : 900); await ov.invocation(R ? 0 : 1300); await ov.eye(R ? 0 : 1500); }
        else if (mode === "continue") {
          // Seamless hand-off from the kiosk launcher: the eye is already assembled on screen.
          ov.field.visible = .8; ov.root.classList.add("lit-frame"); ov.svg.classList.add("lit");
          for (const id in ov.parts) { const p = ov.parts[id]; p.style.transition = "none"; p.style.transform = "none"; p.classList.add("in"); }
          ov.svg.classList.add("ignite"); ov.halo.classList.add("on");
        }
        else if (mode === "recovery") { ov.field.visible = .8; ov.root.classList.add("lit-frame"); ov.svg.classList.add("lit"); ov.scatter(); await sleep(R ? 0 : 400); ov.heal(); ov.caption_("wḏꜣt", "Contact restored — verifying the HORUS core", true); }
        else { ov.field.visible = .6; ov.svg.classList.add("lit"); await ov.eye(R ? 0 : 650); }
        if (ov.cancelled) return;
        ov.revealStatuses(mode === "glimpse" ? 60 : 180);
        const minDwell = mode === "glimpse" ? 500 : mode === "recovery" ? 1800 : 1400;
        const res = await this.watchStatuses(ov, minDwell);
        if (ov.cancelled) return;
        this.log("statuses", res);
        if (res.skipped && !res.connected) this.suppressOutage = true;
        if (this.o.onReady && !this.strictKiosk()) { await this.o.onReady(res); return; }
        if (this.skipRequested && !res.connected) { /* cannot enter a system that is not there */ }
        if (this.strictKiosk()) {
          // The Eye is the ONLY kiosk screen. No wordmark/arrival phase.
          for (;;) {
            if (ov.cancelled) return;
            await this.refreshReadiness(this.getHass(), true);
            const h = this.getHass();
            const p = readinessProgress(h, this.cfg, this.readinessReport(), strictEvaluate(h, this.cfg, this.strictElapsed(), this.readinessReport()), this.strictElapsed());
            if (p.complete || p.releasable) break;
            const again = await this.watchStatuses(ov, minDwell);
            if (again.cancelled || ov.cancelled) return;
          }
        } else if (this.o.host === "ha") {
          if (!this.skipRequested) await sleep(mode === "glimpse" ? (R ? 300 : 950) : (R ? 900 : 2300));
        } else {
          if (mode !== "glimpse" && !this.skipRequested) await ov.arrive(R ? 900 : 2300);
          else if (mode === "glimpse" && !this.skipRequested) await ov.arrive(R ? 300 : 950);
        }
        if (!ov.cancelled) {
          while (this.strictKiosk() && !(this.state.progress?.complete === true && this.state.progress?.fraction === 1) && this.state.progress?.releasable !== true) {
            const again = await this.watchStatuses(ov, minDwell);
            if (again.cancelled || ov.cancelled) return;
          }
          await ov.release(this.strictKiosk() ? 1 : R ? 1 : 850);
          if(this.strictKiosk())clearProgressCheckpoint();
        }
      } catch (e) {
        this.log("error", String(e && e.message || e));
        try { ov.destroy(); } catch (_) { /* ignore */ }
      } finally {
        clearTimeout(hard);
        if (this.overlay === ov) this.overlay = null; this.state.phase = "released"; this.state.releasedAt = Math.round(now() - t0);
        try { sessionStorage.removeItem("horus:recovering"); } catch (_) { /* ignore */ }
      }
    }

    async watchStatuses(ov, minDwell) {
      const t0 = now();
      let connectedAt = null; let last = null; let completeAt = null;
      for (;;) {
        if (ov.cancelled) return { connected: false, res: last, cancelled: true };
        const hass = this.getHass();
        if (this.strictKiosk()) await this.refreshReadiness(hass);
        const res = this.o.evaluate ? this.o.evaluate(hass, this.cfg, now() - t0) : this.strictKiosk() ? strictEvaluate(hass, this.cfg, this.strictElapsed(), this.readinessReport()) : evaluate(hass, this.cfg, connectedAt ? now() - connectedAt : 0);
        const connected = res.consciousness && res.consciousness.state === "ok";
        if (connected && connectedAt == null) connectedAt = now();
        // Grace periods restart with every Core connection (e.g. after an HA restart), never carry over.
        if (!connected) this._strictConnectedAt = NaN;
        else if (!Number.isFinite(this._strictConnectedAt)) this._strictConnectedAt = now();
        ov.applyStatus(res); this.state.statuses = res; last = res;
        const allSettled = STATUS_DEFS.every((s) => res[s.id] && (this.strictKiosk() ? res[s.id].state === "ok" || res[s.id].degraded === true : res[s.id].state !== "pending"));
        if (this.strictKiosk()) {
          const progress = readinessProgress(hass, this.cfg, this.readinessReport(), res, this.strictElapsed());
          this.state.progress = progress; ov.progress_(progress);
          const shownReady = progress.complete ? ov._progressShown === 1 : progress.releasable && Math.floor((ov._progressShown || 0) * 100 + 1e-9) >= Math.floor(progress.fraction * 100 + 1e-9);
          if ((progress.complete || progress.releasable) && shownReady) { if (completeAt === null) { completeAt = now(); this.log(progress.complete ? "readiness-complete" : "readiness-degraded", progress.unavailable); } }
          else completeAt = null;
          const blocked = Object.values(res).flatMap(x => x.blockers || []);
          this.state.blockers = blocked;
          this.state.degraded = progress.unavailable;
          if (progress.releasable) ov.caption_("HORUS awakened — degraded", progress.unavailable.length + " unavailable · recovering independently");
          else {
            ov.caption_(progress.complete ? "HORUS awakened" : "Awaiting full system readiness");
            if(!progress.complete&&Math.floor((ov._progressShown||0)*100)>Math.floor(progress.fraction*100))ov.caption_("Rechecking system readiness", "Last verified progress");
          }
        }
        const dwellOk = now() - t0 >= minDwell;
        if (connected && allSettled && dwellOk && (!this.strictKiosk() || (completeAt !== null && now() - completeAt >= 1500 && (ov._progressShown === 1 || this.state.progress?.releasable === true)))) return { connected, res: last };
        if (this.skipRequested && !this.strictKiosk()) return { connected, res: last, skipped: true }; // never trap the user
        if (!allSettled && this.strictKiosk() && !this.state.blockers?.length && now() - t0 > 12000 && !this._hinted) { this._hinted = true; ov.caption_("Awaiting full system readiness"); }
        if (!this.strictKiosk() && !connected && now() - t0 > 45000 && !this._hinted) { this._hinted = true; ov.caption_("Home Assistant has not answered yet", "Still trying. Tap anywhere to see Home Assistant's own connection screen."); }
        if (!this.strictKiosk() && connected && now() - connectedAt > this.cfg.max_overlay_ms) return { connected, res: last, ceiling: true };
        if (this.o.host === "kiosk" && this.o.kioskReady && this.o.kioskReady()) return { connected: true, res: last };
        await sleep(200);
      }
    }

    forceRelease(why) { this.log("force-release", why); if (why === "disabled-by-config") { this.disabled = true; clearInterval(this.runtimeTimer); } if (this.overlay) { this.overlay.cancelled = true; this.overlay.destroy(); } }

    // --- runtime watch (HA host): disconnects, restarts, updates, recovery -----
    watchRuntime() {
      if (this.o.host !== "ha" || this.disabled) return;
      let lastConnected = true;
      const tick = async () => {
        const hass = this.getHass();
        const conn = hass && hass.connection;
        const connected = !!(conn && conn.connected === true && hass.user);
        if (hass && coreUpdateInProgress(hass, this.cfg)) this.sawUpdate = true;
        if (!connected && lastConnected) { this.disconnectedAt = now(); this.log("disconnected"); }
        if (!connected && this.disconnectedAt && !this.overlay && !this.suppressOutage && now() - this.disconnectedAt > this.cfg.disconnect_grace_ms) this.showOutage();
        if (connected && !lastConnected) { this.log("reconnected"); this.onReconnect(); }
        if (connected && hass.config && hass.config.state && hass.config.state !== "RUNNING" && !this.overlay && !this.outage) this.showStarting();
        lastConnected = connected;
      };
      this.runtimeTimer = setInterval(() => { tick().catch((e) => this.log("tick-error", String(e))); }, 500);
      addEventListener("offline", () => this.log("browser-offline"));
    }

    showOutage() {
      if (this.strictKiosk()) { this.awaken("recovery"); return; }
      const ov = this.overlay = this.makeOverlay(false);
      this.outage = true;
      ov.o.onSkip = () => { if (this.strictKiosk()) return; this.suppressOutage = true; this.log("outage-dismissed"); ov.release(500); this.overlay = null; };
      try { sessionStorage.setItem("horus:recovering", "1"); } catch (_) { /* ignore */ }
      ov.field.visible = 0.5; ov.root.classList.add("lit-frame"); ov.scatter(); ov.setPhase("consciousness");
      ov.revealStatuses(0);
      const upd = this.sawUpdate;
      ov.caption_(upd ? "The temple is being restored" : "HORUS is out of sight",
        upd ? "A Home Assistant update is installing. HORUS will awaken when it completes."
            : "This screen has lost contact with the HORUS core. Your devices may still be running — reconnecting automatically.");
      const loop = async () => {
        while (this.outage && this.overlay === ov) {
          const secs = Math.round((now() - this.disconnectedAt) / 1000);
          if (this.strictKiosk()) { this.state.progress = {healthy:0,total:0,complete:false,fraction:0}; ov.progress_(this.state.progress); }
          ov.applyStatus(this.state.statuses = {
            consciousness: { state: "fault", detail: `Connection lost ${secs}s ago — retrying` },
            network: { state: "pending", detail: upd ? "Core update in progress" : "Waiting for core" },
            intelligence: { state: "pending", detail: "—" }, environment: { state: "pending", detail: "—" },
            surveillance: { state: "pending", detail: "Camera status unknown while offline" },
            household: { state: "pending", detail: "Lock & door status unknown while offline" },
          });
          await sleep(1000);
        }
      };
      loop();
      this.log("outage-shown", { update: upd });
    }

    showStarting() {
      // Connected but core not RUNNING (e.g. just after restart): real startup progress
      this.awaken("full");
    }

    async onReconnect() {
      const wasOutage = this.outage || this.suppressOutage; this.outage = false; this.suppressOutage = false; this.disconnectedAt = null;
      if (this.strictKiosk() && this.overlay) return;
      if (this.overlay && !wasOutage) return;
      if (this.overlay) { this.overlay.cancelled = true; this.overlay.destroy(); this.overlay = null; }
      if (wasOutage) { this.sawUpdate = false; await this.awaken("recovery"); }
    }
  }

  // ------------------------------------------------------------------
  // Public API
  // ------------------------------------------------------------------
  window.HorusEngine = {
    VERSION, STATUS_DEFS, DEFAULTS, evaluate, strictEvaluate, readinessProgress, nextProgress, READINESS_CHECKS, CRITICAL_CHECKS, availability, coreUpdateInProgress,
    DEGRADABLE_DEVICES, DEVICE_GRACE_MS, CAMERA_INTEGRATION_GRACE_MS, requiredFailures,
    Controller, Overlay,
    boot(opts) {
      const c = new Controller(opts);
      window.__HORUS_BRANDING__.controller = c;
      return c;
    },
  };
})();
