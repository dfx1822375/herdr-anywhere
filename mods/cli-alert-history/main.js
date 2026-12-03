import { View, div, svg } from "gpui-kit";
import { Button, h_flex, v_flex } from "gpui-base";
import { closeOverlay, layout, openOverlay, panes, props, run, settings, shared, spaces, theme } from "herdr";

const ALERT_HISTORY_KEY = "cli-alert-history.records";
const MAX_ALERT_RECORDS = 100;
const INSIGHTS_TAB = { name: "Insights", mod: "insights" };

function findNode(node, id) {
  if (node?.id === id) return node;
  for (const child of node?.children ?? []) {
    const found = findNode(child, id);
    if (found) return found;
  }
  return null;
}

/** One Insights tab per space: focus it if it exists, otherwise create it. */
function showInsights() {
  const active = spaces().find(space => space.active);
  const tabIds = new Set(active?.tabs.map(tab => tab.id) ?? []);
  const open = panes().find(pane => pane.mod === "insights" && tabIds.has(pane.tab));
  if (open) {
    const zoomed = panes().find(pane => pane.tab === open.tab && pane.zoomed);
    if (zoomed && zoomed.pane !== open.pane) run("pane.zoom", { pane: zoomed.pane });
    return run("pane.focus", { pane: open.pane });
  }
  return run("tab.new", INSIGHTS_TAB);
}

function readRecords() {
  const raw = shared(ALERT_HISTORY_KEY);
  if (!Array.isArray(raw)) return [];
  const valid = [];
  for (const item of raw) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const type = item.type === "blocked" ? "blocked" : item.type === "done" ? "done" : null;
    const time = Number(item.time);
    if (!type || !Number.isFinite(time) || time <= 0) continue;
    const label = String(item.label ?? "Agent").replace(/[\x00-\x1f\x7f]/g, " ").trim().slice(0, 80) || "Agent";
    const terminal = typeof item.terminal === "string" && item.terminal.length > 0 && item.terminal.length <= 120
      ? item.terminal.replace(/[\x00-\x1f\x7f]/g, "")
      : "";
    valid.push(terminal ? { time: Math.trunc(time), type, label, terminal } : { time: Math.trunc(time), type, label });
  }
  valid.sort((a, b) => b.time - a.time);
  return valid.slice(0, MAX_ALERT_RECORDS);
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

function formatLocalTimestamp(ms, nowYear) {
  const date = new Date(ms);
  if (Number.isNaN(date.getTime())) return "";
  const year = date.getFullYear();
  const md = `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
  const hms = `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
  return {
    short: year === nowYear ? `${md} ${hms}` : `${year}-${md} ${hms}`,
    full: `${year}-${md} ${hms}`,
  };
}

export default class CliAlertHistory extends View {
  init() {
    this.width = null;
  }

  render() {
    const p = props() ?? {};
    if (p.mode === "insights") {
      return this.renderInsightsSidebarEntry();
    }
    const records = readRecords();
    if (p.overlay || p.mode === "dialog") {
      return this.renderDialog(records, p.overlay);
    }
    return this.renderStatusButton(records);
  }

  renderInsightsSidebarEntry() {
    const t = theme();
    const sidebarPx = findNode(layout(), "sidebar")?.size?.px;
    const effectiveWidth = Number.isFinite(sidebarPx) && sidebarPx > 0
      ? sidebarPx
      : (Number.isFinite(this.width) && this.width > 0 ? this.width : 300);
    const compact = effectiveWidth < 160;

    const trigger = compact
      ? Button.new("insights-open")
        .size(28).px(0).flex_none().justify_center().rounded(6).cursor_pointer()
        .border_1().border_color("#00000000")
        .bg(t.chrome).text_color(t.muted)
        .hover(s => s.bg(t.hover).text_color(t.foreground))
        .focus(s => s.border_color(t.accent).text_color(t.foreground))
        .accessibility_label("Insights")
        .tooltip("Insights")
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .on_click(() => showInsights())
        .child(svg("mods/insights/insights.svg").size(14))
      : Button.new("insights-open")
        .h(28).px(8).rounded(6).flex_none().cursor_pointer()
        .border_1().border_color("#00000000")
        .bg(t.chrome).text_color(t.muted)
        .hover(s => s.bg(t.hover).text_color(t.foreground))
        .focus(s => s.border_color(t.accent).text_color(t.foreground))
        .accessibility_label("Insights")
        .tooltip("Insights")
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .on_click(() => showInsights())
        .child(h_flex().gap(6).items_center().whitespace_nowrap().text_size(12)
          .child(svg("mods/insights/insights.svg").size(14))
          .child("Insights"));

    return h_flex().id("insights-sidebar-bar").size_full().items_center()
      .when(compact, el => el.justify_center())
      .when(!compact, el => el.px(8))
      .bg(t.chrome).border_b(1).border_color(t.border)
      .on_size_change((size, sizeCx) => {
        const zoom = Number(settings()?.zoom) > 0 ? Number(settings().zoom) : 1;
        const nextWidth = size.width / zoom;
        const hadWidth = Number.isFinite(this.width) && this.width > 0;
        const prevCompact = (hadWidth ? this.width : 300) < 160;
        this.width = nextWidth;
        if (!(Number.isFinite(sidebarPx) && sidebarPx > 0) && (nextWidth < 160) !== prevCompact) {
          sizeCx.notify();
        }
      })
      .child(trigger);
  }

  renderStatusButton(records) {
    const t = theme();
    const latest = records[0];
    const dotColor = latest?.type === "blocked" ? t.blocked : latest?.type === "done" ? t.done : t.dim;
    const tip = records.length > 0 ? `消息记录（最近 ${records.length} 条）` : "消息记录";

    return h_flex().id("alert-history-bar").size_full().pl(2).pr(10).gap(6).items_center().justify_end()
      .bg(t.chrome).border_t(1).border_color(t.border).text_size(11.8).text_color(t.muted)
      .child(div().w(1).h(12).flex_none().bg(t.border))
      .child(Button.new("alert-history-open")
        .h(22).px(7).rounded(5).flex_none().cursor_pointer()
        .border_1().border_color("#00000000")
        .bg(t.chrome).text_color(t.muted)
        .hover(s => s.bg(t.hover).text_color(t.foreground))
        .focus(s => s.border_color(t.accent).text_color(t.foreground))
        .accessibility_label("消息记录")
        .tooltip(tip)
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .on_click(() => {
          openOverlay({
            mod: "cli-alert-history",
            kind: "dialog",
            width: 460,
            height: 380,
            props: { mode: "dialog" },
          });
        })
        .child(h_flex().gap(5).items_center().whitespace_nowrap()
          .child(div().size(6).rounded(3).flex_none().bg(dotColor))
          .child("消息记录")));
  }

  renderDialog(records, overlay) {
    const t = theme();
    const nowYear = new Date().getFullYear();

    const header = h_flex().w_full().px(14).py(10).gap(8).items_center().justify_between().flex_none()
      .border_b(1).border_color(t.border)
      .child(h_flex().gap(8).items_center().min_w(0)
        .child(div().text_size(13.5).font_semibold().text_color(t.foreground).child("消息记录"))
        .when(records.length > 0, el => el.child(div().text_size(11.5).text_color(t.dim).child(`最近 ${records.length} 条`))))
      .child(Button.new("alert-history-close")
        .size(26).px(0).flex_none().justify_center().rounded(6).cursor_pointer()
        .border_1().border_color("#00000000")
        .text_color(t.muted)
        .hover(s => s.bg(t.hover).text_color(t.foreground))
        .focus(s => s.border_color(t.accent).text_color(t.foreground))
        .accessibility_label("关闭消息记录")
        .tooltip("关闭")
        .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
        .on_click(() => {
          if (overlay) closeOverlay(overlay);
        })
        .child(svg("mods/pane/close.svg").size(12)));

    const body = records.length === 0
      ? v_flex().id("alert-history-empty").flex_1().min_h(0).w_full().p(24).gap(6).items_center().justify_center()
        .child(div().text_size(13).text_color(t.muted).child("暂无消息记录"))
        .child(div().text_size(11.8).text_color(t.dim).child("代理任务完成或需要你确认时将在此记录"))
      : v_flex().id("alert-history-list").flex_1().min_h(0).w_full().p(10).gap(6).overflow_y_scrollbar()
        .children(records.map((rec, index) => {
          const isBlocked = rec.type === "blocked";
          const statusColor = isBlocked ? t.blocked : t.done;
          const statusText = isBlocked ? "需要确认" : "任务已完成";
          const ts = formatLocalTimestamp(rec.time, nowYear);

          const canJump = Boolean(rec.terminal);
          return h_flex().id(`alert-item-${index}`).w_full().min_w(0).px(10).py(8).gap(8).rounded(6).items_center().flex_none()
            .border_1().border_color(t.border).bg(t.surface)
            .when(canJump, el => el
              .cursor_pointer()
              .hover(s => s.bg(t.hover).border_color(t.accent))
              .tooltip(`点击跳转到会话 · ${rec.label}`)
              .on_mouse_down("left", (_e, cx) => cx.stop_propagation())
              .on_click(() => {
                run("pane.focus", { terminal: rec.terminal });
                if (overlay) closeOverlay(overlay);
              }))
            .child(div().size(6).rounded_full().flex_none().bg(statusColor))
            .child(div().px(6).py(2).rounded(4).flex_none().whitespace_nowrap().text_size(11).font_medium()
              .bg(t.raised).text_color(statusColor)
              .child(statusText))
            .child(div().flex_1().min_w(0).truncate().text_size(12.5).text_color(t.foreground)
              .tooltip(canJump ? `点击跳转到会话 · ${rec.label}` : rec.label)
              .child(rec.label))
            .child(div().flex_none().whitespace_nowrap().text_size(11.2).text_color(t.dim)
              .tooltip(ts.full)
              .child(ts.short));
        }));

    return v_flex().id("alert-history-dialog").size_full().min_h(0).bg(t.popover).text_color(t.foreground)
      .child(header)
      .child(body);
  }
}
