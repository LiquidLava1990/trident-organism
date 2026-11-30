"""The dashboard's three page templates, Home (PAGE), Journal (JOURNAL_PAGE) and Settings (SETTINGS_PAGE), and the
refusal a visitor without the owner key gets (OWNER_ONLY_PAGE): one dark theme, no external resources. Home and Journal
draw journal entries with the one JOURNAL_ENTRY_SCRIPT.

Templates only. core.dashboard fills the placeholders: @@TOKEN@@ and @@START@@ (every page), @@OBJECTIVE@@ (Home)
and @@GROUPS@@ (Settings). Every value from the organism reaches the DOM through textContent or DOM builders, never as
markup; the only serialisation in the scripts is the body of a POST. Every page polls the status through fetchStatus:
while nothing answers they show one waiting line, a status naming another start (@@START@@) reloads the page once
(its POST token is stale), and a 403 shows the Desktop icon line and stops polling. Every status poll carries
PAGE_POLL_HEADER: core.dashboard counts only such polls as an open page, since an older build's page never reloads itself.
Home's first card is the creature (core.creature_page): its status block is drawn from the same poll, with no polling of its own.
"""

from __future__ import annotations

from core.creature_page import CREATURE_CARD, CREATURE_SCRIPT, CREATURE_STYLE

FIRST_MODEL ="First Model The Server Offers"  # the Model card's choice for an empty model name (core.llm)
PAGE_POLL_HEADER = "X-Organism-Page"  # marks this build's status polls: only those count as an open page (core.owner_key)

STYLE =r"""<style>
:root{
  --page:#0a0d14;--surface:#111725;--raised:#18202f;--hairline:#232d40;--hairline-strong:#33405a;
  --text:#e7ecf5;--muted:#8a96ab;--accent:#3dd6c6;--accent-2:#5b9dff;--kept:#3ecf8e;--reverted:#ff6b6b;
  --warning:#f5b84a;--idle:#7d89a1;--violet:#b48cff;--on-accent:#04211e;
  --radius:12px;--radius-small:8px;
  --sans:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --mono:ui-monospace,"Cascadia Mono",Consolas,"SF Mono",Menlo,monospace;
  --elevation:0 1px 0 rgba(255,255,255,.03) inset,0 8px 24px rgba(0,0,0,.22);
  color-scheme:dark;
}
*{box-sizing:border-box}
*{scrollbar-width:thin;scrollbar-color:#2c3850 transparent}
::-webkit-scrollbar{width:8px;height:8px}
::-webkit-scrollbar-thumb{background:#2c3850;border-radius:8px}
::-webkit-scrollbar-track{background:transparent}
[hidden]{display:none!important}
html{background:var(--page)}
body{margin:0;min-height:100vh;font:14px/1.5 var(--sans);color:var(--text);-webkit-font-smoothing:antialiased;
  background:radial-gradient(1100px 520px at 8% -8%,rgba(61,214,198,.07),transparent 60%),
             radial-gradient(900px 480px at 100% 0,rgba(91,157,255,.06),transparent 60%),var(--page)}
h1{font-size:22px;font-weight:650;margin:0;letter-spacing:-.01em}
h2{font-size:15px;font-weight:600;margin:0;letter-spacing:.005em}
h3{font-size:12px;font-weight:600;margin:0;color:var(--muted)}
p{margin:0}
a{color:var(--accent-2)}
code,pre,.mono{font-family:var(--mono);font-variant-numeric:tabular-nums}
.caption,.muted{color:var(--muted);font-size:12px}
:focus-visible{outline:2px solid var(--accent-2);outline-offset:2px;border-radius:6px}

/* top bar */
.topbar{position:sticky;top:0;z-index:20;display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap;padding:12px 24px;
  background:rgba(10,13,20,.86);backdrop-filter:blur(12px);border-bottom:1px solid var(--hairline)}
.brand{display:flex;align-items:center;gap:8px;color:var(--text);text-decoration:none;font-weight:650;font-size:16px;white-space:nowrap}
.brand svg{width:24px;height:24px;color:var(--accent)}
.live{display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap;min-width:0}
.status{display:inline-flex;align-items:center;gap:8px;padding:4px 12px;border-radius:999px;font-size:13px;font-weight:600;
  color:var(--idle);background:rgba(125,137,161,.12);border:1px solid rgba(125,137,161,.3)}
.status .dot{width:8px;height:8px;border-radius:50%;background:currentColor}
.status[data-state=waking]{color:var(--accent);background:rgba(61,214,198,.12);border-color:rgba(61,214,198,.35)}
.status[data-state=waking] .dot{animation:pulse 1.8s ease-out infinite}
.status[data-state=sleeping]{color:var(--accent-2);background:rgba(91,157,255,.12);border-color:rgba(91,157,255,.35)}
.status[data-state*=waiting]{color:var(--warning);background:rgba(245,184,74,.12);border-color:rgba(245,184,74,.35)}
.status[data-state*=paused]{color:var(--warning);background:rgba(245,184,74,.12);border-color:rgba(245,184,74,.35)}
.status[data-state=unreachable]{color:var(--reverted);background:rgba(255,107,107,.12);border-color:rgba(255,107,107,.35)}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(61,214,198,.6)}70%{box-shadow:0 0 0 7px rgba(61,214,198,0)}100%{box-shadow:0 0 0 0 rgba(61,214,198,0)}}
.meta{font-size:13px;color:var(--muted);white-space:nowrap}
.meta b{color:var(--text);font-weight:600}
.tabs{display:flex;gap:4px;padding:4px;margin-left:auto;background:var(--surface);border:1px solid var(--hairline);border-radius:10px}
.tabs a{padding:6px 14px;border-radius:7px;color:var(--muted);text-decoration:none;font-weight:600;font-size:13px}
.tabs a:hover{color:var(--text)}
.tabs a[aria-current=page]{background:var(--raised);color:var(--text);box-shadow:0 0 0 1px var(--hairline)}
.actions{display:flex;gap:8px;flex-wrap:wrap}

/* buttons and controls */
.btn,.save{font:inherit;font-size:13px;font-weight:600;padding:8px 14px;border-radius:var(--radius-small);cursor:pointer;
  border:1px solid var(--hairline);background:var(--raised);color:var(--text);transition:background .15s,border-color .15s,color .15s;white-space:nowrap}
.btn:hover,.save:hover{border-color:var(--hairline-strong);background:#1e283a}
.btn.primary,.save{background:var(--accent);color:var(--on-accent);border-color:transparent}
.btn.primary:hover,.save:hover{background:#5fe0d2}
.btn.danger{background:transparent;color:var(--reverted);border-color:rgba(255,107,107,.35)}
.btn.danger:hover{background:rgba(255,107,107,.1)}
.btn.ghost{background:transparent}
.btn:disabled{opacity:.45;cursor:default}
.icon-btn{display:inline-grid;place-items:center;width:28px;height:28px;padding:0;border-radius:7px;border:1px solid transparent;
  background:transparent;color:var(--muted);cursor:pointer}
.icon-btn svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linejoin:round;stroke-linecap:round}
.icon-btn:hover{background:var(--raised);color:var(--text)}
.icon-btn.up[aria-pressed=true]{color:var(--kept);background:rgba(62,207,142,.12);border-color:rgba(62,207,142,.35)}
.icon-btn.down[aria-pressed=true]{color:var(--reverted);background:rgba(255,107,107,.12);border-color:rgba(255,107,107,.35)}
.icon-btn[aria-pressed=true] path{fill:currentColor;fill-opacity:.25}
textarea,input,select{font:inherit;color:var(--text);background:var(--page);border:1px solid var(--hairline);border-radius:var(--radius-small);
  padding:8px 12px;width:100%;transition:border-color .15s}
textarea:hover,input:hover,select:hover{border-color:var(--hairline-strong)}
textarea:focus,input:focus,select:focus{border-color:var(--accent);outline:none;box-shadow:0 0 0 3px rgba(61,214,198,.15)}
.chip{display:inline-flex;align-items:center;gap:6px;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap;
  color:var(--muted);background:var(--raised);border:1px solid var(--hairline)}
.chip.kept,.chip.on,.chip.good{color:var(--kept);background:rgba(62,207,142,.12);border-color:rgba(62,207,142,.3)}
.chip.reverted,.chip.bad{color:var(--reverted);background:rgba(255,107,107,.12);border-color:rgba(255,107,107,.3)}
.chip.failed,.chip.warn{color:var(--warning);background:rgba(245,184,74,.12);border-color:rgba(245,184,74,.3)}
.chip.voided{color:var(--violet);background:rgba(180,140,255,.12);border-color:rgba(180,140,255,.3)}
.chip.idle,.chip.off{color:var(--idle);background:rgba(125,137,161,.1);border-color:rgba(125,137,161,.28)}
.chip.info{color:var(--accent-2);background:rgba(91,157,255,.12);border-color:rgba(91,157,255,.3)}
.chip.live{color:var(--accent);background:rgba(61,214,198,.12);border-color:rgba(61,214,198,.3)}
.badge{font-size:11px;font-weight:600;padding:2px 8px;border-radius:6px;color:var(--muted);border:1px solid var(--hairline);white-space:nowrap}

/* toast */
.toast{position:fixed;right:24px;bottom:24px;z-index:30;max-width:min(420px,calc(100vw - 48px));padding:12px 16px;border-radius:10px;
  background:var(--raised);border:1px solid var(--hairline-strong);box-shadow:0 12px 32px rgba(0,0,0,.4);font-size:13px}
.toast[data-tone=good]{border-color:rgba(62,207,142,.5)}
.toast[data-tone=bad]{border-color:rgba(255,107,107,.6)}
.page-notice{max-width:640px;margin:96px auto;padding:0 24px;text-align:center;font-size:16px;color:var(--muted)}
body.page-waiting main,body.page-waiting .alarms{display:none}

/* layout */
.grid{display:grid;grid-template-columns:minmax(0,1fr);grid-auto-flow:row dense;gap:16px;padding:16px;max-width:1680px;margin:0 auto}
@media (min-width:800px){
  .grid{grid-template-columns:repeat(2,minmax(0,1fr));padding:24px}
  .span-2,.span-all,.now{grid-column:1/-1}
}
@media (min-width:1280px){
  .grid{grid-template-columns:repeat(3,minmax(0,1fr))}
  .span-2{grid-column:span 2}
  .now{grid-column:auto}
}
.card{display:flex;flex-direction:column;gap:12px;min-width:0;padding:16px;border-radius:var(--radius);border:1px solid var(--hairline);
  background:linear-gradient(180deg,rgba(255,255,255,.018),transparent 120px),var(--surface);box-shadow:var(--elevation)}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.scroll{overflow:auto;max-height:520px;padding-right:4px;min-height:0}
.scroll>*{flex-shrink:0}
.empty{display:flex;align-items:center;gap:8px;padding:12px 16px;border:1px dashed var(--hairline-strong);border-radius:var(--radius-small);
  color:var(--muted);font-size:13px;line-height:1.5}
.empty::before{content:"";flex:none;width:6px;height:6px;border-radius:50%;background:var(--idle)}
.stack{display:flex;flex-direction:column;gap:12px;min-width:0}
.lead{font-weight:550}
.sentence{font-size:13px;color:var(--muted)}
.sentence b{color:var(--text);font-weight:600}

/* journal: Home's Journal card and the Journal view */
.timeline{list-style:none;margin:0;padding:0}
.entry{position:relative;padding:0 0 20px 26px;display:flex;flex-direction:column;gap:6px}
.entry::before{content:"";position:absolute;left:5px;top:18px;bottom:0;width:2px;background:var(--hairline)}
.entry:last-child{padding-bottom:4px}
.entry:last-child::before{display:none}
.entry-dot{position:absolute;left:0;top:5px;width:12px;height:12px;border-radius:50%;background:var(--tone,var(--idle));
  box-shadow:0 0 0 3px var(--surface)}
.entry.kept{--tone:var(--kept)}
.entry.reverted{--tone:var(--reverted)}
.entry.failed{--tone:var(--warning)}
.entry.voided{--tone:var(--violet)}
.entry-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.entry-head .wake{font-weight:650}
.entry-meta{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:12px;color:var(--muted)}
.entry-meta b{color:var(--text);font-weight:600;font-family:var(--mono);font-variant-numeric:tabular-nums}
.did{font-size:13px;line-height:1.55;overflow-wrap:anywhere;white-space:pre-wrap}
.did.clamped{display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden}
.reason{font-size:13px;color:var(--muted);overflow-wrap:anywhere}
.reason b{color:var(--text);font-weight:600}
.linkish{align-self:flex-start;padding:0;border:0;background:none;color:var(--accent-2);font:inherit;font-size:12px;font-weight:600;cursor:pointer;
  text-decoration:none}
.linkish:hover{text-decoration:underline}
.linkish:disabled{opacity:.45;cursor:default}
</style>"""

HOME_STYLE = r"""<style>
/* alarms */
.alarms{display:grid;gap:8px;max-width:1680px;margin:16px auto 0;padding:0 24px}
.alarm{display:flex;gap:12px;align-items:flex-start;padding:12px 16px;border-radius:var(--radius);
  background:rgba(255,107,107,.1);border:1px solid rgba(255,107,107,.4)}
.alarm svg{flex:none;width:20px;height:20px;color:var(--reverted);margin-top:1px}
.alarm b{color:var(--reverted)}

/* chat */
.chat{min-height:440px}
.thread{flex:1;display:flex;flex-direction:column;gap:12px;overflow-y:auto;min-height:280px;max-height:480px;padding:4px 4px 8px}
.msg{display:flex;flex-direction:column;gap:4px;max-width:min(78%,680px)}
.msg.owner{align-self:flex-end;align-items:flex-end}
.bubble{padding:10px 14px;border-radius:14px;white-space:pre-wrap;overflow-wrap:anywhere}
.msg.owner .bubble{background:rgba(61,214,198,.14);border:1px solid rgba(61,214,198,.32);border-bottom-right-radius:4px}
.msg.organism .bubble{background:var(--raised);border:1px solid var(--hairline);border-bottom-left-radius:4px}
.msg-meta{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted)}
.msg-meta .who{font-weight:600}
.rating{display:inline-flex;gap:2px}
.typing{align-self:flex-start;font-size:12px;color:var(--muted);padding:4px 8px}
.composer{display:flex;gap:8px;align-items:flex-end;padding-top:12px;border-top:1px solid var(--hairline)}
.composer textarea{flex:1;resize:none;min-height:44px;max-height:160px;line-height:1.5}
.composer .btn{height:44px;min-width:88px}

/* now */
.facts{display:grid;gap:12px;margin:0;grid-template-columns:repeat(auto-fit,minmax(180px,1fr))}
.fact{min-width:0;padding:10px 12px;border-radius:var(--radius-small);background:var(--raised);border:1px solid var(--hairline)}
.fact dt{font-size:12px;color:var(--muted)}
.fact dd{margin:2px 0 0;font-weight:600;overflow-wrap:anywhere;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.fact .caption{display:block;font-weight:400;margin-top:2px}
@media (min-width:1280px){.now .facts{grid-template-columns:minmax(0,1fr)}}

/* stat tiles */
.stats{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}
.tile{display:flex;flex-direction:column;gap:4px;min-width:0;padding:16px;border-radius:var(--radius);border:1px solid var(--hairline);
  background:var(--surface);box-shadow:var(--elevation)}
.tile h2{font-size:12px;font-weight:600;color:var(--muted)}
.big{font:600 28px/1.2 var(--mono);font-variant-numeric:tabular-nums;letter-spacing:-.02em;overflow-wrap:anywhere}
.big small{font-size:13px;font-weight:500;color:var(--muted);margin-left:6px;letter-spacing:0}
.spark{display:block;width:100%;height:32px;margin-top:4px}

/* meters and bars */
.meter{height:8px;border-radius:999px;background:var(--raised);overflow:hidden;border:1px solid var(--hairline)}
.meter>span{display:block;height:100%;min-width:3px;border-radius:inherit;background:var(--tone,var(--accent))}
.meter.thin{height:5px}
.measure-row{display:grid;grid-template-columns:minmax(0,1fr);gap:4px}
.measure-row .line{display:flex;justify-content:space-between;gap:12px;font-size:13px}
.measure-row .line span:last-child{color:var(--muted);text-align:right}

/* driver */
.road{list-style:none;margin:0;padding:0}
.step{position:relative;padding:0 0 16px 28px}
.step::before{content:"";position:absolute;left:7px;top:20px;bottom:2px;width:2px;background:var(--hairline)}
.step:last-child{padding-bottom:0}
.step:last-child::before{display:none}
.step-dot{position:absolute;left:0;top:3px;width:16px;height:16px;border-radius:50%;border:2px solid currentColor;background:var(--surface)}
.step{color:var(--idle)}
.step.met{color:var(--kept)}
.step.met .step-dot{background:currentColor}
.step.open{color:var(--accent)}
.step.missed{color:var(--reverted)}
.step-title{color:var(--text);font-weight:600;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.step-meta{font-size:12px;color:var(--muted)}
.quote{margin:0;padding:12px 16px;border-left:3px solid var(--accent-2);border-radius:0 var(--radius-small) var(--radius-small) 0;
  background:var(--raised);white-space:pre-wrap;overflow-wrap:anywhere}
.plain-list{margin:0;padding-left:18px;display:flex;flex-direction:column;gap:6px;font-size:13px}
.plain-list li::marker{color:var(--idle)}

/* drives */
.drive{display:flex;flex-direction:column;gap:6px}
.drive-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.drive-name{font-weight:600}
.drive-level{font:600 15px var(--mono);font-variant-numeric:tabular-nums}
.drive-want,.drive-fed{font-size:12px;color:var(--muted)}
.drive-fed{overflow-wrap:anywhere}
.counters{display:grid;grid-template-columns:repeat(auto-fit,minmax(64px,1fr));gap:8px}
.counter{padding:8px;border-radius:var(--radius-small);background:var(--raised);border:1px solid var(--hairline);text-align:center}
.counter b{display:block;font:600 18px var(--mono);font-variant-numeric:tabular-nums}
.counter span{font-size:12px;color:var(--muted)}
.counter.closed b{color:var(--kept)}

/* tables */
.table-wrap{overflow-x:auto;min-width:0}
table{width:100%;border-collapse:collapse;font-size:13px}
th{padding:8px;text-align:left;font-size:12px;font-weight:600;color:var(--muted);border-bottom:1px solid var(--hairline);white-space:nowrap}
td{padding:8px;border-bottom:1px solid rgba(35,45,64,.6);vertical-align:middle}
tr:last-child td{border-bottom:0}
td.num{text-align:right;font-family:var(--mono);font-variant-numeric:tabular-nums;white-space:nowrap}
.share{display:flex;align-items:center;gap:8px;min-width:110px}
.share .meter{flex:1;height:6px}
.share span{font:12px var(--mono);font-variant-numeric:tabular-nums;color:var(--muted);min-width:36px;text-align:right}
.signed{font-family:var(--mono);font-variant-numeric:tabular-nums;font-weight:600}
.signed.pos{color:var(--kept)}
.signed.neg{color:var(--reverted)}
.signed.zero{color:var(--idle)}
.tags{display:flex;gap:4px;flex-wrap:wrap}

/* charts */
.chart-box{display:flex;flex-direction:column;gap:8px}
.chart{display:block;width:100%;height:auto;border-radius:var(--radius-small);background:rgba(10,13,20,.5);border:1px solid var(--hairline)}
.chart text{font:11px var(--mono);font-variant-numeric:tabular-nums}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:12px;color:var(--muted)}
.legend span{display:inline-flex;align-items:center;gap:6px}
.swatch{width:10px;height:10px;border-radius:3px;background:var(--tone)}

/* world */
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(132px,1fr));gap:8px}
.ftile{padding:10px 12px;border-radius:var(--radius-small);background:var(--raised);border:1px solid var(--hairline);min-width:0}
.ftile b{display:block;font-size:13px;font-weight:600;overflow-wrap:anywhere}
.ftile .lvl{font:600 18px var(--mono);font-variant-numeric:tabular-nums;color:var(--accent)}
.ftile .caption{display:block}

/* outbox */
.file{border:1px solid var(--hairline);border-radius:10px;background:var(--raised);overflow:hidden}
.file-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 8px 8px 12px;border-bottom:1px solid var(--hairline)}
.file-head b{font:600 13px var(--mono);overflow-wrap:anywhere}
.file pre{margin:0;padding:12px;max-height:240px;overflow:auto;font-size:12px;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere;background:var(--page)}
.file pre.whole{max-height:none}
.file-tools{display:flex;align-items:center;gap:8px}
.file-tools .linkish{align-self:center}
.command{margin:0;padding:12px;border-radius:var(--radius-small);background:var(--page);border:1px solid var(--hairline);
  font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}
.callout{padding:12px 16px;border-radius:var(--radius-small);background:rgba(245,184,74,.1);border:1px solid rgba(245,184,74,.4);font-size:13px}

/* objective and permissions */
.editor{min-height:300px;resize:vertical;font:13px/1.6 var(--mono)}
.row-actions{display:flex;align-items:center;gap:12px}
.note{font-size:12px;font-weight:600}
.note[data-tone=good]{color:var(--kept)}
.note[data-tone=bad]{color:var(--reverted)}
.perm-list{list-style:none;margin:0;padding:0}
.perm-list li{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 0;border-bottom:1px solid rgba(35,45,64,.6);font-size:13px}
.perm-list li:last-child{border-bottom:0}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
</style>"""

SETTINGS_STYLE = r"""<style>
.settings{display:grid;gap:16px;max-width:1180px;margin:0 auto;padding:24px}
.page-head{display:flex;flex-direction:column;gap:4px;padding:8px 0}
.rows{display:flex;flex-direction:column}
.opt-row{display:grid;grid-template-columns:minmax(220px,2.2fr) minmax(110px,1fr) minmax(150px,1.2fr) minmax(90px,.8fr) auto;
  gap:16px;align-items:start;padding:14px 0;border-top:1px solid var(--hairline)}
.opt-row:first-child{border-top:0}
.cell{min-width:0;overflow-wrap:anywhere}
.cell-cap{display:block;margin-bottom:4px;font-size:11px;font-weight:600;color:var(--muted)}
.opt-label{display:block;font-weight:600}
.opt-desc{margin-top:4px;font-size:13px;color:var(--muted)}
.opt-meta{margin-top:4px;font-size:12px;color:var(--muted)}
.opt-wide{grid-column:span 3}
.opt-change{grid-column:span 2}
.opt-full{grid-column:span 4}
.opt-action{display:flex;justify-content:flex-end;align-items:center;padding-top:18px}
.pending{display:block;margin-top:4px;font-size:12px;color:var(--warning)}
.card-foot{display:flex;justify-content:flex-end;padding-top:12px;border-top:1px solid var(--hairline)}
.group.readonly{background:repeating-linear-gradient(135deg,rgba(255,255,255,.012) 0 10px,transparent 10px 20px),var(--surface);border-style:dashed}
.group.readonly .card-head .badge{color:var(--warning);border-color:rgba(245,184,74,.4)}
.path{font-size:12px;color:var(--muted)}
.fence{margin:8px 0 0;padding:12px;max-height:260px;overflow:auto;border-radius:var(--radius-small);background:var(--page);
  border:1px solid var(--hairline);font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}
.model-card{padding:0 0 14px;margin-bottom:4px;border-bottom:1px solid var(--hairline)}
.model-card .card-head{padding-top:4px}
.quick-fill{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:8px}
.quick-fill .cell-cap{width:100%;margin:0}
.model-note{margin-top:8px;font-size:13px;color:var(--warning);overflow-wrap:anywhere}
.model-card .row-actions{display:flex;justify-content:flex-end;padding-top:8px}
.find-servers{padding-top:10px}
.servers-found{display:flex;flex-direction:column;gap:6px;margin-top:8px}
.server-row{display:flex;justify-content:space-between;gap:12px;text-align:left;overflow-wrap:anywhere}
.switch{display:inline-flex;align-items:center;gap:8px;padding:4px 0;border:0;background:none;color:var(--text);cursor:pointer;
  font:inherit;font-size:13px;font-weight:600;white-space:nowrap}
.switch .track{position:relative;width:36px;height:20px;border-radius:999px;background:var(--hairline-strong);transition:background .15s}
.switch .track::after{content:"";position:absolute;top:2px;left:2px;width:16px;height:16px;border-radius:50%;background:var(--text);transition:transform .15s}
.switch[aria-checked=true] .track{background:var(--accent)}
.switch[aria-checked=true] .track::after{transform:translateX(16px);background:var(--on-accent)}
@media (max-width:860px){
  .opt-row{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}
  .opt-row>.cell{grid-column:auto}
  .opt-row>.opt-name,.opt-row>.opt-wide,.opt-row>.opt-change,.opt-row>.opt-full{grid-column:1/-1}
  .opt-action{justify-content:flex-start;padding-top:0}
}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
</style>"""

CURRENT_TAB = ' aria-current="page"'

TRIDENT_MARK = (
    '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M12 2.5v19M9.5 21.5h5M12 2.5 10.4 5M12 2.5 13.6 5'
    'M5 3.5V9a7 7 0 0 0 14 0V3.5M5 3.5 3.8 5.6M5 3.5l1.2 2.1M19 3.5l-1.2 2.1M19 3.5l1.2 2.1"/></svg>'
)

COMMON_SCRIPT = r"""<script>
'use strict';
const SVG_NS = 'http://www.w3.org/2000/svg';
const NOT_MEASURED = 'Not measured yet';
const MB = 1000000;
const GB = 1000000000;
const SMALL_WORDS = new Set(['a', 'an', 'and', 'at', 'by', 'for', 'from', 'in', 'of', 'on', 'or', 'per', 'the', 'to', 'with']);
const STATE_NAMES = {waking: 'Waking', sleeping: 'Sleeping', paused: 'Paused', unreachable: 'Unreachable', starting: 'Starting', stopped: 'Stopped'};

function byId(id) {
  return document.getElementById(id);
}

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function svgEl(tag, attributes) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes || {})) node.setAttribute(name, String(value));
  return node;
}

function isNumber(value) {
  return typeof value === 'number' && Number.isFinite(value);
}

function present(value) {
  return value !== null && value !== undefined && value !== '';
}

function shown(value) {
  return present(value) ? String(value) : NOT_MEASURED;
}

function titleWord(word, first) {
  const lower = word.toLowerCase();
  if (!first && SMALL_WORDS.has(lower)) return lower;
  return lower.charAt(0).toUpperCase() + lower.slice(1);
}

function plainWords(name) {
  if (!present(name)) return NOT_MEASURED;
  const words = String(name).replace(/[_\-]+/g, ' ').trim().split(/\s+/);
  return words.map((word, index) => titleWord(word, index === 0)).join(' ');
}

function plainArrows(text) {
  return String(text || '').trim().replace(/\s*->\s*/g, ' to ');
}

function sentence(text) {
  const value = plainArrows(text);
  return value.charAt(0).toUpperCase() + value.slice(1);
}

function plural(count, one, many) {
  return count + ' ' + (count === 1 ? one : many);
}

function formatNumber(value, digits) {
  if (!isNumber(value)) return NOT_MEASURED;
  return value.toLocaleString('en-US', {maximumFractionDigits: digits === undefined ? 1 : digits});
}

function formatBytes(bytes) {
  if (!isNumber(bytes)) return NOT_MEASURED;
  if (bytes >= GB) return formatNumber(bytes / GB, 2) + ' GB';
  if (bytes >= MB) return formatNumber(bytes / MB, bytes >= 10 * MB ? 0 : 1) + ' MB';
  if (bytes >= 1000) return formatNumber(bytes / 1000, 0) + ' KB';
  return formatNumber(bytes, 0) + ' bytes';
}

function formatMegabytes(megabytes) {
  return isNumber(megabytes) ? formatNumber(megabytes, megabytes >= 100 ? 0 : 1) + ' MB' : NOT_MEASURED;
}

function formatDuration(seconds) {
  if (!isNumber(seconds)) return NOT_MEASURED;
  const total = Math.max(0, Math.round(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (days) return days + ' d ' + hours + ' h';
  if (hours) return hours + ' h ' + minutes + ' min';
  if (minutes) return minutes + ' min ' + rest + ' s';
  return rest + ' s';
}

function formatPercent(ratio) {
  if (!isNumber(ratio)) return NOT_MEASURED;
  const percent = ratio * 100;
  return formatNumber(percent, percent > 0 && percent < 1 ? 2 : 0) + '%';
}

function clockTime(stamp) {
  const text = String(stamp || '');
  return text.length >= 16 ? text.slice(11, 16) : text;
}

function token() {
  return document.querySelector('meta[name=post-token]').content;
}

async function requestJson(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    return {error: 'The dashboard did not answer. Check that the organism is running, then try again.'};
  }
  let answer = {};
  try {
    answer = await response.json();
  } catch (error) {
    answer = {};
  }
  if (!answer || typeof answer !== 'object') answer = {};
  if (!response.ok && !answer.error) answer.error = 'The request failed with status ' + response.status + '.';
  if (!response.ok) answer.status = response.status;
  return answer;
}

function postJson(path, body) {
  return requestJson(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Organism-Token': token()},
    body: JSON.stringify(body || {}),
  });
}

function getJson(path) {
  return requestJson(path, {cache: 'no-store'});
}

function emptyState(text) {
  return el('div', text, 'empty');
}

function fill(id, ...children) {
  byId(id).replaceChildren(...children);
}

function chip(text, tone) {
  return el('span', text, 'chip ' + (tone || ''));
}

function wakeName(number) {
  return isNumber(number) ? 'Wake ' + number : NOT_MEASURED;
}

function toast(text, tone) {
  const box = byId('toast');
  box.textContent = text;
  box.dataset.tone = tone || 'info';
  box.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { box.hidden = true; }, 4500);
}

function answerNote(answer) {
  if (answer.paused === true) return 'Paused. The organism rests after the current step.';
  if (answer.paused === false) return 'Resumed.';
  return sentence(answer.note || answer.saved || answer.queued || answer.shutdown || answer.rated || 'Done');
}

async function control(path, body) {
  const answer = await postJson(path, body);
  toast(answer.error || answerNote(answer), answer.error ? 'bad' : 'good');
  refresh();
}

function pauseOrganism() {
  control('/api/pause');
}

function resumeOrganism() {
  control('/api/resume');
}

function shutDownOrganism() {
  if (confirm('Shut the organism down? It exits after the current step.')) control('/api/shutdown', {confirm: true});
}

function liveState(status) {
  if (!status) return 'unreachable';
  if (status.paused) return 'paused';
  return String((status.live || {}).state || 'starting');
}

function setMeta(id, label, value) {
  const node = byId(id);
  node.hidden = !present(value);
  if (!present(value)) return;
  node.replaceChildren(label ? label + ' ' : '', el('b', value));
}

function renderTopbar(status) {
  const state = liveState(status);
  const live = (status && status.live) || {};
  byId('state').dataset.state = state;
  byId('state-text').textContent = STATE_NAMES[state] || sentence(state);
  setMeta('top-wake', 'Wake', live.wake ? String(live.wake) : '');
  setMeta('top-urge', 'Urge', live.urge ? plainWords(live.urge) : '');
  setMeta('top-tool', 'Tool', live.tool || '');
  setMeta('top-wake-time', 'This Wake', status && isNumber(status.wake_s) ? formatDuration(status.wake_s) : '');
  setMeta('top-uptime', 'Running Since Start', status && isNumber(status.uptime_s) ? formatDuration(status.uptime_s) : '');
  byId('pause-btn').disabled = !status || Boolean(status.paused);
  byId('resume-btn').disabled = !status || !status.paused;
}

const WAITING_LINE = 'Waiting for the organism to start';
const OWNER_LINE = 'This dashboard opens from the Trident Organism icon on the Desktop.';
let boardStart = document.querySelector('meta[name=board-start]').content || null;
let pollTimer = null;

function startPolling(poll, every) {
  poll();
  pollTimer = setInterval(poll, every);
}

function pageNotice(text) {
  const box = byId('page-notice');
  box.textContent = text;
  box.hidden = !text;
  document.body.classList.toggle('page-waiting', Boolean(text));
}

function stopPage(text) {
  clearInterval(pollTimer);
  pageNotice(text);
}

async function fetchStatus() {
  let response;
  try {
    response = await fetch('/api/status', {cache: 'no-store', headers: {'@@PAGE_POLL_HEADER@@': '1'}});
  } catch (error) {
    pageNotice(WAITING_LINE);
    throw error;
  }
  if (response.status === 403) {
    stopPage(OWNER_LINE);
    throw new Error('the owner key is missing');
  }
  if (!response.ok) {
    pageNotice(WAITING_LINE);
    throw new Error('status ' + response.status);
  }
  const status = await response.json();
  if (boardStart && status.board_start && status.board_start !== boardStart) {
    clearInterval(pollTimer);
    location.reload();
    throw new Error('the organism restarted');
  }
  boardStart = status.board_start || boardStart;
  pageNotice('');
  return status;
}
</script>""".replace("@@PAGE_POLL_HEADER@@", PAGE_POLL_HEADER)

JOURNAL_ENTRY_SCRIPT = r"""<script>
'use strict';
/* One journal entry, drawn alike on Home and on the Journal view. options.full shows the whole did with Expect and Next. */
const VERDICT_TONES = {KEPT: 'kept', REVERTED: 'reverted', IDLE: 'idle', FAILED: 'failed', VOIDED: 'voided'};
const expandedEntries = new Set();

function journalWakeName(number) {
  return isNumber(number) && number > 0 ? 'Wake ' + number : 'Wake Without A Number';  /* a wake that died before its number is 0 */
}

function verdictChip(verdict) {
  const name = String(verdict || '').toUpperCase();
  return chip(present(verdict) ? plainWords(name) : NOT_MEASURED, VERDICT_TONES[name] || 'idle');
}

function journalEntry(entry, options) {
  const full = Boolean(options && options.full);
  const tone = VERDICT_TONES[String(entry.verdict || '').toUpperCase()] || 'idle';
  const item = el('li', null, 'entry ' + tone);
  const head = el('div', null, 'entry-head');
  head.append(verdictChip(entry.verdict), el('span', journalWakeName(entry.wake), 'wake'));
  if (entry.urge) head.append(chip(plainWords(entry.urge), 'info'));
  if (entry.label) head.append(chip(plainWords(entry.label), tone === 'kept' ? 'good' : ''));
  head.append(el('span', clockTime(entry.time), 'caption'));
  item.append(el('span', null, 'entry-dot'), head, entryMeta(entry), ...didBlock(entry, full));
  if (full && present(entry.expect)) item.append(labelledLine('Expect', sentence(entry.expect)));
  if (full && present(entry.next)) item.append(labelledLine('Next', sentence(entry.next)));
  item.append(labelledLine('Reason', present(entry.reason) ? sentence(entry.reason) : 'None recorded'));
  if (present(entry.ended)) item.append(labelledLine('Ended Without Finish', sentence(entry.ended)));
  return item;
}

function labelledLine(label, text) {
  const line = el('p', null, 'reason');
  line.append(el('b', label + ': '), document.createTextNode(text));
  return line;
}

function entryMeta(entry) {
  const meta = el('div', null, 'entry-meta');
  const seconds = isNumber(entry.wall_s) ? entry.wall_s : entry.lane_seconds;
  for (const [label, value] of [['Took', formatDuration(seconds)], ['Model Calls', shown(entry.model_calls)], ['Score After', shown(entry.score_after)]]) {
    const part = el('span', label + ' ');
    part.append(el('b', value));
    meta.append(part);
  }
  return meta;
}

function didBlock(entry, full) {
  const text = present(entry.did) ? String(entry.did) : 'Nothing recorded.';
  if (full) return [el('p', text, 'did')];
  const key = String(entry.wake);
  const did = el('p', text, 'did' + (expandedEntries.has(key) ? '' : ' clamped'));
  if (text.length < 260) return [did];
  const toggle = el('button', expandedEntries.has(key) ? 'Show Less' : 'Show More', 'linkish');
  toggle.type = 'button';
  toggle.addEventListener('click', () => toggleEntry(key, did, toggle));
  return [did, toggle];
}

function toggleEntry(key, did, toggle) {
  const open = !expandedEntries.has(key);
  if (open) expandedEntries.add(key);
  else expandedEntries.delete(key);
  did.classList.toggle('clamped', !open);
  toggle.textContent = open ? 'Show Less' : 'Show More';
}
</script>"""

HOME_SCRIPT = r"""<script>
'use strict';
const panelSignatures = new Map();
/* outbox file name to {key: the signature of its status entry, text: its whole text, null until it came}: an opened file
   stays open over redraws and is fetched again only when its own entry changed */
const openFiles = new Map();
const DRIVE_TONES = {hunger: '#f5b84a', curiosity: '#5b9dff', mastery: '#3ecf8e', boredom: '#b48cff', purpose: '#3dd6c6'};
const DRIVE_WANTS = {
  hunger: 'Wants knowledge taken in.',
  curiosity: 'Wants open questions answered.',
  mastery: 'Wants a skill finished.',
  boredom: 'Wants a different kind of wake.',
  purpose: 'Wants something made that was used.',
};
const QUESTION_KINDS = ['who', 'what', 'where', 'why', 'how'];
const THUMB_PATH = 'M7 11v9H4.5A1.5 1.5 0 0 1 3 18.5v-6A1.5 1.5 0 0 1 4.5 11H7zM7 11l3.4-7a1.8 1.8 0 0 1 3.3 1.2L13.2 9h5.3a2 2 0 0 1 2 2.4l-1.3 6.6a2.5 2.5 0 0 1-2.5 2H7';
const ALERT_PATH = 'M12 3 2.5 20h19L12 3zM12 10v4.5M12 17.2v.1';
const CHART = {width: 480, height: 170, left: 10, right: 74, top: 14, bottom: 24};
let chatStickToBottom = true;
let refreshing = false;

/* ---------- small helpers ---------- */

function signature(value) {
  if (Array.isArray(value)) return '[' + value.map(signature).join(',') + ']';
  if (value && typeof value === 'object') {
    return '{' + Object.keys(value).sort().map(key => key + ':' + signature(value[key])).join(',') + '}';
  }
  return typeof value + ':' + String(value);
}

function changed(key, data) {
  const current = signature(data);
  if (panelSignatures.get(key) === current) return false;
  panelSignatures.set(key, current);
  return true;
}

function broken(panel) {
  return panel && typeof panel === 'object' && !Array.isArray(panel) && panel.error ? 'This panel could not be read: ' + panel.error : '';
}

function meter(ratio, tone, thin) {
  const bar = el('div', null, 'meter' + (thin ? ' thin' : ''));
  const level = el('span');
  level.style.width = (Math.max(0, Math.min(1, isNumber(ratio) ? ratio : 0)) * 100).toFixed(1) + '%';
  if (tone) level.style.setProperty('--tone', tone);
  bar.append(level);
  return bar;
}

function signedNumber(value) {
  if (!isNumber(value)) return el('span', NOT_MEASURED, 'muted');
  const tone = value > 0 ? 'pos' : value < 0 ? 'neg' : 'zero';
  const text = (value > 0 ? '+' : '') + formatNumber(value, 2);
  return el('span', text, 'signed ' + tone);
}

function heading(text) {
  return el('h3', text);
}

function table(headers, rows) {
  const wrap = el('div', null, 'table-wrap');
  const grid = el('table');
  const head = el('tr');
  head.append(...headers.map(name => el('th', name)));
  grid.append(el('thead'), el('tbody'));
  grid.tHead.append(head);
  grid.tBodies[0].append(...rows);
  wrap.append(grid);
  return wrap;
}

function cell(content, className) {
  const node = el('td', null, className);
  node.append(content instanceof Node ? content : document.createTextNode(shown(content)));
  return node;
}

function scorePair(text) {
  const parts = String(text || '').split('/');
  const passing = Number(parts[0]);
  const total = Number(parts[1]);
  return {passing: Number.isFinite(passing) ? passing : null, total: Number.isFinite(total) ? total : null};
}

function thumbIcon(down) {
  const icon = svgEl('svg', {viewBox: '0 0 24 24', 'aria-hidden': 'true', focusable: 'false'});
  const path = svgEl('path', {d: THUMB_PATH});
  if (down) path.setAttribute('transform', 'rotate(180 12 12)');
  icon.append(path);
  return icon;
}

function ratingButtons(kind, id, ratings) {
  const current = (ratings || {})[kind + ':' + id];
  const group = el('span', null, 'rating');
  for (const [value, label, tone] of [[1, 'Rate up', 'up'], [-1, 'Rate down', 'down']]) {
    const button = el('button', null, 'icon-btn ' + tone);
    button.type = 'button';
    button.title = label;
    button.setAttribute('aria-label', label);
    button.setAttribute('aria-pressed', String(current === value));
    button.append(thumbIcon(value < 0));
    button.addEventListener('click', () => rate(kind, id, value));
    group.append(button);
  }
  return group;
}

async function rate(kind, id, value) {
  const answer = await postJson('/api/rate', {kind: kind, id: id, rating: value});
  if (answer.error) toast(answer.error, 'bad');
  refresh();
}

/* ---------- alarms ---------- */

function renderAlarms(alarms) {
  const box = byId('alarms');
  const list = Array.isArray(alarms) ? alarms : [];
  box.hidden = list.length === 0;
  box.replaceChildren(...list.map(alarmLine));
}

function alarmLine(alarm) {
  const line = el('div', null, 'alarm');
  const icon = svgEl('svg', {viewBox: '0 0 24 24', 'aria-hidden': 'true', fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round'});
  icon.append(svgEl('path', {d: ALERT_PATH}));
  const text = el('div');
  text.append(el('b', 'Alarm: ' + plainWords(alarm.name)), document.createTextNode('. ' + sentence(shown(alarm.measured))));
  text.append(el('div', 'Open since ' + shown(alarm.since), 'caption'));
  line.append(icon, text);
  return line;
}

/* ---------- the model server ---------- */

function renderMind(mind) {
  const box = byId('mind-notice');
  const failing = Boolean(mind) && isNumber(mind.failing_since);
  box.hidden = !failing;
  if (!failing) {
    box.replaceChildren();
    return;
  }
  const link = el('a', 'choose a server and a model under Settings', 'linkish');
  link.href = '/settings';
  const text = el('div');
  text.append(el('b', 'The model server at ' + mind.base_url + ' does not answer.'),
    document.createTextNode(' The organism keeps asking it. Start that server, or '), link, document.createTextNode('.'),
    el('div', 'Not answering since ' + new Date(mind.failing_since * 1000).toLocaleString(), 'caption'));
  const line = el('div', null, 'alarm');
  line.append(text);
  box.replaceChildren(line);
}

/* ---------- chat ---------- */

function isNearBottom(node) {
  return node.scrollHeight - node.scrollTop - node.clientHeight < 48;
}

function renderChat(data) {
  const thread = byId('chat-thread');
  const messages = Array.isArray(data.chat) ? data.chat : [];
  const stick = chatStickToBottom || isNearBottom(thread);
  if (!messages.length) {
    thread.replaceChildren(emptyState('No messages yet. Write below: the organism answers between its steps.'));
    return;
  }
  thread.replaceChildren(...messages.map(message => chatMessage(message, data.ratings)));
  if (messages[messages.length - 1].role === 'owner') thread.append(el('div', 'The organism is writing an answer', 'typing'));
  if (stick) thread.scrollTop = thread.scrollHeight;
  chatStickToBottom = false;
}

function chatMessage(message, ratings) {
  const role = message.role === 'owner' ? 'owner' : 'organism';
  const box = el('article', null, 'msg ' + role);
  const meta = el('div', null, 'msg-meta');
  const when = el('time', clockTime(message.time));
  when.title = shown(message.time);
  meta.append(el('span', role === 'owner' ? 'You' : 'Organism', 'who'), when);
  if (role === 'organism' && message.id) meta.append(ratingButtons('chat', message.id, ratings));
  box.append(el('div', message.text || '', 'bubble'), meta);
  return box;
}

async function sendChat() {
  const box = byId('chat-input');
  const button = byId('chat-send');
  const text = box.value.trim();
  if (!text || button.disabled) return;
  button.disabled = true;
  button.textContent = 'Sending';
  try {
    const answer = await postJson('/api/chat', {text: text});
    if (answer.error) {
      toast(answer.error, 'bad');
      return;
    }
    box.value = '';
    resizeComposer();
    chatStickToBottom = true;
    await refresh();
  } finally {
    button.disabled = false;
    button.textContent = 'Send';
  }
}

function onComposerKey(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    sendChat();
  }
}

function resizeComposer() {
  const box = byId('chat-input');
  box.style.height = 'auto';
  box.style.height = Math.min(box.scrollHeight + 2, 160) + 'px';
}

/* ---------- now ---------- */

function fact(label, value, caption) {
  const item = el('div', null, 'fact');
  const description = el('dd');
  description.append(value instanceof Node ? value : document.createTextNode(shown(value)));
  item.append(el('dt', label), description);
  if (caption) item.append(el('span', caption, 'caption'));
  return item;
}

function strongestDrive(drives) {
  const list = drives && Array.isArray(drives.drives) ? drives.drives.filter(drive => isNumber(drive.level)) : [];
  return list.reduce((best, drive) => (!best || drive.level > best.level ? drive : best), null);
}

function renderNow(data) {
  const live = data.live || {};
  const strongest = strongestDrive(data.drives);
  const why = strongest ? 'Strongest drive: ' + plainWords(strongest.name) + ' at ' + formatPercent(strongest.level) : 'Drives are not measured yet';
  const lanes = Array.isArray(data.lanes) ? data.lanes.length : 0;
  const list = el('dl', null, 'facts');
  list.append(
    fact('Current Wake', live.wake ? wakeName(live.wake) : 'No wake yet', data.paused ? 'Paused by the owner' : sentence(shown(live.state))),
    fact('Urge', live.urge ? plainWords(live.urge) : 'None yet', why),
    fact('Tool', live.tool ? el('span', live.tool, 'mono') : 'Between tools'),
    fact('Lanes in Use', lanes + ' of ' + shown(data.cap)),
    lastVerdictFact(data.last),
  );
  fill('now-body', list);
}

function lastVerdictFact(entry) {
  if (!entry) return fact('Last Verdict', 'No wake judged yet');
  const value = el('span');
  value.append(verdictChip(entry.verdict), document.createTextNode(journalWakeName(entry.wake)));
  return fact('Last Verdict', value, present(entry.reason) ? sentence(entry.reason) : 'No reason recorded');
}

/* ---------- stat tiles ---------- */

function setTile(name, big, unit, caption) {
  const value = byId('stat-' + name);
  value.replaceChildren(document.createTextNode(big));
  if (unit) value.append(el('small', unit));
  byId('stat-' + name + '-caption').textContent = caption;
}

function renderStats(data) {
  const vitals = data.vitals || null;
  scoreTile(vitals, data.score);
  worldTile(vitals, data.world);
  wakesTile(vitals, data.score);
  speedTile(data.speed);
  rsiTile(data.rsi);
  lanesTile(data.lanes, data.cap, data.speed);
  sizeTile(vitals);
}

function rsiTile(rsi) {
  if (!rsi || broken(rsi)) {
    setTile('rsi', 'None', '', broken(rsi) || 'Counted after the first wake');
    return;
  }
  const rate = isNumber(rsi.latest_rate) ? rsi.latest_rate : rsi.current_rate;
  setTile('rsi', isNumber(rate) ? formatNumber(rate, 2) : 'None', 'per 100k tok', rsi.caption || '');
}

function scoreTile(vitals, series) {
  const spark = byId('stat-score-spark');
  spark.replaceChildren();
  if (!vitals || !isNumber(vitals.score_total)) {
    setTile('score', '0', 'of 0', 'No checks measured yet');
    return;
  }
  setTile('score', String(vitals.score_passing), 'of ' + vitals.score_total, 'Checks passing');
  const ratios = (series || []).map(row => scorePair(row.score)).map(pair => (pair.total ? pair.passing / pair.total : 0));
  drawSparkline(spark, ratios);
}

function worldTile(vitals, world) {
  const level = vitals && isNumber(vitals.world_level) ? vitals.world_level : world && world.level_total;
  const families = world && world.families ? Object.keys(world.families).length : 0;
  const exams = world && isNumber(world.exams) ? world.exams : 0;
  if (!isNumber(level)) {
    setTile('world', 'Off', '', 'The World is not active yet');
    return;
  }
  setTile('world', String(level), '', plural(families, 'family', 'families') + ', ' + plural(exams, 'exam', 'exams') + ' taken');
}

function wakesTile(vitals, series) {
  const rows = Array.isArray(series) ? series : [];
  const kept = rows.filter(row => row.verdict === 'KEPT').length;
  const reverted = rows.filter(row => row.verdict === 'REVERTED').length;
  const total = vitals && vitals.history && isNumber(vitals.history.wakes) ? vitals.history.wakes : rows.length;
  const span = rows.length < total ? ' in the last ' + rows.length : '';
  setTile('wakes', String(total), '', total ? kept + ' Kept, ' + reverted + ' Reverted' + span : 'No wake finished yet');
}

function speedTile(speed) {
  if (!speed || broken(speed) || !isNumber(speed.tokens_per_second)) {
    setTile('speed', 'None', '', 'Speed is measured after the first wake');
    return;
  }
  const perWake = formatDuration(speed.seconds_per_wake) + ' per wake';
  const over = 'Measured over ' + plural(speed.wakes_measured || 0, 'wake', 'wakes') + ', ' + plural(speed.calls_measured || 0, 'call', 'calls');
  setTile('speed', formatNumber(speed.tokens_per_second, 1), 'tok/s', perWake + '. ' + over);
}

function lanesTile(lanes, cap, speed) {
  const used = Array.isArray(lanes) ? lanes.length : 0;
  const peak = speed && isNumber(speed.lane_use_percent) ? 'Peak use ' + formatPercent(speed.lane_use_percent / 100) + ' of allowed' : 'In use now';
  setTile('lanes', String(used), 'of ' + shown(cap), peak);
}

function sizeTile(vitals) {
  const sizes = (vitals && vitals.size_bytes) || {};
  const ram = (vitals && vitals.ram) || {};
  if (!isNumber(sizes.body)) {
    setTile('size', 'None', '', 'Size is measured after the first wake');
    return;
  }
  setTile('size', formatBytes(sizes.body), '', 'Body size. Core RAM ' + formatMegabytes(ram.core_mb));
}

function drawSparkline(svg, values) {
  if (!values.length) return;
  const points = values.map((value, index) => {
    const x = values.length > 1 ? (index / (values.length - 1)) * 116 + 2 : 60;
    return [x, 28 - value * 24];
  });
  const coords = points.map(point => point[0].toFixed(1) + ',' + point[1].toFixed(1)).join(' ');
  svg.append(svgEl('polygon', {points: '2,30 ' + coords + ' ' + points[points.length - 1][0].toFixed(1) + ',30', fill: 'rgba(61,214,198,.12)'}));
  svg.append(svgEl('polyline', {points: coords, fill: 'none', stroke: '#3dd6c6', 'stroke-width': 1.6, 'stroke-linejoin': 'round', 'vector-effect': 'non-scaling-stroke'}));
  const last = points[points.length - 1];
  svg.append(svgEl('circle', {cx: last[0], cy: last[1], r: 2.2, fill: '#3dd6c6'}));
}

/* ---------- vitals ---------- */

function renderVitals(vitals) {
  if (!vitals) {
    fill('vitals-body', emptyState('Vitals are read at the end of every wake. The first reading comes when wake 1 ends.'));
    return;
  }
  fill('vitals-body', healthLine(vitals), heading('Size'), ...sizeRows(vitals), heading('RAM'), ...ramRows(vitals.ram || {}),
    heading('Last Wake'), energyLine(vitals.history || {}), seedsLine(vitals));
}

function healthLine(vitals) {
  const line = el('div', null, 'row-actions');
  const failing = Array.isArray(vitals.failing_checks) ? vitals.failing_checks : [];
  line.append(chip(vitals.health_ok ? 'Healthy' : 'Health Failing', vitals.health_ok ? 'good' : 'bad'));
  const detail = failing.length ? plural(failing.length, 'check failing', 'checks failing') + ': ' + failing.join(', ') : 'No check failing';
  line.append(el('span', detail, 'sentence'));
  return line;
}

function measureRow(label, value, ratio, tone) {
  const row = el('div', null, 'measure-row');
  const line = el('div', null, 'line');
  line.append(el('span', label), el('span', value));
  row.append(line, meter(ratio, tone, true));
  return row;
}

function sizeRows(vitals) {
  const sizes = vitals.size_bytes || {};
  const percents = vitals.size_percent || {};
  const names = Object.keys(sizes);
  if (!names.length) return [emptyState('Sizes are not measured yet')];
  return names.map(name => {
    const percent = percents[name];
    const share = isNumber(percent) ? formatNumber(percent, 2) + '% of budget' : 'budget share not measured yet';
    return measureRow(plainWords(name), formatBytes(sizes[name]) + ' (' + share + ')', isNumber(percent) ? percent / 100 : 0, '#5b9dff');
  });
}

function ramRows(ram) {
  return [
    ramRow('Core', ram.core_mb, ram.core_limit_mb),
    ramRow('Sandboxed Code, Peak', ram.job_peak_mb, ram.job_limit_mb),
  ];
}

function ramRow(label, used, limit) {
  const value = formatMegabytes(used) + ' of ' + formatMegabytes(limit);
  const ratio = isNumber(used) && isNumber(limit) && limit > 0 ? used / limit : 0;
  return measureRow(label, value, ratio, ratio > 0.8 ? '#ff6b6b' : '#3dd6c6');
}

function energyLine(history) {
  const energy = history.last_energy || {};
  const parts = [];
  if (isNumber(energy.model_calls)) parts.push(plural(energy.model_calls, 'call', 'calls'));
  if (isNumber(energy.lane_seconds)) parts.push(formatDuration(energy.lane_seconds) + ' of lane time');
  if (isNumber(energy.tokens_out) && energy.tokens_out > 0) parts.push(formatNumber(energy.tokens_out, 0) + ' tokens written');
  const text = parts.length ? parts.join(', ') : NOT_MEASURED;
  const stagnation = isNumber(history.stagnation) ? '. Wakes without gain: ' + history.stagnation : '';
  return el('p', text + stagnation, 'sentence');
}

function seedsLine(vitals) {
  const seeds = Array.isArray(vitals.unread_seeds) ? vitals.unread_seeds.length : 0;
  return el('p', seeds ? plural(seeds, 'seed', 'seeds') + ' not read yet' : 'Every seed has been read', 'sentence');
}

/* ---------- driver ---------- */

function renderDriver(data) {
  const driver = data.driver;
  if (!driver || broken(driver)) {
    fill('driver-body', emptyState(broken(driver) || 'The Driver is not active yet.'));
    return;
  }
  fill('driver-body', el('p', driverNextRun(driver, data.wake), 'lead'), roadStepper(driver), directionBlock(driver), interventionList(driver.interventions));
}

function driverNextRun(driver, wake) {
  const every = isNumber(driver.driver_every) ? ' It runs every ' + plural(driver.driver_every, 'wake', 'wakes') + ', and at once when an alarm opens.' : '';
  const next = driver.next_run_wake;
  if (!isNumber(next)) return (driver.runs ? plural(driver.runs, 'run', 'runs') + ' so far.' : 'The Driver has not run yet.') + every;
  const due = isNumber(wake) && wake >= next ? 'due after the current wake' : 'after wake ' + next;
  if (!driver.runs) return 'First run comes ' + due + '.' + every;
  return plural(driver.runs, 'run', 'runs') + ', the last after wake ' + shown(driver.last_run_wake) + '. Next run comes ' + due + '.' + every;
}

function roadStepper(driver) {
  const box = el('div', null, 'stack');
  box.append(heading('Road'));
  const road = Array.isArray(driver.road) ? driver.road : [];
  if (!road.length) {
    box.append(emptyState('No road yet. The Driver lays out milestones on its first run.'));
    return box;
  }
  box.append(el('p', sentence(shown(driver.position)), 'sentence'));
  const list = el('ol', null, 'road');
  list.append(...road.map(milestoneStep));
  box.append(list);
  return box;
}

function milestoneStep(milestone) {
  const state = String(milestone.state || 'open').toLowerCase();
  const step = el('li', null, 'step ' + state);
  const title = el('div', null, 'step-title');
  title.append(el('span', sentence(shown(milestone.target))), chip(plainWords(state), state === 'met' ? 'good' : state === 'missed' ? 'bad' : 'live'));
  const budget = isNumber(milestone.budget_wakes) ? plural(milestone.budget_wakes, 'wake', 'wakes') + ' of budget' : 'budget not set';
  const start = isNumber(milestone.started_wake) ? ' from wake ' + milestone.started_wake : '';
  step.append(el('span', null, 'step-dot'), title, el('div', 'Measured by: ' + shown(milestone.measure) + '. ' + sentence(budget) + start + '.', 'step-meta'));
  return step;
}

function directionBlock(driver) {
  const box = el('div', null, 'stack');
  const head = el('div', null, 'card-head');
  let state = chip('None Yet', 'idle');
  if (driver.directive && driver.directive_live) state = chip('Live Until Wake ' + shown(driver.until_wake), 'live');
  else if (driver.directive) state = chip('Expired', 'idle');
  head.append(heading('Direction'), state);
  box.append(head);
  box.append(driver.directive ? el('blockquote', driver.directive, 'quote') : emptyState('No direction given yet.'));
  return box;
}

function interventionList(interventions) {
  const box = el('div', null, 'stack');
  box.append(heading('Interventions'));
  const list = Array.isArray(interventions) ? interventions : [];
  if (!list.length) {
    box.append(emptyState('None yet. Each one is listed here with what it bought.'));
    return box;
  }
  const items = el('ul', null, 'plain-list');
  items.append(...list.map(text => el('li', sentence(String(text).replace(/^-\s*/, '')))));
  box.append(items);
  return box;
}

/* ---------- drives ---------- */

function renderDrives(panel) {
  if (!panel || broken(panel)) {
    fill('drives-body', emptyState(broken(panel) || 'Drives start with the first wake.'));
    return;
  }
  const drives = Array.isArray(panel.drives) ? panel.drives : [];
  const parts = drives.length ? drives.map(driveRow) : [emptyState('No drive measured yet.')];
  fill('drives-body', ...parts, heading('Question Ledger'), questionCounters(panel.questions || {}), ...errorTrendLines(panel.questions || {}));
}

function driveRow(drive) {
  const name = String(drive.name || '');
  const row = el('div', null, 'drive');
  const head = el('div', null, 'drive-head');
  head.append(el('span', plainWords(name), 'drive-name'), el('span', formatPercent(drive.level), 'drive-level'));
  row.append(head, meter(drive.level, DRIVE_TONES[name] || '#3dd6c6'));
  if (DRIVE_WANTS[name]) row.append(el('div', DRIVE_WANTS[name], 'drive-want'));
  row.append(el('div', fedLine(drive), 'drive-fed'));
  return row;
}

function fedLine(drive) {
  if (!isNumber(drive.last_fed_wake)) return 'Not fed yet';
  const by = plainArrows(drive.last_fed_by);
  return 'Fed in wake ' + drive.last_fed_wake + (by ? ': ' + by : '');
}

function questionCounters(questions) {
  const open = questions.open || {};
  const box = el('div', null, 'counters');
  for (const kind of QUESTION_KINDS) box.append(counter(open[kind], plainWords(kind), ''));
  box.append(counter(questions.closed, 'Closed', 'closed'));
  return box;
}

function counter(value, label, extra) {
  const box = el('div', null, 'counter ' + extra);
  box.append(el('b', isNumber(value) ? String(value) : '0'), el('span', label));
  return box;
}

function errorTrendLines(questions) {
  const trend = questions.error_trend || {};
  return Object.entries(trend).map(([subject, figures]) => el('p', errorTrendSentence(subject, figures || {}), 'sentence'));
}

function errorTrendSentence(subject, figures) {
  const made = isNumber(figures.predictions) ? plural(figures.predictions, 'prediction', 'predictions') + ' made' : 'no prediction made yet';
  const error = isNumber(figures.recent_error) ? 'recent error ' + formatPercent(figures.recent_error) : 'recent error not measured yet';
  let direction = 'trend not measured yet';
  if (isNumber(figures.progress)) direction = figures.progress > 0 ? 'getting better' : figures.progress < 0 ? 'getting worse' : 'holding steady';
  return 'Predictions about ' + plainWords(subject).toLowerCase() + ': ' + made + ', ' + error + ', ' + direction + '.';
}

/* ---------- loops ---------- */

function renderLoops(loops) {
  if (!Array.isArray(loops)) {
    fill('loops-body', emptyState(broken(loops) || 'Loops start with the loop book, after the first wake.'));
    return;
  }
  if (!loops.length) {
    fill('loops-body', emptyState('No loop yet.'));
    return;
  }
  fill('loops-body', table(['Loop', 'State', 'Share', 'Yield', 'Feeds', 'Made By', 'Runs'], loops.map(loopRow)));
}

function loopRow(loop) {
  const row = el('tr');
  const ran = isNumber(loop.runs) && loop.runs > 0;
  row.append(
    cell(el('b', plainWords(loop.name))),
    cell(chip(plainWords(loop.state), loop.state === 'live' ? 'live' : 'idle')),
    cell(shareBar(loop.share)),
    cell(ran ? signedNumber(loop.recent_yield) : el('span', 'Not run yet', 'muted')),
    cell(feedTags(loop.feeds)),
    cell(plainWords(loop.made_by)),
    cell(isNumber(loop.runs) ? String(loop.runs) : NOT_MEASURED, 'num'),
  );
  return row;
}

function shareBar(share) {
  if (!isNumber(share) || share <= 0) return el('span', 'Not run yet', 'muted');
  const box = el('div', null, 'share');
  box.append(meter(share, '#5b9dff', true), el('span', formatPercent(share)));
  return box;
}

function feedTags(feeds) {
  const names = String(feeds || '').split(',').map(name => name.trim()).filter(Boolean);
  if (!names.length) return el('span', 'Nothing yet', 'muted');
  const box = el('div', null, 'tags');
  box.append(...names.map(name => chip(plainWords(name), 'info')));
  return box;
}

/* ---------- journal ---------- */

function renderJournal(journal) {
  const entries = Array.isArray(journal) ? journal : [];
  if (!entries.length) {
    fill('journal-body', emptyState('No wake finished yet. Each wake appears here with its verdict and reason.'));
    return;
  }
  const list = el('ol', null, 'timeline');
  list.append(...entries.map(entry => journalEntry(entry, {})));
  fill('journal-body', list);
}

/* ---------- charts ---------- */

function renderCharts(data) {
  const scores = (Array.isArray(data.score) ? data.score : []).map(row => ({wake: row.wake, pair: scorePair(row.score)}));
  const sizes = Array.isArray(data.size) ? data.size : [];
  drawChart('score-chart', 'score-legend', [
    {label: 'Checks in Total', color: '#5b9dff', dashed: true, values: scores.map(row => row.pair.total || 0), format: value => 'of ' + formatNumber(value, 0)},
    {label: 'Checks Passing', color: '#3ecf8e', area: true, values: scores.map(row => row.pair.passing || 0), format: value => formatNumber(value, 0) + ' passing'},
  ], scores.length ? [wakeName(scores[0].wake), wakeName(scores[scores.length - 1].wake)] : [], true);
  drawChart('size-chart', 'size-legend', [
    {label: 'Body Size', color: '#5b9dff', area: true, values: sizes.map(row => (row.size && row.size.body) || 0), format: formatBytes},
    {label: 'Core RAM', color: '#f5b84a', values: sizes.map(row => (row.ram && row.ram.core_mb) || 0), format: formatMegabytes},
  ], sizes.length ? [clockTime(sizes[0].time), clockTime(sizes[sizes.length - 1].time)] : [], false);
}

function drawChart(chartId, legendId, lines, ends, shared) {
  const svg = byId(chartId);
  svg.replaceChildren();
  const count = Math.max(0, ...lines.map(line => line.values.length));
  byId(legendId).replaceChildren(...lines.map(legendItem), el('span', shared ? 'Both lines on one scale' : 'Each line on its own scale'));
  drawFrame(svg, ends);
  if (!count) {
    svg.append(chartText(CHART.width / 2, CHART.height / 2, 'Not measured yet: the first point comes when wake 1 ends', '#8a96ab', 'middle'));
    return;
  }
  const sharedMax = Math.max(1, ...lines.flatMap(line => line.values));
  const labels = [];
  for (const line of lines) drawLine(svg, line, shared ? sharedMax : Math.max(1e-9, ...line.values), labels);
}

function drawFrame(svg, ends) {
  const base = CHART.height - CHART.bottom;
  const right = CHART.width - CHART.right;
  for (const y of [CHART.top, (CHART.top + base) / 2]) {
    svg.append(svgEl('line', {x1: CHART.left, x2: right, y1: y, y2: y, stroke: '#232d40', 'stroke-dasharray': '3 4'}));
  }
  svg.append(svgEl('line', {x1: CHART.left, x2: right, y1: base, y2: base, stroke: '#33405a'}));
  if (ends.length) {
    svg.append(chartText(CHART.left, CHART.height - 6, ends[0], '#8a96ab', 'start'));
    svg.append(chartText(right, CHART.height - 6, ends[1], '#8a96ab', 'end'));
  }
}

function chartText(x, y, text, color, anchor) {
  const node = svgEl('text', {x: x, y: y, fill: color, 'text-anchor': anchor || 'start'});
  node.textContent = text;
  return node;
}

function chartPoints(values, max) {
  const span = CHART.width - CHART.left - CHART.right;
  const usable = CHART.height - CHART.top - CHART.bottom;
  const step = values.length > 1 ? span / (values.length - 1) : 0;
  const start = values.length > 1 ? CHART.left : CHART.left + span / 2;
  return values.map((value, index) => [start + index * step, CHART.top + usable * (1 - Math.min(1, value / max))]);
}

function drawLine(svg, line, max, labels) {
  if (!line.values.length) return;
  const points = chartPoints(line.values, max);
  const coords = points.map(point => point[0].toFixed(1) + ',' + point[1].toFixed(1)).join(' ');
  const base = CHART.height - CHART.bottom;
  const first = points[0];
  const last = points[points.length - 1];
  if (line.area && points.length > 1) {
    svg.append(svgEl('polygon', {points: first[0].toFixed(1) + ',' + base + ' ' + coords + ' ' + last[0].toFixed(1) + ',' + base, fill: line.color, 'fill-opacity': 0.12}));
  }
  const stroke = {points: coords, fill: 'none', stroke: line.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'};
  if (line.dashed) stroke['stroke-dasharray'] = '5 4';
  if (points.length > 1) svg.append(svgEl('polyline', stroke));
  svg.append(svgEl('circle', {cx: last[0], cy: last[1], r: 3.5, fill: line.color}));
  let labelY = last[1] + 4;
  while (labels.some(used => Math.abs(used - labelY) < 14)) labelY += 14;
  labels.push(labelY);
  svg.append(chartText(last[0] + 8, Math.min(labelY, CHART.height - CHART.bottom), line.format(line.values[line.values.length - 1]), line.color, 'start'));
}

function legendItem(line) {
  const item = el('span');
  const swatch = el('i', null, 'swatch');
  swatch.style.setProperty('--tone', line.color);
  item.append(swatch, document.createTextNode(line.label));
  return item;
}

/* ---------- world ---------- */

function renderWorld(world) {
  if (!world || broken(world)) {
    fill('world-body', emptyState(broken(world) || 'The World is not set up yet.'));
    return;
  }
  if (!world.enabled) {
    fill('world-body', emptyState('The World is switched off in Settings, so no exam is set.'));
    return;
  }
  const families = Object.entries(world.families || {});
  const tiles = el('div', null, 'tiles');
  tiles.append(...families.map(([name, family]) => familyTile(name, family || {})));
  fill('world-body', el('p', worldSummary(world, families), 'lead'), tiles, ...worldGauges(world));
}

function worldSummary(world, families) {
  const levels = families.map(([, family]) => family && family.level).filter(isNumber);
  const same = levels.length && levels.every(level => level === levels[0]) ? ' at level ' + levels[0] : '';
  const held = isNumber(world.reserved_waiting) ? ', ' + world.reserved_waiting + ' held back for first meetings' : '';
  const exams = isNumber(world.exams) && world.exams > 0 ? plural(world.exams, 'exam', 'exams') + ' taken' : 'No exam taken yet';
  const pending = world.pending ? '. An exam is open now' : '';
  return exams + ', ' + plural(families.length, 'practice family', 'practice families') + same + held + pending + '.';
}

function familyTile(name, family) {
  const tile = el('div', null, 'ftile');
  const last = isNumber(family.last_share) ? ', last exam ' + formatPercent(family.last_share) : '';
  const rate = isNumber(family.pass_rate) ? 'Pass rate ' + formatPercent(family.pass_rate) + last + (family.in_band ? ', almost there' : '') : NOT_MEASURED;
  tile.append(el('b', plainWords(name)), el('span', 'Level ' + shown(family.level), 'lvl'), el('span', rate, 'caption'));
  return tile;
}

function worldGauges(world) {
  const novelty = world.novelty || {};
  const dialects = world.dialects || {};
  const reliability = world.reliability || {};
  const left = isNumber(dialects.supply_left) ? ' ' + plural(dialects.supply_left, 'dialect item', 'dialect items') + ' left to set.' : '';
  return [
    el('p', gaugeSentence('Novelty, new kinds', novelty.first_meeting_pass_rate, novelty.meetings, 'first meeting', 'first meetings'), 'sentence'),
    el('p', gaugeSentence('Novelty, dialects (last 30)', dialects.first_meeting_pass_rate, dialects.meetings, 'dialect met', 'dialects met') + left, 'sentence'),
    el('p', gaugeSentence('Reliability', reliability.pass_rate, reliability.runs, 'repeated run', 'repeated runs'), 'sentence'),
    el('p', breadthSentence(world.breadth || {}), 'sentence'),
    el('p', horizonSentence(world.horizon || {}), 'sentence'),
    el('p', 'Autonomy: ' + ((world.autonomy || {}).note || NOT_MEASURED) + '.', 'sentence'),
  ];
}

function breadthSentence(breadth) {
  const held = isNumber(breadth.at_level_six) ? breadth.at_level_six : 0;
  return 'Breadth: ' + plural(held, 'family', 'families') + ' at level 6 or above, of ' + Object.keys(breadth.levels || {}).length + '.';
}

function horizonSentence(horizon) {
  if (!isNumber(horizon.staged_parts)) return 'Horizon: ' + NOT_MEASURED + ', no staged build finished so far.';
  const wakes = isNumber(horizon.staged_wakes) ? ' (the longest took ' + plural(horizon.staged_wakes, 'wake', 'wakes') + ')' : '';
  return 'Horizon: the longest staged build finished held ' + plural(horizon.staged_parts, 'part', 'parts') + wakes + '.';
}

function gaugeSentence(name, rate, count, one, many) {
  if (!isNumber(rate) || !count) return name + ': ' + NOT_MEASURED + ', no ' + one + ' so far.';
  return name + ': ' + formatPercent(rate) + ' passed, over ' + plural(count, one, many) + '.';
}

/* ---------- lanes ---------- */

function renderLanes(lanes) {
  const list = Array.isArray(lanes) ? lanes : [];
  if (!list.length) {
    fill('lanes-body', emptyState('No lane running. Lanes appear here while a wake works in parallel.'));
    return;
  }
  fill('lanes-body', table(['Lane', 'Role', 'Step', 'Last Tool', 'Task'], list.map(laneRow)));
}

function laneRow(lane) {
  const row = el('tr');
  row.append(
    cell(el('b', shown(lane.lane_id), 'mono')),
    cell(plainWords(lane.role)),
    cell(shown(lane.step), 'num'),
    cell(el('span', shown(lane.last_tool), 'mono')),
    cell(present(lane.task) ? plainWords(lane.task) : NOT_MEASURED),
  );
  return row;
}

/* ---------- outbox ---------- */

function renderOutbox(data) {
  const files = Array.isArray(data.outbox) ? data.outbox : [];
  forgetUnlisted(files);
  if (!files.length) {
    fill('outbox-body', emptyState('The outbox is empty. Reports the organism writes for you land here.'));
    return;
  }
  fill('outbox-body', ...files.map(file => outboxFile(file, data.ratings)));
}

function forgetUnlisted(files) {
  const names = new Set(files.map(file => file.name));
  for (const name of [...openFiles.keys()]) {
    if (!names.has(name)) openFiles.delete(name);
  }
}

function outboxFile(file, ratings) {
  const box = el('article', null, 'file');
  const head = el('div', null, 'file-head');
  const tools = el('span', null, 'file-tools');
  const text = el('pre', file.text || 'This file is empty.');
  if (file.cut) tools.append(wholeFileButton(file, text));
  tools.append(ratingButtons('outbox', file.name, ratings));
  head.append(el('b', shown(file.name)), tools);
  box.append(head, text);
  return box;
}

function wholeFileButton(file, text) {
  const button = el('button', 'Show Whole File', 'linkish');
  button.type = 'button';
  button.addEventListener('click', () => (openFiles.has(file.name) ? showPreview(file, text, button) : showWholeFile(file, text, button)));
  const opened = openFiles.get(file.name);
  if (opened && opened.key === signature(file) && opened.text !== null) showFileText(text, button, opened.text || 'This file is empty.', true);
  else if (opened) showWholeFile(file, text, button);  /* its entry changed: fetch it fresh */
  return button;
}

function showFileText(text, button, content, whole) {
  text.textContent = content;
  text.classList.toggle('whole', whole);
  button.textContent = whole ? 'Show Preview' : 'Show Whole File';
}

async function showWholeFile(file, text, button) {
  const key = signature(file);
  const earlier = openFiles.get(file.name);
  const shownBefore = earlier ? earlier.text : null;
  openFiles.set(file.name, {key: key, text: shownBefore});
  if (shownBefore !== null) showFileText(text, button, shownBefore, true);
  button.disabled = true;
  const answer = await getJson('/api/outbox?name=' + encodeURIComponent(file.name));
  button.disabled = false;
  const current = openFiles.get(file.name);
  if (!current || current.key !== key) return;  /* closed, or a newer entry took over, while it loaded */
  if (answer.error) {
    toast('The whole file could not be read: ' + answer.error, 'bad');
    if (shownBefore === null) openFiles.delete(file.name);
    else openFiles.set(file.name, {key: null, text: shownBefore});  /* the next redraw asks again */
    return;
  }
  const whole = String(answer.text || '') + (answer.cut ? '\n\n[The file goes on: only its first part is shown here.]' : '');
  openFiles.set(file.name, {key: key, text: whole});
  showFileText(text, button, whole || 'This file is empty.', true);
}

function showPreview(file, text, button) {
  openFiles.delete(file.name);
  showFileText(text, button, file.text || 'This file is empty.', false);
}

/* ---------- quarantine ---------- */

function holdSentence(name, part) {
  const entries = isNumber(part.entries) ? part.entries : 0;
  const stuck = isNumber(part.stuck) ? part.stuck : 0;
  const oldest = present(part.oldest) ? ' The oldest is from ' + part.oldest + '.' : '';
  const megabytes = isNumber(part.bytes) ? part.bytes / MB : 0;
  return name + ' holds ' + plural(entries, 'entry', 'entries') + ', ' + stuck + ' stuck, ' + formatNumber(megabytes, 1) + ' MB in all.' + oldest;
}

function renderQuarantine(quarantine) {
  if (!quarantine || broken(quarantine)) {
    fill('quarantine-body', emptyState(broken(quarantine) || 'Quarantine is measured after the first wake.'));
    return;
  }
  const parts = [el('p', holdSentence('Quarantine', quarantine), 'sentence'), el('p', holdSentence('The graveyard', quarantine.graveyard || {}), 'sentence')];
  if (quarantine.over_limit) {
    parts.push(el('div', 'Over its limit: sandboxed code is stopped until it is cleared. Run this in an elevated Command Prompt:', 'callout'));
    parts.push(el('pre', quarantine.owner_command || NOT_MEASURED, 'command'));
  }
  fill('quarantine-body', ...parts);
}

/* ---------- objective ---------- */

async function saveObjective() {
  const button = byId('objective-save');
  const note = byId('objective-note');
  button.disabled = true;
  const answer = await postJson('/api/objective', {text: byId('objective').value});
  button.disabled = false;
  note.textContent = answer.error || 'Saved';
  note.dataset.tone = answer.error ? 'bad' : 'good';
  clearTimeout(saveObjective.timer);
  if (!answer.error) saveObjective.timer = setTimeout(() => { note.textContent = ''; }, 3000);
}

/* ---------- permissions ---------- */

const PERMISSION_TONES = {on: 'on', allowed: 'on', all: 'on', interact: 'on', off: 'off', blocked: 'off', none: 'off', sealed: 'off'};

function renderPermissions(permissions) {
  const entries = Object.entries(permissions || {});
  if (!entries.length) {
    fill('permissions-body', emptyState('No permission is recorded yet.'));
    return;
  }
  const list = el('ul', null, 'perm-list');
  list.append(...entries.map(([name, value]) => permissionItem(name, value)));
  fill('permissions-body', list);
}

function permissionItem(name, value) {
  const item = el('li');
  const text = String(value);
  item.append(el('span', plainWords(name)), chip(plainWords(text), PERMISSION_TONES[text.toLowerCase()] || 'info'));
  return item;
}

/* ---------- refresh ---------- */

const PANELS = [
  {box: 'alarms', pick: status => status.alarms, draw: renderAlarms},
  {box: 'mind-notice', pick: status => status.mind, draw: renderMind},
  {box: 'chat-thread', pick: status => ({chat: status.chat, ratings: status.ratings}), draw: renderChat},
  {box: 'now-body', pick: status => ({live: status.live, paused: status.paused, lanes: status.lanes, cap: status.lane_cap,
    last: (status.journal || [])[0], drives: status.drives}), draw: renderNow},
  {box: 'stats-body', pick: status => ({vitals: status.vitals, score: status.score_series, speed: status.speed, lanes: status.lanes,
    cap: status.lane_cap, world: status.world, rsi: status.rsi}), draw: renderStats},
  {box: 'driver-body', pick: status => ({driver: status.driver, wake: (status.live || {}).wake}), draw: renderDriver},
  {box: 'drives-body', pick: status => status.drives, draw: renderDrives},
  {box: 'vitals-body', pick: status => status.vitals, draw: renderVitals},
  {box: 'loops-body', pick: status => status.loops, draw: renderLoops},
  {box: 'journal-body', pick: status => status.journal, draw: renderJournal},
  {box: 'charts-body', pick: status => ({score: status.score_series, size: status.size_series}), draw: renderCharts},
  {box: 'world-body', pick: status => status.world, draw: renderWorld},
  {box: 'lanes-body', pick: status => status.lanes, draw: renderLanes},
  {box: 'outbox-body', pick: status => ({outbox: status.outbox, ratings: status.ratings}), draw: renderOutbox},
  {box: 'quarantine-body', pick: status => status.quarantine, draw: renderQuarantine},
  {box: 'permissions-body', pick: status => status.permissions, draw: renderPermissions},
];

function renderPanel(panel, status) {
  const data = panel.pick(status);
  if (!changed(panel.box, data)) return;
  try {
    panel.draw(data);
  } catch (error) {
    const box = byId(panel.box);
    if (box && box.id !== 'stats-body' && box.id !== 'charts-body') box.replaceChildren(emptyState('This panel could not be drawn: ' + error.message));
  }
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const status = await fetchStatus();
    renderTopbar(status);
    for (const panel of PANELS) renderPanel(panel, status);
    renderCreature(status);
  } catch (error) {
    renderTopbar(null);
  } finally {
    refreshing = false;
  }
}

startPolling(refresh, 3000);
</script>"""

SETTINGS_SCRIPT = r"""<script>
'use strict';
async function send(path, body) {
  const answer = await postJson(path, body);
  toast(answer.error || answerNote(answer), answer.error ? 'bad' : 'good');
  if (!answer.error) setTimeout(() => location.reload(), 900);
}

function valueOf(input) {
  const kind = input.dataset.kind;
  if (kind === 'bool') return input.value === 'true';
  if (kind === 'number') return Number(input.value);
  return input.value;
}

function saveGroup(group) {
  const values = {};
  for (const input of document.querySelectorAll('[data-group]')) {
    if (input.dataset.group === group) values[input.dataset.opt] = valueOf(input);
  }
  send('/api/options', values);
}

function resetOption(name) {
  send('/api/options/reset', {name: name});
}

function saveMembrane() {
  send('/api/membrane', {membrane: byId('membrane').value});
}

function lockOption(name, locked) {
  send('/api/tuning/lock', {option: name, locked: locked === 'true'});
}

/* ---------- the Model card ---------- */

function showNote(id, text) {
  const box = byId(id);
  box.textContent = text;
  box.hidden = !text;
}

function modelNote(text) {
  showNote('model-note', text);
}

function quickFill(url) {
  byId('model-base-url').value = url;
  modelNote('');
}

function modelOption(id, text) {
  const option = el('option', text);
  option.value = id;
  return option;
}

function modelLabel(model) {
  return isNumber(model.context_window) ? model.id + ', context window ' + formatNumber(model.context_window, 0) + ' tokens' : model.id;
}

function offeredNote(baseUrl, models, wanted) {
  if (!models.length) return 'The server at ' + baseUrl + ' offers no model. Load one on it, then press Find Models again.';
  if (wanted && !models.some(model => model.id === wanted)) {
    return 'The server at ' + baseUrl + ' does not offer ' + wanted + '. Pick a model, then press Save Model.';
  }
  return '';
}

async function findModels() {
  const select = byId('model-name');
  const wanted = select.value;
  const answer = await getJson('/api/models?base_url=' + encodeURIComponent(byId('model-base-url').value));
  if (answer.error) {
    modelNote(sentence(answer.error));
    return;
  }
  const models = Array.isArray(answer.models) ? answer.models : [];
  select.replaceChildren(modelOption('', '@@FIRST_MODEL@@'), ...models.map(model => modelOption(model.id, modelLabel(model))));
  select.value = models.some(model => model.id === wanted) ? wanted : '';
  modelNote(offeredNote(answer.base_url, models, wanted));
}

function saveModel() {
  send('/api/options', {base_url: byId('model-base-url').value, model_name: byId('model-name').value});
}

/* ---------- Find Servers: every text a server reported goes in as textContent ---------- */

let hunting = false;

function pickServer(baseUrl) {
  byId('model-base-url').value = baseUrl;
  modelNote('');
  return findModels();
}

function serverRow(server) {
  const count = Array.isArray(server.models) ? server.models.length : 0;
  const row = el('button', null, 'btn ghost server-row');
  row.type = 'button';
  row.append(el('span', server.base_url, 'mono'), el('span', plural(count, 'model', 'models'), 'muted'));
  row.addEventListener('click', () => pickServer(String(server.base_url)));
  return row;
}

function huntSummary(answer, found) {
  const scanned = answer.scanned || {};
  const looked = isNumber(scanned.hosts) ? plural(scanned.hosts, 'address', 'addresses') : 'the addresses';
  const parts = [plural(found, 'model server', 'model servers') + ' found on ' + looked];
  if (found) parts.push('Click one to fill its address in and list its models');
  if (answer.complete === false) parts.push('The time ran out before every address was tried: press Find Servers again, or give it longer under Mind');
  for (const note of Array.isArray(answer.notes) ? answer.notes : []) parts.push(sentence(note));
  return parts.join('. ') + '.';
}

async function findServers() {
  if (hunting) return;
  hunting = true;
  const button = byId('find-servers');
  button.disabled = true;
  showNote('servers-note', 'Looking for model servers. This can take a minute.');
  try {
    const answer = await postJson('/api/find_servers', {});
    if (answer.error) {
      showNote('servers-note', sentence(answer.error));
      return;
    }
    const servers = (Array.isArray(answer.servers) ? answer.servers : []).filter(server => server && present(server.base_url));
    fill('servers-found', ...servers.map(serverRow));
    showNote('servers-note', huntSummary(answer, servers.length));
  } finally {
    hunting = false;
    button.disabled = false;
  }
}

async function refresh() {
  try {
    renderTopbar(await fetchStatus());
  } catch (error) {
    renderTopbar(null);
  }
}

startPolling(refresh, 5000);
</script>""".replace("@@FIRST_MODEL@@", FIRST_MODEL)

JOURNAL_SCRIPT = r"""<script>
'use strict';
const FULL_ENTRY = {full: true};
const LOAD_LABEL = 'Load Older Wakes';
const FIRST_WAKE_LINE = 'This is the first wake the journal holds.';
const NO_WAKE_LINE = 'No wake finished yet. Each wake appears here whole: what it did, what it expected, what comes next and why.';
const SENTINEL_MARGIN = 400;
/* Rows are found by their cursor "at" (a position in the history file), never by wake number. busy names the one
   journal request in flight, 'older' or 'newer'; a press of Load Older Wakes during a newer-load runs right after it. */
const journalState = {oldestAt: null, newestAt: null, busy: null, queued: false, done: false, reloaded: false};

function journalParts() {
  const list = el('ol', null, 'timeline');
  list.id = 'journal-list';
  const note = el('p', null, 'sentence');
  note.id = 'journal-note';
  note.setAttribute('role', 'status');
  const more = el('button', LOAD_LABEL, 'btn');
  more.id = 'journal-more';
  more.type = 'button';
  more.addEventListener('click', loadOlder);
  const sentinel = el('div');
  sentinel.id = 'journal-sentinel';
  fill('journal-full', list, note, more, sentinel);
}

function journalUrl(before) {
  return '/api/journal' + (before ? '?before=' + encodeURIComponent(before) : '');
}

function fullEntries(rows) {
  return rows.map(entry => {
    const item = journalEntry(entry, FULL_ENTRY);
    item.dataset.at = String(entry.at || '');
    return item;
  });
}

function endLine(error) {
  if (error) return 'Older wakes could not be loaded: ' + error + ' Press ' + LOAD_LABEL + ' to try again.';
  if (!journalState.done) return '';
  return journalState.newestAt === null ? NO_WAKE_LINE : FIRST_WAKE_LINE;
}

function settleJournal(error) {
  const more = byId('journal-more');
  more.disabled = false;
  more.textContent = LOAD_LABEL;
  more.hidden = journalState.done && !error;
  byId('journal-note').textContent = endLine(error);
}

function sentinelInView() {
  if (document.body.classList.contains('page-waiting')) return false;
  return byId('journal-sentinel').getBoundingClientRect().top < window.innerHeight + SENTINEL_MARGIN;
}

function keepFilling() {
  if (!journalState.done && sentinelInView()) loadOlder();
}

function release() {
  journalState.busy = null;
  if (!journalState.queued) return;
  journalState.queued = false;
  loadOlder();
}

function restartJournal() {
  Object.assign(journalState, {oldestAt: null, newestAt: null, busy: null, queued: false, done: false});
  byId('journal-list').replaceChildren();
  loadOlder();
}

async function loadOlder() {
  if (journalState.busy === 'newer') journalState.queued = true;
  if (journalState.busy || journalState.done) return;
  journalState.busy = 'older';
  const more = byId('journal-more');
  more.disabled = true;
  more.textContent = 'Loading Older Wakes';
  const before = journalState.oldestAt;
  const page = await getJson(journalUrl(before));
  if (page.error) {
    olderFailed(page, before);
    return;
  }
  const rows = Array.isArray(page.rows) ? page.rows : [];
  byId('journal-list').append(...fullEntries(rows));
  if (rows.length) journalState.oldestAt = rows[rows.length - 1].at;
  if (rows.length && journalState.newestAt === null) journalState.newestAt = rows[0].at;
  journalState.done = !page.more || !rows.length;
  if (before !== null) journalState.reloaded = false;  /* only a cursor that worked again allows the next stale reload */
  settleJournal('');
  release();
  keepFilling();
}

function olderFailed(page, before) {
  if (page.status === 400 && before !== null && !journalState.reloaded) {
    journalState.reloaded = true;
    restartJournal();  /* the cursor went stale, as when the history rotates: start again from the top, once */
    return;
  }
  settleJournal(page.error);
  release();
}

async function loadNewer() {
  if (journalState.busy) return;
  journalState.busy = 'newer';
  const page = await getJson(journalUrl(null));
  const rows = !page.error && Array.isArray(page.rows) ? page.rows : [];
  if (!rows.length || rows[0].at === journalState.newestAt) {
    release();  /* nothing new, or the next poll asks again */
    return;
  }
  const index = rows.findIndex(row => row.at === journalState.newestAt);
  if (index < 0) {
    restartJournal();  /* the newest row shown is not on the first page: the history rotated, or more came than a page */
    return;
  }
  byId('journal-list').prepend(...fullEntries(rows.slice(0, index)));
  journalState.newestAt = rows[0].at;
  release();
  keepFilling();
}

function watchSentinel() {
  if (!('IntersectionObserver' in window)) return;  /* the Load Older Wakes button still works */
  const watcher = new IntersectionObserver(seen => {
    if (seen.some(item => item.isIntersecting)) loadOlder();
  }, {rootMargin: '0px 0px ' + SENTINEL_MARGIN + 'px 0px'});
  watcher.observe(byId('journal-sentinel'));
}

async function refresh() {
  try {
    renderTopbar(await fetchStatus());
    loadNewer();
  } catch (error) {
    renderTopbar(null);
  }
}

journalParts();
watchSentinel();
loadOlder();
startPolling(refresh, 5000);
</script>"""

JOURNAL_STYLE = r"""<style>
#journal-more{align-self:flex-start}
</style>"""


def _head(title: str, page_style: str) -> str:
    """The document head shared by both views: charset, viewport, the POST token and the theme."""
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>{title}</title>\n"
        '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="post-token" content="@@TOKEN@@">'
        '<meta name="board-start" content="@@START@@">\n'
        f"{STYLE}\n{page_style}</head><body>\n"
    )


def _topbar(current: str) -> str:
    """The sticky top bar: mark, live status, the three tabs and the owner's controls; current is Home, Journal or Settings."""
    tabs = "".join(
        f'<a href="{href}"{CURRENT_TAB if name == current else ""}>{name}</a>'
        for name, href in (("Home", "/"), ("Journal", "/journal"), ("Settings", "/settings"))
    )
    return (
        f'<header class="topbar"><a class="brand" href="/">{TRIDENT_MARK}<span>Trident Organism</span></a>\n'
        '<div class="live"><span id="state" class="status" data-state="starting"><span class="dot"></span>'
        '<span id="state-text">Connecting</span></span>'
        '<span id="top-wake" class="meta mono" hidden></span><span id="top-urge" class="meta" hidden></span>'
        '<span id="top-tool" class="meta mono" hidden></span><span id="top-wake-time" class="meta mono" hidden></span><span id="top-uptime" class="meta mono" hidden></span></div>\n'
        f'<nav class="tabs" aria-label="Views">{tabs}</nav>\n'
        '<div class="actions"><button id="pause-btn" class="btn" type="button" onclick="pauseOrganism()">Pause</button>'
        '<button id="resume-btn" class="btn" type="button" onclick="resumeOrganism()">Resume</button>'
        '<button class="btn danger" type="button" onclick="shutDownOrganism()">Shut Down</button></div></header>\n'
        '<div id="toast" class="toast" role="status" aria-live="polite" hidden></div>\n'
        '<p id="page-notice" class="page-notice" role="status" aria-live="polite" hidden></p>\n'
    )


def _card(title: str, body_id: str, classes: str = "", extra: str = "", body_class: str = "stack") -> str:
    """One card: a Title Case heading and the element its renderer fills."""
    class_names = " ".join(["card", *classes.split()])
    return (
        f'<section class="{class_names}"><div class="card-head"><h2>{title}</h2>{extra}</div>'
        f'<div id="{body_id}" class="{body_class}"></div></section>\n'
    )


def _tile(name: str, title: str, spark: bool = False) -> str:
    """One stat tile: its heading, a big number and a caption, filled by renderStats."""
    line = f'<svg id="stat-{name}-spark" class="spark" viewBox="0 0 120 32" preserveAspectRatio="none" aria-hidden="true"></svg>' if spark else ""
    return (
        f'<article class="tile"><h2>{title}</h2><div id="stat-{name}" class="big">-</div>'
        f'<div id="stat-{name}-caption" class="caption">Waiting for the first reading</div>{line}</article>'
    )


CHAT_CARD = (
    '<section class="card chat span-2" id="chat-card">'
    '<div class="card-head"><h2>Chat</h2><span class="caption">Enter sends, Shift+Enter adds a line</span></div>\n'
    '<div id="chat-thread" class="thread" role="log" aria-label="Conversation with the organism"></div>\n'
    '<form class="composer" onsubmit="event.preventDefault(); sendChat();">'
    '<textarea id="chat-input" rows="1" maxlength="8000" placeholder="Message the organism" aria-label="Message the organism" '
    'onkeydown="onComposerKey(event)" oninput="resizeComposer()"></textarea>'
    '<button id="chat-send" class="btn primary" type="submit">Send</button></form></section>\n'
)

STATS_STRIP = (
    '<section class="stats span-all" id="stats-body" aria-label="Key numbers">'
    + _tile("score", "Score", spark=True) + _tile("world", "World Level") + _tile("wakes", "Wakes")
    + _tile("speed", "Speed") + _tile("rsi", "Improvement Rate") + _tile("lanes", "Lanes") + _tile("size", "Size and RAM")
    + "</section>\n"
)

CHARTS_CARD = (
    '<section class="card" id="charts-body"><div class="card-head"><h2>Charts</h2></div>'
    '<div class="chart-box"><h3>Score Over Time</h3>'
    '<svg id="score-chart" class="chart" viewBox="0 0 480 170" role="img" aria-label="Score over time"></svg>'
    '<div id="score-legend" class="legend"></div></div>'
    '<div class="chart-box"><h3>Size and RAM Over Time</h3>'
    '<svg id="size-chart" class="chart" viewBox="0 0 480 170" role="img" aria-label="Size and RAM over time"></svg>'
    '<div id="size-legend" class="legend"></div></div></section>\n'
)

OBJECTIVE_CARD = (
    '<section class="card"><div class="card-head"><h2>Objective</h2>'
    '<span class="caption">The next wake reads it</span></div>'
    '<textarea id="objective" class="editor" spellcheck="false" aria-label="Objective">@@OBJECTIVE@@</textarea>'
    '<div class="row-actions"><button id="objective-save" class="btn primary" type="button" onclick="saveObjective()">Save Objective</button>'
    '<span id="objective-note" class="note" role="status"></span></div></section>\n'
)

PAGE = (
    _head("Trident Organism", HOME_STYLE + "\n" + CREATURE_STYLE)
    + _topbar("Home")
    + '<div id="alarms" class="alarms" role="alert" hidden></div>\n'
    + '<div id="mind-notice" class="alarms" role="status" hidden></div>\n<main class="grid">\n'
    + CREATURE_CARD
    + CHAT_CARD
    + _card("Now", "now-body", "now")
    + STATS_STRIP
    + _card("Driver", "driver-body")
    + _card("Drives", "drives-body")
    + _card("Vitals", "vitals-body")
    + _card("Journal", "journal-body", "span-2", extra='<a class="linkish" href="/journal">Open Full Journal</a>', body_class="stack scroll")
    + CHARTS_CARD
    + _card("Loops", "loops-body", "span-2")
    + _card("World", "world-body")
    + _card("Lanes", "lanes-body")
    + _card("Outbox", "outbox-body", body_class="stack scroll")
    + _card("Quarantine", "quarantine-body")
    + OBJECTIVE_CARD
    + _card("Permissions", "permissions-body", extra='<span class="badge">Read Only</span>')
    + "</main>\n"
    + COMMON_SCRIPT + "\n" + JOURNAL_ENTRY_SCRIPT + "\n" + CREATURE_SCRIPT + "\n" + HOME_SCRIPT + "\n</body></html>\n"
)

JOURNAL_PAGE = (
    _head("Trident Organism: Journal", JOURNAL_STYLE)
    + _topbar("Journal")
    + '<main class="grid">\n'
    + _card("Journal", "journal-full", "span-all", extra='<span class="caption">Every wake the journal holds, newest first</span>')
    + "</main>\n"
    + COMMON_SCRIPT + "\n" + JOURNAL_ENTRY_SCRIPT + "\n" + JOURNAL_SCRIPT + "\n</body></html>\n"
)

SETTINGS_PAGE = (
    _head("Trident Organism: Settings", SETTINGS_STYLE)
    + _topbar("Settings")
    + '<main class="settings"><div class="page-head"><h1>Settings</h1>'
    '<p class="caption">Every option in one place. Each applies from the next wake, or at the next start where marked.</p></div>\n'
    "@@GROUPS@@</main>\n"
    + COMMON_SCRIPT + "\n" + SETTINGS_SCRIPT + "\n</body></html>\n"
)

OWNER_ONLY_PAGE = (  # every answer to a visitor without the owner key (core.owner_key): nothing else, no script
    '<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>Trident Organism</title>'
    "<style>html{background:#0a0d14;color-scheme:dark}body{margin:0;min-height:100vh;display:flex;align-items:center;"
    "justify-content:center;font:15px/1.5 system-ui,sans-serif;color:#e7ecf5}</style></head>\n"
    "<body><p>This dashboard opens from the Trident Organism icon on the Desktop.</p></body></html>\n"
)
