// 화면은 API 만 호출한다. 서버에서 온 글자는 전부 textContent 로만 넣는다(innerHTML 금지).
// 토큰과 대화는 메모리에만 둔다. 새로고침하면 다시 로그인한다.
const $ = (id) => document.getElementById(id);
let state = null;

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
const badge = (dept, level) => el("span", { className: `badge l${level}`, textContent: `${dept} · ${level}` });

function send(method, path, body, token) {
  const headers = {};
  if (body) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  return fetch(path, { method, headers, body: body && JSON.stringify(body) });
}

function signOut(notice = "") {
  state = null;
  for (const id of ["messages", "chats", "docs", "source", "admin", "perm", "who"]) $(id).replaceChildren();
  $("question").value = "";
  $("notice").textContent = notice;
  $("app").hidden = true;
  $("login").hidden = false;
}

// 갱신 토큰은 한 번만 쓸 수 있다. 동시에 두 번 보내면 서버가 세션을 폐기하므로 요청 하나를 같이 기다린다.
function renew(s) {
  s.renewing ??= send("POST", "/refresh", { refresh_token: s.tokens.refresh_token })
    .then(async (r) => { if (r.ok) s.tokens = await r.json(); return r.ok; })
    .finally(() => { s.renewing = null; });
  return s.renewing;
}

// 로그아웃했거나 다른 계정으로 바뀐 뒤 늦게 도착한 응답은 버린다(예외로 흐름을 끊는다).
class Stale extends Error {}

async function api(method, path, body) {
  const s = state;
  let response = await send(method, path, body, s.tokens.access_token);
  if (response.status === 401 && s === state) {
    if (await renew(s)) response = await send(method, path, body, s.tokens.access_token);
    if (response.status === 401 && s === state) signOut("로그인이 만료됐거나 계정 상태가 바뀌었습니다.");
  }
  const data = await response.json().catch(() => ({ detail: `서버 오류(${response.status})` }));
  if (s !== state) throw new Stale();
  return { ok: response.ok, status: response.status, data };
}

async function refreshMe() {
  const { ok, data } = await api("GET", "/me");
  if (!ok) return;
  state.first ??= data;
  const changed = data.dept !== state.first.dept || data.level !== state.first.level;
  $("perm").className = changed ? "perm changed" : "perm";
  $("perm").replaceChildren("지금 DB 권한", badge(data.dept, data.level), changed ? "≠" : "=",
    "로그인할 때 권한", badge(state.first.dept, state.first.level));
  $("who").textContent = data.username;
  $("docs").replaceChildren(...data.documents.map((title) => el("li", { textContent: title })));
  $("admin-button").hidden = !data.is_admin;
  if (!data.is_admin) showAdmin(false);
}

// ── 대화 ──
function renderChats() {
  $("chats").replaceChildren(...state.chats.filter((c) => c.messages.length).map((chat) => {
    const button = el("button", { textContent: chat.messages[0].question, onclick: () => openChat(chat) });
    button.setAttribute("aria-current", chat === state.chat);
    return el("li", {}, button);
  }));
}

function openChat(chat) {
  state.chat = chat;
  $("source").replaceChildren();
  showAdmin(false);
  renderChats();
  renderMessages();
}

// 화면을 그릴 때마다 출처 권한을 다시 확인한다. 하나라도 못 보면 답변 본문까지 가린다.
async function renderMessages() {
  const chat = state.chat;
  const ids = [...new Set(chat.messages.flatMap((m) => m.sources.map((s) => s.chunk_id)))].slice(-100);
  const allowed = new Set(ids.length ? (await api("POST", "/access-check", { chunk_ids: ids })).data.allowed : []);
  if (chat !== state.chat) return;
  if (state.shown && !allowed.has(state.shown) && ids.includes(state.shown)) $("source").replaceChildren();
  $("messages").replaceChildren(...chat.messages.flatMap((message) => [
    el("div", { className: "question", textContent: message.question }),
    answerCard(message, allowed),
  ]));
  $("messages").scrollTop = $("messages").scrollHeight;
}

function answerCard(message, allowed) {
  const card = el("div", { className: "card answer" });
  const hidden = message.pending ? "문서를 찾고 답변을 만드는 중..."
    : message.sources.some((s) => !allowed.has(s.chunk_id)) ? "권한이 바뀌어 이 답변은 가렸습니다." : "";
  if (hidden) {
    card.append(hidden);
    return card;
  }
  // [1], [2, 3] 같은 근거 번호를 눌러 원문을 열 수 있게 한다
  const text = el("p");
  message.answer.split(/(\[\d+(?:\s*,\s*\d+)*\])/).forEach((part, i) => {
    if (i % 2 === 0) return text.append(part);
    for (const n of part.match(/\d+/g)) {
      const source = message.sources[n - 1];
      text.append(source ? el("button", { type: "button", className: "link", textContent: `[${n}]`, onclick: () => showSource(source.chunk_id) }) : `[${n}]`);
    }
  });
  card.append(text);
  if (message.sources.length) {
    const label = message.grounded ? `답변에 쓴 자료 ${message.sources.length}개` : `검색된 자료 ${message.sources.length}개 (답할 근거로는 부족)`;
    card.append(el("div", { className: "muted", textContent: label }), el("ul", { className: "sources" },
      ...message.sources.map((s, i) => el("li", {}, badge(s.dept, s.level), el("button", {
        type: "button", className: "link", onclick: () => showSource(s.chunk_id),
        textContent: `[${i + 1}] ${s.title} / ${s.section}${s.cited ? " · 인용됨" : ""}`,
      })))));
  }
  return card;
}

async function showSource(id) {
  const { ok, data } = await api("GET", `/chunks/${id}`);
  state.shown = id;
  if (!ok) {
    $("source").replaceChildren(el("p", { className: "notice", textContent: data.detail }));
    return renderMessages();
  }
  const rows = [["문서", data.title], ["등급", badge(data.dept, data.level)], ["위치", `${data.position}번째 조각, ${data.section}`]];
  $("source").replaceChildren(el("div", { className: "card" },
    el("dl", {}, ...rows.flatMap(([k, v]) => [el("dt", { textContent: k }), el("dd", {}, v)])),
    el("p", { className: "quote", textContent: data.text })));
}

$("ask").onsubmit = async (event) => {
  event.preventDefault();
  const question = $("question").value.trim();
  if (!question || state.busy) return;
  const s = state, chat = s.chat;
  const message = { question, sources: [], pending: true };
  s.busy = true;
  $("question").value = "";
  chat.messages.push(message);
  renderChats();
  try {
    await renderMessages();
    const { ok, data } = await api("POST", "/ask", { question });
    Object.assign(message, ok ? data : { answer: typeof data.detail === "string" ? data.detail : "요청에 실패했습니다.", sources: [] });
    message.pending = false;
    await refreshMe();
    if (chat === s.chat) await renderMessages();
  } catch (error) {
    if (error instanceof Stale) return;
    Object.assign(message, { pending: false, answer: "서버에 연결할 수 없습니다.", sources: [] });
    await renderMessages();
  } finally {
    s.busy = false;
  }
};

// ── 관리자 ──
function showAdmin(on) {
  $("admin").hidden = !on;
  $("chat").hidden = on;
  document.querySelector("aside").hidden = on;
  $("admin-button").textContent = on ? "질문 화면" : "관리자";
}

async function save(path, body) {
  const { ok, data } = await api("PATCH", path, body);
  await refreshMe();
  await renderAdmin(ok ? "" : data.detail);
}

function levels(label, value, path, lowest = 1) {
  const group = el("span", { className: "levels", role: "group", ariaLabel: label });
  for (let n = lowest; n <= 3; n++) {
    const button = el("button", { type: "button", textContent: n, onclick: () => save(path, { level: n }) });
    button.setAttribute("aria-pressed", n === value);
    group.append(button);
  }
  return group;
}

const table = (head, rows) => el("table", {},
  el("thead", {}, el("tr", {}, ...head.map((h) => el("th", { textContent: h })))),
  el("tbody", {}, ...rows.map((cells) => el("tr", {}, ...cells.map((c) => el("td", {}, c))))));

async function renderAdmin(error = "") {
  const [users, documents, audit] = await Promise.all(
    ["/admin/users", "/admin/documents", "/admin/audit"].map((path) => api("GET", path)));
  if (!users.ok || !documents.ok || !audit.ok) return $("admin").replaceChildren("관리자 정보를 불러오지 못했습니다.");
  const open = new Set([...$("admin").querySelectorAll("details[open]")].map((d) => d.dataset.id));
  const userRows = users.data.map((user) => {
    const dept = el("select", { ariaLabel: `${user.username} 부서`, onchange: () => save(`/admin/users/${user.id}`, { dept: dept.value }) },
      ...["common", "hr", "finance", "dev"].map((d) => el("option", { textContent: d, selected: d === user.dept })));
    const active = el("input", { type: "checkbox", checked: !!user.active, ariaLabel: `${user.username} 사용`,
      disabled: user.username === state.first.username, onchange: () => save(`/admin/users/${user.id}`, { active: active.checked }) });
    return [user.username, dept, levels(`${user.username} 등급`, user.level, `/admin/users/${user.id}`), active];
  });
  const docs = documents.data.map((doc) => {
    const row = (name, control) => el("div", { className: "row" }, el("span", { textContent: name }), control);
    const box = el("details", { open: open.has(String(doc.id)) },
      el("summary", { textContent: `${doc.title} · ${doc.dept} · 문서 등급 ${doc.level}` }),
      row("문서 전체", levels(`${doc.title} 등급`, doc.level, `/admin/documents/${doc.id}`)),
      ...doc.chunks.map((c) => row(c.section, levels(`${c.section} 등급`, c.level, `/admin/chunks/${c.id}`, doc.level))));
    box.dataset.id = doc.id;
    return box;
  });
  $("admin").replaceChildren(
    el("p", { className: "notice", textContent: error }),
    el("h2", { textContent: "사용자" }), table(["아이디", "부서", "등급", "사용"], userRows),
    el("h2", { textContent: "문서·청크 보안등급" }), ...docs,
    el("h2", { textContent: "감사 로그 (최근 200건)" }),
    table(["시각", "사용자", "이벤트", "내용"], audit.data.map((a) => [a.ts, a.username ?? "", a.event, a.detail])));
}

// ── 시작 ──
$("login").onsubmit = async (event) => {
  event.preventDefault();
  const form = event.target;
  try {
    const response = await send("POST", "/login", Object.fromEntries(new FormData(form)));
    if (!response.ok) return void ($("notice").textContent = "아이디 또는 비밀번호가 올바르지 않거나 정지된 계정입니다.");
    const chat = { messages: [] };
    state = { tokens: await response.json(), chats: [chat], chat };
    form.reset();
    form.hidden = true;
    $("app").hidden = false;
    showAdmin(false);
    await refreshMe();
  } catch (error) {
    if (!(error instanceof Stale)) $("notice").textContent = "서버에 연결할 수 없습니다.";
  }
};

$("new-chat").onclick = () => {
  if (state.chat.messages.length) state.chats.unshift({ messages: [] });
  openChat(state.chats[0]);
};
$("admin-button").onclick = () => {
  const on = $("admin").hidden;
  showAdmin(on);
  if (on) renderAdmin();
  else { $("source").replaceChildren(); renderMessages(); }
};
$("logout").onclick = async () => {
  await api("POST", "/logout");
  signOut();
};
// 다른 창에서 권한이 바뀌었을 수 있으니 돌아오면 다시 확인한다
window.onfocus = async () => {
  if (!state) return;
  await refreshMe();
  await renderMessages();
};
window.addEventListener("unhandledrejection", (e) => { if (e.reason instanceof Stale) e.preventDefault(); });
