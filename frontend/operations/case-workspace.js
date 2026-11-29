"use strict";

const caseRoot = "/api/operations/cases";
let selectedOperationalCase = null;
let caseGeneration = 0;

function openOperationalCase(id) {
  selectedOperationalCase = id;
  showPane("cases");
}

async function loadCases(background = false) {
  const generation = ++caseGeneration;
  const queue = byId("case-list"), details = byId("case-detail");
  if (!background) state(queue, "Loading cases…");
  try {
    const rows = await json(caseRoot);
    if (generation !== caseGeneration) return;
    const key = JSON.stringify([selectedOperationalCase, rows]);
    if (background && queue.dataset.key === key) return;
    queue.dataset.key = key;
    if (!rows.length) {
      state(queue, "No cases recorded yet. Start with a guest report.");
      return;
    }
    queue.replaceChildren(...rows.map(row => {
      const item = element("article");
      const control = element("button", `${row.reference} · ${readable(row.issue_type)}`);
      control.type = "button";
      control.setAttribute("aria-pressed", String(row.id === selectedOperationalCase));
      control.addEventListener("click", () => openOperationalCase(row.id));
      const assessment = row.assessment;
      item.append(control, element("p", row.unit),
        tags([readable(row.state)], ["Guest · " + readable(assessment.guest_priority), assessment.guest_priority],
          ["Repair · " + readable(assessment.repair_priority), assessment.repair_priority]));
      return item;
    }));
    const chosen = rows.find(row => row.id === selectedOperationalCase);
    if (!chosen) return;
    const options = await json(`${caseRoot}/${chosen.id}/alternatives`);
    if (generation === caseGeneration) renderOperationalCase(details, chosen, options);
  } catch (error) {
    if (generation === caseGeneration) state(details, error.message, true);
  }
}

function renderOperationalCase(node, row, alternatives) {
  const priorities = row.assessment;
  const feedback = element("p", "", "notice");
  feedback.setAttribute("role", "status");
  const control = (label, action, fields = {}) => {
    const button = element("button", label);
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await writeJson(`${caseRoot}/${row.id}/actions`, "POST",
          {request_id: crypto.randomUUID(), action, ...fields});
        await loadCases();
      } catch (error) {
        feedback.textContent = error.message;
        button.disabled = false;
      }
    });
    return button;
  };
  node.replaceChildren(feedback, element("h3", row.reference + " · " + readable(row.issue_type)),
    element("p", row.unit + " · " + readable(row.state)),
    tags(["Guest · " + readable(priorities.guest_priority), priorities.guest_priority],
      ["Repair · " + readable(priorities.repair_priority), priorities.repair_priority]),
    element("p", "Selected path · " + readable(row.path)),
    element("p", "Guest response target · " + stamp(priorities.response_due_at)),
    element("p", "Coordinator · " + readable(row.coordinator)),
    list("Priority rationale", priorities.factors));
  if (priorities.readiness_due_at) node.append(element("p",
    "Readiness date from next booking · " + stamp(priorities.readiness_due_at).split(",")[0]));
  if (row.suspected_cause) node.append(element("p", row.suspected_cause));
  if (priorities.missing.length) node.append(list("Still to verify", priorities.missing));
  node.append(element("h3", "Resolution paths"));
  for (const option of row.options) {
    const card = element("article");
    card.append(element("strong", readable(option.path)), tags([readable(option.eligibility)]),
      element("p", option.reason), element("p", option.cost_note, "event-meta"));
    if (option.missing.length) card.append(list("Prerequisites", option.missing));
    if (option.approvals.length) card.append(list("Approval", option.approvals));
    node.append(card);
  }
  node.append(element("h3", "Alternative apartments"));
  if (!alternatives.length) node.append(element("p", "No candidate evidence is available for the remaining stay."));
  for (const candidate of alternatives) {
    const card = element("article");
    card.append(element("strong", candidate.unit), tags([candidate.search_scope], [readable(candidate.status)]),
      element("p", candidate.evidence, "event-meta"), list("Eligibility checks", candidate.reasons));
    if (candidate.status === "eligible" && row.offers.some(item => item.status === "assessment_pending")) {
      card.append(control("Record simulated offer", "offer", {candidate_id: candidate.id}));
    }
    node.append(card);
  }
  if (row.offers.length) node.append(element("h3", "Relocation history"));
  for (const offer of row.offers) {
    const item = element("article");
    item.append(element("strong", offer.reference), tags([readable(offer.status)]));
    if (offer.status === "offered") item.append(element("p",
      `Waiting for explicit guest consent to ${offer.reference}. You can share the reference in the local conversation.`));
    if (offer.status === "accepted") item.append(control("Complete relocation simulation", "complete_simulation", {offer_id: offer.id}));
    if (["offered", "accepted"].includes(offer.status)) item.append(control("Invalidate offer", "invalidate_offer", {offer_id: offer.id}));
    node.append(item);
  }
  if (row.tickets.length) node.append(list("Linked departmental work", row.tickets.map(
    item => `${item.reference} · ${readable(item.team || "unassigned")} · ${readable(item.status)}`)));
  if (row.follow_ups?.length) node.append(element("h3", "Owned follow-ups"));
  for (const followUp of row.follow_ups || []) {
    const card = element("article");
    card.append(element("p", followUp.reason),
      tags([readable(followUp.owner)], [readable(followUp.status)]));
    if (followUp.due_at) card.append(element("p", "Review due · " + stamp(followUp.due_at)));
    if (followUp.dependency) card.append(element("p", followUp.dependency));
    if (followUp.status === "pending") card.append(control("Acknowledge follow-up", "acknowledge_follow_up",
      {follow_up_id: followUp.id}));
    node.append(card);
  }
  const research = element("section");
  research.append(element("h3", "External public evidence"),
    element("p", "Staff review only. Public listings and regional status do not verify conditions at this apartment."));
  for (const [label, purpose] of [["Search local laundry options", "laundry"], ["Check provider status", "outage"],
                                  ["Find manufacturer instructions", "equipment"]]) {
    const button = element("button", label);
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      feedback.textContent = "Retrieving public sources…";
      try {
        await writeJson(`${caseRoot}/${row.id}/research`, "POST", {purpose});
        await loadCases();
      } catch (error) { feedback.textContent = error.message; button.disabled = false; }
    });
    research.append(button);
  }
  for (const evidence of row.evidence.filter(item => item.kind === "external_research")) {
    const card = element("article");
    card.append(element("strong", readable(evidence.data.purpose)),
      element("p", "Retrieved at real-world time " + stamp(evidence.data.retrieved_at) + " · " + evidence.data.verification));
    for (const source of evidence.data.sources) {
      const link = element("a", source.title);
      link.href = source.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const context = source.region ? source.region + " · " : "";
      card.append(link, element("p", context + source.source_quality + " · " + source.verification));
    }
    card.append(element("p", evidence.data.purpose === "laundry"
      ? "Check the location, opening hours and suitability before recommending a service."
      : "Confirm the source applies to this case before using it to recommend an action."));
    research.append(card);
  }
  node.append(research);
  if (row.evidence.length) node.append(list("Evidence history", row.evidence.map(
    item => `${readable(item.kind)} · ${readable(item.source)} · ${stamp(item.effective_at)}`)));
  node.append(control("Reassess case", "reevaluate"));
}
