export const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "-");

// Demo data ends in the past, so "x ago" would be misleading; show how old a reading is relative to NOW honestly.
export function ago(iso) {
  if (!iso) return "-";
  const m = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (m < 60) return `${m} min ago`;
  if (m < 2880) return `${Math.round(m / 60)} h ago`;
  return `${Math.round(m / 1440)} d ago`;
}

export const STATE_LABEL = { scored: "", not_exercised: "On standby", sensor_fault: "Sensor problem" };

// ---- plain-language helpers: no jargon on screen (no "p_fail", "RUL", "SHAP", "band") ----
export const WORD = {
  critical: "Urgent", high: "Urgent", watch: "Check soon", warning: "Check soon", good: "Running fine", unknown: "Not rated",
  info: "For your info", medium: "Normal", low: "Low", open: "New", acknowledged: "Seen", resolved: "Done",
  assigned: "Assigned", in_progress: "In progress", closed: "Finished",
};
export const TYPE_WORD = { ahu: "Air handler", chiller: "Chiller", pump: "Pump", elevator: "Elevator", generator: "Generator" };
export const risk = (p) => (p == null ? "" : p >= 0.7 ? "Very likely" : p >= 0.4 ? "Likely" : p >= 0.2 ? "Possible" : "Unlikely");
export function inWords(h) {
  if (!h) return "";
  if (h < 24) return `in about ${Math.max(1, Math.round(h))} hour${Math.round(h) === 1 ? "" : "s"}`;
  const d = Math.round(h / 24);
  return d <= 1 ? "in about a day" : `in about ${d} days`;
}
export const sure = (c) => (c == null ? "-" : c >= 0.8 ? "High" : c >= 0.5 ? "Medium" : "Low");
export function plainAgo(iso) {
  if (!iso) return "-";
  const m = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (m < 2) return "just now";
  if (m < 60) return `${m} minutes ago`;
  if (m < 120) return "1 hour ago";
  if (m < 2880) return `${Math.round(m / 60)} hours ago`;
  return `${Math.round(m / 1440)} days ago`;
}

// Backend alert text is technical ("Health score 31 (critical)"); say it the way a person would.
export const plainMsg = (m) => (m || "")
  .replace(/Health score (\d+(?:\.\d+)?) \(critical\)/i, (_, n) => `Health is very low (${Math.round(n)} out of 100)`)
  .replace(/Health score (\d+(?:\.\d+)?) \(watch\)/i, (_, n) => `Health is slipping (${Math.round(n)} out of 100)`);