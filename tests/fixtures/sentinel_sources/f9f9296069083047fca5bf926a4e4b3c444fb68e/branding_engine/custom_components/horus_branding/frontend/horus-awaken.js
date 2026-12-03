/*
 * HORUS Branding Engine — Home Assistant frontend bootstrap.
 * Loaded by the horus_branding integration through frontend.add_extra_js_url.
 *
 * Safety contract
 *  - Read-only: never calls a service, never touches HA's own DOM tree.
 *  - Bypass at any time: add ?horus_branding=off to the URL (remembered on this
 *    device until ?horus_branding=on), or remove the integration.
 *  - Any exception removes the overlay; HA continues exactly as without it.
 *  - Never runs on /auth/* or /onboarding (HA does not load extra modules there).
 */
import { HORUS_ART } from "./horus-art.js";
import "./horus-engine.js?v=1.0.8";

const BASE = new URL(".", import.meta.url).pathname; // e.g. /horus_branding/
const KEY_OFF = "horus-branding:off";
const KEY_KIOSK = "horus-branding:kiosk";

function safe(fn, fallback) { try { return fn(); } catch (_) { return fallback; } }
function param(name) { return safe(() => new URLSearchParams(location.search).get(name), null); }

function bypassed() {
  const p = param("horus_branding");
  if (p === "off") safe(() => localStorage.setItem(KEY_OFF, "1"));
  if (p === "on") safe(() => localStorage.removeItem(KEY_OFF));
  if (/^\/(auth|onboarding)/.test(location.pathname)) return true;
  return safe(() => localStorage.getItem(KEY_OFF) === "1", false);
}

function deviceClass() {
  if (param("horus_kiosk") === "1" || /[?&]kiosk(\b|=)/.test(location.search)) safe(() => localStorage.setItem(KEY_KIOSK, "1"));
  if (window.fully || safe(() => localStorage.getItem(KEY_KIOSK) === "1", false)) return "kiosk";
  const ua = navigator.userAgent || "";
  if (/Home ?Assistant\//i.test(ua) || Math.min(innerWidth, innerHeight) < 600) return "mobile";
  return "desktop";
}

function registerFonts() {
  if (document.getElementById("horus-branding-fonts")) return;
  const s = document.createElement("style");
  s.id = "horus-branding-fonts";
  s.textContent =
    `@font-face{font-family:"Horus Inter";font-weight:300;font-display:swap;src:url("${BASE}fonts/inter-light-latin.woff") format("woff")}` +
    `@font-face{font-family:"Horus Inter";font-weight:500;font-display:swap;src:url("${BASE}fonts/inter-medium-latin.woff") format("woff")}`;
  document.head.appendChild(s);
}

function brandTitle(title) {
  const apply = () => {
    if (document.title && document.title.includes("Home Assistant")) document.title = document.title.replace(/Home Assistant/g, title);
  };
  apply();
  const t = document.querySelector("title");
  if (t) new MutationObserver(apply).observe(t, { childList: true, characterData: true, subtree: true });
}

function getHass() {
  const ha = document.querySelector("home-assistant");
  return ha && ha.hass ? ha.hass : null;
}

async function fetchConfig(timeoutMs) {
  const t0 = performance.now();
  while (performance.now() - t0 < timeoutMs) {
    const hass = getHass();
    if (hass && hass.callWS && hass.connection) {
      try { return await hass.callWS({ type: "horus_branding/config" }); } catch (_) { return null; }
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  return null;
}

async function selfTest(cfg) {
  // Verifies that the icon shadowing the integration reported is what the browser actually receives.
  const out = {};
  for (const [url, bytes] of Object.entries((cfg && cfg.shadowed_static) || {})) {
    try {
      const r = await fetch(url, { method: "HEAD", cache: "no-store" });
      const len = Number(r.headers.get("content-length"));
      out[url] = r.ok && len === bytes ? "ok" : `mismatch (${r.status}, ${len} bytes, expected ${bytes})`;
    } catch (e) { out[url] = "error"; }
  }
  return out;
}

function chooseMode(cfg) {
  const forced = param("horus_awaken");
  if (["full", "glimpse", "none"].includes(forced)) return forced;
  if (safe(() => sessionStorage.getItem("horus:recovering") === "1", false)) return "recovery";
  if (param("horus_continue") === "1") return "continue";
  const dc = deviceClass();
  return (cfg.awaken_on_load && cfg.awaken_on_load[dc]) || "glimpse";
}


// Fully Kiosk local shield bridge. No HA credentials, settings or remote commands are written.
// Enabled only by the locally provisioned launcher session, not ordinary dashboard clients.
function startZeroExposure(ctl) {
  const f=window.fully;
  if(ctl.state.deviceClass!=="kiosk"||!f||typeof f.readFile!=="function"||typeof f.writeFile!=="function")return;
  const root=safe(()=>f.getExternalAppSpecificStoragePath(),null);
  const tab=safe(()=>f.getThisTabIndex(),-1);
  if(typeof root!=="string"||!root.startsWith("/")||!Number.isInteger(tab)||tab<0)return;
  const key="horus-zero:session";
  const incoming=param("horus_zero_session");
  if(incoming&&/^[0-9]+-[a-z0-9]+$/.test(incoming))safe(()=>sessionStorage.setItem(key,incoming));
  const session=safe(()=>sessionStorage.getItem(key),null);
  if(!session)return;
  let passed=false,card=null;
  const findCard=()=>{
    if(card?.isConnected&&card._sec?.main?.childElementCount>0)return true;
    const queue=[document];let visited=0;
    while(queue.length&&visited++<1000){
      const node=queue.shift();
      const found=node.querySelector?.("horus-security-kiosk");
      if(found?._sec?.main?.childElementCount>0){card=found;return true}
      for(const el of node.querySelectorAll?.("*")||[])if(el.shadowRoot)queue.push(el.shadowRoot);
    }
    return false;
  };
  const publish=(leaving=false)=>{
    const g=safe(()=>JSON.parse(f.readFile(root+"/horus-zero-session.json")||"null"),null);
    if(!g||g.id!==session)return;
    const h=ctl.getHass(),state=ctl.state;
    const authenticated=!!(h?.connection?.connected===true&&h?.user);
    const connected=authenticated&&h?.config?.state==="RUNNING";
    const complete=state.progress?.complete===true;
    if(leaving||!connected||ctl.overlay)passed=false;
    else if(!passed&&state.phase==="released"&&complete&&findCard()){
      const report=ctl.readinessReport();
      const HE=window.HorusEngine;
      passed=!!(report&&HE.readinessProgress(h,ctl.cfg,report,HE.strictEvaluate(h,ctl.cfg,0,report)).complete);
    }
    const ready=!leaving&&connected&&passed&&findCard()&&!ctl.overlay;
    const report=ctl.readinessReport(),HE=window.HorusEngine;
    const current=!leaving&&authenticated?HE.readinessProgress(h,ctl.cfg,report,HE.strictEvaluate(h,ctl.cfg,0,report)):null;
    const fraction=ready?1:current?Math.min(.99,current.fraction):0;
    const detail=ready?"Required systems verified":!authenticated?"Awaiting authenticated session":state.blockers?.slice(0,3).join(" · ")||"Preparing verified dashboard";
    safe(()=>f.writeFile(root+"/horus-zero-heartbeat.json",JSON.stringify({version:1,id:session,at:Date.now(),tab,ready,fraction,detail})));
  };
  publish();
  setInterval(()=>publish(),400);
  addEventListener("pagehide",()=>publish(true));
  addEventListener("beforeunload",()=>publish(true));
  addEventListener("offline",()=>publish(true));
}

(function main() {
  if (bypassed() || window.__HORUS_BRANDING_BOOTED__) return;
  window.__HORUS_BRANDING_BOOTED__ = true;
  try {
    registerFonts();
    const HE = window.HorusEngine;
    const ctl = HE.boot({ host: "ha", art: HORUS_ART, getHass, textureUrl: `${BASE}assets/hall-1920x1080.webp` });
    brandTitle(ctl.cfg.title);
    ctl.state.deviceClass = deviceClass();
    startZeroExposure(ctl);
    const mode = chooseMode(ctl.cfg);
    const start = mode === "none" ? Promise.resolve() : ctl.awaken(mode === "recovery" ? "recovery" : mode);
    // Pull authoritative configuration (entities, household name, compatibility) once connected.
    fetchConfig(30000).then(async (remote) => {
      if (!remote) { ctl.log("config", "unavailable — using built-in defaults"); return; }
      if (remote.enabled === false) { ctl.forceRelease("disabled-by-config"); return; }
      Object.assign(ctl.cfg, remote.ui || {});
      if (remote.entities) ctl.cfg.entities = Object.assign({}, ctl.cfg.entities, remote.entities);
      ctl.state.compat = remote.compat;
      ctl.state.selfTest = await selfTest(remote);
    });
    start.finally(() => ctl.watchRuntime());
  } catch (e) {
    // Fail open: never leave anything over the dashboard.
    safe(() => document.querySelectorAll("horus-awakening").forEach((n) => n.remove()));
    console.warn("[HORUS Branding] disabled after error:", e);
  }
})();
