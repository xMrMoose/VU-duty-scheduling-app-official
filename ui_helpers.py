"""HTML pieces for the Shiny app: the duty calendar, the availability grid, and the page CSS."""
from __future__ import annotations

from datetime import timedelta
from html import escape

from scheduler.model import MonthInput, week_start
from stores.base import RA_PALETTE

# One colour per RA. Tuned to sit beside Villanova navy and blue, and kept apart from the red used for uncovered
# nights. An RA can pick theirs when they join; the rest get the free colours in roster order.
RA_COLORS = list(RA_PALETTE)
DAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")

CSS = """
/* After the Villanova Residence Life pages: navy (#003366) header bars, a brighter action blue (#2773BE), plain grey
   neutrals and a grey band behind groups of buttons. Montserrat (a free stand-in for the university's Gotham) in
   capitals for the brand, headings and buttons; Instrument Sans (close to their Helvetica) for everything you read.
   The Villanova V marks the top bar. The duty calendar carries the colour (one per RA); everything around it stays
   quiet. */
:root { --nova:#003366; --nova-dark:#002447; --accent:#2773be; --accent-dark:#1d5c99; --accent-soft:#a1b9ed;
        --bg:#f4f4f4; --surface:#ffffff; --raised:#ececec; --sunk:#f7f7f7; --band:#e6e6e6;
        --ink:#333333; --ink-2:#555555; --muted:#6b6b6b;
        --line:rgba(0,0,0,.10); --line-strong:rgba(0,0,0,.20);
        --wkend:#f0f4fa; --ok:#16a34a; --warn:#b7791f; --bad:#dc2626;
        --sans:'Instrument Sans',system-ui,-apple-system,'Segoe UI',sans-serif;
        --display:'Montserrat','Instrument Sans',system-ui,sans-serif;
        --bs-primary:#003366; --bs-link-color:#2773be; --bs-link-hover-color:#003366; --bs-body-color:#333333;
        --bs-font-sans-serif:var(--sans); --bs-body-font-family:var(--sans); --bs-border-color:rgba(0,0,0,.10); }
body { font-family:var(--sans); font-size:15px; line-height:1.5; background:var(--bg); color:var(--ink);
       -webkit-font-smoothing:antialiased; text-rendering:optimizeLegibility; }
b, strong { font-weight:600; }
small, .small { font-size:.8125rem; }
.text-muted { color:var(--muted) !important; }
.navbar { background-color:var(--nova) !important; border-bottom:1px solid rgba(255,255,255,.22); }
.navbar .navbar-brand { color:#fff !important; font-family:var(--display); font-weight:500; font-size:17px;
                        letter-spacing:.08em; text-transform:uppercase; display:flex; align-items:center; gap:12px; }
/* the mark: the Villanova V beside the app's name (width and height in the tag keep its shape while it loads) */
.navbar .brand-logo { height:28px; width:auto; flex:none; }
/* headings in the university's manner: capitals, a little tracking, navy */
h6, .h6 { font-family:var(--display); font-size:12px; font-weight:600; letter-spacing:.07em; text-transform:uppercase;
          color:var(--nova); margin-bottom:8px; }
h6.mt-2, h6.mt-3 { margin-top:24px !important; }
.card-header { font-family:var(--display); font-size:13px; font-weight:600; letter-spacing:.07em;
               text-transform:uppercase; color:var(--nova); }
.card-header .nav-link, .nav-underline .nav-link { font-family:var(--sans); font-size:14px; font-weight:500;
                                                   letter-spacing:0; text-transform:none; color:var(--ink-2); }
.nav-underline .nav-link.active, .nav-underline .nav-link:hover { color:var(--nova); border-bottom-color:var(--accent); }
.bslib-sidebar-layout > .sidebar { background:var(--surface); }
.app-footer { font-size:12px; color:var(--muted); text-align:center; padding:12px 0 16px; }
.tick { display:inline-block; flex:none; width:3px; height:14px; border-radius:2px; background:var(--c, #64748b);
        margin-right:8px; vertical-align:-2px; }

/* the month */
.cal { width:100%; table-layout:fixed; border-collapse:separate; border-spacing:0; background:var(--surface);
       border:1px solid var(--line); border-radius:6px; overflow:hidden; }
.cal th { background:var(--sunk); color:var(--muted); font-size:12px; font-weight:500; text-align:left;
          padding:8px 12px; border-bottom:1px solid var(--line); }
.cal td { vertical-align:top; height:88px; padding:8px; background:var(--surface);
          border-right:1px solid var(--line); border-bottom:1px solid var(--line); }
.cal tr > *:last-child { border-right:0; }
.cal tbody tr:last-child td { border-bottom:0; }
.cal td.wkend { background:var(--wkend); }
.cal td.brk { background:repeating-linear-gradient(135deg, #f7f8fa 0 6px, #f0f2f5 6px 12px); color:var(--muted); }
.cal td.out { background:var(--sunk); }
.cal .day { display:flex; justify-content:space-between; align-items:baseline; font-size:13px; font-weight:500;
            color:var(--ink-2); font-variant-numeric:tabular-nums; }
.cal .need { font-size:11px; font-weight:400; color:var(--muted); }
.chip { --c:#64748b; display:block; margin-top:4px; padding:2px 8px; font-size:13px; font-weight:500; line-height:20px;
        color:var(--ink); background:color-mix(in srgb, var(--c) 11%, #fff); border-left:3px solid var(--c);
        border-radius:4px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
        transition:background-color 150ms ease; }
.chip.miss { --c:var(--bad); color:#b42318; }
.chip.locked { background:#fff; box-shadow:inset 0 0 0 1px var(--nova); }
.chip.locked::after { content:" locked"; font-weight:400; font-size:11px; color:var(--muted); }
.chip.blocked { --c:#c3c8d0; background:transparent; color:var(--muted); font-weight:400; text-decoration:line-through; }
.cal.edit .chip[data-ra] { cursor:pointer; }
.cal.pick td[data-date] { cursor:pointer; transition:box-shadow 150ms ease; }
.cal td.changed { background:#eef4fb; box-shadow:inset 0 0 0 2px var(--accent); }
@media (hover:hover) and (pointer:fine) {
  .cal.edit .chip[data-ra]:hover { background:color-mix(in srgb, var(--c) 20%, #fff); }
  .cal.edit .chip.blocked[data-ra]:hover { background:var(--raised); }
  .cal.pick td[data-date]:hover { box-shadow:inset 0 0 0 2px var(--accent-soft); }
}
.cal .chip[tabindex]:focus-visible, .cal td[tabindex]:focus-visible { outline:2px solid var(--nova); outline-offset:-2px; }
.brk-label { font-size:12px; margin-top:8px; line-height:16px; }
.raform td { height:auto; }
.raform .form-group { margin:4px 0 0 0; }
.raform select.form-select { font-size:13px; min-height:0; height:28px; padding:2px 24px 2px 8px;
                              background-position:right 6px center; }
.legend { font-size:12px; color:var(--muted); margin-top:8px; }
.empty-cal { padding:32px 4px; max-width:60ch; }

/* every RA's marks (GRD view) */
.avail { border-collapse:separate; border-spacing:0; font-size:12px; font-variant-numeric:tabular-nums;
         border:1px solid var(--line); border-radius:6px; overflow:hidden; }
.avail th, .avail td { border-right:1px solid var(--line); border-bottom:1px solid var(--line); padding:4px;
                       text-align:center; min-width:24px; }
.avail th { font-weight:500; color:var(--muted); background:var(--sunk); }
.avail th.wk { background:var(--wkend); }
.avail td.P { font-weight:600; color:#15803d; }
.avail td.U { color:#b42318; }
.avail td.A { color:#9aa3b2; }

/* state tags */
.status-pill { display:inline-flex; align-items:center; gap:6px; padding:2px 8px; border-radius:6px; font-size:12px;
               font-weight:500; vertical-align:1px; }
.status-pill::before { content:""; width:6px; height:6px; border-radius:50%; background:currentColor; }
.status-pill.draft { background:#fbf3df; color:#7a5d00; }
.status-pill.published { background:#e7f5ec; color:#166534; }
.status-pill.none { background:var(--raised); color:var(--ink-2); }
"""

POLISH_CSS = """
/* ---- Surfaces, controls and motion ----
   Motion: transform and opacity only, one ease-out curve, hover motion only on devices that hover, under 300 ms
   except while the app is busy, nothing tied to scrolling, gentler under reduced motion. */
:root { --ease-out:cubic-bezier(0.22, 1, 0.36, 1); --r-sm:4px; --r-ctl:4px; --r-md:6px; --r-lg:8px;
        --shadow-1:0 1px 2px rgba(0,0,0,.05);
        --shadow-2:0 8px 24px rgba(0,0,0,.08), 0 1px 2px rgba(0,0,0,.04);
        --ring:0 0 0 3px rgba(39,115,190,.28); }

/* app bar: 56 tall, stays at the top */
.app-bar { position:sticky; top:0; z-index:1030; min-height:64px; }

/* the second navy bar, like the section bar on the university's pages: the GRD's top-level tabs in white */
#grd_nav { background:var(--nova); margin:-16px -12px 24px; padding:0 20px; gap:8px; }
#grd_nav .nav-link { color:rgba(255,255,255,.78); font-family:var(--display); font-size:13px; font-weight:600;
                     letter-spacing:.06em; text-transform:uppercase; padding:14px 8px 11px; border-bottom-width:3px; }
#grd_nav .nav-link.active, #grd_nav .nav-link:hover { color:#fff; border-bottom-color:var(--accent-soft); }
#grd_nav .nav-link:focus-visible { outline:2px solid #fff; outline-offset:-4px; box-shadow:none; }

/* behind every page: St. Thomas of Villanova Church, in greys under a light blue wash, fixed while the page scrolls,
   so the white panels sit on the campus the way the university sets cards over a tinted photo. Photo: "Villanova
   University Kyrka" by Sofia j, CC BY-SA 4.0, via Wikimedia Commons; resized and tinted here. */
:root { --wash:rgba(120,150,205,.5); }
body::before { content:""; position:fixed; inset:0; z-index:-2; background:url("church.jpg") center 30% / cover no-repeat;
               filter:grayscale(1) contrast(1.05); }
body::after { content:""; position:fixed; inset:0; z-index:-1; background:var(--wash); }
body { background:transparent; }
html { background:var(--bg); }
/* only behind signed-in pages: hidden while the app loads and on sign-in, which has its own campus photo */
body::before, body::after { opacity:0; }
body:has(#page > *):not(:has(.auth-scene))::before, body:has(#page > *):not(:has(.auth-scene))::after { opacity:1; }
html:has(.auth-scene) { background:var(--nova); }
/* words that sit straight on the photo are white */
.app-footer { color:rgba(255,255,255,.88) !important; text-shadow:0 1px 6px rgba(0,30,70,.45); }
.app-footer a { color:#fff; }
label[for="setup_staff"], #setup_staff-label { color:#fff; text-shadow:0 1px 6px rgba(0,30,70,.45); }

/* a grey band behind a group of buttons, like the link strip on the university's pages */
.action-band { background:var(--band); border-radius:var(--r-md); padding:12px; }
.app-bar .who { display:flex; align-items:center; gap:8px; font-size:14px; color:#fff; }
.app-bar .who-name { font-weight:500; }
.app-bar .who-role { font-size:11px; font-weight:500; padding:1px 6px; border-radius:4px; color:rgba(255,255,255,.8);
                     background:rgba(255,255,255,.12); }
.app-bar .who a { margin-left:8px; text-decoration:none; font-family:var(--display); font-size:11.5px; font-weight:600;
                  letter-spacing:.06em; text-transform:uppercase; color:#fff; padding:6px 12px;
                  border:1px solid rgba(255,255,255,.24); border-radius:var(--r-sm);
                  transition:background-color 150ms ease, border-color 150ms ease; }
@media (hover:hover) and (pointer:fine) {
  .app-bar .who a:hover { background:rgba(255,255,255,.1); border-color:rgba(255,255,255,.45); }
}

/* surfaces: hairlines and one small shadow; panels 16, cards 12, controls 8, tags 6 */
.card { border:1px solid var(--line); border-radius:var(--r-md); box-shadow:var(--shadow-1); background:var(--surface); }
.card-header { background:transparent; border-bottom:1px solid var(--line); padding:12px 16px; }
.card-body { padding:16px; }
.bslib-sidebar-layout { border:1px solid var(--line); border-radius:var(--r-lg); box-shadow:var(--shadow-1);
                        background:var(--surface); }
.bslib-sidebar-layout > .sidebar { border-right:1px solid var(--line); }
.bg-light.rounded { background:var(--sunk) !important; border:1px solid var(--line); border-radius:var(--r-ctl) !important;
                    padding:12px !important; }
.bg-light.rounded small { line-height:20px; }

/* buttons: capitals in Montserrat, navy filled for the main action, blue filled to publish, navy outline for the rest */
.btn { font-family:var(--display); font-size:12.5px; font-weight:600; letter-spacing:.05em; text-transform:uppercase;
       border-radius:var(--r-ctl); padding:8px 16px;
       transition:background-color 150ms ease, border-color 150ms ease, color 150ms ease, transform 120ms var(--ease-out); }
.btn-sm { font-size:11.5px; padding:5px 12px; border-radius:var(--r-sm); }
.btn:active { transform:scale(.97); }
.btn:focus-visible { box-shadow:var(--ring); outline:0; }
.btn-primary { background:var(--nova); border-color:var(--nova); color:#fff; }
.btn-primary:hover, .btn-primary:focus { background:var(--nova-dark); border-color:var(--nova-dark); color:#fff; }
.btn-outline-primary, .btn-outline-secondary, .btn-default:not(.btn-primary):not(.btn-success):not(.btn-outline-danger) {
  background:var(--surface); color:var(--nova); border-color:rgba(0,51,102,.45); }
.btn-outline-primary:hover, .btn-outline-secondary:hover,
.btn-default:not(.btn-primary):not(.btn-success):not(.btn-outline-danger):hover {
  background:#eef3f9; color:var(--nova); border-color:var(--nova); }
/* Publish and Save changes: the commit actions, in the brighter blue the university uses for its main links */
.btn-success { background:var(--accent); color:#fff; border-color:var(--accent); }
.btn-success:hover, .btn-success:focus { background:var(--accent-dark); color:#fff; border-color:var(--accent-dark); }
.btn-outline-danger { background:var(--surface); color:#b42318; border-color:rgba(180,35,24,.35); }
.btn-outline-danger:hover { background:#fdf2f1; color:#b42318; border-color:rgba(180,35,24,.5); }
.btn-link { font-weight:500; }

/* fields: 36 tall, labels 13 */
.form-control, .form-select { font-size:14px; min-height:36px; border-radius:var(--r-ctl); border-color:var(--line-strong);
  color:var(--ink); transition:border-color 150ms ease, box-shadow 150ms ease; }
.form-control:focus, .form-select:focus { border-color:var(--accent); box-shadow:var(--ring); }
.form-label, .control-label { font-size:13px; font-weight:500; color:var(--ink-2); margin-bottom:4px; }
.form-group, .shiny-input-container:not(.shiny-input-container-inline) { margin-bottom:16px; }
/* bslib already spaces the children of sidebars and card bodies (16); fields there drop their own margin, and a
   section label sits 24 below the group above it and 8 above its own content */
.bslib-gap-spacing > .form-group, .bslib-gap-spacing > .shiny-input-container { margin-bottom:0; }
.auth-form .card-body > .form-group, .auth-form .card-body > .shiny-input-container { margin-bottom:16px; }
.bslib-gap-spacing > h6.mt-2, .bslib-gap-spacing > h6.mt-3 { margin-top:8px !important; margin-bottom:-8px; }
/* a row of fields and buttons lines up on the fields, not on their bottom margin */
.align-items-end > .form-group, .align-items-end > .shiny-input-container { margin-bottom:0; }
.align-items-end > .btn { min-height:36px; }
.start-table .form-group, .start-table .shiny-input-container { margin-bottom:0; }
.start-table td { vertical-align:middle; }

/* tabs: the underline and colour ease; the new panel cross-fades (opacity only: it holds data) */
.nav-underline .nav-link { transition:color 150ms ease, border-color 150ms ease; }
.tab-content > .tab-pane.active { animation:pane-in 180ms var(--ease-out); }
@keyframes pane-in { from { opacity:0; } to { opacity:1; } }

/* a new page (signing in or out) fades in; the sign-in calendar is the only entrance that moves */
#page > * { animation:page-in 200ms ease-out both; }
@keyframes page-in { from { opacity:0; } to { opacity:1; } }

/* dialogs scale in from 0.96; backdrop fades */
.modal.fade { transition:opacity 200ms ease-out; }
.modal.fade .modal-dialog { transform:scale(.96); transition:transform 200ms var(--ease-out); }
.modal.show .modal-dialog { transform:none; }
.modal-content { border:1px solid var(--line); border-radius:var(--r-lg); box-shadow:0 24px 48px rgba(17,24,39,.18); }
.modal-header, .modal-footer { border-color:var(--line); padding:16px 20px; }
.modal-body { padding:20px; color:var(--ink-2); }
.modal-title { font-family:var(--display); font-size:15px; font-weight:600; letter-spacing:.06em;
               text-transform:uppercase; color:var(--nova); }
.modal-footer .btn { white-space:nowrap; padding:7px 16px; }
.modal-footer > div { flex-wrap:wrap; justify-content:flex-end; }

/* toasts: white cards with a coloured edge, sliding in from the right (a transition, so quick repeats retarget) */
#shiny-notification-panel .shiny-notification { background:var(--surface); color:var(--ink); font-size:14px;
  border:1px solid var(--line); border-left:3px solid var(--nova); border-radius:var(--r-md); box-shadow:var(--shadow-2);
  opacity:1; transform:none; transition:opacity 200ms var(--ease-out), transform 200ms var(--ease-out); }
@starting-style { #shiny-notification-panel .shiny-notification { opacity:0; transform:translateX(16px); } }
#shiny-notification-panel .shiny-notification-message { border-left-color:var(--ok); }
#shiny-notification-panel .shiny-notification-warning { border-left-color:var(--warn); }
#shiny-notification-panel .shiny-notification-error { border-left-color:var(--bad); }
#shiny-notification-panel .shiny-notification-close { color:var(--muted); }

/* tables: hairline rows, quiet headers, figures right-aligned in tabular digits */
.table.roster { --bs-table-bg:transparent; font-size:14px; margin-bottom:8px; }
.table.roster > :not(caption) > * > * { padding:8px 12px; border-bottom:1px solid var(--line); color:var(--ink); }
.roster thead th { font-size:12px; font-weight:500; color:var(--muted); white-space:nowrap; }
.roster tbody tr:last-child > * { border-bottom:0; }
.roster .num { text-align:right; font-variant-numeric:tabular-nums; }
.roster .why { color:var(--ink-2); font-size:13px; }
.roster .ra { white-space:nowrap; }
/* fairness: grouped columns (this month, the semester to date, balance), each group set apart by extra space */
.roster.fair thead th { vertical-align:bottom; }
.roster.fair thead tr.grp th[colspan] { color:var(--ink-2); font-weight:600; }
.table.roster.fair .gs { padding-left:32px; }

/* submissions: one row per RA, name and its colour tick on the left, state on the right */
.sub-list { list-style:none; padding:0; margin:8px 0 12px; font-size:13px; }
.sub-list li { display:flex; align-items:center; gap:8px; padding:4px 0; border-bottom:1px solid var(--line); }
.sub-list li:last-child { border-bottom:0; }
.sub-list .name { display:flex; align-items:center; color:var(--ink); }
.sub-list .state { margin-left:auto; color:var(--muted); text-align:right; }
.sub-head { font-size:13px; font-weight:600; color:var(--nova); }

/* the colour an RA picks when they join: a grid of swatches with their names */
.swatch { display:inline-block; width:14px; height:14px; border-radius:3px; background:var(--c); margin-right:8px;
          vertical-align:-2px; }
#j_color .shiny-options-group { display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:6px 12px; }
#j_color .radio-inline { display:flex; align-items:center; gap:8px; margin:0; padding:0; font-size:13px;
                         color:var(--ink); white-space:nowrap; cursor:pointer; }
#j_color .radio-inline input { position:static; float:none; flex:none; margin:0; }
#j_color .radio-inline input:checked { background-color:var(--nova); border-color:var(--nova); }
#j_color .swatch { margin-right:6px; }

/* busy: the button that started the work spins and names it; the area it fills dims under a soft shimmer */
.btn.is-busy { position:relative; pointer-events:none; color:transparent !important; --busy-ink:var(--ink); }
.btn-primary.is-busy { --busy-ink:#fff; }
.btn.is-busy::after { content:attr(data-busy-label); position:absolute; inset:0; display:flex; align-items:center;
  justify-content:center; padding-left:20px; color:var(--busy-ink); }
.btn.is-busy::before { content:""; position:absolute; left:14px; top:50%; width:14px; height:14px; margin-top:-7px;
  border:2px solid var(--busy-ink); border-right-color:transparent; border-radius:50%; animation:spin 700ms linear infinite; }
@keyframes spin { to { transform:rotate(360deg); } }
.is-busy-area { position:relative; overflow:hidden; border-radius:var(--r-md); }
.is-busy-area > * { opacity:.45; transition:opacity 200ms ease; }
.is-busy-area::after { content:""; position:absolute; top:0; bottom:0; left:0; width:40%; pointer-events:none;
  background:linear-gradient(100deg, transparent, rgba(255,255,255,.75), transparent);
  animation:shimmer 1.1s linear infinite; }
@keyframes shimmer { from { transform:translateX(-100%); } to { transform:translateX(250%); } }

/* sign-in, join and reset pages: the campus under a navy tint, the way the university sets photos behind its
   sections (the photo in greys, navy over it), with the words on the photo and the form on a white card.
   Photo: "Villanova University A panoramic shot" by Alertjean, CC BY 3.0, via Wikimedia Commons; resized, greyed
   and tinted here. */
.auth-scene { position:relative; isolation:isolate; overflow:hidden; margin:-16px -12px 0; padding:56px 24px 64px;
  min-height:calc(100vh - 64px - 44px); display:flex; align-items:center; }
.auth-scene::before { content:""; position:absolute; inset:0; z-index:-2;
  background:url("campus.jpg") center 45% / cover no-repeat; filter:grayscale(1) contrast(1.1) brightness(1.08);
  animation:scene-in 1400ms var(--ease-out) both; }
.auth-scene::after { content:""; position:absolute; inset:0; z-index:-1;
  background:linear-gradient(180deg, rgba(0,51,102,.66) 0%, rgba(0,44,88,.74) 55%, rgba(0,36,71,.86) 100%); }
/* the one moment on load: the photo settles from a touch closer */
@keyframes scene-in { from { transform:scale(1.04); } to { transform:none; } }
.auth-split { display:grid; grid-template-columns:1.1fr 1fr; gap:56px; align-items:center; width:100%;
  max-width:1040px; margin:0 auto; }
.auth-brand { position:relative; color:#fff; padding:0 8px; display:flex; flex-direction:column; gap:20px; }
/* white capitals straight on the photo, the way the university sets its section titles over pictures */
.auth-brand h1 { font-family:var(--display); font-weight:500; font-size:40px; line-height:1.15; letter-spacing:.04em;
                 text-transform:uppercase; margin:0; max-width:14ch; text-shadow:0 2px 16px rgba(0,20,45,.35); }
.auth-brand p { font-size:16px; color:rgba(255,255,255,.86); margin:0; max-width:36ch; line-height:1.6; }
.auth-brand ul { list-style:none; padding:0; margin:0; display:grid; gap:8px; font-size:14px; color:rgba(255,255,255,.88); }
.auth-brand li { display:flex; gap:12px; align-items:baseline; }
.auth-brand li::before { content:""; flex:none; width:3px; height:12px; border-radius:2px; background:var(--accent-soft);
  transform:translateY(1px); }
.auth-form { padding:40px; display:flex; align-items:center; background:var(--surface); border-radius:var(--r-lg);
  box-shadow:0 24px 56px rgba(0,20,45,.35), 0 2px 6px rgba(0,20,45,.18); }
.auth-form .auth-card { margin:0; max-width:none; width:100%; border:0; box-shadow:none; background:transparent; }
.auth-form .auth-card .card-body { padding:0; gap:0; }
.auth-form .card-body > .btn { margin-top:4px; min-height:40px; }
.auth-form .shiny-html-output:not(:empty) { margin-top:12px; }
.auth-form .card-body > .d-flex { flex-wrap:wrap; }
.auth-form hr { margin:20px 0 12px; border-color:var(--line); opacity:1; }
.auth-form h4 { font-family:var(--display); font-size:20px; font-weight:500; letter-spacing:.06em;
                text-transform:uppercase; color:var(--nova); margin-bottom:16px; }
.mini-cal { margin-top:8px; display:grid; grid-template-columns:repeat(7, 1fr); gap:4px; padding:12px;
  background:rgba(0,36,71,.45); border:1px solid rgba(255,255,255,.14); border-radius:var(--r-md);
  backdrop-filter:blur(2px); }
.mini-cal .dn { font-size:11px; color:rgba(255,255,255,.5); text-align:center; padding-bottom:4px; }
.mini-cal .mc { height:32px; border-radius:6px; background:rgba(255,255,255,.06); padding:4px; display:flex;
  flex-direction:column; gap:4px; }
.mini-cal .mc.we { background:rgba(255,255,255,.11); }
.mini-cal .bar { height:4px; border-radius:2px; background:var(--accent-soft);
  animation:chip-in 260ms var(--ease-out) both; animation-delay:calc(var(--i) * 40ms + 150ms); }
.mini-cal .bar.b2 { background:#4d8fd6; }
.mini-cal .bar.b3 { background:#fff; opacity:.85; }
@keyframes chip-in { from { opacity:0; transform:scaleX(.6); } to { transform:none; } }
@media (max-width: 640px) {
  /* phones: the month keeps its shape and scrolls sideways instead of breaking day names mid-word */
  div:has(> table.cal) { overflow-x:auto; }
  .cal { min-width:620px; }
}
@media (max-width: 860px) {
  .auth-scene { padding:32px 16px 40px; }
  .auth-split { grid-template-columns:1fr; gap:28px; }
  .auth-brand { padding:0 4px; }
  .auth-brand h1 { font-size:30px; }
  .mini-cal, .auth-brand ul { display:none; }
  .auth-form { padding:28px 20px; }
}

@media (prefers-reduced-motion: reduce) {
  .auth-scene::before { animation:none; }
  .mini-cal .bar { animation:fade-only 200ms ease both; }
  @keyframes fade-only { from { opacity:0; } to { opacity:1; } }
  .btn:active { transform:none; }
  .modal.fade .modal-dialog { transform:none; }
  @starting-style { #shiny-notification-panel .shiny-notification { transform:none; } }
  .btn.is-busy::before { animation-duration:1.6s; }
  .is-busy-area::after { animation:none; display:none; }
}
"""


def tick(color: str) -> str:
    """The short colour bar that marks an RA wherever their name appears (calendar, tables, lists)."""
    return f'<span class="tick" style="--c:{color}" aria-hidden="true"></span>'


def ra_colors(ras: list[str], chosen: dict[str, str] | None = None) -> dict[str, str]:
    """{ra: colour}: the colour each RA picked (chosen), and for the rest the colours nobody picked, in roster order.
    Starts over only if the staff has more RAs than the palette has colours."""
    chosen = {r: c for r, c in (chosen or {}).items() if r in ras}
    free = [c for c in RA_COLORS if c not in chosen.values()] or RA_COLORS
    out, i = {}, 0
    for r in ras:
        if r in chosen:
            out[r] = chosen[r]
        else:
            out[r] = free[i % len(free)]
            i += 1
    return out


def _weeks(inp: MonthInput):
    ws = week_start(inp.dates[0])
    while ws <= inp.dates[-1]:
        yield [ws + timedelta(days=k) for k in range(7)]
        ws += timedelta(days=7)


def calendar_html(inp: MonthInput, assignments: dict, uncovered: dict | None = None, locked=(), blocked=(),
                  editable: bool = False, pickable: bool = False, changed=(), colors: dict | None = None) -> str:
    """The month as a Sunday-first grid. locked: (ra, date) pairs shown as locked chips; blocked: pairs shown struck
    through. editable: chips carry data-ra/data-date so a click can lock or block them (the app's JS).
    pickable: each open night carries data-date so a click picks it for editing; changed nights are highlighted."""
    changed = set(changed)
    colors = {**ra_colors(inp.ras), **(colors or {})}
    uncovered = uncovered or {}
    locked, blocked = set(locked), set(blocked)

    def chip(r, d, kind=""):
        data = (f' data-ra="{escape(r)}" data-date="{d.isoformat()}" tabindex="0" role="button"'
                f' aria-label="{escape(r)}, {d:%b} {d.day}: lock or block"' if editable else "")
        color = "" if kind == "blocked" else f' style="--c:{colors.get(r, "#64748b")}"'
        return f'<span class="chip {kind}"{data}{color}>{escape(r)}</span>'

    in_month = set(inp.dates)
    rows = []
    for week in _weeks(inp):
        cells = []
        for d in week:
            if d not in in_month:
                cells.append('<td class="out"></td>')
                continue
            need = inp.coverage[d]
            if need == 0:
                cells.append(f'<td class="brk"><div class="day">{d.day}</div>'
                             f'<div class="brk-label">Break<br>scheduled separately</div></td>')
                continue
            cls = ("wkend" if inp.cat(d) == "weekend" else "") + (" changed" if d in changed else "")
            pick = (f' data-date="{d.isoformat()}" tabindex="0" role="button" aria-label="Change {d:%b} {d.day}"'
                    if pickable else "")
            on = list(assignments.get(d, []))
            on += sorted(r for r, ld in locked if ld == d and r not in on)        # locked since the last run
            on += sorted(r for r, bd in blocked if bd == d and r not in on)       # blocked, shown struck through
            chips = "".join(chip(r, d, "locked" if (r, d) in locked else "blocked" if (r, d) in blocked else "")
                            for r in on)
            if uncovered.get(d):
                chips += f'<span class="chip miss">Uncovered x{uncovered[d]}</span>'
            cells.append(f'<td class="{cls}"{pick}><div class="day">{d.day}<span class="need">needs {need}</span></div>'
                         f'{chips}</td>')
        rows.append("<tr>" + "".join(cells) + "</tr>")
    head = "".join(f"<th>{n}</th>" for n in DAY_NAMES)
    return (f'<table class="cal{" edit" if editable else ""}{" pick" if pickable else ""}"><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
            '<div class="legend">Shaded = weekend night (counts toward weekend fairness). '
            'Striped = break night, scheduled separately.'
            + (' Outlined = locked on duty. Struck through = blocked from that night.' if locked or blocked else '')
            + (' Click a name to lock or block it, then run the optimizer again.' if editable else '')
            + (' Click a night to change who is on duty. Highlighted = changed, not saved yet.' if pickable else '')
            + '</div>')


def availability_html(inp: MonthInput) -> str:
    """Every RA's marks for the month (GRD view only). Break nights are left out."""
    open_dates = [d for d in inp.dates if inp.coverage[d] > 0]
    head = "".join(f'<th class="{"wk" if inp.cat(d) == "weekend" else ""}">{d.day}<br>'
                   f'<span style="font-weight:400">{DAY_NAMES[(d.weekday() + 1) % 7][0]}</span></th>'
                   for d in open_dates)
    body = []
    for r in inp.ras:
        marks = [inp.availability.get((r, d), "U") for d in open_dates]
        cells = "".join(f'<td class="{m}">{m}</td>' for m in marks)
        body.append(f"<tr><th style='text-align:left'>{escape(r)}</th>{cells}"
                    f"<td>{marks.count('P')}</td><td>{marks.count('U')}</td></tr>")
    return (f'<div style="overflow-x:auto"><table class="avail"><thead><tr><th>RA</th>{head}'
            f'<th>P</th><th>U</th></tr></thead><tbody>{"".join(body)}</tbody></table></div>'
            '<div class="legend">P = Preferred, A = Available, U = Unavailable. Shaded columns are weekend nights. '
            'Break nights are not shown.</div>')
