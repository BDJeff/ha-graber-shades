/* Separate candidate cards. No production custom element names are reused.
 * Untrusted names/attributes go through textContent, never HTML interpolation.
 * read_only defaults true so a preview cannot accidentally control production.
 */
export function railState(hass, entityId) {
  const state = hass?.states?.[entityId];
  const value = state?.attributes?.current_position;
  const available = !!state && !["unknown", "unavailable"].includes(state.state);
  return {
    available,
    position: available && Number.isInteger(value) && value >= 0 && value <= 100 ? value : null,
    pending: state?.attributes?.position_pending === true,
    canSet: !!state && ((state?.attributes?.supported_features || 0) & 4) !== 0,
  };
}

const Base = globalThis.HTMLElement || class {};
function node(tag, text = "") {
  const result = document.createElement(tag);
  result.textContent = text;
  return result;
}
function shell(element, title) {
  const root = element.shadowRoot || element.attachShadow({ mode: "open" });
  root.replaceChildren();
  const style = node("style", ":host{display:block}ha-card{padding:18px}h2{font-size:1.15rem;margin:0 0 16px}label{display:block;margin-top:14px}input{width:100%}button,a{margin:8px 8px 0 0}table{border-collapse:collapse;width:100%;font-size:.85rem}td,th{text-align:left;padding:7px;border-bottom:1px solid var(--divider-color,#ddd)}.scroll{overflow-x:auto}.error{color:var(--error-color,#b00)}");
  const card = node("ha-card");
  card.append(node("h2", title));
  root.append(style, card);
  return card;
}

const layouts = [
  { label: "Fully open", top: 0, bottom: 100 },
  { label: "Fully closed", top: 0, bottom: 0 },
  { label: "Top half open", top: 50, bottom: 0 },
  { label: "Bottom half open", top: 0, bottom: 50 },
];

const sheet = globalThis.document?.createElement("template");
if (sheet)
sheet.innerHTML = /* html */ `
<style>
  :host { display:block; --graber-ink:var(--primary-text-color,#15282c); --graber-soft:var(--secondary-text-color,#52686b); --graber-teal:#317984; --graber-selected:#ffd37a; --graber-line:color-mix(in srgb,var(--graber-ink) 19%,transparent); }
  ha-card { color:var(--graber-ink); padding:18px; container-type:inline-size; }
  * { box-sizing:border-box; }
  header { display:flex; align-items:baseline; gap:8px 16px; justify-content:space-between; flex-wrap:wrap; padding-bottom:12px; }
  h2 { margin:0; font-size:1.2rem; line-height:1.3; font-weight:650; }
  .shade-heading { display:flex; align-items:center; gap:6px; min-width:0; }
  #battery { display:inline-flex; align-items:center; gap:2px; flex:none; white-space:nowrap; font-size:.8rem; font-weight:500; color:var(--secondary-text-color,#747b83); }
  #batteryIcon { --mdc-icon-size:19px; }
  #battery[data-health="good"] { color:#4caf50; }
  #battery[data-health="fair"] { color:#ffc107; }
  #battery[data-health="low"] { color:#f44336; }
  #signal { --mdc-icon-size:17px; display:inline-flex; flex:none; color:var(--secondary-text-color,#747b83); }
  #signal[data-health="good"] { color:var(--success-color,#27853e); }
  #signal[data-health="fair"] { color:var(--warning-color,#a96600); }
  #signal[data-health="weak"] { color:var(--error-color,#ba3632); }
  button { font:inherit; color:inherit; border:1px solid var(--graber-line); cursor:pointer; background:transparent; border-radius:8px; }
  button:hover:not(:disabled) { background:color-mix(in srgb,var(--graber-teal) 13%,transparent); }
  button:focus-visible { outline:3px solid var(--graber-teal); outline-offset:3px; }
  button:disabled { color:var(--graber-soft); opacity:.55; cursor:default; }
  #refreshPosition { font-size:.8rem; padding:6px 10px; min-height:36px; }
  #groupDifference { font-size:.8rem; color:var(--secondary-text-color,#52686b); }
  #status { font-size:.8rem; color:var(--graber-soft); }
  .presets { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:6px; }
  .presets.single { grid-template-columns:repeat(3,minmax(0,1fr)); }
  .preset { display:grid; justify-items:center; align-content:center; gap:6px; padding:8px 3px; min-height:76px; font-size:.72rem; line-height:1.2; }
  .preset[aria-pressed=true] { box-shadow:inset 0 0 0 1px var(--graber-teal); background:color-mix(in srgb,var(--graber-teal) 12%,transparent); }
  .mini { width:25px; height:29px; position:relative; display:block; pointer-events:none; border-width:3px 2px 2px; }
  .mini, .window { border-color:var(--graber-teal); border-style:solid; background-color:color-mix(in srgb,var(--graber-teal) 8%,var(--card-background-color,#fff)); background-image:linear-gradient(to right,transparent calc(50% - 1px),var(--graber-line) calc(50% - 1px),var(--graber-line) calc(50% + 1px),transparent calc(50% + 1px)),repeating-linear-gradient(to bottom,transparent 0,transparent calc(33.333% - 1px),var(--graber-line) calc(33.333% - 1px),var(--graber-line) 33.333%); }
  @media (prefers-reduced-motion: no-preference) {
    .window .cloth { transition:top .3s linear,bottom .3s linear; }
    .window .rail { transition:top .3s linear; }
  }
  .cloth { position:absolute; top:var(--shade-top,0%); bottom:var(--shade-bottom,0%); left:0; right:0; pointer-events:none; background:repeating-linear-gradient(to bottom,transparent 0 5px,#ffffff24 5px 6px),color-mix(in srgb,var(--graber-teal) 90%,var(--card-background-color,#fff)); }
  .body { display:grid; grid-template-columns:minmax(85px,1fr) minmax(95px,.78fr); align-items:center; gap:14px; margin-top:14px; }
  .window { position:relative; margin:14px auto; width:min(100%,165px); height:146px; border-width:5px 3px 3px; border-radius:3px; }
  .rail { display:flex; align-items:center; justify-content:center; position:absolute; inset-inline:0; top:var(--rail-y); height:28px; transform:translateY(-50%); border:none; border-radius:0; z-index:1; }
  .rail::before { pointer-events:none; content:""; position:absolute; inset-inline:0; height:3px; background:var(--graber-teal); }
  .rail span { border:1px solid var(--graber-teal); background:var(--card-background-color,#fff); color:var(--graber-ink); z-index:1; padding:3px 7px; border-radius:20px; font-size:.67rem; font-weight:700; line-height:1; min-width:30px; }
  #topRail { justify-content:flex-start; padding-left:4px; }
  #bottomRail { justify-content:flex-end; padding-right:4px; }
  .rails-close #topRail { inset-inline-end:50%; }
  .rails-close #bottomRail { inset-inline-start:50%; }
  .rail[aria-pressed=true] { z-index:2; }
  .rail[aria-pressed=true]::before { height:7px; background:var(--graber-selected); box-shadow:0 0 0 1px #6d4a17; }
  .rail[aria-pressed=true] span { background:var(--graber-selected); border-color:#6d4a17; color:#35260e; }
  .adjust { display:grid; gap:8px; align-content:center; }
  .adjust button { padding:6px 8px; min-height:43px; font-size:.83rem; font-weight:600; }
  .choice { font-size:.78rem; color:var(--graber-soft); font-weight:650; }
  .rails-status { display:flex; gap:10px; flex-wrap:wrap; justify-content:space-between; margin-top:9px; font-size:.77rem; color:var(--graber-soft); }
  #error { color:var(--error-color,#b13633); margin:7px 0 0; font-size:.8rem; }
  [hidden] { display:none !important; }
  @container (max-width:225px) { .body { grid-template-columns:minmax(75px,1fr) minmax(75px,1fr); gap:8px; } .preset { font-size:.65rem; } }
#errorDetails {margin-top:6px;font-size:.8rem;} #errorDetails summary {cursor:pointer;color:var(--primary-color);} #errorTechnical {white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;margin-top:8px;color:var(--secondary-text-color); }
</style>
<ha-card>
 <header><div class="shade-heading"><h2 id="name">Shade</h2><ha-icon id="signal" role="img" hidden></ha-icon><span id="battery" role="img" hidden><ha-icon id="batteryIcon" aria-hidden="true"></ha-icon><span id="batteryLevel" aria-hidden="true"></span></span></div><span id="status" aria-live="polite"></span><span id="groupDifference" aria-live="polite" hidden>Positions differ</span><button id="refreshPosition" type="button" hidden>↻ Refresh position</button></header>
 <div class="presets" aria-label="Shade presets"></div>
 <div class="body">
   <div class="window" aria-label="Reported shade position">
     <span class="cloth"></span>
     <button id="topRail" class="rail" type="button" aria-label="Select top rail"><span>Top</span></button>
     <button id="bottomRail" class="rail" type="button" aria-label="Select bottom rail"><span>Bottom</span></button>
   </div>
   <div class="adjust">
     <span class="choice" id="selection" aria-live="polite"></span>
     <button id="raise" type="button">↑ Raise 5%</button>
     <button id="lower" type="button">↓ Lower 5%</button>
   </div>
 </div>
 <div class="rails-status"><span id="topPosition"></span><span id="bottomPosition"></span></div>
 <p id="error" role="status" hidden></p>
 <details id="errorDetails" hidden><summary>Details</summary><div id="errorTechnical"></div></details>
</ha-card>`;

export class GraberCommunityShadeCard extends Base {
  constructor() {
    super();
    if (!sheet) return;
    const root = this.attachShadow({ mode: "open" });
    root.append(sheet.content.cloneNode(true));
    this.ui = Object.fromEntries([...root.querySelectorAll("[id]")].map((element) => [element.id, element]));
    this.window = root.querySelector(".window");
    this.cloth = this.window.querySelector(".cloth");
    this.presets = root.querySelector(".presets");
    this.activeRail = "bottom";
    this.ui.topRail.onclick = () => this.select("top");
    this.ui.bottomRail.onclick = () => this.select("bottom");
    this.ui.raise.onclick = () => this.step(5);
    this.ui.lower.onclick = () => this.step(-5);
    this.ui.refreshPosition.onclick = () => this.refreshPosition();
  }
  setConfig(config) {
    if (!/^cover\.[a-z0-9_]+$/.test(config?.bottom || "") ||
        (config.top && (!/^cover\.[a-z0-9_]+$/.test(config.top) || config.top === config.bottom))) {
      throw new Error("Configure a bottom cover entity and an optional separate top cover entity.");
    }
    this.config = { ...config, read_only: config.read_only !== false };
    if (!sheet) return;
    this.activeRail = "bottom";
    this.presets.replaceChildren();
    this.presets.classList.toggle("single", !config.top);
    this.presetButtons = (config.top ? layouts : [layouts[0], layouts[1], { ...layouts[3], label: "Half open" }]).map((layout) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "preset";
      const icon = document.createElement("span");
      icon.className = "mini";
      icon.setAttribute("aria-hidden", "true");
      const shade = document.createElement("span");
      shade.className = "cloth";
      icon.style.setProperty("--shade-top", layout.top + "%");
      icon.style.setProperty("--shade-bottom", layout.bottom + "%");
      icon.append(shade);
      button.append(icon, document.createTextNode(layout.label));
      button.onclick = () => this.preset(layout);
      this.presets.append(button);
      return { button, layout };
    });
    this.renderState();
  }
  set hass(hass) {
    this._hass = hass;
    this.renderState();
  }
  getCardSize() { return 5; }
  select(rail) {
    this.activeRail = rail;
    this.renderState();
  }
  position(rail) {
    const state = this._hass?.states[this.config[rail]];
    const value = state?.attributes?.current_position;
    return state && !["unknown", "unavailable"].includes(state.state) &&
      Number.isFinite(value) && value >= 0 && value <= 100 ? value : null;
  }
  estimatedPosition(rail) {
    const members = this.memberTargets(rail).map(id => this._hass?.states[id]);
    if (!members.length || !members.some(s => Number.isFinite(s?.attributes?.estimated_position))) return null;
    const values = members.map(s => s?.attributes?.estimated_position ?? s?.attributes?.current_position);
    return values.every(v => Number.isFinite(v) && v >= 0 && v <= 100) ?
      Math.round(values.reduce((sum, v) => sum + v, 0) / values.length) : null;
  }
  passiveFrame() {
    const bottom = this._hass?.states?.[this.config.bottom];
    const top = this._hass?.states?.[this.config.top];
    const frame = bottom?.attributes?.passive_positions;
    if (!frame || !Number.isInteger(frame.bottom) || frame.bottom < 0 || frame.bottom > 100 ||
        (this.config.top && (!Number.isInteger(frame.top) || frame.top < 0 || frame.top + frame.bottom > 100)) ||
        (!this.config.top && frame.top != null) ||
        (this.config.top && (!top || top.attributes?.inventory_id !== bottom.attributes.inventory_id)) ||
        !bottom.attributes.inventory_id || ["unknown","unavailable"].includes(bottom.state) ||
        (top && ["unknown","unavailable"].includes(top.state))) return null;
    return frame;
  }
  displayPosition(rail) {
    const estimate = this.estimatedPosition(rail);
    if (estimate !== null) return estimate;
    const live = this.position(rail);
    if (live !== null) return live;
    const attrs = this._hass?.states[this.config[rail]]?.attributes || {};
    const snapshot = this._hass?.states[attrs.graber_position_entity];
    const value = snapshot?.attributes?.last_positions?.[attrs.graber_peripheral]?.[rail];
    return Number.isFinite(value) && value >= 0 && value <= 100 ? value : null;
  }
  missingPositionRails() {
    if (!this.config || !this._hass) return [];
    return (this.config.top ? ["top", "bottom"] : ["bottom"])
      .filter(rail => this.position(rail) === null || this.estimatedPosition(rail) !== null);
  }
  async refreshPosition() {
    if (this.config.read_only || this.refreshing || this.busy) return;
    const rails = this.missingPositionRails();
    if (!rails.length) return;
    // One Bluetooth read returns both rails; a gateway bottom uses its own read.
    const targets = rails.filter(rail => !(rail === "bottom" &&
      rails.includes("top") && !this.gatewayBottom()))
      .flatMap(rail => this.memberTargets(rail).filter(id => {
        const member = this._hass.states[id];
        return !member || ["unknown", "unavailable"].includes(member.state) ||
          !Number.isFinite(member.attributes.current_position) || Number.isFinite(member.attributes.estimated_position);
      }));
    this.refreshing = true;
    this.refreshNotice = "";
    this.error = "";
    this.renderState();
    try {
      await this._hass.callService("homeassistant", "update_entity", { entity_id: targets });
      this.refreshNotice = "No fresh position received. You can try refreshing again.";
    } catch (error) {
      this.refreshNotice = error?.message || "The position could not be refreshed. Try again.";
    } finally {
      this.refreshing = false;
      this.renderState();
    }
  }
  memberTargets(rail) {
    const direct = this._hass?.states[this.config[rail]]?.attributes?.entity_id;
    if (Array.isArray(direct)) return direct;
    const bottoms = this._hass?.states[this.config.bottom]?.attributes?.entity_id;
    if (rail === "top" && Array.isArray(bottoms)) {
      return bottoms.map(id => id.replace(/_bottom_rail$/, "_top_rail"))
        .filter(id => this._hass.states[id]);
    }
    return [this.config[rail]];
  }
  gatewayBottom() {
    const members = this.memberTargets("bottom");
    return members.length > 0 && members.every(id =>
      this._hass?.states[id]?.attributes?.graber_gateway_bottom === true);
  }
  ready(rail = null) {
    if (!this.config || this.config.read_only || !this._hass || this.busy) return false;
    const rails = rail ? [rail] : this.config.top ? ["top", "bottom"] : ["bottom"];
    return rails.every((rail) => {
      const features = this._hass.states[this.config[rail]]?.attributes?.supported_features || 0;
      return this.position(rail) !== null && Boolean(features & 4);
    });
  }
  renderSignal() {
    const { config, ui } = this;
    const state = this._hass?.states[config.top || config.bottom];
    const attrs = state?.attributes || {};
    ui.signal.hidden = Array.isArray(attrs.entity_id) || Array.isArray(this._hass?.states[config.bottom]?.attributes?.entity_id) || (!config.top && !config.signal_entity && attrs.bluetooth_enabled !== true);
    if (ui.signal.hidden) return;

    const snapshot = this._hass?.states[config.signal_entity || attrs.bluetooth_signal_entity];
    const signals = snapshot?.attributes;
    const labelReceiver = receiverLabeler(this._hass?.devices);
    const paths = attrs.inventory_id && Array.isArray(signals?.samples)
      ? signals.samples.filter(s => s.shade_id === attrs.inventory_id)
          .map(s => ({...s, source: labelReceiver(s.source, signals.receivers?.[s.source]?.name)}))
      : signals?.signals?.[attrs.bluetooth_peripheral] || [];
    const best = paths.filter(path => Number.isFinite(path.rssi) && Number.isFinite(path.sample_at) &&
      Date.now() / 1000 - path.sample_at >= 0 && Date.now() / 1000 - path.sample_at < 7200)
      .sort((a, b) => b.rssi - a.rssi)[0];
    const { rssi, sample_at: sampleAt, source } = best || {};
    const fresh = Boolean(best) && !["unavailable", "unknown"].includes(snapshot?.state);
    const health = !fresh ? "unknown" : rssi >= -75 ? "good" : rssi >= -88 ? "fair" : "weak";
    const details = fresh ? `${health} (${rssi} dBm) · ${source || "Bluetooth"}` : "no recent signal reading";
    ui.signal.dataset.health = health;
    ui.signal.setAttribute("icon", {
      good: "mdi:wifi-strength-3", fair: "mdi:wifi-strength-2",
      weak: "mdi:wifi-strength-1", unknown: "mdi:wifi-strength-outline",
    }[health]);
    ui.signal.title = "Bluetooth signal snapshot: " + details + (fresh ? ` | ${Math.floor((Date.now() / 1000 - sampleAt) / 60)} min ago` : "");
    ui.signal.setAttribute("aria-label", ui.signal.title);
  }
  renderBattery() {
    const { config, ui } = this;
    ui.battery.hidden = !config.battery;
    if (ui.battery.hidden) return;
    const raw = this._hass?.states[config.battery]?.state;
    const level = typeof raw === "string" && raw.trim() !== "" ? Number(raw) : NaN;
    const valid = Number.isFinite(level) && level >= 0 && level <= 100;
    ui.battery.dataset.health = !valid ? "unknown" : level >= 70 ? "good" : level >= 30 ? "fair" : "low";
    ui.batteryIcon.setAttribute("icon", !valid ? "mdi:battery-unknown" :
      level <= 5 ? "mdi:battery-alert-variant-outline" : level >= 95 ? "mdi:battery" :
      "mdi:battery-" + (Math.round(level / 10) * 10));
    ui.batteryLevel.textContent = valid ? Math.round(level) + "%" : "—";
    ui.battery.title = (valid ? "Reported battery: " + level + "%" : "Battery reading unavailable") +
      ". Graber gateway estimate; may be inaccurate or stale.";
    ui.battery.setAttribute("aria-label", ui.battery.title);
  }
  groupPositionsDiffer() {
    return [this.config.bottom, this.config.top].filter(Boolean).some(entityId => {
      const members = this._hass?.states[entityId]?.attributes?.entity_id;
      if (!Array.isArray(members)) return false;
      const positions = members.map(id => this._hass?.states[id])
        .filter(state => state && !["unknown", "unavailable"].includes(state.state))
        .map(state => state.attributes?.current_position)
        .filter(value => Number.isFinite(value) && value >= 0 && value <= 100);
      return positions.length > 1 && positions.some(value => value !== positions[0]);
    });
  }
  renderState() {
    if (!this.config) return;
    const { config, ui } = this;
    const frame = this.passiveFrame();
    const bottom = frame?.bottom ?? this.displayPosition("bottom");
    const top = config.top ? (frame?.top ?? this.displayPosition("top")) : 0;
    const live = frame && (bottom !== this.position("bottom") || (config.top && top !== this.position("top")));
    const measured = top !== null && bottom !== null;
    const stale = this.position("bottom") === null || (config.top && this.position("top") === null);
    const estimated = this.estimatedPosition("bottom") !== null || (config.top && this.estimatedPosition("top") !== null);
    const total = measured ? top + bottom : null;
    ui.name.textContent = config.name || this._hass?.states[config.bottom]?.attributes?.friendly_name || "Shade";
    ui.groupDifference.hidden = !this.groupPositionsDiffer();
    this.renderSignal();
    this.renderBattery();
    ui.refreshPosition.hidden = !stale && !estimated && !this.refreshing;
    ui.refreshPosition.disabled = Boolean(config.read_only || this.refreshing || this.busy || !this._hass);
    ui.refreshPosition.textContent = this.refreshing ? "Refreshing…" : "↻ Refresh position";
    ui.refreshPosition.setAttribute("aria-label", "Refresh position of " + ui.name.textContent);
    ui.refreshPosition.setAttribute("aria-busy", String(Boolean(this.refreshing)));
    if (!stale && !estimated) this.refreshNotice = "";
    ui.status.textContent = this.busy ? "Moving…" : !measured ? "Position unavailable" : estimated ? (total === 0 ? "Fully closed (estimated)" : total >= 100 ? "Fully open (estimated)" : (100 - total) + "% covered (estimated)") : stale ? "Last known position" :
      total === 0 ? "Fully closed" : total >= 100 ? "Fully open" : (100 - total) + "% covered";
    if (live) ui.status.textContent = "Live · " + (100 - total) + "% covered";
    this.cloth.hidden = !measured;
    this.window.classList.toggle("rails-close", measured && total >= 78);
    this.window.style.setProperty("--shade-top", (top ?? 0) + "%");
    this.window.style.setProperty("--shade-bottom", Math.min(bottom ?? 0, 100 - (top ?? 0)) + "%");
    ui.topRail.hidden = !config.top || top === null;
    ui.bottomRail.hidden = bottom === null;
    ui.topRail.style.setProperty("--rail-y", (top ?? 0) + "%");
    ui.bottomRail.style.setProperty("--rail-y", (100 - (bottom ?? 0)) + "%");
    ui.topRail.setAttribute("aria-pressed", String(this.activeRail === "top"));
    ui.bottomRail.setAttribute("aria-pressed", String(this.activeRail === "bottom"));
    ui.selection.textContent = this.activeRail === "top" ? "Top rail selected" : "Bottom rail selected";
    ui.topPosition.hidden = !config.top;
    ui.topPosition.textContent = top === null ? "Top —" : "Top " + top + "% open" + (this.estimatedPosition("top") !== null ? " (estimated)" : this.position("top") === null ? " (last known)" : "");
    ui.bottomPosition.textContent = bottom === null ? "Bottom —" : "Bottom " + bottom + "% open" + (this.estimatedPosition("bottom") !== null ? " (estimated)" : this.position("bottom") === null ? " (last known)" : "");
    const ready = this.ready();
    ui.raise.disabled = this.stepTarget(5) === null;
    ui.lower.disabled = this.stepTarget(-5) === null;
    for (const { button, layout } of this.presetButtons) {
      const bottomOnly = this.gatewayBottom() && layout.top === 0;
      button.disabled = !(bottomOnly ? this.ready("bottom") : ready) ||
        !this._hass?.services?.graber_community?.run_schedule;
      button.setAttribute("aria-pressed", String(!live && !stale && !estimated && top === layout.top && bottom === layout.bottom));
    }
    const detail = this.error || ((stale || estimated) && !this.refreshing ? this.refreshNotice : "") || "";
    const technical = Boolean(this.error) || /timeout|attempt|esp32|bluetooth|traceback/i.test(detail) || detail.length > 180;
    ui.error.textContent = technical ? (this.error ? "Shade command failed. Position not confirmed." : "Could not refresh the position. Showing the last known position.") : detail || (!config.read_only && !stale && measured && !ready && !this.busy ? "Controls unavailable." : "");
    ui.error.hidden = !ui.error.textContent;
    if (ui.errorTechnical.textContent !== detail) ui.errorDetails.open = false;
    ui.errorTechnical.textContent = detail;
    ui.errorDetails.hidden = !technical;
  }
  async submit(values, rail = null) {
    if (!this.ready(rail)) return;
    const groups = new Map();
    for (const [rail, position] of Object.entries(values)) {
      if (!groups.has(position)) groups.set(position, []);
      groups.get(position).push(this.config[rail]);
    }
    const targets = Array.from(groups, ([position, entity_id]) => ({ position, entity_id }));
    this.error = "";
    this.busy = true;
    if (sheet) this.renderState();
    try {
      await this._hass.callService("graber_community", "run_schedule", {
        routine: "dashboard_" + this.config.bottom.split(".")[1], targets
      });
    } catch (error) {
      this.error = error?.message || "The shade command could not be confirmed.";
    } finally {
      this.busy = false;
      if (sheet) this.renderState();
    }
  }
  preset(layout) {
    return this.config.top ? this.submit({ bottom: layout.bottom, top: layout.top })
      : this.submit({ bottom: layout.bottom }, "bottom");
  }
  stepTarget(change) {
    const rail = this.activeRail;
    if (!this.ready(rail)) return null;
    const current = this.position(rail);
    const delta = rail === "top" ? -change : change;
    const opposite = rail === "bottom" && this.gatewayBottom() ? 0 :
      this.config.top ? this.position(rail === "top" ? "bottom" : "top") : 0;
    if (delta > 0 && opposite === null) return null;
    const next = delta < 0 ? Math.max(0, current + delta) : Math.min(100 - opposite, current + delta);
    return delta * (next - current) > 0 ? next : null;
  }
  step(change) {
    const next = this.stepTarget(change);
    if (next === null) return;
    return this.submit({ [this.activeRail]: next }, this.activeRail);
  }
}
// Match the Bluetooth address, never a similar hostname or the Wi-Fi MAC.
// Optional display aliases are scoped to this installation, never routing keys.
const receiverAliases = Object.freeze({});
export function receiverLabeler(devices, aliases = receiverAliases) {
  const names = new Map();
  for (const device of Object.values(devices || {})) {
    for (const [type, address] of device.connections || []) {
      if (type !== "bluetooth" || !address) continue;
      const key = address.toLowerCase();
      const custom = device.name_by_user?.trim();
      if (custom || !names.has(key)) names.set(key, custom || device.name);
    }
  }
  return (id, fallback) => {
    const alias = Object.hasOwn(aliases, id) ? aliases[id] : null;
    const label = alias || names.get(id?.toLowerCase()) || fallback || id || "Unknown";
    const full = label.replace(/\s*\((?:[a-f\d]{2}:){5}[a-f\d]{2}\)$/i,"").trim() || label;
    return full.replace(/\b(?:bluetooth|proxy|bridge)\b/gi, " ")
      .replace(/\(\s*\)/g, " ").replace(/^[\s:–—-]+|[\s:–—-]+$/g, "")
      .replace(/\s+/g, " ") || full;
  };
}

export function proxyRows(attributes, nowSeconds, label = receiverLabeler()) {
  const names = attributes?.shade_names || {};
  return (attributes?.samples || []).map(sample => ({
    shade: names[sample.shade_id] || sample.shade_id,
    receiver: label(sample.source, attributes?.receivers?.[sample.source]?.name),
    rssi: sample.rssi,
    age: Math.max(0, Math.floor(nowSeconds - sample.sample_at)),
  })).sort((a, b) => a.shade.localeCompare(b.shade) || a.receiver.localeCompare(b.receiver));
}

export class GraberCommunityProxyCard extends Base {
  setConfig(config) {
    if (!/^sensor\.[a-z0-9_]+$/.test(config?.entity || "")) throw new Error("A candidate proxy-status sensor is required");
    this.config = { ...config }; this.render();
  }
  set hass(value) { this._hass = value; this.render(); }
  getCardSize() { return 6; }
  render() {
    if (!this.config || !this._hass) return;
    const attrs = this._hass.states[this.config.entity]?.attributes || {};
    const summary = this._hass?.states?.[this.config?.entity]?.attributes?.routing_matrix;
    if (summary?.version === 1 && globalThis.customElements?.get("graber-community-routing-matrix")) {
      const root = this.shadowRoot || this.attachShadow({mode:"open"});
      const scope = JSON.stringify([globalThis.location?.pathname, this._hass.user?.id,
                                    this.config.entry_id, this.config.entity]);
      if (this._matrixScope !== scope) {
        this._matrix = document.createElement("graber-community-routing-matrix");
        this._matrix.setConfig({entity: this.config.entity, viewKey: "graber.matrix:" + scope});
        this._matrixScope = scope;
      }
      this._matrix.hass = this._hass;
      if (this._matrix.parentNode !== root) root.replaceChildren(this._matrix);
      return;
    }
    const card = shell(this, "Bluetooth proxies");
    card.append(node("p", `Signal testing: every ${(attrs.interval_seconds || 3600) / 60} minutes · ${attrs.sampling?.state || "not sampled"}`));
    const scroll = node("div"); scroll.className = "scroll";
    const receivers = node("table");
    const header = node("tr"); ["Receiver", "HA connected", "Active / cap", "Success / safe failure / uncertain"].forEach(text => header.append(node("th", text))); receivers.append(header);
    const label = receiverLabeler(this._hass.devices);
    for (const [id,receiver] of Object.entries(attrs.receivers || {})) {
      const row = node("tr");
      [label(id, receiver.name), receiver.connected_to_ha ? "Yes" : "No", `${receiver.active || 0} / ${receiver.capacity || 1}`, `${receiver.successes || 0} / ${receiver.safe_failures || 0} / ${receiver.uncertain_failures || 0}`].forEach(text => row.append(node("td", String(text)))); receivers.append(row);
    }
    scroll.append(receivers);
    const table = node("table"); const head = node("tr");
    ["Shade", "Receiver", "RSSI", "Age"].forEach(text => head.append(node("th", text))); table.append(head);
    for (const entry of proxyRows(attrs, Date.now() / 1000, label)) {
      const row = node("tr"); [entry.shade, entry.receiver, `${entry.rssi} dBm`, `${entry.age}s`].forEach(text => row.append(node("td", text))); table.append(row);
    }
    scroll.append(table); card.append(scroll);
    card.append(node("p", "No fresh sample means unknown signal, not a failed shade. Samples listen for advertisements without connecting to motors."));
    const link = node("a", "Configure sampling interval and receivers");
    link.href = "/config/integrations/integration/graber_community"; card.append(link);
    const sample = node("button", this.busy ? "Sampling…" : "Sample signals now"); sample.disabled = !!this.busy;
    sample.onclick = async () => {
      this.busy = true; this.render();
      try { await this._hass.callWS({ type: "call_service", domain: "graber_community", service: "sample_signals", service_data: {}, return_response: true }); this.error = ""; }
      catch (_) { this.error = "Signal sample could not complete."; }
      finally { this.busy = false; this.render(); }
    };
    card.append(sample);
    if (this.error) card.append(node("p", this.error));
  }
}

if (globalThis.customElements) {
  if (!customElements.get("graber-community-shade-card")) customElements.define("graber-community-shade-card", GraberCommunityShadeCard);
  if (!customElements.get("graber-community-proxy-card")) customElements.define("graber-community-proxy-card", GraberCommunityProxyCard);
}

if (globalThis.customElements && globalThis.HTMLElement) {
// Display only. The planner supplies both rail previews and confirmed command history.
(()=>{
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function routes(row,byId){
 const permitted=(key,id)=>{
   const p=byId.get(id);
   return p && (p.type==='ble'||(p.type==='gateway'&&key==='bottom'&&row.gateway===true))?p:null;
 };
 const rails=row.dual===true?['bottom','top']:['bottom'];
 return rails.map(key=>{
   const next=permitted(key,row.next?.[key]);
   const last=permitted(key,row.last?.[key]);
   return {key,next,last:next&&last&&next.id!==last.id?last:null};
 });
}
const icon=(gateway=false)=>gateway?
 '<svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2" y="10" width="16" height="7" rx="2"/><path d="M5 13.5h.5m3 0H9M5 10V4m10 6V4"/></svg>':
 '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="m5 5 10 9-5 4V2l5 4-10 9"/></svg>';
const css=`
:host{display:block;color:var(--primary-text-color,#162c3e);font:14px/1.35 var(--paper-font-body1_-_font-family,system-ui,sans-serif);--accent:var(--primary-color,#106bba);--bg:var(--ha-card-background,var(--card-background-color,#fff));--line:color-mix(in srgb,currentColor 12%,transparent);--sub:var(--secondary-text-color,#536779);--wash:color-mix(in srgb,var(--accent) 5%,var(--bg));container-type:inline-size}
*{box-sizing:border-box}article{background:var(--bg);border:1px solid var(--line);border-radius:16px;overflow:hidden}
header,footer,.flex{display:flex;align-items:center;gap:12px}header,footer{justify-content:space-between;flex-wrap:wrap;padding:18px 22px}h2{font-size:21px;letter-spacing:-.5px;margin:0;font-weight:650}small,footer{font-size:12px;color:var(--sub)}small{display:block;margin-top:4px}.flex{gap:8px}
button{color:inherit;background:none;font:inherit;cursor:pointer;border:0}button:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}.switch{display:flex;background:var(--wash);border:1px solid var(--line);border-radius:10px;padding:3px;gap:2px}.switch button{padding:7px 12px;border-radius:7px;color:var(--sub);font-size:13px;font-weight:550}.switch [aria-pressed=true]{background:var(--bg);color:var(--accent);box-shadow:0 1px 4px #00254120}
.wrap{overflow:auto}table{border-collapse:separate;border-spacing:0;width:100%;text-align:center;white-space:nowrap;font-size:13px}
th,td{padding:6px 9px;border-top:1px solid var(--line)}thead th{background:var(--wash);font-size:12px;font-weight:600;color:var(--sub);padding:8px 7px}thead tr:first-child th{font-size:12px;letter-spacing:.15px}thead tr+tr th{padding-block:6px}tbody th,.left{text-align:left;padding-left:20px;font-weight:600}tbody th{font-size:14px}tbody tr:hover{background:var(--wash)}.edge{border-left:1px solid var(--line)}.gateway{color:var(--accent)}.path{display:inline-flex;align-items:center;gap:5px;font-weight:550}.path svg{width:16px;height:16px;stroke:currentColor;fill:none;stroke-width:1.7;stroke-linejoin:round;stroke-linecap:round}.both{font-size:11px;margin-left:6px;color:var(--sub);vertical-align:2px}.path.ble svg{color:var(--sub)}.missing,.last{color:var(--sub)}.last{font-size:12px}.last b{font-weight:500;color:var(--primary-text-color,#213c51)}.last div+div{margin-top:2px}
.signal{padding:5px 4px;min-width:74px}.tile{display:flex;align-items:center;justify-content:center;gap:7px;border-radius:7px;font-weight:600;font-variant-numeric:tabular-nums;background:color-mix(in srgb,var(--tone) 10%,transparent);min-height:30px}.strong{--tone:#079765}.fair{--tone:#d39609}.weak{--tone:#d45249}.bars{display:inline-flex;align-items:flex-end;gap:2px;height:13px}.bars i{display:block;background:var(--tone);width:3px;border-radius:1px;height:5px}.bars i+i{height:9px}.bars i+i+i{height:13px}.weak i+i,.fair i:last-child{opacity:.23}.tile.none{background:transparent;color:var(--sub)}footer{border-top:1px solid var(--line);padding-block:13px;gap:10px}.key{display:flex;gap:15px;align-items:center;flex-wrap:wrap}.key span{display:flex;gap:6px;align-items:center}
.mobile{display:none}.empty{padding:20px}.stamp{font-size:12px;color:var(--sub)}.sort{padding:3px 4px;font-weight:600}button:hover{color:var(--accent)}
@container(max-width:920px){.wrap{display:none}.mobile{display:block}header,footer{padding:14px 16px}h2{font-size:18px}.mobile section{border-top:1px solid var(--line);padding:12px 15px}.name{font-weight:650}.line{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:7px}.rail{display:flex;gap:6px;align-items:center;font-size:13px}.rail small{margin:0}.rail+.rail{border-left:1px solid var(--line);padding-left:9px}.line+.line{margin-top:6px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(55px,1fr));gap:5px;text-align:center;margin-top:8px}.grid>div{display:flex;flex-direction:column;justify-content:flex-end}.grid>div>.tile{flex:none;width:100%}.grid small{font-size:11px;overflow-wrap:anywhere;margin:0 0 4px}.tile{gap:4px;font-size:12px}.last{margin-top:5px}.switch button{min-height:34px}.key{gap:10px}}

:host{--bg:#fff;--wash:#f2f6fa;--sub:#455970;--line:#dce5ed;--accent:#1263ac;--primary-text-color:#142c42;color:#142c42;color-scheme:light}
.wrap{max-height:calc(100dvh - 185px);min-height:135px;overscroll-behavior:contain}
thead{position:sticky;top:0;z-index:4;box-shadow:0 1px #d4dfe9}
thead .left,tbody th{position:sticky;left:0;z-index:2;box-shadow:1px 0 #dce5ed}
thead .left{z-index:5}tbody th{background:white}tbody tr:hover th{background:var(--wash)}
thead th{font-size:13px;color:#354b61}thead tr:first-child th{font-size:13px}
table{table-layout:fixed;min-width:var(--matrix-min)}
thead th,tbody th,td:not(.signal),.sort,.path,.last,.grid small{
 white-space:normal;overflow-wrap:anywhere;word-break:normal;line-height:1.25;text-wrap:balance
}
.sort{max-width:100%;padding-inline:1px}
.path{display:inline-flex;max-width:100%;min-width:0;vertical-align:middle;justify-content:center}
.path svg{flex:none}
.path .label{min-width:0;max-width:100%;white-space:normal;overflow-wrap:anywhere}
.both{display:inline-block;vertical-align:middle}
td[colspan="2"] .path{max-width:calc(100% - 36px)}
.mobile .flex{min-width:0;max-width:100%;flex-wrap:wrap}
.mobile .rail,.mobile .grid>div{min-width:0;max-width:100%}
.mobile .rail .path{min-width:0;flex:1 1 auto}

.signal{padding:4px 3px}.signal:last-child{padding-right:3px}
.tile{height:33px;border-radius:5px;color:#132436;background:var(--heat);font-weight:750;font-size:15px;letter-spacing:.1px;gap:9px}
.tile.best{box-shadow:inset 0 0 0 2px #143349}
.tile.none{background:#f4f6f9;color:#738295;font-weight:500}
.tile .bars{--tone:#192e3b}.tile .bars i{width:3px}.weak i+i,.fair i:last-child{opacity:.18}
.key{gap:8px}.key .outline{display:inline-block;width:21px;height:14px;border:2px solid #143349;border-radius:4px;margin-left:10px}
.gradient{height:12px;width:145px;border-radius:3px;background:linear-gradient(to right,#f47974,#ffb567,#ffe37e,#acd992,#4aca9a)}
footer{color:#41536a} .last b{font-weight:600}
@container(max-width:920px){.tile{font-size:13px;gap:4px}.key{row-gap:8px}.gradient{width:94px}.key .outline{margin-left:0}.key .winner{white-space:nowrap}}
`;
class ShadeRouting extends HTMLElement{
 constructor(){super();this.attachShadow({mode:'open'});this.mode='All shades';this.sort=null;
 this.shadowRoot.addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;
 if(b.dataset.mode)this.mode=b.dataset.mode;
 else this.sort=this.sort===b.dataset.sort?null:b.dataset.sort;
 this.saveView();
 const index=Array.from(this.shadowRoot.querySelectorAll('button')).indexOf(b);this.render();this.shadowRoot.querySelectorAll('button')[index]?.focus({preventScroll:true})})}
 setConfig(config){if(!config.entity) throw Error('Select a routing summary entity');this.config=config;this.restoreView();this.update()}
 // Session storage is optional in embedded dashboards. Live updates keep the
 // same matrix instance, even when the status sensor temporarily disappears.
 restoreView(){
   if(!this.config.viewKey)return;
   try {
     const view=JSON.parse(sessionStorage.getItem(this.config.viewKey));
     this.mode=view?.mode==='Changes'?'Changes':'All shades';
     this.sort=typeof view?.sort==='string'?view.sort:null;
   } catch { /* Storage unavailable or invalid. Keep the in-memory defaults. */ }
 }
 saveView(){
   if(!this.config.viewKey)return;
   try {
     if(this.mode==='All shades'&&this.sort===null)sessionStorage.removeItem(this.config.viewKey);
     else sessionStorage.setItem(this.config.viewKey,JSON.stringify({mode:this.mode,sort:this.sort}));
   } catch { /* This tab can still filter and sort without storage. */ }
 }
 set hass(value){this.h=value;this.update()}
 loadNames(){
 const h=this.h, key=globalThis.location?.pathname?.split('/')[1];
 if(!key||!h?.callWS||this.loading||Date.now()<(this.reloadAt||0))return;
 this.loading=true;this.reloadAt=Date.now()+60000;
 h.callWS({type:'lovelace/config',url_path:key}).then(config=>{
   const names=new Map();
   const visit=node=>{
     if(!node||typeof node!=='object')return;
     if(typeof node.name==='string'&&node.name.trim()&&typeof node.bottom==='string'&&node.bottom.startsWith('cover.')){
       const label=node.name.trim();
       names.set(node.bottom,names.has(node.bottom)&&names.get(node.bottom)!==label?null:label);
     }
     Object.values(node).forEach(visit);
   };
   visit(config?.views);this.floorNames=names;this.render();
 }).catch(()=>{}).finally(()=>{this.loading=false});
 }
 resolvedRows(data){
   const h=this.h;
   if(!h?.devices||!h.entities||!data?.shades||data.preview||this.inventoryNames)return data;
   const devices=new Map(), ambiguous=new Set(), seen=new Set();
   for(const row of data.shades){
     if(seen.has(row.name))ambiguous.add(row.name);
     seen.add(row.name);
   }
   for(const [id,entry] of Object.entries(h.entities)){
     if(!id.startsWith('cover.')||!entry.device_id)continue;
     const st=h.states[id]?.attributes,device=h.devices[entry.device_id];
     if(!device?.name||!seen.has(device.name))continue;
     if(st?.graber_position_entity!==this.config.entity&&st?.bluetooth_signal_entity!==this.config.entity)continue;
     const prev=devices.get(device.name);
     if(prev&&prev.id!==entry.device_id)ambiguous.add(device.name);
     const record=prev||{id:entry.device_id,user:device.name_by_user,labels:new Set()};
     const label=this.floorNames?.get(id);
     if(label)record.labels.add(label);
     devices.set(device.name,record);
   }
   return {...data,shades:data.shades.map(row=>{
     const d=devices.get(row.name);
     if(!d||ambiguous.has(row.name))return row;
     const name=d.labels.size===1?[...d.labels][0]:d.user;
     return name?{...row,name}:row;
   })};
 }
 update(){if(!this.config||!this.h)return;
 const snap=this.h.states[this.config.entity];this.inventoryNames=!!snap?.attributes?.shade_names;
 if(snap===this.previous&&snap&&this.devices===this.h.devices&&this.entities===this.h.entities)return;
 this.previous=snap;this.devices=this.h.devices;this.entities=this.h.entities;
 if(snap?.attributes?.routing_matrix&&!this.inventoryNames)this.loadNames();
 this.data=snap&&!['unknown','unavailable'].includes(snap.state)?snap.attributes.routing_matrix:null;this.render()}
 connectedCallback(){clearInterval(this.timer);this.timer=setInterval(()=>this.render(),60000)}
 disconnectedCallback(){clearInterval(this.timer)}
 getCardSize(){return 13}
 render(){
 const data=this.resolvedRows(this.data);
 if(!data||data.version!==1||!Array.isArray(data.paths)||!Array.isArray(data.shades)){
 this.shadowRoot.innerHTML='<style>'+css+'</style><article class="empty">Routing data unavailable</article>';return}
 const label=receiverLabeler(this.h?.devices);
 const byId=new Map(data.paths.filter(p=>p&&typeof p.id==='string'&&p.id).map(p=>[p.id,p.type==='ble'&&!data.preview?{...p,label:label(p.id,p.label)}:p]));
 const proxies=Array.from(byId.values()).filter(p=>p.type==='ble');
 const now=data.preview===true?data.at:Date.now()/1000;
 const samples=(s,p)=>{const item=s.signals?.[p.id],age=now-item?.at,v=item?.rssi;
 return Number.isFinite(item?.at)&&Number.isFinite(v)&&v<0&&v>=-127&&Number.isFinite(age)&&age>=0&&age<7200?{v,age}:null};
 const rows=data.shades.map(s=>({s,r:routes(s,byId)}));const changed=rows.filter(x=>x.r.some(y=>y.last));
 const shown=this.mode==='Changes'?changed.slice():rows.slice();
 if(this.sort&&byId.get(this.sort)?.type==='ble')shown.sort((a,b)=>(samples(b.s,byId.get(this.sort))?.v??-999)-(samples(a.s,byId.get(this.sort))?.v??-999));
 const path=p=>p?'<span class="path '+p.type+'">'+icon(p.type==='gateway')+'<span class="label">'+esc(p.label)+'</span></span>':'<span class="missing">—</span>';
 const bars='<span class="bars" aria-hidden="true"><i></i><i></i><i></i></span>';
 // A common dBm scale makes columns and rows directly comparable.
 const stops=[[-100,[244,121,116]],[-90,[255,181,103]],[-80,[255,227,126]],[-70,[172,217,146]],[-60,[74,202,154]]];
 const heat=v=>{
   const x=Math.max(0,Math.min(4,(v-stops[0][0])/10)),i=Math.min(3,Math.floor(x));
   return 'rgb('+stops[i][1].map((a,j)=>Math.round(a+(stops[i+1][1][j]-a)*(x-i))).join(',')+')';
 };
 const peaks=new Map(shown.map(({s})=>[s,Math.max(...proxies.map(p=>samples(s,p)?.v??-Infinity))]));
 const tile=(s,p)=>{const x=samples(s,p);if(!x)return '<span class="tile none" aria-label="No recent reading">—</span>';
 const best=x.v===peaks.get(s);const hint=(best?'Strongest for this shade · ':'')+esc(p.label)+' · '+x.v+' dBm · '+Math.floor(x.age/60)+' min ago';
 return '<span class="tile '+(x.v>=-75?'strong':x.v>=-88?'fair':'weak')+(best?' best':'')+'" style="--heat:'+heat(x.v)+'" title="'+hint+'" aria-label="'+hint+'">'+bars+'−'+Math.abs(x.v)+'</span>'};
 const merged=r=>r.length===2&&r[0].next&&r[0].next===r[1].next;
 const last=r=>r.filter(a=>a.last).map(a=>'<div>'+ (a.key==='top'?'Top':'Bottom')+' · <b>'+esc(a.last.label)+'</b></div>').join('');
 const hasLast=changed.length>0;
 const head='<header><div><h2>Shade Routing &amp; Bluetooth Status</h2><small>'+rows.length+' shades · '+proxies.length+' Bluetooth receivers'+(data.preview===true?' · Preview':'')+'</small></div><div class="switch">'+['All shades','Changes'].map(k=>'<button data-mode="'+k+'" aria-pressed="'+(this.mode===k)+'">'+k+(k==='Changes'?' ('+changed.length+')':'')+'</button>').join('')+'</div></header>';
 const table='<div class="wrap"><table aria-label="Shade routes and signal strength" style="--matrix-min:'+(430+(hasLast?148:0)+proxies.length*104)+'px"><colgroup><col style="width:196px"><col span="2" style="width:117px">'+(hasLast?'<col style="width:148px">':'')+proxies.map(()=>'<col>').join('')+'</colgroup><thead><tr><th rowspan="2" class="left">Shade</th><th colspan="2" class="edge">Next Command</th>'+(hasLast?'<th rowspan="2" class="edge">Last Command</th>':'')+(proxies.length?'<th class="edge" colspan="'+proxies.length+'">Bluetooth signal · dBm</th>':'')+'</tr><tr><th class="edge">Bottom</th><th>Top</th>'+proxies.map((p,i)=>'<th class="'+(!i?'edge':'')+'"><button class="sort" title="Sort by signal strength" data-sort="'+esc(p.id)+'">'+esc(p.label)+(this.sort===p.id?' ↓':'')+'</button></th>').join('')+'</tr></thead><tbody>'+shown.map(({s,r})=>'<tr><th scope="row">'+esc(s.name)+'</th>'+(merged(r)?'<td class="edge" colspan="2" aria-label="Both rails via '+esc(r[0].next.label)+'">'+path(r[0].next)+'<span class="both">Both</span></td>':'<td class="edge">'+path(r[0].next)+'</td><td>'+(r[1]?path(r[1].next):'<span class="missing" title="Single rail">N/A</span>')+'</td>')+(hasLast?'<td class="edge last">'+last(r)+'</td>':'')+proxies.map((p,i)=>'<td class="signal '+(!i?'edge':'')+'">'+tile(s,p)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
 const mobile='<div class="mobile">'+shown.map(({s,r})=>'<section><div class="line"><span class="name">'+esc(s.name)+'</span></div><div class="line"><div class="flex"><small>Next</small>'+(merged(r)?[r[0]]:r).map(a=>'<div class="rail"><small>'+(merged(r)?'Both':a.key==='top'?'Top':'Bottom')+'</small>'+path(a.next)+'</div>').join('')+'</div></div>'+(last(r)?'<div class="last">Last command'+last(r)+'</div>':'')+'<div class="grid" aria-label="Bluetooth signal in dBm">'+proxies.map(p=>'<div><small>'+esc(p.label)+'</small>'+tile(s,p)+'</div>').join('')+'</div></section>').join('')+'</div>';
 const foot='<footer><span>Last Command appears only when the route differs.</span><div class="key"><span>Weak −100</span><i class="gradient"></i><span>−60 Strong</span><span class="winner"><i class="outline"></i>Strongest per shade</span></div></footer>';
 this.shadowRoot.innerHTML='<style>'+css+'</style><article>'+head+(shown.length?table+mobile:'<div class="empty">No '+(rows.length?'route changes':'shades')+' to show.</div>')+foot+'</article>';
 }
}
if(!customElements.get('graber-community-routing-matrix'))customElements.define('graber-community-routing-matrix',ShadeRouting);
})();
}

// Read-only receiver health. No timers or network requests.
export class GraberRecoveryCard extends Base {
  setConfig(config) {
    if (!/^sensor\.[a-z0-9_]+$/.test(config?.entity || "")) throw new Error("Select a receiver status sensor");
    this.entity = config.entity;
    this.previous = null;
    if (this.state) this.render();
  }
  set hass(hass) {
    this.state = hass;
    if (this.entity) this.render();
  }
  getCardSize() { return 8; }
  render() {
    const snap = this.state.states[this.entity];
    if (this.shadowRoot && this.previous === snap && this.devices === this.state.devices) return;
    this.previous = snap;
    this.devices = this.state.devices;
    const root = this.shadowRoot || this.attachShadow({mode:"open"});
    const label = receiverLabeler(this.devices);
    const available = snap && !["unknown","unavailable"].includes(snap.state);
    const rows = Object.entries(available ? snap.attributes.receivers || {} : {}).map(([id,r])=>{
      return {...r, id, name:label(id,r.name)};
    });
    const states = {quarantined:"Isolated",degraded:"Degraded",testing:"Testing",normal:"Normal"};
    const rank = r => Object.keys(states).indexOf(r.circuit);
    rows.sort((a,b)=>rank(a)-rank(b) || a.name.localeCompare(b.name));
    const style = node("style", `
      :host{display:block;color:var(--primary-text-color,#172e43);font:14px/1.4 var(--primary-font-family,system-ui);padding:clamp(6px,1.5vw,22px)}
      *{box-sizing:border-box}
      article{container-type:inline-size;margin:auto;max-width:1120px;background:var(--ha-card-background,var(--card-background-color,#fff));border:1px solid var(--divider-color,#dce4ec);border-radius:18px;overflow:hidden}
      header{padding:23px 24px 20px;display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}
      h2{font-size:21px;letter-spacing:-.5px;margin:0}p{margin:4px 0 0}
      p,footer,thead,.detail,small{color:var(--secondary-text-color,#526679)}
      table{border-spacing:0;width:100%;table-layout:fixed;font-variant-numeric:tabular-nums}
      th,td{text-align:left;padding:16px 9px;border-top:1px solid var(--divider-color,#dce4ec);overflow-wrap:anywhere}
      thead th{background:color-mix(in srgb,currentColor 6%,transparent);font-size:13px;font-weight:600;padding-block:11px}
      th:first-child{width:29%;padding-left:24px}th:nth-child(2){width:18%}th:nth-child(3){width:21%}th:nth-child(4){width:11%}th:nth-child(5){width:9%}
      tbody th{font-size:15px;font-weight:600}td:last-child,thead th:last-child{text-align:right;padding-right:24px}
      .detail{font-size:12px;display:block;font-weight:400}
      .badge{display:inline-flex;align-items:center;gap:7px;border-radius:100px;padding:5px 10px;font-weight:600;font-size:13px;background:color-mix(in srgb,var(--dot) 12%,transparent)}
      .badge:before{content:"";width:8px;height:8px;background:var(--dot);border-radius:50%}
      strong{font-weight:600}.stat{display:flex;flex-wrap:wrap;gap:3px 9px;align-items:baseline}
      .track{height:5px;border-radius:5px;background:color-mix(in srgb,currentColor 10%,transparent);max-width:150px;margin-top:7px}
      .fill{background:var(--primary-color,#227aaa);height:100%;border-radius:5px}
      footer{font-size:12px;padding:15px 24px;border-top:1px solid var(--divider-color,#dce4ec)}
      small{display:none}.empty{padding:4px 24px 24px}
      @container(max-width:799px){
        header{padding:16px}h2{font-size:19px}p{font-size:13px}
        table,tbody{display:block}thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
        tr{display:grid;grid-template-columns:1.55fr 1fr .8fr 1fr;align-items:start;gap:12px 6px;padding:16px;border-top:1px solid var(--divider-color,#dce4ec)}
        tbody th:first-child,td,td:last-child{padding:0;width:auto;border:0}
        tbody th:first-child{grid-column:1/3;align-self:center}
        td:nth-child(2){grid-column:3/5;justify-self:end;align-self:center}
        small{display:block;font-size:12px;margin-bottom:4px}
        .stat{gap:1px 6px}.track{margin-top:4px;width:90%}
        footer{padding:14px 16px}
      }
      @container(max-width:350px){
        tr{grid-template-columns:1fr 1fr;padding:12px}
        tbody th:first-child,td:nth-child(2){grid-column:auto}
        td:nth-child(4){text-align:right}
      }
    `);
    const article = node("article"), header = node("header"), title = node("div");
    title.append(node("h2","Proxy Recovery"),node("p",available ?
      rows.length+" receivers · "+rows.filter(r=>r.circuit==="normal").length+" normal" : "Status unavailable"));
    header.append(title); article.append(header);
    root.replaceChildren(style,article);
    if (!rows.length) {
      article.append(node("div",available ? "Waiting for receiver data." : "Waiting for Home Assistant."));
      return;
    }
    const table=node("table"), head=table.createTHead().insertRow(), body=table.createTBody();
    table.setAttribute("aria-label","Bluetooth receiver health");
    const columns=["Receiver","State","Success","Capacity","Active","Avg. link"];
    for (const text of columns) {const h=node("th",text);h.scope="col";head.append(h);}
    for (const r of rows) {
      const tr=body.insertRow(), name=node("th",r.name);
      name.scope="row"; name.title=r.name+" · "+r.id; tr.append(name);
      if (rows.some(other=>other!==r && other.name===r.name)) {
        const id=node("span",r.id.slice(-8));id.className="detail";name.append(id);
      }
      const state=Object.hasOwn(states,r.circuit)?r.circuit:"unknown";
      const badge=node("span",states[state] || "Unknown");
      badge.className="badge";
      badge.style.setProperty("--dot",({normal:"#18936e",degraded:"#d48b10",quarantined:"#d04747",testing:"#3685d2"})[state] || "#8594a0");
      tr.insertCell().append(badge);
      const field=(i,text)=>{
        const td=tr.insertCell(), label=node("small",columns[i]);label.setAttribute("aria-hidden","true");td.append(label);
        if (text!=null) td.append(node("strong",String(text)));return td;
      };
      const success=field(2);
      if (r.attempts>0 && Number.isInteger(r.successes)) {
        const rate=100*r.successes/r.attempts, stat=node("div"), detail=node("span",r.successes+" / "+r.attempts);
        stat.className="stat";detail.className="detail";
        stat.append(node("strong",(rate===100?"100":Math.floor(rate*10)/10)+"%"),detail);
        const track=node("div"),fill=node("div");track.className="track";fill.className="fill";
        fill.style.width=rate+"%";track.append(fill);success.append(stat,track);
      } else success.append(node("span","No attempts"));
      field(3,(r.effective??"—")+" / "+(r.discovered??"—"));
      field(4,r.active??"—");
      field(5,Number.isFinite(r.mean_connect_seconds)?r.mean_connect_seconds.toFixed(2)+" s":"—");
    }
    article.append(table,node("footer","Success counts operations since startup. Capacity shows usable slots out of those reported. A dash means no measurement."));
  }
}
if (globalThis.customElements && !customElements.get("graber-community-recovery-card"))
  customElements.define("graber-community-recovery-card", GraberRecoveryCard);
