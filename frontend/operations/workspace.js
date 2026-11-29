
"use strict";
const inboxRoot = "/api/support/inbox";
let inboxRows = [], selectedThread = null, selectedState = null, replyPending = null;
let inboxBusy = false, inboxGeneration = 0, threadKey = "", briefRequest = 0;
const inboxStatus = byId("inbox-status");
const draft = byId("inbox-draft");
const inboxComposer = byId("inbox-compose");
const inboxBrief = byId("inbox-brief");
const inboxDecision = byId("inbox-copilot");
const statusLabel = mode => ({ai:"Concierge", queued:"Needs human support", human:"Human-owned"})[mode];
const stamp = value => new Date(/(?:[zZ]|[+-]\d{2}:\d{2})$/.test(value) ? value : value + "Z").toLocaleString("en-GB", {
  dateStyle:"medium", timeStyle:"short", timeZone:"Europe/Berlin"
});

function renderInbox() {
  const query = byId("inbox-search").value.trim().toLowerCase();
  const filter = byId("inbox-filter").value;
  const rows = inboxRows.filter(row => (!filter || row.mode === filter)
    && [row.unit,row.reservation_reference,row.preview].some(value => value.toLowerCase().includes(query)));
  const listBox = byId("inbox-list");
  if (!rows.length) return state(listBox, query || filter ? "No conversations match these filters." : "No guest conversations yet.");
  listBox.replaceChildren(...rows.map(row => {
    const article = element("article", "", row.id === selectedThread ? "selected" : "");
    const button = element("button", row.unit, "thread");
    button.type = "button";
    button.setAttribute("aria-pressed", String(row.id === selectedThread));
    button.addEventListener("click", () => chooseThread(row.id));
    article.append(button, element("div", row.reservation_reference, "event-meta"),
      tags([statusLabel(row.mode), row.mode === "queued" ? "high" : ""],
        [readable(row.priority),row.priority],[countLabel(row.active_count,"issue")]),
      element("p",row.preview));
    return article;
  }));
}
async function refreshInbox() {
  if (inboxBusy) return;
  try {
    const rows = await json(inboxRoot);
    if (JSON.stringify(rows) !== JSON.stringify(inboxRows) || !inboxRows.length) {
      inboxRows = rows;
      renderInbox();
    }
    if (selectedThread !== null) await refreshThread(selectedThread);
  } catch (error) {
    inboxStatus.textContent = error.message;
  }
}
function chooseThread(id) {
  if (inboxBusy) return;
  selectedThread = id;
  selectedState = null;
  inboxGeneration++;
  threadKey = "";
  draft.value = "";
  replyPending = null;
  inboxComposer.hidden = true;
  inboxDecision.disabled = true;
  inboxStatus.textContent = "";
  state(byId("inbox-messages"),"Loading conversation…");
  state(inboxBrief,"Loading grounded context…");
  renderInbox();
  refreshThread(id);
}
async function refreshThread(id) {
  const generation = inboxGeneration;
  try {
    const data = await json(inboxRoot + "/" + id);
    if (generation !== inboxGeneration || selectedThread !== id) return;
    selectedState = data;
    const key = JSON.stringify([data.item,data.conversation.messages.map(row => row.id),data.incident_titles]);
    if (key === threadKey) return;
    threadKey = key;
    const head = byId("inbox-head"), item = data.item;
    head.replaceChildren(element("h3",item.unit),
      element("p", `${item.reservation_reference} · ${data.arrival} to ${data.departure}`),
      tags([statusLabel(item.mode),item.mode === "queued" ? "high" : "source"],[item.owner || "Guest Communication"]));
    if (item.reason) head.append(element("p",item.reason));
    if (data.incident_titles.length) head.append(element("p","Related incidents · " + data.incident_titles.join(", ")));
    if (item.mode !== "ai") {
      const control = element("button", item.mode === "queued" ? "Accept conversation" : "Return to concierge");
      control.type = "button";
      control.addEventListener("click", () => changeOwnership(item.mode === "queued" ? "accept" : "return", control));
      head.append(control);
    }
    const box = byId("inbox-messages");
    const bottom = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
    box.replaceChildren(...data.conversation.messages.map(message => {
      const card = element("article","",message.role);
      card.append(element("strong",message.role === "human" ? "Human operator" :
        message.role === "assistant" ? "Concierge" : readable(message.role)),
        element("time",stamp(message.created_at)), element("p",message.body));
      return card;
    }));
    if (bottom) box.scrollTop = box.scrollHeight;
    inboxComposer.hidden = item.mode !== "human";
    const copy = inboxBrief.querySelector("[data-draft-copy]");
    if (copy) copy.disabled = item.mode !== "human";
    inboxDecision.disabled = false;
    loadBrief(false);
  } catch (error) { if (generation === inboxGeneration) inboxStatus.textContent = error.message; }
}
async function changeOwnership(action, control) {
  if (inboxBusy) return;
  inboxBusy = true;
  control.disabled = true;
  const id = selectedThread;
  try {
    await writeJson(`${inboxRoot}/${id}/ownership/${action}`,"POST",{});
    inboxStatus.textContent = action === "accept" ? "You own this demo conversation." : "Concierge control restored.";
    await refreshThread(id);
  } catch (error) { inboxStatus.textContent = error.message; }
  finally { inboxBusy = false; control.disabled = false; refreshInbox(); }
}
inboxComposer.addEventListener("submit", async event => {
  event.preventDefault();
  if (inboxBusy) return;
  const message = draft.value.trim(), id = selectedThread;
  if (!message) return;
  if (replyPending?.message !== message || replyPending?.id !== id) {
    replyPending = {message,id,request_id:crypto.randomUUID()};
  }
  inboxBusy = true;
  const button = inboxComposer.querySelector("button");
  button.disabled = true;
  inboxStatus.textContent = "Saving human reply…";
  try {
    await writeJson(`${inboxRoot}/${id}/reply`,"POST",{message,request_id:replyPending.request_id});
    draft.value = ""; replyPending = null;
    inboxStatus.textContent = "Human reply saved in the guest conversation.";
    await refreshThread(id);
  } catch (error) { inboxStatus.textContent = error.message; }
  finally { inboxBusy = false; button.disabled = false; refreshInbox(); }
});
function renderProposals(result, id) {
  const pending = result.issue_proposals.filter(item => item.status === "pending");
  const reviewed = result.issue_proposals.filter(item => ["accepted", "dismissed"].includes(item.status));
  const linked = result.issue_proposals.filter(item => item.status === "existing");
  for (const [heading, proposals] of [
    ["New issues detected", pending], ["Previously reviewed issues", reviewed], ["Updates to existing requests", linked]
  ]) {
    if (!proposals.length) continue;
    inboxBrief.append(element("h3", heading));
    for (const proposal of proposals) {
      const card = element("article");
      card.append(element("h4", proposal.title),
        tags([readable(proposal.status)], [readable(proposal.priority), proposal.priority], [readable(proposal.team)]),
        element("p", proposal.ticket_reference || (proposal.status === "dismissed"
          ? "Guest report · dismissed by staff" : "Guest report · awaiting staff decision")),
        element("p", proposal.next_action),
        element("p", `${proposal.source.id} · ${proposal.source.provenance}`, "event-meta"));
      const history = element("details");
      history.open = proposal.status === "pending";
      history.append(element("summary", `Guest evidence (${proposal.evidence.length})`));
      for (const row of proposal.evidence) {
        history.append(element("p", `${readable(row.intent)} · “${row.excerpt}”`));
        if (row.urgency) history.append(element("p", row.urgency));
        if (row.discrepancy) history.append(element("p", row.discrepancy));
      }
      card.append(history);
      if (proposal.status === "pending") {
        const ownsThread = selectedState?.item.mode === "human";
        if (!ownsThread) card.append(element("p", "Accept the conversation to review this proposal."));
        for (const [action, label] of [["create", "Create request"], ["dismiss", "Dismiss proposal"]]) {
          const control = element("button", label);
          control.type = "button";
          control.disabled = !ownsThread || (action === "create" && !proposal.can_create);
          control.addEventListener("click", async () => {
            if (inboxBusy || selectedThread !== id) return;
            inboxBusy = true;
            control.disabled = true;
            try {
              const update = await writeJson(`${inboxRoot}/${id}/proposals/${proposal.id}/${action}`, "POST", {});
              inboxStatus.textContent = update.ticket_reference
                ? `Request ${update.ticket_reference} recorded.` : "Proposal dismissed.";
              await refreshThread(id);
            } catch (error) {
              inboxStatus.textContent = error.message;
            } finally {
              inboxBusy = false;
              control.disabled = false;
            }
          });
          card.append(control);
        }
      }
      inboxBrief.append(card);
    }
  }
}

async function loadBrief(live) {
  if (!selectedThread) return;
  const id = selectedThread, generation = inboxGeneration;
  const version = ++briefRequest;
  inboxDecision.disabled = true;
  try {
    const result = await json(`${inboxRoot}/${id}/copilot?use_gemini=${live}`);
    if (generation !== inboxGeneration || version !== briefRequest || id !== selectedThread) return;
    inboxBrief.replaceChildren(tags([result.mode === "gemini" ? "Live Gemini" : "Deterministic",result.mode === "gemini" ? "source" : ""]),
      element("h3","Verified conversation"),element("p",result.summary),
      list("Recorded actions",result.completed_actions.length ? result.completed_actions.map(readable) : ["No actions recorded"]),
      element("h3","Suggested next step"),element("p",result.recommended_next_action),
      list("Information to confirm",result.missing_information),
      element("h3","Reply draft"),element("p",result.suggested_reply));
    for (const [heading, items] of [
      ["Guest-reported improvement", result.reported_resolutions],
      ["Verified resolutions", result.verified_resolutions],
      ["Response targets", result.response_targets.map(value => value.replace(/\d{4}-\d\d-\d\dT[\d:.]+Z/, stamp))],
      ["Required approvals", result.required_approvals]
    ]) {
      if (items.length) inboxBrief.append(list(heading, items));
    }
    const copy = element("button","Use reply draft");
    copy.type = "button";
    copy.disabled = selectedState?.item.mode !== "human";
    copy.addEventListener("click", () => {
      if (selectedState?.item.mode !== "human") return;
      if (draft.value.trim()) { inboxStatus.textContent = "Clear your current draft before copying a suggestion."; return; }
      draft.value = result.suggested_reply;
      draft.focus();
    });
    copy.dataset.draftCopy = "";
    inboxBrief.append(copy);
    for (const operational of result.operational_cases || []) {
      const button = element("button", `Review ${operational.reference} · ${readable(operational.issue_type)}`);
      button.type = "button";
      button.addEventListener("click", () => openOperationalCase(operational.id));
      inboxBrief.append(button);
      const research = operational.evidence.filter(item => item.kind === "external_research").at(-1);
      if (research) {
        const note = element("article");
        note.append(element("strong", "Public evidence · verify before relying on it"));
        for (const source of research.data.sources) {
          const link = element("a", source.title);
          link.href = source.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          const line = element("p");
          line.append(link);
          note.append(line);
        }
        inboxBrief.append(note);
      }
    }
    renderProposals(result, id);
    for (const ticket of result.active_tickets) {
      const work = element("article");
      const inspect = element("button","Inspect " + ticket.reference);
      inspect.type = "button";
      inspect.addEventListener("click", () => { selectedTicket = ticket.id; showPane("tickets"); });
      work.append(element("h3",ticketLabel(ticket)),element("p",`${ticket.assigned_team || "Unassigned"} · ${ticket.owner}`),inspect);
      inboxBrief.append(work);
    }
    if (result.escalation_reasons.length) inboxBrief.append(list("Escalation reasons",result.escalation_reasons));
    if (result.model_inference) inboxBrief.append(element("p",result.model_inference));
    for (const source of result.knowledge) {
      const card = element("article");
      card.append(element("h3",source.title),element("p",source.provenance),element("p",source.summary));
      if (source.id.startsWith("rule-")) {
        const review = element("button","Review playbook rule");
        review.type = "button";
        review.addEventListener("click", () => {
          showPane("playbook");
          byId("search").value = source.title;
          byId("search").dispatchEvent(new Event("input"));
        });
        card.append(review);
      }
      inboxBrief.append(card);
    }
  } catch (error) { if (generation === inboxGeneration && version === briefRequest) state(inboxBrief,error.message,true); }
  finally { if (generation === inboxGeneration && version === briefRequest) inboxDecision.disabled = false; }
}
inboxDecision.addEventListener("click", () => loadBrief(true));
byId("inbox-search").addEventListener("input", renderInbox);
byId("inbox-filter").addEventListener("change", renderInbox);
for (const key of ["status","priority"]) byId("ticket-filter-" + key).addEventListener("change", () => refreshTickets(false));
setInterval(() => {
  if (byId("pane-inbox").hidden || document.hidden) return;
  refreshInbox();
  const button = inboxBrief.querySelector("[data-draft-copy]");
  if (button) button.disabled = selectedState?.item.mode !== "human";
}, 3000);

async function refreshAttention() {
  try {
    const [overview, activity] = await Promise.all([json("/api/support/overview"), json("/api/audit?limit=5")]);
    const metrics = {urgent_tickets:"Urgent tickets",queued_conversations:"Awaiting human support",due_reviews:"Queued response targets due"};
    byId("attention-metrics").replaceChildren(...Object.entries(metrics).map(([key,label]) => {
      const metric = element("div","","metric");
      metric.append(element("strong",String(overview[key])),element("span",label));
      return metric;
    }));
    const waiting = byId("overview-attention");
    if (!overview.conversations.length) state(waiting,"No conversations are waiting for human support.");
    else waiting.replaceChildren(...overview.conversations.map(row => {
      const card = element("article");
      const open = element("button","Open conversation");
      open.type = "button";
      open.addEventListener("click", () => { showPane("inbox"); chooseThread(row.id); });
      card.append(element("h3",row.unit),element("p",row.reason),open);
      return card;
    }));
    const activityBox = byId("overview-activity");
    if (activity.length) activityBox.replaceChildren(...activity.map(eventRow));
    else state(activityBox,"No operational activity yet.");
  } catch (error) { state(byId("overview-attention"),error.message,true); }
}
const destination = location.hash.slice(1);
if (consolePanes.includes(destination)) showPane(destination);
else refreshAttention();
