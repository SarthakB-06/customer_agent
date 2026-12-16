// No framework, no build step: plain fetch + DOM. Everything that could contain
// user- or model-generated text goes through textContent or the tiny markdown
// renderer below (which only escapes+bolds — it never uses innerHTML on raw text),
// so a reply that contains "<script>" cannot execute anything.

const state = {
  token: null,
  name: null,
  email: null,
};

const SAMPLE_PROMPTS = [
  "Where is my order?",
  "I'd like a refund for my last order",
  "What's your return policy?",
];

const el = (id) => document.getElementById(id);

function show(screenId) {
  for (const s of document.querySelectorAll(".screen")) {
    s.hidden = s.id !== screenId;
  }
}

// Minimal, safe markdown: escapes everything, then turns **bold** into <strong>.
// Never passes raw model/user text into innerHTML directly.
function renderInline(text) {
  const escaped = text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
  return escaped.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
}

function addBubble({ role, text, pending = false, escalated = false, tickets = [], tools = [] }) {
  const wrap = document.createElement("div");
  wrap.className = `bubble ${role}` + (pending ? " pending" : "");
  const textEl = document.createElement("div");
  textEl.innerHTML = renderInline(text); // safe: renderInline escapes first
  wrap.appendChild(textEl);

  if (escalated || tickets.length || tools.length) {
    const meta = document.createElement("div");
    meta.className = "meta-row";
    if (escalated) {
      const chip = document.createElement("span");
      chip.className = "chip escalated";
      chip.textContent = "Escalated to a human";
      meta.appendChild(chip);
    }
    for (const t of tickets) {
      const chip = document.createElement("span");
      chip.className = "chip ticket";
      chip.textContent = `Ticket ${t}`;
      meta.appendChild(chip);
    }
    for (const tool of tools) {
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = tool;
      meta.appendChild(chip);
    }
    wrap.appendChild(meta);
  }

  el("messages").appendChild(wrap);
  el("messages").scrollTop = el("messages").scrollHeight;
  return wrap;
}

async function loadDemoCustomers() {
  const select = el("customer-select");
  try {
    const res = await fetch("/demo/customers");
    if (!res.ok) throw new Error("not available");
    const customers = await res.json();
    select.innerHTML = '<option value="">— choose a demo customer —</option>';
    for (const c of customers) {
      const opt = document.createElement("option");
      opt.value = c.email;
      opt.textContent = `${c.name} (${c.email})`;
      select.appendChild(opt);
    }
  } catch {
    select.innerHTML = '<option value="">Demo list unavailable — enter an email below</option>';
  }
}

async function login(email) {
  const errEl = el("login-error");
  errEl.hidden = true;
  const res = await fetch("/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    errEl.textContent = body.detail || "Sign-in failed.";
    errEl.hidden = false;
    return;
  }
  const data = await res.json();
  state.token = data.token;
  state.name = data.name;
  state.email = data.email;

  el("customer-name").textContent = data.name;
  el("customer-email").textContent = data.email;
  el("messages").innerHTML = "";
  renderSamples();
  show("chat-screen");
  el("chat-input").focus();
}

function renderSamples() {
  const box = el("samples");
  box.innerHTML = "";
  for (const prompt of SAMPLE_PROMPTS) {
    const btn = document.createElement("button");
    btn.className = "sample-btn";
    btn.type = "button";
    btn.textContent = prompt;
    btn.addEventListener("click", () => sendMessage(prompt));
    box.appendChild(btn);
  }
}

async function sendMessage(text) {
  if (!text.trim()) return;
  addBubble({ role: "human", text });
  const pendingBubble = addBubble({ role: "ai", text: "…", pending: true });

  try {
    const res = await fetch("/chat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${state.token}`,
      },
      body: JSON.stringify({ message: text }),
    });

    pendingBubble.remove();

    if (res.status === 401) {
      show("login-screen");
      return;
    }
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      addBubble({ role: "ai", text: body.detail || "Something went wrong. Please try again." });
      return;
    }

    const data = await res.json();
    addBubble({
      role: "ai",
      text: data.reply,
      escalated: data.escalated,
      tickets: data.tickets,
      tools: data.tools,
    });
  } catch {
    pendingBubble.remove();
    addBubble({ role: "ai", text: "Network error — please try again." });
  }
}

function logout() {
  if (state.token) {
    fetch("/logout", {
      method: "POST",
      headers: { Authorization: `Bearer ${state.token}` },
    }).catch(() => {});
  }
  state.token = null;
  show("login-screen");
}

el("login-btn").addEventListener("click", () => {
  const picked = el("customer-select").value;
  const typed = el("email-input").value.trim();
  const email = typed || picked;
  if (!email) {
    el("login-error").textContent = "Pick a demo customer or enter an email.";
    el("login-error").hidden = false;
    return;
  }
  login(email);
});

el("customer-select").addEventListener("change", (e) => {
  if (e.target.value) el("email-input").value = "";
});

el("chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = el("chat-input");
  const text = input.value;
  input.value = "";
  sendMessage(text);
});

el("logout-btn").addEventListener("click", logout);

loadDemoCustomers();