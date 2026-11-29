
"use strict";
(() => {
  const dialog = document.querySelector("#stay-concierge");
  const status = dialog.querySelector("#concierge-status");
  const supportState = dialog.querySelector("#concierge-support-state");
  const chat = dialog.querySelector("#concierge-messages");
  const requests = dialog.querySelector("#concierge-requests");
  const composer = dialog.querySelector(".concierge-compose");
  const message = dialog.querySelector("#concierge-message");
  const send = dialog.querySelector("[type=submit]");
  const handoff = dialog.querySelector("#concierge-handoff");
  const retry = dialog.querySelector("#concierge-retry");
  const quick = dialog.querySelector(".concierge-quick");
  let busy = false, pending = null, timer = null, loaded = false, refreshVersion = 0, previousMessages = "", previousRequests = "";
  let dialogGeneration = 0;
  const now = value => new Intl.DateTimeFormat("en-GB", {dateStyle:"medium", timeStyle:"short", timeZone:"Europe/Berlin"})
    .format(new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : value + "Z"));
  function node(tag, value, cls) {
    const result = document.createElement(tag);
    if (value) result.textContent = value;
    if (cls) result.className = cls;
    return result;
  }
  async function call(path = "", data, post = false) {
    const response = await fetch("/api/guest/support" + path, {cache:"no-store", method:post ? "POST" : "GET",
      headers:{"Content-Type":"application/json"}, body:data ? JSON.stringify(data) : undefined});
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Support is temporarily unavailable.");
    return result;
  }
  function render(state) {
    loaded = true;
    dialog.querySelector(".concierge-context").textContent = state.unit + " · " + state.arrival + " to " + state.departure
      + (state.simulated_at ? " · Simulated stay time " + now(state.simulated_at) : "");
    handoff.dataset.mode = state.support_mode;
    handoff.textContent = state.support_mode === "ai" ? "Speak to a person" :
      state.support_mode === "queued" ? "Human support requested" : "Human support is handling this";
    const supportText = state.support_mode === "queued"
      ? "Your message was received and is waiting for staff review."
      : state.support_mode === "human"
      ? "Human support is active. Your messages are shared with the operator for review." : "";
    supportState.hidden = !supportText;
    if (supportState.textContent !== supportText) supportState.textContent = supportText;
    const messagesKey = JSON.stringify(state.messages.map(item => item.id));
    const requestKey = JSON.stringify(state.requests);
    if (messagesKey !== previousMessages) {
      previousMessages = messagesKey;
      dialog.dispatchEvent(new Event("concierge:messages-replaced"));
      const bottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 90 || !chat.children.length;
      chat.replaceChildren(...state.messages.map(item => {
        const card = node("article", "", "concierge-message " + (item.role === "guest" ? "guest" : ""));
        const role = item.role === "guest" ? "You" : item.role === "human" ? "Arbio support · Human operator" :
          item.role === "safety" ? "Emergency safety guidance" : "Stay concierge";
        card.append(node("strong",role), node("time",now(item.created_at)), node("p",item.body));
        if (item.role === "assistant" || item.role === "safety") attachVoicePlayback(card, item.id);
        return card;
      }));
      if (!state.messages.length) chat.append(node("article", "Welcome to your stay. Tell me what’s happening, or ask to speak to a person.", "concierge-message"));
      if (bottom) chat.scrollTop = chat.scrollHeight;
    }
    if (requestKey !== previousRequests) {
      previousRequests = requestKey;
      requests.replaceChildren(...state.requests.map(item => {
        const card = node("article", "", "concierge-request");
        card.append(node("h3",item.title),node("p",item.reference + " · " + item.status),
          node("small","Reported " + now(item.reported_at) + " · Last update " + now(item.updated_at)),
          node("p",item.next_step));
        if (item.under_review) card.append(node("small","Human review is part of the next step."));
        if (item.can_confirm) {
          const button = node("button","Confirm fixed for my stay");
          button.addEventListener("click", () => perform(async () => {
            render(await call("/requests/" + item.reference + "/confirm", undefined, true));
            return "Your confirmation was recorded.";
          }));
          card.append(button);
        }
        return card;
      }));
      if (!state.requests.length) requests.append(node("p","There are no requests for this stay yet."));
    }
    controls();
  }
  function controls() {
    send.disabled = busy || !loaded || message.readOnly;
    retry.disabled = busy || !pending;
    retry.hidden = !pending;
    handoff.disabled = busy || !loaded || (handoff.dataset.mode && handoff.dataset.mode !== "ai");
    for (const button of quick.querySelectorAll("button")) button.disabled = busy || !loaded;
  }
  async function refresh() {
    if (busy || !dialog.open) return;
    const version = ++refreshVersion;
    try {
      const state = await call();
      if (version === refreshVersion && !busy && dialog.open) {
        render(state);
        if (!pending && status.textContent === "Loading support…") status.textContent = "";
      }
    } catch (error) {
      if (version === refreshVersion && !busy) status.textContent = error.message;
    }
  }
  async function perform(action) {
    if (busy || !loaded) return;
    busy = true;
    refreshVersion++;
    controls();
    status.textContent = "Working on your request…";
    try { status.textContent = await action(); }
    catch (error) { status.textContent = error.message + (pending ? " You can retry." : " Please try again."); }
    finally { busy = false; controls(); }
  }
  function submit(value, modality = "typed") {
    if (!value || busy || message.readOnly) return;
    if (pending?.payload.message !== value || pending.modality !== modality) {
      pending = {payload:{message:value, request_id:crypto.randomUUID()}, modality};
    }
    const submitted = pending, generation = dialogGeneration;
    perform(async () => {
      const result = await call("/messages", submitted.payload, true);
      pending = null;
      message.value = "";
      dialog.dispatchEvent(new Event("concierge:message-sent"));
      render(result.state);
      if (dialog.open && generation === dialogGeneration) {
        voiceSetup.autoplay(result.assistant_message_id, submitted.modality);
      }
      chat.scrollTop = chat.scrollHeight;
      return result.mode === "human_queue" ? "" :
        result.mode === "gemini" ? "Concierge reply received." : "Reply received · standard support mode.";
    });
  }
  dialog.addEventListener("voice:state", controls);
  function open() {
    if (dialog.open) return;
    dialog.showModal();
    status.textContent = "Loading support…";
    refresh();
    timer = setInterval(refresh, 3000);
  }
  dialog.addEventListener("close", () => { clearInterval(timer); refreshVersion++; dialogGeneration++; });
  window.addEventListener("pagehide", () => { dialogGeneration++; });
  dialog.querySelector("[data-close]").addEventListener("click", () => dialog.close());
  document.querySelectorAll("[data-concierge]").forEach(button => button.addEventListener("click", open));
  composer.addEventListener("submit", event => {
    event.preventDefault();
    submit(message.value.trim(), voiceSetup.modality());
  });
  retry.addEventListener("click", () => { if (pending) submit(pending.payload.message, pending.modality); });
  quick.querySelectorAll("button").forEach(button => button.addEventListener("click", () => submit(button.dataset.text)));
  handoff.addEventListener("click", () => perform(async () => {
    render(await call("/handoff", undefined, true));
    return "Human support was requested in this demo.";
  }));
  dialog.querySelectorAll("[data-support-tab]").forEach(button => button.addEventListener("click", () => {
    const isChat = button.dataset.supportTab === "chat";
    for (const tab of dialog.querySelectorAll("[data-support-tab]")) tab.setAttribute("aria-pressed", String(tab === button));
    chat.hidden = composer.hidden = quick.hidden = !isChat;
    requests.hidden = isChat;
    refresh();
  }));
  controls();
  if (new URLSearchParams(location.search).get("support") === "1") open();
})();
