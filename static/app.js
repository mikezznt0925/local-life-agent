const log = document.querySelector("#log");
const chips = document.querySelector("#chips");
const slotsEl = document.querySelector("#slots");
const traceEl = document.querySelector("#trace");
const metaEl = document.querySelector("#meta");
const form = document.querySelector("#composer");
const input = document.querySelector("#input");
const state = { sessionId: null, sending: false };

const script = [
  "三里屯附近，两人吃饭，人均 100，不吃辣",
  "便宜一点，人均 80",
  "第二家有团购吗",
  "改成 4 个人，300 以内",
  "是总价，怎么去",
];

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function renderChips(items) {
  chips.replaceChildren();
  (items || []).forEach((text) => {
    const button = el("button", "", text);
    button.type = "button";
    button.addEventListener("click", () => send(text));
    chips.appendChild(button);
  });
}

function addUser(text) {
  const bubble = el("article", "bubble user");
  bubble.append(el("p", "who", "你"), el("p", "text", text));
  log.appendChild(bubble);
  log.scrollTop = log.scrollHeight;
}

function addAssistant(payload) {
  const bubble = el("article", "bubble assistant");
  bubble.append(el("p", "who", "推荐助手"), el("p", "text", payload.message || ""));
  if (payload.recommendations?.length) bubble.appendChild(renderCards(payload.recommendations));
  if (payload.packages?.length) bubble.appendChild(renderPackages(payload));
  if (payload.comparison) bubble.appendChild(renderComparison(payload.comparison));
  if (payload.route) bubble.appendChild(renderRoute(payload.route));
  if (payload.rankings?.length) bubble.appendChild(renderRankings(payload.rankings));
  if (payload.notices?.length) {
    const note = el("p", "notice", payload.notices.join(" "));
    bubble.appendChild(note);
  }
  log.appendChild(bubble);
  log.scrollTop = log.scrollHeight;
  renderSlots(payload.slots);
  renderTrace(payload);
  renderChips(payload.suggestions?.length ? payload.suggestions : script);
}

function renderCards(items) {
  const wrap = el("div", "cards");
  items.forEach((item, index) => {
    const card = el("article", "card");
    card.append(el("h3", "", `${index + 1}. ${item.name}`));
    card.append(el("p", "meta-line", item.category));
    card.append(el("p", "meta-line", `${item.price_text} · ${item.rating_text}`));
    const distance = el("p", "meta-line", item.distance_text);
    card.appendChild(distance);
    card.append(el("p", "reason", item.reason));
    card.append(el("p", "limits", item.package_text || "暂无套餐"));
    const freshness = item.freshness === "needs_review" ? "价格需复核" : "信息在 24 小时内";
    card.append(el("p", "notice", `${freshness} · ${item.info_time || ""} · 来源 ${item.source}`));
    if (item.evidence_ids?.length) {
      card.append(el("p", "notice", `证据 ${item.evidence_ids.join("、")}`));
    }
    const actions = el("div", "card-actions");
    actions.appendChild(actionButton(`第${index + 1}家怎么去`, "怎么去"));
    actions.appendChild(actionButton(`第${index + 1}家有团购吗`, "看套餐"));
    card.appendChild(actions);
    wrap.appendChild(card);
  });
  if (items.length >= 2) {
    const actions = el("div", "card-actions");
    actions.appendChild(actionButton("比较前两家", "比较前两家"));
    actions.appendChild(actionButton("换几家", "换几家"));
    wrap.appendChild(actions);
  }
  return wrap;
}

function actionButton(message, label) {
  const button = el("button", "", label);
  button.type = "button";
  button.addEventListener("click", () => send(message));
  return button;
}

function renderPackages(payload) {
  const wrap = el("div", "cards");
  if (payload.focus_store) {
    wrap.append(el("p", "meta-line", `${payload.focus_store.name} · ${payload.focus_store.address}`));
  }
  payload.packages.forEach((item) => {
    const card = el("article", "card");
    card.append(el("h3", "", item.name));
    card.append(el("p", "meta-line", `${item.price_text} · ${item.party_text}`));
    card.append(el("p", "limits", (item.limits || []).join("；")));
    card.append(el("p", "notice", "购买链接未接入授权渠道"));
    wrap.appendChild(card);
  });
  return wrap;
}

function renderComparison(comparison) {
  const wrap = el("div", "cards");
  comparison.stores.forEach((store) => {
    const card = el("article", "compare");
    card.append(el("h3", "", store.name));
    card.append(el("p", "meta-line", store.price_text));
    (store.ratings || []).forEach((rating) => {
      card.append(el("p", "meta-line", `${rating.platform} ${rating.rating_value}/${rating.rating_scale} · ${rating.review_count} 条`));
    });
    Object.entries(store.aspects || {}).forEach(([name, aspect]) => {
      card.append(el("p", "reason", `${name}：${aspect.text}（${aspect.platform}，${aspect.review_count} 条）`));
    });
    wrap.appendChild(card);
  });
  return wrap;
}

function renderRoute(route) {
  const card = el("article", "route");
  card.append(el("h3", "", `${route.origin_name} → ${route.destination_name}`));
  card.append(el("p", "meta-line", route.destination_address));
  card.append(el("p", "reason", `直线距离 ${route.straight_line_m} 米。${route.duration_note}`));
  if (route.nav_url) {
    const link = el("a", "", "打开地图坐标点");
    link.href = route.nav_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    card.appendChild(link);
  }
  return card;
}

function renderRankings(rankings) {
  const wrap = el("div", "cards");
  rankings.forEach((item) => {
    const card = el("article", "rank");
    card.append(el("h3", "", item.title));
    const stamp = item.published_at ? `发布 ${item.published_at}` : "时效未知";
    card.append(el("p", "meta-line", `${item.source_name} · ${stamp} · 抓取 ${item.captured_at}`));
    (item.stores || []).forEach((store) => card.append(el("p", "reason", `${store.name} · ${store.business_area}`)));
    wrap.appendChild(card);
  });
  return wrap;
}

function labelList(items) {
  const names = { spicy: "不吃辣", seafood: "不吃海鲜", kid: "带小孩", date: "约会" };
  return (items || []).map((item) => names[item] || item).join("、");
}

function renderSlots(slots) {
  if (!slots) return;
  const rows = [
    ["城市", slots.city],
    ["位置", slots.location],
    ["范围", slots.radius_m ? `${slots.radius_m} 米` : null],
    ["类别", slots.category === "dining" ? "餐饮" : slots.category === "entertainment" ? "休闲娱乐" : slots.subcategory],
    ["细分", slots.subcategory],
    ["人数", slots.people],
    ["预算", slots.budget_value ? `${slots.budget_type === "total" ? "总价" : slots.budget_type === "per_person" ? "人均" : "口径待确认"} ${slots.budget_value} 元` : null],
    ["忌口", labelList(slots.exclusions)],
    ["偏好", labelList(slots.preferences)],
  ].filter((row) => row[1]);
  slotsEl.replaceChildren();
  if (!rows.length) {
    slotsEl.textContent = "还没有条件";
    return;
  }
  rows.forEach(([name, value]) => {
    const row = el("div", "slot");
    row.append(el("span", "", name), el("b", "", String(value)));
    slotsEl.appendChild(row);
  });
}

function renderTrace(payload) {
  traceEl.replaceChildren();
  const rows = [
    ["状态", payload.status],
    ["意图", payload.intent],
    ["trace", payload.trace_id],
    ["列表版本", payload.list_version],
  ];
  rows.forEach(([name, value]) => {
    if (value == null || value === "") return;
    const row = el("div", "slot");
    row.append(el("span", "", name), el("b", "", String(value)));
    traceEl.appendChild(row);
  });
}

async function boot() {
  const response = await fetch("/api/session", { method: "POST" });
  const data = await response.json();
  state.sessionId = data.session_id;
  metaEl.textContent = `餐饮 ${data.meta.dining} 家 · 休闲 ${data.meta.entertainment} 家 · 套餐 ${data.meta.packages} 个 · FAQ ${data.meta.faqs} 条 · ${data.meta.version}`;
  addAssistant({ message: data.welcome, suggestions: script, status: "ok", intent: "greeting" });
}

async function send(text) {
  const message = (text || input.value).trim();
  if (!message || state.sending) return;
  state.sending = true;
  input.value = "";
  addUser(message);
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: state.sessionId, message }),
    });
    const data = await response.json();
    if (!response.ok) {
      addAssistant({ message: "这次没有完成，请换个说法再试。", status: "error" });
    } else {
      addAssistant(data);
    }
  } catch (error) {
    addAssistant({ message: "服务暂时没有连上。", status: "error" });
  } finally {
    state.sending = false;
    input.focus();
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  send();
});

document.querySelector("#reset").addEventListener("click", async () => {
  if (!state.sessionId) return;
  const response = await fetch(`/api/session/${state.sessionId}/reset`, { method: "POST" });
  const data = await response.json();
  log.replaceChildren();
  slotsEl.textContent = "还没有条件";
  traceEl.textContent = "会话已清空";
  addAssistant({ message: data.welcome, suggestions: script, status: "ok", intent: "reset" });
});

boot();
