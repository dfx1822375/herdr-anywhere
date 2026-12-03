export const ALERT_HISTORY_KEY = "cli-alert-history.records";
export const MAX_ALERT_RECORDS = 100;

export function sanitizeAlertLabel(value) {
  const cleaned = String(value ?? "Agent").replace(/[\x00-\x1f\x7f]/g, " ").trim().slice(0, 80);
  return cleaned || "Agent";
}

export function normalizeAlertRecords(raw) {
  if (!Array.isArray(raw)) return [];
  const valid = [];
  for (const item of raw) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const type = item.type === "blocked" ? "blocked" : item.type === "done" ? "done" : null;
    const time = Number(item.time);
    if (!type || !Number.isFinite(time) || time <= 0) continue;
    const label = sanitizeAlertLabel(item.label);
    const terminal = typeof item.terminal === "string" && item.terminal.length > 0 && item.terminal.length <= 120
      ? item.terminal.replace(/[\x00-\x1f\x7f]/g, "")
      : "";
    valid.push(terminal ? { time: Math.trunc(time), type, label, terminal } : { time: Math.trunc(time), type, label });
  }
  valid.sort((a, b) => b.time - a.time);
  return valid.slice(0, MAX_ALERT_RECORDS);
}

export function collectDesktopAlerts(previous, terminalsList, shownAddresses, now = Date.now()) {
  const statuses = new Map();
  const transitions = [];
  for (const term of terminalsList ?? []) {
    if (!term || !shownAddresses.has(term.address) || term.parent || !term.status) continue;
    const status = term.status === "error" ? "blocked" : term.status;
    statuses.set(term.address, status);
    if (!previous) continue;
    const before = previous.get(term.address);
    const blocked = status === "blocked" && before !== "blocked";
    const done = (status === "done" || status === "idle") && (before === "working" || before === "blocked");
    if (!blocked && !done) continue;
    const rawLabel = String(term.program?.name || term.report?.app || "Agent").replace(/[\x00-\x1f\x7f]/g, " ").slice(0, 80);
    const type = blocked ? "blocked" : "done";
    const address = typeof term.address === "string" && term.address.length > 0 ? term.address : "";
    transitions.push({
      alert: type,
      toastLabel: rawLabel,
      record: address
        ? { time: now, type, label: sanitizeAlertLabel(rawLabel), terminal: address }
        : { time: now, type, label: sanitizeAlertLabel(rawLabel) },
    });
  }
  return { statuses, transitions };
}

export function appendAlertRecords(existing, additions) {
  const incoming = Array.isArray(additions) ? [...additions].reverse() : [];
  const current = Array.isArray(existing) ? existing : [];
  return normalizeAlertRecords([...incoming, ...current]);
}
