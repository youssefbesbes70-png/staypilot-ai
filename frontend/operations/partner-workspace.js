"use strict";

async function loadPartners() {
  const box = byId("partner-status");
  try {
    const conditions = await json("/api/operations/partners");
    const names = {gemini:"Google Gemini",gradium:"Gradium",tavily:"Tavily",clickhouse:"ClickHouse"};
    box.replaceChildren(...Object.entries(names).map(([key, name]) => {
      const node = element("div", "", "metric");
      node.append(element("span", name),
        tags([conditions[key] === "verified" ? "Successfully verified" : readable(conditions[key]),
          conditions[key] === "verified" ? "source" : ""]));
      if (key === "gradium") node.append(element("small",
        `Transcription ${conditions.gradium_transcription ? "verified" : "pending"} · Playback ${conditions.gradium_playback ? "verified" : "pending"}`));
      return node;
    }));
  } catch (error) { state(box, error.message, true); }
}

byId("analytics-sync").addEventListener("click", async () => {
  const button = byId("analytics-sync");
  const status = byId("analytics-status");
  const box = byId("analytics-metrics");
  const breakdowns = byId("analytics-breakdowns");
  button.disabled = true;
  box.replaceChildren();
  breakdowns.replaceChildren();
  status.textContent = "Syncing committed demo events…";
  try {
    const result = await writeJson("/api/operations/analytics/sync", "POST", {});
    status.textContent = result.queued_audit_rows_to_review
      ? `ClickHouse totals are partial. ${result.queued_audit_rows_to_review} local audit rows remain to check.`
      : "ClickHouse totals are up to date for this demo run.";
    box.replaceChildren(...result.metrics.map(item => {
      const card = element("div", "", "metric");
      card.append(element("strong", String(item.value)), element("span", item.label));
      return card;
    }));
    for (const [heading, table] of [["Historical ticket events by team", result.departments],
                                    ["Historical decisions by path", result.paths]]) {
      breakdowns.append(list(heading, Object.entries(table).map(([name,count]) => `${readable(name)} · ${count}`)));
    }
  } catch (error) { status.textContent = error.message + " Analytics totals are unavailable."; }
  finally { button.disabled = false; loadPartners(); }
});
