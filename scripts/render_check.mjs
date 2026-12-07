// Render check for app/static/index.html.
//
// The one layer the API tests cannot reach is the page itself. This pulls the
// page's <script> out, stubs the DOM and api(), and runs every tab's render
// function against payloads captured from the live API. It catches a typo in
// a template literal or a renamed field - the two ways this page actually
// breaks - without needing a browser or a session.
//
//   node scripts/render_check.mjs fixtures.json
//
// Fixtures are a JSON object of { "/api/me": {...}, "/api/escalations": {...} }
// captured from a running server. They are not committed: they contain real
// account data.
import fs from 'node:fs';

const html = fs.readFileSync('app/static/index.html', 'utf8');
const js = html.split('<script>')[1].split('</script>')[0];

const nodes = {};
// The page asks whether #chat exists before creating it. A stub that
// auto-creates every id would answer yes and the mount would never run, so
// ids the page probes for are null until something actually attaches them.
const attached = new Set();
const PROBED = new Set(['chat']);
const mk = () => ({ innerHTML:'', textContent:'', value:'', disabled:false, scrollTop:0, scrollHeight:0, style:{}, classList:{add(){},remove(){},toggle(){}}, setAttribute(){}, addEventListener(){}, appendChild(){}, focus(){}, dataset:{} });
globalThis.document = {
  getElementById: id =>
    (PROBED.has(id) && !attached.has(id)) ? null : (nodes[id] = nodes[id] || mk()),
  querySelectorAll: () => [],
  querySelector: () => null,
  createElement: () => mk(),
  addEventListener(){},
  body: { ...mk(), appendChild(n) { attached.add(n.id); nodes[n.id] = n; } },
};
globalThis.sessionStorage = { getItem:()=>null, setItem(){}, removeItem(){} };
globalThis.location = { reload(){}, hash:'' };
globalThis.prompt = () => 'test note';
globalThis.setTimeout = (f)=>f;

const FX = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
globalThis.fetch = async () => ({ ok:true, status:200, json: async()=>({}) });

let code = js
  .replace(/async function api\(path, opts = \{\}\) \{[\s\S]*?\n\}/,
    'async function api(path){ const k=path.split("?")[0]; if(!(k in FX)) throw new Error("no fixture for "+path); return FX[k]; }')
  .replace(/^\s*const h = location\.hash.*$/m, '');
code += '\n;globalThis.__esc=escalations;globalThis.__dash=dash;globalThis.__pb=playbook;globalThis.__admin=admin;globalThis.__today=today;globalThis.__upd=update;globalThis.__chat=mountChat;globalThis.__renderAsk=renderAsk;globalThis.__HIST=ASK_HISTORY;globalThis.__S=S;globalThis.__start=start;globalThis.__accountOpen=()=>ACCOUNT_OPEN;globalThis.__tracker=tracker;';
globalThis.FX = FX;
eval(code);

__S.me = FX['/api/me'];
__S.token = 'x';
let fails = 0;
// The chat is mounted on the body, so it renders into #askOut rather than
// into #view. Seeded with a real answer shape so the bubble path is covered.
__HIST.push({ question: 'Why is BS-TRIAL-021 blocked?', answer: 'It is waiting on the customer.',
  chunks: [{source_ref:'note 12', kind:'note', author:'Nidhi', occurred_on:'2026-05-30',
            similarity:0.71, content:'They said their IT lead is away.'}],
  scope: {who:'Founder', role:'founder', accounts:60, account_filter:null} });

for (const [name, fn, el] of [['escalations', __esc, 'view'], ['dashboard', __dash, 'view'],
                              ['playbook', __pb, 'view'], ['admin', __admin, 'view'],
                              ['tracker book', () => __tracker('book'), 'view'],
                              ['tracker today', () => __tracker('today'), 'view'],
                              ['update', __upd, 'view'],
                              ['chat mount', __chat, 'chat'], ['chat messages', __renderAsk, 'askOut']]) {
  nodes[el] = mk();
  try {
    await fn();
    const out = nodes[el].innerHTML;
    const bad = out.includes('undefined') || out.includes('[object Object]') || out.includes('NaN');
    console.log(`  ${bad ? 'WARN' : 'PASS'}  ${name.padEnd(12)} rendered ${String(out.length).padStart(6)} chars${bad ? '  <-- contains undefined/NaN/[object Object]' : ''}`);
    if (bad) fails++;
  } catch (e) {
    console.log(`  FAIL  ${name.padEnd(12)} ${e.message}`);
    fails++;
  }
}

// Content assertions. Length alone would not notice the upload card going
// missing from Update, or the chat losing the input it needs.
console.log('');
const must = (label, cond) => {
  console.log(`  ${cond ? 'PASS' : 'FAIL'}  ${label}`);
  if (!cond) fails++;
};
// Rendered again here rather than reusing the loop's output, so an
// assertion failure points at the assertion and not at loop ordering.
const render = async fn => {
  nodes['view'] = mk();
  try { await fn(); } catch (e) { console.log(`  FAIL  render: ${e.message}`); fails++; }
  return nodes['view'].innerHTML;
};
const upd = await render(__upd);
must('Update carries the note box',        upd.includes('id="noteText"'));
must('Update carries the upload card',     upd.includes('id="upFile"'));
must('Update carries the account picker',  upd.includes('id="upAccount"'));
must('both write to one proposals area',   (upd.match(/id="proposals"/g) || []).length === 1);

// The Tracker holds both readings now, so the switch has to survive a
// render of either one, and Today has to arrive through it.
const book = await render(() => __tracker('book'));
const tday = await render(() => __tracker('today'));
must('the book carries the view switch',   book.includes('class="seg"'));
must('Today carries the same switch',      tday.includes('class="seg"'));
must('both are headed Tracker',            book.includes('<h2>Tracker</h2>') && tday.includes('<h2>Tracker</h2>'));
must('the book view is the one selected',  book.includes('aria-selected="true"\n          class="on"\n          onclick="tracker(\'book\')"'));
must('Today is the one selected on Today', tday.includes('onclick="tracker(\'today\')"') && tday.split('class="on"')[1]?.includes('Today'));
must('Today still counts what is on plan', tday.includes('on plan'));
must('the book still shows every flag column', book.includes('Confidence'));
must('neither carries the upload card',    !book.includes('id="upFile"') && !tday.includes('id="upFile"'));
must('today() lands on the Today reading', (await render(__today)).includes('on plan'));

const chat = nodes['chat'] ? nodes['chat'].innerHTML : '';
must('chat has an input',     chat.includes('id="askBox"'));
must('chat has a launcher',   chat.includes('id="chatFab"'));
must('chat has a panel',      chat.includes('id="chatPanel"'));
must('chat panel starts shut', chat.includes('id="chatPanel" class="hide"'));
must('chat shows the scope',  chat.includes('id="chatScope"'));

const bubbles = nodes['askOut'].innerHTML;
must('an answer renders as a bot bubble', bubbles.includes('msg bot'));
must('the question renders as a me bubble', bubbles.includes('msg me'));
must('the scope line survives in chat', bubbles.includes('Answered for'));
must('sources are collapsed, not dropped', bubbles.includes('<details>'));

// The header is the one piece of the page that is pure ordering, and
// ordering is exactly what a render that merely succeeds will not notice.
await __start();
const order = (nodes['tabs'].innerHTML.match(/data-tab="(\w+)"/g) || [])
  .map(m => m.slice(10, -1));
must(`tabs read ${order.join(' > ')}`,
     String(order) === String(['dash', 'escalations', 'tracker', 'update', 'admin']));
must('Today is not a tab of its own', !order.includes('today'));
must('the playbook is not a tab either', !order.includes('playbook'));
must('the app lands on the dashboard', __S.tab === 'dash');

// The playbook is reached from the header mark, which is a route like any
// other, so it has to carry data-tab or `go` cannot light it.
const hdr = fs.readFileSync('app/static/index.html', 'utf8');
must('the info mark routes to the playbook',
     /id="infoBtn"[\s\S]{0,80}data-tab="playbook"/.test(hdr));

const menu = nodes['accountMenu'].innerHTML;
must('the account menu holds sign out', menu.includes('signOut()'));
must('it says who you are signed in as', menu.includes(FX['/api/me'].email));
must('it names the role and the scope', menu.includes('accounts'));
must('the account menu starts shut', __accountOpen() === false);
must('there is no sign-out button in the open header',
     (hdr.split('<header>')[1].split('</header>')[0].match(/signOut\(\)/g) || []).length === 0);
must('the avatar shows initials', nodes['whoInitials'].textContent === 'F');

console.log('');
process.exit(fails ? 1 : 0);
