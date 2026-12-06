import { View, div, svg } from "gpui-kit";
import { Button, h_flex, v_flex } from "gpui-base";
import { checking, closeOverlay, exec, layout, nextCommand, notify, openOverlay, panes, props, run, setShared, settings, shared, spaces, theme } from "herdr";

const ALERT_HISTORY_KEY = "cli-alert-history.records";
const MAX_ALERT_RECORDS = 100;
const INSIGHTS_TAB = { name: "Insights", mod: "insights" };
const APPROVAL_SCRIPT = 'exec /usr/bin/python3 "$HOME/.local/bin/herdr-win-approval.py" "$@"';

function approvalCommand(...args) {
  return exec("sh", ["-lc", APPROVAL_SCRIPT, "sh", ...args], { on: "wsl", timeout: 5000 });
}

function validRequest(item) {
  return item && /^[0-9a-f]{40}$/.test(item.token) && /^wsl\/t[0-9a-z]{1,24}$/.test(item.terminal)
    && ["Codex", "Claude Code"].includes(item.agent)
    && typeof item.command === "string" && /^[ -~]{1,68}$/.test(item.command)
    && typeof item.cwd === "string" && /^\/[ -~]{0,53}$/.test(item.cwd);
}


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
  init(_props, cx) {
    this.width = null;
    this.pending = [];
    this.resolving = new Set();
    const p = props() ?? {};
    if (p.mode === "insights" || checking()) return;
    const footer = !p.overlay && !p.mode;
    this.refreshApprovals(cx, footer);
    cx.timer.every(1000, timerCx => {
      if (p.mode === "dialog" || this.pending.length) this.refreshApprovals(timerCx, footer);
    });
    if (footer) cx.spawn(async commandCx => {
      for (;;) {
        const command = await nextCommand();
        const name = typeof command === "string" ? command : command?.name;
        if (name === "refresh-approvals") this.refreshApprovals(commandCx, true);
        if (name === "open-approvals") this.openHistory();
      }
    });
  }

  openHistory() {
    openOverlay({
      mod: "cli-alert-history",
      kind: "dialog",
      width: 460,
      height: 380,
      props: { mode: "dialog" },
    });
  }

  refreshApprovals(cx, announce) {
    if (this.loadingApprovals) {
      this.refreshAgain = true;
      return;
    }
    this.loadingApprovals = true;
    cx.spawn(async refreshCx => {
      let pending = [];
      try {
        const result = await approvalCommand("pending");
        const items = result.code === 0 ? JSON.parse(result.stdout) : [];
        if (Array.isArray(items)) pending = items.filter(validRequest);
      } catch {}
      const fresh = pending.filter(item => !this.pending.some(previous => previous.token === item.token));
      const changed = fresh.length > 0 || pending.length !== this.pending.length;
      this.pending = pending;
      this.loadingApprovals = false;
      if (announce && fresh.length) {
        const records = fresh.map(item => ({
          type: "blocked", time: Date.now(), label: item.agent + " · 权限确认", terminal: item.terminal,
        }));
        setShared(ALERT_HISTORY_KEY, [...records, ...readRecords()].slice(0, MAX_ALERT_RECORDS));
        notify({
          title: "有权限请求待确认",
          body: fresh.length === 1 ? fresh[0].agent + " · " + fresh[0].terminal : fresh.length + " 条新请求",
          level: "warning",
          action: { name: "cli-alert-history.open-approvals" },
        });
      }
      if (changed) refreshCx.notify();
      if (this.refreshAgain) {
        this.refreshAgain = false;
        this.refreshApprovals(refreshCx, announce);
      }
    });
  }

  resolveApproval(item, choice, overlay, cx) {
    if (this.resolving.has(item.token)) return;
    this.resolving.add(item.token);
    cx.notify();
    cx.spawn(async actionCx => {
      try {
        const result = await approvalCommand("respond", item.token, choice);
        if (choice !== "review" && result.code !== 0) {
          notify({ title: "这条请求已结束或已在其他地方处理", level: "warning" });
        }
      } catch {
        notify({ title: "无法连接权限确认服务，请查看会话", level: "warning" });
      } finally {
        this.resolving.delete(item.token);
      }
      if (choice === "review") {
        run("pane.focus", { terminal: item.terminal });
        if (overlay) closeOverlay(overlay);
        return;
      }
      this.refreshApprovals(actionCx, false);
      actionCx.notify();
    });
  }

  approvalCard(item, t, overlay) {
    const action = (choice, label, tone) => Button.new(item.token + "-" + choice)
      .h(27).px(8).rounded(5).text_size(12).text_color(tone).bg(t.raised).cursor_pointer()
      .hover(s => s.bg(t.hover)).disabled(this.resolving.has(item.token))
      .accessibility_label(label).on_click((_e, cx) => this.resolveApproval(item, choice, overlay, cx)).child(label);
    return v_flex().w_full().min_w(0).flex_none().p(10).gap(5).rounded(6)
      .border_1().border_color(t.border).bg(t.surface)
      .child(div().text_size(13).font_semibold().text_color(t.blocked).child(item.agent + " · " + item.terminal + " · 待确认"))
      .child(div().w_full().text_size(12).text_color(t.foreground).child(item.command))
      .child(div().w_full().text_size(11).text_color(t.dim).child(item.cwd))
      .child(h_flex().gap(6).items_center()
        .child(action("allow", "仅允许本次", t.accent))
        .child(action("deny", "拒绝", t.blocked))
        .child(action("review", "在会话中确认", t.foreground)));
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
    const pending = this.pending.length;
    const dotColor = pending || latest?.type === "blocked" ? t.blocked : latest?.type === "done" ? t.done : t.dim;
    const tip = pending ? pending + " 条权限请求待确认" : records.length > 0 ? `消息记录（最近 ${records.length} 条）` : "消息记录";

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
        .on_click(() => this.openHistory())
        .child(h_flex().gap(5).items_center().whitespace_nowrap()
          .child(div().size(6).rounded(3).flex_none().bg(dotColor))
          .child(pending ? "待确认 " + pending : "消息记录")));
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

    const body = records.length === 0 && this.pending.length === 0
      ? v_flex().id("alert-history-empty").flex_1().min_h(0).w_full().p(24).gap(6).items_center().justify_center()
        .child(div().text_size(13).text_color(t.muted).child("暂无消息记录"))
        .child(div().text_size(11.8).text_color(t.dim).child("代理任务完成或需要你确认时将在此记录"))
      : v_flex().id("alert-history-list").flex_1().min_h(0).w_full().p(10).gap(6).overflow_y_scrollbar()
        .children(this.pending.map(item => this.approvalCard(item, t, overlay)))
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
